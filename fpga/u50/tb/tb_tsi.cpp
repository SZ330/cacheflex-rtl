// tb_tsi.cpp - unit suite of cf_u50_tsi_host against a model of the testchipip SerialAdapter.
//
// The model accepts the TSI word stream (cmd, addr lo/hi, nwords-1 lo/hi, data) with random back-pressure and
// latency, keeps a word memory, and logs every transaction, so the tests can check the exact boot / poll /
// flush sequence and its order.  Built with small POLL / SETTLE / BOOT_WAIT cycle parameters and the flush
// bounds TB_FAULT_FLUSH / TB_DONE_FLUSH.
#include "Vcf_u50_tsi_host.h"
#include "tb_common.h"

using namespace tb;

namespace {

constexpr uint64_t MB = 0x8FF00000ull, LOG = MB + 0x1000, LOG_BYTES = 0xFF000;
constexpr uint64_t BOOT_REG = 0x4000, MSIP = 0x02000000, FLUSH = 0x02010200;
enum : uint32_t { ST_RUNNING = 1, ST_DONE = 2, ST_TRAPPED = 3, ST_MISMATCH = 4 };

struct Xact { bool write; uint64_t addr; std::vector<uint32_t> data; };

struct S {
    std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};
    std::unique_ptr<Vcf_u50_tsi_host> d{new Vcf_u50_tsi_host{ctx.get()}};
    std::map<uint64_t, uint32_t> mem;
    std::vector<Xact> log;
    std::mt19937 rng;
    unsigned stall;                         // 0..3: probability / 4 of a stalled beat
    std::function<void(S &)> on_read;       // called before a read is served
    // adapter state
    std::vector<uint32_t> in;
    std::deque<uint32_t> out;
    uint64_t busy_until = 0, cyc = 0;
    unsigned done = 0, fault = 0, code = 0, polls = 0;
    uint64_t pend_at = 0, end_at = 0;       // cycle of fault_pend_o, cycle of done_o / fault_o
    bool wedge = false;                     // the coherent bus stops answering
    uint64_t fault_pc = 0;
    explicit S(uint32_t seed = 1, unsigned st = 1) : rng(seed), stall(st) {
        put(MB + 8, ST_DONE);               // stale result of an earlier run
        put(MB + 12, 0x55);
        d->entry_pc_i = 0x80001000ull;
        d->result_addr_i = 0x8F000040ull;
        d->result_size_i = 0x100;
        reset();
    }
    ~S() { d->final(); }
    void put(uint64_t a, uint32_t v) { mem[a] = v; }
    void put64(uint64_t a, uint64_t v) { mem[a] = (uint32_t)v; mem[a + 4] = (uint32_t)(v >> 32); }
    uint32_t get(uint64_t a) { auto i = mem.find(a); return i == mem.end() ? 0 : i->second; }
    void reset() {
        d->rst_n = 0;
        in.clear(); out.clear();
        for (int i = 0; i < 4; i++) tick();
        d->rst_n = 1;
    }
    void serve() {
        if (in.size() < 5) return;
        bool w = in[0] == 1;
        TB_CHECK(in[0] <= 1, "TSI command %u", in[0]);
        uint64_t a = in[1] | ((uint64_t)in[2] << 32), n = (in[3] | ((uint64_t)in[4] << 32)) + 1;
        TB_CHECK(n <= 2 && (a & 3) == 0, "TSI access 0x%" PRIx64 " words %" PRIu64, a, n);
        if (w && in.size() < 5 + n) return;
        Xact x{w, a, {}};
        if (!w && on_read) on_read(*this);
        for (uint64_t i = 0; i < n; i++) {
            if (w) { mem[a + 4 * i] = in[5 + i]; x.data.push_back(in[5 + i]); }
            else { out.push_back(get(a + 4 * i)); x.data.push_back(get(a + 4 * i)); }
        }
        if (!w && a == MB + 8) polls++;
        log.push_back(x);
        in.clear();
        busy_until = cyc + rng() % 12;      // the next command is accepted only after this one completed
    }
    void tick() {
        bool idle = cyc >= busy_until && out.empty() && !wedge;
        d->tsi_in_ready = idle && rng() % 4 >= stall;
        d->tsi_out_valid = !out.empty() && cyc >= busy_until && (rng() % 4 >= stall || out_held);
        d->tsi_out_bits = out.empty() ? 0xDEADBEEF : out.front();
        d->clk = 0; d->eval();
        bool i = d->tsi_in_valid && d->tsi_in_ready, o = d->tsi_out_valid && d->tsi_out_ready;
        out_held = d->tsi_out_valid && !d->tsi_out_ready;
        uint32_t w = d->tsi_in_bits;
        d->clk = 1; d->eval();
        if (d->rst_n) {
            if (o) out.pop_front();
            if (i) { in.push_back(w); serve(); }
            if (d->fault_pend_o && !pend_at) { pend_at = cyc; code = d->fault_code_o; fault_pc = d->fault_pc_o; }
            if (d->fault_pend_o) TB_CHECK(code == d->fault_code_o && fault_pc == d->fault_pc_o, "a pending fault is final");
            if (d->done_o || d->fault_o) end_at = cyc;
            if (d->done_o) done++;
            if (d->fault_o) { fault++; code = d->fault_code_o; fault_pc = d->fault_pc_o; }
        }
        cyc++;
    }
    bool out_held = false;
    void finish(uint64_t max = 400000) {
        for (uint64_t i = 0; i < max && !done && !fault; i++) tick();
        TB_CHECK(done + fault == 1, "no completion (%zu transactions)", log.size());
        size_t n = log.size();
        for (int i = 0; i < 2000; i++) tick();
        TB_CHECK(done + fault == 1 && log.size() == n, "activity after completion");
    }
    void run_guest(uint32_t state, uint32_t after_polls) {   // the "guest" reaches `state` after some polls
        on_read = [state, after_polls](S &s) {
            if (s.polls >= after_polls) s.put(MB + 8, state);
            else s.put(MB + 8, ST_RUNNING);
        };
    }
    std::vector<uint64_t> flushed() {
        std::vector<uint64_t> f;
        for (auto &x : log)
            if (x.write && x.addr == FLUSH) {
                TB_EQ(x.data.size(), 2, "Flush64 is a 64-bit write");
                f.push_back(x.data[0] | ((uint64_t)x.data[1] << 32));
            }
        return f;
    }
};

std::vector<uint64_t> lines(uint64_t lo, uint64_t hi) {
    std::vector<uint64_t> v;
    for (uint64_t a = lo & ~63ull; a < hi; a += 64) v.push_back(a);
    return v;
}

void expect_flush(S &s, std::vector<std::pair<uint64_t, uint64_t>> ranges) {
    std::vector<uint64_t> want;
    for (auto &r : ranges) for (uint64_t a : lines(r.first, r.second)) want.push_back(a);
    auto got = s.flushed();
    TB_EQ(got.size(), want.size(), "flushed lines");
    for (size_t i = 0; i < got.size(); i++) TB_EQ(got[i], want[i], "flush order");
    // ordered after the last mailbox read and followed by a read-back that proves completion
    size_t last = 0;
    for (size_t i = 0; i < s.log.size(); i++) if (s.log[i].write) last = i;
    TB_CHECK(last + 2 == s.log.size() && !s.log.back().write, "one read-back after the last flush");
}

}  // namespace

TB_TEST(boot_sequence) {
    S s;
    s.run_guest(ST_DONE, 5);
    s.finish();
    TB_CHECK(s.log.size() > 8, "transactions");
    auto &l = s.log;
    TB_CHECK(l[0].write && l[0].addr == MB + 8 && l[0].data == std::vector<uint32_t>({0, 0}), "clear mailbox state / exit");
    TB_CHECK(l[1].write && l[1].addr == BOOT_REG && l[1].data == std::vector<uint32_t>({0x80001000u, 0}), "BOOT_ADDR_REG");
    TB_CHECK(!l[2].write && l[2].addr == BOOT_REG, "BOOT_ADDR_REG read-back");
    TB_CHECK(l[3].write && l[3].addr == MSIP && l[3].data == std::vector<uint32_t>({1}), "msip is one 32-bit write");
    for (size_t i = 4; i < 9; i++) TB_CHECK(!l[i].write && l[i].addr == MB + 8, "poll %zu", i);
    TB_EQ(s.done, 1, "done"); TB_EQ(s.fault, 0, "fault");
}

TB_TEST(done_flushes_results) {
    S s(2);
    s.run_guest(ST_DONE, 3);
    s.put64(MB + 0x70, 200);
    s.finish();
    expect_flush(s, {{MB, MB + 0x1000}, {LOG, LOG + 200}, {0x8F000040, 0x8F000140}});
    TB_EQ(s.done, 1, "done");
}

TB_TEST(unaligned_and_empty_result) {
    S s(3);
    s.d->result_addr_i = 0x8F00003Cull; s.d->result_size_i = 8;    // straddles two lines
    s.run_guest(ST_DONE, 1);
    s.finish();
    expect_flush(s, {{MB, MB + 0x1000}, {0x8F000000, 0x8F000044}});
    S e(4);
    e.d->result_size_i = 0;
    e.run_guest(ST_DONE, 1);
    e.finish();
    expect_flush(e, {{MB, MB + 0x1000}});
}

TB_TEST(log_is_clipped_to_the_ring) {
    S s(5, 0);
    s.d->result_size_i = 0;
    s.run_guest(ST_DONE, 1);
    s.put64(MB + 0x70, 0x123456789ull);     // byte counter far past the ring size: the whole ring is flushed
    s.finish(3000000);
    expect_flush(s, {{MB, MB + 0x1000}, {LOG, LOG + LOG_BYTES}});
}

TB_TEST(log_tail_settles) {
    S s(6);
    unsigned tails = 0;
    s.on_read = [&](S &m) {
        m.put(MB + 8, m.polls >= 2 ? ST_DONE : ST_RUNNING);
        if (m.in[1] == (uint32_t)(MB + 0x70)) m.put64(MB + 0x70, ++tails < 4 ? 64 * tails : 256);   // still printing
    };
    s.finish();
    TB_EQ(tails, 5, "tail read until two equal values");
    expect_flush(s, {{MB, MB + 0x1000}, {LOG, LOG + 256}, {0x8F000040, 0x8F000140}});
}

TB_TEST(trap_codes) {
    for (uint64_t cause : {2ull, 24ull, 0x8000000000000007ull}) {
        S s(7);
        s.put64(MB + 0x28, cause);
        s.put64(MB + 0x30, 0x80004E30ull);
        s.run_guest(ST_TRAPPED, 4);
        s.finish();
        TB_EQ(s.fault, 1, "fault"); TB_EQ(s.done, 0, "done");
        TB_EQ(s.code, cause == 24 ? 6 : 4, "fault code");
        TB_EQ(s.fault_pc, 0x80004E30ull, "fault PC");
        TB_CHECK(s.pend_at && s.pend_at < s.end_at, "the fault is known before its log is flushed");
        expect_flush(s, {{MB, MB + 0x1000}});      // mailbox and log only: a faulted run has no results
    }
}

TB_TEST(fault_is_reported_when_the_flush_hangs) {
    for (unsigned lines : {0u, 1u, 3u}) {   // the bus stops answering after this many flushed lines
        for (uint32_t state : {ST_TRAPPED, ST_MISMATCH}) {
            S s(20 + lines, 0);
            s.put64(MB + 0x28, 2);
            s.put64(MB + 0x30, 0x80004E30ull);
            s.put64(MB + 0x70, 4096);
            s.run_guest(state, 2);
            for (int i = 0; i < 100000 && !s.wedge; i++) {
                s.tick();
                s.wedge = s.pend_at && s.flushed().size() >= lines;
            }
            TB_CHECK(s.wedge, "reached the flush");
            s.finish(TB_FAULT_FLUSH + 100);
            TB_EQ(s.fault, 1, "fault"); TB_EQ(s.done, 0, "done");
            TB_EQ(s.code, state == ST_TRAPPED ? 4 : 8, "original code");
            TB_EQ(s.fault_pc, state == ST_TRAPPED ? 0x80004E30ull : 0x80001000ull, "original PC");
            TB_CHECK(s.end_at - s.pend_at <= TB_FAULT_FLUSH + 4, "strictly cycle-bounded");
        }
    }
}

TB_TEST(fault_is_reported_when_the_log_never_settles) {
    S s(30, 0);
    uint64_t tail = 0;
    s.on_read = [&](S &m) {
        m.put(MB + 8, m.polls >= 2 ? ST_TRAPPED : ST_RUNNING);
        if (m.in[1] == (uint32_t)(MB + 0x70)) m.put64(MB + 0x70, tail += 64);
    };
    s.finish(TB_FAULT_FLUSH + 20000);
    TB_EQ(s.fault, 1, "fault"); TB_EQ(s.code, 4, "trap");
    TB_CHECK(s.flushed().empty(), "still waiting for the log when the bound expired");
}

TB_TEST(done_is_never_reported_without_its_flush) {
    S s(31, 0);
    s.run_guest(ST_DONE, 2);
    for (int i = 0; i < 100000 && s.flushed().size() < 3; i++) s.tick();
    s.wedge = true;
    s.finish(TB_DONE_FLUSH + 100);
    TB_EQ(s.done, 0, "no DONE"); TB_EQ(s.fault, 1, "fault"); TB_EQ(s.code, 5, "TIMEOUT");
    TB_EQ(s.pend_at, 0, "the guest itself did not fault");
}

TB_TEST(mismatch_code) {
    S s(8);
    s.run_guest(ST_MISMATCH, 2);
    s.finish();
    TB_EQ(s.fault, 1, "fault"); TB_EQ(s.code, 8, "ABI / VLEN mismatch");
    TB_EQ(s.fault_pc, 0x80001000ull, "fault PC is ENTRY_PC");
}

TB_TEST(never_reports_a_stale_done) {
    S s(9);
    s.on_read = [](S &) {};                 // the guest never writes: only the FSM's own clear is visible
    for (int i = 0; i < 20000; i++) s.tick();
    TB_EQ(s.done + s.fault, 0, "completion from a stale mailbox");
    TB_CHECK(s.polls > 20, "keeps polling");
}

TB_TEST(reset_in_every_phase) {
    for (unsigned at = 5; at < 1500; at += 37) {
        S s(at, 2);
        s.run_guest(ST_DONE, 2);
        for (unsigned i = 0; i < at; i++) s.tick();
        s.put(MB + 8, ST_DONE);
        s.log.clear(); s.polls = 0; s.done = s.fault = 0;
        s.reset();
        s.finish();
        TB_CHECK(s.log[0].write && s.log[0].addr == MB + 8, "restart clears the mailbox first (reset at %u)", at);
        TB_EQ(s.done, 1, "done after restart");
    }
}

int main(int argc, char **argv) { return run_main(argc, argv); }
