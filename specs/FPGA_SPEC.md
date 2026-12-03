# FPGA_SPEC.md — Alveo U50 Synthesis, Placement, Timing and Hardware Demonstration

**Scope:** A proposed FPGA-based RISC-V/RVV realization of CacheFlex. **Authority:** project-specific extension; the CacheFlex paper reports gem5 Arm SVE simulation and 12nm ASIC physical measurements, **not a validated FPGA image**.

## 1. Hardware/platform prerequisite

The target card is AMD Alveo U50 production (actual U50 vs U50LV SKU must be read from the physical card). The designated processor source is Tenstorrent Ocelot under `3rdparty/chipyard/generators/boom` (with parent submodules `3rdparty/chipyard` and `3rdparty/riscv-ocelot`). This is a **source and board-family selection**, not a completed hardware demonstration. Before declaring a card usable, identify the exact U50/U50LV SKU, Vivado part, HBM2 configuration, shell/PCIe/XRT image, clock/reset, maintenance/debug cable, board XDC and synthesis/place-and-route versions. Identify the CPU RTL repository and commit, supported ISA/privilege/MMU modes, actual vector-unit implementation and cache hierarchy. The U50 family is selected, but resource, timing and on-card results remain `NOT_RUN` until evidence exists from the exact part and installed platform. The feasibility report can still be completed with explicit unknowns and a parameterized design.

## 2. Configurations that shall be independently attempted

| ID | Vector register width | Full vector transfer | FP16 lanes at LMUL=1 | L2 slots per transfer |
|---|---:|---:|---:|---:|
| FPGA-512 | 512 bits | 64 bytes | 32 | 1 |
| FPGA-1024 | 1024 bits | 128 bytes | 64 | 2 |
| FPGA-2048 | 2048 bits | 256 bytes | 128 | 4 |

First verify unmodified Ocelot at its existing `WithVector` VLEN=256 baseline, then compile, elaborate, simulate and (when FPGA device exists) synthesize **new Ocelot/Chipyard configurations** at each target bit width separately. If the core serializes 2048-bit data over a smaller interface, report physical beat width and count; do not describe this as a 2048-bit-per-cycle memory interface. Do not silently replace failed 2048-bit hardware with four separate 512-bit processor executions and call it VLEN=2048.

## 3. RTL contracts

**Source mapping:** inspect Ocelot’s Chisel `setvLen`, memory width `setvMemDataBits`, VPU SystemVerilog register files/data lanes, BOOM ROB/PNR/detached vector LSU, and Chipyard TileLink/cache topology. Existing Bobcat `WithVector(coreWidth)` sets `setvLen=256` and does not establish any requested width. A verified private-L2 topology and precise vector fault semantics are blockers to a full CacheFlex implementation. Implement changes in approved parent-project patch/config overlays or explicit pinned forks; do not silently alter untracked third-party checkout contents.

- Parameterize vector register storage, data-lane count, mask/tail logic, read/writeback and vector FP16 FMA for all supported VLEN values. Any unsupported FP16 operations must be declared; a FP32-only implementation does not satisfy this spec.
- Preserve a conventional 64-byte-line private L2; CacheFlex converts selected existing L2 ways to a directly addressed thread-private SPM at runtime. For a **512 KiB, 8-way** paper-like L2, there are 1024 sets, 64 KiB storage per way and 8192 total 64-byte slots. The FPGA RAM mapping can differ physically, but architectural slot capacity and coherence behavior must remain consistent with the selected model.
- Maintain a normal coherent-cache path for unconverted ways. Provide lazy dirty eviction and clean invalidation on first slot conversion, X-state/owner checks, drain/spill/discard on release and capacity/bounds checks.
- Implement the SPM LSU/LSQ and coordinated dual-domain bridge ordering defined in `MICROARCH_SPEC.md`, with speculative squash and commit-gated architectural effects **if claiming paper-mechanism equivalence**. An in-order demonstration may implement a smaller ordered subset but must be labeled `FUNCTIONAL_SUBSET`.
- Include at least the paper's dedicated bank-arbitrated SPM read path when testing the reference-design mechanism. An optional shared-L2-bandwidth variant must be separately labeled, since Figure 8 distinguishes these.
- Define a stable clock crossing, bus protocol, request IDs, byte enables, backpressure, SRAM read latency and atomicity contract. No drops or duplicates under stalls or multi-slot accesses.
- Expose architectural capability (`VLEN`, SPM availability/size, ISA version), SPM read/write/copy/writeback counters, queue stalls, L1/L2 traffic, and cycle counters accessible through the approved debug/API path.

## 4. Implementation evidence

For **each** VLEN and both baseline/CacheFlex variants, capture: synthesis elaboration log, warning inventory, LUT/FF count, BRAM/URAM use or vendor-specific RAM resource, DSP use, estimated and post-route Fmax, timing slack, SRAM banking, clock tree/congestion reports, bitstream build logs when available, external-memory bandwidth and exact logic/bitstream SHA. Report memory interface width and serialized beats per transfer. The design must have no unconstrained paths relevant to the measured datapath; any timing exceptions must be documented and justified.

No fixed universal resource percentage, Fmax or power budget is supplied by the paper. Project-defined device limits must be recorded before a pass/fail verdict. **A successfully synthesized netlist is not a functional FPGA test** and **a simulator's 2.5 GHz core clock is not an FPGA clock target**.

## 5. On-board directed tests

| ID | Required action | Evidence and success criterion |
|---|---|---|
| HW-01 | Boot/execute scalar bare-metal smoke test | PCIe/XRT host control trace or independently verified JTAG/maintenance output plus output oracle |
| HW-02 | Read VLEN capability at all three built configurations | Actual `vlenb`=64/128/256 respectively, with matching binary/device configuration |
| HW-03 | Masked/tail/strip-mined FP16 arithmetic | Full output comparison to independent reference |
| HW-04 | Full-width vector register round-trip and live-vector context save | All bytes preserved at each VLEN |
| HW-05 | Allocate SPM, copy into SPM, read/modify/write, bridge back | Correct bytes, SPM counters nonzero, normal memory coherent |
| HW-06 | SPM slots spanning L2 banks and 1/2/4 lines | No truncation, reorder, stale data, double transaction |
| HW-07 | Normal-cache and SPM concurrent streams | Correct output and no cache corruption |
| HW-08 | Backpressure and high-contention stress | Repeatable correct completion; no loss or deadlock |
| HW-09 | Runtime/OS context switch between distinct SPM owners | No data leak; restores correctly, **only when OS port exists** |
| HW-10 | GEMM W1–W7 baseline and SPM at each realizable VLEN | Baseline/SPM numerics pass; separately report runtime/throughput |
| HW-11 | Fused attention with SPM staging | Independent attention correctness; perf only where platform permits |
| HW-12 | Repeat at cold/warm cache, measured operating frequency | Stable results with cache-state and frequency metadata |

A test is `PASS` only if it actually executes on the FPGA board; running it in Verilator, QEMU, or gem5 must use `rtl_sim`, `isa_emulator`, or `paper_gem5` labels instead. To claim all-three-width **FPGA readiness**, HW-02 through HW-06 and the numerical primitive tests must pass on three distinct configurations; for any impossible width, explicitly report `UNSUPPORTED` and the limiting FPGA resources.

## 6. Performance, power and cross-platform comparison

For each matched baseline/CacheFlex pair, hold the FPGA device, nominal operating point, problem shape, numerical precision, working-set initialization and measurement method fixed. Report clock cycles, wall time, observed frequency, GFLOPS, cache/SPM traffic, performance per watt if measured, and repeatability. FPGA performance shall be compared to the FPGA **baseline**, not to the paper's gem5 Arm GFLOPS as if they shared IPC/clock/FU constraints. If power is measured, describe measurement circuitry, sampling, idle subtraction, board-vs-chip allocation and uncertainty. The paper's 12nm area overhead **2.02% relative to L2** and memory-energy improvements cannot be copied as FPGA measurements.

## 7. FPGA-specific completion categories

`FPGA_ELABORATION_PASS`: all hardware blocks elaborate for a width; `FPGA_SYNTHESIS_PASS`: synthesis completes and fits constrained device at a documented clock; `FPGA_TIMING_PASS`: placed-and-routed design closes approved timing; `FPGA_FUNCTIONAL_PASS`: the required on-board checks actually execute and pass; `SPM_OS_PASS`: protected multi-thread context support verified; `PAPER_MECHANISM_EQUIVALENT`: every mandatory dual-LSQ/bridge/OS design invariant is implemented and verified. These statuses may be achieved separately and should never be collapsed into one Boolean.

## 7A. Mandatory U50 Linux demonstration

`FPGA-LNX-01` Produce a U50-compatible SoC bitstream and host load path that boots the **RISC-V guest Linux kernel on Ocelot**, rather than confusing the PCIe host Linux/XRT environment for the guest. Capture board identity, shell, bitstream, firmware, kernel/DTB/initramfs hashes, full kernel and userspace output, and boot recovery evidence.

`FPGA-LNX-02` Require separate on-card milestones: normal-L2 Linux to PID 1; Linux with CF RTL disabled; Linux with CF enabled and a protected user-space SPM kernel; and a fully preemptive two-task CacheFlex stress demonstration. Report width-specific placement/board blockers honestly at VLEN 512/1024/2048; no timing or boot result is implied at an untested width.

## 8. U50-specific implementation contract

**Target device:** U50 production `A-U50-P00G-PQ-G`, Vivado part `XCU50-FSVH2104-2-E` unless actual card is LV (`A-U50-P00G-LV-G`, `XCU50-FSVH2104-2LV-E`). Physical U50 is XCU50 with two SLRs; SLR0 includes the HBM controller. Full device has 872K LUTs, 1,743K registers, 5,952 DSP slices, 1,344 RAMB36 equivalents (47.3 Mb) and 640 URAM blocks (180 Mb). **These are chip totals, not free kernel fabric**. If a Vitis shell is used, the exact installed platform determines dynamic-region capacity and legal AXI ports. See `U50_PLATFORM_SPEC.md`.

**U50 top-level boundary:** generated Chipyard/Ocelot CPU and CacheFlex L2/LSQs reside inside an explicitly synthesizable RTL top, with a controlled clock/reset, host register bank, non-blocking HBM memory bridge, optional local instruction/data SRAM, and PCIe host access through either an XRT-compatible shell or a custom well-validated PCIe endpoint. Standard Chipyard FireSim harnesses do not provide the U50 PCIe/HBM board design automatically.

**Board gates:** `ALV-001` proper `HBM_CATTRIP_LS` drive and constraint; `ALV-002` 75 W power and thermal protections with passive board airflow; `ALV-003` legal shell part/SKU, XRT, board file and memory platform; `ALV-004` HBM calibration and 32-pseudo-channel interface mapping verified; `ALV-005` resource utilization by SLR with clock-domain timing closed; `ALV-006` host upload/run/collect/soft-reset; `ALV-007` actual HBM roundtrip and DMA-cache visibility; `ALV-008` runtime and observability for the three VLEN bitstreams or a documented resource blocker; `ALV-009` safe programming/recovery preserving the golden flash region.

**Power and clock measurements:** use only the *observed* FPGA clock. The standard AMD U50 Gen3x16 XDMA base_5 platform advertises a **300 MHz default accelerator clock**, which is not proof that an instantiated Ocelot core can run at 300 MHz. Do not use gem5's 2.5 GHz as an FPGA target. Record WNS, TNS, clocks, power estimation assumptions, thermals, clock-throttle events, and real wall time. No paper-equivalent energy or ASIC area claim is possible solely from U50 LUT/DSP/power telemetry.

**Reproducible build:** capture the exact `.xclbin`/`.bit` binary SHA, source/submodule SHAs, XDC, RTL top module, Vivado/Vitis versions, chosen platform and XRT versions, IP catalog/version hashes, synthesis scripts, timing/CDC warnings, Ocelot parameters and config. On-board performance evidence requires a CPU run under the deployed image plus matching host logs and result memory readback. See `BUILD_REPRO_SPEC.md` and `U50_TEST_SPEC.md`.

## Cross-stack board readiness dependencies

Physical acceptance also requires `FIRMWARE_SPEC.md` (guest boot and traps), `HOST_SOFTWARE_SPEC.md` (XRT/PCIe loading and DMA handoff), `SIMULATION_SPEC.md` (pre-board RTL and interface evidence), `HARDWARE_SPEC.md` (synthesizable core/memory), `INTERFACE_CONTRACTS_SPEC.md` (matching register map/ABI) and `INTEGRATION_TEST_SPEC.md` (end-to-end test acceptance).
