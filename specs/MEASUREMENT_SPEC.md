# MEASUREMENT_SPEC.md — FPGA Performance, Memory and Power Measurement

**Purpose:** define apples-to-apples CPU/CacheFlex performance measurements on the Alveo U50. Original paper GFLOPS and 12 nm memory-energy are a different measurement domain. This is a technical measurement and numerical-traceability specification; it includes no agent orchestration rules.

## 1. Controlled hardware experiment dimensions

Every paired FPGA measurement shall keep constant: board SKU/serial, shell/bitstream family and FPGA part, HBM allocation/channel policy, installed clocks, host/PCIe/XRT version, guest compiler and ISA profile, input tensor values/layout, precision and validated mathematical output, CPU core/vector configuration other than the measured knob, warmup/cold-cache policy and time-window definition. A changed VLEN, SPM read port count, FP16 operator mix, cache capacity, tiling or compiler backend is an **explicit experimental factor**. Baseline (BL) and CacheFlex (CF) must use the same problem dimensions but can use independently tuned tilings **when the tuning search and fairness policy are declared**.

Report separately `(a)` kernel-only compute ROI on the guest CPU, `(b)` guest-side pack/staging/unpack time, `(c)` host upload/download/copy time, and `(d)` total host-visible latency. Include first-run/device initialization separately; never hide transfer cost inside one variant or selectively subtract it from the other.

## 2. Core throughput and timing definitions

For FP16 GEMM `C[M,N] = A[M,K] × B[K,N]`, the conventional useful arithmetic count is **`FLOPs = 2*M*N*K`**. Use a consistent convention for fused multiply-add, excluded verification/packing work and operations not actually done. Define **`guest_kernel_s = cycles_in_ROI / measured_core_clock_Hz`** and **`GFLOPS = FLOPs / guest_kernel_s / 1e9`**. Confirm the cycle counter increments at the clock frequency reported and that unrelated host delays or reset periods are excluded. Capture simulator ROI definitions separately from on-card ROI so a simulated 2.5 GHz cycle model is never labeled as an FPGA 2.5 GHz run.

FPGA speedup of CF over BL for the same mathematical workload is **`speedup = BL_runtime / CF_runtime`**. For energy: **`ratio = CF_energy / BL_energy`**, **`reduction_pct = 100*(1-ratio)`**. The seven-shape geometric mean is **`exp(mean(log(speedup_i)))`**; record raw values and failure exclusions. Do not assume 100% utilization at 2048 bits, or reuse the Arm gem5 peak rates (320/640/1280 GFLOPS) as hardware peak. Hardware peak must be computed from proven FPGA FP16 lane count, instruction issue rate, clock and FMA pipeline throughput, with explicit lane/microcycle assumptions.

## 3. HBM, cache and SPM telemetry

Measure normal-cache hit/miss/eviction/dirty-writeback counts; SPM reads/writes, conversions, `spm_cp`, `spm_wb`, queue stalls, bank conflicts, bridge completions; host HBM uploads/downloads; guest HBM read/write AXI bytes and channel occupancy; core cycles/stalls and actual vector instructions issued. Compute effective **`HBM_GBps = HBM_bytes / active_duration_s / 1e9`** (label decimal GB/s). Any paper-based capacity/bandwidth curve uses its original simulation settings only; U50 HBM nominal 201 GB/s / measured peak 316 GB/s are vendor specifications, not achieved-workload rates.

## 4. Electrical and thermal measurement

U50 power is limited by card electronics and power rails. If sensor-based power is used, capture sensor name/location, update cadence, precision, clock gating, idle baseline, and board thermals. `E_total_J = integral(P_board(t), t)` is measured **board energy**, which includes HBM, shell, PCIe and background activity; `E_dynamic_incremental_J = integral(P_board(t)-P_idle_baseline(t),t)` may be reported only if idle conditions and integration window are consistent. Do not claim board energy is the CacheFlex paper's **memory-subsystem** dynamic+idle estimated energy. Distinguish design power estimation (Vivado) from measured power and log source. Maintain server airflow; stop high-load experiments on unsafe thermal behavior or card reset events.

## 5. Repeatability, confidence and comparison

Proposed initial hardware reporting method: run at least three non-recorded warmups followed by **five valid repetitions** per condition; preserve all raw repetitions. Report median, min/max, sample standard deviation and device temperature/frequency range; use more samples if observed variance is material. Warm/cold comparisons require separate labels and documented cache-clearing. Interleave BL/CF run order or explicitly control thermal drift and data reuse, rather than systematically running a warm CF after a cold BL. If any trial fails numerical verification, do not compute a speedup from it; retain its failed raw logs.

## 6. Synthesis and memory area comparisons

Report LUT/FF/DSP/BRAM/URAM usage by SLR and in aggregate, baseline vs CacheFlex at the **same** VLEN/part/shell. Derive FPGA area overhead as per-resource percentage delta, not as a single ASIC area metric. Track timing closure and critical paths separately. The paper's post-layout **2.02% added area relative to L2** comes from 12 nm ASIC implementation; it cannot be inferred from U50 LUTs or copied into an FPGA report. If a private L2 was added rather than repurposing an existing one, disclose its added SRAM area and classify that datapath separately.

## 7. Acceptance

`MET-01` exact clocks and ROI; `MET-02` workload and numeric oracle; `MET-03` BL/CF paired configuration; `MET-04` consistent HBM and warmup state; `MET-05` measured/estimated power clearly labeled; `MET-06` raw per-run stats available; `MET-07` no cross-architecture mislabeling; `MET-08` arithmetic and plots reproducible from data files with run-to-cell provenance. A negative hardware performance improvement does not fail functionality; a missing or mismatched numerical check fails the validity of the measurement. Additional results at VLEN=1024 for originally omitted paper experiments are **project extensions**, not recovered paper measurements.

## 7A. Additional Linux-native performance comparison

`MEAS-LNX-01` At every qualified VLEN and physically instantiated BL/CF U50 pair, measure ordinary L2 latency/bandwidth, SPM operation latency, W1–W7 GEMM and attention from a **Linux guest userspace process**, using the same inputs, cache/clock/memory profile and independent correctness oracle. Linux results must be categorized separately from bare-metal and gem5.

`MEAS-LNX-02` Report kernel/driver ioctl time, allocation/way-conversion, copy-in/copy-out, context-switch/spill/fill, scheduler interference, total guest process wall time and host PCIe-transfer overhead separately from CPU kernel cycles. Provide several repeat samples; neither scalar-only Linux nor an unpreemptive trusted test is allowed to claim full Linux CacheFlex performance.

## 8. Dedicated conventional L2 vs CacheFlex microbenchmarks

A separate memory-subsystem experiment is mandatory: `L2_PERFORMANCE_SPEC.md` defines dependent-load L2 hit/miss latency, ordinary cache bandwidth and eviction, CacheFlex direct SPM bandwidth, `spm_cp`/`spm_wb` coherency and cost, lazy way conversion, and 0/1/2/4-way sweeps where legal. The companion `L2_EXPERIMENT_MATRIX.csv` enumerates 156 *target* RTL/on-card cells across three widths, with all results initialized `NOT_RUN`. All results follow the controlled clock/ROI/repetition and power rules in this document; normal memory load and SPM load timings must be labeled separately.
