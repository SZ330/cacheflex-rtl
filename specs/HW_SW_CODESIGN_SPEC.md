# HW_SW_CODESIGN_SPEC.md — CacheFlex Hardware/Software Co-Design Experiments

**Scope:** jointly evaluate CPU vector width, private-L2 way partition, bank/port bandwidth, tiling and software schedules. The original CacheFlex paper is the *reference methodology*; all Ocelot/U50 measurements are **new project results**. This document does not prescribe an agent-management workflow.

## 1. Coupled design parameters

`CD-001` Model each run with independent hardware and software parameters: physical `VLEN` (512/1024/2048 bits); BL or CF mode; RVV `SEW`/`LMUL`; core issue/retire settings and actual clock; normal L1/L2 cache capacities; private-L2 SPM way bitmap and capacity; SPM read/store ports and SRAM banking; ordinary-cache ports/prefetcher; HBM channels/AXI width/latency; GEMM `Mc/Nc/Kc` and microkernel tile; attention K/V tile and fusion mode.

`CD-002` For CacheFlex, repurpose the **same private-L2 physical SRAM**, not an additional scratchpad, when making a paper-mechanism comparison. Record the amount of L2 capacity lost from normal cache ways, including a legal minimum cache-way count and the effect on non-ML workloads.

`CD-003` The experiment builder shall reject a configuration where the tensor panel or live SPM tile exceeds the selected SPM ways, an RVV tile exceeds legal registers/LMUL, the guest HBM allocation overlaps reserved areas, or an FPGA platform cannot route the requested ports. Invalid configurations must not produce performance points.

`CD-004` Keep the algebraic workload and numerical inputs equal between baseline and CacheFlex; allow separately optimized tilings for each mode as the original Figure 7 methodology requires. Record tuning search space, seeds, objective, warmup, failed configurations and selected tiling, including the equivalent cache-only alternative. Do not retune only CacheFlex and report an unfair comparison.

## 2. Required experimental baselines

| Experiment family | Hardware widths | Baseline | CacheFlex | Claim classification |
|---|---|---|---|---|
| Paper Figure 2 and 7 | 512/1024/2048 | Original Arm gem5 | Original Arm gem5 | `PAPER_REPRODUCTION` |
| Paper Figure 8 | 2048 only | Original Arm gem5 mechanism comparisons | Original Arm gem5 | `PAPER_REPRODUCTION` |
| Paper Figure 9/Table IV | 512 and 2048 only | Original Arm gem5 | Original Arm gem5 | `PAPER_REPRODUCTION` |
| Ocelot RVV RTL | 512/1024/2048 | Project RVV BL | Project RVV CF | `PROJECT_EXTENSION` |
| U50 FPGA | 512/1024/2048 attempted | U50 BL bitstream | U50 CF bitstream | `PROJECT_EXTENSION` |

`CD-005` Execute W1–W7 FP16 GEMM at all three target widths for both BL/CF where supported, and record correctness first. For attention, evaluate unfused and fused kernels and the K/V tile fit/spill behavior, preserving the original Figure 9/Table IV paper widths while marking 1024 additions as extensions.

`CD-006` A paired comparison must record total/compute/memory/core cycles, effective kernel GFLOP/s (computed using explicit operation-count formula), L1D/L2 hits/misses, normal cache traffic, SPM access count, bridge bytes and waits, HBM bytes/channel utilization, actual FPGA clock, estimated/electrical energy source, resource utilization and thermal state. Normalize only where hardware/configuration differences are explicitly controlled.

## 3. Performance analysis and design constraints

`CD-007` Report speedup as `T_baseline / T_cacheflex` using observed **same-platform** time or cycles under a stated clock. A 2.5GHz Arm gem5 performance prediction must not be converted into U50 throughput by assuming an FPGA 2.5GHz clock.

`CD-008` Distinguish paper's **memory-subsystem energy simulation**, 12nm ASIC area, chip-level FPGA power estimates and actual U50 board telemetry. These are different physical quantities. Paper results such as 1.12x–1.44x geometric-mean GEMM improvement are research references and not FPGA acceptance thresholds.

`CD-009` Include an ordinary non-SPM workload (integer/control, memory-copy/stream or equivalent) to quantify the non-AI regression risk when L2 ways are repurposed and to verify restoration to cache-only mode after SPM deallocation.

`CD-010` Analyze why a design misses performance targets: low arithmetic utilization, insufficient SPM port bandwidth, HBM stalls, vector register spills, cache conflict pressure, bridge transfer costs, bank conflicts, SLR crossings, clock reduction or CPU issue/retire limitations. Record each bottleneck with evidence rather than retuning configurations without traceability.

`CD-011` Compare 512/1024/2048 only after confirming the generated ISA, FP16 behavior and physical clock for each configuration. A width that fails U50 timing remains an attempted design with valid failure logs; its RTL performance must never be substituted for physical-card performance.

## 4. Test identifiers and deliverables

`CD-T01` per-mode valid capacity and way partition; `CD-T02` independent tiling search and logged parameters; `CD-T03` W1–W7 numerical BL/CF equality; `CD-T04` correct SPM traffic/bridge counters; `CD-T05` physical-clock speedup computation; `CD-T06` cache-only regression test; `CD-T07` HBM/channel and bank bottleneck diagnosis; `CD-T08` attention K/V tile and fusion legality; `CD-T09` replay/restore configuration with identical hashes; `CD-T10` paper vs project result provenance.

Deliver per-width/profile design-space tables, tuning logs, figures with error bars or explicitly labeled deterministic simulation results, raw counter traces, numerically verified outputs and a published comparison that distinguishes original Arm gem5 results from newly generated Ocelot/U50 data.

**Normative references:** `PAPER_REPRO_SPEC.md`, `BACKEND_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md`, `MICROARCH_SPEC.md`, `MEASUREMENT_SPEC.md`, `U50_CONFIG_PROFILE_SPEC.md`.

## 5. Standalone L2 performance experiment

Use `L2_PERFORMANCE_SPEC.md` and `L2_EXPERIMENT_MATRIX.csv` to isolate normal-L2 hit/miss latency, capacity loss from SPM allocation, direct SPM/bridge bandwidth and conversion overhead. Correlate these microbenchmarks with GEMM and attention performance without treating direct SPM accesses as transparent normal-cache hits or confusing U50/HBM2 measurements with the original Arm/gem5/DDR4 methodology.
