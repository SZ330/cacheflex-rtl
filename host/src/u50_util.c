/* u50_util.c - SHA-256, CRC32, parsing, files, clocks and registry-profile lookup. */
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "u50_internal.h"

/* ---------------- SHA-256 (FIPS 180-4) ---------------- */
static const uint32_t K256[64] = {
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};

#define ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))

static void sha256_block(u50_sha256_t *s, const uint8_t *p) {
    uint32_t w[64], a, b, c, d, e, f, g, h;
    for (int i = 0; i < 16; i++)
        w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ROR(w[i - 15], 7) ^ ROR(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = ROR(w[i - 2], 17) ^ ROR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    a = s->h[0], b = s->h[1], c = s->h[2], d = s->h[3], e = s->h[4], f = s->h[5], g = s->h[6], h = s->h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t t1 = h + (ROR(e, 6) ^ ROR(e, 11) ^ ROR(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i];
        uint32_t t2 = (ROR(a, 2) ^ ROR(a, 13) ^ ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
        h = g, g = f, f = e, e = d + t1, d = c, c = b, b = a, a = t1 + t2;
    }
    s->h[0] += a, s->h[1] += b, s->h[2] += c, s->h[3] += d;
    s->h[4] += e, s->h[5] += f, s->h[6] += g, s->h[7] += h;
}

void u50_sha256_init(u50_sha256_t *s) {
    static const uint32_t iv[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                                   0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    memcpy(s->h, iv, sizeof(iv));
    s->len = 0;
    s->fill = 0;
}

void u50_sha256_update(u50_sha256_t *s, const void *data, size_t n) {
    const uint8_t *p = (const uint8_t *)data;
    s->len += n;
    while (n) {
        if (s->fill == 0 && n >= 64) {
            sha256_block(s, p);
            p += 64, n -= 64;
            continue;
        }
        size_t take = 64 - s->fill < n ? 64 - s->fill : n;
        memcpy(s->buf + s->fill, p, take);
        s->fill += take, p += take, n -= take;
        if (s->fill == 64) {
            sha256_block(s, s->buf);
            s->fill = 0;
        }
    }
}

void u50_sha256_final(u50_sha256_t *s, uint8_t out[32]) {
    uint64_t bits = s->len * 8;
    uint8_t pad = 0x80, zero = 0, lenbe[8];
    u50_sha256_update(s, &pad, 1);
    while (s->fill != 56) u50_sha256_update(s, &zero, 1);
    for (int i = 0; i < 8; i++) lenbe[i] = (uint8_t)(bits >> (56 - 8 * i));
    u50_sha256_update(s, lenbe, 8);
    for (int i = 0; i < 8; i++) {
        out[4 * i] = (uint8_t)(s->h[i] >> 24), out[4 * i + 1] = (uint8_t)(s->h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(s->h[i] >> 8), out[4 * i + 3] = (uint8_t)s->h[i];
    }
}

void u50_hex(const uint8_t *in, size_t n, char *out) {
    static const char *hx = "0123456789abcdef";
    for (size_t i = 0; i < n; i++) out[2 * i] = hx[in[i] >> 4], out[2 * i + 1] = hx[in[i] & 15];
    out[2 * n] = 0;
}

void u50_sha256_hex(const void *data, size_t n, char out[65]) {
    u50_sha256_t s;
    uint8_t d[32];
    u50_sha256_init(&s);
    u50_sha256_update(&s, data, n);
    u50_sha256_final(&s, d);
    u50_hex(d, 32, out);
}

int u50_sha256_file(const char *path, char out[65]) {
    FILE *f = fopen(path, "rb");
    if (!f) return U50_E_IO;
    u50_sha256_t s;
    uint8_t buf[1 << 16], d[32];
    size_t n;
    u50_sha256_init(&s);
    while ((n = fread(buf, 1, sizeof(buf), f)) > 0) u50_sha256_update(&s, buf, n);
    int bad = ferror(f);
    fclose(f);
    if (bad) return U50_E_IO;
    u50_sha256_final(&s, d);
    u50_hex(d, 32, out);
    return U50_OK;
}

/* ---------------- CRC32 (IEEE 802.3, reflected) ---------------- */
uint32_t u50_crc32(uint32_t crc, const void *data, size_t n) {
    const uint8_t *p = (const uint8_t *)data;
    crc = ~crc;
    while (n--) {
        crc ^= *p++;
        for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
    }
    return ~crc;
}

/* ---------------- parsing ---------------- */
static int is_lower_hex(const char *s, size_t n) {
    if (!s || strlen(s) != n) return 0;
    for (size_t i = 0; i < n; i++)
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f'))) return 0;
    return 1;
}
int u50_is_hex64(const char *s) { return is_lower_hex(s, 64); }
int u50_is_hex40(const char *s) { return is_lower_hex(s, 40); }

int u50_parse_u64(const char *s, uint64_t *out) {
    if (!s || !*s || *s == '-' || *s == '+' || *s == ' ') return U50_E_INVAL;
    char *end = NULL;
    errno = 0;
    unsigned long long v;
    if (s[0] == '0' && (s[1] == 'x' || s[1] == 'X')) {
        if (!s[2]) return U50_E_INVAL;
        v = strtoull(s + 2, &end, 16);
    } else {
        v = strtoull(s, &end, 10);
    }
    if (errno || !end || *end) return U50_E_INVAL;
    *out = (uint64_t)v;
    return U50_OK;
}

int u50_read_file(const char *path, uint8_t **data, size_t *len) {
    FILE *f = fopen(path, "rb");
    if (!f) return U50_E_IO;
    size_t cap = 1 << 16, n = 0, r;
    uint8_t *buf = (uint8_t *)malloc(cap);
    if (!buf) {
        fclose(f);
        return U50_E_NOMEM;
    }
    while ((r = fread(buf + n, 1, cap - n, f)) > 0) {
        n += r;
        if (n == cap) {
            uint8_t *nb = (uint8_t *)realloc(buf, cap * 2);
            if (!nb) {
                free(buf);
                fclose(f);
                return U50_E_NOMEM;
            }
            buf = nb, cap *= 2;
        }
    }
    int bad = ferror(f);
    fclose(f);
    if (bad) {
        free(buf);
        return U50_E_IO;
    }
    *data = buf;
    *len = n;
    return U50_OK;
}

int u50_write_file(const char *path, const void *data, size_t len) {
    FILE *f = fopen(path, "wb");
    if (!f) return U50_E_IO;
    size_t w = len ? fwrite(data, 1, len, f) : 0;
    int bad = (w != len) | (fclose(f) != 0);
    return bad ? U50_E_IO : U50_OK;
}

/* ---------------- clocks ---------------- */
uint64_t u50_now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

uint64_t u50_wall_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

void u50_utc_iso(uint64_t wall_ns, char out[32]) {
    time_t t = (time_t)(wall_ns / 1000000000ull);
    struct tm tm;
    gmtime_r(&t, &tm);
    strftime(out, 32, "%Y-%m-%dT%H:%M:%SZ", &tm);
}

void u50_sleep_us(uint32_t us) {
    struct timespec ts = {(time_t)(us / 1000000u), (long)(us % 1000000u) * 1000L};
    while (nanosleep(&ts, &ts) != 0 && errno == EINTR) {
        if (u50_cancel_requested()) break;
    }
}

size_t u50_strlcpy(char *dst, const char *src, size_t n) {
    size_t l = src ? strlen(src) : 0;
    if (n) {
        size_t c = l < n - 1 ? l : n - 1;
        if (c) memcpy(dst, src, c);
        dst[c] = 0;
    }
    return l;
}

int u50_kv_get(const char *args, const char *key, char *out, size_t outlen) {
    size_t kl = strlen(key);
    const char *p = args;
    while (p && *p) {
        const char *end = strchr(p, ',');
        size_t len = end ? (size_t)(end - p) : strlen(p);
        if (len > kl && p[kl] == '=' && strncmp(p, key, kl) == 0) {
            size_t vl = len - kl - 1;
            if (vl >= outlen) vl = outlen - 1;
            memcpy(out, p + kl + 1, vl);
            out[vl] = 0;
            return 1;
        }
        if (len == kl && strncmp(p, key, kl) == 0) {
            u50_strlcpy(out, "1", outlen);
            return 1;
        }
        p = end ? end + 1 : NULL;
    }
    return 0;
}

uint16_t u50_rd16le(const uint8_t *p) { return (uint16_t)(p[0] | p[1] << 8); }
uint32_t u50_rd32le(const uint8_t *p) {
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}
uint64_t u50_rd64le(const uint8_t *p) { return (uint64_t)u50_rd32le(p) | (uint64_t)u50_rd32le(p + 4) << 32; }
void u50_wr32le(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v, p[1] = (uint8_t)(v >> 8), p[2] = (uint8_t)(v >> 16), p[3] = (uint8_t)(v >> 24);
}
void u50_wr64le(uint8_t *p, uint64_t v) {
    u50_wr32le(p, (uint32_t)v);
    u50_wr32le(p + 4, (uint32_t)(v >> 32));
}

/* ---------------- registry profiles / boot modes ---------------- */
#define U50_MODE_IS_CF_BL 0
#define U50_MODE_IS_CF_CF 1
#define U50_PROFILE_ROW(id, code, mode, vlen, vlenb, order) {#id, code, U50_MODE_IS_CF_##mode, vlen, vlenb, order},
static const u50_profile_t g_profiles[] = {CF_HW_PROFILES(U50_PROFILE_ROW)};

const u50_profile_t *u50_profiles(size_t *n) {
    *n = sizeof(g_profiles) / sizeof(g_profiles[0]);
    return g_profiles;
}

const u50_profile_t *u50_profile_by_id(const char *id) {
    for (size_t i = 0; id && i < sizeof(g_profiles) / sizeof(g_profiles[0]); i++)
        if (strcmp(g_profiles[i].id, id) == 0) return &g_profiles[i];
    return NULL;
}

const u50_profile_t *u50_profile_by_code(uint32_t code) {
    for (size_t i = 0; i < sizeof(g_profiles) / sizeof(g_profiles[0]); i++)
        if (g_profiles[i].code == code) return &g_profiles[i];
    return NULL;
}

const u50_profile_t *u50_profile_for(uint32_t vlen_bits, int cf) {
    for (size_t i = 0; i < sizeof(g_profiles) / sizeof(g_profiles[0]); i++)
        if (g_profiles[i].vlen_bits == vlen_bits && g_profiles[i].cf == !!cf) return &g_profiles[i];
    return NULL;
}

typedef struct {
    const char *name;
    unsigned value;
} u50_boot_mode_row_t;
#define U50_BOOT_ROW(name, value) {name, value},
static const u50_boot_mode_row_t g_boot_modes[] = {U50_GEN_BOOT_MODES(U50_BOOT_ROW)};

int u50_boot_mode_by_name(const char *name) {
    for (size_t i = 0; name && i < sizeof(g_boot_modes) / sizeof(g_boot_modes[0]); i++)
        if (strcmp(g_boot_modes[i].name, name) == 0) return (int)g_boot_modes[i].value;
    return -1;
}

const char *u50_boot_mode_name(int mode) {
    for (size_t i = 0; i < sizeof(g_boot_modes) / sizeof(g_boot_modes[0]); i++)
        if ((int)g_boot_modes[i].value == mode) return g_boot_modes[i].name;
    return NULL;
}

/* ---------------- error names ---------------- */
typedef struct {
    int rc;
    const char *name, *text;
} u50_err_row_t;
static const u50_err_row_t g_errs[] = {
    {U50_OK, "OK", "success"},
    {U50_E_INVAL, "INVAL", "invalid argument"},
    {U50_E_UNSUPPORTED, "UNSUPPORTED", "operation not supported by this backend / register map"},
    {U50_E_BLOCKED, "BLOCKED", "prerequisite missing (XRT runtime or physical card)"},
    {U50_E_NODEV, "NODEV", "no such device"},
    {U50_E_WRONG_DEVICE, "WRONG_DEVICE", "wrong card or device identity"},
    {U50_E_WRONG_SHELL, "WRONG_SHELL", "image does not match the installed shell / part"},
    {U50_E_ABI_MISMATCH, "ABI_MISMATCH", "ABI / VLEN / vlenb / profile mismatch"},
    {U50_E_LOCKED, "LOCKED", "device locked by another process"},
    {U50_E_RANGE, "RANGE", "address outside the permitted window"},
    {U50_E_ALIGN, "ALIGN", "misaligned address"},
    {U50_E_OVERLAP, "OVERLAP", "overlapping buffers"},
    {U50_E_OVERFLOW, "OVERFLOW", "descriptor overflow"},
    {U50_E_DMA_UNSYNCED, "DMA_UNSYNCED", "host writes not synced to the device"},
    {U50_E_HBM_NOT_READY, "HBM_NOT_READY", "HBM calibration not complete"},
    {U50_E_BUSY, "BUSY", "device busy / guest owns the buffer"},
    {U50_E_DEVICE_LOST, "DEVICE_LOST", "PCIe device lost"},
    {U50_E_AXI, "AXI", "AXI / DMA error"},
    {U50_E_START_REJECTED, "START_REJECTED", "device rejected START"},
    {U50_E_GUEST_TRAP, "GUEST_TRAP", "guest trap"},
    {U50_E_TIMEOUT, "TIMEOUT", "timeout"},
    {U50_E_INTERRUPTED, "INTERRUPTED", "interrupted by host signal"},
    {U50_E_THERMAL, "THERMAL", "power / thermal / airflow limit"},
    {U50_E_TELEMETRY, "TELEMETRY", "telemetry unavailable"},
    {U50_E_MANIFEST, "MANIFEST", "image manifest rejected"},
    {U50_E_ELF, "ELF", "malformed guest ELF"},
    {U50_E_HASH, "HASH", "SHA-256 mismatch"},
    {U50_E_PERM, "PERM", "refused: non-volatile / golden flash programming"},
    {U50_E_IO, "IO", "host I/O error"},
    {U50_E_NOMEM, "NOMEM", "out of memory"},
    {U50_E_DEVICE_FAULT, "DEVICE_FAULT", "device fault"},
    {U50_E_PANIC, "PANIC", "guest kernel panic"},
    {U50_E_HANG, "HANG", "guest made no forward progress"},
    {U50_E_NO_GUEST, "NO_GUEST", "no guest image loaded"},
    {U50_E_STATE, "STATE", "illegal device state"},
    {U50_E_MODE_MISMATCH, "MODE_MISMATCH", "Linux boot mode not reflected by the device"},
};

const char *u50_errname(int rc) {
    for (size_t i = 0; i < sizeof(g_errs) / sizeof(g_errs[0]); i++)
        if (g_errs[i].rc == rc) return g_errs[i].name;
    return "UNKNOWN";
}

const char *u50_strerror(int rc) {
    for (size_t i = 0; i < sizeof(g_errs) / sizeof(g_errs[0]); i++)
        if (g_errs[i].rc == rc) return g_errs[i].text;
    return "unknown error";
}
