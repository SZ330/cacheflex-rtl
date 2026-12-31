/*
 * test_u50_unit.c - mock-device unit tests for the host library (HOST-002, HREG-01..13, HOST-T01..T11).
 *
 *   test_u50_unit            run every test
 *   test_u50_unit --list     print test names
 *   test_u50_unit NAME...    run the named tests
 */
#include <errno.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#include <unistd.h>

#include "u50_mock_guest.h"
#include "u50_receipt.h"

static int g_fail;
static char g_tmp[512];

#define CHECK(c)                                                                     \
    do {                                                                             \
        if (!(c)) {                                                                  \
            g_fail++;                                                                \
            fprintf(stderr, "  %s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #c);  \
        }                                                                            \
    } while (0)
#define CHECK_RC(expr, want)                                                                         \
    do {                                                                                             \
        int r_ = (expr);                                                                             \
        if (r_ != (want)) {                                                                          \
            g_fail++;                                                                                \
            fprintf(stderr, "  %s:%d: %s = %s, want %s\n", __FILE__, __LINE__, #expr, u50_errname(r_), \
                    u50_errname(want));                                                              \
        }                                                                                            \
    } while (0)

/* ---------------- helpers ---------------- */
static u50_device_t *open_dev(const char *sel) {
    u50_device_t *d = NULL;
    char err[256];
    int rc = u50_open_ex(sel, &d, err, sizeof(err));
    if (rc) {
        fprintf(stderr, "  open(%s) failed: %s: %s\n", sel, u50_errname(rc), err);
        g_fail++;
    }
    return d;
}

static uint32_t rreg(u50_device_t *d, uint32_t off) {
    uint32_t v = 0xDEADDEADu;
    CHECK_RC(u50_reg_read(d, off, &v), U50_OK);
    return v;
}

static void wreg(u50_device_t *d, uint32_t off, uint32_t v) { CHECK_RC(u50_reg_write(d, off, v), U50_OK); }

static void advance(u50_device_t *d, uint32_t us) { d->ops->wait_us(d->ctx, us); }

static void wait_ready(u50_device_t *d) { CHECK_RC(u50_wait_hbm_ready(d, 2000), U50_OK); }

/* CFMG scripted guest at gpa (4 KiB image). */
static void mg_image(uint8_t *img, unsigned op, unsigned flags, uint32_t vlen, uint64_t in_gpa, uint64_t in_size,
                     uint64_t work, uint32_t arg, uint32_t profile, uint64_t aux) {
    memset(img, 0, U50_PAGE_BYTES);
    u50_wr32le(img, U50_MG_MAGIC);
    img[4] = (uint8_t)U50_MG_VERSION;
    img[6] = (uint8_t)op;
    u50_wr32le(img + 8, flags);
    u50_wr32le(img + 12, vlen);
    u50_wr64le(img + 16, in_gpa);
    u50_wr64le(img + 24, in_size);
    u50_wr64le(img + 32, work);
    u50_wr32le(img + 40, arg);
    u50_wr32le(img + 44, profile);
    u50_wr64le(img + 48, aux);
}

#define IMG_GPA CF_MM_LOAD_REGION_BASE
#define IN_GPA (CF_MM_LOAD_REGION_BASE + 0x100000ull)

static int load_mg(u50_device_t *d, unsigned op, unsigned flags, uint32_t vlen, uint64_t in_size, uint64_t work,
                   uint32_t arg, uint64_t aux) {
    uint8_t img[U50_PAGE_BYTES];
    mg_image(img, op, flags, vlen, IN_GPA, in_size, work, arg, 0, aux);
    return u50_load_raw(d, IMG_GPA, img, sizeof(img), IMG_GPA);
}

/* Raw register START of the loaded image (bypasses the library run loop). */
static void raw_start(u50_device_t *d, uint32_t timeout_cycles) {
    wreg(d, CF_HREG_ENTRY_PC_LO, (uint32_t)IMG_GPA);
    wreg(d, CF_HREG_ENTRY_PC_HI, 0);
    wreg(d, CF_HREG_IMAGE_ADDR_LO, (uint32_t)IMG_GPA);
    wreg(d, CF_HREG_IMAGE_ADDR_HI, 0);
    wreg(d, CF_HREG_IMAGE_SIZE_LO, U50_PAGE_BYTES);
    wreg(d, CF_HREG_IMAGE_SIZE_HI, 0);
    wreg(d, CF_HREG_RESULT_ADDR_LO, (uint32_t)CF_MM_HOST_SHARED_BASE);
    wreg(d, CF_HREG_RESULT_ADDR_HI, 0);
    wreg(d, CF_HREG_RESULT_SIZE, 0x1000);
    wreg(d, CF_HREG_TIMEOUT_CYCLES, timeout_cycles);
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START);
}

/* ---------------- register map (HREG-MAP-1) ---------------- */
static void t_identity(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    cf_device_caps_t c;
    CHECK_RC(u50_read_caps(d, &c), U50_OK);
    CHECK(c.device_id == CF_HREG_DEVICE_ID_MAGIC && c.abi_version == CF_HREG_ABI_VERSION_VALUE);
    CHECK(c.vlen_bits == 512 && c.vlenb == 64 && c.programmed && c.backend == U50_BACKEND_MOCK);
    CHECK(c.capabilities & CF_HREG_CAP_CACHEFLEX_SPM && c.capabilities & CF_HREG_CAP_HBM);
    CHECK(strcmp(c.hardware_profile_id, "U50CacheFlexVLEN512") == 0 && c.hardware_profile_code == CF_PROFILE_U50CACHEFLEXVLEN512_CODE);
    CHECK(strcmp(c.sku, "A-U50-P00G-PQ-G") == 0);
    CHECK(rreg(d, CF_HREG_DEVICE_ID) == CF_HREG_DEVICE_ID_MAGIC);
    CHECK(rreg(d, CF_HREG_CONTROL) == 0); /* W1P reads zero */
    CHECK(rreg(d, CF_HREG_RESERVED) == 0);
    wreg(d, CF_HREG_RESERVED, 0x12345678);
    CHECK(rreg(d, CF_HREG_RESERVED) == 0);
    wreg(d, CF_HREG_DEVICE_ID, 0); /* RO: ignored */
    wreg(d, CF_HREG_VLEN_BITS, 128);
    CHECK(rreg(d, CF_HREG_DEVICE_ID) == CF_HREG_DEVICE_ID_MAGIC && rreg(d, CF_HREG_VLEN_BITS) == 512);
    wreg(d, CF_HREG_RUN_ID, 0xA5A5A5A5u); /* RW */
    CHECK(rreg(d, CF_HREG_RUN_ID) == 0xA5A5A5A5u);
    u50_close(d);
    d = open_dev("mock:vlen=128,mode=bl,flow=hs");
    if (!d) return;
    CHECK_RC(u50_read_caps(d, &c), U50_OK);
    CHECK(c.host_reg_base == CF_HOST_REG_BASE_FLOW_A_AP_CTRL_HS && c.vlenb == 16);
    CHECK(!(c.capabilities & CF_HREG_CAP_CACHEFLEX_SPM) && strcmp(c.hardware_profile_id, "OcelotReference128") == 0);
    u50_close(d);
}

static void t_aperture(void) {
    u50_device_t *d = open_dev("mock");
    uint32_t v;
    if (!d) return;
    CHECK_RC(u50_reg_read(d, CF_HREG_APERTURE_BYTES, &v), U50_E_RANGE);
    CHECK_RC(u50_reg_read(d, 0x1000, &v), U50_E_RANGE);
    CHECK_RC(u50_reg_read(d, 0x2, &v), U50_E_ALIGN);
    CHECK_RC(u50_reg_write(d, 0x11, 1), U50_E_ALIGN);
    CHECK_RC(u50_reg_write(d, 0x80, 1), U50_E_RANGE);
    u50_close(d);
}

static void t_hbm_ready_gating(void) {
    u50_device_t *d = open_dev("mock:hbm_cal=100000000000");
    if (!d) return;
    uint32_t st = rreg(d, CF_HREG_STATUS);
    CHECK((st & CF_HREG_STATUS_HALTED) && !(st & CF_HREG_STATUS_HBM_READY)); /* starts halted (HREG-01) */
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START);
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_ILLEGAL_CMD_STATE && !(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY));
    u50_close(d);
    d = open_dev("mock:hbm_fail=1");
    if (!d) return;
    uint8_t b[64] = {0};
    CHECK_RC(u50_wait_hbm_ready(d, 30), U50_E_HBM_NOT_READY);
    CHECK_RC(u50_upload(d, IN_GPA, b, sizeof(b)), U50_E_HBM_NOT_READY);
    u50_close(d);
}

static void t_control_illegal(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    wait_ready(d);
    uint32_t st = rreg(d, CF_HREG_STATUS);
    static const uint32_t bad[] = {0x3, 0x5, 0x6, 0xC, 0xF, 0x10, 0x80000000u, 0xFFFFFFFFu};
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_CLEAR_DONE_ERROR);
        CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_OK);
        wreg(d, CF_HREG_CONTROL, bad[i]);
        CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_ILLEGAL_CMD_STATE);
        CHECK(rreg(d, CF_HREG_STATUS) == st); /* no state change */
    }
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_CLEAR_DONE_ERROR);
    wreg(d, CF_HREG_CONTROL, 0); /* legal no-op */
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_OK && rreg(d, CF_HREG_STATUS) == st);
    u50_close(d);
}

static void start_expect(u50_device_t *d, uint64_t entry, uint64_t img, uint64_t isz, uint64_t res, uint32_t rsz,
                         uint32_t want) {
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_CLEAR_DONE_ERROR);
    wreg(d, CF_HREG_ENTRY_PC_LO, (uint32_t)entry), wreg(d, CF_HREG_ENTRY_PC_HI, (uint32_t)(entry >> 32));
    wreg(d, CF_HREG_IMAGE_ADDR_LO, (uint32_t)img), wreg(d, CF_HREG_IMAGE_ADDR_HI, (uint32_t)(img >> 32));
    wreg(d, CF_HREG_IMAGE_SIZE_LO, (uint32_t)isz), wreg(d, CF_HREG_IMAGE_SIZE_HI, (uint32_t)(isz >> 32));
    wreg(d, CF_HREG_RESULT_ADDR_LO, (uint32_t)res), wreg(d, CF_HREG_RESULT_ADDR_HI, (uint32_t)(res >> 32));
    wreg(d, CF_HREG_RESULT_SIZE, rsz);
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START);
    uint32_t e = rreg(d, CF_HREG_ERROR_CODE);
    if (e != want) {
        g_fail++;
        fprintf(stderr, "  START(entry 0x%llx img 0x%llx+0x%llx res 0x%llx+0x%x): ERROR_CODE %u, want %u\n",
                (unsigned long long)entry, (unsigned long long)img, (unsigned long long)isz, (unsigned long long)res, rsz,
                e, want);
    }
    if (want) CHECK(!(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY));
}

static void t_start_bounds(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    wait_ready(d);
    uint64_t B = CF_MM_DRAM_BASE, R = CF_MM_HOST_SHARED_BASE;
    start_expect(d, B + 2, B, 0x1000, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);           /* misaligned entry */
    start_expect(d, B, B, 0x1000, R + 1, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);           /* misaligned result */
    start_expect(d, B, B, 0x1000, R + 0x800, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);       /* result not 4 KiB aligned */
    start_expect(d, B + 0x800, B + 0x800, 0x1000, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS); /* image not 4 KiB aligned */
    start_expect(d, 0x02000000, 0x02000000, 0x1000, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS); /* MMIO window */
    start_expect(d, B, B, 0x20000000, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);           /* past the emu DRAM */
    start_expect(d, B, B, 0x2000, B + 0x1000, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);      /* overlap */
    start_expect(d, B, B, 0x1001, B + 0x1000, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);      /* one-byte overlap (HREG v1) */
    start_expect(d, B, B, 0x1000, B + 0x1000, 0xFFFFF000u, CF_HREG_ERR_BAD_IMAGE_BOUNDS); /* result past DRAM */
    start_expect(d, B + 0x2000, B, 0x1000, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);      /* entry outside image */
    start_expect(d, B, B, 0, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);                    /* empty image */
    start_expect(d, B, B, 0x1000, R, 0, CF_HREG_ERR_BAD_IMAGE_BOUNDS);                    /* empty result */
    start_expect(d, B, 0xFFFFFFFFFFFFF000ull, 0x2000, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS); /* wraps */
    const uint64_t P = CF_MM_RUN_PARAMS_BASE; /* reserved: [0x8FEFF000, 0x8FF00000) */
    CHECK(P == R + CF_MM_HOST_SHARED_SIZE && P + CF_MM_RUN_PARAMS_SIZE == CF_MM_MAILBOX_BASE);
    start_expect(d, B, B, 0x1000, P, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);
    start_expect(d, B, B, 0x1000, R, (uint32_t)CF_MM_HOST_SHARED_SIZE + 1, CF_HREG_ERR_BAD_IMAGE_BOUNDS);
    start_expect(d, P, P, 4, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);
    start_expect(d, P - 0x1000, P - 0x1000, 0x1001, R, 0x1000, CF_HREG_ERR_BAD_IMAGE_BOUNDS);
    u50_close(d);
}

static void t_done_irq_rw1c(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 5000, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_OK);
    const u50_run_info_t *ri = u50_last_run(d);
    CHECK(ri->launched && ri->run_token_echo == ri->run_token && ri->mb_state == CF_MB_STATE_DONE);
    uint32_t st = rreg(d, CF_HREG_STATUS);
    CHECK((st & CF_HREG_STATUS_DONE) && !(st & CF_HREG_STATUS_BUSY) && (st & CF_HREG_STATUS_HALTED));
    CHECK(rreg(d, CF_HREG_IRQ_STATUS) == CF_HREG_IRQ_DONE_IRQ);
    wreg(d, CF_HREG_IRQ_STATUS, 0); /* RW1C: zero has no effect */
    CHECK(rreg(d, CF_HREG_IRQ_STATUS) == CF_HREG_IRQ_DONE_IRQ);
    wreg(d, CF_HREG_IRQ_STATUS, CF_HREG_IRQ_FAULT_IRQ); /* only the written-one bits clear */
    CHECK(rreg(d, CF_HREG_IRQ_STATUS) == CF_HREG_IRQ_DONE_IRQ);
    wreg(d, CF_HREG_IRQ_STATUS, CF_HREG_IRQ_DONE_IRQ);
    CHECK(rreg(d, CF_HREG_IRQ_STATUS) == 0);
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START); /* sticky DONE blocks a new START */
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_ILLEGAL_CMD_STATE && (rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_DONE));
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    CHECK(!(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_DONE));
    CHECK_RC(u50_run(d, 0, 1000), U50_OK); /* the library clears stale DONE itself */
    CHECK_RC(u50_run(d, 0, 1000), U50_OK);
    u50_close(d);
}

static void t_counter_latch(void) {
    u50_device_t *d = open_dev("mock:clock_mhz=50000");
    if (!d) return;
    wait_ready(d);
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    raw_start(d, 0);
    CHECK(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY);
    for (int i = 0; i < 100; i++) advance(d, 1000); /* 5e9 cycles: crosses 2^32 */
    uint32_t lo1 = rreg(d, CF_HREG_CYCLE_LO);
    for (int i = 0; i < 100; i++) advance(d, 1000);
    uint32_t hi1 = rreg(d, CF_HREG_CYCLE_HI); /* latched by the LO read, not live */
    uint64_t first = (uint64_t)hi1 << 32 | lo1;
    CHECK(hi1 >= 1 && first >= 5000000000ull && first < 6000000000ull);
    uint32_t lo2 = rreg(d, CF_HREG_CYCLE_LO), hi2 = rreg(d, CF_HREG_CYCLE_HI);
    CHECK(((uint64_t)hi2 << 32 | lo2) >= 10000000000ull);
    uint32_t hb1 = rreg(d, CF_HREG_HEARTBEAT); /* HANG: no forward progress */
    advance(d, 1000);
    CHECK(rreg(d, CF_HREG_HEARTBEAT) == hb1);
    cf_counter_snapshot_t s;
    CHECK_RC(u50_get_counters(d, &s), U50_OK);
    CHECK(s.consistent && s.cycle >= 10000000000ull && (s.status & CF_HREG_STATUS_BUSY));
    CHECK(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY); /* snapshot never disturbs the guest */
    CHECK_RC(u50_reset(d, U50_RESET_HALT), U50_OK);
    u50_close(d);
}

static void t_halt_soft_reset_quiesce(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    wait_ready(d);
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    raw_start(d, 0);
    advance(d, 1000);
    CHECK_RC(u50_reset(d, U50_RESET_HALT), U50_OK);
    uint32_t st = rreg(d, CF_HREG_STATUS);
    CHECK(!(st & CF_HREG_STATUS_BUSY) && (st & CF_HREG_STATUS_HALTED) && !(st & CF_HREG_STATUS_DONE));
    uint8_t b[16] = {1};
    CHECK_RC(u50_upload(d, IN_GPA, b, sizeof(b)), U50_OK); /* host owns memory again */
    CHECK(rreg(d, CF_HREG_CYCLE_LO) != 0);
    CHECK_RC(u50_reset(d, U50_RESET_SOFT), U50_OK);
    st = rreg(d, CF_HREG_STATUS);
    CHECK(st == (CF_HREG_STATUS_HALTED | CF_HREG_STATUS_HBM_READY));
    CHECK(rreg(d, CF_HREG_CYCLE_LO) == 0 && rreg(d, CF_HREG_ERROR_CODE) == 0 && rreg(d, CF_HREG_ENTRY_PC_LO) == 0);
    CHECK_RC(u50_reset(d, 99), U50_E_INVAL);
    u50_close(d);
}

static void t_fault_latching(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_TRAP, 0, 0, 0, 2000, 13 /* load page fault */, 0x40), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_GUEST_TRAP);
    const u50_run_info_t *ri = u50_last_run(d);
    CHECK(ri->launched && ri->device_error == CF_HREG_ERR_GUEST_TRAP && ri->fault_pc == IMG_GPA + 0x40);
    CHECK(ri->mb_state == CF_MB_STATE_TRAPPED && ri->mb_mcause == 13 && ri->mb_mepc == IMG_GPA + 0x40);
    CHECK(ri->irq_status & CF_HREG_IRQ_FAULT_IRQ);
    CHECK(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_FAULT); /* sticky, preserved for the receipt */
    CHECK(rreg(d, CF_HREG_FAULT_PC_LO) == (uint32_t)(IMG_GPA + 0x40));
    /* FAULT blocks START; while FAULT=1 the first latched ERROR_CODE / FAULT_PC survive later rejected commands */
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START);
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_GUEST_TRAP && (rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_FAULT));
    wreg(d, CF_HREG_CONTROL, 0x3); /* illegal CONTROL value */
    wreg(d, CF_HREG_IMAGE_ADDR_LO, 0x2), wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START); /* bad-bounds START */
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_GUEST_TRAP && rreg(d, CF_HREG_FAULT_PC_LO) == (uint32_t)(IMG_GPA + 0x40));
    CHECK(!(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY));
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    CHECK(!(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_FAULT) && rreg(d, CF_HREG_ERROR_CODE) == 0);
    CHECK_RC(load_mg(d, U50_MG_OP_SPM_FAULT, 0, 0, 0, 100, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_DEVICE_FAULT);
    CHECK(u50_last_run(d)->device_error == CF_HREG_ERR_SPM_OWNER_FAULT);
    CHECK_RC(load_mg(d, U50_MG_OP_SELFCHECK_FAIL, 0, 0, 0, 100, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_DEVICE_FAULT);
    CHECK(u50_last_run(d)->device_error == CF_HREG_ERR_OUTPUT_CHECK_FAIL);
    u50_close(d);
}

/* host_registers.completion_rules: only BUSY == 0 hands the memory back; a fault does not wait for that */
static void t_axi_drain_deadline(void) {
    const uint32_t F = CF_HREG_STATUS_FAULT, B = CF_HREG_STATUS_BUSY, D = CF_HREG_STATUS_DONE;
    uint8_t b[16] = {1};
    u50_device_t *d = open_dev("mock:drain=200000"); /* 2 ms at 100 MHz; the bound is 65536 cycles */
    if (!d) return;
    wait_ready(d);
    CHECK_RC(load_mg(d, U50_MG_OP_TRAP, 0, 0, 0, 100, 13, 0x40), U50_OK);
    raw_start(d, 0);
    advance(d, 10);
    CHECK((rreg(d, CF_HREG_STATUS) & (F | B | D)) == B);
    advance(d, 700);
    CHECK((rreg(d, CF_HREG_STATUS) & (F | B | D)) == (F | B)); /* published while the AXI side still drains */
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_GUEST_TRAP && rreg(d, CF_HREG_FAULT_PC_LO) == (uint32_t)(IMG_GPA + 0x40));
    CHECK(rreg(d, CF_HREG_IRQ_STATUS) == CF_HREG_IRQ_FAULT_IRQ);
    CHECK_RC(u50_upload(d, IN_GPA, b, sizeof(b)), U50_E_BUSY);
    CHECK_RC(u50_run(d, 0, 100), U50_E_BUSY);
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START);
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_GUEST_TRAP);
    wreg(d, CF_HREG_IRQ_STATUS, CF_HREG_IRQ_FAULT_IRQ);
    advance(d, 1400);
    CHECK((rreg(d, CF_HREG_STATUS) & (F | B | D)) == F && rreg(d, CF_HREG_IRQ_STATUS) == 0); /* not reported twice */
    CHECK_RC(u50_upload(d, IN_GPA, b, sizeof(b)), U50_OK);
    /* the library waits for BUSY == 0 and reports the fault of the guest */
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_GUEST_TRAP);
    const u50_run_info_t *ri = u50_last_run(d);
    CHECK((ri->status & (F | B)) == F && ri->device_error == CF_HREG_ERR_GUEST_TRAP && !ri->recovery[0]);
    /* a DONE whose transactions miss the deadline is an AXI fault */
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_AXI);
    ri = u50_last_run(d);
    CHECK((ri->status & (F | B | D)) == F && ri->device_error == CF_HREG_ERR_HBM_AXI_ERROR);
    /* SOFT_RESET: the write is acknowledged before the reset has completed */
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    raw_start(d, 0);
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_SOFT_RESET);
    CHECK((rreg(d, CF_HREG_STATUS) & (F | B | D)) == B && rreg(d, CF_HREG_RESULT_SIZE) == 0x1000);
    CHECK_RC(u50_reset(d, U50_RESET_SOFT), U50_OK); /* returns at BUSY == 0 */
    CHECK(rreg(d, CF_HREG_STATUS) == (CF_HREG_STATUS_HALTED | CF_HREG_STATUS_HBM_READY) && rreg(d, CF_HREG_RESULT_SIZE) == 0);
    u50_close(d);

    d = open_dev("mock:drain=5000"); /* inside the bound: an ordinary run */
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_OK);
    u50_close(d);

    d = open_dev("mock:drain=1000000000000"); /* the AXI side never answers */
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_TRAP, 0, 0, 0, 100, 13, 0x40), U50_OK);
    CHECK_RC(u50_run(d, 0, 60000), U50_E_GUEST_TRAP); /* neither a timeout nor a wait for the 60 s */
    ri = u50_last_run(d);
    CHECK((ri->status & (F | B)) == (F | B) && !ri->timed_out && ri->duration_s < 10 && !strcmp(ri->recovery, "not_quiesced"));
    CHECK_RC(u50_upload(d, IN_GPA, b, sizeof(b)), U50_E_BUSY);
    CHECK_RC(u50_run(d, 0, 100), U50_E_BUSY);
    CHECK_RC(u50_reset(d, U50_RESET_SOFT), U50_E_DEVICE_FAULT); /* says so instead of claiming a reset */
    u50_close(d);
}

/* the guest cache flush before DONE has a deadline of its own: 0x05, but never instead of the guest's fault */
static void t_cache_flush_deadline(void) {
    for (int drain = 0; drain < 2; drain++) {
        u50_device_t *d = open_dev(drain ? "mock:flush_overrun=1,drain=200000" : "mock:flush_overrun=1");
        if (!d) return;
        CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0), U50_OK);
        CHECK_RC(u50_run(d, 0, 1000), U50_E_TIMEOUT);
        const u50_run_info_t *ri = u50_last_run(d);
        CHECK(ri->device_error == CF_HREG_ERR_TIMEOUT && ri->timed_out == 1 && !(ri->status & CF_HREG_STATUS_DONE));
        CHECK((ri->status & (CF_HREG_STATUS_FAULT | CF_HREG_STATUS_BUSY)) == CF_HREG_STATUS_FAULT);
        CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
        CHECK_RC(load_mg(d, U50_MG_OP_TRAP, 0, 0, 0, 100, 13, 0x40), U50_OK);
        CHECK_RC(u50_run(d, 0, 1000), U50_E_GUEST_TRAP);
        CHECK(u50_last_run(d)->device_error == CF_HREG_ERR_GUEST_TRAP && u50_last_run(d)->fault_pc == IMG_GPA + 0x40);
        u50_close(d);
    }
}

static void t_timeouts(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 40), U50_E_TIMEOUT);
    const u50_run_info_t *ri = u50_last_run(d);
    CHECK(ri->launched && ri->timed_out == 1 && ri->device_error == CF_HREG_ERR_TIMEOUT && ri->timeout_cycles == 4000000);
    CHECK(!(ri->status & CF_HREG_STATUS_BUSY));
    u50_close(d);
    d = open_dev("mock:ignore_watchdog=1");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 40), U50_E_TIMEOUT); /* host wall-clock backstop */
    ri = u50_last_run(d);
    CHECK(ri->timed_out == 2 && strcmp(ri->recovery, "halt_quiesced") == 0);
    CHECK(!(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY));
    u50_run_opts_t o;
    u50_run_opts_init(&o);
    o.timeout_ms = 5000;
    o.stall_ms = 30;
    CHECK_RC(u50_run_ex(d, &o), U50_E_HANG); /* HEARTBEAT stall detection */
    CHECK(u50_last_run(d)->duration_s < 2.0);
    u50_close(d);
}

/* ---------------- DMA rules ---------------- */
static void t_dma_ranges(void) {
    u50_device_t *d = open_dev("mock");
    uint8_t b[64] = {0};
    if (!d) return;
    CHECK_RC(u50_upload(d, IN_GPA + 2, b, 8), U50_E_ALIGN);
    CHECK_RC(u50_upload(d, IN_GPA + 4, b, 8), U50_E_ALIGN); /* guest buffers start on a 4 KiB page */
    CHECK_RC(u50_upload(d, IN_GPA + 0x800, b, 8), U50_E_ALIGN);
    CHECK_RC(u50_bo_write(d, IN_GPA + 0x40, b, 8), U50_E_ALIGN);
    CHECK_RC(u50_sync(d, IN_GPA + 0x40, 8, U50_SYNC_TO_DEVICE), U50_E_ALIGN);
    CHECK_RC(u50_download(d, b, CF_MM_MAILBOX_BASE + CF_MB_LOG_HEAD_OFFSET, 8), U50_E_ALIGN);
    CHECK_RC(u50_set_result_buffer(d, CF_MM_HOST_SHARED_BASE + 0x10, 0x1000), U50_E_ALIGN);
    CHECK_RC(u50_upload(d, IN_GPA, b, 3), U50_OK); /* any positive byte length */
    CHECK_RC(u50_upload(d, CF_MM_DRAM_BASE - 0x1000, b, 64), U50_E_RANGE);
    CHECK_RC(u50_upload(d, CF_MM_CLINT_BASE, b, 64), U50_E_RANGE);
    CHECK_RC(u50_upload(d, CF_MM_DRAM_BASE + CF_MM_DRAM_SIZE_FPGA_HARDWARE_EMULATION - 32, b, 64), U50_E_RANGE);
    CHECK_RC(u50_upload(d, 0xFFFFFFFFFFFFFFE0ull, b, 64), U50_E_OVERFLOW);
    CHECK_RC(u50_upload(d, IN_GPA, b, 0), U50_E_INVAL);
    CHECK_RC(u50_upload(d, CF_MM_CF_SPILL_BACKING_BASE, b, 64), U50_E_RANGE); /* IC-004 guest-private */
    CHECK_RC(u50_download(d, b, CF_MM_CF_SPILL_BACKING_BASE + CF_MM_CF_SPILL_BACKING_SIZE - 16, 64), U50_E_RANGE);
    CHECK_RC(u50_download(d, b, 0x1000000000ull, 64), U50_E_RANGE);
    CHECK_RC(u50_set_result_buffer(d, CF_MM_HOST_SHARED_BASE, 0x100000000ull), U50_E_RANGE);
    u50_close(d);
}

static void t_dma_sync_and_bo(void) {
    u50_device_t *d = open_dev("mock:dram=u50");
    if (!d) return;
    enum { N = 3 * 4096 };
    static uint8_t a[N], b[N];
    for (int i = 0; i < N; i++) a[i] = (uint8_t)(i * 7 + 3);
    /* crosses the HBM PC0 / PC1 boundary (256 MiB) and a 2 MiB BO chunk boundary */
    uint64_t gpa = CF_MM_DRAM_BASE + U50_HBM_PC_BYTES - 4096;
    CHECK_RC(u50_bo_write(d, gpa, a, N), U50_OK);
    CHECK_RC(u50_download(d, b, gpa, N), U50_E_DMA_UNSYNCED); /* host data not yet on the device */
    CHECK_RC(u50_sync(d, gpa, N, U50_SYNC_FROM_DEVICE), U50_E_DMA_UNSYNCED);
    CHECK_RC(u50_sync(d, gpa, N, U50_SYNC_TO_DEVICE), U50_OK);
    CHECK_RC(u50_download(d, b, gpa, N), U50_OK);
    CHECK(memcmp(a, b, N) == 0);
    const u50_dma_event_t *ev;
    uint64_t total;
    size_t n = u50_dma_log(d, &ev, &total);
    int pc0 = 0, pc1 = 0, to = 0, from = 0;
    for (size_t i = 0; i < n; i++) {
        pc0 |= ev[i].hbm_pc == 0, pc1 |= ev[i].hbm_pc == 1;
        to |= !strcmp(ev[i].dir, "to_device"), from |= !strcmp(ev[i].dir, "from_device");
        CHECK(!strcmp(ev[i].axi, "OKAY"));
    }
    CHECK(pc0 && pc1 && to && from && total >= 4);
    CHECK_RC(u50_sync(d, gpa, N, 7), U50_E_INVAL);
    u50_close(d);
    /* START refuses while host writes are unsynced (HREG-03) */
    d = open_dev("mock");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0), U50_OK);
    CHECK_RC(u50_bo_write(d, IN_GPA, a, 64), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_DMA_UNSYNCED);
    CHECK(!u50_last_run(d)->launched);
    CHECK_RC(u50_sync(d, IN_GPA, 64, U50_SYNC_TO_DEVICE), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_OK);
    u50_close(d);
}

static void t_ownership_busy(void) {
    u50_device_t *d = open_dev("mock");
    uint8_t b[64] = {0};
    if (!d) return;
    wait_ready(d);
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    raw_start(d, 0);
    CHECK_RC(u50_upload(d, IN_GPA, b, sizeof(b)), U50_E_BUSY);
    CHECK_RC(u50_download(d, b, CF_MM_HOST_SHARED_BASE, sizeof(b)), U50_E_BUSY);
    wreg(d, CF_HREG_RESULT_ADDR_LO, (uint32_t)CF_MM_RUN_PARAMS_BASE); /* START looks at the state first, then at the ranges */
    wreg(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START);
    CHECK(rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_ILLEGAL_CMD_STATE);
    CHECK_RC(u50_download(d, b, CF_MM_MAILBOX_BASE, sizeof(b)), U50_OK); /* shared mailbox / log ring */
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 0, 0, 0), U50_E_BUSY);
    CHECK_RC(u50_run(d, 0, 100), U50_E_BUSY);
    CHECK_RC(u50_reset(d, U50_RESET_HALT), U50_OK);
    CHECK_RC(u50_upload(d, IN_GPA, b, sizeof(b)), U50_OK);
    u50_close(d);
}

static void t_overlap(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0), U50_OK);
    CHECK_RC(u50_set_result_buffer(d, IMG_GPA, 0x2000), U50_OK);
    CHECK_RC(u50_run(d, 0, 100), U50_E_OVERLAP);
    CHECK_RC(u50_set_result_buffer(d, CF_MM_MAILBOX_BASE, 0x1000), U50_OK);
    CHECK_RC(u50_run(d, 0, 100), U50_E_OVERLAP);
    CHECK_RC(u50_set_result_buffer(d, IN_GPA, 0x1000), U50_OK);
    u50_run_opts_t o;
    u50_run_opts_init(&o);
    o.input_gpa = IN_GPA, o.input_size = 0x1000;
    CHECK_RC(u50_run_ex(d, &o), U50_E_OVERLAP); /* HREG v1 has no in-place declaration: any overlap is rejected */
    CHECK(!u50_last_run(d)->launched && strstr(u50_last_error(d), "in-place") != NULL);
    CHECK_RC(u50_set_result_buffer(d, IN_GPA + 0x1000, 0x1000), U50_OK);
    o.input_size = 0x1001; /* one byte into the result page */
    CHECK_RC(u50_run_ex(d, &o), U50_E_OVERLAP);
    o.input_gpa = IN_GPA + 4, o.input_size = 0x100;
    CHECK_RC(u50_run_ex(d, &o), U50_E_ALIGN);
    o.input_gpa = IN_GPA, o.input_size = 0x1000; /* adjacent pages */
    CHECK_RC(u50_run_ex(d, &o), U50_OK);
    o.input_gpa = CF_MM_RUN_PARAMS_BASE;
    CHECK_RC(u50_run_ex(d, &o), U50_E_OVERLAP);
    CHECK(!u50_last_run(d)->launched && strstr(u50_last_error(d), "run-parameter page") != NULL);
    o.input_size = 0;
    CHECK_RC(u50_set_result_buffer(d, CF_MM_HOST_SHARED_BASE, CF_MM_HOST_SHARED_SIZE + 1), U50_OK);
    CHECK_RC(u50_run_ex(d, &o), U50_E_OVERLAP);
    CHECK_RC(u50_set_result_buffer(d, CF_MM_HOST_SHARED_BASE, CF_MM_HOST_SHARED_SIZE), U50_OK);
    CHECK_RC(u50_run_ex(d, &o), U50_OK);
    u50_close(d);
}

/* ---------------- runs ---------------- */
static int xor_run(u50_device_t *d, const uint8_t *in, uint8_t *out, size_t n, uint32_t key, unsigned flags) {
    int rc;
    uint8_t img[U50_PAGE_BYTES];
    mg_image(img, U50_MG_OP_XOR_COPY, flags, 0, IN_GPA, n, 0, key, 0, 0);
    if ((rc = u50_load_raw(d, IMG_GPA, img, sizeof(img), IMG_GPA)) || (rc = u50_upload(d, IN_GPA, in, n)) ||
        (rc = u50_set_result_buffer(d, CF_MM_HOST_SHARED_BASE, n)) || (rc = u50_run(d, 0, 2000)))
        return rc;
    return u50_download(d, out, CF_MM_HOST_SHARED_BASE, n);
}

static void t_xor_warm_handoff(void) {
    u50_device_t *d = open_dev("mock:vlen=1024");
    enum { N = 10000 };
    static uint8_t in[N], out[N];
    if (!d) return;
    for (int round = 0; round < 3; round++) { /* same PAs, new data: warm BO / DMA handoff (HOST-T06) */
        uint32_t key = 0x01020304u * (uint32_t)(round + 1);
        for (int i = 0; i < N; i++) in[i] = (uint8_t)(i ^ (round * 31));
        CHECK_RC(xor_run(d, in, out, N, key, U50_MG_F_USE_SPM), U50_OK);
        uint8_t k[4];
        u50_wr32le(k, key);
        int good = 1;
        for (int i = 0; i < N; i++) good &= out[i] == (uint8_t)(in[i] ^ k[i & 3]);
        CHECK(good);
        const u50_run_info_t *ri = u50_last_run(d);
        CHECK(ri->result_checksum == u50_crc32(0, out, N));
        CHECK(ri->counters.spm_reads > 0 && ri->counters.spm_writes > 0 && ri->counters.hbm_bytes >= 2 * N);
        CHECK(ri->mb_vlen_bits == 1024 && ri->mb_vlenb == 128);
    }
    u50_close(d);
    d = open_dev("mock:mode=bl");
    if (!d) return;
    CHECK_RC(xor_run(d, in, out, N, 7, 0), U50_OK);
    CHECK(u50_last_run(d)->counters.spm_reads == 0 && u50_last_run(d)->counters.spm_writes == 0);
    CHECK_RC(xor_run(d, in, out, N, 7, U50_MG_F_USE_SPM), U50_E_GUEST_TRAP); /* SPM op on a BL core */
    CHECK(u50_last_run(d)->mb_mcause == 2);
    u50_close(d);
}

/* Reserved-tail mailbox blocks (SPE-131/132): guest telemetry is cleared before every START and only a
 * run that publishes it reports finer counters; the Linux handoff block is absent for bare-metal runs. */
static void t_mailbox_ext(void) {
    u50_device_t *d = open_dev("mock");
    enum { N = 8192 };
    static uint8_t in[N], out[N], page[U50_MB_HEADER_PAGE_BYTES];
    if (!d) return;
    CHECK_RC(xor_run(d, in, out, N, 5, U50_MG_F_USE_SPM), U50_OK);
    const u50_run_info_t *ri = u50_last_run(d);
    CHECK(ri->guest_telemetry && ri->spm_bridge_ops == N / 64 && ri->spm_lsq_ops == 2 * ri->spm_bridge_ops);
    CHECK(!ri->linux_handoff);
    CHECK_RC(u50_download(d, page, CF_MM_MAILBOX_BASE, sizeof(page)), U50_OK);
    CHECK(u50_rd32le(page + U50_MB_TELEM_OFFSET) == U50_MB_TELEM_MAGIC &&
          u50_rd64le(page + U50_MB_TELEM_OFFSET + U50_MB_TELEM_SPM_BRIDGE_OPS) == ri->spm_bridge_ops);
    CHECK(u50_rd32le(page + U50_MB_LNX_OFFSET) == 0);
    CHECK_RC(xor_run(d, in, out, N, 5, 0), U50_OK); /* compliant CF guest without SPM traffic: zeros */
    CHECK(u50_last_run(d)->guest_telemetry && u50_last_run(d)->spm_bridge_ops == 0 && u50_last_run(d)->spm_lsq_ops == 0);
    CHECK_RC(xor_run(d, in, out, N, 5, U50_MG_F_NO_TELEMETRY), U50_OK); /* stale block cleared before START */
    CHECK(!u50_last_run(d)->guest_telemetry && u50_last_run(d)->spm_bridge_ops == 0);
    CHECK_RC(u50_download(d, page, CF_MM_MAILBOX_BASE, sizeof(page)), U50_OK);
    CHECK(u50_rd32le(page + U50_MB_TELEM_OFFSET) == 0);
    /* a Linux boot locates Image / DTB / initramfs only through the handoff block: without it the
     * firmware traps (load access fault) before running anything */
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0), U50_OK);
    memset(page, 0, sizeof(page));
    u50_wr32le(page + CF_MB_MAGIC_OFFSET, CF_MB_MAGIC_VALUE);
    u50_wr32le(page + CF_MB_BOOT_MODE_OFFSET, CF_BOOT_MODE_LINUX_CF_DISABLED);
    CHECK_RC(u50_upload(d, CF_MM_MAILBOX_BASE, page, sizeof(page)), U50_OK);
    raw_start(d, 0);
    advance(d, 1000);
    CHECK((rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_FAULT) && rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_GUEST_TRAP);
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    uint8_t *l = page + U50_MB_LNX_OFFSET;
    u50_wr32le(l + U50_MB_LNX_MAGIC_OFF, U50_MB_LNX_MAGIC);
    u50_wr32le(l + U50_MB_LNX_VERSION_OFF, U50_MB_LNX_VERSION);
    u50_wr64le(l + U50_MB_LNX_KERNEL_GPA, CF_MM_LINUX_KERNEL_BASE);
    u50_wr64le(l + U50_MB_LNX_DTB_GPA, CF_MM_LINUX_DTB_BASE);
    u50_wr64le(l + U50_MB_LNX_INITRAMFS_GPA, CF_MM_LINUX_INITRAMFS_BASE);
    u50_wr64le(l + U50_MB_LNX_INITRAMFS_SIZE, 0x1000);
    CHECK_RC(u50_upload(d, CF_MM_MAILBOX_BASE, page, sizeof(page)), U50_OK);
    raw_start(d, 0);
    for (int i = 0; i < 10 && (rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY); i++) advance(d, 1000);
    CHECK((rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_DONE) && rreg(d, CF_HREG_ERROR_CODE) == CF_HREG_ERR_OK);
    u50_close(d);
}

static void t_device_abi_and_axi_guard(void) {
    u50_device_t *d = open_dev("mock:vlen=512");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 256, 0, 100, 0, 0), U50_OK); /* guest built for VLEN 256 */
    CHECK_RC(u50_run(d, 0, 1000), U50_E_ABI_MISMATCH);
    CHECK(u50_last_run(d)->device_error == CF_HREG_ERR_ABI_VLEN_MISMATCH && u50_last_run(d)->mb_state == CF_MB_STATE_MISMATCH);
    CHECK_RC(u50_reset(d, U50_RESET_CLEAR), U50_OK);
    uint8_t img[U50_PAGE_BYTES];
    mg_image(img, U50_MG_OP_XOR_COPY, 0, 0, 0x40000000ull /* outside DRAM */, 64, 0, 0, 0, 0);
    CHECK_RC(u50_load_raw(d, IMG_GPA, img, sizeof(img), IMG_GPA), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_AXI); /* outgoing guest request range-guarded (HREG-07) */
    CHECK(u50_last_run(d)->device_error == CF_HREG_ERR_HBM_AXI_ERROR);
    memset(img, 0x13, sizeof(img)); /* not a CFMG program: the mock cannot execute RISC-V code */
    CHECK_RC(u50_load_raw(d, IMG_GPA, img, sizeof(img), IMG_GPA), U50_OK);
    CHECK_RC(u50_run(d, 0, 1000), U50_E_UNSUPPORTED);
    CHECK_RC(u50_load_raw(d, IMG_GPA + 1, img, 64, IMG_GPA + 1), U50_E_ALIGN);
    u50_close(d);
}

static volatile sig_atomic_t g_alarm;
static void on_alarm(int s) {
    (void)s;
    g_alarm = 1;
    u50_request_cancel();
}

static void t_cancel(void) {
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    u50_request_cancel();
    CHECK_RC(u50_run(d, 0, 5000), U50_E_INTERRUPTED);
    CHECK(!u50_last_run(d)->launched);
    u50_clear_cancel();
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_alarm;
    sigaction(SIGALRM, &sa, NULL);
    struct itimerval it = {{0, 0}, {0, 30000}};
    setitimer(ITIMER_REAL, &it, NULL);
    CHECK_RC(u50_run(d, 0, 5000), U50_E_INTERRUPTED);
    const u50_run_info_t *ri = u50_last_run(d);
    CHECK(g_alarm && ri->launched && ri->interrupted && ri->duration_s < 2.0);
    CHECK(!(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY) && !(rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_DONE));
    u50_clear_cancel();
    u50_close(d);
}

static void t_telemetry(void) {
    u50_telemetry_t t;
    u50_device_t *d = open_dev("mock");
    if (!d) return;
    CHECK_RC(u50_check_telemetry(d, &t), U50_OK);
    CHECK(t.valid && t.power_limit_w == 75.0 && t.board_power_w < 75.0);
    u50_close(d);
    static const char *const sels[] = {"mock:power=80", "mock:throttle=1", "mock:airflow=0", "mock:temp=99",
                                       "mock:temp=85", "mock:hbm_temp=99", "mock:hbm_temp=85"};
    for (size_t i = 0; i < sizeof(sels) / sizeof(sels[0]); i++) {
        if (!(d = open_dev(sels[i]))) continue;
        CHECK_RC(u50_check_telemetry(d, &t), U50_E_THERMAL);
        CHECK_RC(load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0), U50_OK);
        u50_run_opts_t o;
        u50_run_opts_init(&o);
        o.require_telemetry = 1;
        CHECK_RC(u50_run_ex(d, &o), U50_E_THERMAL);
        CHECK(!u50_last_run(d)->launched);
        u50_close(d);
    }
    static const char *const absent[] = {"mock:telemetry=none", "mock:hbm_temp=none"};
    for (size_t i = 0; i < 2; i++) {
        if (!(d = open_dev(absent[i]))) continue;
        CHECK_RC(u50_check_telemetry(d, &t), U50_E_TELEMETRY);
        CHECK(!t.valid);
        u50_close(d);
    }
    /* U50_TEMP_LIMIT_C may lower the 85 C limit; raising it is clamped to 90 C */
    if ((d = open_dev("mock:temp=89,hbm_temp=60"))) {
        setenv("U50_TEMP_LIMIT_C", "120", 1);
        CHECK_RC(u50_check_telemetry(d, &t), U50_OK);
        CHECK(t.temp_limit_c == 90.0 && t.hbm_temp_c == 60.0);
        setenv("U50_TEMP_LIMIT_C", "50", 1);
        CHECK_RC(u50_check_telemetry(d, &t), U50_E_THERMAL);
        CHECK(t.temp_limit_c == 50.0);
        unsetenv("U50_TEMP_LIMIT_C");
        CHECK_RC(u50_check_telemetry(d, &t), U50_E_THERMAL);
        CHECK(t.temp_limit_c == 85.0);
        u50_close(d);
    }
    if ((d = open_dev("mock:temp=91,hbm_temp=60"))) {
        setenv("U50_TEMP_LIMIT_C", "1000", 1);
        CHECK_RC(u50_check_telemetry(d, &t), U50_E_THERMAL);
        unsetenv("U50_TEMP_LIMIT_C");
        u50_close(d);
    }
    if ((d = open_dev("mock:thermal_trip=2000000"))) { /* trip during the run: halt cleanly */
        CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
        u50_run_opts_t o;
        u50_run_opts_init(&o);
        o.require_telemetry = 1;
        o.timeout_ms = 5000;
        CHECK_RC(u50_run_ex(d, &o), U50_E_THERMAL);
        CHECK(u50_last_run(d)->launched && !strcmp(u50_last_run(d)->recovery, "halt_quiesced"));
        u50_close(d);
    }
}

static void t_device_lost(void) {
    u50_device_t *d = open_dev("mock:remove_after=40");
    if (!d) return;
    CHECK_RC(load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0), U50_OK);
    CHECK_RC(u50_run(d, 0, 2000), U50_E_DEVICE_LOST);
    uint8_t b[8];
    CHECK_RC(u50_download(d, b, IN_GPA, 8), U50_E_DEVICE_LOST);
    cf_device_caps_t c;
    CHECK_RC(u50_read_caps(d, &c), U50_E_DEVICE_LOST);
    CHECK_RC(u50_close(d), U50_OK);
}

static void t_wrong_device(void) {
    static const struct {
        const char *sel;
        int rc;
    } cases[] = {
        {"mock:device_id=0x12345678", U50_E_WRONG_DEVICE}, {"mock:abi=0x00020000", U50_E_ABI_MISMATCH},
        {"mock:abi=0x00010001", U50_E_ABI_MISMATCH},       {"mock:vlen=384", U50_E_ABI_MISMATCH},
        {"mock:sku=A-U280-P64G-PQ-G", U50_E_WRONG_DEVICE}, {"mock:caps=0x3", U50_E_WRONG_DEVICE},
        {"bogus:0", U50_E_NODEV},                         {"mock:mode=xx", U50_E_INVAL},
        {"xrt:0", U50_E_BLOCKED},
    };
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        u50_device_t *d = NULL;
        char err[256];
        int rc = u50_open_ex(cases[i].sel, &d, err, sizeof(err));
        if (rc != cases[i].rc) {
            g_fail++;
            fprintf(stderr, "  open(%s) = %s, want %s (%s)\n", cases[i].sel, u50_errname(rc), u50_errname(cases[i].rc), err);
        }
        CHECK(d == NULL && err[0]);
    }
    CHECK_RC(u50_open(NULL, NULL), U50_E_INVAL);
}

static void write_tmp(const char *name, const void *data, size_t n, char *path, size_t len) {
    snprintf(path, len, "%s/%s", g_tmp, name);
    CHECK_RC(u50_write_file(path, data, n), U50_OK);
}

static void t_program(void) {
    u50_device_t *d = open_dev("mock:unprogrammed");
    char p[1024];
    if (!d) return;
    cf_device_caps_t c;
    CHECK_RC(u50_read_caps(d, &c), U50_OK);
    CHECK(!c.programmed);
    CHECK_RC(u50_run(d, 0, 10), U50_E_STATE);
    CHECK_RC(u50_reg_write(d, CF_HREG_RUN_ID, 1), U50_E_STATE);
    static uint8_t x[1024];
    memcpy(x, "xclbin2", 8);
    write_tmp("card.mcs", x, 16, p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_E_PERM);
    write_tmp("golden.xclbin", x, sizeof(x), p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_E_PERM);
    write_tmp("image.txt", x, 16, p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_E_INVAL);
    strcpy((char *)x + 352, "xilinx_u50lv_gen3x4_xdma_2_202010_1");
    write_tmp("lv.xclbin", x, sizeof(x), p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_E_WRONG_SHELL);
    memset(x + 352, 0, 64);
    strcpy((char *)x + 352, "xilinx_u280_gen3x16_xdma_1_202211_1");
    write_tmp("u280.xclbin", x, sizeof(x), p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_E_WRONG_SHELL);
    memcpy(x, "notxclb", 8);
    write_tmp("bad.xclbin", x, sizeof(x), p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_E_WRONG_SHELL);
    memcpy(x, "xclbin2", 8);
    memset(x + 352, 0, 64);
    strcpy((char *)x + 352, "xilinx_u50_gen3x16_xdma_5_202210_1");
    write_tmp("ok.xclbin", x, sizeof(x), p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_OK);
    CHECK_RC(u50_read_caps(d, &c), U50_OK);
    CHECK(c.programmed && u50_is_hex64(c.image_sha256));
    /* Vivado .bit header with the part name in field 'b' */
    static const uint8_t pre[] = {0x00, 0x09, 0x0f, 0xf0, 0x0f, 0xf0, 0x0f, 0xf0, 0x0f, 0xf0, 0x00, 0x00, 0x01};
    uint8_t bit[128];
    size_t n = 0;
    memcpy(bit, pre, sizeof(pre)), n = sizeof(pre);
    const char *design = "cacheflex;UserID=0", *part = "xcu50-fsvh2104-2lv-e";
    bit[n++] = 'a', bit[n++] = 0, bit[n++] = (uint8_t)(strlen(design) + 1);
    memcpy(bit + n, design, strlen(design) + 1), n += strlen(design) + 1;
    bit[n++] = 'b', bit[n++] = 0, bit[n++] = (uint8_t)(strlen(part) + 1);
    memcpy(bit + n, part, strlen(part) + 1), n += strlen(part) + 1;
    bit[n++] = 'e';
    write_tmp("lv.bit", bit, n, p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_E_WRONG_SHELL); /* U50LV part on a production U50 */
    memcpy(bit + n - 1 - (strlen(part) + 1), "xcu50-fsvh2104-2-e\0\0", strlen(part) + 1);
    write_tmp("ok.bit", bit, n, p, sizeof(p));
    CHECK_RC(u50_program(d, p), U50_OK);
    u50_close(d);
}

static void t_lock_and_state(void) {
    char state[600];
    snprintf(state, sizeof(state), "mock:state=%s/dev.state", g_tmp);
    u50_device_t *a = open_dev(state), *b = NULL;
    char err[256];
    if (!a) return;
    CHECK_RC(u50_open_ex(state, &b, err, sizeof(err)), U50_E_LOCKED);
    CHECK(strstr(err, "locked") != NULL);
    uint8_t w[256], r[256];
    for (int i = 0; i < 256; i++) w[i] = (uint8_t)(255 - i);
    CHECK_RC(u50_upload(a, IN_GPA, w, sizeof(w)), U50_OK);
    u50_close(a);
    b = open_dev(state); /* persisted card: HBM contents survive across processes */
    if (!b) return;
    CHECK_RC(u50_download(b, r, IN_GPA, sizeof(r)), U50_OK);
    CHECK(memcmp(w, r, sizeof(r)) == 0);
    CHECK_RC(u50_reset(b, U50_RESET_FULL), U50_OK); /* card reset: HBM recalibrated, contents lost */
    CHECK_RC(u50_download(b, r, IN_GPA, sizeof(r)), U50_OK);
    CHECK(r[0] == 0 && r[255] == 0);
    u50_close(b);
}

/* ---------------- JSON / hashes ---------------- */
static void t_json_sha_crc(void) {
    char hex[65], err[128];
    u50_sha256_hex("", 0, hex);
    CHECK(!strcmp(hex, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"));
    u50_sha256_hex("abc", 3, hex);
    CHECK(!strcmp(hex, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"));
    static char big[1000001];
    memset(big, 'a', 1000000);
    u50_sha256_hex(big, 1000000, hex);
    CHECK(!strcmp(hex, "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0"));
    CHECK(u50_crc32(0, "123456789", 9) == 0xCBF43926u);
    const char *txt = "{\"a\": [1, -2.5, true, null, \"x\\u00e9\\n\"], \"b\": {\"c\": 9007199254740993}}";
    u50_json_t *j = u50_json_parse(txt, strlen(txt), err, sizeof(err));
    CHECK(j != NULL);
    if (j) {
        CHECK(u50_jpath(j, "b.c")->is_int && u50_jpath(j, "b.c")->i == 9007199254740993LL);
        CHECK(!strcmp(u50_jget(j, "a")->items[4]->s, "x\xc3\xa9\n"));
        char *s = u50_json_dump(j, 0);
        u50_json_t *k = u50_json_parse(s, strlen(s), err, sizeof(err));
        char *s2 = k ? u50_json_dump(k, 0) : NULL;
        CHECK(s2 && !strcmp(s, s2));
        free(s), free(s2);
        u50_json_free(k);
        u50_jsetpath(j, "x.y.z", u50_jint(3));
        CHECK(u50_jpath(j, "x.y.z")->i == 3);
        u50_json_free(j);
    }
    static const char *const bad[] = {"{\"a\":1,}", "{\"a\":1,\"a\":2}", "[1 2]", "\"\\q\"", "{\"a\":01}", "[1]x",
                                      "\"\\u0000\"", "{", "nul"};
    for (size_t i = 0; i < sizeof(bad) / sizeof(bad[0]); i++) {
        u50_json_t *b = u50_json_parse(bad[i], strlen(bad[i]), err, sizeof(err));
        if (b) {
            g_fail++;
            fprintf(stderr, "  JSON '%s' accepted\n", bad[i]);
            u50_json_free(b);
        }
    }
}

/* ---------------- FW-MANIFEST-1 ---------------- */
static const char *k_manifest =
    "{\"magic\":\"CFIM\",\"manifest_version\":1,\"isa_class\":\"RV64-LE\",\"isa_string\":\"rv64imafdv\","
    "\"vlen_bits\":512,\"spm_isa_version\":\"0x0100\",\"project_abi_version\":\"1.0.0\","
    "\"hardware_profile_id\":\"U50CacheFlexVLEN512\",\"boot_mode\":\"bare_metal\",\"entry_pc\":\"0x80000000\","
    "\"segments\":[{\"name\":\"text\",\"gpa\":\"0x80000000\",\"size\":\"0x1000\",\"perms\":\"RX\",\"sha256\":\"%s\"},"
    "{\"name\":\"data\",\"gpa\":\"0x80001000\",\"size\":\"0x2000\",\"perms\":\"RW\",\"sha256\":\"%s\"}],"
    "\"stack\":{\"base\":\"0x80100000\",\"size\":\"0x10000\"},\"bss\":{\"base\":\"0x80003000\",\"size\":\"0x1000\"},"
    "\"trap_vector\":\"0x80000040\",\"mailbox\":{\"gpa\":\"0x8FF00000\",\"size\":\"0x100000\"},"
    "\"image_sha256\":\"%s\",\"source_sha\":\"0123456789abcdef0123456789abcdef01234567\",\"build_id\":\"b1\","
    "\"schema_version\":\"1.0.0\"}";

static int manifest_rc(const char *from, const char *to) {
    char buf[4096], txt[4096], err[256];
    const char *h = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    snprintf(buf, sizeof(buf), k_manifest, h, h, h);
    const char *at = from ? strstr(buf, from) : NULL;
    if (from && !at) {
        fprintf(stderr, "  mutation '%s' not found\n", from);
        return 12345;
    }
    if (at) snprintf(txt, sizeof(txt), "%.*s%s%s", (int)(at - buf), buf, to, at + strlen(from));
    else u50_strlcpy(txt, buf, sizeof(txt));
    u50_json_t *j = u50_json_parse(txt, strlen(txt), err, sizeof(err));
    if (!j) return 54321;
    u50_manifest_t m;
    int rc = u50_manifest_validate(j, &m, err, sizeof(err));
    u50_json_free(j);
    return rc;
}

static void t_manifest(void) {
    CHECK_RC(manifest_rc(NULL, NULL), U50_OK);
    CHECK_RC(manifest_rc("\"CFIM\"", "\"CFIX\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"manifest_version\":1", "\"manifest_version\":2"), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"vlen_bits\":512", "\"vlen_bits\":256"), U50_E_ABI_MISMATCH);
    CHECK_RC(manifest_rc("rv64imafdv", "rv64imafdv_zvfh"), U50_E_ABI_MISMATCH);
    CHECK_RC(manifest_rc("rv64imafdv", "rv64imafdv_zfhmin"), U50_E_ABI_MISMATCH);
    CHECK_RC(manifest_rc("rv64imafdv", "rv32imafdv"), U50_E_ABI_MISMATCH);
    CHECK_RC(manifest_rc("\"RV64-LE\"", "\"RV64-BE\""), U50_E_ABI_MISMATCH);
    CHECK_RC(manifest_rc("\"0x0100\"", "\"0x0000\""), U50_E_ABI_MISMATCH); /* CF image without SPM ISA */
    CHECK_RC(manifest_rc("\"1.0.0\",\"hardware", "\"2.0.0\",\"hardware"), U50_E_ABI_MISMATCH);
    CHECK_RC(manifest_rc("\"1.0.0\",\"hardware", "\"1.1.0\",\"hardware"), U50_E_ABI_MISMATCH); /* newer minor */
    CHECK_RC(manifest_rc("U50CacheFlexVLEN512", "U50CacheFlexVLEN4096"), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"bare_metal\"", "\"linux_bl\""), U50_E_ABI_MISMATCH); /* linux_bl needs a BL profile */
    CHECK_RC(manifest_rc("\"bare_metal\"", "\"linux_cf_enabled\""), U50_E_MANIFEST); /* Linux fields missing */
    CHECK_RC(manifest_rc("\"bare_metal\"", "\"warm_boot\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"0x80001000\",\"size\":\"0x2000\"", "\"0x80000800\",\"size\":\"0x2000\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"0x80001000\",\"size\":\"0x2000\"", "\"0x80000000\",\"size\":\"0x2000\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"0x80001000\",\"size\":\"0x2000\"", "\"0x8E000000\",\"size\":\"0x2000\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"0x80001000\",\"size\":\"0x2000\"", "\"0xFFFFFFFFFFFFF000\",\"size\":\"0x2000\""),
             U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"entry_pc\":\"0x80000000\"", "\"entry_pc\":\"0x80001000\""), U50_E_MANIFEST); /* not X */
    CHECK_RC(manifest_rc("\"perms\":\"RX\"", "\"perms\":\"XR\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"0x8FF00000\"", "\"0x8FE00000\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"schema_version\":\"1.0.0\"", "\"schema_version\":\"0.9.0\""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("\"build_id\":\"b1\",", ""), U50_E_MANIFEST);
    CHECK_RC(manifest_rc("0123456789abcdef0123456789abcdef01234567", "0123456789ABCDEF0123456789abcdef01234567"),
             U50_E_MANIFEST);
}

/* ---------------- receipt policy (never a false PASS) ---------------- */
static u50_json_t *receipt_for(const char *sel) {
    char *argv[] = {(char *)"u50-run", NULL};
    u50_receipt_in_t in = {"u50-run", "HOST-T04", sel, "bare_metal", 1, argv, u50_wall_ns(), 0, 1.0, -1};
    u50_json_t *r = u50_receipt_new(&in);
    u50_jset(r, "build_profile", u50_jstr("U50CacheBaselineVLEN512"));
    u50_jset(r, "variant", u50_jstr("BL"));
    u50_jset(r, "architecture", u50_jstr("riscv64"));
    u50_jset(r, "backend_id", u50_jstr("riscv_rvv_baseline"));
    u50_jset(r, "classification", u50_jstr("PROJECT_EXTENSION"));
    u50_jsetpath(r, "vector.VLEN_bits", u50_jint(512));
    u50_jsetpath(r, "vector.vlenb", u50_jint(64));
    return r;
}

static void t_receipt_policy(void) {
    u50_outcome_t ok = {U50_OK, 1, 1, "PASS", NULL};
    u50_json_t *r = receipt_for("mock");
    CHECK(u50_receipt_finalize(r, &ok) == 2 && !strcmp(u50_jgetstr(r, "status"), "BLOCKED"));
    /* mock receipts are build_only bring-up diagnostics, never hardware evidence */
    CHECK(!strcmp(u50_jgetstr(r, "environment"), "build_only") && !strcmp(u50_jgetstr(r, "runtime_mode"), "none"));
    CHECK(!strcmp(u50_jgetstr(r, "classification"), "DIAGNOSTIC_BRINGUP"));
    CHECK(!strcmp(u50_jpath(r, "host.runtime_mode_requested")->s, "bare_metal"));
    CHECK(u50_jget(r, "blockers")->n == 1 &&
          !strcmp(u50_jgetstr(u50_jget(r, "blockers")->items[0], "reason"), "mock_device_only"));
    u50_json_free(r);
    /* hardware environment with an oracle PASS but missing evidence: BLOCKED, never PASS */
    r = receipt_for("xrt:0000:3b:00.0");
    u50_jsetpath(r, "host.guest.manifest_validated", u50_jbool(1));
    CHECK(u50_receipt_finalize(r, &ok) == 2 && !strcmp(u50_jgetstr(r, "status"), "BLOCKED"));
    CHECK(strstr(u50_jgetstr(u50_jget(r, "blockers")->items[0], "prerequisite"), "config.board.sku") != NULL);
    u50_json_free(r);
    /* complete u50_board evidence: PASS is allowed */
    r = receipt_for("xrt:0000:3b:00.0");
    static const char *const strs[][2] = {
        {"source_revisions.parent", "0123456789abcdef0123456789abcdef01234567"},
        {"source_revisions.chipyard", "0123456789abcdef0123456789abcdef01234567"},
        {"source_revisions.ocelot", "0123456789abcdef0123456789abcdef01234567"},
        {"spec_revisions.specs_sha256", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        {"workload.binary_sha256", "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},
        {"config.board.sku", "A-U50-P00G-PQ-G"}, {"config.board.serial", "50121119XXXX"},
        {"config.board.pcie_bdf", "0000:3b:00.1"}, {"config.board.shell_version", "xilinx_u50_gen3x16_xdma_5_202210_1"},
        {"config.board.xrt_version", "2.16.204"},
        {"config.board.bitstream_sha256", "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"},
        {"config.board.guest_image_sha256", "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},
        {"measurements.thermal_status", "OK"}, {"correctness.tolerances", "fp16_gemm"}};
    for (size_t i = 0; i < sizeof(strs) / sizeof(strs[0]); i++) u50_jsetpath(r, strs[i][0], u50_jstr(strs[i][1]));
    static const char *const nums[] = {"measurements.clock_hz_measured", "measurements.host_transfer_s",
                                       "measurements.power_w", "correctness.norm_error", "correctness.atol",
                                       "correctness.rtol"};
    for (size_t i = 0; i < sizeof(nums) / sizeof(nums[0]); i++) u50_jsetpath(r, nums[i], u50_jnum(0.5));
    u50_jsetpath(r, "measurements.counters.spm_reads", u50_jint(0));
    u50_jsetpath(r, "measurements.counters.spm_writes", u50_jint(0));
    u50_jsetpath(r, "measurements.counters.spm_bridge_ops", u50_jint(0));
    u50_jsetpath(r, "measurements.hbm_telemetry.hbm_bytes", u50_jint(1));
    u50_jsetpath(r, "workload.shape.op", u50_jstr("gemm"));
    u50_jsetpath(r, "host.guest.manifest_validated", u50_jbool(1));
    char art[700];
    write_tmp("art.log", "x", 1, art, sizeof(art));
    u50_receipt_add_artifact(r, art, "run_log", "test");
    char missing[1024];
    CHECK(u50_receipt_missing_evidence(r, missing, sizeof(missing)) == 0);
    if (missing[0]) fprintf(stderr, "  missing: %s\n", missing);
    CHECK(u50_receipt_finalize(r, &ok) == 0 && !strcmp(u50_jgetstr(r, "status"), "PASS"));
    /* cf_counter_rule: a CF-ON run must have used the SPM, a BL or CF-OFF run must not have */
    static const char *const ctr[] = {"measurements.counters.spm_reads", "measurements.counters.spm_writes",
                                      "measurements.counters.spm_bridge_ops"};
    u50_receipt_set_spm_unused(r);
    CHECK(!strcmp(u50_jgetstr(r, "variant"), "BL")); /* nothing to declare on a BL card */
    u50_jset(r, "variant", u50_jstr("CF-ON"));
    CHECK(u50_receipt_missing_evidence(r, missing, sizeof(missing)) == 1 && strstr(missing, "SPM activity"));
    u50_receipt_set_spm_unused(r);
    CHECK(!strcmp(u50_jgetstr(r, "variant"), "CF-OFF"));
    CHECK(u50_receipt_missing_evidence(r, missing, sizeof(missing)) == 0);
    for (size_t i = 0; i < 3; i++) {
        u50_jsetpath(r, ctr[i], u50_jint(1));
        CHECK(u50_receipt_missing_evidence(r, missing, sizeof(missing)) == 1 && strstr(missing, "no SPM activity"));
        u50_jset(r, "variant", u50_jstr("CF-ON"));
        CHECK(u50_receipt_missing_evidence(r, missing, sizeof(missing)) == 0);
        u50_jset(r, "variant", u50_jstr("CF-OFF"));
        u50_jsetpath(r, ctr[i], u50_jint(0));
    }
    u50_json_free(r);
    /* the same evidence on a CF cell without bridge counters cannot PASS */
    r = receipt_for("xrt:0");
    u50_jset(r, "variant", u50_jstr("CF-ON"));
    CHECK(u50_receipt_missing_evidence(r, missing, sizeof(missing)) > 0 && strstr(missing, "spm_bridge_ops"));
    u50_json_free(r);
    u50_outcome_t fail = {U50_OK, 1, 1, "FAIL", NULL}, intr = {U50_E_INTERRUPTED, 1, 1, "NOT_RUN", "SIGINT"};
    u50_outcome_t intr0 = {U50_E_INTERRUPTED, 0, 1, "NOT_RUN", "SIGINT"}, uns = {U50_E_UNSUPPORTED, 0, 1, NULL, "x"};
    u50_outcome_t blk = {U50_E_BLOCKED, 0, 1, NULL, "no XRT"}, trap = {U50_E_GUEST_TRAP, 1, 1, NULL, "trap"};
    struct {
        u50_outcome_t *o;
        const char *sel, *status, *verdict;
        int code;
    } cases[] = {{&fail, "mock", "FAIL", "FAIL", 1},           {&intr, "mock", "FAIL", "FAIL", 130},
                 {&intr0, "mock", "NOT_RUN", "NOT_RUN", 130}, {&uns, "mock", "UNSUPPORTED", "NOT_RUN", 2},
                 {&blk, "xrt:0", "BLOCKED", "NOT_RUN", 2},    {&trap, "xrt:0", "FAIL", "FAIL", 1}};
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        r = receipt_for(cases[i].sel);
        int code = u50_receipt_finalize(r, cases[i].o);
        CHECK(code == cases[i].code && !strcmp(u50_jgetstr(r, "status"), cases[i].status));
        CHECK(!strcmp(u50_jpath(r, "correctness.verdict")->s, cases[i].verdict));
        CHECK(strcmp(u50_jgetstr(r, "environment"), "u50_board") || strcmp(cases[i].sel, "mock"));
        if (cases[i].o == &blk) /* physical board requested without hardware */
            CHECK(!strcmp(u50_jgetstr(u50_jget(r, "blockers")->items[0], "reason"), "mock_device_only") &&
                  !strcmp(u50_jgetstr(r, "environment"), "u50_board"));
        u50_json_free(r);
    }
}

static void t_console_nul_bytes(void) {
    static const char ready[] = "\0Linux version mock\ninit:\0CACHEFLEX_PID1_READY\r\n";
    static const char interrupted[] = "CACHEFLEX_PID1_\0READY\n";
    static const char panic_nul[] = "\0Linux version mock\n\0Kernel panic";
    static const char marker[] = "CACHEFLEX_PID1_READY";
    char long_line[1020 + sizeof(marker) - 1];
    memset(long_line, 'x', sizeof(long_line));
    /* Place the marker across the 1024-byte line buffer boundary, without a final newline. */
    long_line[1019] = '\0';
    memcpy(long_line + 1020, marker, sizeof(marker) - 1);
    const struct {
        const char *bytes;
        size_t len;
        int banner, pid1, panic, halt, then_hang;
        int want_rc;
        const char *want_rec;
    } cases[] = {
        {ready, sizeof(ready) - 1, 1, 1, 0, 1, 1, U50_OK, "halt_quiesced"},
        {interrupted, sizeof(interrupted) - 1, 0, 0, 0, 0, 0, U50_OK, ""},
        {long_line, sizeof(long_line), 0, 1, 0, 1, 1, U50_OK, "halt_quiesced"},
        {panic_nul, sizeof(panic_nul) - 1, 1, 0, 1, 0, 1, U50_E_PANIC, "halt_quiesced"},
    };
    u50_device_t *d = open_dev("mock:clock_mhz=1");
    if (!d) return;
    char path[1024];
    snprintf(path, sizeof(path), "%s/console-bytes", g_tmp);

    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        uint8_t img[U50_PAGE_BYTES];
        mg_image(img, U50_MG_OP_CONSOLE, cases[i].then_hang ? U50_MG_F_THEN_HANG : 0,
                 0, 0, 0, 0, 0, 0, cases[i].len);
        u50_wr32le(img + 56, U50_MG_HEADER_BYTES);
        memcpy(img + U50_MG_HEADER_BYTES, cases[i].bytes, cases[i].len);
        CHECK_RC(u50_load_raw(d, IMG_GPA, img, sizeof(img), IMG_GPA), U50_OK);

        u50_run_opts_t o;
        u50_run_opts_init(&o);
        o.timeout_ms = 500;
        o.poll_us = 400; /* The mock publishes eight console bytes per poll at 1 MHz. */
        o.halt_after_pid1 = cases[i].halt;
        o.console_path = path;
        CHECK_RC(u50_run_ex(d, &o), cases[i].want_rc);
        const u50_run_info_t *ri = u50_last_run(d);
        CHECK(ri->kernel_banner_seen == cases[i].banner);
        CHECK(ri->pid1_seen == cases[i].pid1);
        CHECK(ri->panic_seen == cases[i].panic);
        CHECK(strcmp(ri->recovery, cases[i].want_rec) == 0);
        CHECK(ri->console_bytes == cases[i].len && ri->console_dropped == 0);

        uint8_t *actual = NULL;
        size_t len = 0;
        CHECK_RC(u50_read_file(path, &actual, &len), U50_OK);
        CHECK(actual && len == cases[i].len && memcmp(actual, cases[i].bytes, len) == 0);
        free(actual);
    }
    u50_close(d);
}

static void t_log_sink_error(void) {
    CHECK(u50_log_error(NULL) == 0);
    u50_device_t *d = open_dev("mock:clock_mhz=1");
    if (!d) return;

    uint8_t img[U50_PAGE_BYTES];
    const char msg[] = "hi\n";
    mg_image(img, U50_MG_OP_CONSOLE, 0, 0, 0, 0, 0, 0, 0, 3);
    u50_wr32le(img + 56, U50_MG_HEADER_BYTES);
    memcpy(img + U50_MG_HEADER_BYTES, msg, 3);
    CHECK_RC(u50_load_raw(d, IMG_GPA, img, sizeof(img), IMG_GPA), U50_OK);

    FILE *ro = fopen("/dev/null", "r");
    CHECK(ro != NULL);
    if (ro) {
        u50_set_log_file(d, ro);
        CHECK(u50_log_error(d) == 0);
        u50_run_opts_t o;
        u50_run_opts_init(&o);
        o.timeout_ms = 500;
        o.poll_us = 400;
        CHECK_RC(u50_run_ex(d, &o), U50_OK);
        CHECK(u50_log_error(d) != 0);
        u50_set_log_file(d, NULL);
        CHECK(u50_log_error(d) == 0);
        fclose(ro);
    }

    FILE *full = fopen("/dev/full", "wb");
    if (full) {
        u50_set_log_file(d, full);
        CHECK(u50_log_error(d) == 0);
        u50_run_opts_t o;
        u50_run_opts_init(&o);
        o.timeout_ms = 500;
        o.poll_us = 400;
        CHECK_RC(u50_run_ex(d, &o), U50_OK);
        CHECK(u50_log_error(d) == ENOSPC);
        u50_set_log_file(d, NULL);
        CHECK(u50_log_error(d) == 0);
        fclose(full);
    }
    u50_close(d);
}

static void t_console_file_error(void) {
    u50_device_t *d = open_dev("mock:clock_mhz=1");
    if (!d) return;

    uint8_t img[U50_PAGE_BYTES];
    const char msg[] = "hello\n";
    mg_image(img, U50_MG_OP_CONSOLE, 0, 0, 0, 0, 0, 0, 0, 6);
    u50_wr32le(img + 56, U50_MG_HEADER_BYTES);
    memcpy(img + U50_MG_HEADER_BYTES, msg, 6);
    CHECK_RC(u50_load_raw(d, IMG_GPA, img, sizeof(img), IMG_GPA), U50_OK);

    char bad[1024];
    snprintf(bad, sizeof(bad), "%s/no_such_dir/console.out", g_tmp);
    u50_run_opts_t o;
    u50_run_opts_init(&o);
    o.timeout_ms = 500;
    o.poll_us = 400;
    o.console_path = bad;
    CHECK_RC(u50_run_ex(d, &o), U50_E_IO);
    CHECK(u50_last_run(d)->console_file_errno != 0);

    FILE *probe = fopen("/dev/full", "wb");
    if (probe) {
        fclose(probe);
        o.console_path = "/dev/full";
        CHECK_RC(u50_run_ex(d, &o), U50_E_IO);
        CHECK(u50_last_run(d)->console_file_errno == ENOSPC);
    }
    u50_close(d);
}

static void t_heartbeat_stall(void) {
    /* (a) Default stall window is U50_DEFAULT_HEARTBEAT_STALL_MS (120000 ms). */
    u50_run_opts_t o;
    u50_run_opts_init(&o);
    CHECK(o.stall_ms == U50_DEFAULT_HEARTBEAT_STALL_MS);
    CHECK(U50_DEFAULT_HEARTBEAT_STALL_MS == 120000ull);

    /* (b) Progressing heartbeat while BUSY must not false-trigger. */
    u50_device_t *d = open_dev("mock:clock_mhz=1");
    load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 120000, 0, 0);
    uint32_t hb0 = rreg(d, CF_HREG_HEARTBEAT);
    u50_run_opts_init(&o);
    o.timeout_ms = 5000;
    o.stall_ms = 40;
    CHECK_RC(u50_run_ex(d, &o), U50_OK);
    const u50_run_info_t *ri = u50_last_run(d);
    CHECK(ri->timed_out == 0);
    CHECK(rreg(d, CF_HREG_HEARTBEAT) > hb0);
    CHECK(ri->heartbeat_stall_window_ms == 40);
    u50_close(d);

    /* (c) Frozen heartbeat while BUSY aborts promptly + recovers cleanly via SOFT_RESET. */
    d = open_dev("mock:ignore_watchdog=1");
    load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0);
    uint32_t hb_hang = rreg(d, CF_HREG_HEARTBEAT);
    u50_run_opts_init(&o);
    o.timeout_ms = 5000;
    o.stall_ms = 30;
    CHECK_RC(u50_run_ex(d, &o), U50_E_HANG);
    ri = u50_last_run(d);
    CHECK(ri->timed_out == 3);
    CHECK(ri->heartbeat_stall_window_ms == 30);
    CHECK(ri->heartbeat_stall_elapsed_ms >= 30);
    CHECK((ri->heartbeat_stall_status & CF_HREG_STATUS_BUSY) != 0);
    CHECK(ri->heartbeat_frozen == hb_hang);
    CHECK(strstr(ri->detail, "HEARTBEAT stalled") != NULL);
    CHECK(strcmp(ri->recovery, "soft_reset_ok") == 0);
    CHECK((rreg(d, CF_HREG_STATUS) & CF_HREG_STATUS_BUSY) == 0);

    /* Follow-up run succeeds on the same device after soft-reset recovery. */
    load_mg(d, U50_MG_OP_NOP, 0, 0, 0, 100, 0, 0);
    CHECK_RC(u50_run(d, 0, 1000), U50_OK);

    /* (d) Explicit disable (stall_ms == 0) bypasses stall check and hits wall timeout. */
    load_mg(d, U50_MG_OP_HANG, 0, 0, 0, 0, 0, 0);
    u50_run_opts_init(&o);
    o.timeout_ms = 40;
    o.stall_ms = 0;
    CHECK_RC(u50_run_ex(d, &o), U50_E_TIMEOUT);
    ri = u50_last_run(d);
    CHECK(ri->timed_out == 2);
    CHECK(ri->heartbeat_stall_window_ms == 0);
    CHECK(strcmp(ri->recovery, "halt_quiesced") == 0);
    u50_close(d);
}

/* ---------------- driver ---------------- */
typedef struct {
    const char *name;
    void (*fn)(void);
} test_t;
static const test_t g_tests[] = {
    {"identity", t_identity},
    {"aperture", t_aperture},
    {"hbm_ready_gating", t_hbm_ready_gating},
    {"control_illegal", t_control_illegal},
    {"start_bounds", t_start_bounds},
    {"done_irq_rw1c", t_done_irq_rw1c},
    {"counter_latch", t_counter_latch},
    {"halt_soft_reset_quiesce", t_halt_soft_reset_quiesce},
    {"fault_latching", t_fault_latching},
    {"timeouts", t_timeouts},
    {"axi_drain_deadline", t_axi_drain_deadline},
    {"cache_flush_deadline", t_cache_flush_deadline},
    {"dma_ranges", t_dma_ranges},
    {"dma_sync_and_bo", t_dma_sync_and_bo},
    {"ownership_busy", t_ownership_busy},
    {"overlap", t_overlap},
    {"xor_warm_handoff", t_xor_warm_handoff},
    {"mailbox_ext", t_mailbox_ext},
    {"device_abi_and_axi_guard", t_device_abi_and_axi_guard},
    {"cancel", t_cancel},
    {"telemetry", t_telemetry},
    {"device_lost", t_device_lost},
    {"wrong_device", t_wrong_device},
    {"program", t_program},
    {"lock_and_state", t_lock_and_state},
    {"json_sha_crc", t_json_sha_crc},
    {"manifest", t_manifest},
    {"receipt_policy", t_receipt_policy},
    {"console_nul_bytes", t_console_nul_bytes},
    {"log_sink_error", t_log_sink_error},
    {"console_file_error", t_console_file_error},
    {"heartbeat_stall", t_heartbeat_stall},
};

int main(int argc, char **argv) {
    size_t nt = sizeof(g_tests) / sizeof(g_tests[0]);
    if (argc == 2 && !strcmp(argv[1], "--list")) {
        for (size_t i = 0; i < nt; i++) printf("%s\n", g_tests[i].name);
        return 0;
    }
    const char *base = getenv("TMPDIR");
    snprintf(g_tmp, sizeof(g_tmp), "%s/u50_unit.XXXXXX", base && *base ? base : "/tmp");
    if (!mkdtemp(g_tmp)) {
        perror("mkdtemp");
        return 2;
    }
    int failed = 0, ran = 0;
    for (size_t i = 0; i < nt; i++) {
        int sel = argc == 1;
        for (int k = 1; k < argc; k++) sel |= !strcmp(argv[k], g_tests[i].name);
        if (!sel) continue;
        int before = g_fail;
        u50_clear_cancel();
        g_tests[i].fn();
        ran++;
        printf("%s %s\n", g_fail == before ? "PASS" : "FAIL", g_tests[i].name);
        failed += g_fail != before;
    }
    char cmd[600];
    snprintf(cmd, sizeof(cmd), "rm -rf '%s'", g_tmp);
    if (system(cmd) != 0) fprintf(stderr, "cleanup of %s failed\n", g_tmp);
    printf("%d/%d unit tests passed\n", ran - failed, ran);
    return failed || ran == 0 ? 1 : 0;
}
