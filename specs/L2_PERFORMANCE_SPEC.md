# L2_PERFORMANCE_SPEC.md — Conventional L2 vs CacheFlex L2/SPM Performance

**Project target:** Tenstorrent Ocelot + Tenstorrent Chipyard on AMD Alveo U50. **VLEN:** 512 / 1024 / 2048 bits, separately. **Status:** design and measurement requirements; all new measurements initially `NOT_RUN`. **Experiment classification:** new `PROJECT_EXTENSION` on Ocelot/RVV/U50, NOT published Arm/gem5 reproduction. **Scope:** isolate the private-L2 memory subsystem first and then explain end-to-end GEMM and attention performance. This file defines experiments and pass criteria, not agent roles or coordination.

## 1. Purpose and claims

`L2-REQ-001` The design shall be measurable in **conventional L2 mode (BL)** and **CacheFlex L2/SPM mode (CF)**, for the same Ocelot revision, guest ISA, VLEN, host/board, workload, clock constraints and backing memory. The conventional L2 uses its full legal cache capacity; CacheFlex dynamically repurposes *ways of the same private L2 SRAM* into an explicitly addressed scratchpad. A distinct, extra SRAM scratchpad may be studied separately, but shall not be called paper-equivalent CacheFlex. Preserve paired numerical correctness evidence before using results for performance comparisons.

`L2-REQ-002` Deliver three logically separate conclusions: (a) whether the ordinary cache path changes in CacheFlex-capable hardware, (b) what direct SPM accesses/bridge operations cost and gain, and (c) whether the full workload speeds up after allocation, transfer, compute and restoration overhead. Do **not** compare the latency of an ordinary load in BL directly to an SPM load in CF and call that a transparent cache replacement: they are different instructions with different address semantics and software overhead.

`L2-REQ-003` A slower CF configuration, fewer cache hits after converting ways, higher card power or a design that cannot route on U50 are valid **measured findings**, not reasons to drop the cell. A functionality PASS depends on correct output and legal memory behavior, not on positive speedup. An unmeasured cell remains `NOT_RUN`; a known blocker must be recorded as `BLOCKED` or `UNSUPPORTED` with an exact reason.

## 2. Baseline and CacheFlex mode definitions

| Mode | Ordinary L2 cache ways | Scratchpad ways | Required interpretation |
|---|---|---|---|
| `BL-FULL` | All legal private-L2 ways | 0 | True conventional L2 baseline and numerical reference |
| `CF-OFF` | All legal ways, CF hardware present | 0 | Optional control to isolate CF's instrumentation/control overhead |
| `CF-SPM1` | Total minus 1 | 1 | CacheFlex way-conversion experiment, if legal |
| `CF-SPM2` | Total minus 2 | 2 | Proposed initial CF benchmark profile, if legal |
| `CF-SPM4` | Total minus 4 | 4 | Capacity stress and bank/port experiment, if legal |
| `BL-REDUCED` | Capacity matched to CF's remaining cache ways | 0 | **Optional** capacity-matched cache-only control; do not equate to full baseline |

`L2-REQ-004` The original CacheFlex paper specifies a **512 KiB, 8-way, 64-byte-line private L2**. The U50 project shall record the actual implemented organization, including banks/ports, SRAM primitive mapping, ECC/parity, cache policies, MSHRs and clock. If it cannot implement the paper's geometry, label the changed setup as a documented `PROJECT_EXTENSION`; do not silently substitute an L1, shared outer cache, or independent BRAM scratchpad.

`L2-REQ-005` Report actual cache capacity: `normal_cache_bytes = total_private_l2_bytes * enabled_cache_ways / total_ways` for a uniform-way cache; `spm_bytes = total_private_l2_bytes * spm_ways / total_ways`, adjusted where SRAM way sizes or reserved metadata differ. Verify legal partition bitmap and cache/SPM physical non-aliasing. Before each experiment document whether data is resident in L1, L2, SPM or HBM. Preload/prefetch actions outside the ROI must be logged, not concealed.

`L2-REQ-006` For each `VLEN=512,1024,2048`, a 64-byte SPM slot holds respectively **1, 2 or 4 slots per full-width vector**. Verify exact byte and element counts for FP16, masks, tails and `SEW/LMUL` selections. The VLEN values are *hardware register widths*; RVV `vl` is the dynamic active-element count. The stock Ocelot `WithVector` configuration is 256 bits and requires extension and independent correctness proof before these target widths can be claimed.

## 3. Conventional-L2 microbenchmarks (both BL and CF)

`L2-REQ-007` **L2-hit latency:** use a dependency-chained pointer chase or equivalent serialized address-dependent load. Select a verified working set larger than the L1D effective capacity but small enough to reside in the currently available normal L2 ways. Exclude setup from the ROI, verify L1D miss/L2 hit counters, defeat unintended prefetched hits or document them, and report cycles per dependent load plus distribution across repeated runs. Raw load-to-use cycles should be separately reported from any guest wall time.

`L2-REQ-008` **L2 miss / backing-memory latency:** increase the verified working set beyond available normal L2, randomize dependent addresses with fixed seeds, and record cache miss response latency, HBM transactions and response-stall cycles. Report cache and memory effects separately; on the U50, backing memory is **HBM2**, not the DDR4 memory system used by the original gem5 paper.

`L2-REQ-009` **Normal cache read and write bandwidth:** use sequential cacheline-aligned and stride-controlled streams with enough outstanding requests to stress the achievable L2 interface. Measure sustainable bytes per second and bytes per core cycle **for L2 hits separately from HBM misses**. Report byte-enables, writeback traffic, vector/scalar access mix, bank occupancy and queue stalls. Include a read/write mixed case with clearly defined ratios.

`L2-REQ-010` **Random, set-conflict and eviction tests:** run indexed random accesses, addresses mapping to competing sets, clean evictions and dirty-victim writebacks. Derive measured miss/hit rate from real counter semantics with a documented denominator; never use a guessed miss count or compare incompatible L1+L2 aggregated counters across configurations. Verify data after every destructive test.

`L2-REQ-011` **Contention:** sweep outstanding cache requests, normal-LSQ occupancy, memory-port/bank conflicts and programmable response backpressure under RTL. Verify that different VLEN designs do not change the effective number of active memory ports without the change being a recorded experimental factor. On the board record observed core/HBM bandwidth bottlenecks rather than substituting the vendor's nominal HBM bandwidth.

`L2-REQ-012` **Non-ML regression:** execute a conventional memory-copy/streaming or pointer-intensive workload that never uses SPM while CacheFlex ways are occupied. Report the ordinary cache performance degradation and recovery after deallocating SPM. Include a capacity-matched `BL-REDUCED` control if implementable to distinguish capacity loss from CacheFlex metadata/arbitration overhead.

## 4. CacheFlex-specific microbenchmarks (CF only)

`L2-REQ-013` **Direct SPM:** measure `spm_ld` load-to-use latency and `spm_st` sustained write bandwidth; test 64/128/256-byte vector transfers, aligned and boundary cases, SPM LSQ occupancy, 64-byte slot behavior, bank conflicts and the actually implemented SPM read/write ports. Verify all values against an independent reference; normal cache hit/miss counters must not incorrectly include pure SPM accesses.

`L2-REQ-014` **Coherent bridge operations:** time and account for `spm_cp` (normal memory to SPM) and `spm_wb` (SPM to normal memory). Capture bytes moved, actual cache/HBM source or destination, setup/queue wait, commit, all completion events, coherent visibility and later host DMA handoff where applicable. Separate effective transfer bandwidth from fixed per-operation overhead; test dirty L1/L2 lines, overlapping ranges, RAW/WAR/WAW dependencies, and backpressure.

`L2-REQ-015` **Way reconfiguration:** measure `spm_config`, `spm_allocate`, `spm_deallocate`, lazy clean conversion, dirty victim writeback, X/SPM owner transition and restoration. Publish fixed and per-byte/per-way conversion costs. Confirm no stale cache alias, lost dirty data, unauthorized owner access or silent physical SRAM duplication. Use `CF-OFF`, 1/2/4-way configurations where legal, recording explicit `UNSUPPORTED` for physically illegal choices.

`L2-REQ-016` **Amortization:** measure a workload's total CF cost as `configuration + allocation + normal→SPM staging + SPM compute + SPM→normal writeback + deallocation/restoration` where each stage is actually used. Report the iteration/reuse count at which CF first matches BL; if it does not break even within the tested range, say so. Separately report steady-state SPM bandwidth and end-to-end useful bytes per second. Never omit overhead from CF while counting analogous staging overhead for BL.

`L2-REQ-017` **Ordering/safety under pressure:** include simultaneous normal-cache and SPM traffic, random AXI/HBM delays, bank conflicts, queue saturation, branch flush and precise trap injection, 2-owner transitions, and pending coherent bridge completion after retirement. The full mechanism pass requires the ROB/PNR/SQ/LSQ semantics defined in `MICROARCH_SPEC.md` and `VERIFICATION_SPEC.md`; a serialized prototype may be reported as a **functional subset**, not full paper-equivalent OoO CacheFlex.

## 4A. Required Linux-vs-bare-metal interpretation

`L2-LNX-01` Extend the conventional L2 versus CacheFlex microbenchmark comparison to real guest Linux userspace at 512/1024/2048 VLEN after Linux boot and protected CacheFlex services qualify. Run paired BL/CF cache-only/copy/streaming/latency tests, record kernel and driver costs and guest scheduling effects, and report separately from bare-metal or gem5. An unavailable Linux kernel or driver is a `BLOCKED` Linux test, not a deletion of the test requirement.

## 5. Experiment grid and execution environments

`L2-REQ-018` Enumerate all mandatory standalone experiment cells in **`L2_EXPERIMENT_MATRIX.csv`**. Its initial grid covers (a) 8 common cache scenarios for BL and CF with CF's proposed 2-SPM-way profile, (b) 6 CF-specific SPM/bridge/conversion scenarios, and (c) a 0/1/2/4-SPM-way partition sweep, at **each of 512/1024/2048 bits**, in **RTL simulation** and **physical U50 execution**. The grid is a **target matrix**, not evidence that any cell is implemented, supported or passed. All are initialized as `NOT_RUN`. Actual run receipts must record the profile, selected way bitmap, legal configuration, simulator/shell or bitstream SHAs and the `RESULT_SCHEMA.json` environment.

`L2-REQ-019` Run RTL correctness/microarchitectural measurements before relying on physical U50 timings. On the real U50, verify the exact board/SKU, bitstream, XRT/shell/HBM access and actual core clock. For unsynthesizable variants, preserve the failed synthesis/route evidence, mark `BLOCKED` or `UNSUPPORTED` for the board stage, and **never replace a board run with RTL numbers**. A successful smaller VLEN does not qualify a larger one.

`L2-REQ-020` For the seven official FP16 GEMM shapes W1–W7 and attention cases, pair BL and CF at each **implemented** VLEN using identical tensor shapes, input seeds, output checks, placement constraints and comparable FPGA clock. Record all valid tuning candidates for both designs, not just a tuned CF versus an untuned baseline. The canonical Arm/gem5 paper reproduction and its 191 originally defined simulation cells remain separately governed by `PAPER_REPRO_SPEC.md` and must not be relabeled as these U50 experiments.

## 6. Measurement procedures and derived metrics

`L2-REQ-021` Use the same ROI start/end event and measured clock across a paired comparison, or document precisely why they differ. Report (i) guest cycles in ROI, (ii) `latency_ns = cycles * 1e9 / measured_core_clock_Hz`, (iii) `effective_bandwidth_GBps = successfully_transferred_bytes / ROI_s / 1e9`, (iv) cache hit/miss counts and hit-rate denominators, (v) HBM read/write bytes, (vi) bank/queue stall cycles, (vii) SPM/bridge counters and completion counts, (viii) FPGA resource/timing delta and (ix) actual U50 board sensor samples where available. Distinguish useful payload bytes from physical transfer bytes and report both if known.

`L2-REQ-022` For all paired workloads, `speedup = BL_guest_kernel_time / CF_guest_kernel_time`. Also report `total_host_visible_speedup` using host-visible duration, including upload/download when measured. For bandwidth, report `CF_bandwidth / BL_bandwidth` only for equivalent bytes, access patterns and normal-memory semantics; SPM-only rate is separately labeled. Record normal-cache hit-rate regression when L2 ways become SPM. Include cold-cache, warmed-cache and steady state as **separate** cases with reproducible reset/flush rules.

`L2-REQ-023` At least **three warmup runs and five valid recorded repetitions** per physically tested condition are the starting protocol. Preserve every sample, randomized workload seed, ordering of BL/CF measurements, core clock, temperature and any throttling/reset. Report median, min/max, standard deviation, and uncertainty or per-run scatter. Count tests with numerical errors as FAIL, never as fast successful samples. Control thermal drift and board-shell resource changes. This repetition rule and power definitions inherit `MEASUREMENT_SPEC.md`.

`L2-REQ-024` FPGA results shall report **LUT, FF, DSP, BRAM, URAM, clock and per-SLR placement** for each BL/CF bitstream, with the static shell separated from the application region. The original paper's 12 nm ASIC area and memory-energy estimates are not comparable to these FPGA resources or board-level watts. A positive L2 speedup is not an acceptance threshold; statistical, measurement, functional and provenance completeness are.

## 7. Test IDs and objective acceptance criteria

| Test ID | Required demonstration | Passing evidence |
|---|---|---|
| `L2-T01` | Physical private-L2 geometry and BL/CF SRAM identity | Verified SRAM way/bank map and source/RTL evidence |
| `L2-T02` | 512-bit BL/CF microbenchmark configurations | Distinct elaboration, exact VLEN, oracle and counter receipt |
| `L2-T03` | 1024-bit BL/CF microbenchmark configurations | Same independent proof at 1024 bits |
| `L2-T04` | 2048-bit BL/CF microbenchmark configurations | Same independent proof at 2048 bits |
| `L2-T05` | Conventional-L2 dependent-hit latency | L1 miss, L2 hit verified; measured cycles/latency |
| `L2-T06` | Conventional-L2 miss/backing HBM latency | Counter-verified L2 misses, HBM transactions and cycles |
| `L2-T07` | L2 sequential read and write throughput | Verified bytes, ROI duration, stalls and cache residency |
| `L2-T08` | Random/set conflict/eviction response | Independent data oracle and cache/HBM statistics |
| `L2-T09` | Dirty victim writeback correctness/performance | Preserved data and measured victim/writeback overhead |
| `L2-T10` | Baseline no-SPM and optional CF-off overhead | BL SPM traffic zero; explicit CF-off instrumentation cost |
| `L2-T11` | Cache-capacity regression with way repurposing | Normal cache miss/latency changes by SPM-way count |
| `L2-T12` | SPM direct read latency | Correct values, independent reference and measured SPM read cycles |
| `L2-T13` | SPM direct store bandwidth | Complete writes, port usage, verified bytes and clock |
| `L2-T14` | `spm_cp` staging cost and coherency | Dirty source visible; bridge completion and bytes accounted |
| `L2-T15` | `spm_wb` writeback cost and coherency | Normal memory + host-visible output correct |
| `L2-T16` | Lazy conversion and dirty victim overhead | No lost data; owner/X-state and conversion counters |
| `L2-T17` | Deallocation and normal-cache restoration | Normal cache functionality returns; stale aliases impossible |
| `L2-T18` | Legal 0/1/2/4-way SPM sweep | Capacity, way mapping, consistent counters or explicit blocker |
| `L2-T19` | Bank/LSQ/HBM contention stress | No deadlock, exact completions, valid stall counters |
| `L2-T20` | BL/CF paired test fairness and numerical oracle | Matched workload/input, valid tuning policy, verified results |
| `L2-T21` | W1–W7 GEMM BL/CF end-to-end performance | Per-width 7-shape times and independent FP16 verification |
| `L2-T22` | Full CF overhead and reuse break-even | Separate setup, stage, compute, writeback, restore durations |
| `L2-T23` | U50 actual-clock timing and physical resource cost | Placed/routed reports and actual board-sensor/counter evidence |
| `L2-T24` | Complete traceability and source-domain labeling | Raw repetitions, stable test IDs, versioned receipts; no paper/FPGA conflation |

**Pass rules:** A test can pass only in its actual execution environment and after independent correctness. A `rtl_sim` pass does not imply `u50_board` pass. If a 2048-bit design cannot be routed or is unavailable, its board cases remain `BLOCKED`/`UNSUPPORTED` with evidence; do not shrink it to 1024 and claim the original passed. Missing counters, invalid clocks, unverified L1-vs-L2 residency, or unfairly mismatched data are test failures or blockers—not performance numbers. Throughput gain need not be positive to pass a properly measured comparison.

**Normative references:** `SPEC.md`, `HARDWARE_SPEC.md`, `MICROARCH_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md`, `U50_CONFIG_PROFILE_SPEC.md`, `U50_TEST_SPEC.md`, `MEASUREMENT_SPEC.md`, `VERIFICATION_SPEC.md`, `HW_SW_CODESIGN_SPEC.md`, `PAPER_REPRO_SPEC.md`, `RESULT_SCHEMA.json`, `L2_EXPERIMENT_MATRIX.csv`.
