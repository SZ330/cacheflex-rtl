// tb_soc.cpp - co-simulation of cf_u50_shell_top with the real Ocelot BL / CacheFlex SoC (GUEST_KIND 1).
//
// Drives the shell exactly as the host runtime does: load the guest ELF into HBM, program HREG-MAP-1 over
// AXI4-Lite, START, poll STATUS, then read the mailbox and the log ring from HBM (never from the caches).
// HBM is a plain 256 MiB AXI4 RAM with a fixed + pseudo-random latency; every burst is checked (INCR,
// 64-bit beats, inside the window, no 4 KiB crossing, WLAST).
//
//   Vtb_soc --elf FILE [--max-cycles N] [--timeout N] [--runs N] [--halt-at CYCLE] [--log FILE]
//           [--expect done|trap|timeout|mismatch|exit] [--result-gpa HEX --result-size N] [--latency N]
//           [--param NAME=VALUE]... [--param2 NAME=VALUE]... [--result-file FILE] [--shell-result-gpa HEX]
//
// Like the host tool, the testbench writes the run-parameter block (u50_result_fmt.h) and zeroes the header page
// of the result buffer before START; --param2 replaces parameters from the second run on.  --result-file dumps
// the result buffer from HBM after every finished run (FILE, FILE.1, ...) for host/u50-oracle: the guest leaves
// its results in the write-back caches, so only the shell's flush can make them readable there.
// --shell-result-gpa programs RESULT_ADDR with an address other than the one the guest was told: the negative
// control of that flush (the image at --result-gpa must then stay stale in HBM).
//
// Before the first run HBM is filled with a pattern and the mailbox state word is preset to DONE, so an
// unwritten line, a stale DONE or a missing cache flush is visible.  --halt-at stops the first run with
// CONTROL.HALT mid-flight and then runs the image again.  Prints one "RESULT {json}" line per run; exit 0
// only when every run ended as expected.
// Build defines: TB_VLEN, TB_CF.
#include "Vcf_u50_shell_top.h"
#include "tb_common.h"
#include "u50_mailbox_ext.h"
#include "u50_result_fmt.h"

using namespace tb;

namespace {

enum : uint32_t {
    DEVICE_ID = 0x00, ABI_VERSION = 0x04, CAPABILITIES = 0x08, VLEN_BITS = 0x0C, CONTROL = 0x10, STATUS = 0x14,
    ERROR_CODE = 0x18, IRQ_STATUS = 0x1C, ENTRY_PC_LO = 0x20, IMAGE_ADDR_LO = 0x28, IMAGE_SIZE_LO = 0x30,
    RESULT_ADDR_LO = 0x38, RESULT_SIZE = 0x40, TIMEOUT_CYCLES = 0x44, CYCLE_LO = 0x48, SPM_READS_LO = 0x50,
    SPM_WRITES_LO = 0x58, HBM_BYTES_LO = 0x60, HEARTBEAT = 0x68, FAULT_PC_LO = 0x6C, RUN_ID = 0x74,
};
enum : uint32_t { C_START = 1, C_HALT = 2, C_CLEAR = 8 };
enum : uint32_t { S_BUSY = 1, S_HALTED = 2, S_DONE = 4, S_FAULT = 8, S_HBM = 16, S_SPM = 32 };
constexpr uint64_t DRAM = 0x80000000ull, DRAM_SIZE = 0x10000000ull;
constexpr uint64_t MAILBOX = 0x8FF00000ull, LOG = MAILBOX + 0x1000, LOG_BYTES = 0xFF000;
constexpr uint64_t TELEM = MAILBOX + U50_MB_TELEM_OFFSET;

struct Hbm {
    std::vector<uint8_t> m;
    Vcf_u50_shell_top *d;
    unsigned lat;
    uint64_t now = 0;
    std::mt19937 rng{1};
    struct Rd { uint64_t addr, due; unsigned len, k; uint32_t id; };
    struct Wr { uint64_t addr; unsigned len, k; uint32_t id; };
    struct Rsp { uint32_t id; uint64_t due; };
    std::deque<Rd> rq;
    std::deque<Wr> wq;
    std::deque<Rsp> bq;
    uint64_t rd_bursts = 0, wr_bursts = 0;
    Hbm(Vcf_u50_shell_top *dut, unsigned l) : m(DRAM_SIZE), d(dut), lat(l) {}
    uint64_t due() { return now + lat + rng() % 16; }
    void drive() {
        d->m_axi_hbm_awready = wq.size() < 8;
        d->m_axi_hbm_arready = rq.size() < 8;
        d->m_axi_hbm_wready = !wq.empty();
        bool r = !rq.empty() && rq.front().due <= now;
        d->m_axi_hbm_rvalid = r;
        if (r) {
            uint64_t v;
            memcpy(&v, &m[rq.front().addr + 8 * rq.front().k], 8);
            d->m_axi_hbm_rdata = v;
            d->m_axi_hbm_rid = rq.front().id;
            d->m_axi_hbm_rlast = rq.front().k == rq.front().len;
        }
        d->m_axi_hbm_rresp = 0;
        bool b = !bq.empty() && bq.front().due <= now;
        d->m_axi_hbm_bvalid = b;
        d->m_axi_hbm_bid = b ? bq.front().id : 0;
        d->m_axi_hbm_bresp = 0;
    }
    void check(uint64_t a, unsigned len, unsigned size, unsigned burst) {
        TB_CHECK(burst == 1 && size == 3, "HBM burst type %u size %u", burst, size);
        TB_CHECK((a & 7) == 0 && a + 8ull * (len + 1) <= DRAM_SIZE, "HBM address 0x%" PRIx64, a);
        TB_CHECK((a >> 12) == ((a + 8ull * (len + 1) - 1) >> 12), "4 KiB crossing at 0x%" PRIx64, a);
    }
    void sample() {
        if (d->m_axi_hbm_rvalid && d->m_axi_hbm_rready && rq.front().k++ == rq.front().len) rq.pop_front();
        if (d->m_axi_hbm_bvalid && d->m_axi_hbm_bready) bq.pop_front();
        if (d->m_axi_hbm_wvalid && d->m_axi_hbm_wready) {
            Wr &w = wq.front();
            uint64_t v = d->m_axi_hbm_wdata, a = w.addr + 8 * w.k;
            for (int i = 0; i < 8; i++)
                if ((d->m_axi_hbm_wstrb >> i) & 1) m[a + i] = (uint8_t)(v >> (8 * i));
            TB_CHECK(d->m_axi_hbm_wlast == (w.k == w.len), "WLAST");
            if (w.k++ == w.len) { bq.push_back({w.id, due()}); wq.pop_front(); }
        }
        if (d->m_axi_hbm_awvalid && d->m_axi_hbm_awready) {
            check(d->m_axi_hbm_awaddr, d->m_axi_hbm_awlen, d->m_axi_hbm_awsize, d->m_axi_hbm_awburst);
            wq.push_back({d->m_axi_hbm_awaddr, d->m_axi_hbm_awlen, 0, (uint32_t)d->m_axi_hbm_awid});
            wr_bursts++;
        }
        if (d->m_axi_hbm_arvalid && d->m_axi_hbm_arready) {
            check(d->m_axi_hbm_araddr, d->m_axi_hbm_arlen, d->m_axi_hbm_arsize, d->m_axi_hbm_arburst);
            rq.push_back({d->m_axi_hbm_araddr, due(), d->m_axi_hbm_arlen, 0, (uint32_t)d->m_axi_hbm_arid});
            rd_bursts++;
        }
        now++;
    }
    template <typename T> T get(uint64_t gpa) const { T v; memcpy(&v, &m[gpa - DRAM], sizeof v); return v; }
    template <typename T> void put(uint64_t gpa, T v) { memcpy(&m[gpa - DRAM], &v, sizeof v); }
};

struct Elf { uint64_t entry = 0, lo = ~0ull, hi = 0; };

struct Sim {
    std::unique_ptr<VerilatedContext> ctx{new VerilatedContext};
    std::unique_ptr<Vcf_u50_shell_top> d;
    std::unique_ptr<Hbm> h;
    explicit Sim(unsigned lat, unsigned threads) {
        static const char *no_args[] = {"tb_soc"};      // plusarg_reader needs an (empty) argument list
        ctx->commandArgs(1, no_args);
        ctx->threads(threads);
        d.reset(new Vcf_u50_shell_top{ctx.get()});
        h.reset(new Hbm(d.get(), lat));
        d->s_axi_control_awvalid = d->s_axi_control_wvalid = d->s_axi_control_arvalid = 0;
        d->s_axi_control_bready = d->s_axi_control_rready = 1;
        d->s_axi_control_wstrb = 0xF;
        d->hbm_cal_done = d->dram_0_stat_cattrip = d->dram_1_stat_cattrip = 0;
        d->ap_rst_n = 0;
        ticks(16);
        d->ap_rst_n = 1;
        d->hbm_cal_done = 1;
        ticks(16);
    }
    void tick() {
        h->drive();
        d->ap_clk = 0; d->eval();
        h->sample();
        d->ap_clk = 1; d->eval();
    }
    void ticks(uint64_t n) { while (n--) tick(); }
    void wr(uint32_t off, uint32_t v) {
        bool aw = false, w = false;
        for (int i = 0; i < 4000; i++) {
            d->s_axi_control_awaddr = off; d->s_axi_control_awvalid = !aw;
            d->s_axi_control_wdata = v; d->s_axi_control_wvalid = !w;
            h->drive();
            d->ap_clk = 0; d->eval();
            aw |= d->s_axi_control_awvalid && d->s_axi_control_awready;
            w |= d->s_axi_control_wvalid && d->s_axi_control_wready;
            bool b = d->s_axi_control_bvalid;
            uint32_t resp = d->s_axi_control_bresp;
            h->sample();
            d->ap_clk = 1; d->eval();
            if (b) { d->s_axi_control_awvalid = d->s_axi_control_wvalid = 0; TB_EQ(resp, 0, "BRESP"); return; }
        }
        TB_CHECK(false, "no B for register 0x%x", off);
    }
    uint32_t rd(uint32_t off) {
        bool ar = false;
        for (int i = 0; i < 400; i++) {
            d->s_axi_control_araddr = off; d->s_axi_control_arvalid = !ar;
            h->drive();
            d->ap_clk = 0; d->eval();
            ar |= d->s_axi_control_arvalid && d->s_axi_control_arready;
            bool r = d->s_axi_control_rvalid;
            uint32_t v = d->s_axi_control_rdata;
            h->sample();
            d->ap_clk = 1; d->eval();
            if (r) { d->s_axi_control_arvalid = 0; return v; }
        }
        TB_CHECK(false, "no R for register 0x%x", off);
        return 0;
    }
    uint64_t rd64(uint32_t lo) { uint64_t l = rd(lo); return l | ((uint64_t)rd(lo + 4) << 32); }
    void w64(uint32_t lo, uint64_t v) { wr(lo, (uint32_t)v); wr(lo + 4, (uint32_t)(v >> 32)); }
};

Elf load_elf(Hbm &h, const std::string &path) {
    FILE *f = fopen(path.c_str(), "rb");
    TB_CHECK(f, "cannot open %s", path.c_str());
    std::vector<uint8_t> b;
    uint8_t buf[65536];
    for (size_t n; (n = fread(buf, 1, sizeof buf, f)) > 0;) b.insert(b.end(), buf, buf + n);
    fclose(f);
    auto g64 = [&](size_t o) { uint64_t v; TB_CHECK(o + 8 <= b.size(), "ELF truncated"); memcpy(&v, &b[o], 8); return v; };
    auto g16 = [&](size_t o) { uint16_t v; TB_CHECK(o + 2 <= b.size(), "ELF truncated"); memcpy(&v, &b[o], 2); return v; };
    TB_CHECK(b.size() > 64 && !memcmp(b.data(), "\x7f" "ELF\x02\x01", 6), "%s is not a little-endian ELF64", path.c_str());
    Elf e;
    e.entry = g64(24);
    uint64_t phoff = g64(32);
    for (unsigned i = 0; i < g16(56); i++) {
        size_t p = phoff + (size_t)i * g16(54);
        if ((uint32_t)g64(p) != 1) continue;                      // PT_LOAD
        uint64_t off = g64(p + 8), pa = g64(p + 24), fs = g64(p + 32), ms = g64(p + 40);
        if (!ms) continue;
        TB_CHECK(pa >= DRAM && pa + ms <= DRAM + DRAM_SIZE && off + fs <= b.size() && fs <= ms, "PT_LOAD outside DRAM");
        memset(&h.m[pa - DRAM], 0, ms);
        memcpy(&h.m[pa - DRAM], &b[off], fs);
        e.lo = std::min<uint64_t>(e.lo, pa & ~0xFFFull);
        e.hi = std::max<uint64_t>(e.hi, (pa + ms + 0xFFF) & ~0xFFFull);
    }
    TB_CHECK(e.hi > e.lo, "no PT_LOAD");
    return e;
}

using Params = std::vector<std::pair<std::string, uint64_t>>;

void add_param(Params &p, const std::string &s) {
    size_t eq = s.find('=');
    TB_CHECK(eq != std::string::npos && eq > 0 && eq < U50_PB_NAME_BYTES, "parameter %s is not NAME=VALUE", s.c_str());
    std::string name = s.substr(0, eq);
    uint64_t v = strtoull(s.c_str() + eq + 1, nullptr, 0);
    for (auto &x : p) if (x.first == name) { x.second = v; return; }
    p.emplace_back(name, v);
}

void write_params(Hbm &h, const Params &p) {
    u50_pb_block_t b;
    memset(&b, 0, sizeof b);
    TB_CHECK(p.size() <= U50_PB_MAX_PARAMS, "too many parameters");
    b.magic = U50_PB_MAGIC;
    b.version = U50_PB_VERSION;
    b.count = (uint32_t)p.size();
    for (size_t i = 0; i < p.size(); i++) {
        memcpy(b.param[i].name, p[i].first.c_str(), p[i].first.size());
        b.param[i].value = p[i].second;
    }
    memcpy(&h.m[U50_PB_GPA - DRAM], &b, sizeof b);
}

}  // namespace

int main(int argc, char **argv) {
    std::string elf, log, result_file, expect = "done";
    std::vector<std::string> par, par2;
    uint64_t max_cycles = 50000000, halt_at = 0, res = 0x8FE00000ull, shell_res = 0;
    uint32_t timeout = 0, res_size = 0x1000;
    unsigned runs = 1, lat = 60, threads = 4;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (i + 1 >= argc) { fprintf(stderr, "missing value for %s\n", a.c_str()); return 2; }
        const char *v = argv[++i];
        if (a == "--elf") elf = v;
        else if (a == "--log") log = v;
        else if (a == "--expect") expect = v;
        else if (a == "--max-cycles") max_cycles = strtoull(v, nullptr, 0);
        else if (a == "--halt-at") halt_at = strtoull(v, nullptr, 0);
        else if (a == "--timeout") timeout = strtoul(v, nullptr, 0);
        else if (a == "--runs") runs = strtoul(v, nullptr, 0);
        else if (a == "--latency") lat = strtoul(v, nullptr, 0);
        else if (a == "--threads") threads = strtoul(v, nullptr, 0);
        else if (a == "--result-gpa") res = strtoull(v, nullptr, 16);
        else if (a == "--shell-result-gpa") shell_res = strtoull(v, nullptr, 16);
        else if (a == "--result-file") result_file = v;
        else if (a == "--param") par.push_back(v);
        else if (a == "--param2") par2.push_back(v);
        else if (a == "--result-size") res_size = strtoul(v, nullptr, 0);
        else { fprintf(stderr, "unknown option %s\n", a.c_str()); return 2; }
    }
    if (elf.empty()) { fprintf(stderr, "usage: Vtb_soc --elf FILE [options]\n"); return 2; }
    int bad = 0;
    try {
        Sim s(lat, threads);
        uint32_t caps = s.rd(CAPABILITIES), want = TB_CF ? 0x3F : 0x3D;
        TB_EQ(s.rd(DEVICE_ID), 0x43465535, "DEVICE_ID");
        TB_EQ(s.rd(ABI_VERSION), 0x00010000, "ABI_VERSION");
        TB_EQ(caps, want, "CAPABILITIES");
        TB_EQ(s.rd(VLEN_BITS), TB_VLEN, "VLEN_BITS");
        TB_CHECK(s.rd(STATUS) & S_HBM, "HBM_READY");
        for (uint64_t a = 0; a < DRAM_SIZE; a += 8) s.h->put<uint64_t>(DRAM + a, (a * 0x9E3779B97F4A7C15ull) | 1);
        s.h->put<uint32_t>(MAILBOX + 8, 2);
        unsigned total = runs + (halt_at ? 1 : 0);
        for (unsigned r = 0; r < total; r++) {
            bool halted = halt_at && r == 0;
            Elf e = load_elf(*s.h, elf);
            Params p{{U50_PB_RESULT_ADDR, res}, {U50_PB_RESULT_SIZE, res_size}};
            for (auto &x : par) add_param(p, x);
            if (r) for (auto &x : par2) add_param(p, x);
            write_params(*s.h, p);
            memset(&s.h->m[TELEM - DRAM], 0, U50_MB_EXT_BLOCK_BYTES);   // as the host does before every START
            memset(&s.h->m[res - DRAM], 0, std::min<uint64_t>(res_size, U50_RB_PAGE_BYTES));
            s.w64(ENTRY_PC_LO, e.entry); s.w64(IMAGE_ADDR_LO, e.lo); s.w64(IMAGE_SIZE_LO, e.hi - e.lo);
            s.w64(RESULT_ADDR_LO, shell_res ? shell_res : res); s.wr(RESULT_SIZE, res_size); s.wr(TIMEOUT_CYCLES, timeout); s.wr(RUN_ID, 100 + r);
            s.wr(CONTROL, C_CLEAR);
            s.wr(CONTROL, C_START);
            TB_EQ(s.rd(ERROR_CODE), 0, "START accepted");
            uint64_t t0 = s.h->now, beat = 0;
            uint32_t st;
            for (;;) {
                s.ticks(2000);
                st = s.rd(STATUS);
                uint64_t c = s.h->now - t0;
                if (halted && c >= halt_at) { s.wr(CONTROL, C_HALT); s.ticks(20000); st = s.rd(STATUS); break; }
                if (!(st & S_BUSY)) break;
                if (c >= max_cycles) break;
                if (c / 1000000 != beat) {
                    beat = c / 1000000;
                    fprintf(stderr, "run %u cycle %" PRIu64 "M heartbeat %u pc-tail\n", r, beat, s.rd(HEARTBEAT));
                }
            }
            uint32_t err = s.rd(ERROR_CODE), state = s.h->get<uint32_t>(MAILBOX + 8), code = s.h->get<uint32_t>(MAILBOX + 12);
            uint64_t tail = s.h->get<uint64_t>(MAILBOX + 0x70);
            bool telem = s.h->get<uint32_t>(TELEM + U50_MB_TELEM_MAGIC_OFF) == U50_MB_TELEM_MAGIC &&
                         s.h->get<uint32_t>(TELEM + U50_MB_TELEM_VERSION_OFF) == U50_MB_TELEM_VERSION;
            bool ok;
            if (halted) ok = !(st & S_BUSY) && (st & S_HALTED);
            else if (expect == "done") ok = (st & S_DONE) && !(st & S_FAULT) && !err && state == 2 && code == 0;
            else if (expect == "trap") ok = (st & S_FAULT) && err == 4 && state == 3;
            else if (expect == "exit") ok = (st & S_DONE) && !(st & S_FAULT) && !err && state == 2 && code != 0;
            else if (expect == "mismatch") ok = (st & S_FAULT) && err == 8 && state == 4;
            else ok = (st & S_FAULT) && err == 5;
            // the block the host needs from every finished or trapped guest, read from HBM like everything else
            if (!halted && (expect == "done" || expect == "trap" || expect == "exit") && !telem) {
                printf("FAIL no guest telemetry block in HBM\n");
                ok = false;
            }
            printf("RESULT {\"run\":%u,\"ok\":%s,\"halted\":%s,\"status\":%u,\"error_code\":%u,\"mailbox_state\":%u,\"exit_code\":%u,"
                   "\"cycles\":%" PRIu64 ",\"heartbeat\":%u,\"spm_reads\":%" PRIu64 ",\"spm_writes\":%" PRIu64
                   ",\"hbm_bytes\":%" PRIu64 ",\"fault_pc\":\"0x%" PRIx64 "\",\"mcause\":%" PRIu64 ",\"mepc\":\"0x%" PRIx64
                   "\",\"vlen_bits\":%u,\"profile_code\":\"0x%x\",\"log_bytes\":%" PRIu64
                   ",\"telemetry\":%s,\"spm_bridge_ops\":%" PRIu64 ",\"spm_lsq_ops\":%" PRIu64 "}\n",
                   r, ok ? "true" : "false", halted ? "true" : "false", st, err, state, code, s.rd64(CYCLE_LO), s.rd(HEARTBEAT),
                   s.rd64(SPM_READS_LO), s.rd64(SPM_WRITES_LO), s.rd64(HBM_BYTES_LO), s.rd64(FAULT_PC_LO),
                   s.h->get<uint64_t>(MAILBOX + 0x28), s.h->get<uint64_t>(MAILBOX + 0x30), s.h->get<uint32_t>(MAILBOX + 0x10),
                   s.h->get<uint32_t>(MAILBOX + 0x18), tail, telem ? "true" : "false",
                   s.h->get<uint64_t>(TELEM + U50_MB_TELEM_SPM_BRIDGE_OPS), s.h->get<uint64_t>(TELEM + U50_MB_TELEM_SPM_LSQ_OPS));
            fflush(stdout);
            bad += !ok;
            if (!halted && tail && tail < LOG_BYTES) {
                FILE *f = log.empty() ? stdout : fopen(log.c_str(), r ? "ab" : "wb");
                if (f) { fwrite(&s.h->m[LOG - DRAM], 1, tail, f); if (f != stdout) fclose(f); }
            }
            if (!halted && !result_file.empty()) {
                FILE *f = fopen((r ? result_file + "." + std::to_string(r) : result_file).c_str(), "wb");
                TB_CHECK(f && fwrite(&s.h->m[res - DRAM], 1, res_size, f) == res_size && !fclose(f), "cannot write %s", result_file.c_str());
            }
        }
        s.d->final();
    } catch (const std::exception &x) {
        printf("FAIL %s\n", x.what());
        return 1;
    }
    printf("%s\n", bad ? "FAIL" : "PASS");
    return bad ? 1 : 0;
}
