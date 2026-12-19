// Phase-1 BL qualification harness: shared declarations.
//
// The pinned Chipyard simulator main (emulator.cc) and its SimSerial/SimDTM
// models link against riscv-fesvr, which is not installed on this host. This
// harness replaces them with a self-contained Verilator main and a minimal
// TSI (serial-adapter) host that:
//   * relies on +loadmem preloading of the SimDRAM backing store,
//   * polls `tohost` through the coherent TSI->TileLink path (so dirty L1/L2
//     lines are observed correctly), implements console output and exit,
//   * dumps result buffers through the same coherent path for the oracle.
#ifndef P1_HARNESS_H
#define P1_HARNESS_H

#include <stdint.h>
#include <stdio.h>

// Referenced from Verilog via PRINTF_COND / STOP_COND ($c macros).
extern bool p1_verbose;
extern bool p1_done_reset;

// Simulation state shared between main and the TSI host.
extern uint64_t p1_cycle;
extern bool p1_finished;       // host requests end of simulation
extern int p1_exit_code;       // program exit code (tohost >> 1)
extern bool p1_exit_seen;      // a tohost exit command was observed
extern bool p1_hang;           // progress-word stall watchdog fired

// Called by main when the cycle budget is exhausted: the host tries to read
// the progress word / dump buffers within a bounded number of extra cycles.
void p1_host_on_timeout();
void p1_host_report(FILE *f);
void p1_host_note_assert(int count);
void p1_host_hang_dump();

#endif
