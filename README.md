# CacheFlex on Ocelot + Alveo U50 (SOLACE Co-Design)

Full-stack hardware-software co-design for **CacheFlex** (dynamic private-L2 way repurposing into a thread-private scratchpad with dedicated SPM LSQ and coherent regular-memory bridges) on **Ocelot (BOOMv3 + RVV)** in **Chipyard**, targeting RTL simulation, mandatory RV64 guest **Linux + `/dev/cacheflex`**, and **AMD Alveo U50** FPGA deployment across ascending vector widths `VLEN = 128 → 256 → 512 → 1024 → 2048`.

## Authoritative Specifications (`specs_cacheflex/`)

- `SPEC.md` — System objectives, governance, ascending VLEN roadmap, and stage gates (`G0`–`G6`)
- `ISA_ABI_SPEC.md` — Seven CacheFlex instructions, strict decode/CSR/Sv39/PMP/`vstart`/`vl=0` semantics, runtime ABI, and `/dev/cacheflex` Linux UAPI
- `MICROARCH_HW_SPEC.md` — Ocelot readiness, non-allocating outer bypass, full-line SPM datapath, dual-LSQ ordering, and L2/PTW concurrency safety
- `COMPILER_SW_SPEC.md` — RV64/RVV + CacheFlex toolchain, backend separation, and FP16 GEMM/attention kernels
- `OS_LINUX_SPEC.md` — Boot ROM/monitor, context-switch protocol, and mandatory RV64 Linux + `/dev/cacheflex`
- `U50_FPGA_HOST_SPEC.md` — Alveo U50/U50LV SKU, per-SLR budgets, `HBM_CATTRIP_LS` safety, host register ABI, and XRT/PCIe CLI
- `VERIFICATION_SPEC.md` — Oracles, `V-001..V-025` (incl. `sfence.vma`, per-page PMP/`denied`, `vstart`, seeded differential fuzzer & IRQ stress), `O-01..O-12`, and `RESULT_SCHEMA`
- `BENCHMARK_PERF_SPEC.md` — 156-cell L2 grid, W1–W7 GEMM, workload fidelity guardrails, and isolated 191-cell Arm SVE gem5 reference
- `BUILD_REPRO_SPEC.md` — Pinned `SZ330` submodule contract, build products, host toolchains, and bounded-parallelism rules

## Domain Checks (`scripts/check_*.sh`)

`contracts` → `check_contracts.sh`, `verif-oracle` → `check_oracle.sh`, `sw-compiler` → `check_sw.sh`, `rtl-sim` → `check_rtl.sh`, `linux-os` → `check_linux.sh`, `host-sw` → `check_host_sw.sh`, `fpga-u50` → `check_fpga.sh` (ids as configured in `.solace/coordination.json`).

## SOLACE Multi-Engine Coordination (`.solace/coordination.json`)

- **Manager & Policy Agent:** Antigravity (`gemini-4-neon`, `high` effort)
- **Implementation Workers (Coders):** Claude Code (`claude-opus-5-5`, `xhigh` effort, Fable 5.2 advisor)
- **Verification & Audit Workers:** Antigravity (`gemini-4-neon`, `high`) and Codex (`gpt-6.2-sol`, `high`)
- **Independent Code & Spec Review:** Codex (`gpt-6.2-sol`, `high`)
