# U50_TEST_SPEC.md — Board Bring-up, RVV, CacheFlex and Workload Acceptance

**Status:** mandatory proposed test cases and success criteria, all `NOT_RUN` until executed. **Target:** Tenstorrent Ocelot within Tenstorrent Chipyard, on the AMD Alveo U50 production card. This specification defines tests, evidence and classification; it does not prescribe agent organization. It supplements `VERIFICATION_SPEC.md` (ISA/RTL) and `PAPER_REPRO_SPEC.md` (original Arm gem5).

## 1. Required result classifications

All test outcomes must include `PASS`, `FAIL`, `BLOCKED`, `UNSUPPORTED` or `NOT_RUN`, and `environment` in `{paper_gem5, isa_model, rtl_sim, fpga_hardware_emulation, fpga_synthesis, fpga_placed_routed, u50_board}`. A running Vivado simulation is not `u50_board`; a correct AXI host/XRT shell without a executing processor is not `U50_CACHEFLEX_PASS`. Results must include one run id and normalized source/bitstream ID per test, along with a command, timeout, logs, hash of expected data, observed data and first error. Fatal error/timeout is `FAIL`, not a missing numeric row.

## 2. Board/platform preflight (do not skip)

| Test ID | Stimulus | Required PASS evidence |
|---|---|---|
| U50-B01 | Record actual card SKU, serial and device IDs | U50 or U50LV positively identified; Vivado part/SKU/shell matched |
| U50-B02 | Install/configure matching Vivado board file/XDC and platform | Parsed part, clocks, constraints and supported version shown in logs |
| U50-B03 | Inspect HBM CATTRIP and clock/reset pin connections | `HBM_CATTRIP_LS` correct for use/non-use of HBM; constraint checks and waveform/netlist evidence |
| U50-B04 | Establish passive-cooling airflow, power, and telemetry | Idle sensors valid; no thermal or power trips; monitoring enabled |
| U50-B05 | PCIe enumeration, XRT status or custom host endpoint | Link/device/shell visible; host communicates; no driver fault |
| U50-B06 | Volatile load of a known-good reference image | Program path succeeds; no persistent golden QSPI region modified |
| U50-B07 | HBM IP calibration and 4KiB/AXI stress | Legal memory read/write/roundtrip and no AXI violations |
| U50-B08 | Reset/cold boot/recovery path | Core/hardware is recovered by host without card bricking or stale success status |

**Gate:** U50-B01–B08 must be `PASS` before reporting any subsequent result as a successful board demonstration. If the actual card is U50LV and only a U50 production shell is available, record `BLOCKED` rather than forcing a mismatched image.

## 3. Processor baseline and VLEN hardware gate

Before new widths: `U50-C00` run Ocelot/Chipyard's **existing 256-bit vector** RTL configuration; pass existing RVV tests and archive logs. This is an upstream diagnostic baseline, **not** a 512-bit paper reproduction. `U50-C01` generate FPGA-compatible scalar CPU and SoC RTL; static timing, I/O, HBM bridge and host ABI pass. `U50-C02` load and run a scalar RISC-V binary through PCIe; complete with independently checked output. `U50-C03` perform cacheable HBM load/store and host-to-CPU-to-host data exchange with correct flush/invalidate. `U50-C04` verify trap/interrupt/privilege behavior and fault receipts without loss of forward progress.

Each of the next tests is independently required at **each** target architectural VLEN:

| Test | 512-bit | 1024-bit | 2048-bit | PASS evidence |
|---|---:|---:|---:|---|
| `U50-V01` independent Chisel/RTL elaboration | Required | Required | Required | generated netlist, VLEN parameter and no width errors |
| `U50-V02` `vlenb` runtime readback | 64 B | 128 B | 256 B | actual guest value matches built hardware and host status |
| `U50-V03` full register roundtrip | 64 B | 128 B | 256 B | every byte matches independent oracle |
| `U50-V04` FP16 vector arithmetic/FMA | 32 elements | 64 elements | 128 elements | per-element results meet approved precision and exception semantics |
| `U50-V05` mask/tail/LMUL/SEW/stripmine | Required | Required | Required | odd lengths, inactive element preservation and no memory corruption |
| `U50-V06` vector load/store backpressure | Required | Required | Required | no lost/duplicate reads, writes, exceptions or beat truncation |
| `U50-V07` successful FPGA synthesis | Required | Required | Required | distinct per-width area/netlist; no unsynthesizable sources |
| `U50-V08` successful FPGA place-and-route | Required | Required | Required | WNS>=0, TNS>=0 for stated clock, legal resources per SLR, no relevant unconstrained paths |
| `U50-V09` real on-card execution | Required | Required | Required | bitstream+run receipt and tests V02–V06 executed on U50 |

A narrower vector interface may serialize an architectural vector into many AXI/TileLink beats, **but the guest `vlenb` and all architecturally accessible register state must still match the specified 64/128/256 bytes**. Do not run four independent 512-bit test invocations and claim VLEN 2048. If an FPGA width cannot meet timing/fit, preserve the design and failing reports; do not rescope the target silently.

## 4. CacheFlex SPM, ordering and OS tests

Perform equivalent directed tests in RTL simulation first, then on-card for every feasible width:

| Test ID | Stimulus | Required PASS evidence |
|---|---|---|
| `U50-S01` | Privileged allocation/deallocation of selected L2 ways | exact mode bitmap/way capacity and zero unauthorized access |
| `U50-S02` | 64B slot conversion of clean line | correct old-cache invalidation, X/SPM initialization, no alias |
| `U50-S03` | 64B slot conversion of dirty line | dirty victim written back once before repurpose; no lost data |
| `U50-S04` | `spm_st` then `spm_ld` over VLEN | exact 64/128/256-byte readback; correct 1/2/4-slot coverage |
| `U50-S05` | `spm_cp` regular memory into SPM | correct coherent source (including dirty L1/L2), nonzero counters |
| `U50-S06` | `spm_wb` SPM into regular memory | coherent destination visible to guest and after handoff to host |
| `U50-S07` | Concurrent normal cache and SPM accesses | normal non-SPM ways remain correct, no starvation/deadlock |
| `U50-S08` | Branch squash with pending SPM and bridge ops | squashed instructions have no architecturally visible side effects |
| `U50-S09` | Faulting bridge regular operand and SPM bounds | precise trap and no partial visible destination writes |
| `U50-S10` | RAW/WAR/WAW with mixed SPM/coherent accesses | passes all O-01..O-12 hazards in `VERIFICATION_SPEC.md` |
| `U50-S11` | Backpressure/credit exhaustion/long-latency HBM | progress, in-order visibility and no dropped or duplicated results |
| `U50-S12` | Reallocate way to different owner | no stale SPM data can be read by successor owner |
| `U50-S13` | OS switch with in-flight bridge and retained state | accurate architectural restore/isolation **only if the OS path is implemented** |
| `U50-S14` | Reset/timeout while bridges outstanding | recoverable state, no false successful completion or unsafe ownership |
| `U50-S15` | Performance counters and SPM engagement | baseline SPM reads zero, CacheFlex SPM reads >0 for SPM workload, counters stable |

Critical ordering and exception properties are **mandatory for claiming paper-mechanism equivalence**, but can remain `NOT_IMPLEMENTED` for an explicitly labeled, ordered **functional subset**. Ocelot upstream documents absent precise vector exception support: do not mark S08/S09/S13 as passed without implementation and actual evidence.

## 4A. Mandatory Linux U50 test suite

`U50-LNX-01` On a physically identified U50, use the host loader to start a pinned OpenSBI/firmware + Linux Image/DTB/initramfs bundle on Ocelot with normal L2, and capture a complete kernel log through PID 1 plus a running userspace ELF.

`U50-LNX-02` Verify VM, user/supervisor faults, timers, console, scheduler, `fork/exec` and cold/warm restart under Linux.

`U50-LNX-03` Repeat Linux boot with CacheFlex hardware present and then enabled, confirming kernel driver/device/capability negotiation and privileged allocation checks.

`U50-LNX-04` Execute a guest Linux BL/CF GEMM/attention pair with equal inputs, numerical oracle and SPM hardware counters.

`U50-LNX-05` Force Linux timer preemption and process-exit during pending CacheFlex operations, checking full RVV+SPM state/ordering and no leaks. Run or report blockers independently for 512/1024/2048. These tests follow `LINUX_SPEC.md`, and no simulation counts as a board pass.

## 5. Required workload validation

`U50-W01` run scalar memory tests and vector FP16 elementwise kernels; `U50-W02` run **W1..W7** from `GEMM_WORKLOADS.csv` at each *tested* VLEN on both a conventional baseline and CacheFlex. Require an independent high-precision numerical reference for `C=A×B` and a detailed FP16 accumulation/tolerance policy recorded with the test. Baseline and CacheFlex must use identical mathematical input tensors and shapes; same accumulation order should be checked bitwise where possible, otherwise report exact per-element `atol`, `rtol`, ULP differences and max/mean error. The **original gem5 Figure 7 plotter's 1.5% checksum tolerance is not a sufficient numerical oracle for new FPGA arithmetic**.

`U50-W03` run a small odd-dimensional GEMM and tail/mask tests designed to detect buffer overrun, independently of the seven large shapes. `U50-W04` run FP16 FlashAttention-style K/V staging and an unfused reference attention kernel (512/2048, 1024 as a new extension). `U50-W05` when memory/performance permits, run the layer-component compositions from the paper's Figure 9 (`LLaMA-3.2-1B`, `BERT-Base`, prefill T=256/4096) using separately implemented RVV kernels. The paper's **layer composition** methodology must be distinguished from a live complete LLM runtime; do not claim full model inference if it is not executed. `U50-W06` vary L1D capacity/bandwidth and SPM bank port configuration *only if those FPGA configurations are independently realizable*; preserve a fixed baseline and report changed knobs.

A real hardware run must report per-case `VLEN`, numerical precision, actually issued vectors, CPU/core clock, achieved GFLOPS, full run cycles, transfer/staging overhead, SPM counters, L1/L2/HBM traffic, host copies and run seed. An actual throughput improvement over the conventional FPGA baseline is a **measured result**, not a required positive speedup at all shapes. Zero or negative speedups are valid observations if correctness and provenance pass.

## 6. Physical implementation and stress acceptance

`U50-P01`: independent Vivado synth/opt/place/route reports for each width and baseline/CacheFlex. `U50-P02`: timing summary with core/AXI/HBM/XRT clocks and CDC correctness (WNS/TNS must be nonnegative for approved constraints). `U50-P03`: per-SLR LUT/FF/BRAM/URAM/DSP resource report, and report shell/static-region consumption separately. `U50-P04`: no undriven CATTRIP, missing critical XDC, unknown clocks or unsafe IO. `U50-P05`: report estimated vs observed temperature and board power (separately from core/kernel estimate), throttling, thermal aborts and sampling method. `U50-P06`: warm/repeated runs with HBM stress, host interrupts and timeout recovery; no silent hangs. `U50-P07`: protect nonvolatile recovery/flash image; use volatile programming by default. All pass/fail thresholds are board- and tool-version specific and shall be committed in the experiment manifest before judging runs; use the 75 W card limit as a hard safety constraint.

**Do not** require a 300 MHz CPU clock just because a reference U50 Vitis platform advertises a 300 MHz accelerator clock. A correctly operating lower-clock implementation can PASS timing at its stated clock and be reported honestly.

## 7. Complete evidence per on-card test

At minimum: timestamp, test ID, environment `u50_board`, U50 SKU and part, shell and XRT version, host kernel/OS, Ocelot/Chipyard/direct/nested SHAs, patch hash, design/bitstream SHA, test binary SHA, ISA/ABI versions, `vlenb`, exact input seed/shape/tiling, source of independent numerical oracle, observed vs expected values, relevant cache/HBM/SPM counters, core clock cycles/frequency, host transfer time, device power/thermal status where measured, summary status, raw stdout/stderr/waveform/counters, and failure classification. Machine-readable receipts shall validate against `RESULT_SCHEMA.json`; no `PASS` is allowed with missing mandatory evidence.

## 8. Deliverable-completion categories

- `U50_BOARD_READY`: B01–B08 passed on the physical card.
- `U50_SCALAR_READY`: board gates plus C01–C04 passed on card.
- `U50_RVV_{512,1024,2048}_READY`: V01–V09 passed for each respective width.
- `U50_CF_FUNCTIONAL_{512,1024,2048}`: S01–S07, S11, S12 and S15 passed for respective width; includes exact numerical tests; stricter tests still pending can limit classification.
- `U50_CF_PAPER_MECHANISM_{512,1024,2048}`: **all** S01–S15 relevant to OoO, precise faults, owner/context, ordering have passed (OS tests require OS installed) and the private-L2 design conforms to paper mechanism.
- `U50_PAPER_FIGURES`: **never** use this status for RVV on-card; use `PAPER_ARM_GEM5_REPRO` only for the original 191-cell Arm artifact.

## 9. Dedicated L2 performance test extension

Independent memory-subsystem acceptance is governed by `L2_PERFORMANCE_SPEC.md` (`L2-T01`–`L2-T24`) and `L2_EXPERIMENT_MATRIX.csv`. These tests measure the conventional private-L2 baseline against CacheFlex's ordinary cache/SPM split, direct SPM paths and coherent bridge overhead at every target VLEN. A numerically correct W1–W7 result alone does **not** establish a better L2 latency or bandwidth. Record requested way counts and legal physical mappings, validate cache residency with real counters, run board measurements with actual clock and preserve blocked/unroutable cells.
