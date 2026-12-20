// Phase-2 CacheFlex harness: SimDRAM DPI backed by testchipip mm_magic_t (the Phase-1 model) plus
// deterministic DRAM bus-fault injection for the CacheFlex bus-error tests (VERIFICATION_SPEC V-0xx, SIM-T*):
//
//   +cf_bus_fault=<hex pa>[:<denied|corrupt>[:<ops>[:<count>]]]     (repeatable)
//
// faults the AXI response of every transaction on the 64 B line containing pa whose operation is in <ops>
// ('+'-separated subset of get, put, probe; default all three): reads answer RRESP=DECERR (denied) or SLVERR
// (corrupt), writes BRESP=DECERR (TLToAXI4: non-OKAY B -> TileLink denied). A write whose strobes are all zero is a
// "probe" (the SPM engine's zero-mask PutPartial write-permission probe), any other write is a "put".
// <count> = number of faulting responses (default: persistent). Every injected fault is logged on stderr.
//
//   +cf_dram_watch=<hex pa>                                            (repeatable)
//
// counts the AXI read (AR) and write (AW) transactions on the 64 B line containing pa and logs the running totals
// ("[p2] dram_watch line=0x.. reads=N writes=M") - the outer-memory evidence for the non-allocating SPM bypass
// (V-021 / HW-BYPASS-01: a line spm_cp read around the L2 still misses the L2 afterwards).
//
//   +cf_dram_jitter=<hex seed>:<permille>
//
// seeded randomized AXI backpressure and response latency (V-014, SIM-T09): every cycle each of AR/AW/W ready is
// withheld, and an R/B response the model has ready but not yet presented is held back, with probability
// permille/1000 (xorshift64* stream of the seed).  AXI-legal: a presented valid is never withdrawn before its
// handshake; ready may drop.  The model only sees the handshakes that happened.  Totals at exit:
// "[p2] dram_jitter seed=.. permille=.. stalls ar=.. aw=.. w=.. r=.. b=.." (p2_dram_report).
#include <vpi_user.h>
#include <svdpi.h>
#include <stdint.h>
#include <string>
#include <cstring>
#include <cstdlib>
#include <cstdio>
#include <deque>
#include <vector>
#include "mm.h"

struct p2_fault { uint64_t line; bool denied; bool get, put, probe; long count; };
static std::vector<p2_fault> p2_faults;
struct p2_rtxn { uint64_t addr; int resp; };
struct p2_wtxn { uint64_t addr; unsigned strb_or; bool done; int resp; };
static std::deque<p2_rtxn> p2_rq;
static std::deque<p2_wtxn> p2_wq;   // AW accepted, W in progress / complete waiting for B (in order)
struct p2_watch { uint64_t line; unsigned long reads, writes; };
static std::vector<p2_watch> p2_watches;

static void p2_watch_event(uint64_t addr, bool write) {
  for (auto &w : p2_watches) {
    if (w.line != (addr & ~63ULL)) continue;
    (write ? w.writes : w.reads)++;
    fprintf(stderr, "[p2] dram_watch line=0x%llx reads=%lu writes=%lu\n", (unsigned long long)w.line, w.reads,
            w.writes);
  }
}

static void p2_parse_fault(const std::string &spec) {
  p2_fault f{0, true, true, true, true, -1};
  std::vector<std::string> parts;
  size_t s = 0, e;
  while ((e = spec.find(':', s)) != std::string::npos) { parts.push_back(spec.substr(s, e - s)); s = e + 1; }
  parts.push_back(spec.substr(s));
  f.line = strtoull(parts[0].c_str(), NULL, 16) & ~63ULL;
  if (parts.size() > 1 && !parts[1].empty()) f.denied = parts[1] != "corrupt";
  if (parts.size() > 2 && !parts[2].empty()) {
    f.get = parts[2].find("get") != std::string::npos;
    f.put = parts[2].find("put") != std::string::npos;
    f.probe = parts[2].find("probe") != std::string::npos;
  }
  if (parts.size() > 3 && !parts[3].empty()) f.count = strtol(parts[3].c_str(), NULL, 0);
  p2_faults.push_back(f);
  fprintf(stderr, "[p2] bus_fault armed line=0x%llx kind=%s get=%d put=%d probe=%d count=%ld\n",
          (unsigned long long)f.line, f.denied ? "denied" : "corrupt", f.get, f.put, f.probe, f.count);
}

// AXI response code for a transaction (0 = OKAY), consuming one count of a transient fault
static int p2_fault_resp(uint64_t addr, const char *op) {
  for (auto &f : p2_faults) {
    if (f.line != (addr & ~63ULL) || f.count == 0) continue;
    bool hit = (!strcmp(op, "get") && f.get) || (!strcmp(op, "put") && f.put) || (!strcmp(op, "probe") && f.probe);
    if (!hit) continue;
    if (f.count > 0) f.count--;
    fprintf(stderr, "[p2] bus_fault inject op=%s addr=0x%llx kind=%s\n", op, (unsigned long long)addr,
            f.denied ? "denied" : "corrupt");
    return (f.denied || strcmp(op, "get")) ? 3 /* DECERR */ : 2 /* SLVERR */;
  }
  return 0;
}

static uint64_t p2_jit_seed = 0, p2_jit_x = 0;
static unsigned p2_jit_pm = 0;
static unsigned long p2_jit_stalls[5];
// ready/valid values presented to the DUT in the previous tick (= the model's outputs without jitter)
static unsigned char p2_pr_ar, p2_pr_aw, p2_pr_w, p2_pr_r, p2_pr_b;

static bool p2_jit_roll() {
  p2_jit_x ^= p2_jit_x >> 12;
  p2_jit_x ^= p2_jit_x << 25;
  p2_jit_x ^= p2_jit_x >> 27;
  return ((p2_jit_x * 0x2545F4914F6CDD1DULL) >> 32) % 1000 < p2_jit_pm;
}

extern "C" void p2_dram_report() {
  if (!p2_jit_pm) return;
  fprintf(stderr, "[p2] dram_jitter seed=0x%llx permille=%u stalls ar=%lu aw=%lu w=%lu r=%lu b=%lu\n",
          (unsigned long long)p2_jit_seed, p2_jit_pm, p2_jit_stalls[0], p2_jit_stalls[1], p2_jit_stalls[2],
          p2_jit_stalls[3], p2_jit_stalls[4]);
}

static unsigned long p2_loadmem_addr = 0;
static std::string p2_loadmem_file;
static bool p2_args_parsed = false;

extern "C" void *memory_init(long long int mem_size, long long int word_size,
                             long long int line_size, long long int id_bits,
                             long long int clock_hz) {
  (void)id_bits;
  (void)clock_hz;
  if (!p2_args_parsed) {
    s_vpi_vlog_info info;
    if (!vpi_get_vlog_info(&info)) abort();
    for (int i = 1; i < info.argc; i++) {
      std::string arg(info.argv[i]);
      if (arg.find("+loadmem_addr=") == 0)
        p2_loadmem_addr = strtoul(arg.substr(strlen("+loadmem_addr=")).c_str(), NULL, 16);
      else if (arg.find("+loadmem=") == 0)
        p2_loadmem_file = arg.substr(strlen("+loadmem="));
      else if (arg.find("+cf_bus_fault=") == 0)
        p2_parse_fault(arg.substr(strlen("+cf_bus_fault=")));
      else if (arg.find("+cf_dram_jitter=") == 0) {
        std::string v = arg.substr(strlen("+cf_dram_jitter="));
        size_t c = v.find(':');
        p2_jit_seed = strtoull(v.substr(0, c).c_str(), NULL, 16);
        p2_jit_pm = c == std::string::npos ? 250 : (unsigned)strtoul(v.substr(c + 1).c_str(), NULL, 0);
        if (p2_jit_pm > 900) p2_jit_pm = 900;
        p2_jit_x = p2_jit_seed ? p2_jit_seed : 0x9E3779B97F4A7C15ULL;
        fprintf(stderr, "[p2] dram_jitter armed seed=0x%llx permille=%u\n", (unsigned long long)p2_jit_seed,
                p2_jit_pm);
      } else if (arg.find("+cf_dram_watch=") == 0) {
        uint64_t line = strtoull(arg.substr(strlen("+cf_dram_watch=")).c_str(), NULL, 16) & ~63ULL;
        p2_watches.push_back({line, 0, 0});
        fprintf(stderr, "[p2] dram_watch armed line=0x%llx\n", (unsigned long long)line);
      }
    }
    p2_args_parsed = true;
  }
  mm_t *mm = (mm_t *)(new mm_magic_t);
  mm->init(mem_size, word_size, line_size);
  if (!p2_loadmem_file.empty()) {
    fprintf(stderr, "[p2] loadmem %s @0x%lx (mem_size=0x%llx)\n", p2_loadmem_file.c_str(),
            p2_loadmem_addr, mem_size);
    mm->load_mem(p2_loadmem_addr, p2_loadmem_file.c_str());
  }
  return mm;
}

extern "C" void memory_tick(void *channel, unsigned char reset,
                            unsigned char ar_valid, unsigned char *ar_ready, int ar_addr,
                            int ar_id, int ar_size, int ar_len,
                            unsigned char aw_valid, unsigned char *aw_ready, int aw_addr,
                            int aw_id, int aw_size, int aw_len,
                            unsigned char w_valid, unsigned char *w_ready, int w_strb,
                            long long w_data, unsigned char w_last,
                            unsigned char *r_valid, unsigned char r_ready, int *r_id,
                            int *r_resp, long long *r_data, unsigned char *r_last,
                            unsigned char *b_valid, unsigned char b_ready, int *b_id,
                            int *b_resp) {
  mm_t *mm = (mm_t *)channel;
  // handshakes the model may see this cycle: only against the ready / valid actually presented to the DUT
  const bool jit = p2_jit_pm && !reset;
  const unsigned char m_ar_valid = jit ? (ar_valid && p2_pr_ar) : ar_valid;
  const unsigned char m_aw_valid = jit ? (aw_valid && p2_pr_aw) : aw_valid;
  const unsigned char m_w_valid = jit ? (w_valid && p2_pr_w) : w_valid;
  const unsigned char m_r_ready = jit ? (r_ready && p2_pr_r) : r_ready;
  const unsigned char m_b_ready = jit ? (b_ready && p2_pr_b) : b_ready;
  const bool r_held = jit && p2_pr_r && !r_ready, b_held = jit && p2_pr_b && !b_ready;
  if (!p2_watches.empty() && !reset) {
    if (m_ar_valid && mm->ar_ready()) p2_watch_event((uint32_t)ar_addr, false);
    if (m_aw_valid && mm->aw_ready()) p2_watch_event((uint32_t)aw_addr, true);
  }
  if (!p2_faults.empty() && !reset) {
    // handshakes of this cycle (the ready/valid outputs the model presented in the previous tick)
    if (mm->r_valid() && m_r_ready && mm->r_last() && !p2_rq.empty()) p2_rq.pop_front();
    if (mm->b_valid() && m_b_ready && !p2_wq.empty() && p2_wq.front().done) p2_wq.pop_front();
    if (m_ar_valid && mm->ar_ready()) p2_rq.push_back({(uint64_t)(uint32_t)ar_addr, p2_fault_resp((uint32_t)ar_addr, "get")});
    if (m_aw_valid && mm->aw_ready()) p2_wq.push_back({(uint64_t)(uint32_t)aw_addr, 0, false, 0});
    if (m_w_valid && mm->w_ready()) {
      for (auto &t : p2_wq) {
        if (t.done) continue;
        t.strb_or |= (unsigned)w_strb;
        if (w_last) { t.done = true; t.resp = p2_fault_resp(t.addr, t.strb_or ? "put" : "probe"); }
        break;
      }
    }
  }
  mm->tick(reset, m_ar_valid, ar_addr, ar_id, ar_size, ar_len, m_aw_valid, aw_addr, aw_id,
           aw_size, aw_len, m_w_valid, w_strb, &w_data, w_last, m_r_ready, m_b_ready);
  p2_pr_ar = mm->ar_ready();
  p2_pr_aw = mm->aw_ready();
  p2_pr_w = mm->w_ready();
  p2_pr_r = mm->r_valid();
  p2_pr_b = mm->b_valid();
  if (jit) {
    if (p2_pr_ar && p2_jit_roll()) { p2_pr_ar = 0; p2_jit_stalls[0]++; }
    if (p2_pr_aw && p2_jit_roll()) { p2_pr_aw = 0; p2_jit_stalls[1]++; }
    if (p2_pr_w && p2_jit_roll()) { p2_pr_w = 0; p2_jit_stalls[2]++; }
    if (p2_pr_r && !r_held && p2_jit_roll()) { p2_pr_r = 0; p2_jit_stalls[3]++; }
    if (p2_pr_b && !b_held && p2_jit_roll()) { p2_pr_b = 0; p2_jit_stalls[4]++; }
  }
  *ar_ready = p2_pr_ar;
  *aw_ready = p2_pr_aw;
  *w_ready = p2_pr_w;
  *r_valid = p2_pr_r;
  *r_id = mm->r_id();
  *r_resp = mm->r_resp();
  if (!p2_faults.empty() && mm->r_valid() && !p2_rq.empty() && p2_rq.front().resp) *r_resp = p2_rq.front().resp;
  *r_data = *((long *)mm->r_data());
  *r_last = mm->r_last();
  *b_valid = p2_pr_b;
  *b_id = mm->b_id();
  *b_resp = mm->b_resp();
  if (!p2_faults.empty() && mm->b_valid() && !p2_wq.empty() && p2_wq.front().done && p2_wq.front().resp)
    *b_resp = p2_wq.front().resp;
}
