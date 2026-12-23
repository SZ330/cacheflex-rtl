# BENCHMARK_PERF_SPEC.md — 156-Cell L2 Grid, W1–W7 Workloads, Measurement Protocol & 191-Cell Arm Reference

**Scope:** Authoritative benchmark, hardware/software co-design, FPGA/Linux measurement, and Arm SVE gem5 reference reproduction specification. **Never conflate** `REFERENCE_REPRODUCTION` (Arm SVE gem5, DDR4, 2.5 GHz, 12 nm ASIC model) with `PROJECT_EXTENSION` (Ocelot RVV RTL / Alveo U50 HBM2).

---

## 1. Standalone Conventional-L2 vs CacheFlex L2/SPM Experiment (`L2-REQ-001` – `L2-REQ-024`, `L2-LNX-01`)

Measure conventional private L2 (`BL`) vs dynamically way-repurposed CacheFlex L2/SPM (`CF`) on the **same Ocelot revision, physical L2 SRAM, VLEN, clock, and HBM2** (`L2-REQ-001..006`). Negative speedup or normal-cache hit-rate loss are valid measured findings, never reasons to drop cells.

- **Modes:** `BL-FULL` (all cache ways, 0 SPM), `CF-OFF` (CF RTL present, 0 SPM — isolates instrumentation cost), `CF-SPM1/2/4` (`1/2/4` SPM ways, remaining ways normal cache), optional `BL-REDUCED` (capacity-matched cache-only control).
- **Conventional-L2 Microbenchmarks (`L2-REQ-007..012`):** Dependent pointer-chase L2 hit latency (working set > L1D, <= available normal L2, counter-verified); L2 miss / HBM2 latency; sequential read/write/mixed bandwidth (hits vs HBM misses); random/set-conflict/clean & dirty evictions; outstanding-request contention; non-ML cache-only regression under partition and post-deallocation recovery.
- **CacheFlex Microbenchmarks (`L2-REQ-013..017`):** Direct `spm_ld` latency & `spm_st` bandwidth (excluded from normal cache hit/miss counters); `spm_cp`/`spm_wb` effective BW vs fixed overhead incl. dirty sources; `spm_config`/`allocate`/`deallocate` + lazy clean/dirty conversion cost; full amortization break-even (`config + alloc + stage + compute + wb + restore`); contention/ordering stress.
- **Linux Extension (`L2-LNX-01`):** Repeat paired BL/CF L2 microbenchmarks from guest Linux userspace across `512/1024/2048` (after diagnostic `128/256`), separating kernel/ioctl/scheduling overhead from bare-metal.

### Normative 156-Cell Standalone L2 Target Grid (`L2-REQ-018` – `L2-REQ-020`)
Cartesian product over `VLEN ∈ {512, 1024, 2048}` × `environment ∈ {rtl_sim, u50_board}` (all start `NOT_RUN`; cell ID: `L2-{scenario}-{BL|CF}-{VLEN}-{ways}-{environment}`). Diagnostic `128/256` qualification runs precede wider qualification as separate `DIAGNOSTIC_BRINGUP` entries (with extra performance runs at `128/256` classified `PROJECT_EXTENSION` per `SPEC.md` `SYS-06`/`SYS-23`) and do not expand this 156-cell grid.

| Scenario | Protocol | Mode / Initial SPM Ways | Checks | Cells / (VLEN × Env) |
|---|---|---|---|---:|
| `C01` | Dependent L2 hit latency | BL/0, CF/2 | `L2-T05` | 2 |
| `C02` | L2 miss / HBM2 latency | BL/0, CF/2 | `L2-T06` | 2 |
| `C03` | Sequential normal-cache read BW | BL/0, CF/2 | `L2-T07` | 2 |
| `C04` | Sequential normal-cache write BW | BL/0, CF/2 | `L2-T07` | 2 |
| `C05` | Mixed R/W & contention | BL/0, CF/2 | `L2-T07, T19` | 2 |
| `C06` | Random / set-conflict / clean eviction | BL/0, CF/2 | `L2-T08` | 2 |
| `C07` | Dirty eviction & writeback | BL/0, CF/2 | `L2-T09` | 2 |
| `C08` | Cache-only non-ML regression under partition | BL/0, CF/2 | `L2-T10, T11` | 2 |
| `S01` | Direct `spm_ld` latency & read BW | CF/2 | `L2-T12` | 1 |
| `S02` | Direct `spm_st` store BW | CF/2 | `L2-T13` | 1 |
| `S03` | Coherent `spm_cp` incl. dirty source | CF/2 | `L2-T14` | 1 |
| `S04` | Coherent `spm_wb` incl. host visibility | CF/2 | `L2-T15` | 1 |
| `S05` | Allocation & lazy clean/dirty conversion | CF, alloc 2 | `L2-T16` | 1 |
| `S06` | Deallocation & normal-cache restoration | CF, release 2 | `L2-T17` | 1 |
| `P01` | Way-partition sweep (0/1/2/4 SPM ways) | CF-capable | `L2-T11, T18, T19, T22` | 4 |

**Total:** `(8×2 + 6 + 4) × 3 × 2 = 156` target cells.
**L2 Acceptance Tests (`L2-T01..T24`):** `T01` SRAM/way identity; `T02..T04` 512/1024/2048 configs; `T05` L2 hit latency; `T06` miss/HBM latency; `T07` sequential R/W BW; `T08` random/conflict eviction; `T09` dirty victim WB; `T10` BL zero-SPM & CF-off cost; `T11` cache capacity regression; `T12` SPM read latency; `T13` SPM store BW; `T14` `spm_cp` cost/coherence; `T15` `spm_wb` cost/coherence; `T16` lazy conversion overhead; `T17` dealloc restoration; `T18` 0/1/2/4-way sweep; `T19` contention stress; `T20` BL/CF fairness & oracle; `T21` W1–W7 end-to-end; `T22` amortization break-even; `T23` U50 clock/SLR/sensor telemetry; `T24` raw provenance.

## 2. Canonical FP16 GEMM Workloads (`W1` – `W7`) & Co-Design Rules (`CD-001` – `CD-012`)
BLIS convention `C[M,N] = A[M,K] × B[K,N]` in FP16 storage (`FLOPs = 2*M*N*K`), deterministic finite seeded inputs, independent optimal `Mc/Nc/Kc` tiling per mode (with full tuning sweep logs):

| ID | Model / Operator | M | K | N | Character |
|---|---|---:|---:|---:|---|
| `W1` | LLaMA-7B FFN (SwiGLU) | 128 | 4096 | 11008 | small M, large K×N |
| `W2` | LLaMA-3-8B attention Q/O | 256 | 4096 | 4096 | small M, large K |
| `W3` | LLaMA-3.2-1B attention Q/O | 256 | 2048 | 2048 | small M, medium K |
| `W4` | BERT-Base attention proj | 512 | 768 | 768 | balanced |
| `W5` | LLaMA-3.2-1B attention Q/O | 2048 | 2048 | 2048 | large M |
| `W6` | LLaMA-3.2-1B attention QKᵀ | 2048 | 64 | 2048 | large M, tiny K |
| `W7` | ResNet-50 1×1 conv | 784 | 256 | 1024 | medium M, small K |

- `CD-001..011` Record coupled HW/SW knobs (VLEN, BL/CF, SEW/LMUL, clock, L1/L2/SPM ways, ports, HBM channels, `Mc/Nc/Kc`, attention K/V tile); reject tiles exceeding SPM ways/RVV registers/HBM bounds; run W1–W7 + fused/unfused attention + non-ML regression; compute same-platform speedup `T_BL / T_CF`; diagnose bottlenecks quantitatively (FU util, SPM ports, HBM stalls, bank conflicts, SLR crossings, clock drop).
- `CD-012` **Workload Fidelity & Fairness Guardrails:**
  - Every canonical workload `W1`–`W7` MUST preserve distinct, non-degenerate working-set / panel shapes (never clamp `M` or panels so that distinct workloads such as `W3` and `W5` collapse to identical traces).
  - `C08` (non-ML cache-only regression under 2-way SPM partition) MUST size its working set strictly between partitioned normal L2 capacity (`(N_ways - 2) * way_bytes`) and full L2 capacity (`N_ways * way_bytes`) so capacity-overflow regression is genuinely exercised and measured.
  - Attention benchmarks (`T=2048` / `T=4096`) MUST exercise K/V reuse exceeding remaining normal L2 capacity so SPM pinning genuinely prevents K/V thrashing. Because at least one of the 8 L2 ways must remain conventional cache (`<= 7` SPM ways, `< 512 KiB`), CF pins a capacity-bounded subset of K/V in its allocated SPM ways and streams any remaining K/V blocks through normal cache while BL streams all K/V through normal L2.
  - **Canonical `G3` Bare-Metal `rtl_sim` Workload Identity, Structured `measurements.roi` Coverage Equations, Packed Footprint & Classification:**
    1. *Canonical `G3` `rtl_sim` aggregate scope (130 rows total across `VLEN ∈ {128, 256, 512, 1024, 2048}` × `{BL, CF}`, strictly **`environment = "rtl_sim"` and `runtime_mode = "bare_metal"`** per `SPEC.md` §7 — Linux guest runs with `runtime_mode = "linux_guest"` belong to `G5L`/`G5C` and never satisfy canonical `G3` rows):*
       - **70 GEMM rows (`test_id = "IT-113"`):** unscaled `W1`–`W7`, `cell_id = "<W1..W7>/<BL|CF>/vlen<N>"`.
       - **30 fused attention rows (`test_id = "IT-114"`, `algorithm = "FUSED_FLASH_ATTN"`):** full-`T` `A2048` (`T=2048, H=1, d=64`), `A4096` (`T=4096, H=1, d=64`), `A256H2` (`T=256, H=2, d=128`), `cell_id = "<A2048|A4096|A256H2>/<BL|CF>/vlen<N>"`.
       - **30 unfused attention rows (`test_id = "IT-114"`, `algorithm = "UNFUSED_ATTN"`):** full-`T` `A2048`, `A4096`, `A256H2`, `cell_id = "<A2048|A4096|A256H2>-unfused/<BL|CF>/vlen<N>"`. `UNFUSED_ATTN` runs MUST remain explicitly accounted for in `G3` aggregates (never silently dropped per `CD-001..011`, `COMPILER_SW_SPEC.md` §3, and `VERIFICATION_SPEC.md` §6) and strictly CANNOT fill a fused `A2048`/`A4096`/`A256H2` K/V-pinning row or earn `CD-012` K/V-pinning credit.
       - Non-`IT-113`/`IT-114` catalog or diagnostic receipts (e.g., `P2-CF-*`) never satisfy canonical `IT-113`/`IT-114` rows.
    2. *Structured `measurements.roi` object & exact coverage / packed-footprint equations (under `RESULT_SCHEMA` §6's existing `measurements.roi` key):* Every `rtl_sim`, `bare_metal` `PASS` receipt for `test_id ∈ {"IT-113", "IT-114"}` MUST carry an object in `measurements.roi`:
       - **GEMM (`IT-113`):** `{"workload": "W1".."W7", "scope": "full" | "scaled", "M": int>0, "N": int>0, "K": int>0, "divisor": int}` with `divisor == 1` for `"full"`, `divisor >= 2` for `"scaled"`, `(M*divisor, K*divisor, N*divisor)` matching the canonical `W1`–`W7` table exactly in every dimension (no clamping/collapsed panels), and `workload.shape.dims` equal to `{M, K, N}`.
       - **Attention (`IT-114`):** `{"workload": "A2048" | "A4096" | "A256H2", "scope": "full" | "sampled", "algorithm": "FUSED_FLASH_ATTN" | "UNFUSED_ATTN", "br": int>0, "bc": int>0, "qblocks": int>0, "rows_computed": int>0, "kv_blocks": int>0, "pinned_blocks": int>=0, "pinned_block_uses": int>=0, "streamed_block_uses": int>=0, "spm_ways": int>=0}` subject to all of:
         - `workload.shape.dims` matches `(tokens=T, heads=H, head_dim=d)` of the named workload; `vlenb = VLEN_bits / 8`, `nr = vlenb / 2` (FP16 elements per vector register); `br >= CF_UKR_MR` (`8`), `br % CF_UKR_MR == 0`, `bc % nr == 0`; `spm_ways == config.spm_ways`; `all_blocks = ceil(T / br)`.
         - Per-head query coverage: `"full"` MUST satisfy `qblocks == all_blocks` and `rows_computed == T`; `"sampled"` is permitted ONLY for `T >= 2048` and MUST satisfy `2 <= qblocks < all_blocks` and `rows_computed == qblocks * br`. For `algorithm == "FUSED_FLASH_ATTN"` at `T >= 2048`, **both** `"full"` and `"sampled"` runs MUST satisfy **`qblocks >= 2`** (so `br < T` and every pinned K/V block is genuinely reused across at least two query blocks per head).
         - Per-head K/V coverage: `kv_blocks == ceil(T / bc)` (covering all `T` tokens). For `algorithm == "UNFUSED_ATTN"`, `pinned_blocks == 0` and `pinned_block_uses == 0` (unfused attention never pins K/V blocks per `sw/kernels/attention_fp16.c`).
         - Whole-run K/V reuse & packed-layout SPM capacity (`algorithm == "FUSED_FLASH_ATTN"`, L2 geometry `N_ways = 8`, `way_bytes = 65536`, packed block footprint per `sw/kernels/attention_fp16.c`: `kt_blk = (bc / nr) * d * vlenb`, `v_blk = ceil(d / nr) * bc * vlenb`): for `BL`, `pinned_blocks == 0` and `spm_ways == 0`; for `CF`, `1 <= spm_ways <= N_ways - 1`, **`1 <= pinned_blocks <= kv_blocks`** (every fused CF row MUST pin at least one packed K/V block, rejecting oversized tiles where zero blocks fit per `CD-001..011` and `sw/kernels/attention_fp16.c:363-366`), and **`pinned_blocks * (kt_blk + v_blk) <= spm_ways * way_bytes`**; for both modes, `pinned_block_uses == qblocks * pinned_blocks * H` and `streamed_block_uses == qblocks * (kv_blocks - pinned_blocks) * H`; and for `T >= 2048` under `CF`, `4 * T * d > (N_ways - spm_ways) * way_bytes` (K/V per head exceeds remaining normal L2) and `pinned_blocks < kv_blocks` (proper capacity-bounded subset pinned, remainder streamed).
    3. *Scoped credit, `NOT_RUN` canonical rows & classification:* Scaled `W1`–`W7` GEMM and sampled `T >= 2048` attention ROIs earn **only scoped `rtl_sim` credit**, MUST use a non-canonical `cell_id` (leaving unexecuted canonical `G3` rows explicitly `NOT_RUN` in aggregates until executed in full per `SPEC.md` §7), and MUST be classified `PROJECT_EXTENSION` at `VLEN >= 512` (`512`, `1024`, `2048`) and either `DIAGNOSTIC_BRINGUP` or `PROJECT_EXTENSION` at diagnostic widths `VLEN ∈ {128, 256}` (consistent with `contracts/interface_registry.json` `consistency_rules` and `SPEC.md` `SYS-06`/`SYS-23`).
  - GEMM kernels MUST use output-stationary register-blocked vector microkernels (avoiding degenerate unblocked scalar-row reloads) and MUST measure **pure kernel compute cycles** separately from any scalar golden-oracle verification loop. Support identical-binary/shared-kernel execution when attributing hardware-only differences.
- **Co-Design Tests (`CD-T01..T10`):** `T01` valid partition; `T02` independent tiling logs; `T03` W1–W7 BL/CF numeric equality; `T04` SPM/bridge counters; `T05` actual-clock speedup; `T06` non-ML regression; `T07` HBM/bank bottleneck diagnosis; `T08` attention K/V fusion legality; `T09` hash-identical replay; `T10` reference vs project provenance.

## 3. FPGA & Linux Measurement Protocol (`MET-01` – `MET-08`, `MEAS-LNX-01..02`, `L2-REQ-021..024`)

- **Controlled Pairing:** Hold board SKU, shell, HBM policy, clock constraints, compiler, inputs, precision, and warmup policy identical across BL/CF pairs. Interleave BL/CF runs to control thermal drift.
- **Timing Breakdown:** Report separately `(a)` guest kernel ROI cycles & `guest_kernel_s = cycles / measured_core_clock_Hz`, `(b)` guest pack/stage/unpack, `(c)` host PCIe upload/download, `(d)` total host-visible latency, and `(e)` Linux ioctl/alloc/context-switch/scheduler overhead (`MEAS-LNX-01..02`).
- **Metrics:** `GFLOPS = (2*M*N*K) / guest_kernel_s / 1e9`; `HBM_GBps = HBM_bytes / active_s / 1e9`; `speedup = BL_time / CF_time`; 7-shape aggregate = **geometric mean** `exp(mean(log(speedup_i)))`; FPGA area = per-SLR LUT/FF/DSP/BRAM/URAM percentage delta (static shell separated).
- **Repetitions & Power:** Minimum **3 warmups + 5 recorded repetitions** per physical board condition; store every raw sample and report median, min/max, stddev, and temperature/frequency range. Distinguish Vivado estimated power from sensor-measured board energy `E_total_J = integral(P_board(t) dt)` and incremental `E_dyn_J = integral((P_board - P_idle) dt)` — never equate board energy to Arm 12 nm memory-subsystem energy.
- **Measurement Acceptance (`MET-01..08`):** `01` exact clocks/ROI; `02` numeric oracle; `03` paired BL/CF config; `04` HBM/warmup control; `05` power provenance; `06` raw repetitions; `07` zero cross-architecture mislabeling; `08` reproducible calculations from raw receipts.

---

## 4. Immutable 191-Cell Arm SVE / gem5 Reference Suite (`3rdparty/cacheflex-ae`)
Strictly isolated as `REFERENCE_REPRODUCTION` (`environment = arm_reference_gem5`). Requires x86-64 Linux, Python 3.11/3.12, GCC 10–14, AArch64 GCC 15.2 (`-O3 -march=armv8.2-a+sve+fp16`), QEMU 7.2.0, gem5 ARM (`build/ARM/gem5.opt` + `m5op.o`), and ~20 GB disk. Re-plotting via `reproduce.sh` does **not** satisfy `G4`; full `run_all.sh -j 8` with unmodified 5% comparator (`RESULT COMPARISON PASSED`) + 1.5% GEMM checksum receipts (`CHECKSUM_LOGICAL*`) + `spmReads > 0` is required.

| Suite | Scope | Reference Widths | Pinned gem5 Cells |
|---|---|---|---:|
| Capacity | W3 (`256×2048×2048`), 64/256/512 KiB L1D × 320/640 GB/s + CF | 512, 1024, 2048 | 21 |
| GEMM | W1–W7 × `{BL, CF}` (independent `best.json` tilings) | 512, 1024, 2048 | 42 |
| Alternatives | W3 & W5 × 6 mechanisms (HW pref, no pref, SW L2 pref, ideal pin+NT, CF shared BW, CF dedicated BW) | **2048 only** | 12 |
| Layer | LLaMA-3.2-1B & BERT-Base prefill (`T ∈ {256, 4096}`, `BL/CF/BL+FA/CF+FA`) | **512, 2048 only** | 108 |
| Attention | LLaMA-3.2-1B FlashAttention K/V (`T ∈ {256, 1024, 2048, 4096}`, reusing T=256/4096 from Layer) | **512, 2048 only** | 8 |
| **Total** | **Immutable Reference Grid** | — | **191** |

*Any 1024-bit Alternatives/Layer/Attention run or RVV/U50 research/extra-perf result goes under `extensions/` as `PROJECT_EXTENSION` (`128/256` diagnostic bring-up qualification runs remain `DIAGNOSTIC_BRINGUP` per `SPEC.md` `SYS-06`/`SYS-23` and `VERIFICATION_SPEC.md` §6).*

### Rounded Arm Reference Headline Values (Comparator Sanity Only — Not FPGA Thresholds)

- **Capacity Suite (% of 320 / 640 / 1280 GFLOPS peak at 512 / 1024 / 2048 b):**
  - 64 KiB L1D (320 or 640 GB/s): `72% / 59% / 29%`; 256 KiB: `73% / 60–61% / 29–30%`; 512 KiB: `73% / 62% / 45%`; **CF (64 KiB + 320 GB/s SPM): `82% / 70% / 48%`**.
- **GEMM Suite Geomean (CF vs BL):**
  - 512 b: **`1.12×`** speedup (`W1..W7: 1.25, 1.19, 1.10, 1.04, 1.19, 1.05, 1.03`), **`-26%`** mem energy (`-42, -23, -29, -33, -36, unlabeled, -4`).
  - 1024 b: **`1.15×`** speedup (`1.34, 1.25, 1.15, 1.10, 1.08, 1.05, 1.09`), **`-39%`** mem energy (`-49, -45, -40, -45, -38, unlabeled, -42`).
  - 2048 b: **`1.44×`** speedup (`1.61, 1.29, 1.29, 1.46, 2.00, 1.04, 1.58`), **`-40%`** mem energy (`-46, -38, -36, -38, -55, unlabeled, -51`).
- **Alternatives Suite (2048 b, W3 / W5 speedup & mem energy):**
  - HW prefetch: `1.00 / 1.00` (`0% / 0%`); No prefetch: `0.68 / 0.77` (`+1% / +10%`); SW L2 prefetch: `1.00 / 1.00` (`0% / 0%`); Ideal L2 pin+NT: `1.17 / 1.05` (`-27% / -27%`); CF shared BW: `1.67 / 1.24` (`-55% / -41%`); **CF dedicated BW: `1.90 / 1.40` (`-58% / -44%`)**.
- **Composed Layer Suite (`CF / BL+FA / CF+FA` vs `BL`, perf % & energy %):**
  - LLaMA T=256: 512 b `+8/0/+8%` (`-13/0/-13%`), 2048 b `+61/0/+61%` (`-35/0/-35%`).
  - LLaMA T=4096: 512 b `+2/+14/+19%` (`-9/-15/-28%`), 2048 b `+21/+22/+64%` (`-17/-17/-38%`).
  - BERT T=256: 512 b `+4/0/+4%` (`-13/+1/-14%`), 2048 b `+57/-1/+55%` (`-38/+1/-38%`).
  - BERT T=4096: 512 b `+1/+26/+34%` (`-4/-25/-38%`), 2048 b `+8/+45/+78%` (`-8/-29/-45%`).
- **Attention Suite (LLaMA-3.2-1B per-KV-head `256*T` B, CF+FA vs BL+FA):**
  - `T=256` (64 KiB, 12.5% L2): `+3.2% / 0%`; `T=1024` (256 KiB, 50%): `0% / 0%`; `T=2048` (512 KiB, 100%): `+7.4% / +18.3%`; `T=4096` (1024 KiB, 200%): `+9.7% / +15.2%` (512 b / 2048 b).
