/*
 * u50_load.c - guest image loading (HOST-001..004, HOST-LNX-01, CARD-LNX-01, IC-001).
 *
 * u50_load_guest() validates a FW-MANIFEST-1 manifest (contracts/generated/image_manifest.schema.json
 * plus the loader-only reject rules: segment range / overlap / overflow, SHA-256, entry inside an
 * executable segment), the RISC-V ELF64 image and its .cacheflex.abi stamp, and the device ABI
 * (VLEN / vlenb / profile).  Every mismatch fails closed before any HBM write.  Segments are staged
 * through host BOs, synced to the device and read back for SHA-256 verification.  Linux boot bundles
 * (OpenSBI + Image + DTB + initramfs) are staged at the MEM-MAP-1 LINUX_* regions.
 */
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#include "u50_internal.h"

#define EM_RISCV_ 243u
#define PT_LOAD_ 1u

#define MERR(...)                                       \
    do {                                                \
        if (err && errlen) snprintf(err, errlen, __VA_ARGS__); \
    } while (0)

static int hex_field(const u50_json_t *o, const char *key, uint64_t *v) {
    const char *s = u50_jgetstr(o, key);
    if (!s || strncmp(s, "0x", 2) != 0 || u50_parse_u64(s, v) != U50_OK) return 0;
    return 1;
}

static int base_size(const u50_json_t *j, const char *key, uint64_t *base, uint64_t *size, const char *bkey) {
    const u50_json_t *o = u50_jget(j, key);
    return o && o->type == U50_J_OBJ && hex_field(o, bkey, base) && hex_field(o, "size", size);
}

static int overlap(uint64_t a, uint64_t an, uint64_t b, uint64_t bn) { return a < b + bn && b < a + an; }

static int within(uint64_t gpa, uint64_t size, uint64_t base, uint64_t rsize) {
    return gpa >= base && size <= rsize && gpa - base <= rsize - size;
}

static int isa_forbidden(const char *isa) {
#define U50_ISA_CHECK(ext) if (strcasestr(isa, ext)) return 1;
    U50_GEN_FORBIDDEN_ISA_EXTS(U50_ISA_CHECK)
#undef U50_ISA_CHECK
    return 0;
}

static int parse_perms(const char *p, unsigned *out) {
    unsigned v = 0;
    const char *s = p;
    if (!p || !*p) return 0;
    if (*s == 'R') v |= U50_PERM_R, s++;
    if (*s == 'W') v |= U50_PERM_W, s++;
    if (*s == 'X') v |= U50_PERM_X, s++;
    if (*s) return 0;
    *out = v;
    return 1;
}

/* Segment "file" values are paths relative to the manifest directory: never absolute, never "..". */
static int unsafe_rel_path(const char *f) {
    if (!*f || f[0] == '/') return 1;
    for (const char *p = f;;) {
        const char *e = strchr(p, '/');
        size_t n = e ? (size_t)(e - p) : strlen(p);
        if (n == 2 && p[0] == '.' && p[1] == '.') return 1;
        if (!e) return 0;
        p = e + 1;
    }
}

int u50_manifest_validate(const u50_json_t *j, u50_manifest_t *m, char *err, size_t errlen) {
    const char *s;
    uint64_t x;
    memset(m, 0, sizeof(*m));
    if (!j || j->type != U50_J_OBJ) {
        MERR("manifest is not a JSON object");
        return U50_E_MANIFEST;
    }
#define U50_REQ(name)                                         \
    if (!u50_jget(j, name)) {                                 \
        MERR("manifest missing required field '%s'", name);   \
        return U50_E_MANIFEST;                                \
    }
    U50_GEN_MANIFEST_REQUIRED(U50_REQ)
#undef U50_REQ
    if (!(s = u50_jgetstr(j, "magic")) || strcmp(s, U50_GEN_MANIFEST_MAGIC) != 0) {
        MERR("manifest magic must be '%s'", U50_GEN_MANIFEST_MAGIC);
        return U50_E_MANIFEST;
    }
    const u50_json_t *mv = u50_jget(j, "manifest_version");
    if (mv->type != U50_J_NUM || !mv->is_int || mv->i != U50_GEN_MANIFEST_VERSION) {
        MERR("manifest_version must be %d", U50_GEN_MANIFEST_VERSION);
        return U50_E_MANIFEST;
    }
    if (!(s = u50_jgetstr(j, "isa_class")) || strcmp(s, U50_GEN_MANIFEST_ISA_CLASS) != 0) {
        MERR("isa_class must be '%s'", U50_GEN_MANIFEST_ISA_CLASS);
        return U50_E_ABI_MISMATCH;
    }
    if (!(s = u50_jgetstr(j, "isa_string")) || strncmp(s, "rv64", 4) != 0 || isa_forbidden(s)) {
        MERR("isa_string '%s' must be rv64* without zvfh / zfhmin / zfh (guest_abi.fp16_isa_gating)", s ? s : "");
        return U50_E_ABI_MISMATCH;
    }
    if (!(s = u50_jgetstr(j, "hardware_profile_id")) || !(m->profile = u50_profile_by_id(s))) {
        MERR("hardware_profile_id '%s' is not a registry hardware profile", s ? s : "");
        return U50_E_MANIFEST;
    }
    const u50_json_t *vl = u50_jget(j, "vlen_bits");
    if (vl->type != U50_J_NUM || !vl->is_int || vl->i != (int64_t)m->profile->vlen_bits) {
        MERR("vlen_bits must equal profile %s VLEN %u", m->profile->id, m->profile->vlen_bits);
        return U50_E_ABI_MISMATCH;
    }
    m->vlen_bits = m->profile->vlen_bits;
    if (!hex_field(j, "spm_isa_version", &x) || (x != CF_SPM_ISA_VERSION && !(x == 0 && !m->profile->cf))) {
        MERR("spm_isa_version must be %s (0x0000 only for BL images)", U50_GEN_SPM_ISA_VERSION_PACKED);
        return U50_E_ABI_MISMATCH;
    }
    m->spm_isa_version = (uint32_t)x;
    unsigned maj, min, pat;
    char tail;
    s = u50_jgetstr(j, "project_abi_version");
    if (!s || sscanf(s, "%u.%u.%u%c", &maj, &min, &pat, &tail) != 3) {
        MERR("project_abi_version must be MAJOR.MINOR.PATCH");
        return U50_E_MANIFEST;
    }
    if (maj != CF_PROJECT_ABI_VERSION >> 16 || min > (CF_PROJECT_ABI_VERSION & 0xFFFFu)) {
        MERR("project_abi_version %s incompatible with %u.%u (major differs or minor newer)", s,
             CF_PROJECT_ABI_VERSION >> 16, CF_PROJECT_ABI_VERSION & 0xFFFFu);
        return U50_E_ABI_MISMATCH;
    }
    s = u50_jgetstr(j, "boot_mode");
    if ((m->boot_mode = u50_boot_mode_by_name(s)) < 0) {
        MERR("boot_mode '%s' unknown", s ? s : "");
        return U50_E_MANIFEST;
    }
    u50_strlcpy(m->boot_mode_name, s, sizeof(m->boot_mode_name));
    if ((m->boot_mode == (int)CF_BOOT_MODE_LINUX_BL && m->profile->cf) ||
        ((m->boot_mode == (int)CF_BOOT_MODE_LINUX_CF_DISABLED || m->boot_mode == (int)CF_BOOT_MODE_LINUX_CF_ENABLED) &&
         !m->profile->cf)) {
        MERR("boot_mode %s does not match %s profile %s", s, m->profile->cf ? "CF" : "BL", m->profile->id);
        return U50_E_ABI_MISMATCH;
    }
    if (!hex_field(j, "entry_pc", &m->entry) || !hex_field(j, "trap_vector", &m->trap_vector)) {
        MERR("entry_pc / trap_vector must be 0x-hex strings");
        return U50_E_MANIFEST;
    }
    const u50_json_t *segs = u50_jget(j, "segments");
    if (segs->type != U50_J_ARR || segs->n == 0 || segs->n > U50_MAX_SEGMENTS) {
        MERR("segments must be an array of 1..%d entries", U50_MAX_SEGMENTS);
        return U50_E_MANIFEST;
    }
    for (size_t i = 0; i < segs->n; i++) {
        const u50_json_t *o = segs->items[i];
        u50_segment_t *g = &m->seg[i];
        const char *nm = u50_jgetstr(o, "name"), *sha = u50_jgetstr(o, "sha256"), *file = u50_jgetstr(o, "file");
        if (!nm || !*nm || strlen(nm) >= sizeof(g->name) || !hex_field(o, "gpa", &g->gpa) ||
            !hex_field(o, "size", &g->size) || !parse_perms(u50_jgetstr(o, "perms"), &g->perms) || !u50_is_hex64(sha)) {
            MERR("segments[%zu] needs name, 0x-hex gpa / size, perms R?W?X? and a 64-hex sha256", i);
            return U50_E_MANIFEST;
        }
        u50_strlcpy(g->name, nm, sizeof(g->name));
        u50_strlcpy(g->sha256, sha, sizeof(g->sha256));
        if (file && (unsafe_rel_path(file) || strlen(file) >= sizeof(g->file))) {
            MERR("segment %s: file '%s' must be a relative path inside the manifest directory (no '..')", nm, file);
            return U50_E_MANIFEST;
        }
        if (file) u50_strlcpy(g->file, file, sizeof(g->file));
        if (g->size == 0 || g->gpa + g->size < g->gpa) {
            MERR("segment %s: empty or overflowing range", nm);
            return U50_E_MANIFEST;
        }
        if (g->gpa % U50_PAGE_BYTES) {
            MERR("segment %s: gpa 0x%llx not 4 KiB aligned", nm, (unsigned long long)g->gpa);
            return U50_E_MANIFEST;
        }
        if (!within(g->gpa, g->size, CF_MM_LOAD_REGION_BASE, CF_MM_LOAD_REGION_SIZE)) {
            MERR("segment %s [0x%llx, +0x%llx) outside LOAD_REGION", nm, (unsigned long long)g->gpa,
                 (unsigned long long)g->size);
            return U50_E_MANIFEST;
        }
        for (size_t k = 0; k < i; k++)
            if (overlap(g->gpa, g->size, m->seg[k].gpa, m->seg[k].size)) {
                MERR("segments %s and %s overlap", m->seg[k].name, nm);
                return U50_E_MANIFEST;
            }
    }
    m->nseg = segs->n;
    int entry_ok = 0;
    for (size_t i = 0; i < m->nseg; i++)
        if ((m->seg[i].perms & U50_PERM_X) && within(m->entry, 4, m->seg[i].gpa, m->seg[i].size)) entry_ok = 1;
    if (!entry_ok) {
        MERR("entry_pc 0x%llx is not inside an executable segment", (unsigned long long)m->entry);
        return U50_E_MANIFEST;
    }
    if (!base_size(j, "stack", &m->stack_base, &m->stack_size, "base") ||
        !base_size(j, "bss", &m->bss_base, &m->bss_size, "base")) {
        MERR("stack / bss must be {base, size} 0x-hex objects");
        return U50_E_MANIFEST;
    }
    if (!within(m->stack_base, m->stack_size, CF_MM_WINDOW_DRAM_BASE, CF_MM_WINDOW_DRAM_LIMIT - CF_MM_WINDOW_DRAM_BASE + 1) ||
        !within(m->bss_base, m->bss_size, CF_MM_WINDOW_DRAM_BASE, CF_MM_WINDOW_DRAM_LIMIT - CF_MM_WINDOW_DRAM_BASE + 1)) {
        MERR("stack / bss outside the guest DRAM window or overflowing");
        return U50_E_MANIFEST;
    }
    uint64_t mbg, mbs;
    if (!base_size(j, "mailbox", &mbg, &mbs, "gpa") || mbg != CF_MM_MAILBOX_BASE || mbs != CF_MM_MAILBOX_SIZE) {
        MERR("mailbox must equal memory_map MAILBOX {0x%llx, 0x%llx}", (unsigned long long)CF_MM_MAILBOX_BASE,
             (unsigned long long)CF_MM_MAILBOX_SIZE);
        return U50_E_MANIFEST;
    }
    if (!u50_is_hex64(s = u50_jgetstr(j, "image_sha256"))) {
        MERR("image_sha256 must be 64 lowercase hex");
        return U50_E_MANIFEST;
    }
    u50_strlcpy(m->image_sha256, s, sizeof(m->image_sha256));
    if (!u50_is_hex40(s = u50_jgetstr(j, "source_sha"))) {
        MERR("source_sha must be 40 lowercase hex");
        return U50_E_MANIFEST;
    }
    u50_strlcpy(m->source_sha, s, sizeof(m->source_sha));
    if (!(s = u50_jgetstr(j, "build_id")) || !*s || strlen(s) >= sizeof(m->build_id)) {
        MERR("build_id must be a non-empty string");
        return U50_E_MANIFEST;
    }
    u50_strlcpy(m->build_id, s, sizeof(m->build_id));
    if (!(s = u50_jgetstr(j, "schema_version")) || strcmp(s, U50_GEN_RESULT_SCHEMA_VERSION) != 0) {
        MERR("schema_version must be %s", U50_GEN_RESULT_SCHEMA_VERSION);
        return U50_E_MANIFEST;
    }
    if (m->boot_mode != (int)CF_BOOT_MODE_BARE_METAL) {
        char *dst[4] = {m->opensbi_sha256, m->kernel_sha256, m->dtb_sha256, m->initramfs_sha256};
        int k = 0;
#define U50_LNX(name)                                                         \
        if (!u50_is_hex64(s = u50_jgetstr(j, name))) {                      \
            MERR("%s manifests require 64-hex %s", m->boot_mode_name, name); \
            return U50_E_MANIFEST;                                           \
        }                                                                    \
        if (k < 4) u50_strlcpy(dst[k++], s, 65);
        U50_GEN_MANIFEST_LINUX_FIELDS(U50_LNX)
#undef U50_LNX
    }
    if ((s = u50_jgetstr(j, "pid1_ready_marker")) != NULL) {
        if (!*s || strlen(s) >= sizeof(m->pid1_marker)) {
            MERR("pid1_ready_marker must be 1..63 characters");
            return U50_E_MANIFEST;
        }
        u50_strlcpy(m->pid1_marker, s, sizeof(m->pid1_marker));
    }
    return U50_OK;
}

int u50_manifest_load(const char *path, u50_manifest_t *m, char *err, size_t errlen) {
    char jerr[160];
    u50_json_t *j = u50_json_parse_file(path, jerr, sizeof(jerr));
    if (!j) {
        MERR("manifest %s: %s", path, jerr);
        return U50_E_MANIFEST;
    }
    int rc = u50_manifest_validate(j, m, err, errlen);
    u50_json_free(j);
    return rc;
}

/* ---------------- ELF64 / ABI stamp ---------------- */
static int seg_image_sha(const uint8_t *data, size_t filesz, uint64_t memsz, char out[65]) {
    static const uint8_t zero[4096];
    u50_sha256_t s;
    uint8_t d[32];
    u50_sha256_init(&s);
    u50_sha256_update(&s, data, filesz);
    for (uint64_t left = memsz - filesz; left;) {
        size_t take = (size_t)(left < sizeof(zero) ? left : sizeof(zero));
        u50_sha256_update(&s, zero, take);
        left -= take;
    }
    u50_sha256_final(&s, d);
    u50_hex(d, 32, out);
    return 0;
}

static int check_stamp(const uint8_t *p, const u50_manifest_t *m, char *err, size_t errlen) {
    uint32_t magic = u50_rd32le(p), abi = u50_rd32le(p + 8), spm = u50_rd32le(p + 12);
    uint32_t prof = u50_rd32le(p + 16), vlen = u50_rd32le(p + 20);
    char src[41], bid[33], sv[17];
    memcpy(src, p + 24, 40), src[40] = 0;
    memcpy(bid, p + 64, 32), bid[32] = 0;
    memcpy(sv, p + 96, 16), sv[16] = 0;
    if (magic != CF_ABI_STAMP_MAGIC) {
        MERR("ABI stamp magic 0x%08x != 0x%08x", magic, CF_ABI_STAMP_MAGIC);
        return U50_E_ABI_MISMATCH;
    }
    if (abi >> 16 != CF_PROJECT_ABI_VERSION >> 16 || (abi & 0xFFFFu) > (CF_PROJECT_ABI_VERSION & 0xFFFFu)) {
        MERR("ABI stamp project_abi_version 0x%08x incompatible with 0x%08x", abi, CF_PROJECT_ABI_VERSION);
        return U50_E_ABI_MISMATCH;
    }
    if (vlen != m->vlen_bits || prof != m->profile->code || spm != m->spm_isa_version) {
        MERR("ABI stamp (vlen %u, profile 0x%04x, spm_isa 0x%04x) != manifest (vlen %u, profile 0x%04x, spm_isa 0x%04x)",
             vlen, prof, spm, m->vlen_bits, m->profile->code, m->spm_isa_version);
        return U50_E_ABI_MISMATCH;
    }
    if (strcmp(src, m->source_sha) != 0 || strcmp(bid, m->build_id) != 0 || strcmp(sv, U50_GEN_RESULT_SCHEMA_VERSION) != 0) {
        MERR("ABI stamp source_sha / build_id / schema_version differ from the manifest");
        return U50_E_ABI_MISMATCH;
    }
    return U50_OK;
}

int u50_elf_check(const uint8_t *e, size_t len, const u50_manifest_t *m, char *err, size_t errlen) {
    char sha[65];
    if (len < 64 || memcmp(e, "\x7f" "ELF", 4) != 0 || e[4] != 2 || e[5] != 1 || e[6] != 1) {
        MERR("not a little-endian ELF64 image");
        return U50_E_ELF;
    }
    if (u50_rd16le(e + 18) != EM_RISCV_ || u50_rd16le(e + 16) != 2) {
        MERR("ELF is not an RV64 executable (e_machine %u, e_type %u)", u50_rd16le(e + 18), u50_rd16le(e + 16));
        return U50_E_ABI_MISMATCH;
    }
    u50_sha256_hex(e, len, sha);
    if (strcmp(sha, m->image_sha256) != 0) {
        MERR("ELF SHA-256 %s != manifest image_sha256 %s", sha, m->image_sha256);
        return U50_E_HASH;
    }
    uint64_t entry = u50_rd64le(e + 24), phoff = u50_rd64le(e + 32), shoff = u50_rd64le(e + 40);
    unsigned phentsize = u50_rd16le(e + 54), phnum = u50_rd16le(e + 56), shentsize = u50_rd16le(e + 58);
    unsigned shnum = u50_rd16le(e + 60), shstrndx = u50_rd16le(e + 62);
    if (entry != m->entry) {
        MERR("ELF e_entry 0x%llx != manifest entry_pc 0x%llx", (unsigned long long)entry, (unsigned long long)m->entry);
        return U50_E_MANIFEST;
    }
    if (phentsize != 56 || phoff > len || (uint64_t)phnum * 56 > len - phoff) {
        MERR("ELF program headers out of bounds");
        return U50_E_ELF;
    }
    int matched[U50_MAX_SEGMENTS] = {0};
    for (unsigned i = 0; i < phnum; i++) {
        const uint8_t *ph = e + phoff + (uint64_t)i * 56;
        if (u50_rd32le(ph) != PT_LOAD_) continue;
        uint32_t flags = u50_rd32le(ph + 4);
        uint64_t off = u50_rd64le(ph + 8), paddr = u50_rd64le(ph + 24), filesz = u50_rd64le(ph + 32);
        uint64_t memsz = u50_rd64le(ph + 40);
        if (memsz == 0) continue;
        if (filesz > memsz || off > len || filesz > len - off) {
            MERR("PT_LOAD %u out of bounds", i);
            return U50_E_ELF;
        }
        size_t k;
        for (k = 0; k < m->nseg && m->seg[k].gpa != paddr; k++) {
        }
        if (k == m->nseg) {
            MERR("PT_LOAD at 0x%llx is not listed in the manifest", (unsigned long long)paddr);
            return U50_E_MANIFEST;
        }
        const u50_segment_t *g = &m->seg[k];
        unsigned perms = (flags & 4 ? U50_PERM_R : 0) | (flags & 2 ? U50_PERM_W : 0) | (flags & 1 ? U50_PERM_X : 0);
        if (matched[k] || g->size != memsz || g->perms != perms) {
            MERR("PT_LOAD at 0x%llx disagrees with manifest segment %s (size / perms)", (unsigned long long)paddr, g->name);
            return U50_E_MANIFEST;
        }
        seg_image_sha(e + off, (size_t)filesz, memsz, sha);
        if (strcmp(sha, g->sha256) != 0) {
            MERR("segment %s SHA-256 %s != manifest %s", g->name, sha, g->sha256);
            return U50_E_HASH;
        }
        matched[k] = 1;
    }
    for (size_t k = 0; k < m->nseg; k++)
        if (!matched[k]) {
            MERR("manifest segment %s has no PT_LOAD in the ELF", m->seg[k].name);
            return U50_E_MANIFEST;
        }
    /* IC-001: the .cacheflex.abi stamp must be present and agree (fail closed when missing). */
    if (shentsize != 64 || shoff > len || (uint64_t)shnum * 64 > len - shoff || shstrndx >= shnum) {
        MERR("ELF has no usable section headers: IC-001 ABI stamp (%s) missing", CF_ABI_STAMP_SECTION);
        return U50_E_ABI_MISMATCH;
    }
    const uint8_t *strsh = e + shoff + (uint64_t)shstrndx * 64;
    uint64_t stroff = u50_rd64le(strsh + 24), strsz = u50_rd64le(strsh + 32);
    if (stroff > len || strsz > len - stroff) {
        MERR("ELF section-name table out of bounds");
        return U50_E_ELF;
    }
    for (unsigned i = 0; i < shnum; i++) {
        const uint8_t *sh = e + shoff + (uint64_t)i * 64;
        uint32_t name = u50_rd32le(sh);
        uint64_t off = u50_rd64le(sh + 24), size = u50_rd64le(sh + 32);
        size_t nl = strlen(CF_ABI_STAMP_SECTION);
        if (name >= strsz || strsz - name <= nl || memcmp(e + stroff + name, CF_ABI_STAMP_SECTION, nl + 1) != 0) continue;
        if (size < sizeof(cf_abi_stamp_t) || off > len || size > len - off) {
            MERR("%s section truncated", CF_ABI_STAMP_SECTION);
            return U50_E_ABI_MISMATCH;
        }
        return check_stamp(e + off, m, err, errlen);
    }
    MERR("IC-001 ABI stamp section %s missing; refusing to load", CF_ABI_STAMP_SECTION);
    return U50_E_ABI_MISMATCH;
}

/* ---------------- device-side loading ---------------- */
static int device_abi_check(u50_device_t *d, const u50_manifest_t *m) {
    if (!d->caps.programmed) {
        u50_set_err(d, "no CacheFlex image programmed");
        return U50_E_STATE;
    }
    if (m->vlen_bits != d->caps.vlen_bits || m->vlen_bits / 8 != d->caps.vlenb ||
        m->profile->code != d->caps.hardware_profile_code) {
        u50_set_err(d, "guest built for %s (VLEN %u, vlenb %u) but the device is %s (VLEN_BITS %u, vlenb %u)",
                    m->profile->id, m->vlen_bits, m->vlen_bits / 8, d->caps.hardware_profile_id, d->caps.vlen_bits,
                    d->caps.vlenb);
        return U50_E_ABI_MISMATCH;
    }
    int busy, rc = u50_guest_busy(d, &busy);
    if (rc) return rc;
    if (busy) {
        u50_set_err(d, "guest running; halt or reset before loading");
        return U50_E_BUSY;
    }
    return U50_OK;
}

static int stage_segment(u50_device_t *d, const u50_segment_t *g, const uint8_t *data, size_t filesz) {
    uint8_t *img = (uint8_t *)calloc(1, (size_t)g->size);
    if (!img) return U50_E_NOMEM;
    memcpy(img, data, filesz);
    int rc = u50_upload(d, g->gpa, img, (size_t)g->size);
    free(img);
    if (!rc) rc = u50_verify_readback(d, g->gpa, g->size, g->sha256);
    u50_logf(d, "{\"ev\":\"segment\",\"name\":\"%s\",\"gpa\":\"0x%llx\",\"size\":%llu,\"rc\":\"%s\"}", g->name,
             (unsigned long long)g->gpa, (unsigned long long)g->size, u50_errname(rc));
    return rc;
}

static void fill_guest(u50_device_t *d, const u50_manifest_t *m) {
    u50_guest_info_t *g = &d->guest;
    uint64_t lo = UINT64_MAX, hi = 0;
    char marker[64];
    u50_strlcpy(marker, m->pid1_marker[0] ? m->pid1_marker : g->pid1_marker, sizeof(marker));
    memset(g, 0, sizeof(*g));
    for (size_t i = 0; i < m->nseg; i++) {
        if (m->seg[i].gpa < lo) lo = m->seg[i].gpa;
        if (m->seg[i].gpa + m->seg[i].size > hi) hi = m->seg[i].gpa + m->seg[i].size;
    }
    g->boot_mode = m->boot_mode;
    u50_strlcpy(g->boot_mode_name, m->boot_mode_name, sizeof(g->boot_mode_name));
    u50_strlcpy(g->hardware_profile_id, m->profile->id, sizeof(g->hardware_profile_id));
    g->hardware_profile_code = m->profile->code;
    g->vlen_bits = m->vlen_bits;
    g->entry = m->entry;
    g->image_gpa = lo;
    g->image_size = hi - lo;
    u50_strlcpy(g->image_sha256, m->image_sha256, sizeof(g->image_sha256));
    u50_strlcpy(g->source_sha, m->source_sha, sizeof(g->source_sha));
    u50_strlcpy(g->build_id, m->build_id, sizeof(g->build_id));
    u50_strlcpy(g->pid1_marker, marker, sizeof(g->pid1_marker));
}

/* The guest DRAM window of the map is 2 GiB, but a build backs only d->dram_size of it (256 MiB for bare-metal
 * U50 images): a stack or bss in EXTENDED_RAM is refused unless this device has it. */
static int check_backed(u50_device_t *d, const u50_manifest_t *m) {
    const struct { const char *name; uint64_t base, size; } r[2] = {{"stack", m->stack_base, m->stack_size},
                                                                    {"bss", m->bss_base, m->bss_size}};
    for (int i = 0; i < 2; i++)
        if (!within(r[i].base, r[i].size, d->dram_base, d->dram_size)) {
            u50_set_err(d, "%s [0x%llx, +0x%llx) is outside the DRAM this device backs [0x%llx, +0x%llx)", r[i].name,
                        (unsigned long long)r[i].base, (unsigned long long)r[i].size, (unsigned long long)d->dram_base,
                        (unsigned long long)d->dram_size);
            return U50_E_RANGE;
        }
    return U50_OK;
}

int u50_load_guest(u50_device_t *d, const char *elf_path, const char *manifest_path) {
    u50_manifest_t m;
    uint8_t *elf = NULL;
    size_t len = 0;
    int rc;
    if (!d || !manifest_path) return U50_E_INVAL;
    if ((rc = u50_manifest_load(manifest_path, &m, d->err, sizeof(d->err)))) return rc;
    if ((rc = check_backed(d, &m))) return rc;
    if (m.boot_mode != (int)CF_BOOT_MODE_BARE_METAL) return u50_load_linux(d, manifest_path, elf_path);
    if (!elf_path) {
        u50_set_err(d, "bare_metal manifests need the guest ELF");
        return U50_E_INVAL;
    }
    if ((rc = u50_read_file(elf_path, &elf, &len))) {
        u50_set_err(d, "cannot read ELF %s", elf_path);
        return rc;
    }
    if ((rc = u50_elf_check(elf, len, &m, d->err, sizeof(d->err))) || (rc = device_abi_check(d, &m))) {
        free(elf);
        return rc;
    }
    d->guest.loaded = 0;
    for (size_t k = 0; k < m.nseg && !rc; k++) {
        const uint8_t *ph = elf + u50_rd64le(elf + 32);
        for (unsigned i = 0; i < u50_rd16le(elf + 56); i++, ph += 56) {
            if (u50_rd32le(ph) != PT_LOAD_ || u50_rd64le(ph + 24) != m.seg[k].gpa || !u50_rd64le(ph + 40)) continue;
            rc = stage_segment(d, &m.seg[k], elf + u50_rd64le(ph + 8), (size_t)u50_rd64le(ph + 32));
            break;
        }
    }
    if (!rc) {
        fill_guest(d, &m);
        u50_strlcpy(d->guest.manifest_path, manifest_path, sizeof(d->guest.manifest_path));
        u50_strlcpy(d->guest.elf_path, elf_path, sizeof(d->guest.elf_path));
        u50_sha256_hex(elf, len, d->guest.binary_sha256);
        d->guest.manifest_validated = 1;
        d->guest.loaded = 1;
    }
    free(elf);
    return rc;
}

static void join_path(const char *manifest, const char *file, char *out, size_t len) {
    const char *slash = strrchr(manifest, '/');
    if (!slash) u50_strlcpy(out, file, len);
    else snprintf(out, len, "%.*s/%s", (int)(slash - manifest), manifest, file);
}

/* 1 if path (an existing file) resolves inside the manifest's directory, so symlinks cannot escape it. */
static int inside_manifest_dir(const char *manifest, const char *path) {
    char dir[4096], rd[PATH_MAX], rp[PATH_MAX];
    const char *slash = strrchr(manifest, '/');
    if (slash) snprintf(dir, sizeof(dir), "%.*s", (int)(slash - manifest), manifest);
    else u50_strlcpy(dir, ".", sizeof(dir));
    if (!dir[0]) u50_strlcpy(dir, "/", sizeof(dir));
    if (!realpath(dir, rd) || !realpath(path, rp)) return 1; /* missing file: the read reports it */
    size_t n = strlen(rd);
    return strncmp(rp, rd, n) == 0 && (rp[n] == '/' || (n == 1 && rd[0] == '/'));
}

typedef struct {
    const char *name;
    uint64_t base, size, align;
    const char *(*sha)(const u50_manifest_t *);
} u50_lnx_region_t;
static const char *sha_opensbi(const u50_manifest_t *m) { return m->opensbi_sha256; }
static const char *sha_kernel(const u50_manifest_t *m) { return m->kernel_sha256; }
static const char *sha_initramfs(const u50_manifest_t *m) { return m->initramfs_sha256; }
static const char *sha_dtb(const u50_manifest_t *m) { return m->dtb_sha256; }
static const u50_lnx_region_t g_lnx[4] = {
    {"opensbi", CF_MM_LINUX_OPENSBI_BASE, CF_MM_LINUX_OPENSBI_SIZE, CF_MM_LINUX_OPENSBI_SIZE, sha_opensbi},
    {"kernel", CF_MM_LINUX_KERNEL_BASE, CF_MM_LINUX_KERNEL_SIZE, 2u << 20, sha_kernel}, /* Image: 2 MiB aligned */
    {"initramfs", CF_MM_LINUX_INITRAMFS_BASE, CF_MM_LINUX_INITRAMFS_SIZE, U50_PAGE_BYTES, sha_initramfs},
    {"dtb", CF_MM_LINUX_DTB_BASE, CF_MM_LINUX_DTB_SIZE, U50_PAGE_BYTES, sha_dtb},
};

int u50_load_linux(u50_device_t *d, const char *manifest_path, const char *elf_path) {
    u50_manifest_t m;
    int rc;
    const u50_segment_t *seg[4] = {0};
    if (!d || !manifest_path) return U50_E_INVAL;
    if ((rc = u50_manifest_load(manifest_path, &m, d->err, sizeof(d->err)))) return rc;
    if (m.boot_mode == (int)CF_BOOT_MODE_BARE_METAL) {
        u50_set_err(d, "manifest boot_mode is bare_metal, not a Linux boot bundle");
        return U50_E_MANIFEST;
    }
    for (size_t i = 0; i < m.nseg; i++) {
        size_t r;
        for (r = 0; r < 4 && strcmp(m.seg[i].name, g_lnx[r].name) != 0; r++) {
        }
        if (r == 4 || seg[r]) {
            u50_set_err(d, "Linux bundle segment '%s' unknown or repeated (opensbi, kernel, initramfs, dtb)", m.seg[i].name);
            return U50_E_MANIFEST;
        }
        seg[r] = &m.seg[i];
    }
    for (size_t r = 0; r < 4; r++) {
        if (!seg[r] || !seg[r]->file[0]) {
            u50_set_err(d, "Linux bundle needs segment '%s' with a 'file'", g_lnx[r].name);
            return U50_E_MANIFEST;
        }
        if (!within(seg[r]->gpa, seg[r]->size, g_lnx[r].base, g_lnx[r].size) || seg[r]->gpa % g_lnx[r].align) {
            u50_set_err(d, "%s [0x%llx, +0x%llx) not inside / aligned to MEM-MAP-1 LINUX_%s", g_lnx[r].name,
                        (unsigned long long)seg[r]->gpa, (unsigned long long)seg[r]->size, g_lnx[r].name);
            return U50_E_MANIFEST;
        }
        if (strcmp(seg[r]->sha256, g_lnx[r].sha(&m)) != 0) {
            u50_set_err(d, "segment %s sha256 differs from the manifest's Linux field", g_lnx[r].name);
            return U50_E_HASH;
        }
    }
    if (m.entry != seg[0]->gpa) {
        u50_set_err(d, "entry_pc must be the OpenSBI base 0x%llx (M-mode firmware, then S-mode handoff)",
                    (unsigned long long)seg[0]->gpa);
        return U50_E_MANIFEST;
    }
    if (strcmp(m.image_sha256, m.kernel_sha256) != 0) {
        u50_set_err(d, "image_sha256 must equal kernel_image_sha256 for Linux bundles");
        return U50_E_HASH;
    }
    if ((rc = device_abi_check(d, &m))) return rc;
    char files_sha[4][65], paths[4][1100];
    uint8_t *data[4] = {0};
    size_t len[4] = {0};
    for (size_t r = 0; r < 4 && !rc; r++) {
        char path[1100];
        join_path(manifest_path, seg[r]->file, path, sizeof(path));
        if (!inside_manifest_dir(manifest_path, path)) {
            u50_set_err(d, "Linux bundle file %s resolves outside the manifest directory", path);
            rc = U50_E_MANIFEST;
            break;
        }
        u50_strlcpy(paths[r], path, sizeof(paths[r]));
        if ((rc = u50_read_file(path, &data[r], &len[r]))) {
            u50_set_err(d, "cannot read Linux bundle file %s", path);
            break;
        }
        u50_sha256_hex(data[r], len[r], files_sha[r]);
        if (len[r] != seg[r]->size || strcmp(files_sha[r], g_lnx[r].sha(&m)) != 0) {
            u50_set_err(d, "%s file %s: SHA-256 %s / size %zu does not match the manifest", g_lnx[r].name, path,
                        files_sha[r], len[r]);
            rc = U50_E_HASH;
        }
    }
    d->guest.loaded = 0;
    for (size_t r = 0; r < 4 && !rc; r++) rc = stage_segment(d, seg[r], data[r], len[r]);
    for (size_t r = 0; r < 4; r++) free(data[r]);
    if (rc) return rc;
    fill_guest(d, &m);
    u50_guest_info_t *g = &d->guest;
    u50_strlcpy(g->manifest_path, manifest_path, sizeof(g->manifest_path));
    u50_strlcpy(g->opensbi_path, paths[0], sizeof(g->opensbi_path));
    u50_strlcpy(g->kernel_path, paths[1], sizeof(g->kernel_path));
    u50_strlcpy(g->initramfs_path, paths[2], sizeof(g->initramfs_path));
    u50_strlcpy(g->dtb_path, paths[3], sizeof(g->dtb_path));
    if (elf_path) u50_strlcpy(g->elf_path, elf_path, sizeof(g->elf_path));
    u50_strlcpy(g->opensbi_sha256, m.opensbi_sha256, sizeof(g->opensbi_sha256));
    u50_strlcpy(g->kernel_sha256, m.kernel_sha256, sizeof(g->kernel_sha256));
    u50_strlcpy(g->dtb_sha256, m.dtb_sha256, sizeof(g->dtb_sha256));
    u50_strlcpy(g->initramfs_sha256, m.initramfs_sha256, sizeof(g->initramfs_sha256));
    g->opensbi_gpa = seg[0]->gpa, g->opensbi_size = seg[0]->size;
    g->kernel_gpa = seg[1]->gpa, g->kernel_size = seg[1]->size;
    g->initramfs_gpa = seg[2]->gpa, g->initramfs_size = seg[2]->size;
    g->dtb_gpa = seg[3]->gpa, g->dtb_size = seg[3]->size;
    if (elf_path && (rc = u50_sha256_file(elf_path, g->elf_sha256))) {
        u50_set_err(d, "cannot hash ELF %s", elf_path);
        return rc;
    }
    u50_strlcpy(g->binary_sha256, g->elf_sha256[0] ? g->elf_sha256 : m.kernel_sha256, sizeof(g->binary_sha256));
    g->manifest_validated = 1;
    g->loaded = 1;
    u50_logf(d, "{\"ev\":\"linux_bundle\",\"mode\":\"%s\",\"opensbi\":\"0x%llx\",\"kernel\":\"0x%llx\","
                "\"initramfs\":\"0x%llx\",\"dtb\":\"0x%llx\"}",
             g->boot_mode_name, (unsigned long long)g->opensbi_gpa, (unsigned long long)g->kernel_gpa,
             (unsigned long long)g->initramfs_gpa, (unsigned long long)g->dtb_gpa);
    return U50_OK;
}

int u50_load_raw(u50_device_t *d, uint64_t gpa, const void *image, size_t size, uint64_t entry) {
    char sha[65];
    int rc;
    if (!d || !image) return U50_E_INVAL;
    if ((rc = u50_check_dram_range(d, gpa, size, 1))) return rc;
    if (gpa % U50_PAGE_BYTES || entry < gpa || entry - gpa >= size || (entry & 3u)) {
        u50_set_err(d, "raw image must be 4 KiB aligned with a 4-byte aligned entry inside it");
        return gpa % U50_PAGE_BYTES || (entry & 3u) ? U50_E_ALIGN : U50_E_RANGE;
    }
    if (!d->caps.programmed) return U50_E_STATE;
    int busy;
    if ((rc = u50_guest_busy(d, &busy))) return rc;
    if (busy) return U50_E_BUSY;
    u50_sha256_hex(image, size, sha);
    d->guest.loaded = 0;
    if ((rc = u50_upload(d, gpa, image, size)) || (rc = u50_verify_readback(d, gpa, size, sha))) return rc;
    char marker[64];
    u50_strlcpy(marker, d->guest.pid1_marker, sizeof(marker));
    memset(&d->guest, 0, sizeof(d->guest));
    d->guest.boot_mode = CF_BOOT_MODE_BARE_METAL;
    u50_strlcpy(d->guest.boot_mode_name, u50_boot_mode_name(CF_BOOT_MODE_BARE_METAL), sizeof(d->guest.boot_mode_name));
    u50_strlcpy(d->guest.hardware_profile_id, d->caps.hardware_profile_id, sizeof(d->guest.hardware_profile_id));
    d->guest.hardware_profile_code = d->caps.hardware_profile_code;
    d->guest.vlen_bits = d->caps.vlen_bits;
    d->guest.entry = entry;
    d->guest.image_gpa = gpa;
    d->guest.image_size = size;
    u50_strlcpy(d->guest.binary_sha256, sha, sizeof(d->guest.binary_sha256));
    u50_strlcpy(d->guest.pid1_marker, marker, sizeof(d->guest.pid1_marker));
    d->guest.loaded = 1;
    return U50_OK;
}
