// tb_guard.cpp - unit suite for cf_u50_hbm_guard (guest -> HBM range guard, 4 KiB checker, isolator).
// Build defines: TB_DATA_W, TB_DRAM_SIZE, TB_MAX_OST, TB_RESP_TIMEOUT (HBM_BASE = 0).
#include "Vcf_u50_hbm_guard.h"
#define TB_GST(sig) s_axi_##sig
#define TB_HBM(sig) m_axi_##sig
#include "tb_axi.h"

using namespace tb;

namespace {

constexpr uint64_t DRAM = 0x80000000ull;
constexpr uint64_t DSIZE = TB_DRAM_SIZE;
constexpr unsigned MAXSZ = __builtin_ctz(DB);

struct G {
    std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};
    std::unique_ptr<Vcf_u50_hbm_guard> d{new Vcf_u50_hbm_guard{ctx.get()}};
    AxiGuest<Vcf_u50_hbm_guard> g;
    AxiMem<Vcf_u50_hbm_guard> m;
    uint64_t violations = 0, errs = 0, bytes = 0, cyc = 0;
    std::vector<uint32_t> bresps_after_isolate;
    G(uint32_t seed = 1) : g(d.get(), seed), m(d.get(), 0, DSIZE, seed * 7 + 3) {
        d->rst_n = 0;
        d->isolate_i = 0;
        ticks(4);
        d->rst_n = 1;
        tick();
    }
    ~G() { d->final(); }
    void tick() {
        g.drive();
        m.drive();
        d->clk = 0; d->eval();
        if (d->isolate_i) TB_CHECK(!d->s_axi_bvalid && !d->s_axi_rvalid && !d->s_axi_awready && !d->s_axi_arready && !d->s_axi_wready,
                                   "guest port must be closed while isolated");
        g.sample();
        m.sample();
        d->clk = 1; d->eval();
        violations += d->violation_o;
        errs += d->axi_err_o;
        bytes += d->bytes_o;
        cyc++;
    }
    void ticks(int n) { while (n--) tick(); }
    bool run_until(const std::function<bool()> &f, int max = 5000) {
        for (int i = 0; i < max; i++) { if (f()) return true; tick(); }
        return f();
    }
    void isolate(bool on) { d->isolate_i = on; if (on) g.reset(); }
    void drain() {
        TB_CHECK(run_until([&] { return g.ops.empty() && g.wdata.empty() && m.quiet() && d->idle_o; }), "traffic did not drain");
        ticks(3);
        TB_CHECK(d->idle_o, "idle");
    }
    void no_protocol_errors() {
        TB_CHECK(m.errors.empty(), "HBM port protocol error: %s", m.errors.front().c_str());
    }
    std::vector<uint8_t> pattern(size_t n, uint8_t seed) {
        std::vector<uint8_t> v(n);
        for (size_t i = 0; i < n; i++) v[i] = (uint8_t)(seed * 31 + i * 7 + (i >> 8));
        return v;
    }
    // memory the HBM model holds for guest address a (HBM_BASE = 0)
    uint8_t hbm(uint64_t gpa) const { return m.mem.rd(gpa - DRAM); }
};

TB_TEST(write_read_roundtrip_with_translation) {
    G t;
    Memory ref;
    struct W { uint64_t a; unsigned len, size, burst; };
    const W ws[] = {
        {DRAM, 0, MAXSZ, 1},                        // one full-width beat at the window base
        {DRAM + 0x1000, 7, MAXSZ, 1},               // 8-beat burst
        {DRAM + 0x2000 + 3, 3, MAXSZ, 1},           // unaligned start
        {DRAM + 0x3000 + 8, 5, 2, 1},               // narrow 4-byte beats
        {DRAM + 0x4000 + 2 * DB, 3, MAXSZ, 2},      // WRAP, 4 beats, wraps to the container start
        {DRAM + DSIZE - 2 * DB, 1, MAXSZ, 1},       // last bytes of the window
    };
    uint8_t seed = 1;
    for (const W &w : ws) {
        auto data = t.pattern((size_t)(w.len + 1) << w.size, seed++);
        t.g.write(w.a, w.len, w.size, w.burst, data);
        AxiGuest<Vcf_u50_hbm_guard>::apply(ref, t.g.wdata.back());
    }
    t.drain();
    TB_EQ(t.g.bresps.size(), std::size(ws), "one B per burst");
    for (uint32_t r : t.g.bresps) TB_EQ(r, 0, "BRESP OKAY");
    for (size_t i = 0; i < std::size(ws); i++) TB_EQ(t.m.aw_addrs[i], ws[i].a - DRAM, "AW translated to HBM_BASE + gpa - DRAM_BASE");
    for (auto &pg : ref.pages)
        for (unsigned o = 0; o < 4096; o++) {
            uint64_t a = (pg.first << 12) + o;
            if (ref.rd(a) != t.hbm(a)) TB_CHECK(false, "HBM byte 0x%" PRIx64 " = 0x%x expected 0x%x", a, t.hbm(a), ref.rd(a));
        }
    for (const W &w : ws) t.g.read(w.a, w.len, w.size, w.burst);
    t.drain();
    TB_EQ(t.g.rdata.size(), std::size(ws), "one R burst per read");
    for (size_t i = 0; i < std::size(ws); i++) {
        const W &w = ws[i];
        TB_EQ(t.g.rresps[i], 0, "RRESP OKAY");
        TB_EQ(t.m.ar_addrs[i], w.a - DRAM, "AR translated");
        for (unsigned k = 0; k <= w.len; k++) {
            uint64_t ba = beat_addr(w.a, w.len, w.size, w.burst, k);
            uint64_t base = ba & ~(uint64_t)(DB - 1);
            for (uint64_t x = ba; x < (ba & ~((1ull << w.size) - 1)) + (1ull << w.size); x++)
                TB_EQ(t.g.rdata[i][k * DB + (x - base)], ref.rd(x), "read data");
        }
    }
    TB_EQ(t.violations, 0, "no violations");
    TB_EQ(t.errs, 0, "no errors");
    TB_EQ(t.bytes, t.m.wstrb_bytes + t.m.ar_bytes, "bytes_o = write strobes + read bytes");
    t.no_protocol_errors();
}

TB_TEST(random_traffic_with_backpressure) {
    for (uint32_t seed = 1; seed <= 4; seed++) {
        G t(seed);
        t.g.valid_pct = 50;
        t.m.ready_pct = 40;
        t.m.resp_delay = 6;
        std::mt19937 rng(seed);
        Memory ref;
        std::vector<std::pair<uint64_t, std::array<unsigned, 3>>> reads;
        for (int i = 0; i < 60; i++) {
            unsigned size = rng() % (MAXSZ + 1), len = rng() % 16;
            uint64_t span = (uint64_t)(len + 1) << size;
            uint64_t page = DRAM + (uint64_t)(rng() % 64) * 0x1000;
            uint64_t a = page + ((rng() % (4096 - span + 1)) & ~((1ull << size) - 1));
            if (rng() % 2) {
                t.g.write(a, len, size, 1, t.pattern(span, (uint8_t)i));
                AxiGuest<Vcf_u50_hbm_guard>::apply(ref, t.g.wdata.back());
            }
            t.ticks(rng() % 4);
        }
        t.drain();
        for (int i = 0; i < 20; i++) {
            uint64_t a = DRAM + (uint64_t)(rng() % 64) * 0x1000 + ((rng() % 64) << MAXSZ);
            a &= ~0xFFFull | (0x1000 - 4 * DB);   // keep 4 beats inside the page
            t.g.read(a, 3, MAXSZ, 1);
            reads.push_back({a, {3, MAXSZ, 1}});
        }
        t.drain();
        for (size_t i = 0; i < reads.size(); i++)
            for (unsigned b = 0; b < 4 * DB; b++)
                TB_EQ(t.g.rdata[i][b], ref.rd(reads[i].first + b), fmt("seed %u read %zu byte %u", seed, i, b).c_str());
        TB_EQ(t.violations, 0, "no violations");
        TB_EQ(t.bytes, t.m.wstrb_bytes + t.m.ar_bytes, "byte counter");
        t.no_protocol_errors();
    }
}

struct Bad { const char *what; uint64_t a; unsigned len, size, burst; };
const Bad BAD[] = {
    {"boot ROM window", 0x1000, 0, MAXSZ, 1},
    {"MMIO window", 0x02000000, 0, MAXSZ, 1},
    {"just below the DRAM window", DRAM - DB, 0, MAXSZ, 1},
    {"straddles the DRAM base", DRAM - 32, 1, 5, 1},
    {"just above the guest DRAM", DRAM + DSIZE, 0, MAXSZ, 1},
    {"host BAR / above 4 GiB", 0x100000000ull, 0, MAXSZ, 1},
    {"64-bit wrap", ~0ull - DB + 1, 1, MAXSZ, 1},
    {"4 KiB crossing", DRAM + 0x1000 - DB, 1, MAXSZ, 1},
    {"4 KiB crossing, long burst", DRAM + 0x2F00, 15, MAXSZ, 1},
    {"FIXED burst", DRAM, 1, MAXSZ, 0},
    {"reserved burst", DRAM, 1, MAXSZ, 3},
    {"AxSIZE wider than the bus", DRAM, 0, MAXSZ + 1, 1},
    {"WRAP with 3 beats", DRAM, 2, MAXSZ, 2},
    {"WRAP unaligned", DRAM + 1, 3, MAXSZ, 2},
};

void check_rejected(bool write) {
    for (const Bad &b : BAD) {
        G t;
        if (write) t.g.write(b.a, b.len, b.size, b.burst, std::vector<uint8_t>((size_t)(b.len + 1) << std::min(b.size, 7u), 0xEE));
        else t.g.read(b.a, b.len, b.size, b.burst);
        t.ticks(60);
        TB_EQ(t.violations, 1, b.what);
        TB_CHECK(t.errs >= 1, "%s: axi_err_o", b.what);
        TB_EQ(t.m.aw_count + t.m.ar_count + t.m.w_beats, 0, b.what);
        // nothing else is accepted until the controller isolates (guest reset)
        t.g.reset();
        if (write) t.g.read(DRAM, 0, MAXSZ, 1); else t.g.write(DRAM, 0, MAXSZ, 1, std::vector<uint8_t>(DB, 1));
        t.ticks(40);
        TB_EQ(t.m.aw_count + t.m.ar_count, 0, "blocked after a violation");
        TB_CHECK(!t.d->idle_o, "%s: not idle while a rejected request is pending", b.what);
        t.isolate(true);
        t.ticks(10);
        TB_CHECK(t.d->idle_o, "%s: idle once isolated", b.what);
        t.isolate(false);
        t.g.write(DRAM + 0x40 * DB, 0, MAXSZ, 1, std::vector<uint8_t>(DB, 0x5A));
        t.drain();
        TB_EQ(t.m.aw_count, 1, "guard reopened after isolation");
        TB_EQ(t.hbm(DRAM + 0x40 * DB), 0x5A, "write landed");
        TB_EQ(t.violations, 1, "single violation");
        t.no_protocol_errors();
    }
}

TB_TEST(illegal_writes_never_reach_hbm) { check_rejected(true); }
TB_TEST(illegal_reads_never_reach_hbm) { check_rejected(false); }

TB_TEST(wlast_mismatch_is_a_violation) {
    for (int bad : {0, 2, 3}) {
        G t;
        t.g.write(DRAM, 3, MAXSZ, 1, t.pattern(4 * DB, 9), bad);
        t.ticks(80);
        TB_EQ(t.violations, 1, fmt("WLAST wrong on beat %d", bad).c_str());
        TB_CHECK(t.errs >= 1, "axi_err_o");
        t.isolate(true);
        t.drain();
        TB_EQ(t.m.w_beats, 4, "the HBM burst is completed with the issued length");
        t.no_protocol_errors();   // includes the WLAST seen by the HBM
    }
}

TB_TEST(isolate_completes_partial_write_with_zero_strobes) {
    G t;
    t.m.ready_pct = 100;
    t.g.w_hold = 2;
    t.g.write(DRAM + 0x5000, 7, MAXSZ, 1, std::vector<uint8_t>(8 * DB, 0xA5));
    TB_CHECK(t.run_until([&] { return t.m.aw_count == 1 && t.m.w_beats == 2; }), "AW issued and 2 beats sent");
    t.ticks(20);
    TB_EQ(t.m.w_beats, 2, "the guard waits for guest data");
    t.isolate(true);
    t.drain();
    TB_EQ(t.m.w_beats, 8, "burst completed");
    TB_EQ(t.m.zero_strb_beats, 6, "remaining beats have WSTRB = 0");
    TB_EQ(t.m.b_count, 1, "B consumed by the guard");
    TB_EQ(t.g.bresps.size(), 0, "no B reaches the isolated guest");
    TB_EQ(t.hbm(DRAM + 0x5000 + 2 * DB - 1), 0xA5, "first beats written");
    TB_EQ(t.hbm(DRAM + 0x5000 + 2 * DB), 0, "isolated beats leave memory unchanged");
    t.no_protocol_errors();
}

TB_TEST(isolate_drains_outstanding_reads) {
    G t;
    t.m.stall_r = true;
    for (int i = 0; i < 3; i++) t.g.read(DRAM + 0x100 * DB * i, 7, MAXSZ, 1);
    TB_CHECK(t.run_until([&] { return t.m.ar_count == 3; }), "ARs issued");
    t.isolate(true);
    t.ticks(50);
    TB_CHECK(!t.d->idle_o, "not idle while reads are outstanding");
    t.m.stall_r = false;
    t.drain();
    TB_EQ(t.m.r_bursts, 3, "all R bursts consumed");
    TB_EQ(t.g.rdata.size(), 0, "no R reaches the isolated guest");
    t.no_protocol_errors();
}

TB_TEST(isolate_keeps_presented_request_valid) {
    G t;
    t.m.stall_aw = true;
    t.g.write(DRAM, 1, MAXSZ, 1, std::vector<uint8_t>(2 * DB, 1));
    TB_CHECK(t.run_until([&] { return (bool)t.d->m_axi_awvalid; }), "AW presented");
    t.tick();   // the HBM samples AWVALID high at a clock edge: from now on it must stay asserted
    t.isolate(true);
    t.ticks(30);
    TB_CHECK(t.d->m_axi_awvalid, "AWVALID held until AWREADY");
    t.m.stall_aw = false;
    t.drain();
    TB_EQ(t.m.aw_count, 1, "AW accepted");
    TB_EQ(t.m.zero_strb_beats, 2, "W completed with zero strobes");
    t.no_protocol_errors();
}

TB_TEST(isolate_drops_unpresented_requests) {
    G t;
    t.g.write(DRAM, 0, MAXSZ, 1, std::vector<uint8_t>(DB, 1));
    t.g.read(DRAM + 0x1000, 0, MAXSZ, 1);
    // accept both requests into the pipeline, then isolate before they reach the HBM port
    t.m.stall_aw = true;
    t.ticks(2);
    t.isolate(true);
    t.m.stall_aw = false;
    t.drain();
    TB_CHECK(t.m.aw_count <= 1 && t.m.ar_count <= 1, "at most the presented requests issue");
    TB_EQ(t.m.w_beats, t.m.aw_count, "every issued write burst completed");
    t.no_protocol_errors();
}

TB_TEST(closed_while_isolated) {
    G t;
    t.isolate(true);
    t.g.write(DRAM, 0, MAXSZ, 1, std::vector<uint8_t>(DB, 1));
    t.g.read(DRAM, 0, MAXSZ, 1);
    t.ticks(50);
    TB_EQ(t.m.aw_count + t.m.ar_count + t.m.w_beats, 0, "nothing passes");
    TB_CHECK(t.d->idle_o, "idle");
    t.g.reset();
    t.isolate(false);
    t.g.read(DRAM, 0, MAXSZ, 1);
    t.drain();
    TB_EQ(t.m.ar_count, 1, "open again");
}

TB_TEST(error_responses_flag_axi_err) {
    G t;
    t.m.err_lo = 0x3000; t.m.err_hi = 0x4000;
    t.g.write(DRAM + 0x3000, 0, MAXSZ, 1, std::vector<uint8_t>(DB, 1));
    t.drain();
    TB_EQ(t.g.bresps.at(0), 2, "SLVERR forwarded to the guest");
    TB_EQ(t.errs, 1, "write error pulses axi_err_o");
    t.g.read(DRAM + 0x3000, 1, MAXSZ, 1);
    t.drain();
    TB_EQ(t.g.rresps.at(0), 2, "read SLVERR forwarded");
    TB_CHECK(t.errs >= 2, "read error pulses axi_err_o");
    TB_EQ(t.violations, 0, "not a range violation");
}

TB_TEST(response_timeout_flags_axi_err) {
    G t;
    t.m.stall_b = true;
    t.g.write(DRAM, 0, MAXSZ, 1, std::vector<uint8_t>(DB, 1));
    TB_CHECK(t.run_until([&] { return t.m.w_beats == 1; }), "write sent");
    t.ticks(TB_RESP_TIMEOUT - 20);
    TB_EQ(t.errs, 0, "no error before RESP_TIMEOUT");
    t.ticks(40);
    TB_EQ(t.errs, 1, "one error after RESP_TIMEOUT");
    t.ticks(TB_RESP_TIMEOUT + 10);
    TB_EQ(t.errs, 1, "reported once");
    TB_CHECK(!t.d->idle_o, "still owed a response");
    t.m.stall_b = false;
    t.drain();
}

TB_TEST(outstanding_limit) {
    G t;
    t.m.stall_b = true;
    for (int i = 0; i < 2 * TB_MAX_OST; i++) t.g.write(DRAM + 0x1000 * i, 0, MAXSZ, 1, std::vector<uint8_t>(DB, (uint8_t)i));
    t.g.read(DRAM + 0x800, 0, MAXSZ, 1);
    t.ticks(200);
    TB_EQ(t.m.aw_count, TB_MAX_OST, "writes limited to MAX_OUTSTANDING");
    TB_EQ(t.m.ar_count, 0, "the in-order guest's read waits behind the blocked writes");
    t.m.stall_b = false;
    t.drain();
    TB_EQ(t.m.aw_count, 2 * TB_MAX_OST, "all writes");
    t.m.stall_r = true;
    for (int i = 0; i < 2 * TB_MAX_OST; i++) t.g.read(DRAM + 0x1000 * i, 1, MAXSZ, 1);
    t.ticks(200);
    TB_EQ(t.m.ar_count, 1 + TB_MAX_OST, "reads limited to MAX_OUTSTANDING");
    t.m.stall_r = false;
    t.drain();
    TB_EQ(t.m.ar_count, 1 + 2 * TB_MAX_OST, "all reads");
    TB_EQ(t.g.rdata.size(), 1 + 2 * TB_MAX_OST, "all read data returned");
    t.no_protocol_errors();
}

}  // namespace

int main(int argc, char **argv) {
    Verilated::commandArgs(1, argv);
    return run_main(argc, argv);
}
