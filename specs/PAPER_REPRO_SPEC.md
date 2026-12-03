# PAPER_REPRO_SPEC.md — Exact CacheFlex Paper Reproduction and New 1024-bit Extensions

**Scope:** Reproduce the published Arm SVE gem5 artifact and define clearly separated RISC-V/FPGA experiments. **Authority:** CacheFlex camera-ready paper Sections IV–V, Figures 2/7/8/9, Tables II/III/IV, Appendix; user-supplied fork `https://github.com/SZ330/cacheflex-ae`. The paper appendix references the authors' original `https://github.com/JingqunZhang/cacheflex-ae`.

## 1. Strict distinction between original and new experiments

**Selected new hardware source:** Tenstorrent `riscv-ocelot` and `tenstorrent/chipyard` (branch `bobtail/main`, parent submodules in `3rdparty/`) form the **new RVV port only**. This selection does **not** change the canonical Arm SVE gem5 paper experiment manifests, toolchain, widths or expected results. The RISC-V Ocelot/Chipyard test runs shall be labeled `PROJECT_EXTENSION` and include direct/nested Ocelot/Chipyard source commit IDs, parameterized VLEN and separate hardware energy/performance data. Its stock 256-bit RVV vector configuration is not a replacement for any paper VLEN. `PLATFORM_INTEGRATION_SPEC.md` is authoritative for source alignment and integration gates.

The paper uses an Armv8-A SVE **single-core gem5** simulation, not RTL execution on an FPGA. In paper notation `VL=4,8,16` indicates 512, 1024, 2048-bit vectors respectively, because one SVE VL unit is 128 bits. For an RVV port these *bit widths* correspond to `VLEN=512,1024,2048`; RVV `vl` is the active element count and is different.

An experiment can be labeled **PAPER_REPRODUCTION** only if the source revision, benchmark implementation, Arm ISA, SVE width, gem5 configuration, prefetch settings, reference tiling and evaluation method match the pinned upstream artifact. An FPGA/RISC-V implementation, alternate vector microarchitecture, alternative numerical precision, different workload, changed tiling, or a new 1024-bit experiment for Figure 8/9/Table IV must be labeled **PROJECT_EXTENSION** and compared separately.

## 2. Canonical published grid

| Source | Benchmark/configurations | Vector widths in original paper | Pinned fresh gem5 cells in repo | Publication metric |
|---|---|---|---:|---|
| Fig. 2 | W3 (256×2048×2048 FP16); 64/256/512 KiB L1D at 320/640 GB/s; CacheFlex 64KiB L1D | 512, 1024, 2048 | 21 | GEMM GFLOPS and fraction of theoretical peak |
| Fig. 7 | W1–W7 FP16 GEMM; independent tiling for baseline and CacheFlex | 512, 1024, 2048 | 42 | SIMD utilization, geometric-mean speedup, memory-subsystem energy |
| Fig. 8 | W3 and W5, six memory schemes each | **2048 only** | 12 | end-to-end runtime including staging; memory energy |
| Fig. 9 | LLaMA-3.2-1B and BERT-Base prefill-layer component composition; T=256, 4096; BL, CF, BL+FA, CF+FA | **512 and 2048 only** | 108 constituent-operator cells | layer-equivalent time/energy and speedup |
| Table IV | LLaMA-3.2-1B FlashAttention K/V; T=256/1024/2048/4096; cache vs SPM | **512 and 2048 only** | **8 additional** cells for T=1024/2048 | FlashAttention-kernel performance gain |

The pinned fresh-simulation total is **21+42+12+108+8 = 191** cells. The Table IV endpoints at T=256 and 4096 reuse runs from Figure 9, so Table IV has 16 total compared endpoint+companion observations but only eight additional gem5 cells.

**Do not** report the paper as having evaluated the 1024-bit versions of Fig. 8, Fig. 9 or Table IV. Such points are useful added tests, but they require new configuration manifests and results with independent provenance.

## 3. Table III: canonical GEMM workloads

| ID | Model / operator | M | K | N | Workload character |
|---|---|---:|---:|---:|---|
| W1 | LLaMA-7B FFN (SwiGLU) | 128 | 4096 | 11008 | small M, large K×N |
| W2 | LLaMA-3-8B attention Q/O projection | 256 | 4096 | 4096 | small M, large K |
| W3 | LLaMA-3.2-1B attention Q/O projection | 256 | 2048 | 2048 | small M, medium K |
| W4 | BERT-Base attention projection | 512 | 768 | 768 | balanced |
| W5 | LLaMA-3.2-1B attention Q/O projection | 2048 | 2048 | 2048 | large M |
| W6 | LLaMA-3.2-1B attention QKᵀ | 2048 | 64 | 2048 | large M, tiny K |
| W7 | ResNet-50-style 1×1 convolution | 784 | 256 | 1024 | medium M, small K |

BLIS convention: `C[M,N] = A[M,K] × B[K,N]`. All paper GEMM data paths use FP16. The reference kernel is derived from ACL's SVE assembly optimization; its innermost register microkernel is 8×3VL. **Do not invent a common `Kc`, `Mc`, `Nc` across configurations**: baseline and CacheFlex use independently selected fastest tilings; the canonical runners load those choices from their `best.json` files. For actual new sweeps, report the search space, individual candidate cells, and selected optimum.

## 4. Figure 2: capacity motivation

Run **the pinned 21 cells** in `experiments/capacity_motivation/best.json`, not a newly chosen synthetic set. The paper's GEMM is W3=256×2048×2048. L2 remains 512 KiB. Conventional L1D capacity is 64, 256 or 512 KiB and nominal modeled bandwidth is 320 or 640 GB/s; CacheFlex uses 64 KiB L1D plus a separately modeled SPM access path. Cross-width capacity tests are essential: changing bandwidth alone does not resolve the capacity wall.

Reference observation at 2048 bits: baseline 64KiB L1D utilization is about **29%** of peak; conventional 512KiB L1D achieves about **45%**; CacheFlex about **48%**. The paper reports 512-bit baseline with a 64KiB L1D at about **72%**. Use the original script and numeric `fig2_data.json` for the complete 21-cell comparison rather than rounded figure annotations as exact equality checks. The theoretical peak changes with VL (Figure 7 plotter uses 320/640/1280 GFLOPS for 512/1024/2048).

## 5. Figure 7: the primary mandatory three-width result

Exactly `W1..W7 × {512,1024,2048} × {baseline,CacheFlex}` = **42 pinned** simulation cells. Run `experiments/vl_length/run.sh` and the experiment-specific `audit_results.py`. Preserve each cell's selected kernel, vector width, Kc/Mc, tool flags, SPM load/store port settings, logs and stats. Require (a) independent numerical correctness; (b) clean simulator exit; (c) baseline `spmReads=0`; (d) CacheFlex `spmReads>0`; (e) matching checksum receipts; (f) reproducible GFLOPS and energy data.

Paper reference headline results: geometric-mean CacheFlex speedup **1.12×** and memory-subsystem energy reduction **26%** at 512 bits, rising to **1.44×** and **40%** at 2048 bits. The 1024-bit result is **required** and should be read from fresh `fig7_data.json`, then compared with the shipped reference rather than being guessed from the abstract. Do not compute mean of speedups arithmetically: speedup and energy ratios are aggregated via **geometric means** over the seven shapes. GFLOPS and SIMD utilization must be computed against the proper peak for each width.

## 6. Figure 8: comparison against alternatives (2048-bit only in paper)

Run 12 pinned cells: **two workload sizes × six mechanisms**, all at VL=16/2048 bits. The mechanisms are hardware prefetch enabled baseline, hardware prefetch disabled, software L2-targeted prefetch using `PLDL2KEEP`, idealized L2 pinning with non-temporal loads, CacheFlex with shared L2 read bandwidth, and CacheFlex with additional dedicated L2 read bandwidth. The separately discussed hand-tuned L1 software prefetch setting has negligible benefit with HW prefetch on and is not a separate plotted row in this six-row ladder.

Published speedup of dedicated-bandwidth CacheFlex over HW-prefetch baseline is **1.90× on W3** and **1.40× on W5**. Shared-bandwidth CacheFlex achieves approximately **1.67× / 1.24×** over the corresponding baselines. Figure 8 speedups are internal to its independently organized alternatives comparison and **must not** be numerically equated to per-W3/W5 Figure 7 speedups. Energy is normalized memory-system energy (cache+SPM+DRAM); runtime includes packing/staging as in the original plotter.

A 1024-bit Figure 8 comparison may be added under `extensions/fig8_vlen1024/`, but shall not be counted as the paper's Fig. 8 replication.

## 7. Figure 9: full-layer equivalents (512 and 2048 only in paper)

Use `experiments/end2end/best.json` and the **108** constituent operator cells pinned for T∈{256,4096}, VL∈{4,16}, and models LLaMA-3.2-1B/BERT-Base. For each combination evaluate four configurations: `BL`=normal cache+unfused attention; `CF`=CacheFlex GEMM+unfused attention; `BL+FA`=normal cache+FlashAttention; `CF+FA`=CacheFlex+FlashAttention. Report the time and energy of projection, feed-forward, attention, normalization/residual and other model-defined terms using the paper's operator multiplicities. These are composed **single-layer** results in prefill, not measured full end-to-end multi-layer LLM generation.

At `T=4096, VL=16` the paper reports `CF+FA` speedups over BL of **1.64× LLaMA** and **1.78× BERT**, with memory-subsystem energy reductions approximately **38%** and **45%** respectively. The paper evaluates BERT-Base-shaped encoder layers beyond BERT's standard 512-position limit to study scaling; do not imply the released BERT-Base configuration itself natively supports 4096 positions.

A 1024-bit Figure 9 extension should run the **same model shapes and T endpoints**, newly tune tiles according to a declared methodology, and report its own constituent-run counts; it is not a missing published paper point.

## 8. Table IV: FlashAttention K/V reuse

The paper's LLaMA-3.2-1B per-KV-head inputs, footprint and observed CF+FA vs BL+FA gains are:

| Sequence length T | K+V per KV head | K+V/L2 | 512 bits (VL=4) | 2048 bits (VL=16) |
|---:|---:|---:|---:|---:|
| 256 | 64 KiB | 12.5% | +3.2% | 0% |
| 1024 | 256 KiB | 50% | 0% | 0% |
| 2048 | 512 KiB | 100% | +7.4% | +18.3% |
| 4096 | 1024 KiB | 200% | +9.7% | +15.2% |

For T=1024 and 2048, `table4_best.json` supplies **8 new** pinned cells; the T=256 and 4096 endpoint cells are taken from the Figure 9 pool. The CacheFlex placement policy may **retain cache-only mode** where staging provides no benefit, so `0%` is a valid published result, not a failed optimization. A 1024-bit column is a separate project extension, to be generated and measured rather than interpolated.

## 9. Paper environment and commands

Host: **x86-64 Linux**, Python **3.11/3.12**, GCC/G++ **10–14** for building gem5, zlib and Python development headers, make and other dependencies detailed in `SETUP.md`, at least about **20 GB free disk**. Reference Arm cross-compiler: **Arm GNU Toolchain 15.2.rel1** (AArch64 GCC 15.2); QEMU **7.2.0**; compile benchmark source with `-O3 -march=armv8.2-a+sve+fp16`. Build gem5 ARM variant and its `m5op.o` ROI marker using the exact upstream instructions. Do not rely on a copied gem5 binary linked to a different host's Python library.

From the cloned, source-pinned repository root:

```bash
bash scripts/setup_tools.sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
source setup_env.sh
cd gem5 && scons build/ARM/gem5.opt -j4 && cd ..
cd gem5/util/m5
scons build/arm64/abi/arm64/m5op.o arm64.CROSS_COMPILE=aarch64-none-linux-gnu-
mkdir -p build/arm64/out
cp build/arm64/abi/arm64/m5op.o build/arm64/out/
cd ../../..
source setup_env.sh
bash tests/smoke_qemu.sh
bash kernels/gemm/cacheflex/build.sh
bash tests/smoke_gem5.sh
bash run_all.sh -j 8
```

This is a documented execution recipe, **not a claim that these commands were executed for the present specification package**. `run_all.sh` builds and reruns Fig. 2, Fig. 7, Fig. 8, Fig. 9, and the Table IV companion cells, generates fresh plots/data in `results/rerun/`, and compares against shipped reference data. The reference appendix recommends `-j N` with 1≤N≤16 and estimates about 1–2 days with `-j 8` depending on hardware; do not schedule or claim an actual duration without measurement. Optional `--sweep` on individual experiments reruns tiling searches and is **not necessary** for pinned paper reproduction.

To replot supplied reference measurements *without* running gem5:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
source .venv/bin/activate
bash reproduce.sh
```

This lighter route generates figures but **does not** count as simulation reproduction.

## 10. Reproduction gates and outputs

The upstream comparison checks the numeric plotted quantities in `fig2_data.json`, `fig7_data.json`, `fig8_data.json`, `fig9_data.json`, and `table4_data.json` against shipped references with a **fixed 5% limit**; retain the original comparator rather than adjusting the threshold to make a result pass. The upstream run wrapper should finish with `RESULT COMPARISON PASSED` and `DONE`; all smoke tests and Figure 7 audit must pass first. Check individual 191-cell provenance and numerical receipts separately; aggregate figures alone are insufficient.

Required outputs: immutable source revision; host/toolchain/environment manifest; all 191 cell IDs and `best.json` linkages; build commands; clean stdout/stderr; simulator `config.ini`, `stats.txt`, ROI boundaries and checksums; generated PDFs/PNGs/JSON; comparison report; a table of expected versus measured headline metrics; explicit `PASS`, `FAIL`, `BLOCKED`, or `NOT_RUN` for each figure and vector width.

## 11. Isolated RISC-V / FPGA extension grid

Once the target CPU can execute RVV FP16, implement the same seven canonical GEMM **shapes** at each of **512, 1024, 2048 bits**, with a conventional baseline and CacheFlex path. The mathematical workload is comparable but SVE instructions, latencies, microarchitectural occupancy and throughput peaks are not the same. Separately add 1024-bit versions of Figure 8's six mechanisms, Figure 9's four layer configurations and Table IV's attention K/V tests if the hardware/runtime supports them. Store new runs under a noncanonical `extensions/` path and calculate their own speedups/energy with a separately calibrated model. Never merge these points into `results/rerun/` or claim they were in the published paper.

## U50 port: explicit non-equivalence to the original paper

U50 experiments are always a **new RISC-V/FPGA implementation evaluation**. Original Figure 2 (all three widths), Figure 7 (all three widths), Figure 8 (2048-bit), Figure 9 and Table IV (512/2048-bit) plus the **191** official source-manifest cells remain the immutable Arm-gem5 paper reproduction scope. On U50, use the same seven GEMM shapes and mathematical definitions, but supply new RVV binaries and label changed compute width, actual 100s-MHz FPGA clock, HBM timing, numerical precision, cache mapping and tiling as experimental variables; do not apply the upstream 5% numerical-output comparator across architectures or claim reproduction of the paper's energy curves. A three-width U50 Figure 7-style study is a project goal only where each width is really placed and runs on the card; missing cases must remain `BLOCKED` or `UNSUPPORTED`. Hardware-vs-hardware baseline/CF speedups and memory-subsystem power are separate research results.
