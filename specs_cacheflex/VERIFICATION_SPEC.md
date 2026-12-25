# VERIFICATION_SPEC.md — Oracles, RTL/Sim/Integration/U50 Test Suites & Result Receipt Schema

**Scope:** Authoritative verification methodology, independent oracles, directed/randomized RTL and dual-LSQ ordering tests, simulation rules, cross-stack integration gates, physical U50 acceptance tests, and the machine-readable `RESULT_SCHEMA` receipt contract.

---

## 1. Independent Oracles & Verification Principles
No specification, elaboration, synthesis, or figure constitutes functional proof. Maintain four independent oracle layers:
1. **Architectural Instruction Reference Model (`SIM-003`):** Standalone sequential interpreter/TLM modeling all seven CacheFlex instructions, 64 B slots, sub-slot 128/256 byte-enables, owner/bounds checks, lazy conversion, bridge ordering, and zero-effect-on-fault traps—independently tested against hand-calculated vectors.
2. **Numerical Oracle:** Independent FP32/FP64 scalar FP16 GEMM/attention reference reporting `atol`, guarded `rtol`, norm error, NaN/Inf count, and SHA-256 against Phase-0 ratified tolerances (`COMPILER_SW_SPEC.md` §3). Canonical oracle FP16 inputs draw from a single `splitmix64(seed)` stream -> uniform in configured range -> round-to-nearest-even FP16 in row-major `A -> B` order for GEMM and `Q -> K -> V` order for attention (`cforacle.numerics.gen_fp16`); canonical attention computes `softmax(Q K^T * 1/sqrt(head_dim)) V` in FP64 on `[heads][tokens][head_dim]` row-major tensors (non-causal unless explicitly stated).
3. **Memory-Order Scoreboard (`SIM-006`):** Address-keyed transaction history across regular LSU, SPM LSQ, ROB/PNR, vector regfile, L2 `X`/owner tags, AXI/TileLink, and host DMA.
4. **Arm Reference Comparator (`SIM-004`):** Unmodified `3rdparty/cacheflex-ae` 5% JSON comparator + `CHECKSUM_LOGICAL*` receipts for the 191-cell Arm gem5 suite only.

All width-dependent verification runs in **ascending VLEN order `128 → 256 → 512 → 1024 → 2048`** independently within each stage and variant (BL before CF), subject strictly to the human-approved `G5L-RTL` parallel `512/1024/2048` exception after `128` and `256` sequentially pass all 16 `G5L-RTL` cells defined in `SPEC.md` §4 (`SYS-22`, `DEC-SYS22-G5L-PARALLEL-2026-12-22`).

## 2. Directed ISA, Safety & Randomized Fuzzer Suite (`V-001` – `V-025`)

| ID | Stimulus | Required Observable Result |
|---|---|---|
| `V-001` | Legal & illegal SPM way bitmaps | Only selected ways change; illegal bitmap traps atomically |
| `V-002` | `spm_st` → `spm_ld` at each width (`128 → 2048`) | Exact bytes (`16/32/64/128/256 B`), unaffected sub-slot bytes preserved; bypasses regular TLB/tag |
| `V-003` | Last legal slot & upper-bound crossing | Last slot passes; crossing traps with zero partial write |
| `V-004` | Multi-slot (`1/2/4` slots) & bank boundaries under stalls | Exact concatenation & byte order; no truncation |
| `V-005` | First SPM touch on clean L2 line | Clean victim invalidated; slot acquires `X` state + owner |
| `V-006` | First SPM touch on dirty L2 line | Dirty victim coherently written back once before takeover |
| `V-007` | Normal cache traffic while SPM ways active | Conventional tag/coherence/replacement unaffected |
| `V-008` | `spm_cp` from L1 hit, L2 hit, and full HBM/DRAM miss | Newest coherent value copied; source non-allocating/non-destructive |
| `V-009` | `spm_wb` to normal memory incl. cached copies | Coherent write visible on ack; matches SPM source |
| `V-010` | User mode executes `spm_config`/`allocate`/`deallocate` | Privilege trap; zero management state change |
| `V-011` | Faulting regular VA in `spm_cp`/`spm_wb` | Precise trap; zero architectural destination effect |
| `V-012` | Branch mispredict or exception squashes bridge | Zero destination side effect; no leaked metadata |
| `V-013` | Repeated alloc/dealloc & same-way reuse | No stale owner data or residual `X` state in cache mode |
| `V-014` | Variable latency & bus backpressure | No drop, duplication, deadlock, or premature ack |
| `V-015` | Normal-cache vs SPM read bank contention | Arbitration matches configured port architecture |
| `V-016` | Thread preemption while bridge install pending | Drain/retained-state preserves old data & new isolation |
| `V-017` | Preserve (spill/fill) vs discard backing policy | Exact preservation or wipe; zero cross-owner leak |
| `V-018` | Scalar/non-SPM workload with CacheFlex idle | Identical results; zero spurious SPM counters |
| `V-019` | Sv39 VA remap / permission revoke + `sfence.vma` on bridges | Second `spm_cp`/`spm_wb` observes new PA or faults (zero stale PTE reuse) |
| `V-020` | Intermediate-page PMP fault, 64-bit wrap check (exclusive end `2^64` passes wrap check alone; wraps when `ptr + m*64 KiB > 2^64`), partial dealloc & TL `denied`/`corrupt` | Exact per-4KiB-page check on deallocated ways only; precise `BACKING_PMP_WRAP` on misalignment/PMP/PMA/wrap (`ptr + m*64 KiB > 2^64`) and `BUS_DENIED_CORRUPT` on TL `denied`/`corrupt` |
| `V-021` | `spm_cp` non-allocation proof & `spm_deallocate(preserve)` cached-L2 coherence | `spm_cp` miss causes zero normal-L2 evictions; normal L2 read after `preserve` spill sees newest spilled data |
| `V-022` | `vstart != 0` (`vstart*SEW >= 32 B`, unmasked + masked), masked & unmasked sub-64-bit `vsse` restarts with byte stride `-(EEW/8)` and `0 < vstart < vl-1` at every width, plus masked & unmasked `vsseg`, adjacent descending `vssseg` (byte stride `-(nf*EEW/8)`), and adjacent descending `vsse` (byte stride `-(EEW/8)`) restarts with `0 < vstart < vl` and `nf*vl > 256` at each `VLEN >= 512` (all on both BL and CF), plus `vl == 0` fault parity | Exact resume and store data/order with zero VPU hang on BL and CF across all required shapes and widths; consistent bounds/alignment trap at `vl == 0` matching oracle |
| `V-023` | Strict CSR/decode (`spm_ctl.faults` W1C, unused `rs2`, `csrrs`/`csrrc`, 64b `mtval`/`stval`, `medeleg`) | SW `1` write cannot forge fault; non-zero `rs2`/reserved traps; exact RMW, `mtval`/`stval`, `mepc`, S-mode delegation |
| `V-024` | Concurrent L2 directory-bypass (`tohost`/normal misses vs SPM) & Sv39 BOOM PTW/vector-LSU stress | Zero MSHR/directory race, zero PTW/LSU deadlock across stress seeds |
| `V-025` | Seeded randomized differential fuzzer (`cf_fuzz`) + cache-hammer + timer-IRQ preemption | Multi-seed random op streams (`alloc`/`dealloc`/`cp`/`wb`/`ld`/`st`, masks, tails, `vstart`, IRQs) match sequential oracle identically across all widths |

Run both directed and seeded randomized variants; exercise at least `V-002/003/004/008/009/011/012/014/016/019/020/021/022/023/024/025` across all 5 widths (`128 → 2048`).

---

## 3. Cross-Domain Dual-LSQ Memory Ordering Suite (`O-01` – `O-12`)
Mandatory for `CACHEFLEX_MECHANISM_EQUIVALENT` (mark `BLOCKED` if OoO dual-LSQ is unimplemented rather than substituting software-serial tests). Transaction-level/scoreboard self-qualification of `O-01..O-12` (`environment = isa_model`) MUST use `test_id = "SIM-006"` with `cell_id = "O-xx/..."` (e.g., `"O-01/tlm/vlen512"`) and never claims `CACHEFLEX_MECHANISM_EQUIVALENT`; `test_id = "O-01".."O-12"` receipts are reserved strictly for the hardware RTL dual-LSQ:

| ID | Older Event → Newer Event | Required Ordering Invariant |
|---|---|---|
| `O-01` | Ordinary store `A` → `spm_cp(A → a)` | Copy reads newest legally ordered `A` |
| `O-02` | Pending `spm_cp(A → a)` → `spm_ld(a)` (RAW) | Younger load holds/replays until install; never reads stale `a` |
| `O-03` | Pending `spm_cp(A → a)` → `spm_st(a)` (WAW) | Younger store ordered behind pending install |
| `O-04` | Older regular load → `spm_cp` (WAR) | Commit-gated destination cannot precede older retirement |
| `O-05` | `spm_st(a)` → `spm_wb(a → A)` | Writeback captures ordered SPM value |
| `O-06` | Pending `spm_wb(a → A)` → load `A` (RAW) | Blocks until coherent install; no placeholder forwarding |
| `O-07` | Pending `spm_wb(a → A)` → store `A` (WAW) | Newer coherent store ordered behind install |
| `O-08` | `spm_wb(a → A)` → younger `spm_st(a)` (WAR) | Source `a` captured before overwrite |
| `O-09` | Bridge on `(a, A)` + unrelated `(b, B)` | Unrelated accesses progress without false global stall: over >= 8 interleaved rounds, mean total completion time of (bridge then unrelated loads) <= mean(bridge) + mean(loads) - 0.5 * min(mean(bridge), mean(loads)) (mean hidden time >= 50% of shorter phase), AND a live hardware overlap counter confirms > 0 younger unrelated loads completed while a bridge was in flight |
| `O-10` | Retired-but-pending bridge → fence / context switch | If bridges may retire before data installation completes, retained destination records block fence, context-switch/preemption, and `spm_deallocate` completion until visible; implementations completing bridges by ROB retirement (reaching coherent destination visibility before or atomically on the retirement/commit event, consistent with `ISA_ABI_SPEC.md` §3 and `contracts/interface_registry.json:548`, reconciled with `ISA-10` scoping fence drains to older in-flight bridges and applicable retained records and mandatory block→squash→drain on context switch per `OS_LINUX_SPEC.md:23–25`) satisfy `O-10` (and identically `ISA-10` per `ISA_ABI_SPEC.md` §7) only with RTL evidence proving: (1) an RTL commit-order assertion/monitor verifies every successful bridge reaches coherent visibility by ROB retirement (before or atomically on commit, with zero retired-but-pending records), (2) directed RTL tests exercise fence and `spm_deallocate` boundaries after bridges, provide RTL monitor/counter evidence that a preemption/interrupt request actively overlapped an in-flight pending bridge installation (`V-016`) with coherent visibility and zero torn state across the boundary, AND include a directed fence case proving fence retirement proceeds without deadlock while a younger bridge is outstanding, and (3) live-wired `spm_status.PENDING_BRIDGES` (counting multiple outstanding in-flight—including younger—and any retained records per `contracts/interface_registry.json:1013–1017`, verified in RTL to count > 1 when multiple bridges are outstanding rather than a 1-bit busy flag) reads `0` at every quiesced retired boundary CSR read (with `O-09` proving non-serializing in-flight overlap) |
| `O-11` | Faulting/squashed bridge mid-multibeat transfer | Architectural destination unchanged |
| `O-12` | Multiple in-flight bridges with out-of-order source latency | Legal final state; no double completion or stale data |

- **Receipt Evidence Contract for `O-09`, `O-10`, and `ISA-10`:** Raw integer-counted evidence MUST be verified whenever (a) a hardware receipt has `status == "PASS"` with `test_id ∈ {"O-09", "O-10", "ISA-10"}`, OR (b) a composite hardware receipt of **any** overall `status` (including `BLOCKED` or `FAIL`, e.g., `TT-08`) credits `O-09`, `O-10`, or `ISA-10` as `PASS` (via `gates` or a subgate `status == "PASS"` under `correctness.orderings` / `correctness.gates`). `ISA-10` uses the identical `O-10` rule. Validators MUST recompute every bound from raw samples/counts (never trusting summary flags).
  - *Immutable pre-freeze receipts & concrete UTC cutoff (§6):* Historical immutable receipts emitted before the schema freeze cutoff **`timestamp_utc < 2026-12-23T00:00:00Z` (compared as parsed UTC instants, never lexical strings, because fractional seconds such as `2026-12-23T00:00:00.1Z` are permitted)** MUST NOT be mutated in place (`VERIFICATION_SPEC.md` §6, `BUILD_REPRO_SPEC.md` §4); for those pre-cutoff receipts only, validators MAY accept an equivalent raw-sample legacy subgate object (e.g., `correctness.gates["O-09"]` with `rtl_evidence` integer `value > 0` and `>= 8` raw `progress.rounds`) by recomputing the exact same integer bounds. For any hardware receipt carrying a `PASS` claim under (a) or (b) above with parsed UTC instant **`timestamp_utc >= 2026-12-23T00:00:00Z`** (and all newly emitted receipts / in-place reruns carrying such a `PASS` claim per §6 rerun invalidation), producers MUST emit and validators MUST strictly require the normative `correctness.orderings["O-09"|"O-10"]` layout below (receipts with no `O-09`/`O-10`/`ISA-10` `PASS` claim, such as a fully `BLOCKED` `TT-08` receipt, are unaffected).
  - *Normative layout (`correctness.orderings`, additional property on `correctness` under `RESULT_SCHEMA` §6):*
    - `O-09`: `{"progress": {"rounds": [{"bridge": int>0, "loads": int>0, "bridge_then_loads": int>0}, ...]} (>= 8 rounds, 2*(sum(bridge)+sum(loads)-sum(bridge_then_loads)) >= min(sum(bridge), sum(loads))), "hardware_evidence": {"counter": str, "value": int>0}}`.
    - `O-10`: `{"completion": "by_retirement" | "retained", "boundaries": {"fence"|"spm_deallocate"|"context_switch": {"count": int>0, "pending_at_request": int>=0 (<= count; >0 for "retained"), "undrained": 0}}, "pending_bridges": {"monitor": str, "max_observed": int>1, "quiesced_reads": int>0, "quiesced_nonzero": 0}}`; for `"by_retirement"`, MUST also include valid `O-09` evidence plus `"commit_order": {"monitor": str, "bridges": int>0, "visible_before_commit": int>=0, "visible_on_commit": int>=0 (sum == bridges), "retired_pending": 0, "violations": 0}`, `"fence_younger_bridge": {"case": str, "fences_retired": int>0, "younger_outstanding": int>0 (<= fences_retired), "deadlocks": 0}`, and `"preemption_overlap": {"case": str, "monitor": str, "requests": int>0, "overlapped_in_flight": int>0 (<= requests), "torn_state": 0}`.

## 4. Simulation, Linux & Cross-Stack Integration Gates (`SIM-*`, `V-LNX-*`, `IT-*`)
- **Simulation (`SIM-001` – `SIM-011`, `SIM-T01` – `SIM-T13`):**
  - `SIM-001..002` Qualify supplied `SZ330` Ocelot/Chipyard in RTL sim ascending `128 → 256 → 512 → 1024 → 2048` (BL then CF); elaboration alone is `build_only`, never functional `PASS`.
  - `SIM-003..005` Independent architectural SPM model; isolated 191-cell Arm gem5 tree; custom-op emulator validation if used.
  - `SIM-006..011` Scoreboards/monitors; random latency/backpressure/squash/preemption stress; liveness watchdog + exactly-once assertions; mid-multibeat 2048-bit trap check; host-register/firmware RTL tests; stable test catalog (`SIM-T01` RVV smoke, `SIM-T02` `vlenb`+FP16, `SIM-T03` mask/tail/trap, `SIM-T04` SPM roundtrip, `SIM-T05` dirty conversion, `SIM-T06` alias hazards, `SIM-T07` squashed/faulting zero-effect, `SIM-T08` two-owner isolation, `SIM-T09` randomized backpressure, `SIM-T10` host reg/FW protocol, `SIM-T11` BL/CF numeric equality, `SIM-T12` GEMM/attention sim, `SIM-T13` Arm gem5 comparator).
- **Linux Verification (`V-LNX-01..03`):** Boot RV64 Linux to PID 1 (`normal L2` → `CF-disabled` → `CF-enabled`) ascending `128 → 2048` in RTL and U50 (per `SPEC.md` §4 `SYS-22`, including `DEC-SYS22-G5L-PARALLEL-2026-12-22` allowing `G5L-RTL` parallel `512/1024/2048` after `128` and `256` sequentially pass all 16 `G5L-RTL` cells); run two-task preemption, bridge page faults, signals, `fork`/`exec`, teardown, and all environment-applicable `LNX-T01..T16` cells (`OS_LINUX_SPEC.md`): in `rtl_sim`, require `PASS` for all RTL-applicable cells (the 16 `G5L-RTL` cells for normal-L2 Linux; `LNX-T01..T12`, `LNX-T07b` per `OS_LINUX_SPEC.md` §3 `LNX-OVL-01`, `T15`, `T16` for `G5C-RTL`) while retaining explicit `BLOCKED` receipts for board-only U50 cells (`LNX-T13`/`LNX-T14`), which remain mandatory `PASS` gates on physical U50 (`G5L-U50`/`G5C-U50`).
- **Cross-Stack Integration (`IT-001` – `IT-007`, `IT-101` – `IT-120`):**
  - `IT-001..007` Strict single-environment labeling; paired BL/CF inputs & disclosure of any HW delta; ascending `128/256` diagnostic before `512/1024/2048` research pairs; edge/stall/trap cases per width; Arm reference matrix never silently expanded; numeric oracle + nonzero SPM counters mandatory for CF claims; reproducible raw logs & causal failure tags.
  - `IT-101` Git/nested SHA match; `IT-102` Config↔RTL↔ISA `vlenb`; `IT-103` Compiler↔RTL decode; `IT-104` Compiler↔guest ABI; `IT-105` OS↔L2 owner/bounds; `IT-106` RVV↔SPM LSQ; `IT-107` Bridge↔L2/HBM coherence; `IT-108` OoO↔precise traps; `IT-109` FW↔host control; `IT-110` Guest cache↔HBM↔PCIe DMA; `IT-111` RTL↔U50 synth/timing; `IT-112` Host↔U50 card receipt; `IT-113` GEMM W1–W7 BL/CF; `IT-114` Attention BL/CF; `IT-115` 191-cell Arm gem5; `IT-116` U50 power/BW telemetry; `IT-117` FW→SBI→Linux PID 1; `IT-118` Linux kernel→CF ISA; `IT-119` Linux scheduler→RVV/SPM preemption; `IT-120` Linux `libcacheflex`→W1–W7/L2 BL vs CF.

## 5. Physical Alveo U50 Acceptance Suites (`U50-*`, `FPGA-HW-01..12`)

Run in RTL simulation first, then on physical U50 ascending `128 → 256 → 512 → 1024 → 2048`:
- **Board Preflight (`U50-B01..B08`, hard gate before any board claim):** `B01` SKU/serial/PCIe ID; `B02` Vivado part/XDC/shell; `B03` `HBM_CATTRIP_LS` wiring; `B04` airflow/75 W/telemetry; `B05` PCIe/XRT link; `B06` volatile golden-safe load; `B07` HBM calibration + 4 KiB AXI stress; `B08` host reset/recovery.
- **Core Baseline (`U50-C00..C04`):** `C00` supplied-fork RVV bring-up starting at `VLEN=128` then `256`; `C01` FPGA scalar SoC/timing/HBM/host ABI; `C02` PCIe-loaded scalar run + oracle; `C03` warm-cache HBM host↔guest handoff; `C04` trap/privilege receipts.
- **Per-Width Vector Gate (`U50-V01..V09` & `FPGA-HW-01..12`):** `V01` elaboration; `V02` runtime `vlenb` (`16/32/64/128/256 B`); `V03` full-register roundtrip; `V04` FP16 FMA vs oracle; `V05` mask/tail/LMUL/stripmine; `V06` vector LSU backpressure; `V07` Vivado synthesis; `V08` place-and-route (`WNS/TNS >= 0`, per-SLR legal); `V09` on-card execution of `V02..V06` (`FPGA-HW-01..12` directed on-board checks including W1–W7 and fused attention).
- **CacheFlex On-Card (`U50-S01..S15`):** `S01` way alloc/dealloc; `S02/S03` clean/dirty 64 B conversion; `S04` `spm_st`/`spm_ld`; `S05/S06` coherent `spm_cp`/`spm_wb`; `S07` concurrent normal+SPM; `S08/S09` branch squash & faulting bridge; `S10` `O-01..12` hazards; `S11` HBM backpressure; `S12` owner reuse; `S13` OS context switch; `S14` mid-bridge reset; `S15` BL=0 vs CF>0 SPM counters.
- **Linux On-Card (`U50-LNX-01..05`):** `01` Normal-L2 Linux PID 1 on U50; `02` VM/timers/scheduler/`fork`/`exec`/reboot; `03` CF driver/UAPI/privilege checks; `04` Guest Linux BL/CF GEMM & attention; `05` Forced preemption & exit mid-bridge ascending `128 → 2048`.
- **Workload & Physical Sign-off (`U50-W01..W06`, `U50-P01..P07`):** `W01..W06` scalar/FP16, W1–W7 BL/CF, odd edge GEMM, FlashAttention, layer composition, optional port sweeps; `P01..P07` per-width Vivado reports, timing/CDC (`WNS/TNS >= 0` at stated clock — 300 MHz not required), per-SLR utilization, CATTRIP/XDC audit, temperature/power <= 75 W, stress/recovery, golden QSPI protection.

---

## 6. Machine-Readable Result Receipt Contract (`RESULT_SCHEMA`)

Generate JSON schema & validator directly from this section. Every test/experiment emits an immutable receipt JSON alongside raw logs:

- **Enumerations:**
  - `environment` (exactly one): `build_only | arm_reference_gem5 | isa_model | rtl_sim | fpga_hardware_emulation | fpga_synthesis | fpga_placed_routed | u50_board`
  - `runtime_mode`: `none | bare_metal | linux_guest | arm_reference`
  - `status`: `PASS | FAIL | BLOCKED | NOT_RUN | UNSUPPORTED` (timeout after launch = `FAIL`, not missing row)
  - `classification`: `REFERENCE_REPRODUCTION | PROJECT_EXTENSION | DIAGNOSTIC_BRINGUP | FUNCTIONAL_SUBSET`
- **Mandatory Top-Level Keys:** `schema_version`, `run_id`, `test_id`, `cell_id`, `timestamp_utc` (ISO-8601), `environment`, `runtime_mode`, `status`, `classification`, `architecture`, `backend_id`, `build_profile`, `variant`, `source_revisions` (parent, Chipyard, nested/direct Ocelot, patch hash), `spec_revisions` (ISA/ABI/spec hashes), `tools` (compiler, simulator, Vivado/XRT, host OS), `vector` (`VLEN_bits`, `vlenb`, `SEW`, `LMUL`, `vl`, FP16/ISA flags, physical lane/bus width), `config` (L2/SPM ways, clock, HBM map, tiling), `workload` (shape, layout, precision, seed, input/output/binary SHA-256), `execution` (argv, cwd, timeout, exit code, start/end), `correctness` (oracle, tolerances, `atol`/`rtol`/norm/checksums, verdict), `measurements` (cycles, duration, clock Hz, GFLOPS, BW, counters, repetition index, ROI), `artifacts` (`[{path, sha256, kind, description}]`), `blockers` (`[{reason, prerequisite, evidence, next_action}]`).
- **Conditional PASS Rules:**
  - `rtl_sim`/`isa_model`: requires executable hash, oracle verdict, assertion/coverage logs, SPM/LSQ counters, and `vlenb == VLEN_bits / 8`.
  - `fpga_synthesis`/`fpga_placed_routed`: requires part, shell, XDC, netlist hash, per-SLR LUT/FF/DSP/BRAM/URAM, CDC, and `WNS/TNS >= 0` for placed-and-routed.
  - `u50_board`: requires SKU/serial, PCIe BDF, shell/XRT versions, bitstream + guest image SHA-256, measured clock, host transfer time, HBM/SPM telemetry, and power/thermal status.
  - `linux_guest`: requires OpenSBI/Image/DTB/initramfs/ELF SHA-256, full PID-1 boot log, and (for CF) driver/UAPI/two-task preemption receipts.
  - `arm_reference_gem5`: requires pinned `cacheflex-ae` SHA, `config.ini`, `stats.txt`, `CHECKSUM_LOGICAL*`, and 5% comparator log.
  - Reject any `PASS` with missing artifacts, hash mismatch, wrong environment, or failed numeric check.
  - **Aggregate summaries, completeness & rerun invalidation:** Any aggregate qualification summary, readiness matrix, or multi-test report generated from per-test receipts MUST: (1) account for every required test/cell in its claimed scope with an explicit `status` (`PASS | FAIL | BLOCKED | NOT_RUN | UNSUPPORTED`, never silently omitting failures or unrun tests per `SPEC.md` `SYS-08`); and (2) record the path and SHA-256 of every source receipt it was built from, rejecting the aggregate if any required scope entry is missing or any referenced receipt is missing or its SHA-256 differs. While immutable historical run archives (`out/<date>/<run_id>/`) MUST remain preserved (`BUILD_REPRO_SPEC.md` §4), before an in-place rerun starts it MUST invalidate/remove stale dependent mutable receipts and all dependent mutable aggregate summaries, matrices, and reports wherever they are published (including parent/sibling publication directories such as `results/phase1/` when rerunning a width subdirectory `results/phase1/vlen_N`) so mid-run snapshots or stale published aggregates cannot survive a rerun.
