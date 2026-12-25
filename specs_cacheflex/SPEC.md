# SPEC.md — CacheFlex Full-Stack Architecture, Gates, and Governance

**Version:** 3.0 (Consolidated, Reconciled Single-Run Specification)
**Authoritative Implementation Sources:**
- SoC framework: `https://github.com/SZ330/chipyard` (`3rdparty/chipyard`, canonical CPU at `3rdparty/chipyard/generators/boom`)
- CPU reference mirror: `https://github.com/SZ330/riscv-ocelot` (`3rdparty/riscv-ocelot`, read-only reference; sync on release)
- Arm reference artifact: `https://github.com/SZ330/cacheflex-ae` (`3rdparty/cacheflex-ae`)
- Target FPGA card: **AMD Alveo U50 production** (`A-U50-P00G-PQ-G` / `XCU50-FSVH2104-2-E`, or `A-U50-P00G-LV-G` / `XCU50-FSVH2104-2LV-E` if physically present; SKU must be verified before on-card runs)

---

## 1. Objective & Scope Boundaries

Specify, implement, and validate a full-stack RISC-V/RVV hardware-software co-design for **CacheFlex** (dynamic private-L2 way repurposing into a thread-private scratchpad with a dedicated SPM LSQ and coherent regular-memory bridges) on **Ocelot (BOOMv3 + RVV)** inside **Chipyard**, targeting both RTL simulation and **AMD Alveo U50** deployment:

1. **Assess & qualify Ocelot/Chipyard** across ascending architectural vector widths **`VLEN = 128 → 256 → 512 → 1024 → 2048` bits** (`128` and `256` are mandatory diagnostic bring-up widths; `512`, `1024`, and `2048` are the three research target widths).
2. **Design, implement, and verify CacheFlex** across ISA/ABI, Ocelot microarchitecture/L2 RTL, compiler/assembler/intrinsics, guest runtime, and bare-metal + Linux workloads (FP16 GEMM W1–W7, fused/unfused attention, and standalone L2 microbenchmarks).
3. **Boot and qualify RV64 Linux on the Ocelot guest CPU** (normal L2, CF-disabled, CF-enabled single-task, and fully preemptive multi-task Linux+CacheFlex). Linux boot and Linux+CacheFlex are **mandatory end targets**, never optional extensions. Host x86 Linux running XRT never counts as guest Linux.
4. **Deploy and measure on AMD Alveo U50** (host XRT/PCIe loader, HBM2 interconnect, CATTRIP/thermal safety, synthesis/timing/bitstream, and paired BL-vs-CF on-card runs) where physical FPGA/EDA tooling is available.
5. **Independently reproduce the 191-cell Arm SVE/gem5 reference suite** from `3rdparty/cacheflex-ae` as a strictly separate baseline (`REFERENCE_REPRODUCTION`), never conflated with RISC-V/U50 measurements (`PROJECT_EXTENSION`).

**Strict non-equivalence rules:**
- No multi-core scaling claim, no 2.5 GHz ASIC clock claim on FPGA, and no 12 nm ASIC area/energy number copied onto U50.
- Never collapse `rtl_sim`, `fpga_synthesis`, `fpga_placed_routed`, `fpga_hardware_emulation`, `u50_board`, and `arm_reference_gem5`. A simulation pass never satisfies a board gate; a narrower VLEN pass never substitutes for a wider VLEN.

---

## 2. Approval, Autonomy, and Decision Governance

This project supports **both human-in-the-loop and fully autonomous execution**:

- **Approval authority:** Anywhere these specifications require approval or contract freeze (e.g., custom RISC-V opcodes, CSR addresses, L2 topology decision, narrow sub-slot semantics, Linux UAPI ioctl numbers, FP16 tolerances, or architectural deviations), approval may be granted by **either a human owner OR a designated review/architecture agent** (e.g., SOLACE Manager + independent Reviewer sign-off), recorded as a versioned, immutable decision artifact with technical rationale and verification evidence.
- **Routine engineering decisions:** Made autonomously by implementing agents provided they remain consistent with frozen interface contracts and domain specs.
- **Interface freeze before fan-out:** Shared cross-stack values (opcodes, CSRs, memory maps, register offsets, UAPI structs, tolerances) must be frozen into a single versioned machine-readable interface registry in **Phase 0** and ratified by human or review-agent approval before dependent RTL, compiler, OS, and host tasks consume them.
- **Honest status reporting (`SYS-08`) & no silent scope reduction:** Agents must never silently weaken a requirement, substitute a narrower VLEN, drop failed cells, scope out mandatory architectural requirements (`vstart != 0`, Sv39/PMP translation, non-allocating `spm_cp`, L2 coherence on `preserve` spill, or randomized differential fuzzing), or fabricate `PASS` when tooling/hardware is absent. Use `PASS`, `FAIL`, `BLOCKED`, `UNSUPPORTED`, or `NOT_RUN` strictly per `VERIFICATION_SPEC.md`.
- **Clean-room & host-safety discipline:** Workers must remain strictly inside this repository, its pinned submodules, and standard host EDA toolchains—never reading or borrowing files, Makefiles, or git objects from sibling experiment repositories. Heavy builds (`sbt`, Verilator C++ compile, Buildroot/Linux, Vivado) must cap per-job parallelism (e.g., `-j8` to `-j16` max, bounded `SBT_OPTS`, `TMPDIR` on `/data2`) so concurrent workers never exhaust host RAM, root-disk space, or process limits.

---

## 3. Authoritative Specification Map (9 Non-Overlapping Specs)

Every specification file in `specs_cacheflex/` has a single domain owner. There are no unlinked or superseded spec files.

| File | Domain | Authoritative Scope |
|---|---|---|
| `SPEC.md` | System | Objectives, governance, continuous phased roadmap, top-level requirements (`SYS-01..23`), stage gates (`G0..G6`) |
| `ISA_ABI_SPEC.md` | ISA & ABI | Seven CacheFlex ops, proposed opcodes/CSRs, narrow sub-slot contract, guest runtime ABI, Linux UAPI, interface registry (`ISA-*`, `ABI-*`, `IC-*`) |
| `MICROARCH_HW_SPEC.md` | Hardware & RTL | Ocelot readiness (`CPU-*`), Chipyard L2 (`InclusiveCache` vs private L2), dual-LSQ/bridge RTL (`HW-*`), memory/HBM map (`MEM-*`), 10-profile matrix (`CFG-*`) |
| `COMPILER_SW_SPEC.md` | Compiler & SW | RV64/RVV + CacheFlex toolchain (`CC-*`), backend separation (`BE-*`), FP16 GEMM/attention kernels & runtime (`SW-*`) |
| `OS_LINUX_SPEC.md` | OS, Linux & FW | Bare-metal boot ROM/monitor (`FW-*`), guest OS/SPM context switch (`OSK-*`, `OS-*`), mandatory RV64 Linux + `/dev/cacheflex` (`LNX-*`) |
| `U50_FPGA_HOST_SPEC.md` | FPGA & Host | Alveo U50/U50LV SKU, per-SLR budgets, CATTRIP/power safety (`BOARD-*`, `ALV-*`), host register map (`HREG-*`), host XRT/PCIe library & CLI (`HOST-*`) |
| `VERIFICATION_SPEC.md` | Verification | Oracles, directed/ordering suites (`V-*`, `O-*`), simulation (`SIM-*`), integration (`IT-*`), U50 board tests (`U50-*`), receipt contract (`RESULT_SCHEMA`) |
| `BENCHMARK_PERF_SPEC.md` | Perf & Reference | 156-cell L2 benchmark grid (`L2-REQ-*`, `L2-T*`), W1–W7 GEMM, 191-cell Arm gem5 reference suite, HW/SW co-design (`CD-*`), measurement protocol (`MET-*`) |
| `BUILD_REPRO_SPEC.md` | Build & Source | `SZ330` fork/submodule contract (`PLAT-*`, `TT-*`), build products/targets (`BUILD-*`, `REP-LNX-*`), provenance & evidence layout |

---

## 4. Progressive VLEN Qualification Sequence (`SYS-22`, `SYS-23`)
All hardware, RTL simulation, synthesis, place-and-route, physical U50, and guest Linux RVV/CacheFlex qualifications follow a **mandatory ascending VLEN order** independently within each stage and variant (BL before CF):

**`128 → 256 → 512 → 1024 → 2048` bits**

| Order | VLEN (bits) | `vlenb` (bytes) | FP16 elems (LMUL=1) | 64B SPM slots / full vec | Role |
|---:|---:|---:|---:|---:|---|
| 1 | 128 | 16 | 8 | 1/4 slot (sub-slot) | Mandatory initial diagnostic bring-up |
| 2 | 256 | 32 | 16 | 1/2 slot (sub-slot) | Second diagnostic & historical upstream width |
| 3 | 512 | 64 | 32 | 1 | Research target (Arm SVE `VL=4` width) |
| 4 | 1024 | 128 | 64 | 2 | Research target (Arm SVE `VL=8` width) |
| 5 | 2048 | 256 | 128 | 4 | Research target (Arm SVE `VL=16` width) |

- Advance to the next width only after the preceding width passes the required checks for the same stage, environment, and variant. If a width fails, diagnose, fix, rerun regressions, and requalify before advancing (or record an explicit `FAIL`/`BLOCKED`/`UNSUPPORTED` if physically infeasible, e.g., U50 routing at 2048).
  - **Versioned Owner Decision `DEC-SYS22-G5L-PARALLEL-2026-12-22` (Human-Approved Exception for `G5L-RTL`, signed off 2026-12-22 per §2 Approval Authority; mirrored as entry `R11` in `contracts/decision_log.md` and aligned in `contracts/interface_registry.json` `hardware_profiles.qualification_order` in the same landing commit):**
    - *Required 16-cell `G5L-RTL` scope per width (`linux_bl`, `rtl_sim`, `linux_guest`):* `LNX-T01`, `LNX-T02`, `LNX-T03`, the 11 `LNX-T04/*` normal-L2 workload cells (`LNX-T04/gemm_16x16x64`, `LNX-T04/gemm_W1_s64`, `LNX-T04/gemm_W2_s64`, `LNX-T04/gemm_W3_s64`, `LNX-T04/gemm_W4_s64`, `LNX-T04/gemm_W5_s64`, `LNX-T04/gemm_W6_s64`, `LNX-T04/gemm_W7_s64`, `LNX-T04/attention`, `LNX-T04/attention_fused`, `LNX-T04/l2bench`), `LNX-T15`, and `LNX-T16`. The remaining 10 matrix cells (`LNX-T10` as `LINUX_SCALAR_ONLY`; `LNX-T05..T09`, `LNX-T11..T12` needing Phase-2 CacheFlex RTL; `LNX-T13..T14` needing physical U50 hardware) MUST still be emitted as explicit `BLOCKED` receipts per `SYS-08`, and `LNX-T13..T14` remain mandatory PASS gates on physical U50 (`G5L-U50`/`G5C-U50`). Normal-L2 clean guest poweroff, zero kernel oops/panic/BUG/WARNING (HTIF console + dumped `printk` ring buffer `kernel_log.txt`), zero RTL assertions (`rtl_errors=0`), and simulation progress/stall/cycle/wall-timeout watchdog capture are covered across `LNX-T01..T03`/`T15`/`T16` and the simulator harness (`OS_LINUX_SPEC.md` §3 `LNX-012..014`).
    - *Two-step sequential diagnostic gate before parallel research widths:* All 16 `G5L-RTL` cells MUST first **PASS** at `VLEN=128` (`results/phase3/vlen_128/qualification.details.json`) before launching `VLEN=256`, and all 16 `G5L-RTL` cells MUST then **PASS** at `VLEN=256` (`results/phase3/vlen_256/qualification.details.json`) before launching any of `512`, `1024`, or `2048`. Only after both `128` and `256` have sequentially passed all 16 `G5L-RTL` cells may `512`, `1024`, and `2048` run **concurrently in parallel** (3 Verilator processes total).
    - *Provenance, rationale & verification evidence (`SPEC.md` §2):* Each research width MUST run its unmodified Phase-1 BL simulator binary (`results/phase1/vlen_{512,1024,2048}/build_receipt.json`), execute all 16 `G5L-RTL` cells, record both `VLEN=128` and `VLEN=256` 16/16 `PASS` prerequisites in its `<run-dir>/sequence.json`, and emit independent `RESULT_SCHEMA`-validated receipts before finalizing cross-width aggregates (`summarize.py`). If any of `512/1024/2048` fails, diagnose, fix, and requalify per the standard rule. *Rationale:* `linux_bl` boots the identical pinned `LINUX_SCALAR_ONLY` guest bundle (`V` unadvertised in DTB, driver fail-closed `backend=none`) exercising only scalar RV64, Sv39, CLINT/PLIC, and normal-L2 paths on unmodified Phase-1 BL simulators; once `128` and `256` pass all 16 `G5L-RTL` cells sequentially, the three independent research-width simulators share no mutable state and parallel execution preserves identical per-width coverage and provenance while reducing wall time ~3×. *Evidence:* Phase-1 BL builds (`build_receipt.json`) and kernel-required **core-subset** receipts (`results/phase1/vlen_{128,256,512,1024,2048}/core_subset.json`: `772/772`, `772/772`, `756/756`, `737/737`, `724/724` core checks including `scalar` 11/11 `PASS` at all five widths; `DIAGNOSTIC_BRINGUP` at `128/256`, `FUNCTIONAL_SUBSET` at `512/1024/2048`) **PASSED** at all five widths while **full-RVV `G1` remains OPEN (`FAIL`)** at every width due to documented supplied-BL ext-tier RVV gaps and unfixed `vstart != 0` restart probes (`results/phase1/bl_qualification_report.md:11-12`, which is why `G5L-RTL` runs `LINUX_SCALAR_ONLY` with `LNX-T10` `BLOCKED`); Phase-3 `VLEN=128` passed 16/16 `G5L-RTL` cells (`results/phase3/vlen_128/qualification.json`, SHA-256 `aeb5e8080d3d9aae1d51a9824a2de63f13864caa05142a561acc437131b1a776`, 139,659,099 cycles, `rtl_errors=0`, 46,006.08 s wall); and the mandatory `results/phase3/vlen_256/qualification.details.json` 16/16 `PASS` gate is enforced before `512/1024/2048` launch. This exception applies strictly to `G5L-RTL` (`linux_bl`) and does not relax `SYS-22` for `G3` (`CF` RTL), `G5C-RTL` (`linux_cf_*`), or U50 board flows.
- `128` and `256` are mandatory diagnostic bring-up configurations, **not** substitutes for `512/1024/2048`. Extra performance runs at `128/256` are labeled `PROJECT_EXTENSION` and do not alter the 191-cell Arm reference suite or the 156-cell L2 grid.
- **Simulator-Revision Binding for `G5L-RTL` (`LINUX_SCALAR_ONLY`):** `G5L-RTL` scalar-only Linux boot receipts are bound to the Phase-1 BL simulator SHA recorded in their build receipt; a subsequent BL RTL change that alters behaviour only in cycles where an RVV vector memory operation is in flight (including edits to shared LSU logic that are inert when no vector memory operation is active, such as Boom commit `5ae92d94` in the `vstart != 0` vector-store fix series) does not invalidate passing `G5L-RTL` (`LINUX_SCALAR_ONLY`, `V` disabled) receipts and does not require a `G5L-RTL` rerun. `G5C-RTL` (RVV + CacheFlex Linux) MUST execute against the current CacheFlex + `vstart`-fixed RTL.
- RVV's runtime active element count `vl` is distinct from fixed architectural `VLEN`.

## 5. Continuous Single-Run Phased Execution Roadmap
To preserve unified cost tracking, decision lineage, and provenance in a **single continuous project run** (rather than resetting across disconnected waves), work executes in five dependency-ordered phases:

| Phase | Gates | Scope & Entry/Exit Criteria | Host Prerequisites |
|---|---|---|---|
| **Phase 0: Contract Freeze & Readiness** | `G0`, `G1` | Lock `SZ330` gitlinks; inspect `sifive-cache` (`InclusiveCache`) vs tile-private L2 and ratify L2 strategy; freeze ISA opcodes, CSRs, sub-slot 128/256 semantics, Linux UAPI, HBM map, and FP16 tolerances in versioned interface registry (human or review-agent ratified); audit host tools & Ocelot capabilities. | Local Git + Verilator/Chisel container |
| **Phase 1: Ocelot RVV Qualification** | `G1` | Independently qualify supplied `SZ330` Ocelot/Chipyard BL configs in ascending order `128 → 256 → 512 → 1024 → 2048`: scalar smoke, `vlenb`, FP16 arithmetic/FMA vs oracle, masks/tails/stripmining, vector memory backpressure, and precise vector traps. | Local Verilator/Chisel container |
| **Phase 2: CacheFlex RTL, Bare-Metal SW & Verification** | `G2`, `G3` | Implement CacheFlex ISA decode, CSRs, L2 way conversion (`X` state), SPM LSQ, dual-LSQ bridge coordinator, and counters; build compiler/assembler/intrinsics + bare-metal runtime + W1–W7 GEMM + attention + L2 microbenchmarks; pass `ISA-*`, `V-001..018`, `O-01..12`, `SIM-*`, `L2-*` in RTL sim ascending `128 → 2048`. | Local Verilator/Chisel + RISC-V toolchain |
| **Phase 3: Mandatory Guest RV64 Linux + CacheFlex (RTL)** | `G5L-RTL`, `G5C-RTL` | Reuse/verify Chipyard FireMarshal/Buildroot + OpenSBI + DTB + RV64 Linux kernel on Ocelot; boot to PID 1 (normal L2 → CF-disabled); implement `/dev/cacheflex` kernel driver + UAPI + scheduler/preemption/signal/teardown RVV+SPM context save/restore; pass all RTL-applicable cells of `LNX-T01..T16` (the 16 `G5L-RTL` cells for normal-L2 Linux; `LNX-T01..T12`, `LNX-T07b` per `OS_LINUX_SPEC.md` §3 `LNX-OVL-01`, `T15`, `T16` & paired BL/CF workloads for `G5C-RTL`) while emitting explicit `BLOCKED` receipts for board-only U50 cells (`LNX-T13`/`LNX-T14`, mandatory PASS on U50 under `G5L-U50`/`G5C-U50`), ascending `128 → 2048` per §4 `SYS-22` (including `DEC-SYS22-G5L-PARALLEL-2026-12-22` allowing `G5L-RTL` parallel `512/1024/2048` after `128` and `256` sequentially pass all 16 `G5L-RTL` cells). | Local Verilator + Linux cross-toolchain |
| **Phase 4: Alveo U50 FPGA Deployment & Arm gem5 Reference** | `G4`, `G5`, `G5L-U50`, `G5C-U50`, `G6` | Execute U50 synthesis, SLR timing closure, CATTRIP/power checks, XRT/PCIe host loader, on-card bare-metal & Linux BL-vs-CF benchmarks (156-cell L2 grid + W1–W7 + attention), and independent 191-cell Arm SVE gem5 reproduction in `3rdparty/cacheflex-ae`. Tasks lacking Vivado/Vitis/U50/gem5 on the current host must cleanly report `BLOCKED` without stalling Phases 0–3. | Vivado/Vitis/XRT + Alveo U50 host; Arm/gem5 host |

## 6. Top-Level System Requirements (`SYS-01` – `SYS-23`)
- `SYS-01` Record exact CPU RTL revision, ISA extensions, vector datapath, OoO behavior, cache topology, board/device/tool versions, and gaps in a readiness matrix.
- `SYS-02` Freeze a versioned ISA/ABI contract for the seven CacheFlex instructions and CSRs, ratified by human or review-agent approval before cross-stack implementation.
- `SYS-03` Provide conventional-cache baseline (BL) and CacheFlex/SPM (CF) variants running identical FP16 workloads with independent numerical correctness references before interpreting performance.
- `SYS-04` Support VLEN=512, 1024, and 2048 in source, emulation, RTL, and U50 FPGA flows (plus diagnostic 128 and 256 per `SYS-22`), or explicitly mark each unsupported stage with evidence.
- `SYS-05` Verify SPM owner isolation, lazy slot conversion, dirty eviction, cross-domain RAW/WAW/WAR ordering, squash, precise exceptions, post-retirement bridge completion, and context switches.
- `SYS-06` Keep the 191 canonical Arm reference gem5 cells (`21` capacity + `42` GEMM + `12` alternatives + `108` layer + `8` attention) fixed; place 1024-bit Arm extensions and RVV/U50 research/extra-perf results under `extensions/` as `PROJECT_EXTENSION` (with `128/256` diagnostic bring-up qualification runs classified `DIAGNOSTIC_BRINGUP` per `SYS-23` and `VERIFICATION_SPEC.md` §6).
- `SYS-07` Maintain end-to-end provenance per experiment: SHAs, config, VLEN, shape, tiling, variant, binary/input/output hashes, commands, logs, stats, clock, and environment.
- `SYS-08` Enforce explicit `PASS | FAIL | BLOCKED | UNSUPPORTED | NOT_RUN` labels; never alter approved specs silently, shrink VLEN, or drop failed cells.
- `SYS-09` Store human-readable summaries separately from immutable raw artifacts; base architectural deviations on supporting evidence and explicit human or review-agent approval.
- `SYS-10` Track `3rdparty/chipyard` (`SZ330/chipyard`) and `3rdparty/riscv-ocelot` (`SZ330/riscv-ocelot`, read-only reference) as pinned parent Git submodules, with `3rdparty/chipyard/generators/boom` as the single canonical Chipyard CPU build source.
- `SYS-11` Establish reproducible conventional RVV execution starting at `VLEN=128` then `256` on the supplied `SZ330` forks before wider/CacheFlex claims; never infer support from parameter names alone.
- `SYS-12` Explicitly design, verify, and measure precise vector/bridge exceptions, OVI/PNR/ROB commit ordering, and private-L2 topology before claiming CacheFlex mechanism equivalence.
- `SYS-13` Target AMD Alveo U50 (`A-U50-P00G-PQ-G` or verified `LV` SKU); prove device identity, `HBM_CATTRIP_LS` safety, PCIe/HBM access, 75 W cooling, and timing closure before on-card tests.
- `SYS-14` Provide a versioned PCIe host-to-RISC-V control/data interface. Bare-metal on-card execution is the first U50 runtime milestone; guest Linux boot and protected CacheFlex Linux are mandatory end targets.
- `SYS-15` Strictly separate `u50_board`, `fpga_hardware_emulation`, `fpga_placed_routed`, `fpga_synthesis`, `rtl_sim`, `isa_model`, `arm_reference_gem5`, and `build_only`.
- `SYS-16` Account for exact U50 device variant, HBM2 32-PC subsystem, SLR0/SLR1 crossings, XRT/Vivado/Vitis compatibility, thermal protection, and deployed shell version.
- `SYS-17` Build and boot a real RV64 Linux kernel (Image + initramfs/PID 1 + DTB + OpenSBI + timer/IRQ/MMU/console) on the selected Ocelot/Chipyard SoC, first normal L2, then with CacheFlex RTL present and enabled.
- `SYS-18` Deliver Linux CacheFlex integration: privileged kernel allocation, versioned userspace UAPI (`/dev/cacheflex`), precise RVV/SPM exception handling, scheduler context save/restore, isolation, teardown cleanup, and paired BL/CF GEMM/attention/L2 workloads.
- `SYS-19` Develop and test the OS and compiler as full co-design products; scalar-only Linux boot is an intermediate milestone (`LINUX_SCALAR_ONLY`), never final Linux+CacheFlex completion.
  - **Milestone Ownership (`G5L-RTL` vs. `G5C-RTL`):** When `G5L-RTL` executes in parallel with Phase-2 CacheFlex RTL, the initial Phase-3 Linux boot/driver work item (`Phase3-Linux-Boot-Stack`) owns `G5L-RTL` (`LINUX_SCALAR_ONLY` boot + `/dev/cacheflex` kernel driver/UAPI/rootfs software stack), while the downstream Phase-3 Linux+CacheFlex RTL integration work item (`Phase3-Linux-CF-RTL`, depending on both `G5L-RTL` and landed Phase-2 CacheFlex + `vstart`-fixed RTL) owns `scripts/flows/rtl_linux.sh` (`rtl-linux-{128,256,512,1024,2048}`) and the `G5C-RTL` runs.
- `SYS-20` Independently measure conventional L2 vs CacheFlex L2/SPM performance using the 156-cell protocol in `BENCHMARK_PERF_SPEC.md` preserving the same physical private-L2 SRAM.
- `SYS-21` Use `SZ330/chipyard` and `SZ330/riscv-ocelot` as authoritative implementation sources, preserving existing corrective work while independently revalidating all claims.
- `SYS-22` Enforce the ascending VLEN qualification sequence `128 → 256 → 512 → 1024 → 2048` independently per stage and variant (BL before CF), subject strictly to the human-approved `G5L-RTL` parallel `512/1024/2048` exception after `128` and `256` sequentially pass all 16 `G5L-RTL` cells defined in §4 (`DEC-SYS22-G5L-PARALLEL-2026-12-22`).
- `SYS-23` Preserve the three research target widths (`512/1024/2048`), six research BL/CF profiles, 191-cell Arm reference suite, and 156-cell L2 grid unchanged; classify `128/256` diagnostic bring-up qualification runs as `DIAGNOSTIC_BRINGUP` (or `PROJECT_EXTENSION` for extra perf) and `512/1024/2048` RVV/U50 runs as `PROJECT_EXTENSION`.

## 7. Stage Gates (`G0` – `G6`)

| Gate | Requirement | Mandatory Evidence | Scope |
|---|---|---|---|
| `G0` Source & Contract Lock | Pinned `SZ330` gitlinks + ratified Phase-0 interface registry (ISA, CSRs, L2 decision, UAPI, HBM map, tolerances) | Submodule SHAs, versioned registry, decision log | Setup |
| `G1` CPU & Platform Readiness | Ocelot RVV qualified `128 → 2048` (BL), U50/tool preflight recorded, L2 & exception feasibility documented | Readiness matrix, per-width `vlenb`/FP16/trap RTL logs, open blockers | Feasibility |
| `G2` ISA/ABI & Toolchain | Ratified opcodes/CSRs/ABI implemented in compiler/assembler/oracle; golden decode & privilege trap tests pass | Disassembly round-trip, oracle + RTL decode logs | ISA/SW |
| `G3` RTL Functional | CacheFlex L2 way reuse, non-allocating `spm_cp`, coherent `preserve` spill, Sv39/TLB/`sfence.vma`/PMP, full `vstart != 0` (unmasked+masked), SPM LSQ, dual-LSQ bridges (`O-01..12`), precise traps, `V-001..025` (incl. seeded differential fuzzer & IRQ stress), and bare-metal W1–W7/attention pass ascending `128 → 2048` | Directed/fuzzer/IRQ/assertion logs, coverage, counters | RTL HW |
| `G4` Reference Artifact | Unmodified 191-cell Arm SVE gem5 suite rerun from `3rdparty/cacheflex-ae` passes 5% comparator | 191 cell stats/checksums, comparator `PASSED` | Reference |
| `G5` U50 Bare-Metal Demo | U50 board preflight (`U50-B01..B08`), synthesis/timing/bitstream, host loader, and on-card BL/CF numerical tests pass | Card SKU/shell/bitstream SHAs, timing/SLR reports, board logs | FPGA HW |
| `G5L` Guest Linux Boot | Real RV64 Linux reaches PID 1 and runs user ELF on Ocelot (normal L2), verified separately in RTL (`G5L-RTL`) and U50 (`G5L-U50`) | Kernel/SBI/DTB/initramfs SHAs, full boot & user ELF logs | Linux BL |
| `G5C` Linux + CacheFlex | `/dev/cacheflex` driver/UAPI, two-task preemption, precise RVV+SPM traps, paired BL/CF workloads in RTL (`G5C-RTL`) and U50 (`G5C-U50`) | Isolation/fault/preemption receipts, paired BL/CF counters | Linux CF |
| `G6` Cross-Platform Analysis | L2 156-cell + W1–W7 + attention + power/area analysis with strict provenance & caveats | Raw repetitions, derived metrics, BL-vs-CF analysis | Research |

Each gate is an independently reportable milestone; later-gate environment blockers (e.g., missing physical U50 on a simulation-only host) never invalidate passed lower gates.
