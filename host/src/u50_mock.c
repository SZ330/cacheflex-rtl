/*
 * u50_mock.c - register-accurate software model of the HREG-MAP-1 control block and guest DRAM.
 *
 * Models every register at HOST_REG_BASE + 0x0000..0x007C with 32-bit little-endian word access:
 * RO identification, W1P CONTROL with illegal-combination rejection (ERROR_CODE 0x01, no state
 * change), START validation (idle, HBM_READY, no sticky DONE/FAULT -> 0x01; 4-byte aligned entry,
 * 4 KiB aligned IMAGE_ADDR / RESULT_ADDR, non-empty in-window ranges, no image/result overlap, neither of them
 * over the run-parameter page -> 0x02), RW1C IRQ_STATUS, sticky DONE/FAULT with latched ERROR_CODE and FAULT_PC (while FAULT is set
 * a rejected command never overwrites the root-cause ERROR_CODE / FAULT_PC), HALT/SOFT_RESET quiesce
 * with no stale DONE, 64-bit counters whose _LO read latches _HI,
 * HEARTBEAT, the TIMEOUT_CYCLES watchdog and the guest outgoing-request range guard.  Time advances
 * only through wait_us() (cycles = us * clock_mhz), so runs are deterministic.  The guest is the
 * scripted CFMG program of u50_mock_guest.h; the mailbox and console ring follow MEM-MAP-1.  Linux
 * boot modes need the host's Linux handoff block (u50_mailbox_ext.h), as the real OpenSBI / kernel
 * would need the DTB address.  Like every compliant guest on a CacheFlex-capable card, the scripted
 * guest publishes the guest telemetry block before DONE (U50_MG_F_NO_TELEMETRY models one that does not).
 *
 * Selector keys (mock:key=value,...): vlen, mode=bl|cf, sku, serial, bdf, shell, device_id, abi,
 * caps, unprogrammed, hbm_cal (cycles), hbm_fail, dram=emu|u50|<bytes>, flow=none|hs|chain|b,
 * temp, hbm_temp=<C>|none, power, throttle, airflow, telemetry=none, thermal_trip (busy cycles), ignore_watchdog,
 * remove_after (register accesses), clock_mhz, state (persist the device across processes),
 * drain (cycles the AXI side needs after the end of a run: BUSY stays set, and past MOCK_DRAIN_BOUND the fault is
 * published meanwhile and a DONE becomes 0x03), flush_overrun (the cache flush of a finished guest misses its
 * deadline: 0x05 instead of DONE).
 */
#include <stdlib.h>
#include <string.h>

#include "u50_internal.h"
#include "u50_mock_guest.h"

#define MOCK_STATE_MAGIC 0x4B434F4Du /* "MOCK" */
#define MOCK_STATE_VERSION 7u
#define MOCK_DRAIN_BOUND 65536u /* DRAIN_CYCLES of cf_u50_hreg_ctrl.sv */
#define MOCK_N_COUNTERS 4

enum { C_CYCLE = 0, C_SPM_READS = 1, C_SPM_WRITES = 2, C_HBM_BYTES = 3 };

typedef struct mock_guest {
    uint32_t active;
    uint32_t op, flags, arg, hang;
    uint64_t entry, in_gpa, in_size, work, aux, text_gpa;
    uint64_t elapsed;   /* cycles since START */
    uint64_t progress;  /* forward-progress cycles (drives HEARTBEAT) */
    uint64_t text_done; /* console bytes emitted */
    uint64_t bridge_ops, lsq_ops;
    /* HANDOFF: the block published last; half: only its first line has reached HBM */
    u50_ho_block_t ho;
    uint32_t ho_half;
} mock_guest_t;

typedef struct mock_regs {
    uint32_t magic, version;
    /* configuration */
    uint32_t device_id, abi_version, caps, vlen_bits, programmed, hbm_fail, clock_mhz;
    uint32_t host_reg_base;
    uint64_t dram_size, hbm_cal_cycles, hbm_cal_left;
    double temp_c, hbm_temp_c, power_w;
    uint32_t throttle, airflow_ok, telemetry_ok, ignore_watchdog, removed, hbm_temp_ok;
    uint64_t thermal_trip_cycles;
    int64_t remove_after, accesses;
    /* registers */
    uint32_t status, error_code, irq_status, result_size, timeout_cycles, run_id, heartbeat, result_checksum;
    uint64_t entry_pc, image_addr, image_size, result_addr, latched_entry, fault_pc;
    uint64_t cnt[MOCK_N_COUNTERS];
    uint32_t hi_latch[MOCK_N_COUNTERS];
    uint64_t busy_cycles_total, now_cycles;
    /* end of a run: the event waits here until the AXI side has drained (host_registers.completion_rules) */
    uint64_t drain_cycles, drained, pend_pc;
    uint32_t flush_overrun, pend, pend_code, published;
    mock_guest_t g;
    char sku[32], serial[40], bdf[32], shell[96], image_sha[65];
} mock_regs_t;

typedef struct mock_dev {
    mock_regs_t r;
    uint8_t **pages;
    size_t npages;
    char state_path[512];
} mock_dev_t;

/* ---------------- guest DRAM ---------------- */
static int in_dram(const mock_dev_t *m, uint64_t gpa, uint64_t n) {
    return gpa >= CF_MM_DRAM_BASE && n <= m->r.dram_size && gpa - CF_MM_DRAM_BASE <= m->r.dram_size - n;
}

static uint8_t *page(mock_dev_t *m, uint64_t gpa, int create) {
    size_t idx = (size_t)((gpa - CF_MM_DRAM_BASE) / U50_PAGE_BYTES);
    if (idx >= m->npages) return NULL;
    if (!m->pages[idx] && create) m->pages[idx] = (uint8_t *)calloc(1, U50_PAGE_BYTES);
    return m->pages[idx];
}

static void mem_write(mock_dev_t *m, uint64_t gpa, const void *src, size_t n) {
    const uint8_t *s = (const uint8_t *)src;
    while (n) {
        size_t off = (size_t)(gpa % U50_PAGE_BYTES), take = U50_PAGE_BYTES - off;
        if (take > n) take = n;
        uint8_t *pg = page(m, gpa, 1);
        if (pg) memcpy(pg + off, s, take);
        gpa += take, s += take, n -= take;
    }
}

static void mem_read(mock_dev_t *m, uint64_t gpa, void *dst, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    while (n) {
        size_t off = (size_t)(gpa % U50_PAGE_BYTES), take = U50_PAGE_BYTES - off;
        if (take > n) take = n;
        uint8_t *pg = page(m, gpa, 0);
        if (pg) memcpy(d, pg + off, take);
        else memset(d, 0, take);
        gpa += take, d += take, n -= take;
    }
}

static void mb_w32(mock_dev_t *m, uint32_t off, uint32_t v) {
    uint8_t b[4];
    u50_wr32le(b, v);
    mem_write(m, CF_MM_MAILBOX_BASE + off, b, 4);
}
static void mb_w64(mock_dev_t *m, uint32_t off, uint64_t v) {
    uint8_t b[8];
    u50_wr64le(b, v);
    mem_write(m, CF_MM_MAILBOX_BASE + off, b, 8);
}
static uint32_t mb_r32(mock_dev_t *m, uint32_t off) {
    uint8_t b[4];
    mem_read(m, CF_MM_MAILBOX_BASE + off, b, 4);
    return u50_rd32le(b);
}
static uint64_t mb_r64(mock_dev_t *m, uint32_t off) {
    uint8_t b[8];
    mem_read(m, CF_MM_MAILBOX_BASE + off, b, 8);
    return u50_rd64le(b);
}

/* ---------------- device state machine ---------------- */
static uint32_t profile_code(const mock_dev_t *m) {
    const u50_profile_t *p = u50_profile_for(m->r.vlen_bits, (m->r.caps & CF_HREG_CAP_CACHEFLEX_SPM) != 0);
    return p ? p->code : 0;
}

enum { PEND_NONE, PEND_HALT, PEND_DONE, PEND_FAULT, PEND_RESET };
static void soft_reset(mock_dev_t *m);

static void publish_fault(mock_dev_t *m) {
    if (m->r.published) return;
    m->r.published = 1;
    m->r.fault_pc = m->r.pend_pc;
    m->r.error_code = m->r.pend_code;
    m->r.status |= CF_HREG_STATUS_FAULT;
    m->r.irq_status |= CF_HREG_IRQ_FAULT_IRQ;
}

/* The AXI side is idle: BUSY clears, and the event of the run takes effect unless it was published before. */
static void run_drained(mock_dev_t *m) {
    uint32_t kind = m->r.pend;
    m->r.pend = PEND_NONE;
    m->r.status &= ~CF_HREG_STATUS_BUSY;
    m->r.status |= CF_HREG_STATUS_HALTED;
    if (kind == PEND_RESET) soft_reset(m);
    if (kind == PEND_FAULT) publish_fault(m);
    if (kind == PEND_DONE) {
        m->r.status |= CF_HREG_STATUS_DONE;
        m->r.irq_status |= CF_HREG_IRQ_DONE_IRQ;
    }
}

static void run_end(mock_dev_t *m, uint32_t kind) {
    memset(&m->r.g, 0, sizeof(m->r.g));
    m->r.status &= ~CF_HREG_STATUS_SPM_ENABLED;
    m->r.pend = kind;
    m->r.drained = 0;
    m->r.published = 0;
    if (!m->r.drain_cycles) run_drained(m);
}

static void drain(mock_dev_t *m, uint64_t n) {
    mock_regs_t *r = &m->r;
    r->drained += n;
    if (r->drained >= r->drain_cycles) {
        run_drained(m);
        return;
    }
    if (r->drained < MOCK_DRAIN_BOUND) return;
    if (r->pend == PEND_DONE) {
        r->pend = PEND_FAULT;
        r->pend_code = CF_HREG_ERR_HBM_AXI_ERROR;
        r->pend_pc = r->latched_entry;
    }
    if (r->pend == PEND_FAULT) publish_fault(m);
}

/* Command rejection: ERROR_CODE reports it unless a sticky FAULT holds the root cause. */
static void reject(mock_dev_t *m, uint32_t code) {
    if (!(m->r.status & CF_HREG_STATUS_FAULT)) m->r.error_code = code;
}

static void guest_fault(mock_dev_t *m, uint32_t code, uint64_t pc, uint32_t mb_state, uint64_t mcause) {
    m->r.pend_pc = pc;
    m->r.pend_code = code;
    run_end(m, PEND_FAULT);
    mb_w32(m, CF_MB_STATE_OFFSET, mb_state);
    if (mb_state == CF_MB_STATE_TRAPPED) {
        mb_w64(m, CF_MB_MCAUSE_OFFSET, mcause);
        mb_w64(m, CF_MB_MEPC_OFFSET, pc);
        mb_w64(m, CF_MB_MTVAL_OFFSET, 0);
    }
}

static void guest_done(mock_dev_t *m, uint32_t exit_code) {
    const mock_guest_t g = m->r.g;
    if ((m->r.caps & CF_HREG_CAP_CACHEFLEX_SPM) && !(g.flags & U50_MG_F_NO_TELEMETRY)) {
        /* guest telemetry block (u50_mailbox_ext.h), published before DONE */
        uint8_t t[U50_MB_EXT_BLOCK_BYTES];
        memset(t, 0, sizeof(t));
        u50_wr32le(t + U50_MB_TELEM_MAGIC_OFF, U50_MB_TELEM_MAGIC);
        u50_wr32le(t + U50_MB_TELEM_VERSION_OFF, U50_MB_TELEM_VERSION);
        u50_wr64le(t + U50_MB_TELEM_SPM_BRIDGE_OPS, g.bridge_ops);
        u50_wr64le(t + U50_MB_TELEM_SPM_LSQ_OPS, g.lsq_ops);
        mem_write(m, CF_MM_MAILBOX_BASE + U50_MB_TELEM_OFFSET, t, sizeof(t));
    }
    m->r.pend_code = CF_HREG_ERR_TIMEOUT;
    m->r.pend_pc = g.entry;
    run_end(m, m->r.flush_overrun ? PEND_FAULT : PEND_DONE);
    mb_w32(m, CF_MB_EXIT_CODE_OFFSET, exit_code);
    mb_w32(m, CF_MB_STATE_OFFSET, CF_MB_STATE_DONE);
}

static void soft_reset(mock_dev_t *m) {
    uint32_t keep = m->r.status & CF_HREG_STATUS_HBM_READY;
    memset(&m->r.g, 0, sizeof(m->r.g));
    m->r.status = keep | CF_HREG_STATUS_HALTED;
    m->r.error_code = CF_HREG_ERR_OK;
    m->r.irq_status = 0;
    m->r.entry_pc = m->r.image_addr = m->r.image_size = m->r.result_addr = m->r.latched_entry = 0;
    m->r.result_size = m->r.timeout_cycles = m->r.run_id = m->r.heartbeat = m->r.result_checksum = 0;
    m->r.fault_pc = 0;
    memset(m->r.cnt, 0, sizeof(m->r.cnt));
    memset(m->r.hi_latch, 0, sizeof(m->r.hi_latch));
}

static int ranges_overlap(uint64_t a, uint64_t an, uint64_t b, uint64_t bn) { return a < b + bn && b < a + an; }

static void do_start(mock_dev_t *m) {
    mock_regs_t *r = &m->r;
    if ((r->status & (CF_HREG_STATUS_BUSY | CF_HREG_STATUS_DONE | CF_HREG_STATUS_FAULT)) ||
        !(r->status & CF_HREG_STATUS_HBM_READY)) {
        reject(m, CF_HREG_ERR_ILLEGAL_CMD_STATE);
        return;
    }
    if ((r->entry_pc & 3u) || (r->image_addr | r->result_addr) % U50_PAGE_BYTES || r->image_size == 0 || r->result_size == 0 ||
        !in_dram(m, r->image_addr, r->image_size) || !in_dram(m, r->result_addr, r->result_size) ||
        r->entry_pc < r->image_addr || r->entry_pc - r->image_addr >= r->image_size ||
        ranges_overlap(r->image_addr, r->image_size, r->result_addr, r->result_size) ||
        ranges_overlap(r->image_addr, r->image_size, CF_MM_RUN_PARAMS_BASE, CF_MM_RUN_PARAMS_SIZE) ||
        ranges_overlap(r->result_addr, r->result_size, CF_MM_RUN_PARAMS_BASE, CF_MM_RUN_PARAMS_SIZE)) {
        reject(m, CF_HREG_ERR_BAD_IMAGE_BOUNDS);
        return;
    }
    r->error_code = CF_HREG_ERR_OK;
    r->latched_entry = r->entry_pc;
    r->status = (r->status & CF_HREG_STATUS_HBM_READY) | CF_HREG_STATUS_BUSY;
    memset(&r->g, 0, sizeof(r->g));
    r->g.active = 1;
    r->g.entry = r->latched_entry;

    /* Guest boot: publish identity in the mailbox (MEM-MAP-1 mailbox_layout). */
    mb_w32(m, CF_MB_MAGIC_OFFSET, CF_MB_MAGIC_VALUE);
    mb_w32(m, CF_MB_VERSION_OFFSET, 1);
    mb_w32(m, CF_MB_STATE_OFFSET, CF_MB_STATE_RUNNING);
    mb_w32(m, CF_MB_VLEN_BITS_OFFSET, r->vlen_bits);
    mb_w32(m, CF_MB_VLENB_OFFSET, r->vlen_bits / 8);
    mb_w32(m, CF_MB_HARDWARE_PROFILE_CODE_OFFSET, profile_code(m));
    mb_w32(m, CF_MB_SPM_ISA_VERSION_OFFSET, (r->caps & CF_HREG_CAP_CACHEFLEX_SPM) ? CF_SPM_ISA_VERSION : 0);
    mb_w32(m, CF_MB_PROJECT_ABI_VERSION_OFFSET, CF_PROJECT_ABI_VERSION);

    uint8_t h[U50_MG_HEADER_BYTES];
    mem_read(m, r->latched_entry, h, sizeof(h));
    if (u50_rd32le(h) != U50_MG_MAGIC || u50_rd16le(h + 4) != U50_MG_VERSION) {
        guest_fault(m, CF_HREG_ERR_GUEST_TRAP, r->latched_entry, CF_MB_STATE_TRAPPED, 2 /* illegal insn */);
        return;
    }
    mock_guest_t *g = &r->g;
    g->op = u50_rd16le(h + 6);
    g->flags = u50_rd32le(h + 8);
    uint32_t want_vlen = u50_rd32le(h + 12);
    g->in_gpa = u50_rd64le(h + 16);
    g->in_size = u50_rd64le(h + 24);
    g->work = u50_rd64le(h + 32);
    g->arg = u50_rd32le(h + 40);
    uint32_t want_profile = u50_rd32le(h + 44);
    g->aux = u50_rd64le(h + 48);
    g->text_gpa = r->latched_entry + u50_rd32le(h + 56);
    if ((want_vlen && want_vlen != r->vlen_bits) || (want_profile && want_profile != profile_code(m))) {
        guest_fault(m, CF_HREG_ERR_ABI_VLEN_MISMATCH, r->latched_entry, CF_MB_STATE_MISMATCH, 0);
        return;
    }
    uint32_t boot_mode = mb_r32(m, CF_MB_BOOT_MODE_OFFSET);
    int spm = (g->flags & (U50_MG_F_USE_SPM | U50_MG_F_ENABLE_SPM)) != 0;
    int transient_spm = g->op == U50_MG_OP_CONSOLE && (g->flags & U50_MG_F_TRANSIENT_SPM);
    if ((spm || transient_spm || boot_mode == CF_BOOT_MODE_LINUX_CF_ENABLED) && !(r->caps & CF_HREG_CAP_CACHEFLEX_SPM)) {
        if (boot_mode == CF_BOOT_MODE_LINUX_CF_ENABLED)
            guest_fault(m, CF_HREG_ERR_ABI_VLEN_MISMATCH, r->latched_entry, CF_MB_STATE_MISMATCH, 0);
        else /* SPM custom instruction on a BL core: illegal instruction */
            guest_fault(m, CF_HREG_ERR_GUEST_TRAP, r->latched_entry + U50_MG_HEADER_BYTES, CF_MB_STATE_TRAPPED, 2);
        return;
    }
    if (boot_mode != CF_BOOT_MODE_BARE_METAL) { /* firmware / kernel locate the DTB, Image, initramfs */
        uint8_t l[U50_MB_EXT_BLOCK_BYTES];
        mem_read(m, CF_MM_MAILBOX_BASE + U50_MB_LNX_OFFSET, l, sizeof(l));
        uint64_t isz = u50_rd64le(l + U50_MB_LNX_INITRAMFS_SIZE);
        if (u50_rd32le(l + U50_MB_LNX_MAGIC_OFF) != U50_MB_LNX_MAGIC ||
            u50_rd32le(l + U50_MB_LNX_VERSION_OFF) != U50_MB_LNX_VERSION ||
            !in_dram(m, u50_rd64le(l + U50_MB_LNX_KERNEL_GPA), 4) || !in_dram(m, u50_rd64le(l + U50_MB_LNX_DTB_GPA), 4) ||
            !isz || !in_dram(m, u50_rd64le(l + U50_MB_LNX_INITRAMFS_GPA), isz)) {
            guest_fault(m, CF_HREG_ERR_GUEST_TRAP, r->latched_entry, CF_MB_STATE_TRAPPED, 5 /* load access fault */);
            return;
        }
    }
    if (spm) r->status |= CF_HREG_STATUS_SPM_ENABLED;
    if (g->op == U50_MG_OP_XOR_COPY && g->work == 0) {
        uint64_t n = g->in_size < r->result_size ? g->in_size : r->result_size;
        g->work = n / 8 + 100; /* 8 bytes per modelled cycle */
    }
    if (g->op == U50_MG_OP_HANG) g->hang = 1;
}

static void console_emit(mock_dev_t *m, uint64_t upto) {
    mock_guest_t *g = &m->r.g;
    uint64_t head = mb_r64(m, CF_MB_LOG_HEAD_OFFSET);
    uint8_t buf[512];
    while (g->text_done < upto) {
        size_t take = (size_t)(upto - g->text_done < sizeof(buf) ? upto - g->text_done : sizeof(buf));
        mem_read(m, g->text_gpa + g->text_done, buf, take);
        for (size_t i = 0; i < take;) {
            uint64_t pos = head % U50_LOG_RING_BYTES;
            size_t chunk = take - i;
            if (chunk > U50_LOG_RING_BYTES - pos) chunk = (size_t)(U50_LOG_RING_BYTES - pos);
            mem_write(m, U50_LOG_RING_GPA + pos, buf + i, chunk);
            head += chunk, i += chunk;
        }
        g->text_done += take;
    }
    mb_w64(m, CF_MB_LOG_HEAD_OFFSET, head);
}

static void guest_finish(mock_dev_t *m) {
    mock_regs_t *r = &m->r;
    mock_guest_t *g = &r->g;
    switch (g->op) {
    case U50_MG_OP_NOP:
        guest_done(m, g->arg);
        break;
    case U50_MG_OP_XOR_COPY: {
        uint64_t n = g->in_size < r->result_size ? g->in_size : r->result_size;
        if (!in_dram(m, g->in_gpa, g->in_size ? g->in_size : 1)) { /* range guard (HREG-07, MEM-012) */
            guest_fault(m, CF_HREG_ERR_HBM_AXI_ERROR, g->entry, CF_MB_STATE_TRAPPED, 5 /* load access fault */);
            return;
        }
        uint8_t *buf = (uint8_t *)malloc(n ? (size_t)n : 1);
        if (!buf) abort();
        mem_read(m, g->in_gpa, buf, (size_t)n);
        uint8_t key[4];
        u50_wr32le(key, g->arg);
        for (uint64_t i = 0; i < n; i++) buf[i] ^= key[i & 3];
        mem_write(m, r->result_addr, buf, (size_t)n);
        r->result_checksum = u50_crc32(0, buf, (size_t)n);
        free(buf);
        r->cnt[C_HBM_BYTES] += 2 * n;
        if (g->flags & U50_MG_F_USE_SPM) { /* one bridge transfer and two LSQ ops per staged line */
            r->cnt[C_SPM_WRITES] += (n + 63) / 64;
            r->cnt[C_SPM_READS] += (n + 63) / 64;
            g->bridge_ops += (n + 63) / 64;
            g->lsq_ops += 2 * ((n + 63) / 64);
        }
        guest_done(m, 0);
        break;
    }
    case U50_MG_OP_TRAP:
        guest_fault(m, CF_HREG_ERR_GUEST_TRAP, g->entry + g->aux, CF_MB_STATE_TRAPPED, g->arg);
        break;
    case U50_MG_OP_AXI_ERROR:
        guest_fault(m, CF_HREG_ERR_HBM_AXI_ERROR, g->entry, CF_MB_STATE_TRAPPED, 7 /* store access fault */);
        break;
    case U50_MG_OP_SPM_FAULT:
        guest_fault(m, CF_HREG_ERR_SPM_OWNER_FAULT, g->entry, CF_MB_STATE_TRAPPED, 24);
        break;
    case U50_MG_OP_SELFCHECK_FAIL:
        guest_fault(m, CF_HREG_ERR_OUTPUT_CHECK_FAIL, g->entry, CF_MB_STATE_DONE, 0);
        break;
    default:
        guest_fault(m, CF_HREG_ERR_GUEST_TRAP, g->entry, CF_MB_STATE_TRAPPED, 2);
        break;
    }
}

/* ---- HANDOFF: the guest's half of u50_handoff.h, with one fault if the program asks for it ---- */
#define HO_GPA(off) (CF_MM_HOST_SHARED_BASE + (uint64_t)(off))

static void ho_publish(mock_dev_t *m, uint32_t state, uint32_t round) {
    mock_guest_t *g = &m->r.g;
    g->ho.magic = U50_HO_GUEST_MAGIC, g->ho.version = U50_HO_VERSION;
    g->ho.state = state, g->ho.round = round, g->ho.bytes = u50_ho_bytes(round);
    g->ho.sum = 0;
    g->ho.sum = u50_ho_sum(&g->ho);
    g->ho_half = g->arg == U50_MG_HO_TORN;
    mem_write(m, HO_GPA(U50_HO_GUEST_CTL), &g->ho, g->ho_half ? U50_HO_LINE : sizeof(g->ho));
}

static void ho_sha(const uint8_t *p, uint32_t n, uint8_t out[32]) {
    u50_sha256_t s;
    u50_sha256_init(&s);
    u50_sha256_update(&s, p, n);
    u50_sha256_final(&s, out);
}

static void ho_answer(mock_dev_t *m, uint32_t round) {
    mock_guest_t *g = &m->r.g;
    const uint32_t fault = round == 2 ? g->arg : 0, bytes = u50_ho_bytes(round);
    uint8_t *p = (uint8_t *)malloc(bytes);
    if (!p) abort();
    mem_read(m, HO_GPA(U50_HO_H2G), p, bytes);
    if (fault == U50_MG_HO_STALE) p[bytes - 1] ^= 1;
    ho_sha(p, bytes, g->ho.h2g_sha);
    for (uint32_t i = 0; i < bytes / 4; i++) u50_wr32le(p + 4 * i, u50_ho_reply(u50_rd32le(p + 4 * i), i, round));
    if (fault == U50_MG_HO_WRONG) p[bytes / 2] ^= 1;
    ho_sha(p, bytes, g->ho.g2h_sha);
    mem_write(m, HO_GPA(U50_HO_G2H), p, fault == U50_MG_HO_UNCLEAN ? bytes - U50_HO_LINE : bytes);
    if (fault == U50_MG_HO_GUARD) mem_write(m, HO_GPA(u50_ho_guard(3)) + 8, p, 4);
    free(p);
    g->ho.stale = u50_ho_warm(round) && g->arg != U50_MG_HO_COLD ? bytes / U50_HO_LINE : 0;
    ho_publish(m, fault == U50_MG_HO_GIVES_UP ? U50_HO_GUEST_FAIL : U50_HO_REPLY, round);
}

static void ho_step(mock_dev_t *m) {
    mock_guest_t *g = &m->r.g;
    u50_ho_block_t h;
    if (g->ho_half) {
        g->ho_half = 0;
        mem_write(m, HO_GPA(U50_HO_GUEST_CTL), &g->ho, sizeof(g->ho));
        return;
    }
    mem_read(m, HO_GPA(U50_HO_HOST_CTL), &h, sizeof(h));
    if (h.magic != U50_HO_HOST_MAGIC || h.sum != u50_ho_sum(&h)) return;
    if (h.state == U50_HO_ABORT || g->ho.state == U50_HO_BYE || g->ho.state == U50_HO_GUEST_FAIL) guest_done(m, 0);
    else if (h.state == U50_HO_READY && !g->ho.state) ho_publish(m, U50_HO_OFFER, 1);
    else if (h.state == U50_HO_DATA && g->ho.state == U50_HO_OFFER && h.round == g->ho.round) ho_answer(m, h.round);
    else if (h.state == U50_HO_ACK && g->ho.state == U50_HO_REPLY && h.round == g->ho.round) {
        if (g->arg == U50_MG_HO_EARLY) guest_done(m, 0);
        else if (h.round == h.rounds) ho_publish(m, U50_HO_BYE, h.round);
        else ho_publish(m, U50_HO_OFFER, h.round + (h.round == 1 && g->arg == U50_MG_HO_ORDER ? 2 : 1));
    }
}

static void advance(mock_dev_t *m, uint64_t n) {
    mock_regs_t *r = &m->r;
    if (r->removed) return;
    r->now_cycles += n;
    if (!(r->status & CF_HREG_STATUS_HBM_READY) && !r->hbm_fail) {
        if (r->hbm_cal_left <= n) r->status |= CF_HREG_STATUS_HBM_READY;
        else r->hbm_cal_left -= n;
    }
    if (r->pend) drain(m, n);
    if (!(r->status & CF_HREG_STATUS_BUSY) || !r->g.active) return;
    mock_guest_t *g = &r->g;
    r->cnt[C_CYCLE] += n;
    r->busy_cycles_total += n;
    if (r->thermal_trip_cycles && r->busy_cycles_total >= r->thermal_trip_cycles) {
        r->temp_c = r->hbm_temp_c = 105.0;
        r->throttle = 1;
    }
    uint64_t before = g->elapsed;
    g->elapsed += n;
    int watchdog = r->timeout_cycles && !r->ignore_watchdog;
    uint64_t limit = watchdog ? r->timeout_cycles : UINT64_MAX;
    if (g->op == U50_MG_OP_HANDOFF && g->elapsed <= limit) {
        ho_step(m);
        if (!g->active || !(r->status & CF_HREG_STATUS_BUSY)) return;
    }
    if (g->op == U50_MG_OP_CONSOLE && !g->hang) {
        if (!before && (g->flags & U50_MG_F_TRANSIENT_SPM)) {
            uint32_t status = r->status;
            r->status |= CF_HREG_STATUS_SPM_ENABLED;
            r->cnt[C_SPM_WRITES]++;
            r->cnt[C_SPM_READS]++;
            g->bridge_ops += 2;
            r->status = status;
        }
        uint64_t t = g->elapsed < limit ? g->elapsed : limit;
        uint64_t upto = t / 50; /* 50 cycles per console byte */
        if (upto > g->aux) upto = g->aux;
        console_emit(m, upto);
        uint64_t prog = g->elapsed < limit ? g->elapsed : limit;
        if (prog > before) r->heartbeat += (uint32_t)(prog / 1024 - before / 1024);
        if (g->text_done >= g->aux) {
            if (g->flags & U50_MG_F_THEN_HANG) g->hang = 1;
            else {
                guest_done(m, g->arg);
                return;
            }
        }
    } else if (!g->hang) {
        uint64_t end = g->work < limit ? g->work : limit;
        uint64_t prog = g->elapsed < end ? g->elapsed : end;
        if (prog > before) r->heartbeat += (uint32_t)(prog / 1024 - before / 1024);
        if (g->elapsed >= g->work && g->work <= limit) {
            guest_finish(m);
            return;
        }
    }
    if (watchdog && g->elapsed > r->timeout_cycles)
        guest_fault(m, CF_HREG_ERR_TIMEOUT, g->entry + (g->elapsed & 0xFFC), CF_MB_STATE_RUNNING, 0);
}

static void do_control(mock_dev_t *m, uint32_t v) {
    if (v == 0) return;
    if ((v & ~0xFu) || (v & (v - 1))) { /* bits [31:4] or more than one command */
        reject(m, CF_HREG_ERR_ILLEGAL_CMD_STATE);
        return;
    }
    switch (v) {
    case CF_HREG_CONTROL_START: do_start(m); break;
    case CF_HREG_CONTROL_HALT: /* discards a DONE that has not taken effect, keeps a fault */
        if (m->r.pend == PEND_DONE) m->r.pend = PEND_HALT;
        else if (!m->r.pend && (m->r.status & CF_HREG_STATUS_BUSY)) run_end(m, PEND_HALT);
        break;
    case CF_HREG_CONTROL_SOFT_RESET: /* acknowledged at once; BUSY says when it has completed */
        if (m->r.pend) m->r.pend = PEND_RESET;
        else if (m->r.status & CF_HREG_STATUS_BUSY) run_end(m, PEND_RESET);
        else soft_reset(m);
        break;
    case CF_HREG_CONTROL_CLEAR_DONE_ERROR:
        m->r.status &= ~(CF_HREG_STATUS_DONE | CF_HREG_STATUS_FAULT);
        m->r.error_code = CF_HREG_ERR_OK;
        m->r.fault_pc = 0;
        break;
    }
}

static int counter_index(uint32_t rel, int *hi) {
    if (rel < CF_HREG_CYCLE_LO || rel > CF_HREG_HBM_BYTES_HI) return -1;
    *hi = ((rel - CF_HREG_CYCLE_LO) / 4) & 1;
    return (int)((rel - CF_HREG_CYCLE_LO) / 8);
}

static int access_ok(mock_dev_t *m, uint32_t abs_off, uint32_t *rel) {
    if (abs_off & 3u || abs_off < m->r.host_reg_base || abs_off - m->r.host_reg_base >= CF_HREG_APERTURE_BYTES)
        return 0;
    *rel = abs_off - m->r.host_reg_base;
    m->r.accesses++;
    if (m->r.remove_after >= 0 && m->r.accesses > m->r.remove_after) m->r.removed = 1;
    return 1;
}

static int mock_reg_read(void *ctx, uint32_t abs_off, uint32_t *val) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    mock_regs_t *r = &m->r;
    uint32_t rel;
    int hi, k;
    if (!access_ok(m, abs_off, &rel)) return U50_E_AXI; /* SLVERR */
    if (r->removed) {
        *val = U50_ALL_ONES; /* PCIe master abort */
        return U50_OK;
    }
    if (!r->programmed) {
        *val = 0;
        return U50_OK;
    }
    if ((k = counter_index(rel, &hi)) >= 0) {
        if (!hi) {
            r->hi_latch[k] = (uint32_t)(r->cnt[k] >> 32);
            *val = (uint32_t)r->cnt[k];
        } else {
            *val = r->hi_latch[k];
        }
        return U50_OK;
    }
    switch (rel) {
    case CF_HREG_DEVICE_ID: *val = r->device_id; break;
    case CF_HREG_ABI_VERSION: *val = r->abi_version; break;
    case CF_HREG_CAPABILITIES: *val = r->caps; break;
    case CF_HREG_VLEN_BITS: *val = r->vlen_bits; break;
    case CF_HREG_CONTROL: *val = 0; break; /* W1P reads as zero */
    case CF_HREG_STATUS: *val = r->status; break;
    case CF_HREG_ERROR_CODE: *val = r->error_code; break;
    case CF_HREG_IRQ_STATUS: *val = r->irq_status; break;
    case CF_HREG_ENTRY_PC_LO: *val = (uint32_t)r->entry_pc; break;
    case CF_HREG_ENTRY_PC_HI: *val = (uint32_t)(r->entry_pc >> 32); break;
    case CF_HREG_IMAGE_ADDR_LO: *val = (uint32_t)r->image_addr; break;
    case CF_HREG_IMAGE_ADDR_HI: *val = (uint32_t)(r->image_addr >> 32); break;
    case CF_HREG_IMAGE_SIZE_LO: *val = (uint32_t)r->image_size; break;
    case CF_HREG_IMAGE_SIZE_HI: *val = (uint32_t)(r->image_size >> 32); break;
    case CF_HREG_RESULT_ADDR_LO: *val = (uint32_t)r->result_addr; break;
    case CF_HREG_RESULT_ADDR_HI: *val = (uint32_t)(r->result_addr >> 32); break;
    case CF_HREG_RESULT_SIZE: *val = r->result_size; break;
    case CF_HREG_TIMEOUT_CYCLES: *val = r->timeout_cycles; break;
    case CF_HREG_HEARTBEAT: *val = r->heartbeat; break;
    case CF_HREG_FAULT_PC_LO: *val = (uint32_t)r->fault_pc; break;
    case CF_HREG_FAULT_PC_HI: *val = (uint32_t)(r->fault_pc >> 32); break;
    case CF_HREG_RUN_ID: *val = r->run_id; break;
    case CF_HREG_RESULT_CHECKSUM: *val = r->result_checksum; break;
    default: *val = 0; break; /* RESERVED */
    }
    return U50_OK;
}

static void set_lo(uint64_t *reg, uint32_t v) { *reg = (*reg & 0xFFFFFFFF00000000ull) | v; }
static void set_hi(uint64_t *reg, uint32_t v) { *reg = (*reg & 0xFFFFFFFFull) | (uint64_t)v << 32; }

static int mock_reg_write(void *ctx, uint32_t abs_off, uint32_t v) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    mock_regs_t *r = &m->r;
    uint32_t rel;
    if (!access_ok(m, abs_off, &rel)) return U50_E_AXI;
    if (r->removed || !r->programmed) return U50_OK; /* posted write lost */
    switch (rel) {
    case CF_HREG_CONTROL: do_control(m, v); break;
    case CF_HREG_IRQ_STATUS: r->irq_status &= ~(v & (CF_HREG_IRQ_DONE_IRQ | CF_HREG_IRQ_FAULT_IRQ)); break;
    case CF_HREG_ENTRY_PC_LO: set_lo(&r->entry_pc, v); break;
    case CF_HREG_ENTRY_PC_HI: set_hi(&r->entry_pc, v); break;
    case CF_HREG_IMAGE_ADDR_LO: set_lo(&r->image_addr, v); break;
    case CF_HREG_IMAGE_ADDR_HI: set_hi(&r->image_addr, v); break;
    case CF_HREG_IMAGE_SIZE_LO: set_lo(&r->image_size, v); break;
    case CF_HREG_IMAGE_SIZE_HI: set_hi(&r->image_size, v); break;
    case CF_HREG_RESULT_ADDR_LO: set_lo(&r->result_addr, v); break;
    case CF_HREG_RESULT_ADDR_HI: set_hi(&r->result_addr, v); break;
    case CF_HREG_RESULT_SIZE: r->result_size = v; break;
    case CF_HREG_TIMEOUT_CYCLES: r->timeout_cycles = v; break;
    case CF_HREG_RUN_ID: r->run_id = v; break;
    default: break; /* RO and RESERVED: writes ignored */
    }
    return U50_OK;
}

static int mock_hbm_write(void *ctx, uint64_t gpa, const void *src, size_t n) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    if (m->r.removed) return U50_E_DEVICE_LOST;
    if (!in_dram(m, gpa, n)) return U50_E_AXI; /* DECERR */
    mem_write(m, gpa, src, n);
    return U50_OK;
}

static int mock_hbm_read(void *ctx, uint64_t gpa, void *dst, size_t n) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    if (m->r.removed) return U50_E_DEVICE_LOST;
    if (!in_dram(m, gpa, n)) return U50_E_AXI;
    mem_read(m, gpa, dst, n);
    return U50_OK;
}

static int mock_wait_us(void *ctx, uint32_t us) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    u50_sleep_us(us);
    advance(m, (uint64_t)us * m->r.clock_mhz);
    return U50_OK;
}

static int mock_program(void *ctx, const char *path, const char *sha, const char *platform) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    (void)path, (void)platform;
    if (m->r.removed) return U50_E_DEVICE_LOST;
    m->r.programmed = 1;
    u50_strlcpy(m->r.image_sha, sha, sizeof(m->r.image_sha));
    soft_reset(m); /* a freshly loaded kernel comes up halted with cleared registers */
    return U50_OK;
}

static int mock_telemetry(void *ctx, u50_telemetry_t *t) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    if (m->r.removed) return U50_E_DEVICE_LOST;
    if (!m->r.telemetry_ok) return U50_E_TELEMETRY;
    t->valid = (int)m->r.hbm_temp_ok; /* all of power, FPGA and HBM temperature */
    t->fpga_temp_c = m->r.temp_c;
    t->hbm_temp_c = m->r.hbm_temp_ok ? m->r.hbm_temp_c : 0;
    t->board_power_w = m->r.power_w;
    t->throttling = (int)m->r.throttle;
    t->airflow_ok = (int)m->r.airflow_ok;
    u50_strlcpy(t->source, "mock", sizeof(t->source));
    return U50_OK;
}

static int mock_board_info(void *ctx, u50_board_info_t *bi) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    u50_strlcpy(bi->sku, m->r.sku, sizeof(bi->sku));
    u50_strlcpy(bi->serial, m->r.serial, sizeof(bi->serial));
    u50_strlcpy(bi->pcie_bdf, m->r.bdf, sizeof(bi->pcie_bdf));
    u50_strlcpy(bi->shell, m->r.shell, sizeof(bi->shell));
    bi->xrt_version[0] = 0;
    u50_strlcpy(bi->environment, "build_only", sizeof(bi->environment));
    return U50_OK;
}

static void free_pages(mock_dev_t *m) {
    for (size_t i = 0; i < m->npages; i++) {
        free(m->pages[i]);
        m->pages[i] = NULL;
    }
}

static int mock_full_reset(void *ctx) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    if (m->r.removed) return U50_E_DEVICE_LOST;
    soft_reset(m);
    m->r.status = CF_HREG_STATUS_HALTED; /* HBM recalibrates after a card reset */
    m->r.hbm_cal_left = m->r.hbm_cal_cycles;
    free_pages(m);
    return U50_OK;
}

/* ---------------- persistence (state=<file>) ---------------- */
static int state_save(mock_dev_t *m) {
    FILE *f = fopen(m->state_path, "wb");
    if (!f) return U50_E_IO;
    int bad = fwrite(&m->r, sizeof(m->r), 1, f) != 1;
    for (size_t i = 0; i < m->npages && !bad; i++) {
        if (!m->pages[i]) continue;
        uint64_t idx = i;
        bad |= fwrite(&idx, sizeof(idx), 1, f) != 1;
        bad |= fwrite(m->pages[i], U50_PAGE_BYTES, 1, f) != 1;
    }
    bad |= fclose(f) != 0;
    return bad ? U50_E_IO : U50_OK;
}

static int state_load(mock_dev_t *m) {
    FILE *f = fopen(m->state_path, "rb");
    if (!f) return 1; /* no saved state: fresh device */
    mock_regs_t r;
    if (fread(&r, sizeof(r), 1, f) != 1 || r.magic != MOCK_STATE_MAGIC || r.version != MOCK_STATE_VERSION) {
        fclose(f);
        return U50_E_IO;
    }
    m->r = r;
    m->npages = (size_t)(r.dram_size / U50_PAGE_BYTES);
    m->pages = (uint8_t **)calloc(m->npages, sizeof(*m->pages));
    if (!m->pages) {
        fclose(f);
        return U50_E_NOMEM;
    }
    uint64_t idx;
    while (fread(&idx, sizeof(idx), 1, f) == 1) {
        if (idx >= m->npages || m->pages[idx]) break;
        m->pages[idx] = (uint8_t *)malloc(U50_PAGE_BYTES);
        if (!m->pages[idx] || fread(m->pages[idx], U50_PAGE_BYTES, 1, f) != 1) break;
    }
    fclose(f);
    return U50_OK;
}

static void mock_close(void *ctx) {
    mock_dev_t *m = (mock_dev_t *)ctx;
    if (m->state_path[0]) state_save(m);
    free_pages(m);
    free(m->pages);
    free(m);
}

static const u50_backend_ops_t g_mock_ops = {
    "mock", mock_reg_read, mock_reg_write, mock_hbm_write, mock_hbm_read, mock_wait_us,
    mock_program, mock_telemetry, mock_board_info, mock_full_reset, mock_close,
};

/* ---------------- configuration ---------------- */
static int kv_u64(const char *args, const char *key, uint64_t *out) {
    char v[64];
    if (!u50_kv_get(args, key, v, sizeof(v))) return 0;
    return u50_parse_u64(v, out) == U50_OK ? 1 : -1;
}

static int kv_double(const char *args, const char *key, double *out) {
    char v[64], *end;
    if (!u50_kv_get(args, key, v, sizeof(v))) return 0;
    *out = strtod(v, &end);
    return *end ? -1 : 1;
}

int u50_mock_open(const char *args, void **ctx, const u50_backend_ops_t **ops, u50_backend_cfg_t *cfg,
                  char *err, size_t errlen) {
    mock_dev_t *m = (mock_dev_t *)calloc(1, sizeof(*m));
    char v[512];
    uint64_t x;
    double d;
    if (!m) return U50_E_NOMEM;
    if (!args) args = "";
    if (u50_kv_get(args, "state", m->state_path, sizeof(m->state_path))) {
        int rc = state_load(m);
        if (rc == U50_OK) goto done;
        if (rc != 1) {
            snprintf(err, errlen, "mock state file %s is corrupt or from another version", m->state_path);
            free(m->pages);
            free(m);
            return U50_E_IO;
        }
    }
    mock_regs_t *r = &m->r;
    r->magic = MOCK_STATE_MAGIC;
    r->version = MOCK_STATE_VERSION;
    r->vlen_bits = 512;
    if (kv_u64(args, "vlen", &x) == 1) r->vlen_bits = (uint32_t)x;
    int cf = 1;
    if (u50_kv_get(args, "mode", v, sizeof(v))) {
        if (strcmp(v, "bl") == 0) cf = 0;
        else if (strcmp(v, "cf") != 0) goto bad;
    }
    r->device_id = CF_HREG_DEVICE_ID_MAGIC;
    r->abi_version = CF_HREG_ABI_VERSION_VALUE;
    r->caps = CF_HREG_CAP_RVV | CF_HREG_CAP_HBM | CF_HREG_CAP_COUNTERS | CF_HREG_CAP_GUEST_RESET |
              CF_HREG_CAP_PRECISE_VECTOR_TRAPS | (cf ? CF_HREG_CAP_CACHEFLEX_SPM : 0);
    if (kv_u64(args, "device_id", &x) == 1) r->device_id = (uint32_t)x;
    if (kv_u64(args, "abi", &x) == 1) r->abi_version = (uint32_t)x;
    if (kv_u64(args, "caps", &x) == 1) r->caps = (uint32_t)x;
    r->programmed = !u50_kv_get(args, "unprogrammed", v, sizeof(v));
    r->hbm_cal_cycles = 100000;
    if (kv_u64(args, "hbm_cal", &x) == 1) r->hbm_cal_cycles = x;
    r->hbm_cal_left = r->hbm_cal_cycles;
    r->hbm_fail = u50_kv_get(args, "hbm_fail", v, sizeof(v)) && strcmp(v, "0") != 0;
    r->status = CF_HREG_STATUS_HALTED; /* guest starts halted until HBM_READY (HREG-01) */
    r->dram_size = CF_MM_DRAM_SIZE_FPGA_HARDWARE_EMULATION;
    if (u50_kv_get(args, "dram", v, sizeof(v))) {
        if (strcmp(v, "u50") == 0) r->dram_size = CF_MM_DRAM_SIZE_U50_BOARD;
        else if (strcmp(v, "emu") == 0) r->dram_size = CF_MM_DRAM_SIZE_FPGA_HARDWARE_EMULATION;
        else if (u50_parse_u64(v, &x) == U50_OK && x && x % U50_PAGE_BYTES == 0 && x <= CF_MM_DRAM_SIZE)
            r->dram_size = x;
        else goto bad;
    }
    r->host_reg_base = CF_HOST_REG_BASE_FLOW_A_AP_CTRL_NONE;
    if (u50_kv_get(args, "flow", v, sizeof(v))) {
        if (strcmp(v, "hs") == 0) r->host_reg_base = CF_HOST_REG_BASE_FLOW_A_AP_CTRL_HS;
        else if (strcmp(v, "chain") == 0) r->host_reg_base = CF_HOST_REG_BASE_FLOW_A_AP_CTRL_CHAIN;
        else if (strcmp(v, "b") == 0) r->host_reg_base = CF_HOST_REG_BASE_FLOW_B_CUSTOM_AXI4_LITE;
        else if (strcmp(v, "none") != 0) goto bad;
    }
    r->clock_mhz = 100;
    if (kv_u64(args, "clock_mhz", &x) == 1 && x > 0 && x < 100000) r->clock_mhz = (uint32_t)x;
    r->temp_c = 45.0;
    r->hbm_temp_c = 40.0;
    r->hbm_temp_ok = 1;
    r->power_w = 18.0;
    r->airflow_ok = 1;
    r->telemetry_ok = 1;
    if (kv_double(args, "temp", &d) == 1) r->temp_c = d;
    if (u50_kv_get(args, "hbm_temp", v, sizeof(v)) && strcmp(v, "none") == 0) r->hbm_temp_ok = 0;
    else if (kv_double(args, "hbm_temp", &d) == 1) r->hbm_temp_c = d;
    if (kv_double(args, "power", &d) == 1) r->power_w = d;
    if (kv_u64(args, "throttle", &x) == 1) r->throttle = x != 0;
    if (kv_u64(args, "airflow", &x) == 1) r->airflow_ok = x != 0;
    if (u50_kv_get(args, "telemetry", v, sizeof(v)) && strcmp(v, "none") == 0) r->telemetry_ok = 0;
    if (kv_u64(args, "thermal_trip", &x) == 1) r->thermal_trip_cycles = x;
    r->ignore_watchdog = u50_kv_get(args, "ignore_watchdog", v, sizeof(v)) && strcmp(v, "0") != 0;
    if (kv_u64(args, "drain", &x) == 1) r->drain_cycles = x;
    r->flush_overrun = u50_kv_get(args, "flush_overrun", v, sizeof(v)) && strcmp(v, "0") != 0;
    r->remove_after = -1;
    if (kv_u64(args, "remove_after", &x) == 1) r->remove_after = (int64_t)x;
    u50_strlcpy(r->sku, "A-U50-P00G-PQ-G", sizeof(r->sku));
    u50_kv_get(args, "sku", r->sku, sizeof(r->sku));
    int lv = strcmp(r->sku, "A-U50-P00G-LV-G") == 0;
    u50_strlcpy(r->shell, lv ? "xilinx_u50lv_gen3x4_xdma_2_202010_1" : "xilinx_u50_gen3x16_xdma_5_202210_1",
                sizeof(r->shell));
    u50_kv_get(args, "shell", r->shell, sizeof(r->shell));
    u50_strlcpy(r->serial, "MOCK00000000", sizeof(r->serial));
    u50_kv_get(args, "serial", r->serial, sizeof(r->serial));
    u50_strlcpy(r->bdf, "mock-0", sizeof(r->bdf));
    u50_kv_get(args, "bdf", r->bdf, sizeof(r->bdf));
    m->npages = (size_t)(r->dram_size / U50_PAGE_BYTES);
    m->pages = (uint8_t **)calloc(m->npages, sizeof(*m->pages));
    if (!m->pages) {
        free(m);
        return U50_E_NOMEM;
    }
done:
    cfg->host_reg_base = m->r.host_reg_base;
    cfg->dram_size = m->r.dram_size;
    cfg->core_clock_hz = (uint64_t)m->r.clock_mhz * 1000000ull;
    *ctx = m;
    *ops = &g_mock_ops;
    return U50_OK;
bad:
    snprintf(err, errlen, "bad mock selector option in '%s'", args);
    free(m);
    return U50_E_INVAL;
}
