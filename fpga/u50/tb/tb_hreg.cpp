// tb_hreg.cpp - unit suite for cf_u50_hreg_ctrl (HREG-MAP-1, HREG-01..13).  The guest and the HBM guard
// are modelled by driving the guest_* / axi_* ports directly.  Build defines: TB_VLEN, TB_CAPS, TB_BASE,
// TB_DRAM_SIZE, TB_DRAIN.
#include "Vcf_u50_hreg_ctrl.h"
#define TB_DATA_W 32
#define TB_AXIL(sig) s_axil_##sig
#include "tb_axi.h"

using namespace tb;

namespace {

// HREG-MAP-1 (contracts/generated/cacheflex_host_regs.h; tests/fpga checks these against the registry)
enum : uint32_t {
    DEVICE_ID = 0x00, ABI_VERSION = 0x04, CAPABILITIES = 0x08, VLEN_BITS = 0x0C, CONTROL = 0x10, STATUS = 0x14,
    ERROR_CODE = 0x18, IRQ_STATUS = 0x1C, ENTRY_PC_LO = 0x20, ENTRY_PC_HI = 0x24, IMAGE_ADDR_LO = 0x28,
    IMAGE_ADDR_HI = 0x2C, IMAGE_SIZE_LO = 0x30, IMAGE_SIZE_HI = 0x34, RESULT_ADDR_LO = 0x38,
    RESULT_ADDR_HI = 0x3C, RESULT_SIZE = 0x40, TIMEOUT_CYCLES = 0x44, CYCLE_LO = 0x48, CYCLE_HI = 0x4C,
    SPM_READS_LO = 0x50, SPM_READS_HI = 0x54, SPM_WRITES_LO = 0x58, SPM_WRITES_HI = 0x5C,
    HBM_BYTES_LO = 0x60, HBM_BYTES_HI = 0x64, HEARTBEAT = 0x68, FAULT_PC_LO = 0x6C, FAULT_PC_HI = 0x70,
    RUN_ID = 0x74, RESULT_CHECKSUM = 0x78, RESERVED = 0x7C,
};
enum : uint32_t { C_START = 1, C_HALT = 2, C_SRESET = 4, C_CLEAR = 8 };
enum : uint32_t { S_BUSY = 1, S_HALTED = 2, S_DONE = 4, S_FAULT = 8, S_HBM = 16, S_SPM = 32 };
enum : uint32_t { E_OK = 0, E_STATE = 1, E_BOUNDS = 2, E_AXI = 3, E_TRAP = 4, E_TIMEOUT = 5, E_SPM = 6, E_CHECK = 7, E_ABI = 8 };
constexpr uint64_t DRAM = 0x80000000ull;

struct H {
    std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};
    std::unique_ptr<Vcf_u50_hreg_ctrl> d{new Vcf_u50_hreg_ctrl{ctx.get()}};
    AxilMaster<Vcf_u50_hreg_ctrl> m{d.get()};
    uint64_t cyc = 0;
    H(bool hbm = true) {
        d->rst_n = 0; d->hbm_ready_i = 0; d->axi_idle_i = 1; d->axi_err_i = 0; d->hbm_bytes_i = 0;
        d->guest_done_i = 0; d->guest_fault_i = 0; d->guest_fault_pend_i = 0; d->guest_fault_code_i = 0; d->guest_fault_pc_i = 0;
        d->guest_pc_i = 0x80000040ull; d->guest_heartbeat_i = 0; d->guest_spm_enabled_i = 0;
        d->guest_spm_reads_i = 0; d->guest_spm_writes_i = 0; d->guest_checksum_i = 0;
        for (int i = 0; i < 4; i++) tick();
        d->rst_n = 1;
        tick();
        d->hbm_ready_i = hbm;
        tick();
    }
    ~H() { d->final(); }
    void tick() {
        m.drive();
        d->clk = 0; d->eval();
        m.sample();
        d->clk = 1; d->eval();
        cyc++;
    }
    void ticks(int n) { while (n--) tick(); }
    uint32_t wr(uint32_t off, uint32_t v, uint32_t strb = 0xF) {
        m.start_write(TB_BASE + off, v, strb);
        for (int i = 0; i < 200 && !m.b_seen; i++) tick();
        TB_CHECK(m.b_seen, "no B for write 0x%x", off);
        return m.bresp;
    }
    uint32_t rd(uint32_t off, uint32_t *resp = nullptr) {
        m.start_read(TB_BASE + off);
        for (int i = 0; i < 200 && !m.r_seen; i++) tick();
        TB_CHECK(m.r_seen, "no R for read 0x%x", off);
        if (resp) *resp = m.rresp;
        else TB_EQ(m.rresp, 0, "RRESP OKAY");
        return m.rdata;
    }
    void wr_ok(uint32_t off, uint32_t v) { TB_EQ(wr(off, v), 0, "BRESP OKAY"); }
    uint32_t st() { return rd(STATUS); }
    uint32_t err() { return rd(ERROR_CODE); }
    uint64_t rd64(uint32_t lo) { uint64_t l = rd(lo); return l | ((uint64_t)rd(lo + 4) << 32); }
    void w64(uint32_t lo, uint64_t v) { wr_ok(lo, (uint32_t)v); wr_ok(lo + 4, (uint32_t)(v >> 32)); }
    void program(uint64_t entry, uint64_t img, uint64_t isz, uint64_t res, uint32_t rsz, uint32_t tmo = 0) {
        w64(ENTRY_PC_LO, entry); w64(IMAGE_ADDR_LO, img); w64(IMAGE_SIZE_LO, isz);
        w64(RESULT_ADDR_LO, res); wr_ok(RESULT_SIZE, rsz); wr_ok(TIMEOUT_CYCLES, tmo);
    }
    void program_ok(uint32_t tmo = 0) { program(DRAM, DRAM, 0x1000, DRAM + 0x100000, 0x1000, tmo); }
    void start_ok() {
        wr_ok(CONTROL, C_START);
        TB_EQ(err(), E_OK, "ERROR_CODE after accepted START");
        TB_EQ(st() & (S_BUSY | S_HALTED), S_BUSY, "STATUS BUSY after START");
        TB_CHECK(d->guest_rst_n_o, "guest released");
        TB_CHECK(!d->axi_isolate_o, "guest AXI connected");
    }
    void pulse(CData &sig) { sig = 1; tick(); sig = 0; }
    void wait_idle(int max = 200) {
        for (int i = 0; i < max && (st() & S_BUSY); i++) tick();
        TB_CHECK(!(st() & S_BUSY), "still BUSY");
    }
    void guest_done(uint32_t sum = 0) { d->guest_checksum_i = sum; pulse(d->guest_done_i); wait_idle(); }
    void guest_fault(uint8_t code, uint64_t pc) {
        d->guest_fault_code_i = code; d->guest_fault_pc_i = pc; pulse(d->guest_fault_i); wait_idle();
    }
};

TB_TEST(identity) {
    H h;
    TB_EQ(h.rd(DEVICE_ID), 0x43465535u, "DEVICE_ID");
    TB_EQ(h.rd(ABI_VERSION), 0x00010000u, "ABI_VERSION");
    TB_EQ(h.rd(CAPABILITIES), (uint32_t)TB_CAPS, "CAPABILITIES");
    TB_EQ(h.rd(VLEN_BITS), (uint32_t)TB_VLEN, "VLEN_BITS");
    TB_EQ(h.rd(CONTROL), 0, "CONTROL reads 0");
    TB_EQ(h.rd(RESERVED), 0, "RESERVED reads 0");
}

TB_TEST(ro_and_reserved_writes_ignored) {
    H h;
    for (uint32_t off : {DEVICE_ID, ABI_VERSION, CAPABILITIES, VLEN_BITS, STATUS, ERROR_CODE, CYCLE_LO, CYCLE_HI,
                         HBM_BYTES_LO, HEARTBEAT, FAULT_PC_LO, FAULT_PC_HI, RESULT_CHECKSUM, RESERVED})
        TB_EQ(h.wr(off, 0xFFFFFFFFu), 0, "RO write OKAY");
    TB_EQ(h.rd(DEVICE_ID), 0x43465535u, "DEVICE_ID unchanged");
    TB_EQ(h.rd(VLEN_BITS), (uint32_t)TB_VLEN, "VLEN unchanged");
    TB_EQ(h.st(), S_HALTED | S_HBM, "STATUS unchanged");
    TB_EQ(h.err(), 0, "ERROR_CODE unchanged");
    TB_EQ(h.rd(RESERVED), 0, "RESERVED still 0");
    TB_EQ(h.rd(HEARTBEAT), 0, "HEARTBEAT unchanged");
}

TB_TEST(rw_registers_readback) {
    H h;
    const uint32_t regs[] = {ENTRY_PC_LO, ENTRY_PC_HI, IMAGE_ADDR_LO, IMAGE_ADDR_HI, IMAGE_SIZE_LO, IMAGE_SIZE_HI,
                             RESULT_ADDR_LO, RESULT_ADDR_HI, RESULT_SIZE, TIMEOUT_CYCLES, RUN_ID};
    uint32_t v = 0x13579BDFu;
    for (uint32_t off : regs) { h.wr_ok(off, v ^ off); }
    for (uint32_t off : regs) TB_EQ(h.rd(off), v ^ off, "RW readback");
    TB_EQ(h.st(), S_HALTED | S_HBM, "no side effect");
}

TB_TEST(slverr_outside_window_and_partial_strobes) {
    H h;
    uint32_t resp = 0;
    h.m.start_read(TB_BASE + 0x80);
    for (int i = 0; i < 50 && !h.m.r_seen; i++) h.tick();
    TB_EQ(h.m.rresp, 2, "read past 0x7C -> SLVERR");
    h.m.start_read(TB_BASE + 0x6);
    for (int i = 0; i < 50 && !h.m.r_seen; i++) h.tick();
    TB_EQ(h.m.rresp, 2, "unaligned read -> SLVERR");
    if (TB_BASE >= 0x100) {
        h.m.start_read(0x0);
        for (int i = 0; i < 50 && !h.m.r_seen; i++) h.tick();
        TB_EQ(h.m.rresp, 2, "read below HOST_REG_BASE -> SLVERR");
    }
    h.m.start_write(TB_BASE + 0x80, 1);
    for (int i = 0; i < 50 && !h.m.b_seen; i++) h.tick();
    TB_EQ(h.m.bresp, 2, "write past 0x7C -> SLVERR");
    TB_EQ(h.wr(RUN_ID, 0xAABBCCDDu, 0x3), 2, "partial-strobe write -> SLVERR");
    TB_EQ(h.rd(RUN_ID, &resp), 0, "partial write ignored");
    TB_EQ(h.wr(CONTROL, C_START, 0x1), 2, "partial CONTROL write -> SLVERR");
    TB_EQ(h.st(), S_HALTED | S_HBM, "no START from a partial write");
}

TB_TEST(starts_halted_until_hbm_ready) {
    H h(false);
    TB_EQ(h.st(), S_HALTED, "STATUS without HBM_READY");
    TB_CHECK(!h.d->guest_rst_n_o, "guest held in reset");
    TB_CHECK(h.d->axi_isolate_o, "guest AXI isolated");
    h.program_ok();
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_STATE, "START before HBM_READY -> 0x01");
    TB_EQ(h.st(), S_HALTED, "still halted");
    TB_CHECK(!h.d->guest_rst_n_o, "guest still in reset");
    h.d->hbm_ready_i = 1;
    h.tick();
    TB_EQ(h.st(), S_HALTED | S_HBM, "HBM_READY visible");
    h.start_ok();
}

TB_TEST(control_noop_and_illegal_combinations) {
    H h;
    h.program_ok();
    h.wr_ok(CONTROL, 0);
    TB_EQ(h.err(), E_OK, "0 is a no-op");
    TB_EQ(h.st(), S_HALTED | S_HBM, "no-op state");
    std::vector<uint32_t> bad;
    for (uint32_t v = 1; v < 16; v++) if (v & (v - 1)) bad.push_back(v);
    for (uint32_t v : {0x10u, 0x20u, 0x80000000u, 0x11u, 0x12u, 0xFFFFFFFFu, 0x100u}) bad.push_back(v);
    for (uint32_t v : bad) {
        h.wr_ok(CONTROL, C_CLEAR);
        h.wr_ok(CONTROL, v);
        TB_EQ(h.err(), E_STATE, fmt("illegal CONTROL 0x%x", v).c_str());
        TB_EQ(h.st(), S_HALTED | S_HBM, "illegal combination changes nothing");
        TB_CHECK(!h.d->guest_rst_n_o, "no START from an illegal combination");
    }
    // while running: illegal combination neither stops nor restarts the guest
    h.wr_ok(CONTROL, C_CLEAR);
    h.start_ok();
    h.wr_ok(CONTROL, C_START | C_HALT);
    TB_EQ(h.err(), E_STATE, "illegal combination while running");
    TB_EQ(h.st() & (S_BUSY | S_HALTED), S_BUSY, "guest keeps running");
    TB_CHECK(h.d->guest_rst_n_o, "guest not reset");
}

struct Cfg { const char *what; uint64_t entry, img, isz, res; uint32_t rsz; };

static const uint64_t PB = 0x8FEFF000ull;           // RUN_PARAMS: [0x8FEFF000, 0x8FF00000) is reserved

TB_TEST(start_looks_at_the_state_first) {
    H h;
    h.program_ok();
    h.start_ok();
    h.program(DRAM, DRAM, 0x1000, PB, 0x1000);
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_STATE, "0x01 while BUSY, although the ranges are bad too");
    h.wr_ok(CONTROL, C_HALT);
    h.wait_idle();
    h.wr_ok(CONTROL, C_CLEAR);
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_BOUNDS, "0x02 in a legal state");
}

TB_TEST(start_bounds_rejections) {
    H h;
    const uint64_t top = DRAM + TB_DRAM_SIZE;
    const Cfg bad[] = {
        {"ENTRY_PC not 4-byte aligned", DRAM + 2, DRAM, 0x1000, DRAM + 0x100000, 0x1000},
        {"IMAGE_ADDR not 4 KiB aligned", DRAM + 0x40, DRAM + 0x40, 0x1000, DRAM + 0x100000, 0x1000},
        {"RESULT_ADDR not 4 KiB aligned", DRAM, DRAM, 0x1000, DRAM + 0x100800, 0x1000},
        {"IMAGE_SIZE zero", DRAM, DRAM, 0, DRAM + 0x100000, 0x1000},
        {"RESULT_SIZE zero", DRAM, DRAM, 0x1000, DRAM + 0x100000, 0},
        {"image below the DRAM window", DRAM - 0x1000, DRAM - 0x1000, 0x1000, DRAM + 0x100000, 0x1000},
        {"image in the MMIO window", 0x02000000, 0x02000000, 0x1000, DRAM + 0x100000, 0x1000},
        {"image end past the window", top - 0x1000, top - 0x1000, 0x2000, DRAM, 0x1000},
        {"image 64-bit wrap", ~0xFFFull, ~0xFFFull, 0x2000, DRAM, 0x1000},
        {"IMAGE_SIZE larger than DRAM", DRAM, DRAM, 0x100000000ull, DRAM + 0x100000, 0x1000},
        {"IMAGE_SIZE_HI garbage", DRAM, DRAM, 0xFFFFFFFF00001000ull, DRAM + 0x100000, 0x1000},
        {"result end past the window", DRAM, DRAM, 0x1000, top - 0x1000, 0x2000},
        {"result above the window", DRAM, DRAM, 0x1000, 0x180000000ull, 0x1000},
        {"result in the unbacked EXTENDED_RAM", DRAM, DRAM, 0x1000, top, 0x1000},
        {"image in the unbacked EXTENDED_RAM", top, top, 0x1000, DRAM, 0x1000},
        {"ENTRY_PC below the image", DRAM + 0xFFC, DRAM + 0x1000, 0x1000, DRAM + 0x100000, 0x1000},
        {"ENTRY_PC at the image end", DRAM + 0x2000, DRAM + 0x1000, 0x1000, DRAM + 0x100000, 0x1000},
        {"ENTRY_PC_HI set", DRAM | (1ull << 40), DRAM, 0x1000, DRAM + 0x100000, 0x1000},
        {"image == result", DRAM, DRAM, 0x1000, DRAM, 0x1000},
        {"result overlaps image tail", DRAM, DRAM, 0x2000, DRAM + 0x1000, 0x1000},
        {"result contains image", DRAM + 0x4000, DRAM + 0x4000, 0x1000, DRAM, 0x10000},
        {"image contains result", DRAM, DRAM, 0x10000, DRAM + 0x4000, 0x100},
        {"result == run-parameter page", DRAM, DRAM, 0x1000, PB, 0x1000},
        {"result ends inside the run-parameter page", DRAM, DRAM, 0x1000, 0x8F000000ull, 0x00EFF001},
        {"result contains the run-parameter page", DRAM, DRAM, 0x1000, 0x8F000000ull, 0x01000000},
        {"image == run-parameter page", PB, PB, 4, DRAM, 0x1000},
        {"image ends inside the run-parameter page", PB - 0x1000, PB - 0x1000, 0x1001, DRAM, 0x1000},
    };
    for (const Cfg &c : bad) {
        h.wr_ok(CONTROL, C_CLEAR);
        h.program(c.entry, c.img, c.isz, c.res, c.rsz);
        h.wr_ok(CONTROL, C_START);
        TB_EQ(h.err(), E_BOUNDS, c.what);
        TB_EQ(h.st(), S_HALTED | S_HBM, c.what);
        TB_CHECK(!h.d->guest_rst_n_o, "%s: guest stays in reset", c.what);
    }
}

TB_TEST(start_bounds_acceptances) {
    H h;
    const uint64_t top = DRAM + TB_DRAM_SIZE;
    const Cfg good[] = {
        {"minimal", DRAM, DRAM, 4, DRAM + 0x1000, 1},
        {"adjacent image / result", DRAM, DRAM, 0x1000, DRAM + 0x1000, 0x1000},
        {"result before image", DRAM + 0x2000, DRAM + 0x2000, 0x1000, DRAM, 0x2000},
        {"image ends at the window top, entry on its last word", top - 4, top - 0x1000, 0x1000, DRAM, 0x1000},
        {"result ends at the run-parameter page", DRAM, DRAM, 0x1000, DRAM + 0x1000, uint32_t(PB - DRAM - 0x1000)},
        {"result starts behind the run-parameter page", DRAM, DRAM, 0x1000, PB + 0x1000, uint32_t(top - PB - 0x1000)},
        {"image ends at the run-parameter page", PB - 4, PB - 0x1000, 0x1000, DRAM, 0x1000},
        {"odd sizes", DRAM + 0x10, DRAM, 0x11, DRAM + 0x3000, 0x123},
    };
    for (const Cfg &c : good) {
        h.program(c.entry, c.img, c.isz, c.res, c.rsz);
        h.start_ok();
        TB_EQ(h.d->guest_entry_pc_o, c.entry, c.what);
        TB_EQ(h.d->guest_image_addr_o, c.img, c.what);
        TB_EQ(h.d->guest_image_size_o, c.isz, c.what);
        TB_EQ(h.d->guest_result_addr_o, c.res, c.what);
        TB_EQ(h.d->guest_result_size_o, c.rsz, c.what);
        h.wr_ok(CONTROL, C_HALT);
        h.wait_idle();
        TB_EQ(h.st(), S_HALTED | S_HBM, "HALT leaves no DONE");
    }
}

TB_TEST(start_latches_guest_view) {
    H h;
    h.wr_ok(RUN_ID, 0xC0FFEE01u);
    h.program(DRAM + 0x100, DRAM, 0x1000, DRAM + 0x2000, 0x800, 12345);
    h.start_ok();
    h.program(DRAM + 0x200, DRAM + 0x10000, 0x2000, DRAM + 0x40000, 0x100, 7);
    h.wr_ok(RUN_ID, 1);
    h.ticks(20);
    TB_EQ(h.d->guest_entry_pc_o, DRAM + 0x100, "entry latched");
    TB_EQ(h.d->guest_image_addr_o, DRAM, "image latched");
    TB_EQ(h.d->guest_result_addr_o, DRAM + 0x2000, "result latched");
    TB_EQ(h.d->guest_result_size_o, 0x800, "result size latched");
    TB_EQ(h.d->guest_run_id_o, 0xC0FFEE01u, "run id latched");
    TB_EQ(h.st() & S_FAULT, 0, "latched TIMEOUT 12345 (not 7) still running");
    TB_EQ(h.rd(ENTRY_PC_LO), (uint32_t)(DRAM + 0x200), "host register shows the new value");
}

TB_TEST(start_while_busy_rejected) {
    H h;
    h.program_ok();
    h.start_ok();
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_STATE, "START while BUSY -> 0x01");
    TB_EQ(h.st() & (S_BUSY | S_FAULT), S_BUSY, "run continues");
    h.guest_done(0x1234);
    TB_EQ(h.st(), S_HALTED | S_HBM | S_DONE, "DONE");
    TB_EQ(h.err(), E_STATE, "ERROR_CODE keeps the rejected command (no FAULT)");
}

TB_TEST(done_sticky_irq_and_clear) {
    H h;
    h.program_ok();
    h.start_ok();
    TB_CHECK(!h.d->irq_o, "no irq yet");
    h.guest_done(0xDEADBEEF);
    TB_EQ(h.st(), S_HALTED | S_HBM | S_DONE, "DONE sticky, HALTED");
    TB_EQ(h.rd(IRQ_STATUS), 1, "DONE_IRQ");
    TB_CHECK(h.d->irq_o, "interrupt asserted");
    TB_EQ(h.rd(RESULT_CHECKSUM), 0xDEADBEEFu, "RESULT_CHECKSUM");
    TB_CHECK(!h.d->guest_rst_n_o && h.d->axi_isolate_o, "guest back in reset and isolated");
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_STATE, "START with DONE set -> 0x01");
    h.wr_ok(IRQ_STATUS, 0);
    TB_EQ(h.rd(IRQ_STATUS), 1, "writing 0 clears nothing");
    h.wr_ok(IRQ_STATUS, 2);
    TB_EQ(h.rd(IRQ_STATUS), 1, "writing FAULT bit leaves DONE bit");
    h.wr_ok(CONTROL, C_CLEAR);
    TB_EQ(h.st(), S_HALTED | S_HBM, "CLEAR_DONE_ERROR clears DONE");
    TB_EQ(h.err(), E_OK, "and ERROR_CODE");
    TB_EQ(h.rd(IRQ_STATUS), 1, "CLEAR_DONE_ERROR leaves IRQ_STATUS (RW1C)");
    h.wr_ok(IRQ_STATUS, 1);
    TB_EQ(h.rd(IRQ_STATUS), 0, "RW1C");
    TB_CHECK(!h.d->irq_o, "interrupt deasserted");
    h.start_ok();
}

TB_TEST(completion_waits_for_axi_drain) {
    H h;
    h.program_ok();
    h.start_ok();
    h.d->axi_idle_i = 0;
    h.d->guest_checksum_i = 7;
    h.pulse(h.d->guest_done_i);
    h.ticks(30);
    TB_EQ(h.st() & (S_BUSY | S_DONE), S_BUSY, "BUSY until the guard drains, DONE not yet visible");
    TB_CHECK(!h.d->guest_rst_n_o, "guest reset while draining");
    TB_CHECK(h.d->axi_isolate_o, "AXI isolated while draining");
    h.d->axi_idle_i = 1;
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_DONE, "DONE after drain");
}

TB_TEST(fault_first_code_preserved) {
    H h;
    h.program_ok();
    h.start_ok();
    h.guest_fault(E_TRAP, 0x80000123ull);
    TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "FAULT sticky");
    TB_EQ(h.err(), E_TRAP, "GUEST_TRAP");
    TB_EQ(h.rd64(FAULT_PC_LO), 0x80000123ull, "FAULT_PC");
    TB_EQ(h.rd(IRQ_STATUS), 2, "FAULT_IRQ");
    // subsequent rejected commands keep the root cause (registry control_rules, host mock)
    h.wr_ok(CONTROL, 0x3);
    TB_EQ(h.err(), E_TRAP, "illegal combination does not overwrite");
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_TRAP, "START with FAULT does not overwrite");
    h.program(DRAM + 2, DRAM, 0x1000, DRAM + 0x100000, 0x1000);
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_TRAP, "bad-bounds START does not overwrite");
    TB_EQ(h.rd64(FAULT_PC_LO), 0x80000123ull, "FAULT_PC preserved");
    h.wr_ok(CONTROL, C_HALT);
    TB_EQ(h.err(), E_TRAP, "HALT while idle keeps the fault");
    TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "FAULT still set");
    h.wr_ok(CONTROL, C_CLEAR);
    TB_EQ(h.st(), S_HALTED | S_HBM, "cleared");
    TB_EQ(h.err(), E_OK, "ERROR_CODE cleared");
    TB_EQ(h.rd64(FAULT_PC_LO), 0, "FAULT_PC cleared");
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_BOUNDS, "without FAULT a rejection reports again");
}

TB_TEST(rejection_without_fault_reports_latest) {
    H h;
    h.program(DRAM + 2, DRAM, 0x1000, DRAM + 0x100000, 0x1000);
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_BOUNDS, "0x02");
    h.wr_ok(CONTROL, 0x6);
    TB_EQ(h.err(), E_STATE, "0x01 replaces 0x02 while no FAULT is latched");
    h.program_ok();
    h.start_ok();
}

TB_TEST(first_event_of_run_wins) {
    H h;
    h.program_ok(100);
    h.start_ok();
    h.d->axi_idle_i = 0;
    h.d->guest_fault_code_i = E_SPM; h.d->guest_fault_pc_i = 0x80000400ull;
    h.pulse(h.d->guest_fault_i);
    h.pulse(h.d->axi_err_i);           // later events while draining are ignored
    h.d->guest_fault_code_i = E_CHECK;
    h.pulse(h.d->guest_fault_i);
    h.pulse(h.d->guest_done_i);
    h.ticks(200);                      // the watchdog would have fired too
    h.d->axi_idle_i = 1;
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "one FAULT, no DONE");
    TB_EQ(h.err(), E_SPM, "first event reported");
    TB_EQ(h.rd64(FAULT_PC_LO), 0x80000400ull, "first FAULT_PC");
}

TB_TEST(guest_fault_codes) {
    struct { uint8_t in, out; } cases[] = {{E_TRAP, E_TRAP}, {E_SPM, E_SPM}, {E_CHECK, E_CHECK}, {E_ABI, E_ABI},
                                          {0, E_TRAP}, {0x55, E_TRAP}};
    for (auto c : cases) {
        H h;
        h.program_ok();
        h.start_ok();
        h.guest_fault(c.in, 0x80000010ull);
        TB_EQ(h.err(), c.out, fmt("guest code 0x%x", c.in).c_str());
    }
}

TB_TEST(watchdog_timeout) {
    H h;
    const uint32_t T = 50;
    h.program_ok(T);
    h.d->guest_pc_i = 0x80000ABCull;
    h.start_ok();
    for (int i = 0; i < 200 && !(h.st() & S_FAULT); i++) h.tick();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "FAULT after TIMEOUT_CYCLES");
    TB_EQ(h.err(), E_TIMEOUT, "TIMEOUT 0x05");
    TB_EQ(h.rd64(FAULT_PC_LO), 0x80000ABCull, "FAULT_PC = guest PC at expiry");
    TB_EQ(h.rd64(CYCLE_LO), T + 1, "the watchdog fires in the run cycle after TIMEOUT_CYCLES");
    TB_EQ(h.rd(IRQ_STATUS), 2, "FAULT_IRQ");
}

TB_TEST(watchdog_disabled_and_done_in_time) {
    H h;
    h.program_ok(0);
    h.start_ok();
    h.ticks(3000);
    TB_EQ(h.st() & (S_BUSY | S_FAULT), S_BUSY, "TIMEOUT_CYCLES 0 disables the watchdog");
    h.guest_done();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_DONE, "DONE");
    h.wr_ok(CONTROL, C_CLEAR);
    h.program_ok(400);
    h.start_ok();
    h.ticks(100);
    h.guest_done();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_DONE, "DONE before the deadline");
    h.ticks(1000);
    TB_EQ(h.err(), E_OK, "no late timeout");
}

TB_TEST(axi_error_fault) {
    H h;
    h.program_ok();
    h.d->guest_pc_i = 0x80000044ull;
    h.start_ok();
    h.pulse(h.d->axi_err_i);
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "FAULT");
    TB_EQ(h.err(), E_AXI, "HBM/AXI error 0x03");
    TB_EQ(h.rd64(FAULT_PC_LO), 0x80000044ull, "FAULT_PC");
}

TB_TEST(hbm_ready_loss_faults_run) {
    H h;
    h.program_ok();
    h.start_ok();
    h.d->hbm_ready_i = 0;
    h.tick();
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_FAULT, "FAULT, HBM_READY low");
    TB_EQ(h.err(), E_AXI, "0x03");
    TB_CHECK(!h.d->guest_rst_n_o, "guest held in reset");
    h.d->hbm_ready_i = 1;
    h.tick();
    h.wr_ok(CONTROL, C_CLEAR);
    h.start_ok();
}

TB_TEST(halt_quiesces_without_stale_done) {
    H h;
    h.program_ok();
    h.start_ok();
    h.d->axi_idle_i = 0;
    h.wr_ok(CONTROL, C_HALT);
    TB_EQ(h.st() & S_BUSY, S_BUSY, "BUSY while quiescing");
    TB_CHECK(!h.d->guest_rst_n_o, "guest reset at once");
    TB_CHECK(h.d->axi_isolate_o, "AXI isolated at once");
    h.pulse(h.d->guest_done_i);        // a completion racing the HALT is discarded
    h.ticks(20);
    h.d->axi_idle_i = 1;
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_HBM, "HALTED, no DONE");
    TB_EQ(h.rd(IRQ_STATUS), 0, "no IRQ");
    TB_EQ(h.err(), E_OK, "no error");
    h.wr_ok(CONTROL, C_HALT);
    TB_EQ(h.st(), S_HALTED | S_HBM, "HALT while idle is a no-op");
    h.start_ok();
}

TB_TEST(halt_keeps_pending_fault) {
    H h;
    h.program_ok();
    h.start_ok();
    h.d->axi_idle_i = 0;
    h.pulse(h.d->axi_err_i);
    h.wr_ok(CONTROL, C_HALT);
    h.d->axi_idle_i = 1;
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "fault survives HALT");
    TB_EQ(h.err(), E_AXI, "0x03");
}

// ---- a fault is never held back by the shell (HOST-FLUSH-01, HOST-T08): TB_DRAIN = DRAIN_CYCLES of this build

TB_TEST(fault_published_when_axi_never_drains) {
    struct { const char *what; uint32_t code; } ev[] = {{"trap", E_TRAP}, {"axi", E_AXI}, {"hbm", E_AXI}, {"watchdog", E_TIMEOUT}};
    for (auto &e : ev) {
        H h;
        h.program_ok(e.code == E_TIMEOUT ? 60 : 0);
        h.d->guest_pc_i = 0x80000ABCull;
        h.start_ok();
        h.d->axi_idle_i = 0;                       // the HBM side never answers again
        std::string w = e.what;
        if (w == "trap") { h.d->guest_fault_code_i = E_TRAP; h.d->guest_fault_pc_i = 0x80000ABCull; h.pulse(h.d->guest_fault_i); }
        if (w == "axi") h.pulse(h.d->axi_err_i);
        if (w == "hbm") { h.d->hbm_ready_i = 0; h.tick(); }
        uint64_t t0 = h.cyc;
        for (int i = 0; i < TB_DRAIN + 500 && !(h.st() & S_FAULT); i++) h.tick();
        TB_CHECK(h.st() & S_FAULT, "%s: FAULT within the bound", e.what);
        TB_CHECK(h.cyc - t0 >= TB_DRAIN / 2, "%s: the drain got its time first", e.what);
        TB_EQ(h.st() & (S_BUSY | S_DONE), S_BUSY, "BUSY while the HBM side is stuck, no DONE");
        TB_EQ(h.err(), e.code, "ERROR_CODE");
        TB_EQ(h.rd64(FAULT_PC_LO), 0x80000ABCull, "FAULT_PC");
        TB_EQ(h.rd(IRQ_STATUS), 2, "FAULT_IRQ");
        h.wr_ok(CONTROL, C_START);
        TB_EQ(h.err(), e.code, "START is refused and does not overwrite the fault");
        // the drain finishes after the host has read and cleared the fault: it is not reported twice
        h.wr_ok(IRQ_STATUS, 2);
        h.wr_ok(CONTROL, C_CLEAR);
        TB_EQ(h.st() & (S_BUSY | S_FAULT), S_BUSY, "cleared, still BUSY");
        h.d->axi_idle_i = 1; h.d->hbm_ready_i = 1;
        h.wait_idle();
        TB_EQ(h.st(), S_HALTED | S_HBM, "idle without a second FAULT");
        TB_EQ(h.rd(IRQ_STATUS), 0, "no second interrupt");
        h.start_ok();
    }
}

TB_TEST(done_that_never_drains_is_an_axi_fault) {
    H h;
    h.program_ok();
    h.d->guest_pc_i = 0x80000ABCull;
    h.start_ok();
    h.d->axi_idle_i = 0;
    h.pulse(h.d->guest_done_i);
    for (int i = 0; i < TB_DRAIN + 500 && !(h.st() & S_FAULT); i++) h.tick();
    TB_EQ(h.st() & (S_BUSY | S_DONE | S_FAULT), S_BUSY | S_FAULT, "FAULT, never DONE");
    TB_EQ(h.err(), E_AXI, "0x03");
    h.d->axi_idle_i = 1;
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "no late DONE");
    TB_EQ(h.rd(IRQ_STATUS), 2, "FAULT_IRQ only");
}

TB_TEST(soft_reset_response_is_bounded) {
    H h;
    h.program_ok();
    h.start_ok();
    h.d->axi_idle_i = 0;
    h.m.start_write(TB_BASE + CONTROL, C_SRESET);
    for (int i = 0; i < TB_DRAIN + 100 && !h.m.b_seen; i++) h.tick();
    TB_CHECK(h.m.b_seen && h.m.bresp == 0, "B although the HBM side is stuck");
    TB_EQ(h.st() & (S_BUSY | S_DONE | S_FAULT), S_BUSY, "BUSY says that the reset has not completed");
    h.wr_ok(CONTROL, C_START);
    TB_EQ(h.err(), E_STATE, "START refused");
    h.d->axi_idle_i = 1;
    h.wait_idle();
    TB_EQ(h.st(), S_HALTED | S_HBM, "reset completed with the drain");
    TB_EQ(h.err(), 0, "ERROR_CODE reset");
    TB_EQ(h.rd(RESULT_SIZE), 0, "registers reset");
}

TB_TEST(pending_guest_fault_wins_during_its_flush) {
    for (std::string w : {"watchdog", "axi", "hbm", "halt", "none"}) {
        H h;
        h.program_ok(w == "watchdog" ? 80 : 0);
        h.d->guest_pc_i = 0x80000040ull;
        h.start_ok();
        h.d->guest_fault_code_i = E_SPM; h.d->guest_fault_pc_i = 0x80004E30ull; h.d->guest_fault_pend_i = 1;
        h.ticks(5);
        TB_EQ(h.st() & (S_BUSY | S_FAULT), S_BUSY, "the flush of the log is still running");
        if (w == "axi") h.pulse(h.d->axi_err_i);
        if (w == "hbm") { h.d->hbm_ready_i = 0; h.tick(); }
        if (w == "halt") h.wr_ok(CONTROL, C_HALT);
        if (w == "none") h.pulse(h.d->guest_fault_i);
        for (int i = 0; i < 400 && (h.st() & S_BUSY); i++) h.tick();
        h.d->guest_fault_pend_i = 0;
        TB_EQ(h.st() & (S_BUSY | S_HALTED | S_DONE | S_FAULT), S_HALTED | S_FAULT, w.c_str());
        TB_EQ(h.err(), E_SPM, "the guest's own fault code");
        TB_EQ(h.rd64(FAULT_PC_LO), 0x80004E30ull, "the guest's own fault PC");
    }
    H h;                                            // SOFT_RESET discards everything, as before
    h.program_ok();
    h.start_ok();
    h.d->guest_fault_code_i = E_TRAP; h.d->guest_fault_pend_i = 1;
    h.ticks(3);
    h.wr_ok(CONTROL, C_SRESET);
    h.d->guest_fault_pend_i = 0;
    TB_EQ(h.st(), S_HALTED | S_HBM, "SOFT_RESET");
}

TB_TEST(flush_bound_of_a_finished_guest_reports_its_pc) {
    H h;
    h.program_ok();
    h.d->guest_pc_i = 0x80000ABCull;
    h.start_ok();
    h.guest_fault(E_TIMEOUT, 0x80001000ull);
    TB_EQ(h.err(), E_TIMEOUT, "0x05");
    TB_EQ(h.rd64(FAULT_PC_LO), 0x80000ABCull, "FAULT_PC = guest PC, as for the watchdog");
}

TB_TEST(flush_deadline_does_not_shorten_the_axi_drain) {
    for (uint32_t code : {uint32_t(E_TIMEOUT), uint32_t(E_TRAP)}) {     // finished guest / guest that had faulted
        H h;
        h.program_ok();
        h.start_ok();
        h.d->axi_idle_i = 0;                                            // still draining when the flush gives up
        h.d->guest_fault_code_i = code; h.d->guest_fault_pc_i = 0x80000008ull;
        h.pulse(h.d->guest_fault_i);
        h.ticks(20);
        TB_EQ(h.st() & (S_BUSY | S_DONE | S_FAULT), S_BUSY, "BUSY until the AXI side is idle");
        for (int i = 0; i < TB_DRAIN + 500 && !(h.st() & S_FAULT); i++) h.tick();
        TB_EQ(h.st() & (S_BUSY | S_DONE | S_FAULT), S_BUSY | S_FAULT, "FAULT at the drain deadline, still BUSY");
        TB_EQ(h.err(), code, "the code of the run, not 0x03");
        h.d->axi_idle_i = 1;
        h.wait_idle();
        TB_EQ(h.st(), S_HALTED | S_HBM | S_FAULT, "BUSY clears with the drain");
        TB_EQ(h.err(), code, "ERROR_CODE kept");
    }
}

TB_TEST(soft_reset_clears_state) {
    H h;
    h.wr_ok(RUN_ID, 77);
    h.program_ok(1000);
    h.start_ok();
    h.d->hbm_bytes_i = 0x10; h.d->guest_spm_reads_i = 3; h.d->guest_spm_writes_i = 2;
    h.pulse(h.d->guest_heartbeat_i);
    h.d->hbm_bytes_i = 0; h.d->guest_spm_reads_i = 0; h.d->guest_spm_writes_i = 0;
    h.guest_fault(E_TRAP, 0x80000008ull);
    h.wr_ok(CONTROL, C_CLEAR);
    h.start_ok();
    h.d->axi_idle_i = 0;
    // SOFT_RESET while running: its write response is returned once the guard has drained
    h.m.start_write(TB_BASE + CONTROL, C_SRESET);
    h.ticks(40);
    TB_CHECK(!h.m.b_seen, "SOFT_RESET completes only after the drain");
    TB_CHECK(!h.d->guest_rst_n_o, "guest held in reset");
    h.d->axi_idle_i = 1;
    for (int i = 0; i < 50 && !h.m.b_seen; i++) h.tick();
    TB_CHECK(h.m.b_seen && h.m.bresp == 0, "SOFT_RESET B");
    TB_EQ(h.st(), S_HALTED | S_HBM, "STATUS after SOFT_RESET (HBM_READY kept)");
    TB_EQ(h.err(), 0, "ERROR_CODE");
    TB_EQ(h.rd(IRQ_STATUS), 0, "IRQ_STATUS");
    for (uint32_t off : {ENTRY_PC_LO, ENTRY_PC_HI, IMAGE_ADDR_LO, IMAGE_SIZE_LO, RESULT_ADDR_LO, RESULT_SIZE,
                         TIMEOUT_CYCLES, RUN_ID, HEARTBEAT, FAULT_PC_LO, RESULT_CHECKSUM})
        TB_EQ(h.rd(off), 0, fmt("register 0x%x cleared", off).c_str());
    for (uint32_t lo : {CYCLE_LO, SPM_READS_LO, SPM_WRITES_LO, HBM_BYTES_LO}) TB_EQ(h.rd64(lo), 0, "counter cleared");
    // SOFT_RESET while idle completes at once
    h.wr_ok(RUN_ID, 5);
    h.wr_ok(CONTROL, C_SRESET);
    TB_EQ(h.rd(RUN_ID), 0, "idle SOFT_RESET");
    h.program_ok();
    h.start_ok();
}

TB_TEST(counters_lo_read_latches_hi) {
    H h;
    h.program_ok();
    h.start_ok();
    h.d->hbm_bytes_i = 0x80000000u;
    h.ticks(3);                         // HBM_BYTES = 3 * 2^31 = 0x1_8000_0000
    h.d->hbm_bytes_i = 0;
    uint32_t lo = h.rd(HBM_BYTES_LO);
    h.d->hbm_bytes_i = 0x80000000u;
    h.ticks(4);                         // counter moves on: +2^33
    h.d->hbm_bytes_i = 0;
    uint32_t hi = h.rd(HBM_BYTES_HI);
    TB_EQ(((uint64_t)hi << 32) | lo, 0x180000000ull, "HI latched with the LO read");
    TB_EQ(h.rd64(HBM_BYTES_LO), 0x380000000ull, "a new LO read refreshes HI");
    // the four latches are independent
    h.d->guest_spm_reads_i = 200; h.d->guest_spm_writes_i = 100;
    h.ticks(10);
    h.d->guest_spm_reads_i = 0; h.d->guest_spm_writes_i = 0;
    h.rd(SPM_READS_LO);
    TB_EQ(h.rd(HBM_BYTES_HI), 3, "HBM_BYTES_HI latch unaffected by another counter");
    TB_EQ(h.rd64(SPM_READS_LO), 2000, "SPM_READS");
    TB_EQ(h.rd64(SPM_WRITES_LO), 1000, "SPM_WRITES");
    uint64_t c1 = h.rd64(CYCLE_LO);
    h.ticks(100);
    uint64_t c2 = h.rd64(CYCLE_LO);
    TB_CHECK(c2 > c1 + 100 && c2 < c1 + 200, "CYCLE counts run cycles (%" PRIu64 " -> %" PRIu64 ")", c1, c2);
    h.guest_done();
    uint64_t c3 = h.rd64(CYCLE_LO);
    h.ticks(100);
    TB_EQ(h.rd64(CYCLE_LO), c3, "CYCLE frozen while idle");
}

TB_TEST(guest_counters_only_while_running) {
    H h;
    h.d->guest_spm_reads_i = 5; h.d->guest_spm_writes_i = 5; h.d->guest_heartbeat_i = 1;
    h.ticks(20);
    h.d->guest_spm_reads_i = 0; h.d->guest_spm_writes_i = 0; h.d->guest_heartbeat_i = 0;
    TB_EQ(h.rd64(SPM_READS_LO), 0, "SPM_READS idle");
    TB_EQ(h.rd(HEARTBEAT), 0, "HEARTBEAT idle");
    h.program_ok();
    h.start_ok();
    for (int i = 0; i < 7; i++) { h.pulse(h.d->guest_heartbeat_i); h.tick(); }
    TB_EQ(h.rd(HEARTBEAT), 7, "HEARTBEAT counts guest progress");
    h.guest_done();
    h.wr_ok(CONTROL, C_CLEAR);
    h.start_ok();
    h.pulse(h.d->guest_heartbeat_i);
    TB_EQ(h.rd(HEARTBEAT), 8, "monotonic across runs");
}

TB_TEST(spm_enabled_status) {
    H h;
    h.d->guest_spm_enabled_i = 1;
    h.tick();
    TB_EQ(h.st() & S_SPM, 0, "SPM_ENABLED only while running");
    h.program_ok();
    h.start_ok();
    bool cf = (TB_CAPS >> 1) & 1;
    TB_EQ(h.st() & S_SPM, cf ? S_SPM : 0, "SPM_ENABLED follows the guest on a CacheFlex build");
    h.guest_done();
    TB_EQ(h.st() & S_SPM, 0, "cleared when stopped");
}

TB_TEST(back_to_back_runs) {
    H h;
    for (int r = 0; r < 4; r++) {
        h.program(DRAM + 0x1000 * r, DRAM + 0x1000 * r, 0x1000, DRAM + 0x200000 + 0x1000 * r, 0x1000);
        h.wr_ok(RUN_ID, r);
        h.start_ok();
        TB_EQ(h.d->guest_run_id_o, (uint32_t)r, "run id");
        h.ticks(5 + r);
        h.guest_done(0x100 + r);
        TB_EQ(h.rd(RESULT_CHECKSUM), 0x100u + r, "checksum per run");
        h.wr_ok(CONTROL, C_CLEAR);
        h.wr_ok(IRQ_STATUS, 3);
    }
}

}  // namespace

int main(int argc, char **argv) {
    Verilated::commandArgs(1, argv);
    return run_main(argc, argv);
}
