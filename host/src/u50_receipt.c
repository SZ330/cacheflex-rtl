/*
 * u50_receipt.c - RESULT_SCHEMA receipts (VERIFICATION_SPEC.md section 6; HOST-009, HREG-13).
 *
 * Every required top-level key and object key comes from the registry (u50_registry_gen.h).  The
 * environment is taken from the backend, never from the caller:
 *   - mock backend: environment build_only, runtime_mode none (the guest's mode is kept in
 *     host.runtime_mode_requested), classification DIAGNOSTIC_BRINGUP; it can never PASS, its successful
 *     runs are BLOCKED with blocker reason "mock_device_only", and its modelled counters / clock /
 *     telemetry stay under host.* (never measurements);
 *   - XRT backend: u50_board (or fpga_hardware_emulation under hw_emu); PASS only when the host oracle
 *     passed, the guest was manifest-validated and every registry-required evidence path is present.
 *     Without XRT / a card the receipt is BLOCKED with blocker reason "mock_device_only".
 */
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>

#include "u50_receipt.h"

#ifndef U50_REPO_ROOT
#define U50_REPO_ROOT "."
#endif

const char *u50_repo_root(void) {
    const char *r = getenv("CF_ROOT");
    return r && *r ? r : U50_REPO_ROOT;
}

/* ---------------- helpers ---------------- */
static int run_capture(char *const argv[], char *out, size_t len) {
    int fds[2];
    out[0] = 0;
    if (pipe(fds) != 0) return -1;
    pid_t pid = fork();
    if (pid < 0) {
        close(fds[0]), close(fds[1]);
        return -1;
    }
    if (pid == 0) {
        dup2(fds[1], 1);
        int devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) dup2(devnull, 2);
        close(fds[0]);
        execvp(argv[0], argv);
        _exit(127);
    }
    close(fds[1]);
    size_t n = 0;
    ssize_t r;
    while ((r = read(fds[0], out + n, len - 1 - n)) > 0 && n + (size_t)r < len - 1) n += (size_t)r;
    if (r > 0) n += (size_t)r;
    out[n] = 0;
    close(fds[0]);
    int st;
    while (waitpid(pid, &st, 0) < 0 && errno == EINTR) {
    }
    return WIFEXITED(st) ? WEXITSTATUS(st) : -1;
}

static u50_json_t *git_sha(const char *dir, const char *const *args) {
    char out[512], *argv[12];
    int n = 0;
    argv[n++] = (char *)"git";
    argv[n++] = (char *)"-C";
    argv[n++] = (char *)dir;
    for (; *args && n < 11; args++) argv[n++] = (char *)*args;
    argv[n] = NULL;
    if (run_capture(argv, out, sizeof(out)) != 0) return u50_jnull();
    /* rev-parse prints the SHA; ls-tree prints "<mode> commit <sha>\t<path>" */
    char *p = out, sha[41];
    if (strncmp(out, "160000 commit ", 14) == 0) p = out + 14;
    memcpy(sha, p, 40);
    sha[40] = 0;
    return u50_is_hex40(sha) ? u50_jstr(sha) : u50_jnull();
}

static u50_json_t *specs_sha256(const char *root) {
    char dir[1024];
    struct dirent **ents = NULL;
    snprintf(dir, sizeof(dir), "%s/specs_cacheflex", root);
    int n = scandir(dir, &ents, NULL, NULL);
    if (n <= 0) return u50_jnull();
    /* sorted byte-wise like Python's sorted(Path.glob("*.md")) used by scripts/lib/emit_receipt.py */
    for (int i = 1; i < n; i++)
        for (int k = i; k > 0 && strcmp(ents[k - 1]->d_name, ents[k]->d_name) > 0; k--) {
            struct dirent *t = ents[k];
            ents[k] = ents[k - 1], ents[k - 1] = t;
        }
    u50_sha256_t s;
    uint8_t dg[32];
    char hex[65];
    int ok = 1, any = 0;
    u50_sha256_init(&s);
    for (int i = 0; i < n; i++) {
        size_t l = strlen(ents[i]->d_name);
        if (l > 3 && strcmp(ents[i]->d_name + l - 3, ".md") == 0 && ok) {
            char path[1400];
            uint8_t *data;
            size_t len;
            snprintf(path, sizeof(path), "%s/%s", dir, ents[i]->d_name);
            if (u50_read_file(path, &data, &len) == U50_OK) {
                u50_sha256_update(&s, data, len);
                free(data);
                any = 1;
            } else {
                ok = 0;
            }
        }
        free(ents[i]);
    }
    free(ents);
    if (!ok || !any) return u50_jnull();
    u50_sha256_final(&s, dg);
    u50_hex(dg, 32, hex);
    return u50_jstr(hex);
}

static void fill_obj(u50_json_t *r, const char *key, const char *const *keys) {
    u50_json_t *o = u50_jobj();
    for (; *keys; keys++) u50_jset(o, *keys, u50_jnull());
    u50_jset(r, key, o);
}

#define U50_LIST_ITEM(k) k,
static const char *const k_top[] = {U50_GEN_RECEIPT_TOP_KEYS(U50_LIST_ITEM) NULL};
static const char *const k_src[] = {U50_GEN_RECEIPT_KEYS_SOURCE_REVISIONS(U50_LIST_ITEM) NULL};
static const char *const k_spec[] = {U50_GEN_RECEIPT_KEYS_SPEC_REVISIONS(U50_LIST_ITEM) NULL};
static const char *const k_tools[] = {U50_GEN_RECEIPT_KEYS_TOOLS(U50_LIST_ITEM) NULL};
static const char *const k_vector[] = {U50_GEN_RECEIPT_KEYS_VECTOR(U50_LIST_ITEM) NULL};
static const char *const k_config[] = {U50_GEN_RECEIPT_KEYS_CONFIG(U50_LIST_ITEM) NULL};
static const char *const k_workload[] = {U50_GEN_RECEIPT_KEYS_WORKLOAD(U50_LIST_ITEM) NULL};
static const char *const k_exec[] = {U50_GEN_RECEIPT_KEYS_EXECUTION(U50_LIST_ITEM) NULL};
static const char *const k_corr[] = {U50_GEN_RECEIPT_KEYS_CORRECTNESS(U50_LIST_ITEM) NULL};
static const char *const k_meas[] = {U50_GEN_RECEIPT_KEYS_MEASUREMENTS(U50_LIST_ITEM) NULL};
static const char *const k_pass_board[] = {U50_GEN_PASS_PATHS_U50_BOARD(U50_LIST_ITEM) NULL};
static const char *const k_pass_emu[] = {U50_GEN_PASS_PATHS_FPGA_HARDWARE_EMULATION(U50_LIST_ITEM) NULL};
static const char *const k_art_board[] = {U50_GEN_PASS_ARTIFACTS_U50_BOARD(U50_LIST_ITEM) NULL};
static const char *const k_art_emu[] = {U50_GEN_PASS_ARTIFACTS_FPGA_HARDWARE_EMULATION(U50_LIST_ITEM) NULL};
static const char *const k_pass_all[] = {U50_GEN_PASS_PATHS_ALL(U50_LIST_ITEM) NULL};
static const char *const k_pass_linux[] = {U50_GEN_PASS_PATHS_LINUX_GUEST(U50_LIST_ITEM) NULL};
static const char *const k_art_linux[] = {U50_GEN_PASS_ARTIFACTS_LINUX_GUEST(U50_LIST_ITEM) NULL};
static const char *const k_art_linux_cf[] = {U50_GEN_PASS_CF_ARTIFACTS_LINUX_GUEST(U50_LIST_ITEM) NULL};
static const char *const k_numeric_envs[] = {U50_GEN_NUMERIC_ENVIRONMENTS(U50_LIST_ITEM) NULL};
#undef U50_LIST_ITEM

static u50_json_t *hexstr(uint64_t v) {
    char b[24];
    snprintf(b, sizeof(b), "0x%llx", (unsigned long long)v);
    return u50_jstr(b);
}

static u50_json_t *strornull(const char *s) { return s && *s ? u50_jstr(s) : u50_jnull(); }

/* A deployment bundle (fpga/u50/scripts/make_bundle.py) has no git checkout; the revisions it was made from are in
 * SOURCE_REVISIONS.json at its source root.  That file wins, because a bundle unpacked below some other checkout
 * would otherwise report that checkout's HEAD. */
static u50_json_t *bundle_revisions(const char *root) {
    char path[1100], err[160];
    uint8_t *buf;
    size_t len;
    snprintf(path, sizeof(path), "%s/SOURCE_REVISIONS.json", root);
    if (u50_read_file(path, &buf, &len) != U50_OK) return NULL;
    u50_json_t *j = u50_json_parse((const char *)buf, len, err, sizeof(err));
    free(buf);
    return j ? j : u50_jobj(); /* an unreadable file never falls back to git */
}

static u50_json_t *hex_or_null(const u50_json_t *j, const char *key, size_t digits) {
    const char *v = u50_jgetstr(j, key);
    return v && strlen(v) == digits && strspn(v, "0123456789abcdef") == digits ? u50_jstr(v) : u50_jnull();
}

/* ---------------- skeleton ---------------- */
u50_json_t *u50_receipt_new(const u50_receipt_in_t *in) {
    u50_json_t *r = u50_jobj();
    char ts[32], run_id[64], rnd[9];
    uint8_t b[4];
    u50_utc_iso(in->start_ns, ts);
    uint32_t salt = u50_crc32((uint32_t)getpid(), &in->start_ns, sizeof(in->start_ns));
    u50_wr32le(b, salt);
    u50_hex(b, 4, rnd);
    snprintf(run_id, sizeof(run_id), "%.4s%.2s%.2sT%.2s%.2s%.2sZ-%s", ts, ts + 5, ts + 8, ts + 11, ts + 14, ts + 17, rnd);
    for (const char *const *k = k_top; *k; k++) u50_jset(r, *k, u50_jnull());
    u50_jset(r, "schema_version", u50_jstr(U50_GEN_RESULT_SCHEMA_VERSION));
    u50_jset(r, "run_id", u50_jstr(run_id));
    u50_jset(r, "test_id", u50_jstr(in->test_id));
    u50_jset(r, "timestamp_utc", u50_jstr(ts));
    int mock_sel = in->selector && strncmp(in->selector, "mock", 4) == 0;
    u50_jset(r, "runtime_mode", u50_jstr(in->runtime_mode ? in->runtime_mode : "none"));
    u50_jset(r, "status", u50_jstr("NOT_RUN"));
    u50_jset(r, "environment", u50_jstr(mock_sel ? "build_only" : "u50_board"));
    u50_jset(r, "classification", u50_jstr("DIAGNOSTIC_BRINGUP"));
    u50_jset(r, "architecture", u50_jstr("x86_64"));
    u50_jset(r, "backend_id", u50_jstr("none"));
    u50_jset(r, "build_profile", u50_jstr("none"));
    u50_jset(r, "variant", u50_jstr("none"));
    u50_jset(r, "cell_id", u50_jstr("none/none"));
    fill_obj(r, "source_revisions", k_src);
    fill_obj(r, "spec_revisions", k_spec);
    fill_obj(r, "tools", k_tools);
    fill_obj(r, "vector", k_vector);
    fill_obj(r, "config", k_config);
    fill_obj(r, "workload", k_workload);
    fill_obj(r, "execution", k_exec);
    fill_obj(r, "correctness", k_corr);
    fill_obj(r, "measurements", k_meas);
    u50_jset(r, "artifacts", u50_jarr());
    u50_jset(r, "blockers", u50_jarr());

    const char *root = u50_repo_root();
    static const char *const a_head[] = {"rev-parse", "HEAD", NULL};
    static const char *const a_cy[] = {"ls-tree", "HEAD", "--", "3rdparty/chipyard", NULL};
    static const char *const a_boom[] = {"ls-tree", "HEAD", "--", "generators/boom", NULL};
    char cy[1100];
    snprintf(cy, sizeof(cy), "%s/3rdparty/chipyard", root);
    u50_json_t *rev = bundle_revisions(root);
    u50_jsetpath(r, "source_revisions.parent", rev ? hex_or_null(rev, "parent", 40) : git_sha(root, a_head));
    u50_jsetpath(r, "source_revisions.chipyard", rev ? hex_or_null(rev, "chipyard", 40) : git_sha(root, a_cy));
    u50_jsetpath(r, "source_revisions.ocelot", rev ? hex_or_null(rev, "ocelot", 40) : git_sha(cy, a_boom));
    u50_jsetpath(r, "spec_revisions.interface_registry_version", u50_jstr(CF_REGISTRY_VERSION));
    u50_jsetpath(r, "spec_revisions.interface_registry_sha256", u50_jstr(CF_REGISTRY_SHA256));
    u50_jsetpath(r, "spec_revisions.specs_sha256", rev ? hex_or_null(rev, "specs_sha256", 64) : specs_sha256(root));
    u50_json_free(rev);
    struct utsname un;
    char os[300];
    if (uname(&un) == 0) {
        snprintf(os, sizeof(os), "%s %s", un.sysname, un.release);
        u50_jsetpath(r, "tools.host_os", u50_jstr(os));
    }
#ifdef __VERSION__
    u50_jsetpath(r, "tools.host_compiler", u50_jstr("gcc " __VERSION__));
#endif
    u50_jsetpath(r, "vector.VLEN_bits", u50_jint(0));
    u50_jsetpath(r, "vector.vlenb", u50_jint(0));
    u50_jsetpath(r, "vector.isa_flags", u50_jstr(CF_GUEST_MARCH));
    u50_jsetpath(r, "config.l2_ways", u50_jint(U50_GEN_SPM_L2_WAYS));
    u50_jsetpath(r, "config.memory_map", u50_jstr(U50_GEN_MEMORY_MAP_ID));
    u50_json_t *argv = u50_jarr();
    for (int i = 0; i < in->argc; i++) u50_jpush(argv, u50_jstr(in->argv[i]));
    u50_jsetpath(r, "execution.argv", argv);
    char cwd[1024];
    u50_jsetpath(r, "execution.cwd", getcwd(cwd, sizeof(cwd)) ? u50_jstr(cwd) : u50_jnull());
    u50_jsetpath(r, "execution.timeout_s", in->timeout_s >= 0 ? u50_jnum(in->timeout_s) : u50_jnull());
    u50_jsetpath(r, "execution.start_utc", u50_jstr(ts));
    u50_jsetpath(r, "execution.end_utc", u50_jstr(ts));
    u50_jsetpath(r, "correctness.verdict", u50_jstr("NOT_RUN"));
    if (in->repetition_index >= 0) u50_jsetpath(r, "measurements.repetition_index", u50_jint(in->repetition_index));
    u50_jsetpath(r, "host.tool", u50_jstr(in->tool));
    u50_jsetpath(r, "host.library_version", u50_jstr(U50_HOST_LIB_VERSION));
    u50_jsetpath(r, "host.selector", strornull(in->selector));
    u50_jsetpath(r, "host.backend", u50_jstr(mock_sel ? "mock" : "xrt"));
    u50_jsetpath(r, "host.hreg_map", u50_jstr(U50_GEN_HREG_MAP_ID));
    return r;
}

/* ---------------- device / run ---------------- */
void u50_receipt_set_device(u50_json_t *r, u50_device_t *d, const char *selector) {
    (void)selector;
    if (!d) return;
    const cf_device_caps_t *c = &d->caps;
    const u50_guest_info_t *g = &d->guest;
    const u50_profile_t *p = g->loaded && g->hardware_profile_id[0] ? u50_profile_by_id(g->hardware_profile_id)
                                                                     : (c->programmed ? u50_profile_by_code(c->hardware_profile_code) : NULL);
    int mock = d->backend == U50_BACKEND_MOCK;
    u50_jset(r, "environment", u50_jstr(d->board.environment[0] ? d->board.environment : "u50_board"));
    u50_jsetpath(r, "host.backend", u50_jstr(mock ? "mock" : "xrt"));
    if (p) {
        const char *variant = !p->cf ? "BL" : g->loaded && g->boot_mode == (int)CF_BOOT_MODE_LINUX_CF_DISABLED ? "CF-OFF" : "CF-ON";
        char cell[96];
        u50_jset(r, "build_profile", u50_jstr(p->id));
        u50_jset(r, "variant", u50_jstr(variant));
        snprintf(cell, sizeof(cell), "%s/%s", p->id, variant);
        u50_jset(r, "cell_id", u50_jstr(cell));
        u50_jset(r, "architecture", u50_jstr("riscv64"));
        u50_jset(r, "backend_id", u50_jstr(p->cf ? "riscv_rvv_cacheflex" : "riscv_rvv_baseline"));
        u50_jset(r, "classification", u50_jstr(mock || p->vlen_bits <= 256 ? "DIAGNOSTIC_BRINGUP" : "PROJECT_EXTENSION"));
        u50_jsetpath(r, "vector.VLEN_bits", u50_jint(p->vlen_bits));
        u50_jsetpath(r, "vector.vlenb", u50_jint(p->vlenb));
    }
    if (mock) u50_jsetpath(r, "tools.simulator", u50_jstr("u50-host mock " U50_GEN_HREG_MAP_ID " register/DMA model"));
    u50_jsetpath(r, "tools.vivado_xrt", strornull(c->xrt_version));
    u50_json_t *dev = u50_jobj();
    u50_jset(dev, "programmed", u50_jbool(c->programmed));
    u50_jset(dev, "device_id", hexstr(c->device_id));
    u50_jset(dev, "abi_version", hexstr(c->abi_version));
    u50_jset(dev, "capabilities", hexstr(c->capabilities));
    u50_jset(dev, "vlen_bits", u50_jint(c->vlen_bits));
    u50_jset(dev, "vlenb", u50_jint(c->vlenb));
    u50_jset(dev, "hardware_profile_id", strornull(c->hardware_profile_id));
    u50_jset(dev, "host_reg_base", hexstr(c->host_reg_base));
    u50_jset(dev, "dram_base", hexstr(c->dram_base));
    u50_jset(dev, "dram_size", hexstr(c->dram_size));
    u50_jset(dev, "sku", strornull(c->sku));
    u50_jset(dev, "serial", strornull(c->serial));
    u50_jset(dev, "pcie_bdf", strornull(c->pcie_bdf));
    u50_jset(dev, "shell", strornull(c->shell));
    u50_jset(dev, "image_sha256", strornull(c->image_sha256));
    uint32_t st;
    if (c->programmed && u50_reg_rd(d, CF_HREG_STATUS, &st) == U50_OK) {
        u50_jset(dev, "status", hexstr(st));
        u50_jset(dev, "hbm_ready", u50_jbool((st & CF_HREG_STATUS_HBM_READY) != 0));
    }
    u50_jsetpath(r, "host.device", dev);
    if (!mock) { /* real board identity only; the mock never fills config.board */
        u50_jsetpath(r, "config.board.sku", strornull(c->sku));
        u50_jsetpath(r, "config.board.serial", strornull(c->serial));
        u50_jsetpath(r, "config.board.pcie_bdf", strornull(c->pcie_bdf));
        u50_jsetpath(r, "config.board.shell_version", strornull(c->shell));
        u50_jsetpath(r, "config.board.xrt_version", strornull(c->xrt_version));
        u50_jsetpath(r, "config.board.bitstream_sha256", strornull(c->image_sha256));
        u50_jsetpath(r, "config.board.guest_image_sha256", strornull(g->loaded ? g->binary_sha256 : NULL));
    }
    if (g->loaded) {
        /* SHA-256 of every staged input (VERIFICATION_SPEC section 6 linux_guest / HREG-13) */
        int lnx = g->boot_mode != (int)CF_BOOT_MODE_BARE_METAL;
        static const struct {
            size_t off;
            const char *kind, *desc;
        } ins[] = {
            {offsetof(u50_guest_info_t, manifest_path), NULL, "FW-MANIFEST-1 image / boot manifest"},
            {offsetof(u50_guest_info_t, elf_path), "guest_elf", "guest ELF (bare metal) or staged user ELF (Linux)"},
            {offsetof(u50_guest_info_t, opensbi_path), "opensbi", "OpenSBI firmware staged at LINUX_OPENSBI"},
            {offsetof(u50_guest_info_t, kernel_path), "linux_image", "Linux kernel Image staged at LINUX_KERNEL"},
            {offsetof(u50_guest_info_t, dtb_path), "dtb", "device tree blob staged at LINUX_DTB"},
            {offsetof(u50_guest_info_t, initramfs_path), "initramfs", "initramfs staged at LINUX_INITRAMFS"},
        };
        for (size_t i = 0; i < sizeof(ins) / sizeof(ins[0]); i++) {
            const char *path = (const char *)g + ins[i].off;
            if (*path)
                u50_receipt_add_artifact(r, path, ins[i].kind ? ins[i].kind : lnx ? "boot_manifest" : "image_manifest",
                                         ins[i].desc);
        }
        u50_jsetpath(r, "workload.binary_sha256", strornull(g->binary_sha256));
        u50_json_t *gi = u50_jobj();
        u50_jset(gi, "boot_mode", u50_jstr(g->boot_mode_name));
        u50_jset(gi, "manifest_validated", u50_jbool(g->manifest_validated));
        u50_jset(gi, "hardware_profile_id", u50_jstr(g->hardware_profile_id));
        u50_jset(gi, "entry", hexstr(g->entry));
        u50_jset(gi, "image_gpa", hexstr(g->image_gpa));
        u50_jset(gi, "image_size", hexstr(g->image_size));
        u50_jset(gi, "image_sha256", strornull(g->image_sha256));
        u50_jset(gi, "source_sha", strornull(g->source_sha));
        u50_jset(gi, "build_id", strornull(g->build_id));
        u50_jsetpath(r, "host.guest", gi);
        if (g->boot_mode != (int)CF_BOOT_MODE_BARE_METAL) {
            u50_jsetpath(r, "config.linux.boot_mode", u50_jstr(g->boot_mode_name));
            u50_jsetpath(r, "config.linux.opensbi_sha256", strornull(g->opensbi_sha256));
            u50_jsetpath(r, "config.linux.image_sha256", strornull(g->kernel_sha256));
            u50_jsetpath(r, "config.linux.dtb_sha256", strornull(g->dtb_sha256));
            u50_jsetpath(r, "config.linux.initramfs_sha256", strornull(g->initramfs_sha256));
            u50_jsetpath(r, "config.linux.elf_sha256", strornull(g->elf_sha256));
            u50_jsetpath(r, "config.linux.opensbi_gpa", hexstr(g->opensbi_gpa));
            u50_jsetpath(r, "config.linux.opensbi_size", hexstr(g->opensbi_size));
            u50_jsetpath(r, "config.linux.kernel_gpa", hexstr(g->kernel_gpa));
            u50_jsetpath(r, "config.linux.kernel_size", hexstr(g->kernel_size));
            u50_jsetpath(r, "config.linux.initramfs_gpa", hexstr(g->initramfs_gpa));
            u50_jsetpath(r, "config.linux.initramfs_size", hexstr(g->initramfs_size));
            u50_jsetpath(r, "config.linux.dtb_gpa", hexstr(g->dtb_gpa));
            u50_jsetpath(r, "config.linux.dtb_size", hexstr(g->dtb_size));
            u50_jsetpath(r, "config.linux.pid1_ready_marker", u50_jstr(g->pid1_marker));
        }
    }
    const u50_dma_event_t *ev;
    uint64_t total;
    size_t n = u50_dma_log(d, &ev, &total);
    u50_json_t *log = u50_jarr();
    for (size_t i = 0; i < n; i++) {
        const u50_dma_event_t *e = &ev[(total - n + i) % U50_DMA_LOG_MAX];
        u50_json_t *o = u50_jobj();
        u50_jset(o, "dir", u50_jstr(e->dir));
        u50_jset(o, "gpa", hexstr(e->gpa));
        u50_jset(o, "size", u50_jint((int64_t)e->size));
        u50_jset(o, "hbm_pc", u50_jint(e->hbm_pc));
        u50_jset(o, "bo", u50_jint(e->bo));
        u50_jset(o, "bo_offset", hexstr(e->bo_offset));
        u50_jset(o, "axi", u50_jstr(e->axi));
        u50_jset(o, "reason", u50_jstr(e->reason));
        u50_jpush(log, o);
    }
    u50_jsetpath(r, "host.dma_events_total", u50_jint((int64_t)total));
    u50_jsetpath(r, "host.dma_log", log);
    u50_jsetpath(r, "host.dma_seconds", u50_jnum(d->dma_seconds));
    if (d->backend != U50_BACKEND_MOCK) u50_jsetpath(r, "measurements.host_transfer_s", u50_jnum(d->dma_seconds));
}

static const char *hreg_err_name(uint32_t e) {
    switch (e) {
    case CF_HREG_ERR_OK: return "OK";
    case CF_HREG_ERR_ILLEGAL_CMD_STATE: return "ILLEGAL_CMD_STATE";
    case CF_HREG_ERR_BAD_IMAGE_BOUNDS: return "BAD_IMAGE_BOUNDS";
    case CF_HREG_ERR_HBM_AXI_ERROR: return "HBM_AXI_ERROR";
    case CF_HREG_ERR_GUEST_TRAP: return "GUEST_TRAP";
    case CF_HREG_ERR_TIMEOUT: return "TIMEOUT";
    case CF_HREG_ERR_SPM_OWNER_FAULT: return "SPM_OWNER_FAULT";
    case CF_HREG_ERR_OUTPUT_CHECK_FAIL: return "OUTPUT_CHECK_FAIL";
    case CF_HREG_ERR_ABI_VLEN_MISMATCH: return "ABI_VLEN_MISMATCH";
    default: return "UNKNOWN";
    }
}

static const char *finer_source(const u50_device_t *d, const u50_run_info_t *ri) {
    if (ri->guest_telemetry) return "guest_mailbox_telemetry";
    if (d && !(d->caps.capabilities & CF_HREG_CAP_CACHEFLEX_SPM)) return "no_cacheflex_spm_capability";
    return NULL;
}

static u50_json_t *finer_counter(const u50_device_t *d, const u50_run_info_t *ri, uint64_t v) {
    const char *src = finer_source(d, ri);
    if (!src) return u50_jnull();
    return u50_jint(ri->guest_telemetry ? (int64_t)v : 0);
}

/* The caller says this run uses no SPM: on a CacheFlex card its variant is then CF-OFF (CacheFlex RTL present, 0 SPM;
 * BENCHMARK_PERF_SPEC.md section 1).  It is a declaration, not a guess from the counters, so a CacheFlex workload that
 * wrongly used no SPM still fails the counter rule, and so does a declared run that did use it. */
void u50_receipt_set_spm_unused(u50_json_t *r) {
    const char *v = u50_jgetstr(r, "variant"), *id = u50_jgetstr(r, "build_profile");
    char cell[96];
    if (!v || strcmp(v, "CF-ON") != 0) return;
    snprintf(cell, sizeof(cell), "%s/CF-OFF", id ? id : "none");
    u50_jset(r, "variant", u50_jstr("CF-OFF"));
    u50_jset(r, "cell_id", u50_jstr(cell));
}

void u50_receipt_set_run(u50_json_t *r, u50_device_t *d, const u50_run_info_t *ri) {
    char ts[32];
    if (!ri) return;
    u50_json_t *o = u50_jobj();
    u50_jset(o, "rc", u50_jstr(u50_errname(ri->rc)));
    u50_jset(o, "launched", u50_jbool(ri->launched));
    u50_jset(o, "interrupted", u50_jbool(ri->interrupted));
    u50_jset(o, "timed_out",
             u50_jstr(ri->timed_out == 1 ? "device_watchdog" :
                      ri->timed_out == 2 ? "host_wall_clock" :
                      ri->timed_out == 3 ? "heartbeat_stall" : "no"));
    u50_jset(o, "status_reg", hexstr(ri->status));
    u50_jset(o, "device_error_code", u50_jint(ri->device_error));
    u50_jset(o, "device_error_name", u50_jstr(hreg_err_name(ri->device_error)));
    u50_jset(o, "irq_status", hexstr(ri->irq_status));
    u50_jset(o, "fault_pc", hexstr(ri->fault_pc));
    u50_jset(o, "entry", hexstr(ri->entry));
    u50_jset(o, "image_gpa", hexstr(ri->image_gpa));
    u50_jset(o, "image_size", hexstr(ri->image_size));
    u50_jset(o, "result_gpa", hexstr(ri->result_gpa));
    u50_jset(o, "result_size", hexstr(ri->result_size));
    u50_jset(o, "timeout_cycles", u50_jint(ri->timeout_cycles));
    u50_jset(o, "heartbeat_stall_window_ms", u50_jint((int64_t)ri->heartbeat_stall_window_ms));
    if (ri->timed_out == 3) {
        u50_json_t *hs = u50_jobj();
        u50_jset(hs, "frozen_heartbeat", hexstr(ri->heartbeat_frozen));
        u50_jset(hs, "stall_ms", u50_jint((int64_t)ri->heartbeat_stall_elapsed_ms));
        u50_jset(hs, "stall_window_ms", u50_jint((int64_t)ri->heartbeat_stall_window_ms));
        u50_jset(hs, "status_at_stall", hexstr(ri->heartbeat_stall_status));
        u50_jset(hs, "fault_pc", hexstr(ri->fault_pc));
        u50_jset(hs, "elapsed_s", u50_jnum(ri->duration_s));
        u50_jset(hs, "cycles", u50_jint((int64_t)ri->counters.cycle));
        u50_jset(hs, "heartbeat_delta", u50_jint(ri->counters.heartbeat));
        u50_jset(o, "heartbeat_stall", hs);
    }
    u50_jset(o, "run_token", u50_jint(ri->run_token));
    u50_jset(o, "run_token_echo", u50_jint(ri->run_token_echo));
    u50_jset(o, "result_crc32_device", hexstr(ri->result_checksum));
    u50_jset(o, "recovery", strornull(ri->recovery));
    u50_jset(o, "detail", strornull(ri->detail));
    u50_json_t *mb = u50_jobj();
    u50_jset(mb, "state", u50_jint(ri->mb_state));
    u50_jset(mb, "exit_code", u50_jint(ri->mb_exit_code));
    u50_jset(mb, "vlen_bits", u50_jint(ri->mb_vlen_bits));
    u50_jset(mb, "vlenb", u50_jint(ri->mb_vlenb));
    u50_jset(mb, "hardware_profile_code", hexstr(ri->mb_profile_code));
    u50_jset(mb, "boot_mode", u50_jint(ri->mb_boot_mode));
    u50_jset(mb, "mcause", hexstr(ri->mb_mcause));
    u50_jset(mb, "mepc", hexstr(ri->mb_mepc));
    u50_jset(mb, "mtval", hexstr(ri->mb_mtval));
    u50_jset(o, "mailbox", mb);
    u50_json_t *con = u50_jobj();
    u50_jset(con, "bytes", u50_jint((int64_t)ri->console_bytes));
    u50_jset(con, "dropped", u50_jint((int64_t)ri->console_dropped));
    u50_jset(con, "kernel_banner_seen", u50_jbool(ri->kernel_banner_seen));
    u50_jset(con, "pid1_seen", u50_jbool(ri->pid1_seen));
    u50_jset(con, "panic_seen", u50_jbool(ri->panic_seen));
    u50_jset(con, "spm_enabled_seen", u50_jbool(ri->spm_enabled_seen));
    u50_jset(o, "console", con);
    u50_jset(o, "guest_telemetry", u50_jbool(ri->guest_telemetry));
    u50_jset(o, "linux_handoff_published", u50_jbool(ri->linux_handoff));
    u50_jsetpath(r, "host.run", o);
    if (ri->launched) {
        const cf_counter_snapshot_t *c = &ri->counters;
        u50_json_t *k = u50_jobj();
        u50_jset(k, "cycle", u50_jint((int64_t)c->cycle));
        u50_jset(k, "spm_reads", u50_jint((int64_t)c->spm_reads));
        u50_jset(k, "spm_writes", u50_jint((int64_t)c->spm_writes));
        u50_jset(k, "hbm_bytes", u50_jint((int64_t)c->hbm_bytes));
        u50_jset(k, "heartbeat", u50_jint(c->heartbeat));
        u50_jset(k, "spm_bridge_ops", finer_counter(d, ri, ri->spm_bridge_ops));
        u50_jset(k, "spm_lsq_ops", finer_counter(d, ri, ri->spm_lsq_ops));
        u50_jset(k, "finer_counter_source", strornull(finer_source(d, ri)));
        u50_jset(k, "consistent", u50_jbool(c->consistent));
        u50_jset(k, "duration_s", u50_jnum(ri->duration_s));
        u50_jset(o, "counters", k);
    }
    if (ri->start_ns) {
        u50_utc_iso(ri->start_ns, ts);
        u50_jset(o, "start_utc", u50_jstr(ts));
    }
    /* The mock's counters and clock are modelled, not measured: they stay under host.run only. */
    if (d && d->backend == U50_BACKEND_MOCK) return;
    if (ri->launched) {
        const cf_counter_snapshot_t *c = &ri->counters;
        u50_jsetpath(r, "measurements.cycles", u50_jint((int64_t)c->cycle));
        u50_jsetpath(r, "measurements.duration_s", u50_jnum(ri->duration_s));
        u50_jsetpath(r, "measurements.counters.cycle", u50_jint((int64_t)c->cycle));
        u50_jsetpath(r, "measurements.counters.spm_reads", u50_jint((int64_t)c->spm_reads));
        u50_jsetpath(r, "measurements.counters.spm_writes", u50_jint((int64_t)c->spm_writes));
        u50_jsetpath(r, "measurements.counters.hbm_bytes", u50_jint((int64_t)c->hbm_bytes));
        u50_jsetpath(r, "measurements.counters.heartbeat", u50_jint(c->heartbeat));
        /* HREG-MAP-1 has no bridge / LSQ counters: they come from the CFGT guest telemetry block every
         * guest on a CacheFlex-capable card must publish before DONE, are 0 on a card without the
         * CacheFlex SPM capability, and are null when the block is missing / invalid (fails closed). */
        u50_jsetpath(r, "measurements.counters.spm_bridge_ops", finer_counter(d, ri, ri->spm_bridge_ops));
        u50_jsetpath(r, "measurements.counters.spm_lsq_ops", finer_counter(d, ri, ri->spm_lsq_ops));
        u50_jsetpath(r, "measurements.counters.snapshot_consistent", u50_jbool(c->consistent));
        u50_jsetpath(r, "measurements.hbm_telemetry.hbm_bytes", u50_jint((int64_t)c->hbm_bytes));
        u50_jsetpath(r, "measurements.hbm_telemetry.hbm_ready",
                     u50_jbool((ri->status & CF_HREG_STATUS_HBM_READY) != 0));
        /* measured core clock = CYCLE delta / host wall time (XRT only; the mock clock is modelled) */
        if (d && d->backend == U50_BACKEND_XRT && ri->duration_s > 0 && c->cycle)
            u50_jsetpath(r, "measurements.clock_hz_measured", u50_jnum((double)c->cycle / ri->duration_s));
    }
    u50_jsetpath(r, "measurements.host_transfer_s", u50_jnum(ri->host_transfer_s));
}

void u50_receipt_set_handoff(u50_json_t *r, const u50_handoff_t *h) {
    char hx[32];
    u50_json_t *o = u50_jobj(), *list = u50_jarr();
    u50_jset(o, "verdict", u50_jstr(u50_handoff_ok(h) ? "PASS" : "FAIL"));
    if (h->detail[0]) u50_jset(o, "detail", u50_jstr(h->detail));
    snprintf(hx, sizeof(hx), "0x%016llx", (unsigned long long)h->seed);
    u50_jset(o, "seed", u50_jstr(hx));
    snprintf(hx, sizeof(hx), "0x%llx", (unsigned long long)(CF_MM_HOST_SHARED_BASE + U50_HO_HOST_CTL));
    u50_jset(o, "gpa", u50_jstr(hx));
    u50_jset(o, "rounds_requested", u50_jint(h->rounds));
    u50_jset(o, "rounds_done", u50_jint(h->done));
    u50_jset(o, "guest_said_bye", u50_jbool(h->bye));
    u50_jset(o, "guards_intact", u50_jbool(h->guards_intact));
    for (uint32_t i = 0; i < h->nlog; i++) {
        const u50_ho_round_t *x = &h->log[i];
        u50_json_t *e = u50_jobj();
        u50_jset(e, "round", u50_jint(x->round));
        u50_jset(e, "bytes", u50_jint(x->bytes));
        u50_jset(e, "warm", u50_jbool(x->warm));
        u50_jset(e, "stale_lines", u50_jint(x->stale));
        u50_jset(e, "h2g_sha256", u50_jstr(x->h2g_sha));
        u50_jset(e, "guest_h2g_sha256", u50_jstr(x->guest_h2g_sha));
        u50_jset(e, "g2h_sha256", u50_jstr(x->g2h_sha));
        u50_jset(e, "guest_g2h_sha256", u50_jstr(x->guest_g2h_sha));
        u50_jset(e, "reply_matches", u50_jbool(x->reply_matches));
        u50_jpush(list, e);
    }
    u50_jset(o, "rounds", list);
    u50_jsetpath(r, "host.handoff", o);
}

void u50_receipt_set_telemetry(u50_json_t *r, const u50_telemetry_t *t, int rc) {
    u50_json_t *o = u50_jobj();
    u50_jset(o, "rc", u50_jstr(u50_errname(rc)));
    u50_jset(o, "valid", u50_jbool(t && t->valid));
    if (t && t->valid) {
        u50_jset(o, "fpga_temp_c", u50_jnum(t->fpga_temp_c));
        u50_jset(o, "hbm_temp_c", u50_jnum(t->hbm_temp_c));
        u50_jset(o, "board_power_w", u50_jnum(t->board_power_w));
        u50_jset(o, "throttling", u50_jbool(t->throttling));
        u50_jset(o, "airflow_ok", u50_jbool(t->airflow_ok));
        u50_jset(o, "source", u50_jstr(t->source));
    }
    if (t) {
        u50_jset(o, "power_limit_w", u50_jnum(t->power_limit_w));
        u50_jset(o, "temp_limit_c", u50_jnum(t->temp_limit_c));
    }
    u50_jsetpath(r, "host.telemetry", o);
    /* Only card sensors become measurements; modelled mock values stay under host.telemetry. */
    if (t && t->valid && strcmp(t->source, "mock") != 0) {
        u50_jsetpath(r, "measurements.power_w", u50_jnum(t->board_power_w));
        u50_jsetpath(r, "measurements.thermal_status",
                     u50_jstr(rc == U50_OK ? "OK" : rc == U50_E_THERMAL ? "LIMIT" : "UNKNOWN"));
    }
}

void u50_receipt_add_blocker(u50_json_t *r, const char *reason, const char *prereq, const char *evidence,
                             const char *next_action) {
    u50_json_t *b = u50_jobj();
    u50_jset(b, "reason", u50_jstr(reason && *reason ? reason : "unspecified"));
    u50_jset(b, "prerequisite", u50_jstr(prereq && *prereq ? prereq : "unspecified"));
    u50_jset(b, "evidence", u50_jstr(evidence && *evidence ? evidence : "unspecified"));
    u50_jset(b, "next_action", u50_jstr(next_action && *next_action ? next_action : "unspecified"));
    u50_jpush(u50_jget(r, "blockers"), b);
}

int u50_receipt_add_artifact(u50_json_t *r, const char *path, const char *kind, const char *description) {
    char sha[65], abs[4096];
    if (u50_sha256_file(path, sha) != U50_OK) return U50_E_IO;
    const char *p = realpath(path, abs) ? abs : path;
    u50_json_t *arts = u50_jget(r, "artifacts");
    for (size_t i = 0; arts && i < arts->n; i++) { /* same file and kind: refresh the hash only */
        const char *ap = u50_jgetstr(arts->items[i], "path"), *ak = u50_jgetstr(arts->items[i], "kind");
        if (ap && ak && !strcmp(ap, p) && !strcmp(ak, kind)) {
            u50_jset(arts->items[i], "sha256", u50_jstr(sha));
            return U50_OK;
        }
    }
    u50_json_t *a = u50_jobj();
    u50_jset(a, "path", u50_jstr(p));
    u50_jset(a, "sha256", u50_jstr(sha));
    u50_jset(a, "kind", u50_jstr(kind));
    u50_jset(a, "description", u50_jstr(description));
    u50_jpush(u50_jget(r, "artifacts"), a);
    return U50_OK;
}

/* ---------------- status policy ---------------- */
static int present(const u50_json_t *v) {
    if (!v || v->type == U50_J_NULL) return 0;
    if ((v->type == U50_J_STR && !*v->s) || ((v->type == U50_J_ARR || v->type == U50_J_OBJ) && v->n == 0)) return 0;
    return 1;
}

static int has_artifact(const u50_json_t *r, const char *kind) {
    const u50_json_t *a = u50_jget(r, "artifacts");
    for (size_t i = 0; a && i < a->n; i++) {
        const char *k = u50_jgetstr(a->items[i], "kind");
        if (k && strcmp(k, kind) == 0) return 1;
    }
    return 0;
}

static void add_missing(const char *what, char *missing, size_t len, size_t *n) {
    if (*n) strncat(missing, ", ", len - strlen(missing) - 1);
    strncat(missing, what, len - strlen(missing) - 1);
    (*n)++;
}

static void need(const u50_json_t *r, const char *path, char *missing, size_t len, size_t *n) {
    if (!present(u50_jpath(r, path))) add_missing(path, missing, len, n);
}

static void need_art(const u50_json_t *r, const char *kind, char *missing, size_t len, size_t *n) {
    char tmp[96];
    if (has_artifact(r, kind)) return;
    snprintf(tmp, sizeof(tmp), "artifact:%s", kind);
    add_missing(tmp, missing, len, n);
}

size_t u50_receipt_missing_evidence(const u50_json_t *r, char *missing, size_t len) {
    size_t n = 0;
    const char *env = u50_jgetstr(r, "environment"), *mode = u50_jgetstr(r, "runtime_mode");
    const char *variant = u50_jgetstr(r, "variant");
    int cf = variant && strncmp(variant, "CF", 2) == 0 && strcmp(variant, "CF-OFF") != 0;
    missing[0] = 0;
    if (!env) return 1;
    for (const char *const *k = k_pass_all; *k; k++) need(r, *k, missing, len, &n);
    static const char *const revs[] = {"source_revisions.parent", "source_revisions.chipyard", "source_revisions.ocelot", NULL};
    for (const char *const *k = revs; *k; k++) need(r, *k, missing, len, &n);
    const char *const *paths = strcmp(env, "u50_board") == 0 ? k_pass_board
                               : strcmp(env, "fpga_hardware_emulation") == 0 ? k_pass_emu : NULL;
    const char *const *arts = strcmp(env, "u50_board") == 0 ? k_art_board
                              : strcmp(env, "fpga_hardware_emulation") == 0 ? k_art_emu : NULL;
    if (!paths) {
        need(r, "environment.supported_by_host_cli", missing, len, &n);
        return n;
    }
    for (const char *const *k = paths; *k; k++) need(r, *k, missing, len, &n);
    for (const char *const *k = arts; *k; k++) need_art(r, *k, missing, len, &n);
    if (mode && strcmp(mode, "linux_guest") == 0) {
        for (const char *const *k = k_pass_linux; *k; k++) need(r, *k, missing, len, &n);
        for (const char *const *k = k_art_linux; *k; k++) need_art(r, *k, missing, len, &n);
        if (cf)
            for (const char *const *k = k_art_linux_cf; *k; k++) need_art(r, *k, missing, len, &n);
    }
    const u50_json_t *arts_v = u50_jget(r, "artifacts");
    if (!arts_v || arts_v->type != U50_J_ARR || arts_v->n == 0) need(r, "artifacts", missing, len, &n);
    for (const char *const *k = k_numeric_envs; *k; k++) {
        if (strcmp(*k, env) != 0) continue;
        static const char *const num[] = {"correctness.tolerances", "correctness.norm_error", "correctness.atol",
                                          "correctness.rtol", "workload.shape", NULL};
        for (const char *const *q = num; *q; q++) need(r, *q, missing, len, &n);
    }
    if (variant && (cf || strncmp(variant, "BL", 2) == 0 || strcmp(variant, "CF-OFF") == 0)) {
        static const char *const ctr[] = {"measurements.counters.spm_reads", "measurements.counters.spm_writes",
                                          "measurements.counters.spm_bridge_ops", NULL};
        size_t before = n;
        int used = 0;
        for (const char *const *q = ctr; *q; q++) {
            need(r, *q, missing, len, &n);
            const u50_json_t *v = u50_jpath(r, *q);
            if (v && v->type == U50_J_NUM && v->num > 0) used = 1;
        }
        if (n == before && used != cf) /* result_schema.pass_rules.cf_counter_rule */
            add_missing(cf ? "SPM activity of a CF-ON run" : "no SPM activity of a BL / CF-OFF run", missing, len, &n);
    }
    return n;
}

static int is_blocked_rc(int rc, int launched) {
    return rc == U50_E_BLOCKED || rc == U50_E_NODEV || rc == U50_E_LOCKED || rc == U50_E_TELEMETRY ||
           (rc == U50_E_THERMAL && !launched);
}

int u50_receipt_finalize(u50_json_t *r, const u50_outcome_t *o) {
    const char *status, *verdict = o->verdict ? o->verdict : "NOT_RUN";
    const char *backend = u50_jgetstr(u50_jget(r, "host"), "backend");
    const char *sel = u50_jgetstr(u50_jget(r, "host"), "selector");
    int mock = backend && strcmp(backend, "mock") == 0;
    char ev[512], missing[2048];
    snprintf(ev, sizeof(ev), "selector %s; host.backend=%s; %s", sel ? sel : "?", backend ? backend : "?",
             o->error && *o->error ? o->error : "no error");
    if (mock) {
        /* Mock runs are bring-up diagnostics, never hardware evidence: build_only / runtime_mode none /
         * DIAGNOSTIC_BRINGUP whatever the guest asked for (its mode is kept under host.*). */
        if (!u50_jget(u50_jget(r, "host"), "runtime_mode_requested")) {
            const char *mode = u50_jgetstr(r, "runtime_mode");
            u50_jsetpath(r, "host.runtime_mode_requested", u50_jstr(mode ? mode : "none"));
        }
        u50_jset(r, "runtime_mode", u50_jstr("none"));
        u50_jset(r, "environment", u50_jstr("build_only"));
        u50_jset(r, "classification", u50_jstr("DIAGNOSTIC_BRINGUP"));
    }
    if (o->rc == U50_OK) {
        if (strcmp(verdict, "FAIL") == 0) {
            status = "FAIL";
        } else if (mock) {
            status = "BLOCKED";
            u50_receipt_add_blocker(r, "mock_device_only",
                                    "XRT hw_emu xclbin (fpga_hardware_emulation) or a physical Alveo U50 with XRT and "
                                    "a routed bitstream (u50_board); the mock is an HREG-MAP-1 register / DMA protocol "
                                    "model that executes no Ocelot/CacheFlex RTL",
                                    ev, "rerun with --device xrt:<BDF> on the U50 host once u50-route-* produces a "
                                        "bitstream");
        } else if (!o->is_test) {
            status = "NOT_RUN"; /* informational tool: no workload, no oracle */
        } else if (strcmp(verdict, "PASS") != 0) {
            status = "BLOCKED";
            u50_receipt_add_blocker(r, "no independent host oracle verdict (RESULT_CHECKSUM is diagnostic only)",
                                    "--expect-sha256 / --expect-file reference output for the workload", ev,
                                    "rerun u50-run with a reference output");
        } else if (!present(u50_jpath(r, "host.guest.manifest_validated")) ||
                   !u50_jpath(r, "host.guest.manifest_validated")->b) {
            status = "BLOCKED";
            u50_receipt_add_blocker(r, "raw guest image without FW-MANIFEST-1 validation (IC-001)",
                                    "guest ELF + image manifest", ev, "rerun with --elf and --manifest");
        } else if (u50_receipt_missing_evidence(r, missing, sizeof(missing))) {
            status = "BLOCKED";
            u50_receipt_add_blocker(r, "RESULT_SCHEMA PASS evidence incomplete", missing, ev,
                                    "collect the missing evidence and rerun; never report PASS without it");
        } else {
            status = "PASS";
        }
    } else if (o->rc == U50_E_UNSUPPORTED) {
        status = "UNSUPPORTED";
        u50_receipt_add_blocker(r, o->error && *o->error ? o->error : "operation unsupported",
                                "backend / register-map support for the operation", ev,
                                "use a backend or flow that implements the operation");
    } else if (is_blocked_rc(o->rc, o->launched)) {
        int no_hw = !mock && (o->rc == U50_E_BLOCKED || o->rc == U50_E_NODEV);
        status = "BLOCKED";
        u50_receipt_add_blocker(r, no_hw ? "mock_device_only" : o->error && *o->error ? o->error : u50_strerror(o->rc),
                                o->rc == U50_E_THERMAL || o->rc == U50_E_TELEMETRY
                                    ? "readable power / thermal telemetry below the 75 W card limit with adequate airflow"
                                    : "XRT runtime (XILINX_XRT) and a physical Alveo U50 (contracts/host_tools.json "
                                      "xrt / u50_card) with an unlocked device",
                                ev,
                                o->rc == U50_E_THERMAL || o->rc == U50_E_TELEMETRY
                                    ? "restore airflow / cooling and rerun"
                                    : "build host/ with U50_WITH_XRT=1 on the U50 host and rerun");
    } else if (o->rc == U50_E_INTERRUPTED && !o->launched) {
        status = "NOT_RUN";
    } else {
        status = "FAIL";
    }
    /* a launched run that failed never keeps an earlier oracle PASS (e.g. a bench cell aborted mid-way) */
    if (strcmp(status, "FAIL") == 0 && o->launched) verdict = "FAIL";
    u50_jset(r, "status", u50_jstr(status));
    u50_jsetpath(r, "correctness.verdict", u50_jstr(verdict));
    u50_jsetpath(r, "host.outcome", u50_jstr(u50_errname(o->rc)));
    u50_jsetpath(r, "host.error", strornull(o->error));
    int code = strcmp(status, "PASS") == 0 ? 0 : strcmp(status, "FAIL") == 0 ? 1 : 2;
    if (o->rc == U50_E_INTERRUPTED) code = 130;
    char ts[32];
    u50_utc_iso(u50_wall_ns(), ts);
    u50_jsetpath(r, "execution.end_utc", u50_jstr(ts));
    u50_jsetpath(r, "execution.exit_code", u50_jint(code));
    return code;
}

static int mkdirs(const char *path) {
    char tmp[4096];
    u50_strlcpy(tmp, path, sizeof(tmp));
    for (char *p = tmp + 1; *p; p++) {
        if (*p != '/') continue;
        *p = 0;
        if (mkdir(tmp, 0777) != 0 && errno != EEXIST) return U50_E_IO;
        *p = '/';
    }
    return mkdir(tmp, 0777) != 0 && errno != EEXIST ? U50_E_IO : U50_OK;
}

int u50_receipt_write_out_root(const u50_json_t *r, const char *out_root, char *path, size_t len) {
    const char *ts = u50_jgetstr(r, "timestamp_utc"), *rid = u50_jgetstr(r, "run_id"), *prof = u50_jgetstr(r, "build_profile");
    char dir[4096];
    snprintf(dir, sizeof(dir), "%s/%.10s/%s/%s", out_root, ts ? ts : "unknown", rid ? rid : "run", prof ? prof : "none");
    if (mkdirs(dir)) return U50_E_IO;
    snprintf(path, len, "%s/manifest.json", dir);
    char *s = u50_json_dump(r, 2);
    size_t l = strlen(s);
    FILE *f = fopen(path, "wb");
    int bad = !f || fwrite(s, 1, l, f) != l || fputc('\n', f) == EOF || fflush(f) != 0 || ferror(f);
    if (f && fclose(f) != 0) bad = 1;
    free(s);
    return bad ? U50_E_IO : U50_OK;
}
