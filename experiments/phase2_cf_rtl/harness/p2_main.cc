// Phase-2 CacheFlex harness: Verilator main loop (the Phase-1 main + CacheFlex counter dump).
//
//   +cf_counters=<file>                 write every CfUnit/SpmEngine cnt_* register (JSON) at the end
//   +cf_bus_fault=...                   DRAM bus-fault injection (p2_dram.cc)
//   +cf_dram_watch=... +cf_dram_jitter=...  DRAM line watch / randomized AXI backpressure (p2_dram.cc)
//
// Plusargs (all optional unless noted):
//   +loadmem=<hex> +loadmem_addr=<hex>  preload DRAM (consumed by p1_dram.cc)
//   +tohost=<hex> +fromhost=<hex>       HTIF mailbox addresses (required)
//   +max-cycles=<n>                     cycle budget; exhausting it = TIMEOUT
//   +dump=<hexaddr>:<bytes>:<file>      coherent memory dump after exit (repeatable)
//   +progress=<hexaddr>                 progress word (hang triage, watchdog)
//   +stall=<n>                          HANG if progress word frozen > n cycles
//   +poll=<n>                           tohost poll interval in cycles
//   +p1-seed=<n>                        Verilator random-reset seed
//   +verbose                            enable Chisel printfs
//   +p1-assert-fatal                    stop at the first RTL assertion failure
//                                       (default: count, attribute, continue)
//
// Exit status: 0 = program exited with code 0; 1..N = program exit code;
// 124 = cycle budget exhausted (TIMEOUT) or progress watchdog (HANG);
// 125 = harness error / unexpected $finish.
#include <verilated.h>
#include <string>
#include <cstring>
#include <cstdlib>
#include <ctime>
#include "p1_harness.h"

void p2_dump_counters(int argc, char **argv);
extern "C" void p2_dram_report();

bool p1_verbose = false;
bool p1_done_reset = false;
uint64_t p1_cycle = 0;
bool p1_finished = false;
int p1_exit_code = -1;
bool p1_exit_seen = false;
bool p1_hang = false;

static uint64_t p1_time = 0;
double sc_time_stamp() { return (double)p1_time; }

static bool get_plusarg(int argc, char **argv, const char *name, std::string &out) {
  size_t n = strlen(name);
  for (int i = 1; i < argc; i++) {
    if (strncmp(argv[i], name, n) == 0 && argv[i][n] == '=') {
      out = std::string(argv[i] + n + 1);
      return true;
    }
  }
  return false;
}

int main(int argc, char **argv) {
  uint64_t max_cycles = 50000000ULL;
  uint32_t seed = 1;
  std::string v;
  if (get_plusarg(argc, argv, "+max-cycles", v)) max_cycles = strtoull(v.c_str(), NULL, 0);
  if (get_plusarg(argc, argv, "+p1-seed", v)) seed = (uint32_t)strtoul(v.c_str(), NULL, 0);
  for (int i = 1; i < argc; i++)
    if (strcmp(argv[i], "+verbose") == 0) p1_verbose = true;

  Verilated::randReset(2);
  Verilated::randSeed(seed);
  // RTL assertion failures are evidence, not harness errors: by default they
  // are counted, attributed to the current progress word, and the run goes
  // on (+p1-assert-fatal restores Verilator's stop-on-first-error).
  bool assert_fatal = false;
  for (int i = 1; i < argc; i++)
    if (strcmp(argv[i], "+p1-assert-fatal") == 0) assert_fatal = true;
  if (!assert_fatal) Verilated::threadContextp()->errorLimit(1000000);
  Verilated::commandArgs(argc, argv);
  // the model is built with --threads 1; the default context starts one idle thread per host CPU
  Verilated::threadContextp()->threads(1);
  TEST_HARNESS *top = new TEST_HARNESS;

  struct timespec t0, t1;
  clock_gettime(CLOCK_MONOTONIC, &t0);

  auto half = [&](int clk) {
    top->clock = clk;
    top->eval();
    p1_time++;
  };

  top->reset = 1;
  for (int i = 0; i < 40; i++) { half(0); half(1); }
  top->reset = 0;
  p1_done_reset = true;

  bool timed_out = false, assert_storm = false;
  uint64_t grace_end = 0;
  int rtl_errors = 0;
  while (!p1_finished && !Verilated::gotFinish()) {
    half(0);
    half(1);
    p1_cycle++;
    int ec = Verilated::threadContextp()->errorCount();
    if (ec != rtl_errors) {
      rtl_errors = ec;
      if (ec <= 8) fprintf(stderr, "[p1] RTL_ASSERT count=%d cycle=%lu\n", ec, p1_cycle);
      p1_host_note_assert(ec);
      // A per-cycle assertion (e.g. BOOM's "Pipeline has hung" idle-cycle
      // watchdog, core.scala:1479) means the core is wedged: silence the
      // assertions and salvage the completed records with a coherent dump.
      if (ec >= 200 && !assert_storm) {
        fprintf(stderr, "[p1] RTL assertion storm at cycle %lu; assertions off, dumping\n", p1_cycle);
        assert_storm = true;
        Verilated::threadContextp()->assertOn(false);
        p1_host_hang_dump();
      }
    }
    if (top->io_success) {
      // Not driven by the Phase-1 host (SimSerial exit is always 0); report.
      fprintf(stderr, "[p1] TestHarness io_success asserted at cycle %lu\n", p1_cycle);
      break;
    }
    if (!timed_out && p1_cycle >= max_cycles) {
      timed_out = true;
      grace_end = p1_cycle + 200000;
      fprintf(stderr, "[p1] cycle budget %lu exhausted; probing progress word\n", max_cycles);
      p1_host_on_timeout();
    }
    if (timed_out && p1_cycle >= grace_end) break;
  }
  clock_gettime(CLOCK_MONOTONIC, &t1);
  double secs = (t1.tv_sec - t0.tv_sec) + 1e-9 * (t1.tv_nsec - t0.tv_nsec);

  int rc;
  const char *verdict;
  if (assert_storm && !p1_exit_seen) {
    verdict = "RTL_ASSERT_STORM"; rc = 125;
  } else if (p1_hang && !p1_exit_seen) {
    verdict = "HANG"; rc = 124;
  } else if (Verilated::gotFinish() && !p1_exit_seen) {
    verdict = "RTL_FINISH"; rc = 125;
  } else if (timed_out && !p1_exit_seen) {
    verdict = "TIMEOUT"; rc = 124;
  } else if (p1_exit_seen && p1_exit_code == 0) {
    verdict = "PASS"; rc = 0;
  } else if (p1_exit_seen) {
    verdict = "FAIL"; rc = p1_exit_code > 0 && p1_exit_code < 124 ? p1_exit_code : 123;
  } else {
    verdict = "HARNESS_ERROR"; rc = 125;
  }
  fprintf(stderr,
          "[p1] RESULT verdict=%s exit_code=%d cycles=%lu wall_s=%.2f khz=%.3f rtl_errors=%d\n",
          verdict, p1_exit_code, p1_cycle, secs, secs > 0 ? p1_cycle / secs / 1e3 : 0.0,
          rtl_errors);
  p1_host_report(stderr);
  p2_dram_report();
  p2_dump_counters(argc, argv);
  top->final();
  delete top;
  return rc;
}
