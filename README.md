# CacheFlex RTL — Full-Stack Hardware/Software Co-Design on Ocelot + AMD Alveo U50

**CacheFlex** is a full-stack RISC-V hardware/software co-design that dynamically repurposes ways of a core's private L2 cache into a software-managed, thread-private scratchpad memory (SPM) with a dedicated SPM load/store queue (LSQ) and coherent regular-memory bridges.

Built on **Ocelot (BOOMv3 + RVV 1.0)** inside **Chipyard**, this repository takes CacheFlex end-to-end from formal specifications and golden architectural oracles through Chisel/SystemVerilog RTL, compiler intrinsics & FP16 ML kernels (GEMM / FlashAttention), mandatory **RV64 Linux 6.2 + `/dev/cacheflex`**, host PCIe/XRT control software, and **live physical AMD Alveo U50 FPGA silicon** across ascending vector widths `VLEN = 128 → 256 → 512 → 1024 → 2048`.

This entire repository — RTL, Ocelot vector errata fixes, Linux kernel driver & boot stack, host C runtime, Vivado/Vitis FPGA shell & bitstream flows, and verification suites — was designed, implemented, reviewed, and verified autonomously by **[SOLACE](.solace/coordination.json)**, a multi-engine coordinated AI engineering harness.

---

## Key Verified Results

### 1. Real-Silicon AMD Alveo U50 FPGA (`xcu50-fsvh2104-2-e`, Vitis 2025.1, 50 MHz)

Six OPV-fixed `.xclbin` bitstreams (`VLEN = 128, 256, 512 × {Baseline, CacheFlex}`) were synthesized, placed, routed, Pin-J18 (`HBM_CATTRIP_LS`) audited (**6/6 PASS**), and executed live on a physical **AMD Alveo U50** card (`u50-board-host.local`, XRT 2.17.319) booting **RV64 Linux 6.2** with **zero silicon hangs**:

| Profile | Kernel LUTs (SLR0 / SLR1) | CacheFlex LUT Overhead | FFs | BRAM | DSP | Routed WNS (Design / Kernel) | Clock | BUILD-07b |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **BL 128** (`OcelotReference128`) | 240,272 (114.4K / 125.9K) | — | 93,293 | 133 | 171 | +0.028 / +1.632 ns | 50 MHz | **PASS** |
| **CF 128** (`U50CacheFlexVLEN128`) | 249,826 (144.3K / 105.5K) | **+3.98%** | 97,814 | 139 | 171 | +0.055 / +1.741 ns | 50 MHz | **PASS** |
| **BL 256** (`OcelotReference256`) | 325,366 (125.5K / 199.9K) | — | 107,195 | 133 | 277 | +0.049 / +0.094 ns | 50 MHz | **PASS** |
| **CF 256** (`U50CacheFlexVLEN256`) | 334,373 (185.0K / 149.4K) | **+2.77%** | 111,595 | 139 | 277 | +0.055 / +1.319 ns | 50 MHz | **PASS** |
| **BL 512** (`U50CacheBaselineVLEN512`) | 490,330 (222.7K / 267.6K) | — | 134,603 | 133 | 489 | +0.018 / +0.326 ns | 50 MHz | **PASS** |
| **CF 512** (`U50CacheFlexVLEN512`) | 501,271 (234.0K / 267.3K) | **+2.23%** | 140,302 | 139 | 489 | +0.017 / +0.418 ns | 50 MHz | **PASS** |

- **Area Overhead:** Only **+2.23% to +3.98% LUTs**, **+6 BRAMs**, and **0 extra DSPs** for full CacheFlex hardware SPM + dual-LSQ support.
- **`VLEN = 1024 & 2048`:** Qualified end-to-end in Verilator RTL + RV64 Linux 6.2 simulation (`PASS`), but exceed physical XCU50 LUT capacity (`841K–851K` LUTs vs. `704K` dynamic region for `VLEN=1024`; `1.82M–1.83M` vs. `871,680` total device LUTs for `VLEN=2048`).

### 2. On-Card Silicon Validation & RV64 Linux 6.2 Kernel Speedups

- **Bare-Metal G5 On-Card Suite (`VLEN = 128, 256, 512`, BL & CF):** **312 / 312 PASS** (`207/207` on `128 & 256`; `105/105` on `512`, 0 FAIL) + **9 / 9 PASS** live RV64 Linux 6.2 boot & `/dev/cacheflex` handoff across all 6 bitstreams.
- **OPV-Fixed `r7` Physical Alveo U50 Runs (`u50-linux-20261230-r14`, zero silicon hangs):**
  - Preflight (`U50-B01..B08`): **8 / 8 PASS**
  - `VLEN = 128 & 256` BL+CF session: **42 / 42 PASS, 0 FAIL** (`U50-LNX-04/cf` 71/71 checks, 100% bitwise BL == CF inside RV64 Linux 6.2).
  - `VLEN = 512` BL+CF inside RV64 Linux 6.2 (`U50-LNX-04`): **100% PASS** (`71/71` + `12/12` checks, 0 bitwise mismatches).
  - **Measured Warm `core_cycles` Speedups on Real Alveo U50 Silicon (`VLEN = 512`, 50 MHz, inside RV64 Linux 6.2):**

| Workload (FP16 inside RV64 Linux 6.2) | CacheFlex vs. RVV Baseline Speedup |
|---|---:|
| `gemm_W1` | **1.227×** |
| `gemm_W2` | **1.213×** |
| `gemm_W3` | **1.212×** |
| `gemm_W4` | **1.211×** |
| `gemm_W7` | **1.203×** |
| `gemm_W5` | **1.199×** |
| `attn_A256H2` (FlashAttention) | **1.154×** |
| `gemm_W6` | **1.089×** |
| `attn_A256H2_fused` | **1.082×** |
| `attn_A2048_fused` | **1.031×** |

*(Note: One archived `U50-LNX-05` sweep run on `CF 512` is preserved verbatim as `FAIL` due to a pre-fix console ring-buffer line smudge while the guest itself passed `10/10` and exited `0`; the host console NUL/line-scanning fix landed in `TASK-82` and is ready for card re-run. See [results/phase4/README.md](results/phase4/README.md) and [fpga/u50/evidence/readiness_matrix.json](fpga/u50/evidence/readiness_matrix.json) for full, unedited receipts.)*

---

## How It Was Built & Tested

### Multi-Engine SOLACE Development Methodology
Every change in this repository went through SOLACE's spec-driven, multi-agent coordination pipeline:
1. **Formal Spec & Contract First:** Nine authoritative specifications under [`specs_cacheflex/`](specs_cacheflex/) drive machine-generated C headers, Scala constants, assembly tables, and JSON receipt schemas (`contracts/gen_contracts.py --check`).
2. **Cross-Engine Implementation & Review:** Workers on **Gemini 4 Neon**, **Claude Opus 5.6 / 5.5**, **Claude Fable 5.2**, and **Codex (`gpt-6.2-sol`)** implemented isolated vertical slices in Git worktrees, with independent cross-engine code & spec reviews and strict landing gates.
3. **7-Stage Automated Verification Gate (`scripts/check_*.sh`):**
   - `scripts/check_contracts.sh` — Zero-drift generated headers/Scala/JSON schemas, ISA conflict audit, and 251 contract & receipt schema tests.
   - `scripts/check_oracle.sh` — Architectural golden model, flat/LSQ-TLM ordering models (`CD-012`), `V-001..V-025`, `O-01..O-12`, and seeded differential fuzzing.
   - `scripts/check_sw.sh` — RISC-V RV64/RVV + CacheFlex intrinsic runtime (`sw/`) and FP16 GEMM / FlashAttention kernels.
   - `scripts/check_rtl.sh` — Verilator RTL simulation of Ocelot Baseline & CacheFlex across `VLEN = 128..2048` (including `vstart != 0`, PTW/LSU interlock, and `OCELOT-RESERVED-OPV` decode-trap fixes in `3rdparty/chipyard/generators/boom`).
   - `scripts/check_linux.sh` — OpenSBI + RV64 Linux 6.2 boot stack, `/dev/cacheflex` kernel module, context-switch save/restore, and `LNX-T01..T14` user-space tests.
   - `scripts/check_host_sw.sh` — C host control library (`host/`), XRT/PCIe CLI (`u50-info`, `u50-load`, `u50-run`), stalled-heartbeat hang detector, and NUL-safe console scanner.
   - `scripts/check_fpga.sh` — Alveo U50 shell Verilator testbenches, Vivado/Vitis `BUILD-06/07a/07b` timing sign-off, Pin-J18 `HBM_CATTRIP_LS` audits, bundle integrity, and archived physical board receipts.

---

## Build & Coordination Analytics

| Metric | Value |
|---|---|
| **Wall-Clock Duration** | **12 days, 19 hours, 36 minutes** (`2026-12-18 17:08` → `2026-12-31 12:45 PST`, `307.6 h`) |
| **Milestones Landed** | **24 / 24** (`CLOSED` on `solace/integration`, merged cleanly to `main`) |
| **Git Output (`b73d6192..a01832da`)** | **547 commits** (+ 5 in `SZ330/chipyard`, + 7 in `SZ330/riscv-ocelot`) |
| **Core Source & Test Code** | **521 files changed, +142,240 / −124 LOC** (excluding archived receipts/evidence/audit records) |
| **Total Repo Delta (incl. Receipts)** | **11,609 files changed, +3,099,339 / −124 lines** |
| **Automated Validation Runs** | **767 PASS / 4 FAIL** (**99.5% pass rate**) |
| **SOLACE Control-Plane Volume** | **537 decisions** · **66 landed spec edits** · **24 merged changes** |
| **Total API-Equivalent Spend** | **$3,292.12** across **4.43B tokens** (`gemini-4-neon` $1,175.70 · `claude-opus-5-6` $917.10 · `claude-fable-5-2` $551.78 · `claude-opus-5-5` $537.55 · `gpt-6.2-sol` $106.09 · `claude-haiku-5-5` $3.89) |

---

## Repository Layout

```text
specs_cacheflex/          Authoritative specs (SPEC, ISA/ABI, MICROARCH, COMPILER, OS/LINUX, U50, VERIFICATION, BENCHMARK, BUILD_REPRO)
contracts/                Single-source interface registry, receipt validator, and generated C/Scala/JSON schemas
3rdparty/chipyard/        Pinned SZ330/chipyard (1dd8f128) + SZ330/riscv-ocelot BOOM/VPU RTL (9c464d57)
hw/cacheflex/             CacheFlex Chisel/Scala RTL overlay (BOOM CfUnit/SpmVecGen/LSU, L2 SpmEngine/CacheFlexSideband, CSRs, configs)
sw/                       CacheFlex runtime library, ISA intrinsics, and FP16 GEMM / FlashAttention kernels
linux/                    OpenSBI patches, RV64 Linux 6.2 config/patches, /dev/cacheflex driver, and guest test suite
host/                     C host control library and XRT/PCIe CLI tools (u50-info, u50-load, u50-run)
fpga/u50/                 Alveo U50 RTL shell, XDC/TCL Vivado+Vitis flows, Pin-J18 CATTRIP audit, and readiness_matrix.json
results/phase4/           Archived Vivado/Vitis r7 sign-offs and physical Alveo U50 on-card receipts
experiments/              Isolated 191-cell Arm SVE gem5 reference comparison harness
tests/                    Contract, oracle, compiler, RTL, Linux, host, and FPGA verification suites
scripts/                  7-stage check gates (check_contracts.sh .. check_fpga.sh)
```

---

## Authoritative Specifications (`specs_cacheflex/`)

- [`SPEC.md`](specs_cacheflex/SPEC.md) — System objectives, governance, ascending VLEN roadmap, and stage gates (`G0`–`G6`)
- [`ISA_ABI_SPEC.md`](specs_cacheflex/ISA_ABI_SPEC.md) — Seven CacheFlex instructions, strict decode/CSR/Sv39/PMP/`vstart`/`vl=0` semantics, runtime ABI, and `/dev/cacheflex` Linux UAPI
- [`MICROARCH_HW_SPEC.md`](specs_cacheflex/MICROARCH_HW_SPEC.md) — Ocelot readiness, non-allocating outer bypass, full-line SPM datapath, dual-LSQ ordering, and L2/PTW concurrency safety
- [`COMPILER_SW_SPEC.md`](specs_cacheflex/COMPILER_SW_SPEC.md) — RV64/RVV + CacheFlex toolchain, backend separation, and FP16 GEMM/attention kernels
- [`OS_LINUX_SPEC.md`](specs_cacheflex/OS_LINUX_SPEC.md) — Boot ROM/monitor, context-switch protocol, and mandatory RV64 Linux + `/dev/cacheflex`
- [`U50_FPGA_HOST_SPEC.md`](specs_cacheflex/U50_FPGA_HOST_SPEC.md) — Alveo U50/U50LV SKU, per-SLR budgets, `HBM_CATTRIP_LS` safety, host register ABI, and XRT/PCIe CLI
- [`VERIFICATION_SPEC.md`](specs_cacheflex/VERIFICATION_SPEC.md) — Oracles, `V-001..V-025`, `O-01..O-12`, and `RESULT_SCHEMA`
- [`BENCHMARK_PERF_SPEC.md`](specs_cacheflex/BENCHMARK_PERF_SPEC.md) — 156-cell L2 grid, W1–W7 GEMM, workload fidelity guardrails, and isolated 191-cell Arm SVE gem5 reference
- [`BUILD_REPRO_SPEC.md`](specs_cacheflex/BUILD_REPRO_SPEC.md) — Pinned `SZ330` submodule contract, build products, host toolchains, and bounded-parallelism rules

## Quick Verification

```bash
# Clone with pinned Chipyard + Ocelot submodules
git clone --recursive git@github.com:SZ330/cacheflex-rtl.git
cd cacheflex-rtl

# Run contracts, oracle, host software, and FPGA receipt verification suites
./scripts/check_contracts.sh
./scripts/check_oracle.sh
./scripts/check_host_sw.sh
./scripts/check_fpga.sh
```
