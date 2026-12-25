// tb_shell.cpp - integration suite for cf_u50_shell_top: host register protocol -> CFMG guest stub ->
// HBM guard -> HBM model, across VLEN_BITS / data width / HOST_REG_BASE / HAS_HBM_IP builds.
// Build defines: TB_DATA_W, TB_VLEN, TB_BASE, TB_HAS_HBM_IP, TB_DRAM_SIZE, TB_CAPS.
#include "Vcf_u50_shell_top.h"
#define TB_AXIL(sig) s_axi_control_##sig
#define TB_HBM(sig) m_axi_hbm_##sig
#include "tb_axi.h"

// Verilator renames the Vitis RTL kernel port `interrupt` (a C++ keyword in some dialects)
#define INTERRUPT_PORT __SYM__interrupt

using namespace tb;

namespace {

enum : uint32_t {
    DEVICE_ID = 0x00, ABI_VERSION = 0x04, CAPABILITIES = 0x08, VLEN_BITS = 0x0C, CONTROL = 0x10, STATUS = 0x14,
    ERROR_CODE = 0x18, IRQ_STATUS = 0x1C, ENTRY_PC_LO = 0x20, IMAGE_ADDR_LO = 0x28, IMAGE_SIZE_LO = 0x30,
    RESULT_ADDR_LO = 0x38, RESULT_SIZE = 0x40, TIMEOUT_CYCLES = 0x44, CYCLE_LO = 0x48, SPM_READS_LO = 0x50,
    SPM_WRITES_LO = 0x58, HBM_BYTES_LO = 0x60, HEARTBEAT = 0x68, FAULT_PC_LO = 0x6C, RUN_ID = 0x74,
    RESULT_CHECKSUM = 0x78,
};
enum : uint32_t { C_START = 1, C_HALT = 2, C_SRESET = 4, C_CLEAR = 8 };
enum : uint32_t { S_BUSY = 1, S_HALTED = 2, S_DONE = 4, S_FAULT = 8, S_HBM = 16, S_SPM = 32 };
enum : uint32_t { E_OK = 0, E_STATE = 1, E_BOUNDS = 2, E_AXI = 3, E_TRAP = 4, E_TIMEOUT = 5, E_SPM = 6, E_CHECK = 7, E_ABI = 8 };

constexpr uint64_t DRAM = 0x80000000ull;
constexpr uint64_t MAILBOX = 0x8FF00000ull;
enum : uint32_t { MB_MAGIC = 0x00, MB_VERSION = 0x04, MB_STATE = 0x08, MB_EXIT = 0x0C, MB_VLEN = 0x10, MB_VLENB = 0x14,
                  MB_PROFILE = 0x18, MB_SPM_ISA = 0x1C, MB_ABI = 0x20, MB_BOOT_MODE = 0x24, MB_MCAUSE = 0x28,
                  MB_MEPC = 0x30, MB_MTVAL = 0x38 };
enum : uint32_t { ST_RESET = 0, ST_RUNNING = 1, ST_DONE = 2, ST_TRAPPED = 3, ST_MISMATCH = 4 };

// CFMG scripted guest (host/include/u50_mock_guest.h)
enum : uint16_t { OP_NOP = 0, OP_XOR_COPY = 1, OP_TRAP = 2, OP_HANG = 3, OP_CONSOLE = 4, OP_AXI_ERROR = 5,
                  OP_SPM_FAULT = 6, OP_SELFCHECK_FAIL = 7 };
enum : uint32_t { F_USE_SPM = 1, F_THEN_HANG = 2, F_ENABLE_SPM = 4, F_NO_TELEMETRY = 8 };

constexpr uint32_t log2u(uint32_t v) { return v <= 1 ? 0 : 1 + log2u(v / 2); }
constexpr uint32_t PROFILE_BL = (1u << 8) | log2u(TB_VLEN);
constexpr uint32_t PROFILE_CF = (2u << 8) | log2u(TB_VLEN);
constexpr uint32_t OTHER_VLEN = TB_VLEN == 2048 ? 128 : TB_VLEN * 2;

struct Prog {
    uint16_t op = OP_NOP;
    uint32_t flags = 0, vlen = TB_VLEN, arg = 0, profile = 0, magic = 0x474D4643;
    uint16_t version = 1;
    uint64_t in_gpa = 0, in_size = 0, work = 0, aux = 0;
    std::vector<uint8_t> bytes() const {
        std::vector<uint8_t> h(64, 0);
        put32(h, 0, magic); put16(h, 4, version); put16(h, 6, op); put32(h, 8, flags); put32(h, 12, vlen);
        put64(h, 16, in_gpa); put64(h, 24, in_size); put64(h, 32, work); put32(h, 40, arg); put32(h, 44, profile);
        put64(h, 48, aux); put32(h, 56, 64);
        return h;
    }
};

struct S {
    std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};
    std::unique_ptr<Vcf_u50_shell_top> d{new Vcf_u50_shell_top{ctx.get()}};
    AxilMaster<Vcf_u50_shell_top> m{d.get()};
    AxiMem<Vcf_u50_shell_top> hbm;
    uint64_t cyc = 0;
    // default run layout
    uint64_t image = DRAM + 0x10000, result = DRAM + 0x40000;
    uint32_t rsize = 0x4000;
    explicit S(uint32_t seed = 5, bool cal = true) : hbm(d.get(), 0, TB_DRAM_SIZE, seed) {
        d->ap_rst_n = 0;
        d->hbm_cal_done = 0;
        d->dram_0_stat_cattrip = 0;
        d->dram_1_stat_cattrip = 0;
        ticks(8);
        d->ap_rst_n = 1;
        ticks(2);
        if (cal) {
            d->hbm_cal_done = 1;
            TB_CHECK(run_until([&] { return (st() & S_HBM) != 0; }, 100), "HBM_READY after calibration");
        }
    }
    ~S() { d->final(); }
    void tick() {
        m.drive();
        hbm.drive();
        d->ap_clk = 0; d->eval();
        m.sample();
        hbm.sample();
        d->ap_clk = 1; d->eval();
        cyc++;
    }
    void ticks(uint64_t n) { while (n--) tick(); }
    bool run_until(const std::function<bool()> &f, uint64_t max = 200000) {
        for (uint64_t i = 0; i < max; i++) { if (f()) return true; tick(); }
        return f();
    }
    uint32_t wr(uint32_t off, uint32_t v) {
        m.start_write(TB_BASE + off, v);
        for (int i = 0; i < 20000 && !m.b_seen; i++) tick();
        TB_CHECK(m.b_seen, "no B for 0x%x", off);
        return m.bresp;
    }
    void wr_ok(uint32_t off, uint32_t v) { TB_EQ(wr(off, v), 0, "BRESP"); }
    uint32_t rd(uint32_t off) {
        m.start_read(TB_BASE + off);
        for (int i = 0; i < 200 && !m.r_seen; i++) tick();
        TB_CHECK(m.r_seen, "no R for 0x%x", off);
        TB_EQ(m.rresp, 0, "RRESP");
        return m.rdata;
    }
    uint64_t rd64(uint32_t lo) { uint64_t l = rd(lo); return l | ((uint64_t)rd(lo + 4) << 32); }
    void w64(uint32_t lo, uint64_t v) { wr_ok(lo, (uint32_t)v); wr_ok(lo + 4, (uint32_t)(v >> 32)); }
    uint32_t st() { return rd(STATUS); }
    uint32_t err() { return rd(ERROR_CODE); }
    // guest memory (HBM_BASE 0: HBM address = gpa - DRAM_BASE)
    void put(uint64_t gpa, const std::vector<uint8_t> &b) { hbm.mem.write(gpa - DRAM, b.data(), b.size()); }
    uint8_t byte(uint64_t gpa) const { return hbm.mem.rd(gpa - DRAM); }
    uint32_t mb32(uint32_t off) const { return hbm.mem.rd32(MAILBOX - DRAM + off); }
    uint64_t mb64(uint32_t off) const { return hbm.mem.rd64(MAILBOX - DRAM + off); }
    void program(uint64_t entry, uint64_t img, uint64_t isz, uint64_t res, uint32_t rsz, uint32_t tmo) {
        w64(ENTRY_PC_LO, entry); w64(IMAGE_ADDR_LO, img); w64(IMAGE_SIZE_LO, isz); w64(RESULT_ADDR_LO, res);
        wr_ok(RESULT_SIZE, rsz); wr_ok(TIMEOUT_CYCLES, tmo);
    }
    // load a CFMG image at `image`, program and START it
    void launch(const Prog &p, uint32_t tmo = 0, uint64_t entry_off = 0) {
        put(image, p.bytes());
        program(image + entry_off, image, 0x1000, result, rsize, tmo);
        wr_ok(CONTROL, C_START);
        TB_EQ(err(), E_OK, "START accepted");
    }
    void wait_stop(uint64_t max = 400000) {
        TB_CHECK(run_until([&] { return (cyc % 64 == 0) && !(st() & S_BUSY); }, max), "run did not stop");
    }
    void expect_done(uint32_t exit_code) {
        TB_EQ(st(), S_HALTED | S_HBM | S_DONE, "DONE");
        TB_EQ(err(), E_OK, "ERROR_CODE");
        TB_EQ(rd(IRQ_STATUS), 1, "DONE_IRQ");
        TB_CHECK(d->INTERRUPT_PORT, "interrupt line");
        TB_EQ(mb32(MB_STATE), ST_DONE, "mailbox state");
        TB_EQ(mb32(MB_EXIT), exit_code, "mailbox exit code");
    }
    void expect_fault(uint32_t code, uint64_t pc) {
        TB_EQ(st() & ~S_HBM, S_HALTED | S_FAULT, "FAULT");
        TB_EQ(err(), code, "ERROR_CODE");
        TB_EQ(rd64(FAULT_PC_LO), pc, "FAULT_PC");
        TB_EQ(rd(IRQ_STATUS), 2, "FAULT_IRQ");
        TB_CHECK(d->INTERRUPT_PORT, "interrupt line");
    }
    void expect_trap_mailbox(uint64_t mcause, uint64_t mepc) {
        TB_EQ(mb32(MB_STATE), ST_TRAPPED, "mailbox TRAPPED");
        TB_EQ(mb64(MB_MCAUSE), mcause, "mailbox mcause");
        TB_EQ(mb64(MB_MEPC), mepc, "mailbox mepc");
        TB_EQ(mb64(MB_MTVAL), 0, "mailbox mtval");
    }
    void clean() {
        TB_CHECK(hbm.errors.empty(), "HBM port: %s", hbm.errors.empty() ? "" : hbm.errors.front().c_str());
        TB_CHECK(hbm.quiet(), "HBM transactions still open");
    }
    void reset_for_next() { wr_ok(CONTROL, C_CLEAR); wr_ok(IRQ_STATUS, 3); }
};

std::vector<uint8_t> pattern(size_t n, uint32_t seed) {
    std::vector<uint8_t> v(n);
    std::mt19937 rng(seed);
    for (auto &b : v) b = (uint8_t)rng();
    return v;
}

// one XOR_COPY run; returns the bytes the guest must have produced
void xor_run(S &s, uint64_t in_gpa, size_t in_size, uint32_t key, uint32_t seed) {
    auto in = pattern(in_size, seed);
    s.put(in_gpa, in);
    size_t n = std::min<size_t>(in_size, s.rsize);
    // guard bytes just past the result must stay untouched
    s.put(s.result + n, std::vector<uint8_t>(64, 0xC3));
    Prog p; p.op = OP_XOR_COPY; p.in_gpa = in_gpa; p.in_size = in_size; p.arg = key;
    s.launch(p);
    s.wait_stop();
    s.expect_done(0);
    std::vector<uint8_t> out(n);
    const uint8_t k[4] = {(uint8_t)key, (uint8_t)(key >> 8), (uint8_t)(key >> 16), (uint8_t)(key >> 24)};
    for (size_t i = 0; i < n; i++) {
        out[i] = in[i] ^ k[i & 3];
        if (s.byte(s.result + i) != out[i]) TB_CHECK(false, "result byte %zu = 0x%x expected 0x%x", i, s.byte(s.result + i), out[i]);
    }
    for (size_t i = 0; i < 64; i++) TB_EQ(s.byte(s.result + n + i), 0xC3, "no write past the copied bytes");
    TB_EQ(s.rd(RESULT_CHECKSUM), crc32(out.data(), n), "RESULT_CHECKSUM = CRC-32 of the result");
}

TB_TEST(identity_and_capabilities) {
    S s(1, false);
    TB_EQ(s.rd(DEVICE_ID), 0x43465535u, "DEVICE_ID");
    TB_EQ(s.rd(ABI_VERSION), 0x00010000u, "ABI_VERSION");
    TB_EQ(s.rd(CAPABILITIES), (uint32_t)TB_CAPS, "stub guest: no RVV / CacheFlex SPM / precise traps advertised");
    TB_EQ(s.rd(VLEN_BITS), (uint32_t)TB_VLEN, "VLEN_BITS parameter");
    TB_EQ(s.st(), S_HALTED, "HALTED, HBM not calibrated");
    s.d->hbm_cal_done = 1;
    TB_CHECK(s.run_until([&] { return (s.st() & S_HBM) != 0; }, 100), "HBM_READY follows calibration");
    TB_EQ(s.st(), S_HALTED | S_HBM, "HALTED | HBM_READY");
    TB_EQ((uint32_t)s.d->hbm_cattrip_ls, 0, "CATTRIP low");
}

TB_TEST(guest_held_in_reset_until_start) {
    S s(1, false);
    Prog p; p.op = OP_NOP;
    s.put(s.image, p.bytes());
    s.program(s.image, s.image, 0x1000, s.result, s.rsize, 0);
    s.wr_ok(CONTROL, C_START);
    TB_EQ(s.err(), E_STATE, "START without HBM_READY -> 0x01");
    s.ticks(500);
    TB_EQ(s.hbm.aw_count + s.hbm.ar_count, 0, "no guest traffic before an accepted START");
    s.d->hbm_cal_done = 1;
    s.ticks(500);
    TB_EQ(s.hbm.aw_count + s.hbm.ar_count, 0, "HBM_READY alone does not release the guest");
    s.wr_ok(CONTROL, C_START);
    TB_EQ(s.err(), E_OK, "accepted");
    s.wait_stop();
    s.expect_done(0);
}

TB_TEST(xor_copy_roundtrip) {
    S s;
    const size_t n = 1000;   // not a multiple of the 64-byte line
    xor_run(s, DRAM + 0x20000, n, 0xA5C3F00Fu, 7);
    // boot identity in the mailbox (MEM-MAP-1)
    TB_EQ(s.mb32(MB_MAGIC), 0x424D4643u, "mailbox magic");
    TB_EQ(s.mb32(MB_VERSION), 1, "mailbox version");
    TB_EQ(s.mb32(MB_VLEN), TB_VLEN, "mailbox vlen_bits");
    TB_EQ(s.mb32(MB_VLENB), TB_VLEN / 8, "mailbox vlenb");
    TB_EQ(s.mb32(MB_PROFILE), PROFILE_BL, "mailbox profile code: BL (no CacheFlex on the stub)");
    TB_EQ(s.mb32(MB_SPM_ISA), 0, "spm_isa_version 0 without CacheFlex");
    TB_EQ(s.mb32(MB_ABI), 0x00010000u, "project ABI");
    // counters
    const uint64_t lines = (n + 63) / 64;
    TB_EQ(s.rd(HEARTBEAT), lines, "one heartbeat per copied line");
    TB_EQ(s.rd64(HBM_BYTES_LO), 32 + 64 + 64 * lines + n + 8,
          "HBM_BYTES: boot identity 32 + header 64 + line reads + result bytes + final mailbox 8");
    TB_CHECK(s.rd64(CYCLE_LO) > lines * 64, "CYCLE counts the run");
    TB_EQ(s.rd64(SPM_READS_LO) + s.rd64(SPM_WRITES_LO), 0, "no SPM traffic");
    s.clean();
}

TB_TEST(xor_copy_clamped_to_result_size) {
    S s;
    s.rsize = 0x100;
    xor_run(s, DRAM + 0x20000, 0x400, 0x01020304u, 9);
    s.clean();
}

TB_TEST(xor_copy_zero_size_is_done) {
    S s;
    Prog p; p.op = OP_XOR_COPY; p.in_gpa = DRAM + 0x20000; p.in_size = 0;
    s.launch(p);
    s.wait_stop();
    s.expect_done(0);
    TB_EQ(s.rd(RESULT_CHECKSUM), 0, "CRC-32 of nothing");
    s.clean();
}

TB_TEST(nop_exit_code_and_heartbeat) {
    S s;
    Prog p; p.op = OP_NOP; p.work = 3000; p.arg = 0x2A;
    s.launch(p);
    s.wait_stop();
    s.expect_done(0x2A);
    TB_EQ(s.rd(HEARTBEAT), 2, "a heartbeat every 1024 work cycles");
    TB_CHECK(s.rd64(CYCLE_LO) >= 3000, "work cycles elapsed");
    s.clean();
}

TB_TEST(trap_reports_pc_and_cause) {
    S s;
    Prog p; p.op = OP_TRAP; p.work = 50; p.arg = 13; p.aux = 0x84;
    s.launch(p);
    s.wait_stop();
    s.expect_fault(E_TRAP, s.image + 0x84);
    s.expect_trap_mailbox(13, s.image + 0x84);
    s.clean();
}

TB_TEST(vlen_mismatch_is_abi_error) {
    S s;
    Prog p; p.op = OP_NOP; p.vlen = OTHER_VLEN;
    s.launch(p);
    s.wait_stop();
    s.expect_fault(E_ABI, s.image);
    TB_EQ(s.mb32(MB_STATE), ST_MISMATCH, "mailbox MISMATCH");
    s.clean();
}

TB_TEST(cacheflex_profile_on_stub_is_abi_error) {
    S s;
    Prog p; p.op = OP_NOP; p.profile = PROFILE_CF;
    s.launch(p);
    s.wait_stop();
    s.expect_fault(E_ABI, s.image);
    TB_EQ(s.mb32(MB_STATE), ST_MISMATCH, "mailbox MISMATCH");
    s.reset_for_next();
    p.profile = PROFILE_BL;   // the matching BL profile runs
    s.launch(p);
    s.wait_stop();
    s.expect_done(0);
}

TB_TEST(spm_program_on_bl_traps) {
    for (uint32_t f : {F_USE_SPM, F_ENABLE_SPM}) {
        S s;
        Prog p; p.op = OP_XOR_COPY; p.flags = f; p.in_gpa = DRAM + 0x20000; p.in_size = 64;
        s.launch(p);
        s.wait_stop();
        s.expect_fault(E_TRAP, s.image + 64);
        s.expect_trap_mailbox(2, s.image + 64);
        s.clean();
    }
}

TB_TEST(bad_magic_and_unknown_ops_trap) {
    for (int c = 0; c < 4; c++) {
        S s;
        Prog p; p.op = OP_NOP;
        if (c == 0) p.magic = 0xDEADBEEF;
        if (c == 1) p.version = 2;
        if (c == 2) p.op = OP_CONSOLE;
        if (c == 3) p.op = 0x99;
        s.launch(p);
        s.wait_stop();
        s.expect_fault(E_TRAP, s.image);
        s.expect_trap_mailbox(2, s.image);
        s.clean();
    }
}

TB_TEST(spm_fault_and_selfcheck_codes) {
    {
        S s;
        Prog p; p.op = OP_SPM_FAULT;
        s.launch(p);
        s.wait_stop();
        s.expect_fault(E_SPM, s.image);
        s.expect_trap_mailbox(24, s.image);
    }
    {
        S s;
        Prog p; p.op = OP_SELFCHECK_FAIL;
        s.launch(p);
        s.wait_stop();
        s.expect_fault(E_CHECK, s.image);
        TB_EQ(s.mb32(MB_STATE), ST_DONE, "self-check failure reports state DONE");
    }
}

TB_TEST(hang_hits_watchdog) {
    S s;
    Prog p; p.op = OP_HANG;
    s.launch(p, 5000);
    s.ticks(4000);
    TB_EQ(s.st() & (S_BUSY | S_FAULT), S_BUSY, "running before TIMEOUT_CYCLES");
    s.wait_stop();
    s.expect_fault(E_TIMEOUT, s.image);
    TB_CHECK(s.rd64(CYCLE_LO) >= 5000, "TIMEOUT_CYCLES elapsed");
    TB_EQ(s.mb32(MB_STATE), ST_RUNNING, "mailbox still RUNNING");
    s.clean();
}

TB_TEST(axi_error_op_blocked_by_guard) {
    S s;
    Prog p; p.op = OP_AXI_ERROR;
    s.launch(p);
    s.wait_stop();
    s.expect_fault(E_AXI, s.image);
    s.clean();   // the HBM model saw nothing outside the window
    for (uint64_t a : s.hbm.aw_addrs) TB_CHECK(a < TB_DRAM_SIZE, "AW 0x%" PRIx64 " inside HBM", a);
    s.reset_for_next();
    xor_run(s, DRAM + 0x20000, 256, 0x11111111u, 3);   // the guard reopens for the next run
    s.clean();
}

TB_TEST(xor_input_outside_guest_dram_is_axi_error) {
    const uint64_t bad_inputs[] = {0x100000000ull /* host BAR space */, DRAM - 0x1000, 0x02000000 /* MMIO */,
                                   DRAM + TB_DRAM_SIZE /* just above */};
    for (uint64_t in : bad_inputs) {
        S s;
        Prog p; p.op = OP_XOR_COPY; p.in_gpa = in; p.in_size = 128;
        s.launch(p);
        s.wait_stop();
        s.expect_fault(E_AXI, s.image);
        TB_EQ(s.hbm.ar_count, 1, "only the header read reached HBM");
        s.clean();
    }
}

TB_TEST(stub_requires_line_aligned_entry) {
    S s;
    Prog p; p.op = OP_NOP;
    s.put(s.image + 4, p.bytes());
    s.launch(p, 0, 4);
    s.wait_stop();
    s.expect_fault(E_TRAP, s.image + 4);
    s.expect_trap_mailbox(0, s.image + 4);
}

TB_TEST(start_bounds_rejected_without_traffic) {
    S s;
    Prog p; p.op = OP_NOP;
    s.put(s.image, p.bytes());
    s.program(s.image, s.image, 0x1000, s.image + 0x800, 0x100, 0);
    s.wr_ok(CONTROL, C_START);
    TB_EQ(s.err(), E_BOUNDS, "overlapping image / result -> 0x02");
    s.program(s.image, s.image, 0x1000, DRAM + TB_DRAM_SIZE, 0x100, 0);
    s.wr_ok(CONTROL, C_START);
    TB_EQ(s.err(), E_BOUNDS, "result beyond the simulated DRAM size -> 0x02");
    s.ticks(200);
    TB_EQ(s.hbm.aw_count + s.hbm.ar_count, 0, "no traffic");
    TB_EQ(s.st(), S_HALTED | S_HBM, "still idle");
}

TB_TEST(halt_mid_run_quiesces) {
    S s(11);
    s.hbm.ready_pct = 30;
    s.hbm.resp_delay = 12;
    s.rsize = 0x10000;
    s.put(DRAM + 0x20000, pattern(0x10000, 1));
    Prog p; p.op = OP_XOR_COPY; p.in_gpa = DRAM + 0x20000; p.in_size = 0x10000; p.arg = 0x5A5A5A5A;
    s.launch(p);
    s.ticks(3000);
    TB_EQ(s.st() & S_BUSY, S_BUSY, "copy in progress");
    s.wr_ok(CONTROL, C_HALT);
    s.wait_stop();
    TB_EQ(s.st(), S_HALTED | S_HBM, "HALTED, no DONE / FAULT");
    TB_EQ(s.rd(IRQ_STATUS), 0, "no IRQ");
    TB_EQ(s.err(), E_OK, "no error");
    s.ticks(100);
    s.clean();
    uint64_t aw = s.hbm.aw_count, ar = s.hbm.ar_count;
    s.ticks(2000);
    TB_EQ(s.hbm.aw_count + s.hbm.ar_count, aw + ar, "guest stays quiet after HALT");
    s.hbm.ready_pct = 70;
    s.rsize = 0x4000;
    xor_run(s, DRAM + 0x30000, 512, 0x0F0F0F0Fu, 2);
    s.clean();
}

TB_TEST(soft_reset_mid_run) {
    S s(12);
    s.hbm.ready_pct = 40;
    s.rsize = 0x10000;
    Prog p; p.op = OP_XOR_COPY; p.in_gpa = DRAM + 0x20000; p.in_size = 0x10000;
    s.wr_ok(RUN_ID, 99);
    s.launch(p);
    s.ticks(2500);
    s.wr_ok(CONTROL, C_SRESET);
    TB_EQ(s.st(), S_HALTED | S_HBM, "SOFT_RESET: HALTED, HBM_READY kept");
    TB_EQ(s.rd(RUN_ID), 0, "registers cleared");
    TB_EQ(s.rd64(HBM_BYTES_LO), 0, "counters cleared");
    s.ticks(100);
    s.clean();
    s.rsize = 0x4000;
    xor_run(s, DRAM + 0x30000, 300, 0x12345678u, 4);
    s.clean();
}

TB_TEST(back_to_back_runs) {
    S s(13);
    for (uint32_t r = 0; r < 3; r++) {
        s.wr_ok(RUN_ID, r + 1);
        xor_run(s, DRAM + 0x20000 + 0x1000 * r, 200 + 300 * r, 0x01010101u * (r + 1), 20 + r);
        s.reset_for_next();
    }
    s.clean();
}

TB_TEST(calibration_loss_faults_run) {
    S s;
    Prog p; p.op = OP_HANG;
    s.launch(p);
    s.ticks(300);
    s.d->hbm_cal_done = 0;
    s.wait_stop();
    TB_EQ(s.st(), S_HALTED | S_FAULT, "FAULT, HBM_READY low");
    TB_EQ(s.err(), E_AXI, "0x03");
    s.d->hbm_cal_done = 1;
    s.ticks(10);
    s.clean();
}

// HBM accepts requests and then never answers: the run must still end with its fault visible (HOST-T08)
TB_TEST(dead_hbm_still_reports_the_fault) {
    S s;
    s.hbm.stall_b = s.hbm.stall_r = false;
    Prog p; p.op = OP_XOR_COPY; p.in_gpa = DRAM + 0x80000; p.in_size = 0x4000;
    s.launch(p);
    s.ticks(400);
    s.hbm.stall_b = s.hbm.stall_r = true;
    TB_CHECK(s.run_until([&] { return (s.cyc % 64 == 0) && (s.st() & S_FAULT); }, 100000), "FAULT although the drain hangs");
    TB_EQ(s.st() & (S_BUSY | S_DONE), S_BUSY, "BUSY until HBM answers, no DONE");
    TB_EQ(s.err(), E_AXI, "0x03");
    TB_EQ(s.rd(IRQ_STATUS), 2, "FAULT_IRQ");
    TB_EQ(s.wr(CONTROL, C_SRESET), 0, "SOFT_RESET gets its response");
    s.hbm.stall_b = s.hbm.stall_r = false;
    s.wait_stop();
    TB_EQ(s.st(), S_HALTED | S_HBM, "recovered once HBM answers");
    s.clean();
    xor_run(s, DRAM + 0x80000, 0x1000, 0x01020304, 9);
    s.clean();
}

TB_TEST(cattrip_handling) {
    S s;
    Prog p; p.op = OP_HANG;
    s.launch(p);
    s.ticks(200);
    s.d->dram_1_stat_cattrip = 1;
    s.ticks(20);
    TB_EQ((uint32_t)s.d->hbm_cattrip_ls, TB_HAS_HBM_IP, "HBM_CATTRIP_LS = OR of the HBM IP trips (0 without HBM IP)");
    if (TB_HAS_HBM_IP) {
        s.wait_stop();
        TB_EQ(s.st(), S_HALTED | S_FAULT, "CATTRIP drops HBM_READY and faults the run");
        TB_EQ(s.err(), E_AXI, "0x03");
        s.d->dram_1_stat_cattrip = 0;
        s.d->dram_0_stat_cattrip = 1;
        s.ticks(10);
        TB_EQ((uint32_t)s.d->hbm_cattrip_ls, 1, "dram_0 trip");
        s.reset_for_next();
        s.wr_ok(CONTROL, C_START);
        TB_EQ(s.err(), E_STATE, "no START while tripped");
        s.d->dram_0_stat_cattrip = 0;
        TB_CHECK(s.run_until([&] { return (s.st() & S_HBM) != 0; }, 100), "HBM_READY back");
    } else {
        TB_EQ(s.st() & (S_BUSY | S_FAULT | S_HBM), S_BUSY | S_HBM, "no HBM IP: status inputs ignored");
        s.wr_ok(CONTROL, C_HALT);
        s.wait_stop();
    }
    s.clean();
}

}  // namespace

int main(int argc, char **argv) {
    Verilated::commandArgs(1, argv);
    return run_main(argc, argv);
}
