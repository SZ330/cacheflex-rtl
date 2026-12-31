/* u50_internal.h - private types shared by the host library translation units. */
#ifndef U50_INTERNAL_H
#define U50_INTERNAL_H

#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "cacheflex_host_regs.h"
#include "cacheflex_isa.h"
#include "cacheflex_memmap.h"
#include "cacheflex_profiles.h"
#include "cacheflex_runtime.h"
#include "u50_host.h"
#include "u50_mailbox_ext.h"
#include "u50_registry_gen.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct u50_json u50_json_t;

/* Board limits that come from U50_FPGA_HOST_SPEC.md section 1 rather than the registry. */
#define U50_CARD_POWER_LIMIT_W 75.0
#define U50_DEFAULT_TEMP_LIMIT_C 85.0 /* FPGA and HBM sensors */
#define U50_MAX_TEMP_LIMIT_C 90.0     /* U50_TEMP_LIMIT_C overrides are clamped to this */
#define U50_PART_U50 "xcu50-fsvh2104-2-e"
#define U50_PART_U50LV "xcu50-fsvh2104-2lv-e"
/* memory_map.u50_hbm_mapping: guest DRAM maps onto HBM pseudo-channels PC0..PC7 (8 x 256 MiB). */
#define U50_HBM_GUEST_PCS 8u
#define U50_HBM_PC_BYTES (CF_MM_DRAM_SIZE_U50_BOARD / U50_HBM_GUEST_PCS)
/* memory_map MAILBOX: 4 KiB mailbox followed by the guest log ring. */
#define U50_MAILBOX_HDR_BYTES 0x1000u
#define U50_LOG_RING_GPA (CF_MM_MAILBOX_BASE + U50_MAILBOX_HDR_BYTES)
#define U50_LOG_RING_BYTES (CF_MM_MAILBOX_SIZE - U50_MAILBOX_HDR_BYTES)
#define U50_PAGE_BYTES 4096u /* guest buffer / segment GPA alignment */
#define U50_KERNEL_ALIGN (2u << 20) /* Linux Image GPA alignment (FW-012) */
#define U50_BO_CHUNK_BYTES (2u << 20) /* host BO shadow granule */
#define U50_ALL_ONES 0xFFFFFFFFu

/* The mailbox extension blocks must sit in the header page, after the frozen layout. */
CF_STATIC_ASSERT(U50_MB_HEADER_PAGE_BYTES == U50_MAILBOX_HDR_BYTES, "mailbox header page");
CF_STATIC_ASSERT(CF_MB_LOG_TAIL_OFFSET + 8u <= U50_MB_EXT_BASE, "mailbox extension overlaps the frozen layout");
CF_STATIC_ASSERT(U50_MB_LNX_OFFSET + U50_MB_EXT_BLOCK_BYTES <= U50_MB_HEADER_PAGE_BYTES, "Linux handoff block");
CF_STATIC_ASSERT(U50_MB_TELEM_OFFSET + U50_MB_EXT_BLOCK_BYTES <= U50_MB_LNX_OFFSET, "telemetry block");

/* ---------------- backend vtable ---------------- */
typedef struct u50_board_info {
    char sku[32];
    char serial[40];
    char pcie_bdf[32];
    char shell[96];
    char xrt_version[40];
    char environment[32]; /* RESULT_SCHEMA environment of receipts from this backend */
} u50_board_info_t;

typedef struct u50_backend_ops {
    const char *name;
    /* abs_off = HOST_REG_BASE + register offset */
    int (*reg_read)(void *ctx, uint32_t abs_off, uint32_t *val);
    int (*reg_write)(void *ctx, uint32_t abs_off, uint32_t val);
    int (*hbm_write)(void *ctx, uint64_t gpa, const void *src, size_t n); /* BO sync to device */
    int (*hbm_read)(void *ctx, uint64_t gpa, void *dst, size_t n);        /* BO sync from device */
    int (*wait_us)(void *ctx, uint32_t us);
    int (*program)(void *ctx, const char *path, const char *sha256_hex, const char *platform);
    int (*telemetry)(void *ctx, u50_telemetry_t *t);
    int (*board_info)(void *ctx, u50_board_info_t *bi);
    int (*full_reset)(void *ctx);
    void (*close)(void *ctx);
} u50_backend_ops_t;

typedef struct u50_backend_cfg {
    uint32_t host_reg_base;
    uint64_t dram_size;
    uint64_t core_clock_hz; /* 0: unknown (TIMEOUT_CYCLES then assumes U50_MAX_CORE_CLOCK_HZ) */
} u50_backend_cfg_t;

/* Upper bound used to convert a wall-clock timeout into TIMEOUT_CYCLES when the core clock is not
 * known, so the device watchdog can never fire before the host deadline. */
#define U50_MAX_CORE_CLOCK_HZ 300000000ull

/* Console capture state (HBM log ring behind the mailbox). */
typedef struct u50_console {
    uint64_t cursor;
    char line[1024];
    size_t line_len;
    FILE *out;
    int out_errno;
    char *buf;
    size_t len, cap;
} u50_console_t;

int u50_mock_open(const char *args, void **ctx, const u50_backend_ops_t **ops, u50_backend_cfg_t *cfg,
                  char *err, size_t errlen);
int u50_xrt_open(const char *args, void **ctx, const u50_backend_ops_t **ops, u50_backend_cfg_t *cfg,
                 char *err, size_t errlen);

/* ---------------- device ---------------- */
typedef struct u50_bo_chunk {
    uint8_t *shadow;
    uint64_t dirty_lo, dirty_hi; /* dirty byte interval inside the chunk, lo == hi: clean */
} u50_bo_chunk_t;

struct u50_device {
    const u50_backend_ops_t *ops;
    void *ctx;
    int backend;
    char selector[256];
    u50_backend_cfg_t cfg;
    u50_board_info_t board;
    cf_device_caps_t caps;
    int lock_fd;
    int lost;
    uint64_t dram_base, dram_size;
    u50_bo_chunk_t *chunks;
    size_t nchunks;
    u50_guest_info_t guest;
    uint64_t result_gpa, result_size;
    u50_run_info_t last;
    u50_dma_event_t dma[U50_DMA_LOG_MAX];
    uint64_t dma_total;
    double dma_seconds;
    u50_console_t con;
    FILE *log;
    int log_errno;
    char err[256];
};

int u50_identify(u50_device_t *d);
int u50_wait_hbm_ready(u50_device_t *d, uint64_t timeout_ms);
int u50_guest_busy(u50_device_t *d, int *busy);

void u50_set_err(u50_device_t *d, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
int u50_reg_rd(u50_device_t *d, uint32_t off, uint32_t *v);
int u50_reg_wr(u50_device_t *d, uint32_t off, uint32_t v);
int u50_check_dram_range(u50_device_t *d, uint64_t gpa, uint64_t size, int for_dma);
/* Public guest buffer rule: u50_check_dram_range(for_dma) plus a 4 KiB aligned guest_pa. */
int u50_check_buffer(u50_device_t *d, uint64_t gpa, uint64_t size);
int u50_dma_write_direct(u50_device_t *d, uint64_t gpa, const void *src, size_t n, const char *reason);
int u50_dma_read_direct(u50_device_t *d, uint64_t gpa, void *dst, size_t n, const char *reason);
int u50_verify_readback(u50_device_t *d, uint64_t gpa, uint64_t size, const char *sha256_hex);
void u50_logf(u50_device_t *d, const char *fmt, ...) __attribute__((format(printf, 2, 3)));

/* ---------------- profiles ---------------- */
typedef struct u50_profile {
    const char *id;
    uint32_t code;
    int cf;
    uint32_t vlen_bits;
    uint32_t vlenb;
    uint32_t order;
} u50_profile_t;
const u50_profile_t *u50_profiles(size_t *n);
const u50_profile_t *u50_profile_by_id(const char *id);
const u50_profile_t *u50_profile_by_code(uint32_t code);
const u50_profile_t *u50_profile_for(uint32_t vlen_bits, int cf);
int u50_boot_mode_by_name(const char *name);
const char *u50_boot_mode_name(int mode);

/* ---------------- FW-MANIFEST-1 ---------------- */
#define U50_MAX_SEGMENTS 16
#define U50_PERM_R 4u
#define U50_PERM_W 2u
#define U50_PERM_X 1u
typedef struct u50_segment {
    char name[32];
    uint64_t gpa, size;
    unsigned perms;
    char sha256[65];
    char file[512];
} u50_segment_t;

typedef struct u50_manifest {
    int boot_mode;
    char boot_mode_name[24];
    const u50_profile_t *profile;
    uint32_t vlen_bits, spm_isa_version;
    uint64_t entry, trap_vector, stack_base, stack_size, bss_base, bss_size;
    u50_segment_t seg[U50_MAX_SEGMENTS];
    size_t nseg;
    char image_sha256[65], source_sha[41], build_id[64];
    char opensbi_sha256[65], kernel_sha256[65], dtb_sha256[65], initramfs_sha256[65];
    char pid1_marker[64];
} u50_manifest_t;

/* Structural FW-MANIFEST-1 validation (no device needed); 0 or U50_E_MANIFEST / U50_E_ABI_MISMATCH. */
int u50_manifest_validate(const u50_json_t *j, u50_manifest_t *m, char *err, size_t errlen);
int u50_manifest_load(const char *path, u50_manifest_t *m, char *err, size_t errlen);
/* ELF64 RISC-V image against its manifest (segments, entry, image SHA-256, IC-001 ABI stamp). */
int u50_elf_check(const uint8_t *elf, size_t len, const u50_manifest_t *m, char *err, size_t errlen);

#include "u50_handoff_host.h"

/* ---------------- utilities ---------------- */
typedef struct u50_sha256 {
    uint32_t h[8];
    uint64_t len;
    uint8_t buf[64];
    size_t fill;
} u50_sha256_t;
void u50_sha256_init(u50_sha256_t *s);
void u50_sha256_update(u50_sha256_t *s, const void *data, size_t n);
void u50_sha256_final(u50_sha256_t *s, uint8_t out[32]);
void u50_sha256_hex(const void *data, size_t n, char out[65]);
void u50_hex(const uint8_t *in, size_t n, char *out);
int u50_sha256_file(const char *path, char out[65]);
uint32_t u50_crc32(uint32_t crc, const void *data, size_t n);
int u50_is_hex64(const char *s);
int u50_is_hex40(const char *s);
int u50_parse_u64(const char *s, uint64_t *out); /* 0x-hex or decimal, full string */
int u50_read_file(const char *path, uint8_t **data, size_t *len);
int u50_write_file(const char *path, const void *data, size_t len);
uint64_t u50_now_ns(void);      /* CLOCK_MONOTONIC */
uint64_t u50_wall_ns(void);     /* CLOCK_REALTIME */
void u50_utc_iso(uint64_t wall_ns, char out[32]);
void u50_sleep_us(uint32_t us);
size_t u50_strlcpy(char *dst, const char *src, size_t n);
int u50_kv_get(const char *args, const char *key, char *out, size_t outlen); /* "k=v,k2=v2" */
uint64_t u50_rd64le(const uint8_t *p);
uint32_t u50_rd32le(const uint8_t *p);
uint16_t u50_rd16le(const uint8_t *p);
void u50_wr64le(uint8_t *p, uint64_t v);
void u50_wr32le(uint8_t *p, uint32_t v);

/* ---------------- JSON ---------------- */
typedef enum { U50_J_NULL, U50_J_BOOL, U50_J_NUM, U50_J_STR, U50_J_ARR, U50_J_OBJ } u50_jtype_t;
struct u50_json {
    u50_jtype_t type;
    int b;
    double num;
    int is_int;
    int64_t i;
    char *s;
    char **keys;        /* OBJ */
    u50_json_t **items; /* ARR / OBJ values */
    size_t n, cap;
};
u50_json_t *u50_json_parse(const char *text, size_t len, char *err, size_t errlen);
u50_json_t *u50_json_parse_file(const char *path, char *err, size_t errlen);
void u50_json_free(u50_json_t *j);
u50_json_t *u50_jnull(void);
u50_json_t *u50_jbool(int b);
u50_json_t *u50_jint(int64_t v);
u50_json_t *u50_jnum(double v);
u50_json_t *u50_jstr(const char *s); /* NULL -> null */
u50_json_t *u50_jarr(void);
u50_json_t *u50_jobj(void);
u50_json_t *u50_jget(const u50_json_t *o, const char *key);
u50_json_t *u50_jpath(const u50_json_t *o, const char *dotted);
const char *u50_jgetstr(const u50_json_t *o, const char *key);
void u50_jset(u50_json_t *o, const char *key, u50_json_t *v); /* replaces, takes ownership */
void u50_jpush(u50_json_t *a, u50_json_t *v);
u50_json_t *u50_jsetpath(u50_json_t *o, const char *dotted, u50_json_t *v); /* creates objects */
char *u50_json_dump(const u50_json_t *j, int indent); /* malloc'd */

#ifdef __cplusplus
}
#endif

#endif /* U50_INTERNAL_H */
