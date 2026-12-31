/*
 * u50_host.c - host control library core (U50_FPGA_HOST_SPEC.md section 4, HREG-01..13).
 *
 * Device identity / ABI / lock checks before any write, explicit non-coherent DMA (host BO writes
 * must be synced to the device before START; downloads always sync from the device), descriptor
 * range / overflow / overlap validation, the START/poll/DONE protocol with device watchdog plus host
 * wall-clock backstop, SIGINT-safe cancellation, HEARTBEAT hang detection, power / thermal gating,
 * console capture from the HBM log ring, HALT / SOFT_RESET quiesce checks and counter snapshots.
 */
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdarg.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/file.h>
#include <unistd.h>

#include "u50_internal.h"
#include "u50_mock_guest.h"

#define U50_HBM_READY_TIMEOUT_MS 2000u
#define U50_QUIESCE_TIMEOUT_MS 1000u
#define U50_DEFAULT_PID1_MARKER "CACHEFLEX_PID1_READY"
#define U50_KERNEL_BANNER "Linux version "
#define U50_PANIC_MARKER "Kernel panic"
#define U50_CONSOLE_MAX (16u << 20)

static volatile sig_atomic_t g_cancel;

void u50_request_cancel(void) { g_cancel = 1; }
void u50_clear_cancel(void) { g_cancel = 0; }
int u50_cancel_requested(void) { return g_cancel != 0; }

void u50_set_err(u50_device_t *d, const char *fmt, ...) {
    if (!d) return;
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(d->err, sizeof(d->err), fmt, ap);
    va_end(ap);
}

void u50_logf(u50_device_t *d, const char *fmt, ...) {
    if (!d || !d->log) return;
    va_list ap;
    errno = 0;
    va_start(ap, fmt);
    int n = vfprintf(d->log, fmt, ap);
    va_end(ap);
    int e = (n < 0) ? (errno ? errno : EIO) : 0;
    errno = 0;
    int pc = fputc('\n', d->log);
    if (!e && pc == EOF) e = errno ? errno : EIO;
    errno = 0;
    int fl = fflush(d->log);
    if (!e && fl != 0) e = errno ? errno : EIO;
    if (!e && ferror(d->log)) e = EIO;
    if (e && !d->log_errno) d->log_errno = e;
}

const char *u50_last_error(const u50_device_t *d) { return d ? d->err : ""; }
int u50_backend_kind(const u50_device_t *d) { return d ? d->backend : 0; }
const char *u50_selector(const u50_device_t *d) { return d ? d->selector : ""; }
const u50_run_info_t *u50_last_run(const u50_device_t *d) { return d ? &d->last : NULL; }
const u50_guest_info_t *u50_guest(const u50_device_t *d) { return d ? &d->guest : NULL; }
void u50_set_log_file(u50_device_t *d, void *file) {
    if (d) {
        d->log = (FILE *)file;
        d->log_errno = 0;
    }
}

int u50_log_error(const u50_device_t *d) {
    return d ? d->log_errno : 0;
}

/* ---------------- register access ---------------- */
static int lost(u50_device_t *d) {
    d->lost = 1;
    u50_set_err(d, "device lost (PCIe removal / all-ones reads)");
    return U50_E_DEVICE_LOST;
}

int u50_reg_rd(u50_device_t *d, uint32_t off, uint32_t *v) {
    if (d->lost) return U50_E_DEVICE_LOST;
    int rc = d->ops->reg_read(d->ctx, d->cfg.host_reg_base + off, v);
    if (rc == U50_E_DEVICE_LOST) return lost(d);
    return rc;
}

int u50_reg_wr(u50_device_t *d, uint32_t off, uint32_t v) {
    if (d->lost) return U50_E_DEVICE_LOST;
    int rc = d->ops->reg_write(d->ctx, d->cfg.host_reg_base + off, v);
    if (rc == U50_E_DEVICE_LOST) return lost(d);
    return rc;
}

static int check_reg_offset(u50_device_t *d, uint32_t off) {
    if (!d) return U50_E_INVAL;
    if (off & 3u) {
        u50_set_err(d, "register offset 0x%x is not 32-bit aligned", off);
        return U50_E_ALIGN;
    }
    if (off >= CF_HREG_APERTURE_BYTES) {
        u50_set_err(d, "register offset 0x%x outside the 0x%x-byte HREG aperture", off, CF_HREG_APERTURE_BYTES);
        return U50_E_RANGE;
    }
    return U50_OK;
}

int u50_reg_read(u50_device_t *d, uint32_t off, uint32_t *v) {
    int rc = check_reg_offset(d, off);
    if (rc) return rc;
    if (!v) return U50_E_INVAL;
    return u50_reg_rd(d, off, v);
}

int u50_reg_write(u50_device_t *d, uint32_t off, uint32_t v) {
    int rc = check_reg_offset(d, off);
    if (rc) return rc;
    if (!d->caps.programmed) return U50_E_STATE;
    return u50_reg_wr(d, off, v);
}

/* STATUS read with PCIe-removal detection (all-ones STATUS and DEVICE_ID). */
static int read_status(u50_device_t *d, uint32_t *st) {
    int rc = u50_reg_rd(d, CF_HREG_STATUS, st);
    if (rc) return rc;
    if (*st == U50_ALL_ONES) {
        uint32_t id;
        rc = u50_reg_rd(d, CF_HREG_DEVICE_ID, &id);
        if (rc || id == U50_ALL_ONES) return lost(d);
    }
    return U50_OK;
}

static int rd64(u50_device_t *d, uint32_t lo, uint64_t *v) {
    uint32_t l, h;
    int rc = u50_reg_rd(d, lo, &l);
    if (!rc) rc = u50_reg_rd(d, lo + 4, &h);
    if (!rc) *v = (uint64_t)h << 32 | l;
    return rc;
}

static int wr64(u50_device_t *d, uint32_t lo, uint64_t v) {
    int rc = u50_reg_wr(d, lo, (uint32_t)v);
    return rc ? rc : u50_reg_wr(d, lo + 4, (uint32_t)(v >> 32));
}

int u50_guest_busy(u50_device_t *d, int *busy) {
    uint32_t st;
    *busy = 0;
    if (!d->caps.programmed) return U50_OK;
    int rc = read_status(d, &st);
    if (!rc) *busy = (st & CF_HREG_STATUS_BUSY) != 0;
    return rc;
}

int u50_wait_hbm_ready(u50_device_t *d, uint64_t timeout_ms) {
    uint64_t t0 = u50_now_ns();
    for (;;) {
        uint32_t st;
        int rc = read_status(d, &st);
        if (rc) return rc;
        if (st & CF_HREG_STATUS_HBM_READY) return U50_OK;
        if (u50_now_ns() - t0 > timeout_ms * 1000000ull) {
            u50_set_err(d, "HBM_READY not set after %llu ms (HBM calibration failure)", (unsigned long long)timeout_ms);
            return U50_E_HBM_NOT_READY;
        }
        d->ops->wait_us(d->ctx, 1000);
    }
}

/* ---------------- identity / ABI (HOST-001, HOST-T01/T02/T05) ---------------- */
int u50_identify(u50_device_t *d) {
    cf_device_caps_t *c = &d->caps;
    uint32_t id = 0, abi, caps, vlen;
    int rc = u50_reg_rd(d, CF_HREG_DEVICE_ID, &id);
    c->programmed = 0;
    if (rc == U50_E_STATE || (rc == U50_OK && id == 0)) return U50_OK; /* no CacheFlex image loaded yet */
    if (rc) {
        u50_set_err(d, "DEVICE_ID read failed: %s", u50_errname(rc));
        return rc;
    }
    if (id == U50_ALL_ONES) return lost(d);
    if (id != CF_HREG_DEVICE_ID_MAGIC) {
        u50_set_err(d, "DEVICE_ID 0x%08x != 0x%08x ('CFU5'): wrong card or wrong image", id, CF_HREG_DEVICE_ID_MAGIC);
        return U50_E_WRONG_DEVICE;
    }
    if ((rc = u50_reg_rd(d, CF_HREG_ABI_VERSION, &abi)) || (rc = u50_reg_rd(d, CF_HREG_CAPABILITIES, &caps)) ||
        (rc = u50_reg_rd(d, CF_HREG_VLEN_BITS, &vlen)))
        return rc;
    c->device_id = id;
    c->abi_version = abi;
    c->capabilities = caps;
    c->vlen_bits = vlen;
    c->vlenb = vlen / 8;
    if (abi >> 16 != CF_HREG_ABI_VERSION_VALUE >> 16 || (abi & 0xFFFFu) > (CF_HREG_ABI_VERSION_VALUE & 0xFFFFu)) {
        u50_set_err(d, "host register ABI 0x%08x incompatible with library ABI 0x%08x (major differs or minor newer)",
                    abi, CF_HREG_ABI_VERSION_VALUE);
        return U50_E_ABI_MISMATCH;
    }
    const u50_profile_t *p = u50_profile_for(vlen, (caps & CF_HREG_CAP_CACHEFLEX_SPM) != 0);
    if (!p) {
        u50_set_err(d, "VLEN_BITS %u is not a registry hardware-profile width", vlen);
        return U50_E_ABI_MISMATCH;
    }
    if (!(caps & CF_HREG_CAP_HBM)) {
        u50_set_err(d, "CAPABILITIES 0x%x lacks HBM: not a U50 CacheFlex image", caps);
        return U50_E_WRONG_DEVICE;
    }
    c->hardware_profile_code = p->code;
    u50_strlcpy(c->hardware_profile_id, p->id, sizeof(c->hardware_profile_id));
    c->programmed = 1;
    return U50_OK;
}

static int sku_known(const char *sku) {
#define U50_SKU_MATCH(s) if (strcmp(sku, s) == 0) return 1;
    U50_GEN_BOARD_SKUS(U50_SKU_MATCH)
#undef U50_SKU_MATCH
    return 0;
}

/* ---------------- open / close / lock ---------------- */
static int take_lock(u50_device_t *d, const char *path) {
    int fd = open(path, O_RDWR | O_CREAT | O_CLOEXEC, 0666);
    if (fd < 0) {
        u50_set_err(d, "cannot open device lock %s: %s", path, strerror(errno));
        return U50_E_IO;
    }
    if (flock(fd, LOCK_EX | LOCK_NB) != 0) {
        char who[32] = {0};
        ssize_t n = pread(fd, who, sizeof(who) - 1, 0);
        if (n > 0) who[strcspn(who, "\n")] = 0;
        u50_set_err(d, "device locked by another process (pid %s, lock %s)", n > 0 ? who : "?", path);
        close(fd);
        return U50_E_LOCKED;
    }
    char pid[32];
    int l = snprintf(pid, sizeof(pid), "%ld\n", (long)getpid());
    if (ftruncate(fd, 0) == 0 && pwrite(fd, pid, (size_t)l, 0) < 0) { /* informational only */
    }
    d->lock_fd = fd;
    return U50_OK;
}

static void xrt_lock_path(const char *args, char *out, size_t len) {
    const char *dir = getenv("U50_LOCK_DIR");
    char id[64];
    size_t i;
    u50_strlcpy(id, args && *args ? args : "0", sizeof(id));
    id[strcspn(id, ",")] = 0;
    for (i = 0; id[i]; i++)
        if (!((id[i] >= '0' && id[i] <= '9') || (id[i] >= 'a' && id[i] <= 'z') || (id[i] >= 'A' && id[i] <= 'Z')))
            id[i] = '_';
    snprintf(out, len, "%s/u50-host-%s.lock", dir && *dir ? dir : "/tmp", id);
}

static void free_device(u50_device_t *d) {
    if (!d) return;
    if (d->ctx && d->ops) d->ops->close(d->ctx);
    for (size_t i = 0; d->chunks && i < d->nchunks; i++) free(d->chunks[i].shadow);
    free(d->chunks);
    free(d->con.buf);
    if (d->lock_fd >= 0) close(d->lock_fd); /* releases the flock */
    free(d);
}

int u50_open_ex(const char *selector, u50_device_t **device, char *err, size_t errlen) {
    if (err && errlen) err[0] = 0;
    if (!device) return U50_E_INVAL;
    *device = NULL;
    if (!selector || !*selector) return U50_E_INVAL;
    u50_device_t *d = (u50_device_t *)calloc(1, sizeof(*d));
    if (!d) return U50_E_NOMEM;
    d->lock_fd = -1;
    u50_strlcpy(d->selector, selector, sizeof(d->selector));
    const char *colon = strchr(selector, ':');
    size_t kl = colon ? (size_t)(colon - selector) : strlen(selector);
    const char *args = colon ? colon + 1 : "";
    char lock[600] = {0}, state[512];
    int rc;
    if (kl == 4 && strncmp(selector, "mock", 4) == 0) {
        d->backend = U50_BACKEND_MOCK;
        if (u50_kv_get(args, "state", state, sizeof(state))) {
            snprintf(lock, sizeof(lock), "%s.lock", state);
            if ((rc = take_lock(d, lock))) goto fail; /* before the shared state is loaded */
        }
        rc = u50_mock_open(args, &d->ctx, &d->ops, &d->cfg, d->err, sizeof(d->err));
    } else if (kl == 3 && strncmp(selector, "xrt", 3) == 0) {
        d->backend = U50_BACKEND_XRT;
        rc = u50_xrt_open(args, &d->ctx, &d->ops, &d->cfg, d->err, sizeof(d->err));
        if (!rc) {
            xrt_lock_path(args, lock, sizeof(lock));
            rc = take_lock(d, lock);
        }
    } else {
        u50_set_err(d, "unknown device selector '%s' (expected mock[:k=v,...] or xrt[:index|BDF])", selector);
        rc = U50_E_NODEV;
    }
    if (rc) goto fail;
    if ((rc = d->ops->board_info(d->ctx, &d->board))) goto fail;
    if (!sku_known(d->board.sku)) {
        u50_set_err(d, "board SKU '%s' is not an Alveo U50 SKU from the registry", d->board.sku);
        rc = U50_E_WRONG_DEVICE;
        goto fail;
    }
    cf_device_caps_t *c = &d->caps;
    c->backend = d->backend;
    c->host_reg_base = d->cfg.host_reg_base;
    c->dram_base = d->dram_base = CF_MM_DRAM_BASE;
    c->dram_size = d->dram_size = d->cfg.dram_size;
    u50_strlcpy(c->sku, d->board.sku, sizeof(c->sku));
    u50_strlcpy(c->serial, d->board.serial, sizeof(c->serial));
    u50_strlcpy(c->pcie_bdf, d->board.pcie_bdf, sizeof(c->pcie_bdf));
    u50_strlcpy(c->shell, d->board.shell, sizeof(c->shell));
    u50_strlcpy(c->xrt_version, d->board.xrt_version, sizeof(c->xrt_version));
    if ((rc = u50_identify(d))) goto fail;
    d->nchunks = (size_t)((d->dram_size + U50_BO_CHUNK_BYTES - 1) / U50_BO_CHUNK_BYTES);
    d->chunks = (u50_bo_chunk_t *)calloc(d->nchunks, sizeof(*d->chunks));
    if (!d->chunks) {
        rc = U50_E_NOMEM;
        goto fail;
    }
    d->result_gpa = CF_MM_HOST_SHARED_BASE;
    d->result_size = CF_MM_HOST_SHARED_SIZE;
    u50_strlcpy(d->guest.pid1_marker, U50_DEFAULT_PID1_MARKER, sizeof(d->guest.pid1_marker));
    *device = d;
    return U50_OK;
fail:
    if (err && errlen) u50_strlcpy(err, d->err[0] ? d->err : u50_strerror(rc), errlen);
    free_device(d);
    return rc;
}

int u50_open(const char *selector, u50_device_t **device) { return u50_open_ex(selector, device, NULL, 0); }

int u50_close(u50_device_t *d) {
    if (!d) return U50_E_INVAL;
    free_device(d);
    return U50_OK;
}

int u50_read_caps(u50_device_t *d, cf_device_caps_t *caps) {
    if (!d || !caps) return U50_E_INVAL;
    if (d->lost) return U50_E_DEVICE_LOST;
    if (d->caps.programmed) {
        uint32_t id;
        int rc = u50_reg_rd(d, CF_HREG_DEVICE_ID, &id);
        if (rc) return rc;
        if (id == U50_ALL_ONES) return lost(d);
    }
    *caps = d->caps;
    return U50_OK;
}

/* ---------------- DMA (HOST-005..006, HREG-03, HREG-08..10, IC-004, IC-006) ---------------- */
static int ranges_overlap(uint64_t a, uint64_t an, uint64_t b, uint64_t bn) { return a < b + bn && b < a + an; }

int u50_check_dram_range(u50_device_t *d, uint64_t gpa, uint64_t size, int for_dma) {
    if (size == 0) {
        u50_set_err(d, "zero-length range at 0x%llx", (unsigned long long)gpa);
        return U50_E_INVAL;
    }
    if (gpa + size < gpa) {
        u50_set_err(d, "range 0x%llx + 0x%llx overflows", (unsigned long long)gpa, (unsigned long long)size);
        return U50_E_OVERFLOW;
    }
    if (gpa & 3u) {
        u50_set_err(d, "guest PA 0x%llx is not 4-byte aligned", (unsigned long long)gpa);
        return U50_E_ALIGN;
    }
    if (gpa < d->dram_base || gpa - d->dram_base > d->dram_size || size > d->dram_size - (gpa - d->dram_base)) {
        u50_set_err(d, "range [0x%llx, +0x%llx) outside the guest DRAM window [0x%llx, 0x%llx)",
                    (unsigned long long)gpa, (unsigned long long)size, (unsigned long long)d->dram_base,
                    (unsigned long long)(d->dram_base + d->dram_size));
        return U50_E_RANGE;
    }
    if (for_dma && ranges_overlap(gpa, size, CF_MM_CF_SPILL_BACKING_BASE, CF_MM_CF_SPILL_BACKING_SIZE)) {
        u50_set_err(d, "range [0x%llx, +0x%llx) touches the guest-private CF_SPILL_BACKING pool",
                    (unsigned long long)gpa, (unsigned long long)size);
        return U50_E_RANGE;
    }
    return U50_OK;
}

int u50_check_buffer(u50_device_t *d, uint64_t gpa, uint64_t size) {
    int rc = u50_check_dram_range(d, gpa, size, 1);
    if (rc) return rc;
    if (gpa % U50_PAGE_BYTES) {
        u50_set_err(d, "guest PA 0x%llx is not 4 KiB aligned (guest buffer rule)", (unsigned long long)gpa);
        return U50_E_ALIGN;
    }
    return U50_OK;
}

static int in_mailbox(uint64_t gpa, uint64_t size) {
    return gpa >= CF_MM_MAILBOX_BASE && size <= CF_MM_MAILBOX_SIZE && gpa - CF_MM_MAILBOX_BASE <= CF_MM_MAILBOX_SIZE - size;
}

static void dma_event(u50_device_t *d, const char *dir, uint64_t gpa, uint64_t n, int rc, const char *reason) {
    uint64_t rel = gpa - d->dram_base;
    u50_dma_event_t *e = &d->dma[d->dma_total % U50_DMA_LOG_MAX];
    memset(e, 0, sizeof(*e));
    u50_strlcpy(e->dir, dir, sizeof(e->dir));
    e->gpa = gpa;
    e->size = n;
    e->hbm_pc = (uint32_t)(rel / U50_HBM_PC_BYTES);
    e->bo = (uint32_t)(rel / U50_BO_CHUNK_BYTES);
    e->bo_offset = rel % U50_BO_CHUNK_BYTES;
    u50_strlcpy(e->axi, rc == U50_OK ? "OKAY" : rc == U50_E_AXI ? "DECERR" : "SLVERR", sizeof(e->axi));
    u50_strlcpy(e->reason, reason, sizeof(e->reason));
    d->dma_total++;
    u50_logf(d,
             "{\"ev\":\"dma\",\"dir\":\"%s\",\"gpa\":\"0x%llx\",\"size\":%llu,\"hbm_pc\":%u,\"bo\":%u,"
             "\"bo_offset\":\"0x%llx\",\"axi\":\"%s\",\"reason\":\"%s\"}",
             e->dir, (unsigned long long)gpa, (unsigned long long)n, e->hbm_pc, e->bo,
             (unsigned long long)e->bo_offset, e->axi, e->reason);
}

/* Transfers split at HBM pseudo-channel boundaries; each piece is logged with its PC / BO. */
static int dma_xfer(u50_device_t *d, uint64_t gpa, void *buf, size_t n, int to_dev, const char *reason, int record) {
    uint8_t *p = (uint8_t *)buf;
    uint64_t t0 = u50_now_ns();
    int rc = U50_OK;
    if (d->lost) return U50_E_DEVICE_LOST;
    while (n && !rc) {
        uint64_t rel = gpa - d->dram_base;
        size_t take = (size_t)(U50_HBM_PC_BYTES - rel % U50_HBM_PC_BYTES);
        if (take > n) take = n;
        rc = to_dev ? d->ops->hbm_write(d->ctx, gpa, p, take) : d->ops->hbm_read(d->ctx, gpa, p, take);
        if (record || rc) dma_event(d, to_dev ? "to_device" : "from_device", gpa, take, rc, reason);
        gpa += take, p += take, n -= take;
    }
    d->dma_seconds += (double)(u50_now_ns() - t0) / 1e9;
    if (rc == U50_E_DEVICE_LOST) return lost(d);
    if (rc) u50_set_err(d, "HBM %s transfer failed at 0x%llx: %s", to_dev ? "to-device" : "from-device",
                        (unsigned long long)gpa, u50_errname(rc));
    return rc;
}

int u50_dma_write_direct(u50_device_t *d, uint64_t gpa, const void *src, size_t n, const char *reason) {
    return dma_xfer(d, gpa, (void *)src, n, 1, reason, 1);
}

int u50_dma_read_direct(u50_device_t *d, uint64_t gpa, void *dst, size_t n, const char *reason) {
    return dma_xfer(d, gpa, dst, n, 0, reason, 1);
}

static int ownership_check(u50_device_t *d, uint64_t gpa, uint64_t size) {
    int busy, rc = u50_guest_busy(d, &busy);
    if (rc) return rc;
    if (busy && !in_mailbox(gpa, size)) {
        u50_set_err(d, "guest owns guest DRAM while BUSY; host access to 0x%llx refused (warm/cold ownership)",
                    (unsigned long long)gpa);
        return U50_E_BUSY;
    }
    return U50_OK;
}

static int dirty_overlaps(u50_device_t *d, uint64_t gpa, uint64_t size) {
    uint64_t first = (gpa - d->dram_base) / U50_BO_CHUNK_BYTES, last = (gpa - d->dram_base + size - 1) / U50_BO_CHUNK_BYTES;
    for (uint64_t c = first; c <= last && c < d->nchunks; c++) {
        u50_bo_chunk_t *ch = &d->chunks[c];
        if (ch->dirty_lo == ch->dirty_hi) continue;
        uint64_t base = d->dram_base + c * U50_BO_CHUNK_BYTES;
        if (ranges_overlap(gpa, size, base + ch->dirty_lo, ch->dirty_hi - ch->dirty_lo)) return 1;
    }
    return 0;
}

static int any_dirty(u50_device_t *d) {
    for (size_t c = 0; c < d->nchunks; c++)
        if (d->chunks[c].dirty_lo != d->chunks[c].dirty_hi) return 1;
    return 0;
}

int u50_bo_write(u50_device_t *d, uint64_t gpa, const void *src, size_t n) {
    if (!d || (!src && n)) return U50_E_INVAL;
    int rc = u50_check_buffer(d, gpa, n);
    if (rc) return rc;
    const uint8_t *s = (const uint8_t *)src;
    while (n) {
        uint64_t rel = gpa - d->dram_base;
        u50_bo_chunk_t *ch = &d->chunks[rel / U50_BO_CHUNK_BYTES];
        uint64_t off = rel % U50_BO_CHUNK_BYTES;
        size_t take = (size_t)(U50_BO_CHUNK_BYTES - off);
        if (take > n) take = n;
        if (!ch->shadow && !(ch->shadow = (uint8_t *)malloc(U50_BO_CHUNK_BYTES))) return U50_E_NOMEM;
        memcpy(ch->shadow + off, s, take);
        if (ch->dirty_lo == ch->dirty_hi) ch->dirty_lo = off, ch->dirty_hi = off + take;
        else {
            if (off < ch->dirty_lo) ch->dirty_lo = off;
            if (off + take > ch->dirty_hi) ch->dirty_hi = off + take;
        }
        gpa += take, s += take, n -= take;
    }
    return U50_OK;
}

int u50_sync(u50_device_t *d, uint64_t gpa, size_t n, unsigned direction) {
    if (!d || (direction != U50_SYNC_TO_DEVICE && direction != U50_SYNC_FROM_DEVICE)) return U50_E_INVAL;
    int rc = u50_check_buffer(d, gpa, n);
    if (rc) return rc;
    if (!d->caps.programmed) return U50_E_STATE;
    if ((rc = ownership_check(d, gpa, n))) return rc;
    if ((rc = u50_wait_hbm_ready(d, U50_HBM_READY_TIMEOUT_MS))) return rc;
    uint64_t first = (gpa - d->dram_base) / U50_BO_CHUNK_BYTES, last = (gpa - d->dram_base + n - 1) / U50_BO_CHUNK_BYTES;
    if (direction == U50_SYNC_FROM_DEVICE && dirty_overlaps(d, gpa, n)) {
        u50_set_err(d, "sync from device would discard unsynced host writes at 0x%llx", (unsigned long long)gpa);
        return U50_E_DMA_UNSYNCED;
    }
    for (uint64_t c = first; c <= last; c++) {
        u50_bo_chunk_t *ch = &d->chunks[c];
        uint64_t base = d->dram_base + c * U50_BO_CHUNK_BYTES;
        if (direction == U50_SYNC_TO_DEVICE) {
            if (ch->dirty_lo == ch->dirty_hi) continue;
            rc = u50_dma_write_direct(d, base + ch->dirty_lo, ch->shadow + ch->dirty_lo,
                                      (size_t)(ch->dirty_hi - ch->dirty_lo), "sync_to_device");
            if (rc) return rc;
            ch->dirty_lo = ch->dirty_hi = 0;
        } else {
            uint64_t lo = gpa > base ? gpa - base : 0;
            uint64_t hi = gpa + n < base + U50_BO_CHUNK_BYTES ? gpa + n - base : U50_BO_CHUNK_BYTES;
            if (!ch->shadow && !(ch->shadow = (uint8_t *)malloc(U50_BO_CHUNK_BYTES))) return U50_E_NOMEM;
            rc = u50_dma_read_direct(d, base + lo, ch->shadow + lo, (size_t)(hi - lo), "sync_from_device");
            if (rc) return rc;
        }
    }
    return U50_OK;
}

int u50_upload(u50_device_t *d, uint64_t gpa, const void *src, size_t n) {
    if (!d || (!src && n)) return U50_E_INVAL;
    /* refuse before touching the BO shadow so a rejected upload leaves nothing unsynced behind */
    int rc = u50_check_buffer(d, gpa, n);
    if (rc) return rc;
    if (!d->caps.programmed) return U50_E_STATE;
    if ((rc = ownership_check(d, gpa, n))) return rc;
    rc = u50_bo_write(d, gpa, src, n);
    return rc ? rc : u50_sync(d, gpa, n, U50_SYNC_TO_DEVICE);
}

int u50_download(u50_device_t *d, void *dst, uint64_t gpa, size_t n) {
    if (!d || (!dst && n)) return U50_E_INVAL;
    int rc = u50_check_buffer(d, gpa, n);
    if (rc) return rc;
    if (!d->caps.programmed) return U50_E_STATE;
    if ((rc = ownership_check(d, gpa, n))) return rc;
    if (dirty_overlaps(d, gpa, n)) {
        u50_set_err(d, "download of 0x%llx overlaps host writes not yet synced to the device",
                    (unsigned long long)gpa);
        return U50_E_DMA_UNSYNCED;
    }
    if ((rc = u50_wait_hbm_ready(d, U50_HBM_READY_TIMEOUT_MS))) return rc;
    return u50_dma_read_direct(d, gpa, dst, n, "download");
}

int u50_verify_readback(u50_device_t *d, uint64_t gpa, uint64_t size, const char *sha256_hex) {
    uint8_t buf[1 << 16];
    u50_sha256_t s;
    uint8_t dg[32];
    char hex[65];
    u50_sha256_init(&s);
    for (uint64_t off = 0; off < size;) {
        size_t take = (size_t)(size - off < sizeof(buf) ? size - off : sizeof(buf));
        int rc = dma_xfer(d, gpa + off, buf, take, 0, "readback_verify", off == 0);
        if (rc) return rc;
        u50_sha256_update(&s, buf, take);
        off += take;
    }
    u50_sha256_final(&s, dg);
    u50_hex(dg, 32, hex);
    if (strcmp(hex, sha256_hex) != 0) {
        u50_set_err(d, "HBM readback of [0x%llx, +0x%llx) has SHA-256 %s, expected %s", (unsigned long long)gpa,
                    (unsigned long long)size, hex, sha256_hex);
        return U50_E_HASH;
    }
    return U50_OK;
}

size_t u50_dma_log(const u50_device_t *d, const u50_dma_event_t **events, uint64_t *total) {
    if (!d) return 0;
    if (events) *events = d->dma;
    if (total) *total = d->dma_total;
    return d->dma_total < U50_DMA_LOG_MAX ? (size_t)d->dma_total : U50_DMA_LOG_MAX;
}

/* ---------------- telemetry (BOARD-007..010, HOST-008) ---------------- */
int u50_read_telemetry(u50_device_t *d, u50_telemetry_t *t) {
    if (!d || !t) return U50_E_INVAL;
    memset(t, 0, sizeof(*t));
    t->power_limit_w = U50_CARD_POWER_LIMIT_W;
    t->temp_limit_c = U50_DEFAULT_TEMP_LIMIT_C;
    const char *lim = getenv("U50_TEMP_LIMIT_C");
    if (lim && *lim) { /* operator override, never above the 90 C ceiling */
        char *end;
        double v = strtod(lim, &end);
        if (end != lim && !*end && v > 0) t->temp_limit_c = v < U50_MAX_TEMP_LIMIT_C ? v : U50_MAX_TEMP_LIMIT_C;
    }
    if (d->lost) return U50_E_DEVICE_LOST;
    int rc = d->ops->telemetry(d->ctx, t);
    if (rc == U50_E_DEVICE_LOST) return lost(d);
    if (rc) {
        t->valid = 0;
        u50_set_err(d, "power / thermal telemetry unavailable (%s)", u50_errname(rc));
        return U50_E_TELEMETRY;
    }
    return U50_OK;
}

int u50_check_telemetry(u50_device_t *d, u50_telemetry_t *out) {
    u50_telemetry_t t;
    int rc = u50_read_telemetry(d, &t);
    if (out) *out = t;
    if (rc) return rc;
    if (!t.valid) {
        u50_set_err(d, "power / FPGA / HBM temperature telemetry incomplete (%s)", t.source[0] ? t.source : "no source");
        return U50_E_TELEMETRY;
    }
    if (t.throttling || !t.airflow_ok || t.board_power_w >= t.power_limit_w || t.fpga_temp_c >= t.temp_limit_c ||
        t.hbm_temp_c >= t.temp_limit_c) {
        u50_set_err(d, "telemetry gate: power %.1f W (limit %.0f W), FPGA %.1f C / HBM %.1f C (limit %.0f C), "
                       "throttling %d, airflow %s", t.board_power_w, t.power_limit_w, t.fpga_temp_c, t.hbm_temp_c,
                    t.temp_limit_c, t.throttling, t.airflow_ok ? "ok" : "insufficient");
        return U50_E_THERMAL;
    }
    return U50_OK;
}

/* ---------------- programming (volatile only, BOARD-010) ---------------- */
static int ends_with(const char *s, const char *suf) {
    size_t a = strlen(s), b = strlen(suf);
    return a >= b && strcasecmp(s + a - b, suf) == 0;
}

static int contains_ci(const char *s, const char *needle) {
    size_t n = strlen(needle);
    for (; *s; s++)
        if (strncasecmp(s, needle, n) == 0) return 1;
    return 0;
}

static int lv_sku(const char *sku) { return strcmp(sku, "A-U50-P00G-LV-G") == 0; }

/*
 * Alveo DFx-2RP shells report their base partition name via XRT (e.g.
 * "xilinx_u50_gen3x16_xdma_base_5"), while Vitis .xclbin headers carry the
 * matching development platform VBNV ("xilinx_u50_gen3x16_xdma_5_202210_1").
 * Accept either an exact match or a matching <prefix>_base_<gen> <->
 * <prefix>_<gen>_<ver> pair; XRT load_xclbin() also enforces the interface UUID.
 */
static int shell_matches_platform(const char *platform, const char *shell) {
    if (!shell[0] || strcmp(platform, shell) == 0) return 1;
    const char *base = strstr(shell, "_base_");
    if (!base) return 0;
    size_t pre_len = (size_t)(base - shell);
    const char *gen = base + 6;
    size_t gen_len = strlen(gen);
    if (!gen_len) return 0;
    return strncmp(platform, shell, pre_len) == 0 && platform[pre_len] == '_' &&
           strncmp(platform + pre_len + 1, gen, gen_len) == 0 &&
           (platform[pre_len + 1 + gen_len] == '_' || platform[pre_len + 1 + gen_len] == '\0');
}

/* xclbin (axlf): magic "xclbin2\0"; axlf_header.m_platformVBNV[64] at byte 352. */
static int check_xclbin(u50_device_t *d, const uint8_t *buf, size_t len, char *platform, size_t plen) {
    if (len < 416 || memcmp(buf, "xclbin2\0", 8) != 0) {
        u50_set_err(d, "not an xclbin (axlf magic 'xclbin2' missing)");
        return U50_E_WRONG_SHELL;
    }
    memcpy(platform, buf + 352, plen - 1 < 64 ? plen - 1 : 64);
    platform[plen - 1 < 64 ? plen - 1 : 64] = 0;
    int is_lv = contains_ci(platform, "u50lv");
    if (!contains_ci(platform, "u50") || is_lv != lv_sku(d->board.sku) ||
        !shell_matches_platform(platform, d->board.shell)) {
        u50_set_err(d, "xclbin platform '%s' does not match the installed shell '%s' (SKU %s)", platform,
                    d->board.shell, d->board.sku);
        return U50_E_WRONG_SHELL;
    }
    return U50_OK;
}

/* Vivado .bit header: 0x0009 + 9 bytes + 0x0001 'a', then keyed fields; 'b' holds the part name. */
static int check_bit(u50_device_t *d, const uint8_t *buf, size_t len, char *part, size_t plen) {
    static const uint8_t pre[] = {0x00, 0x09, 0x0f, 0xf0, 0x0f, 0xf0, 0x0f, 0xf0, 0x0f, 0xf0, 0x00, 0x00, 0x01};
    size_t p = sizeof(pre);
    part[0] = 0;
    if (len < p || memcmp(buf, pre, p) != 0) {
        u50_set_err(d, "not a Vivado .bit file");
        return U50_E_WRONG_SHELL;
    }
    while (p + 3 <= len) {
        uint8_t key = buf[p];
        if (key == 'e') break;
        size_t l = (size_t)buf[p + 1] << 8 | buf[p + 2];
        if (p + 3 + l > len) break;
        if (key == 'b') {
            size_t c = l < plen ? l : plen - 1;
            memcpy(part, buf + p + 3, c);
            part[c] = 0;
            part[strcspn(part, "\0")] = 0;
        }
        p += 3 + l;
    }
    const char *want = lv_sku(d->board.sku) ? U50_PART_U50LV : U50_PART_U50;
    if (strcasecmp(part, want) != 0) {
        u50_set_err(d, "bitstream part '%s' does not match %s (SKU %s)", part, want, d->board.sku);
        return U50_E_WRONG_SHELL;
    }
    return U50_OK;
}

int u50_program(u50_device_t *d, const char *path) {
    if (!d || !path || !*path) return U50_E_INVAL;
    if (d->lost) return U50_E_DEVICE_LOST;
    if (ends_with(path, ".mcs") || ends_with(path, ".prm") || ends_with(path, ".bin") || contains_ci(path, "golden") ||
        contains_ci(path, "qspi") || contains_ci(path, "flash")) {
        /* reason first: a long path must not push it out of the bounded message */
        u50_set_err(d, "the golden QSPI recovery flash is never written (BOARD-010), only volatile .xclbin / .bit "
                       "images are loaded: refusing '%s'", path);
        return U50_E_PERM;
    }
    int xclbin = ends_with(path, ".xclbin"), bit = ends_with(path, ".bit");
    if (!xclbin && !bit) {
        u50_set_err(d, "unsupported image type '%s' (expected .xclbin or .bit)", path);
        return U50_E_INVAL;
    }
    uint8_t *buf;
    size_t len;
    char sha[65], platform[96];
    int rc = u50_read_file(path, &buf, &len);
    if (rc) {
        u50_set_err(d, "cannot read %s", path);
        return rc;
    }
    rc = xclbin ? check_xclbin(d, buf, len, platform, sizeof(platform)) : check_bit(d, buf, len, platform, sizeof(platform));
    if (!rc) u50_sha256_hex(buf, len, sha);
    free(buf);
    if (rc) return rc;
    int busy;
    if ((rc = u50_guest_busy(d, &busy))) return rc;
    if (busy) {
        u50_set_err(d, "guest running; halt before reprogramming");
        return U50_E_BUSY;
    }
    if ((rc = d->ops->program(d->ctx, path, sha, platform))) {
        if (!d->err[0] || rc == U50_E_UNSUPPORTED) u50_set_err(d, "backend refused %s: %s", path, u50_errname(rc));
        return rc;
    }
    u50_logf(d, "{\"ev\":\"program\",\"path\":\"%s\",\"sha256\":\"%s\",\"platform\":\"%s\"}", path, sha, platform);
    for (size_t i = 0; i < d->nchunks; i++) d->chunks[i].dirty_lo = d->chunks[i].dirty_hi = 0;
    d->guest.loaded = 0;
    if ((rc = u50_identify(d))) return rc;
    if (!d->caps.programmed) {
        u50_set_err(d, "image loaded but no CacheFlex control block answers at HOST_REG_BASE 0x%x", d->cfg.host_reg_base);
        return U50_E_WRONG_DEVICE;
    }
    u50_strlcpy(d->caps.image_sha256, sha, sizeof(d->caps.image_sha256));
    return U50_OK;
}

/* ---------------- counters (HOST-011) ---------------- */
static int snapshot_once(u50_device_t *d, cf_counter_snapshot_t *s) {
    int rc;
    memset(s, 0, sizeof(*s));
    if ((rc = rd64(d, CF_HREG_CYCLE_LO, &s->cycle)) || (rc = rd64(d, CF_HREG_SPM_READS_LO, &s->spm_reads)) ||
        (rc = rd64(d, CF_HREG_SPM_WRITES_LO, &s->spm_writes)) || (rc = rd64(d, CF_HREG_HBM_BYTES_LO, &s->hbm_bytes)) ||
        (rc = u50_reg_rd(d, CF_HREG_HEARTBEAT, &s->heartbeat)) || (rc = read_status(d, &s->status)) ||
        (rc = u50_reg_rd(d, CF_HREG_ERROR_CODE, &s->error_code)))
        return rc;
    s->host_time_ns = u50_now_ns();
    return U50_OK;
}

int u50_get_counters(u50_device_t *d, cf_counter_snapshot_t *out) {
    cf_counter_snapshot_t a, b;
    if (!d || !out) return U50_E_INVAL;
    if (!d->caps.programmed) return U50_E_STATE;
    if (!(d->caps.capabilities & CF_HREG_CAP_COUNTERS)) return U50_E_UNSUPPORTED;
    int rc = snapshot_once(d, &a);
    if (!rc) rc = snapshot_once(d, &b);
    if (rc) return rc;
    b.consistent = b.cycle >= a.cycle && b.spm_reads >= a.spm_reads && b.spm_writes >= a.spm_writes &&
                   b.hbm_bytes >= a.hbm_bytes;
    *out = b;
    return U50_OK;
}

/* ---------------- reset / quiesce (HREG-05, BOARD-015) ---------------- */
static int wait_quiesced(u50_device_t *d, uint32_t *st_out) {
    uint64_t t0 = u50_now_ns();
    for (;;) {
        uint32_t st;
        int rc = read_status(d, &st);
        if (rc) return rc;
        if (!(st & CF_HREG_STATUS_BUSY) && (st & CF_HREG_STATUS_HALTED)) {
            if (st_out) *st_out = st;
            return U50_OK;
        }
        if (u50_now_ns() - t0 > U50_QUIESCE_TIMEOUT_MS * 1000000ull) {
            u50_set_err(d, "guest did not quiesce (STATUS 0x%x)", st);
            return U50_E_DEVICE_FAULT;
        }
        d->ops->wait_us(d->ctx, 1000);
    }
}

static int axi_quiet(u50_device_t *d) {
    uint64_t a, b;
    int rc = rd64(d, CF_HREG_HBM_BYTES_LO, &a);
    if (rc) return rc;
    d->ops->wait_us(d->ctx, 1000);
    if ((rc = rd64(d, CF_HREG_HBM_BYTES_LO, &b))) return rc;
    if (a != b) {
        u50_set_err(d, "HBM traffic continues after quiesce (%llu -> %llu bytes)", (unsigned long long)a,
                    (unsigned long long)b);
        return U50_E_DEVICE_FAULT;
    }
    return U50_OK;
}

static int halt_and_quiesce(u50_device_t *d, uint32_t done_before) {
    uint32_t st;
    int rc = u50_reg_wr(d, CF_HREG_CONTROL, CF_HREG_CONTROL_HALT);
    if (!rc) rc = wait_quiesced(d, &st);
    if (!rc && (st & CF_HREG_STATUS_DONE) && !done_before) {
        u50_set_err(d, "HALT left a stale DONE");
        return U50_E_DEVICE_FAULT;
    }
    return rc ? rc : axi_quiet(d);
}

int u50_reset(u50_device_t *d, unsigned mode) {
    uint32_t st, err;
    int rc;
    if (!d) return U50_E_INVAL;
    if (d->lost) return U50_E_DEVICE_LOST;
    if (mode == U50_RESET_FULL) {
        rc = d->ops->full_reset(d->ctx);
        if (rc == U50_E_UNSUPPORTED) u50_set_err(d, "card-level reset is not available through this backend "
                                                    "(use 'xbutil reset' out of band)");
        if (rc) return rc;
        for (size_t i = 0; i < d->nchunks; i++) d->chunks[i].dirty_lo = d->chunks[i].dirty_hi = 0;
        d->guest.loaded = 0;
        if ((rc = u50_identify(d))) return rc;
        return d->caps.programmed ? u50_wait_hbm_ready(d, U50_HBM_READY_TIMEOUT_MS) : U50_OK;
    }
    if (mode != U50_RESET_HALT && mode != U50_RESET_SOFT && mode != U50_RESET_CLEAR) return U50_E_INVAL;
    if (!d->caps.programmed) return U50_E_STATE;
    if (mode == U50_RESET_SOFT && !(d->caps.capabilities & CF_HREG_CAP_GUEST_RESET)) return U50_E_UNSUPPORTED;
    if ((rc = read_status(d, &st))) return rc;
    switch (mode) {
    case U50_RESET_HALT:
        return halt_and_quiesce(d, st & CF_HREG_STATUS_DONE);
    case U50_RESET_SOFT:
        if ((rc = u50_reg_wr(d, CF_HREG_CONTROL, CF_HREG_CONTROL_SOFT_RESET)) || (rc = wait_quiesced(d, &st)))
            return rc;
        if ((rc = u50_reg_rd(d, CF_HREG_ERROR_CODE, &err))) return rc;
        if (st & (CF_HREG_STATUS_DONE | CF_HREG_STATUS_FAULT) || err != CF_HREG_ERR_OK) {
            u50_set_err(d, "SOFT_RESET left STATUS 0x%x ERROR_CODE 0x%x", st, err);
            return U50_E_DEVICE_FAULT;
        }
        return axi_quiet(d);
    default: /* CLEAR */
        if ((rc = u50_reg_wr(d, CF_HREG_CONTROL, CF_HREG_CONTROL_CLEAR_DONE_ERROR)) || (rc = read_status(d, &st)) ||
            (rc = u50_reg_rd(d, CF_HREG_ERROR_CODE, &err)))
            return rc;
        if (st & (CF_HREG_STATUS_DONE | CF_HREG_STATUS_FAULT) || err != CF_HREG_ERR_OK) {
            u50_set_err(d, "CLEAR_DONE_ERROR left STATUS 0x%x ERROR_CODE 0x%x", st, err);
            return U50_E_DEVICE_FAULT;
        }
        return U50_OK;
    }
}

/* ---------------- console capture (HREG-12, HOST-LNX-01) ---------------- */
static void console_scan_line(u50_device_t *d, u50_run_info_t *ri) {
    const u50_console_t *c = &d->con;
    if (!ri->kernel_banner_seen && memmem(c->line, c->line_len, U50_KERNEL_BANNER, sizeof(U50_KERNEL_BANNER) - 1))
        ri->kernel_banner_seen = 1;
    const char *marker = d->guest.pid1_marker;
    if (!ri->pid1_seen && marker[0] && memmem(c->line, c->line_len, marker, strlen(marker))) {
        u50_logf(d, "{\"ev\":\"pid1_ready\"}");
        ri->pid1_seen = 1;
    }
    if (!ri->panic_seen && memmem(c->line, c->line_len, U50_PANIC_MARKER, sizeof(U50_PANIC_MARKER) - 1))
        ri->panic_seen = 1;
}

static void console_append(u50_device_t *d, u50_run_info_t *ri, const char *s, size_t n) {
    u50_console_t *c = &d->con;
    if (c->out) {
        errno = 0;
        size_t nw = fwrite(s, 1, n, c->out);
        int e = (nw != n) ? (errno ? errno : EIO) : 0;
        errno = 0;
        int fl = fflush(c->out);
        if (!e && fl != 0) e = errno ? errno : EIO;
        if (!e && ferror(c->out)) e = EIO;
        if (e) {
            if (!c->out_errno) c->out_errno = e;
            if (!ri->console_file_errno) ri->console_file_errno = c->out_errno;
        }
    }
    if (c->len + n <= U50_CONSOLE_MAX) {
        if (c->len + n + 1 > c->cap) {
            size_t cap = c->cap ? c->cap : 4096;
            while (c->len + n + 1 > cap) cap *= 2;
            char *nb = (char *)realloc(c->buf, cap);
            if (nb) c->buf = nb, c->cap = cap;
        }
        if (c->len + n + 1 <= c->cap) {
            memcpy(c->buf + c->len, s, n);
            c->len += n;
            c->buf[c->len] = 0;
        }
    }
    for (size_t i = 0; i < n; i++) {
        if (s[i] == '\n') {
            console_scan_line(d, ri);
            c->line_len = 0;
            continue;
        }
        if (c->line_len == sizeof(c->line)) {
            console_scan_line(d, ri);
            /* Keep enough bytes to match any marker straddling the buffer boundary. */
            size_t keep = sizeof(d->guest.pid1_marker) - 1;
            memmove(c->line, c->line + c->line_len - keep, keep);
            c->line_len = keep;
        }
        c->line[c->line_len++] = s[i];
    }
    if (c->line_len) console_scan_line(d, ri);
    ri->console_bytes += n;
}

static int console_poll(u50_device_t *d, u50_run_info_t *ri) {
    uint8_t hb[16];
    char buf[4096];
    /* Read both LOG_HEAD (0x68) and LOG_TAIL (0x70): guest firmware (sw/firmware/mailbox.h) and
     * cf_u50_tsi_host advance LOG_TAIL as the monotonic write cursor (leaving LOG_HEAD at the
     * oldest byte), while the mock backend advances LOG_HEAD and expects the host to ack LOG_TAIL. */
    int rc = dma_xfer(d, CF_MM_MAILBOX_BASE + CF_MB_LOG_HEAD_OFFSET, hb, 16, 0, "console_head", 0);
    if (rc) return rc;
    uint64_t head = u50_rd64le(hb), tail = u50_rd64le(hb + 8);
    int guest_uses_tail = (d->backend != U50_BACKEND_MOCK) && (tail > head);
    uint64_t produced = guest_uses_tail ? tail : head;
    u50_console_t *c = &d->con;
    if (produced < c->cursor) { /* ring reset by the guest */
        c->cursor = produced;
        c->line_len = 0;
    }
    if (produced - c->cursor > U50_LOG_RING_BYTES) {
        ri->console_dropped += produced - c->cursor - U50_LOG_RING_BYTES;
        c->cursor = produced - U50_LOG_RING_BYTES;
        c->line_len = 0;
    }
    if (produced == c->cursor) return U50_OK;
    while (c->cursor < produced) {
        uint64_t pos = c->cursor % U50_LOG_RING_BYTES;
        size_t take = (size_t)(produced - c->cursor);
        if (take > sizeof(buf)) take = sizeof(buf);
        if (take > U50_LOG_RING_BYTES - pos) take = (size_t)(U50_LOG_RING_BYTES - pos);
        if ((rc = dma_xfer(d, U50_LOG_RING_GPA + pos, buf, take, 0, "console_ring", 0))) return rc;
        console_append(d, ri, buf, take);
        c->cursor += take;
    }
    if (guest_uses_tail) return U50_OK; /* never overwrite the guest's producer pointer */
    u50_wr64le(hb, c->cursor); /* consumer cursor back to the mock guest */
    return dma_xfer(d, CF_MM_MAILBOX_BASE + CF_MB_LOG_TAIL_OFFSET, hb, 8, 1, "console_tail", 0);
}

/* LNX-T13: the only host access to guest DRAM outside the mailbox while the guest runs.  Nothing outside
 * HOST_SHARED passes; who may write which part of it, and when, is the protocol of u50_handoff.h. */
static int ho_xfer(void *ctx, uint64_t gpa, void *buf, size_t n, int to_dev, const char *reason) {
    if (gpa < CF_MM_HOST_SHARED_BASE || n > CF_MM_HOST_SHARED_SIZE ||
        gpa - CF_MM_HOST_SHARED_BASE > CF_MM_HOST_SHARED_SIZE - n)
        return U50_E_RANGE;
    return dma_xfer((u50_device_t *)ctx, gpa, buf, n, to_dev, reason ? reason : "handoff_poll", reason != NULL);
}
static int ho_read(void *ctx, uint64_t gpa, void *buf, size_t n, const char *reason) {
    return ho_xfer(ctx, gpa, buf, n, 0, reason);
}
static int ho_write(void *ctx, uint64_t gpa, const void *buf, size_t n, const char *reason) {
    return ho_xfer(ctx, gpa, (void *)buf, n, 1, reason);
}

/* ---------------- run (HREG-01..07, HOST-005..008, HOST-LNX-01..02) ---------------- */
void u50_run_opts_init(u50_run_opts_t *o) {
    memset(o, 0, sizeof(*o));
    o->timeout_ms = 10000;
    o->poll_us = 1000;
    o->stall_ms = U50_DEFAULT_HEARTBEAT_STALL_MS;
}

static uint32_t new_run_token(void) {
    uint32_t t = 0;
    int fd = open("/dev/urandom", O_RDONLY | O_CLOEXEC);
    if (fd >= 0) {
        if (read(fd, &t, sizeof(t)) != (ssize_t)sizeof(t)) t = 0;
        close(fd);
    }
    if (!t) t = (uint32_t)(u50_now_ns() ^ ((uint64_t)getpid() << 16));
    return t ? t : 1;
}

static int mailbox_init(u50_device_t *d) {
    uint8_t mb[0x80];
    const u50_profile_t *p = u50_profile_by_code(d->caps.hardware_profile_code);
    memset(mb, 0, sizeof(mb));
    u50_wr32le(mb + CF_MB_MAGIC_OFFSET, CF_MB_MAGIC_VALUE);
    u50_wr32le(mb + CF_MB_VERSION_OFFSET, 1);
    u50_wr32le(mb + CF_MB_STATE_OFFSET, CF_MB_STATE_RESET);
    u50_wr32le(mb + CF_MB_VLEN_BITS_OFFSET, d->caps.vlen_bits);
    u50_wr32le(mb + CF_MB_VLENB_OFFSET, d->caps.vlenb);
    u50_wr32le(mb + CF_MB_HARDWARE_PROFILE_CODE_OFFSET, p ? p->code : 0);
    u50_wr32le(mb + CF_MB_SPM_ISA_VERSION_OFFSET, p && p->cf ? CF_SPM_ISA_VERSION : 0);
    u50_wr32le(mb + CF_MB_PROJECT_ABI_VERSION_OFFSET, CF_PROJECT_ABI_VERSION);
    u50_wr32le(mb + CF_MB_BOOT_MODE_OFFSET, (uint32_t)d->guest.boot_mode);
    int rc = u50_dma_write_direct(d, CF_MM_MAILBOX_BASE, mb, sizeof(mb), "mailbox_init");
    if (rc) return rc;
    /* Extension blocks: clear both (no stale telemetry / handoff), then publish the verified Linux
     * boot addresses for linux_* guests and read them back before START (CARD-LNX-01). */
    uint8_t ext[U50_MB_HEADER_PAGE_BYTES - U50_MB_EXT_BASE], back[sizeof(ext)];
    memset(ext, 0, sizeof(ext));
    if (d->guest.boot_mode != (int)CF_BOOT_MODE_BARE_METAL) {
        uint8_t *l = ext + (U50_MB_LNX_OFFSET - U50_MB_EXT_BASE);
        u50_wr32le(l + U50_MB_LNX_MAGIC_OFF, U50_MB_LNX_MAGIC);
        u50_wr32le(l + U50_MB_LNX_VERSION_OFF, U50_MB_LNX_VERSION);
        u50_wr64le(l + U50_MB_LNX_KERNEL_GPA, d->guest.kernel_gpa);
        u50_wr64le(l + U50_MB_LNX_DTB_GPA, d->guest.dtb_gpa);
        u50_wr64le(l + U50_MB_LNX_INITRAMFS_GPA, d->guest.initramfs_gpa);
        u50_wr64le(l + U50_MB_LNX_INITRAMFS_SIZE, d->guest.initramfs_size);
    }
    if ((rc = u50_dma_write_direct(d, CF_MM_MAILBOX_BASE + U50_MB_EXT_BASE, ext, sizeof(ext), "mailbox_ext")) ||
        (rc = u50_dma_read_direct(d, CF_MM_MAILBOX_BASE + U50_MB_EXT_BASE, back, sizeof(back), "mailbox_ext")))
        return rc;
    if (memcmp(ext, back, sizeof(ext)) != 0) {
        u50_set_err(d, "mailbox extension readback mismatch before START");
        return U50_E_AXI;
    }
    return U50_OK;
}

static void mailbox_read(u50_device_t *d, u50_run_info_t *ri) {
    uint8_t mb[U50_MB_HEADER_PAGE_BYTES];
    if (dma_xfer(d, CF_MM_MAILBOX_BASE, mb, sizeof(mb), 0, "mailbox_read", 1)) return;
    const uint8_t *t = mb + U50_MB_TELEM_OFFSET, *l = mb + U50_MB_LNX_OFFSET;
    if (u50_rd32le(t + U50_MB_TELEM_MAGIC_OFF) == U50_MB_TELEM_MAGIC &&
        u50_rd32le(t + U50_MB_TELEM_VERSION_OFF) == U50_MB_TELEM_VERSION) {
        ri->guest_telemetry = 1;
        ri->spm_bridge_ops = u50_rd64le(t + U50_MB_TELEM_SPM_BRIDGE_OPS);
        ri->spm_lsq_ops = u50_rd64le(t + U50_MB_TELEM_SPM_LSQ_OPS);
    }
    ri->linux_handoff = u50_rd32le(l + U50_MB_LNX_MAGIC_OFF) == U50_MB_LNX_MAGIC &&
                        u50_rd64le(l + U50_MB_LNX_DTB_GPA) == d->guest.dtb_gpa && d->guest.dtb_gpa;
    if (u50_rd32le(mb + CF_MB_MAGIC_OFFSET) != CF_MB_MAGIC_VALUE) return;
    ri->mb_state = u50_rd32le(mb + CF_MB_STATE_OFFSET);
    ri->mb_exit_code = u50_rd32le(mb + CF_MB_EXIT_CODE_OFFSET);
    ri->mb_vlen_bits = u50_rd32le(mb + CF_MB_VLEN_BITS_OFFSET);
    ri->mb_vlenb = u50_rd32le(mb + CF_MB_VLENB_OFFSET);
    ri->mb_profile_code = u50_rd32le(mb + CF_MB_HARDWARE_PROFILE_CODE_OFFSET);
    ri->mb_boot_mode = u50_rd32le(mb + CF_MB_BOOT_MODE_OFFSET);
    ri->mb_mcause = u50_rd64le(mb + CF_MB_MCAUSE_OFFSET);
    ri->mb_mepc = u50_rd64le(mb + CF_MB_MEPC_OFFSET);
    ri->mb_mtval = u50_rd64le(mb + CF_MB_MTVAL_OFFSET);
}

static int fault_rc(uint32_t err) {
    switch (err) {
    case CF_HREG_ERR_GUEST_TRAP: return U50_E_GUEST_TRAP;
    case CF_HREG_ERR_TIMEOUT: return U50_E_TIMEOUT;
    case CF_HREG_ERR_ABI_VLEN_MISMATCH: return U50_E_ABI_MISMATCH;
    case CF_HREG_ERR_HBM_AXI_ERROR: return U50_E_AXI;
    case CF_HREG_ERR_BAD_IMAGE_BOUNDS: return U50_E_RANGE;
    default: return U50_E_DEVICE_FAULT;
    }
}

static int is_linux(const u50_device_t *d) { return d->guest.boot_mode != (int)CF_BOOT_MODE_BARE_METAL; }

static int validate_descriptors(u50_device_t *d, const u50_run_opts_t *o, uint64_t entry) {
    u50_guest_info_t *g = &d->guest;
    int rc;
    if ((rc = u50_check_dram_range(d, g->image_gpa, g->image_size, 0))) return rc;
    if ((rc = u50_check_dram_range(d, d->result_gpa, d->result_size, 0))) return rc;
    if ((g->image_gpa | d->result_gpa) % U50_PAGE_BYTES) {
        u50_set_err(d, "IMAGE_ADDR 0x%llx / RESULT_ADDR 0x%llx must be 4 KiB aligned", (unsigned long long)g->image_gpa,
                    (unsigned long long)d->result_gpa);
        return U50_E_ALIGN;
    }
    if (entry & 3u) {
        u50_set_err(d, "entry PC 0x%llx is not 4-byte aligned", (unsigned long long)entry);
        return U50_E_ALIGN;
    }
    if (entry < g->image_gpa || entry - g->image_gpa >= g->image_size) {
        u50_set_err(d, "entry PC 0x%llx outside the image [0x%llx, +0x%llx)", (unsigned long long)entry,
                    (unsigned long long)g->image_gpa, (unsigned long long)g->image_size);
        return U50_E_RANGE;
    }
    if (d->result_size > 0xFFFFFFFFull) {
        u50_set_err(d, "RESULT_SIZE 0x%llx exceeds 4 GiB", (unsigned long long)d->result_size);
        return U50_E_RANGE;
    }
    if (ranges_overlap(d->result_gpa, d->result_size, CF_MM_MAILBOX_BASE, CF_MM_MAILBOX_SIZE) ||
        ranges_overlap(d->result_gpa, d->result_size, CF_MM_CF_SPILL_BACKING_BASE, CF_MM_CF_SPILL_BACKING_SIZE)) {
        u50_set_err(d, "result buffer overlaps the mailbox / log ring or the guest-private spill pool");
        return U50_E_OVERLAP;
    }
    const struct { const char *what; uint64_t gpa, size; } use[] = {{"image", g->image_gpa, g->image_size},
                                                                    {"result", d->result_gpa, d->result_size},
                                                                    {"input", o->input_gpa, o->input_size}};
    for (size_t i = 0; i < sizeof(use) / sizeof(use[0]); i++)
        if (use[i].size && use[i].gpa + use[i].size >= use[i].gpa &&
            ranges_overlap(use[i].gpa, use[i].size, CF_MM_RUN_PARAMS_BASE, CF_MM_RUN_PARAMS_SIZE)) {
            u50_set_err(d, "%s buffer overlaps the reserved run-parameter page [0x%llx, +0x%llx)", use[i].what,
                        (unsigned long long)CF_MM_RUN_PARAMS_BASE, (unsigned long long)CF_MM_RUN_PARAMS_SIZE);
            return U50_E_OVERLAP;
        }
    int ov_img = ranges_overlap(g->image_gpa, g->image_size, d->result_gpa, d->result_size);
    int ov_in = o->input_size && ranges_overlap(o->input_gpa, o->input_size, d->result_gpa, d->result_size);
    if (o->input_size && (rc = u50_check_buffer(d, o->input_gpa, o->input_size))) return rc;
    if (ov_img || ov_in) { /* HREG v1 (ABI 0x00010000) has no in-place declaration: any overlap is rejected */
        u50_set_err(d, "%s buffer overlaps the result buffer [0x%llx, +0x%llx); HREG v1 forbids in-place buffers",
                    ov_img ? "image" : "input", (unsigned long long)d->result_gpa, (unsigned long long)d->result_size);
        return U50_E_OVERLAP;
    }
    return U50_OK;
}

static uint32_t timeout_cycles_for(u50_device_t *d, const u50_run_opts_t *o) {
    if (o->debug_no_watchdog) return 0;
    uint64_t hz = d->cfg.core_clock_hz ? d->cfg.core_clock_hz : U50_MAX_CORE_CLOCK_HZ;
    uint64_t ms = o->timeout_ms ? o->timeout_ms : 1;
    /* Real hardware uses a 32-bit cycle watchdog (~85.9 s at 50 MHz). When the requested
     * wall-clock timeout exceeds 32 bits of cycles, disable the 32-bit device watchdog (0)
     * and let the host wall-clock deadline (o->timeout_ms), heartbeat stall check, and
     * telemetry watchdog enforce the bound instead of prematurely aborting long workloads. */
    if (d->backend != U50_BACKEND_MOCK && (ms > UINT64_MAX / hz || (ms * hz / 1000) > 0xFFFFFFFFull))
        return 0;
    if (ms > UINT64_MAX / hz) return 0xFFFFFFFFu;
    uint64_t c = ms * hz / 1000;
    return c == 0 ? 1 : c > 0xFFFFFFFFull ? 0xFFFFFFFFu : (uint32_t)c;
}

static void host_stop(u50_device_t *d, u50_run_info_t *ri, int rc, const char *why) {
    ri->rc = rc;
    u50_strlcpy(ri->detail, why, sizeof(ri->detail));
    if (halt_and_quiesce(d, 0) == U50_OK) u50_strlcpy(ri->recovery, "halt_quiesced", sizeof(ri->recovery));
    else u50_strlcpy(ri->recovery, "halt_failed", sizeof(ri->recovery));
}

static int finish(u50_device_t *d, u50_run_info_t *ri, int rc) {
    if (d->con.out) {
        if (ferror(d->con.out) && !d->con.out_errno) d->con.out_errno = EIO;
        errno = 0;
        if (fflush(d->con.out) != 0 && !d->con.out_errno) {
            d->con.out_errno = errno ? errno : EIO;
        }
        errno = 0;
        if (fclose(d->con.out) != 0 && !d->con.out_errno) {
            d->con.out_errno = errno ? errno : EIO;
        }
        d->con.out = NULL;
    }
    if (d->con.out_errno && !ri->console_file_errno) {
        ri->console_file_errno = d->con.out_errno;
    }
    if (ri->console_file_errno) {
        if (rc == U50_OK) rc = U50_E_IO;
        if (!ri->detail[0]) {
            snprintf(ri->detail, sizeof(ri->detail),
                     "console output file write/flush/close failed: %s",
                     strerror(ri->console_file_errno));
        }
        if (!d->err[0]) u50_set_err(d, "%s", ri->detail);
    }
    ri->rc = rc;
    ri->end_ns = u50_wall_ns();
    ri->host_transfer_s = d->dma_seconds;
    d->last = *ri;
    if (rc && !d->err[0]) u50_set_err(d, "%s", ri->detail[0] ? ri->detail : u50_strerror(rc));
    u50_logf(d, "{\"ev\":\"run_end\",\"rc\":\"%s\",\"launched\":%d,\"status\":\"0x%x\",\"error_code\":%u}",
             u50_errname(rc), ri->launched, ri->status, ri->device_error);
    return rc;
}

int u50_run_ex(u50_device_t *d, const u50_run_opts_t *opts) {
    u50_run_opts_t o;
    u50_run_info_t ri;
    uint32_t st = 0, v;
    int rc;
    if (!d) return U50_E_INVAL;
    if (opts) o = *opts;
    else u50_run_opts_init(&o);
    if (!o.poll_us) o.poll_us = 1000;
    memset(&ri, 0, sizeof(ri));
    ri.heartbeat_stall_window_ms = o.stall_ms;
    d->err[0] = 0;
    ri.start_ns = u50_wall_ns();
    if (d->lost) return finish(d, &ri, U50_E_DEVICE_LOST);
    if (!d->caps.programmed) {
        u50_set_err(d, "no CacheFlex image programmed");
        return finish(d, &ri, U50_E_STATE);
    }
    if (!d->guest.loaded) {
        u50_set_err(d, "no guest image loaded");
        return finish(d, &ri, U50_E_NO_GUEST);
    }
    uint64_t entry = o.entry ? o.entry : d->guest.entry;
    ri.entry = entry;
    ri.image_gpa = d->guest.image_gpa, ri.image_size = d->guest.image_size;
    ri.result_gpa = d->result_gpa, ri.result_size = d->result_size;
    if ((rc = validate_descriptors(d, &o, entry))) return finish(d, &ri, rc);
    if (any_dirty(d)) {
        u50_set_err(d, "host BO writes not synced to the device before START (non-coherent DMA, HREG-03)");
        return finish(d, &ri, U50_E_DMA_UNSYNCED);
    }
    if ((rc = u50_wait_hbm_ready(d, U50_HBM_READY_TIMEOUT_MS))) return finish(d, &ri, rc);
    if (d->backend == U50_BACKEND_MOCK) {
        uint8_t w[4];
        if ((rc = u50_dma_read_direct(d, entry, w, 4, "entry_probe"))) return finish(d, &ri, rc);
        if (u50_rd32le(w) != U50_MG_MAGIC) {
            u50_set_err(d, "mock backend executes only CFMG scripted guests; RISC-V code needs hw_emu or the board");
            return finish(d, &ri, U50_E_UNSUPPORTED);
        }
    }
    if (o.require_telemetry && (rc = u50_check_telemetry(d, NULL))) return finish(d, &ri, rc);
    if ((rc = read_status(d, &st))) return finish(d, &ri, rc);
    if (st & CF_HREG_STATUS_BUSY) {
        u50_set_err(d, "device busy (STATUS 0x%x)", st);
        return finish(d, &ri, U50_E_BUSY);
    }
    if (st & (CF_HREG_STATUS_DONE | CF_HREG_STATUS_FAULT)) { /* never let a stale DONE / FAULT be read as ours */
        if ((rc = u50_reset(d, U50_RESET_CLEAR))) return finish(d, &ri, rc);
    }
    if ((rc = mailbox_init(d))) return finish(d, &ri, rc);
    d->con.cursor = 0;
    d->con.line_len = 0;
    d->con.len = 0;
    d->con.out_errno = 0;
    errno = 0;
    if (o.console_path && !(d->con.out = fopen(o.console_path, "wb"))) {
        int e = errno ? errno : EIO;
        ri.console_file_errno = e;
        snprintf(ri.detail, sizeof(ri.detail), "cannot write console log %s: %s",
                 o.console_path, strerror(e));
        u50_set_err(d, "%s", ri.detail);
        return finish(d, &ri, U50_E_IO);
    }
    ri.run_token = new_run_token();
    ri.timeout_cycles = timeout_cycles_for(d, &o);
    if ((rc = wr64(d, CF_HREG_ENTRY_PC_LO, entry)) || (rc = wr64(d, CF_HREG_IMAGE_ADDR_LO, d->guest.image_gpa)) ||
        (rc = wr64(d, CF_HREG_IMAGE_SIZE_LO, d->guest.image_size)) || (rc = wr64(d, CF_HREG_RESULT_ADDR_LO, d->result_gpa)) ||
        (rc = u50_reg_wr(d, CF_HREG_RESULT_SIZE, (uint32_t)d->result_size)) ||
        (rc = u50_reg_wr(d, CF_HREG_TIMEOUT_CYCLES, ri.timeout_cycles)) || (rc = u50_reg_wr(d, CF_HREG_RUN_ID, ri.run_token)))
        return finish(d, &ri, rc);
    /* Read back every descriptor before START: a lost / misdecoded AXI-Lite write must not launch. */
    uint64_t e2, ia, is, ra;
    uint32_t rs, tc, rid;
    if ((rc = rd64(d, CF_HREG_ENTRY_PC_LO, &e2)) || (rc = rd64(d, CF_HREG_IMAGE_ADDR_LO, &ia)) ||
        (rc = rd64(d, CF_HREG_IMAGE_SIZE_LO, &is)) || (rc = rd64(d, CF_HREG_RESULT_ADDR_LO, &ra)) ||
        (rc = u50_reg_rd(d, CF_HREG_RESULT_SIZE, &rs)) || (rc = u50_reg_rd(d, CF_HREG_TIMEOUT_CYCLES, &tc)) ||
        (rc = u50_reg_rd(d, CF_HREG_RUN_ID, &rid)))
        return finish(d, &ri, rc);
    if (e2 != entry || ia != d->guest.image_gpa || is != d->guest.image_size || ra != d->result_gpa ||
        rs != (uint32_t)d->result_size || tc != ri.timeout_cycles || rid != ri.run_token) {
        if (rid == U50_ALL_ONES) return finish(d, &ri, lost(d));
        u50_set_err(d, "descriptor readback mismatch before START (AXI-Lite write lost)");
        return finish(d, &ri, U50_E_AXI);
    }
    if ((rc = u50_reg_wr(d, CF_HREG_IRQ_STATUS, CF_HREG_IRQ_DONE_IRQ | CF_HREG_IRQ_FAULT_IRQ)))
        return finish(d, &ri, rc);
    if (u50_cancel_requested()) {
        ri.interrupted = 1;
        u50_set_err(d, "interrupted before START");
        return finish(d, &ri, U50_E_INTERRUPTED);
    }
    const u50_ho_io_t ho_io = {d, ho_read, ho_write};
    if (o.handoff && (rc = u50_handoff_prepare(o.handoff, &ho_io))) {
        u50_set_err(d, "cannot initialise the exchange area in HOST_SHARED: %s", u50_errname(rc));
        return finish(d, &ri, rc);
    }
    cf_counter_snapshot_t cnt_before;
    int have_cnt_before = 0;
    memset(&cnt_before, 0, sizeof(cnt_before));
    if ((d->backend != U50_BACKEND_MOCK || is_linux(d)) && (d->caps.capabilities & CF_HREG_CAP_COUNTERS) &&
        u50_get_counters(d, &cnt_before) == U50_OK)
        have_cnt_before = 1;
    if ((rc = u50_reg_wr(d, CF_HREG_CONTROL, CF_HREG_CONTROL_START)) || (rc = read_status(d, &st)) ||
        (rc = u50_reg_rd(d, CF_HREG_ERROR_CODE, &v)))
        return finish(d, &ri, rc);
    if (!(st & (CF_HREG_STATUS_BUSY | CF_HREG_STATUS_DONE | CF_HREG_STATUS_FAULT))) {
        ri.status = st;
        ri.device_error = v;
        u50_set_err(d, "device rejected START (ERROR_CODE 0x%02x)", v);
        return finish(d, &ri, U50_E_START_REJECTED);
    }
    ri.launched = 1;
    ri.spm_enabled_seen = !!(st & CF_HREG_STATUS_SPM_ENABLED);
    u50_logf(d, "{\"ev\":\"launched\",\"run_token\":%u,\"entry\":\"0x%llx\",\"timeout_cycles\":%u}", ri.run_token,
             (unsigned long long)entry, ri.timeout_cycles);

    uint64_t t0 = u50_now_ns(), last_tel = t0, hb_change = t0, fault_since = 0;
    uint64_t grace_ms = o.timeout_ms / 10 > 100 ? o.timeout_ms / 10 : 100;
    uint64_t deadline = t0 + (o.timeout_ms + grace_ms) * 1000000ull;
    uint32_t hb = 0, hb_prev = 0;
    u50_reg_rd(d, CF_HREG_HEARTBEAT, &hb_prev);
    rc = U50_OK;
    for (;;) {
        int prc = read_status(d, &st);
        if (prc) {
            rc = prc;
            u50_strlcpy(ri.detail, u50_strerror(prc), sizeof(ri.detail));
            break;
        }
        if (st & CF_HREG_STATUS_SPM_ENABLED) ri.spm_enabled_seen = 1;
        /* Bare-metal guest log lines live in L2 until cf_u50_tsi_host flushes the ring before DONE;
         * only poll mid-run for mock or streaming Linux runs so stale HBM bytes are never spliced in. */
        if ((d->backend == U50_BACKEND_MOCK || is_linux(d)) && console_poll(d, &ri) == U50_E_DEVICE_LOST) {
            rc = U50_E_DEVICE_LOST;
            break;
        }
        if (o.handoff && u50_handoff_poll(o.handoff, &ho_io) == U50_E_DEVICE_LOST) {
            rc = U50_E_DEVICE_LOST;
            break;
        }
        if (!(st & CF_HREG_STATUS_BUSY)) break;
        if (ri.panic_seen) {
            host_stop(d, &ri, U50_E_PANIC, "guest kernel panic on the console");
            rc = U50_E_PANIC;
            break;
        }
        if (ri.pid1_seen && o.halt_after_pid1) {
            host_stop(d, &ri, U50_OK, "halted by host after PID-1 readiness");
            break;
        }
        uint64_t now = u50_now_ns();
        if (st & CF_HREG_STATUS_FAULT) { /* published while the AXI side still drains: report it, not a timeout of the host */
            if (!fault_since) fault_since = now;
            if (now - fault_since > U50_QUIESCE_TIMEOUT_MS * 1000000ull) break;
            d->ops->wait_us(d->ctx, o.poll_us);
            continue;
        }
        if (u50_cancel_requested()) {
            ri.interrupted = 1;
            host_stop(d, &ri, U50_E_INTERRUPTED, "interrupted by host signal after launch");
            rc = U50_E_INTERRUPTED;
            break;
        }
        if (now > deadline) {
            ri.timed_out = 2;
            host_stop(d, &ri, U50_E_TIMEOUT, "host wall-clock timeout (device watchdog did not fire)");
            rc = U50_E_TIMEOUT;
            break;
        }
        if (o.stall_ms) {
            int hrc = u50_reg_rd(d, CF_HREG_HEARTBEAT, &hb);
            if (hrc == U50_E_DEVICE_LOST) {
                rc = U50_E_DEVICE_LOST;
                break;
            }
            if (hrc == U50_OK && hb != hb_prev) {
                hb_prev = hb;
                hb_change = now;
            } else if ((now - hb_change) >= o.stall_ms * 1000000ull) {
                ri.timed_out = 3;
                ri.heartbeat_frozen = hb_prev;
                ri.heartbeat_stall_status = st;
                ri.heartbeat_stall_elapsed_ms = (now - hb_change) / 1000000ull;
                host_stop(d, &ri, U50_E_HANG, "HEARTBEAT stalled: no forward progress");
                rc = U50_E_HANG;
                break;
            }
        }
        if (o.require_telemetry && now - last_tel > 20000000ull) {
            last_tel = now;
            int trc = u50_check_telemetry(d, NULL);
            if (trc) {
                host_stop(d, &ri, trc, "power / thermal limit during the run");
                rc = trc;
                break;
            }
        }
        d->ops->wait_us(d->ctx, o.poll_us);
    }
    if (!d->lost) {
        console_poll(d, &ri);
        if (d->con.line_len) console_scan_line(d, &ri);
    }
    if (o.handoff) u50_handoff_finish(o.handoff, &ho_io);
    ri.duration_s = (double)(u50_now_ns() - t0) / 1e9;
    if (d->lost) {
        u50_set_err(d, "device lost during the run");
        return finish(d, &ri, U50_E_DEVICE_LOST);
    }
    /* Preserve the complete error state before any recovery (HREG-06). */
    read_status(d, &ri.status);
    if (ri.status & CF_HREG_STATUS_SPM_ENABLED) ri.spm_enabled_seen = 1;
    u50_reg_rd(d, CF_HREG_ERROR_CODE, &ri.device_error);
    u50_reg_rd(d, CF_HREG_IRQ_STATUS, &ri.irq_status);
    rd64(d, CF_HREG_FAULT_PC_LO, &ri.fault_pc);
    u50_reg_rd(d, CF_HREG_RUN_ID, &ri.run_token_echo);
    u50_reg_rd(d, CF_HREG_RESULT_CHECKSUM, &ri.result_checksum);
    int have_cnt_after = 0;
    if ((d->caps.capabilities & CF_HREG_CAP_COUNTERS) && u50_get_counters(d, &ri.counters) == U50_OK) {
        have_cnt_after = 1;
        if (ri.counters.status & CF_HREG_STATUS_SPM_ENABLED) ri.spm_enabled_seen = 1;
        if (have_cnt_before) {
            if (ri.counters.cycle >= cnt_before.cycle) ri.counters.cycle -= cnt_before.cycle;
            if (ri.counters.spm_reads >= cnt_before.spm_reads) ri.counters.spm_reads -= cnt_before.spm_reads;
            if (ri.counters.spm_writes >= cnt_before.spm_writes) ri.counters.spm_writes -= cnt_before.spm_writes;
            if (ri.counters.hbm_bytes >= cnt_before.hbm_bytes) ri.counters.hbm_bytes -= cnt_before.hbm_bytes;
            ri.counters.heartbeat = (uint32_t)(ri.counters.heartbeat - cnt_before.heartbeat);
        }
    }
    mailbox_read(d, &ri);
    if (ri.timed_out == 3) {
        snprintf(ri.detail, sizeof(ri.detail),
                 "HEARTBEAT stalled at 0x%08x for %llu ms (window %llu ms, status 0x%08x, FAULT_PC 0x%llx, cycles %llu)",
                 ri.heartbeat_frozen,
                 (unsigned long long)ri.heartbeat_stall_elapsed_ms,
                 (unsigned long long)ri.heartbeat_stall_window_ms,
                 ri.heartbeat_stall_status,
                 (unsigned long long)ri.fault_pc,
                 (unsigned long long)ri.counters.cycle);
    }
    if (rc == U50_OK && !ri.recovery[0]) {
        if (ri.status & CF_HREG_STATUS_FAULT) {
            rc = fault_rc(ri.device_error);
            if (rc == U50_E_TIMEOUT) ri.timed_out = 1;
            snprintf(ri.detail, sizeof(ri.detail), "device FAULT, ERROR_CODE 0x%02x, FAULT_PC 0x%llx, mcause %llu",
                     ri.device_error, (unsigned long long)ri.fault_pc, (unsigned long long)ri.mb_mcause);
            if (ri.status & CF_HREG_STATUS_BUSY) { /* guest memory stays off limits until BUSY == 0 */
                size_t n = strlen(ri.detail);
                snprintf(ri.detail + n, sizeof(ri.detail) - n, "; BUSY still set, the AXI side did not drain");
                u50_strlcpy(ri.recovery, "not_quiesced", sizeof(ri.recovery));
            }
        } else if (ri.status & CF_HREG_STATUS_DONE) {
            if (ri.run_token_echo != ri.run_token) {
                rc = U50_E_DEVICE_FAULT;
                u50_strlcpy(ri.detail, "RUN_ID echo mismatch on completion", sizeof(ri.detail));
            } else if (ri.mb_state != CF_MB_STATE_DONE) {
                rc = U50_E_DEVICE_FAULT;
                snprintf(ri.detail, sizeof(ri.detail), "DONE without mailbox state DONE (state %u)", ri.mb_state);
            } else if (ri.mb_exit_code != 0) {
                rc = U50_E_DEVICE_FAULT;
                snprintf(ri.detail, sizeof(ri.detail), "guest exit code %u", ri.mb_exit_code);
            }
        } else {
            rc = U50_E_STATE;
            u50_strlcpy(ri.detail, "guest stopped without DONE or FAULT", sizeof(ri.detail));
        }
    }
    if (rc == U50_OK && (ri.mb_vlen_bits != d->caps.vlen_bits || ri.mb_vlenb * 8 != ri.mb_vlen_bits)) {
        rc = U50_E_ABI_MISMATCH;
        snprintf(ri.detail, sizeof(ri.detail), "guest reported VLEN %u / vlenb %u, device VLEN_BITS %u", ri.mb_vlen_bits,
                 ri.mb_vlenb, d->caps.vlen_bits);
    }
    if (rc == U50_OK && is_linux(d)) {
        int want_spm = d->guest.boot_mode == (int)CF_BOOT_MODE_LINUX_CF_ENABLED;
        int have_spm_counts = have_cnt_before && cnt_before.consistent && have_cnt_after && ri.counters.consistent;
        /* The status bit is live. Per-run counters retain evidence after the guest releases its ways. */
        int used_spm = ri.spm_enabled_seen || (have_spm_counts && (ri.counters.spm_reads > 0 || ri.counters.spm_writes > 0));
        if (!ri.pid1_seen) {
            rc = U50_E_HANG;
            u50_strlcpy(ri.detail, "Linux finished without the PID-1 readiness marker", sizeof(ri.detail));
        } else if (want_spm != used_spm) {
            rc = U50_E_MODE_MISMATCH;
            snprintf(ri.detail, sizeof(ri.detail), "%s: %s", d->guest.boot_mode_name,
                     want_spm ? "no SPM activation observed" : "unexpected SPM activation");
        } else if (d->guest.boot_mode == (int)CF_BOOT_MODE_LINUX_CF_DISABLED && !have_spm_counts) {
            rc = U50_E_MODE_MISMATCH;
            u50_strlcpy(ri.detail, "linux_cf_disabled: cannot verify zero SPM accesses", sizeof(ri.detail));
        }
    }
    /* Linux panic / hang / watchdog recovery (CARD-LNX-01) and heartbeat-stall recovery:
     * soft reset once the evidence is captured. */
    if (rc != U50_OK && rc != U50_E_INTERRUPTED && (is_linux(d) || ri.timed_out == 3) && ri.launched) {
        int rrc = u50_reset(d, U50_RESET_SOFT);
        u50_strlcpy(ri.recovery, rrc == U50_OK ? "soft_reset_ok" : "soft_reset_failed", sizeof(ri.recovery));
    }
    if (rc) u50_set_err(d, "%s", ri.detail[0] ? ri.detail : u50_strerror(rc));
    return finish(d, &ri, rc);
}

int u50_run(u50_device_t *d, uint64_t entry, uint64_t timeout_ms) {
    u50_run_opts_t o;
    u50_run_opts_init(&o);
    o.entry = entry;
    o.timeout_ms = timeout_ms;
    return u50_run_ex(d, &o);
}

int u50_set_result_buffer(u50_device_t *d, uint64_t gpa, uint64_t size) {
    if (!d) return U50_E_INVAL;
    int rc = u50_check_buffer(d, gpa, size);
    if (rc) return rc;
    if (size > 0xFFFFFFFFull) {
        u50_set_err(d, "result buffer larger than 4 GiB");
        return U50_E_RANGE;
    }
    d->result_gpa = gpa;
    d->result_size = size;
    return U50_OK;
}
