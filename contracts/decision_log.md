# Phase-0 contract decision log

Registry: `contracts/interface_registry.json` v1.0.0. Every value below is frozen there and consumed only via
`contracts/generated/*` (`python3 contracts/gen_contracts.py --generate`, drift-checked by
`bash scripts/check_contracts.sh`).

## Ratification sequence

| # | Source | Decisions |
|---|---|---|
| R1 | Manager, Phase-0 cross-spec audit batch | Seven encodings (strict ISA-DEC-01); LMUL <= 1; vl == 0 pre-checks then no-op; active-slot lazy conversion with zeroing; compacted backing `PA = ptr + k*64 KiB + set*64` with per-4 KiB checks; cause 24 delegated through `medeleg[24]`; mtval `SUBCODE[63:56] OP_ID[55:52] OPERAND[47:0]` with subcodes 0x01 BOUNDS .. 0x08 BRIDGE_XLATE; InclusiveCache extension; memory map; combined-allclose tolerances; HOST_REG_BASE 0x0000 (Flow B / ap_ctrl_none) or 0x0100 (ap_ctrl_hs / ap_ctrl_chain); OpenSBI overlay under `linux/opensbi/` |
| R2 | Manager, independent Codex spec review | `spm_status` 16-bit VLENB; spm_ctl context-switch protocol; single 32-byte `cf_caps_t` shared by `cf_query_caps()` and `CF_IOC_QUERY_CAPS`; Frobenius limits 2e-3 / 1e-2; Linux `excp_vect_table[24]` + `do_trap_spm_fault`, cause-24 test `LNX-T07` |
| R3 | Manager, final spec review (Zvfh/Zfhmin gating) | No `zvfh`/`zfhmin`/`zfh` in ISA strings, DTBs or manifests; global `-march = rv64imafdv`; vector FP16 only in scoped `.option arch, +zvfh` regions or exact encodings (`guest_abi.fp16_isa_gating`) |
| R4 | Manager, three Phase-0 errata | `spm_status[63:56]` = log2(sets) = 10; read-only Directory owner checks over `[spm_off, spm_off + vlenb)` at vl == 0 without conversion; `spm_deallocate` keeps normal lines, wipes only `X_STATE`, two-phase preserve spill (zero-mask `PutPartialData` probe, ack-gated invalidation, committed prefix on transient bus error) |
| R5 | Manager, AUD-02 bitfield reconciliation | `spm_ctl`: `ENABLE[0] ACTIVE_WAYS[8:1] PRESERVE_DEFAULT[9] RES[15:10] OWNER_ID[31:16] FAULTS[39:32] RES[63:40]`; `spm_status`: `VLENB[15:0] MAX_WAYS[23:16] ACTIVE_WAYS[31:24] PENDING_BRIDGES[39:32] ISA_VER[55:40] NUM_SETS_LOG2[63:56]` (field named `SPM_ISA_VERSION` until R10) |
| R6 | Owner answers, Phase-0 spec edits SPE-63..SPE-72 approved | `spm_ld`/`spm_st` need `spm_off % vlenb == 0` (LMUL <= 1); `spm_cp`/`spm_wb` fixed 64 B with `spm_off` and `reg_va` 64 B aligned; `spm_base`/`spm_bound` 64 B aligned; `spm_backing_ptr` 4 KiB aligned; mtval subcodes 0x01-0x08 and `OP_ID[55:52]`, `[51:48]` = 0, `OPERAND[47:0]` confirmed; 32-byte 8-field `cf_caps_t` confirmed; OSK-012 restore split into retained and spilled paths, installing the incoming `OWNER_ID` before any `spm_cp` refill (`spm_ctl.context_switch`); pytest discovery `CF_PYTEST_PYTHON`, then `python3 -m pytest`, then `pytest` on PATH |
| R7 | Owner confirmation (SPE-66) | `spm_base`/`spm_bound` bits [5:0] WARL 0 on CSR and `spm_config` writes, kernel `EINVAL` for unaligned windows; `spm_backing_ptr` 4 KiB alignment checked atomically before any spill write (`BACKING_PMP_WRAP`, 0x05); OSK-012 restore: retained = regs, `spm_ctl` (saved ENABLE/PRESERVE_DEFAULT/OWNER_ID, FAULTS = 0), verify; spilled = regs, `spm_allocate` (same absolute ways), `spm_ctl` (incoming OWNER_ID, ENABLE = 1, FAULTS = 0), `spm_cp` refill, `PENDING_BRIDGES == 0`, saved ENABLE, verify |
| R8 | Owner confirmation (CHG-8 receipt conventions) | `workload.shape` = `{op, dims}` (`gemm` M, N, K; `attention` tokens, head_dim; `elementwise`; `data_movement`) is authoritative; SW-009 K for end-to-end attention = `max(head_dim, tokens)`, per contraction `head_dim` (QK^T) or `tokens` (PV); grid receipts use the BENCHMARK_PERF_SPEC §1 mode names, functional/directed receipts may use `BL`/`BL-*` (0 SPM ways) and `CF`/`CF-*` (1..`max_spm_ways`) |
| R9 | Manager, OSK-012 multi-task alignment (SPE-76 spec review) | Save, check and spill the per-thread `ctx.way_mask`, never the global `ACTIVE_WAYS[8:1]` (which may hold other tasks' retained ways): verify `(ctx.way_mask & ~ACTIVE_WAYS) == 0` and spill with `spm_deallocate(ctx.way_mask, PRESERVE = 1)`; the spilled restore refills with `spm_cp` only the spilled slots inside the saved `[spm_base, spm_bound)` window (windows smaller than a 64 KiB way never trap `BOUNDS`), then waits for `PENDING_BRIDGES == 0` before restoring the saved ENABLE |
| R10 | Coordinator, Phase-0 spec edits landed with this work (ISA_ABI §§1-4, MICROARCH_HW §§1, 4, COMPILER_SW §3, OS_LINUX §3, U50_FPGA_HOST §3, BENCHMARK_PERF §2) | Encoding cells name every fixed field (`funct7`/`[31:26]`/`rd`/`rs2` = 0, `vm` = `[25]`), which together make up exactly the frozen decode masks; `spm_deallocate(PRESERVE = 1)` spills only live `X_STATE` slots, so OSK-012 zero-fills the in-window backing buffer before `spm_deallocate(ctx.way_mask, PRESERVE = 1)` and never writes the raw saved `spm_ctl` word; `spm_status[55:40]` is `ISA_VER` and `spm_ctl` reserved bits are WARL 0; MMIO window `0x0200_0000`-`0x5FFF_FFFF` with the Chipyard DTB regions; `InclusiveCache` extension with `subBankingFactor = 8` and `HW-SAFE-01` race guards; 8-field `cf_caps_t` and the SW-009 thresholds/input ranges in COMPILER_SW §3; LNX-OVL-01 (G5C): RTL `medeleg[24]` + full 64-bit `stval`, OpenSBI overlay, `do_trap_spm_fault` with `struct cacheflex_ctx` and SIGSEGV/SIGBUS, `LNX-T07b` direct U->S delivery next to an unchanged `LNX-T07`; host registers at `HOST_REG_BASE` + relative offset; co-design rules `CD-001`-`CD-012` |
| R11 | Human owner, `DEC-SYS22-G5L-PARALLEL-2026-12-22`, signed off 2026-12-22 (SPEC.md §4 under §2; cross-referenced in SPEC §§5-6, OS_LINUX §3, VERIFICATION §§1, 4, with the matching `128/256` classification text in BENCHMARK_PERF §§1, 4) | `SYS-22` exception for `G5L-RTL` (`linux_bl`) only: once all 16 `G5L-RTL` cells PASS at `VLEN=128` and then at `VLEN=256`, the widths 512, 1024 and 2048 may run concurrently. `G3`, `G5C-RTL` and U50 flows keep the strict ascending order. Scope, rationale, evidence and the registry-version exception: section "R11" below |
| R12 | Manager / owner answers to the TASK-22 (Gate G5) spec questions 4 and 5, 2026-12-24 | Run-parameter block `CFPB` frozen: page `RUN_PARAMS` `[0x8FEFF000, 0x8FF00000)`, magic `0x42504643`, `memory_map.run_param_layout`; `HOST_SHARED` ends at `0x8FEFF000`; `START` rejects an image or result over the page (`0x02`, after the state check). Completion rules (`host_registers.completion_rules`): quiescence is `BUSY == 0`; cache-flush deadline `0x05`; AXI drain deadline `0x03` or early `FAULT` with `BUSY == 1`; bounded `SOFT_RESET` response. `registry_version` stays `1.0.0` by an authorized compatibility exception. Details, evidence and the state of the RTL in R12 below |
| R13 | Manager, Phase-3 Linux cross-spec clarifications; spec edits landed 2026-12-25 (SPEC §§4, 6, MICROARCH_HW §4 `MEM-LNX-02`, ISA_ABI §5 `ABI-LNX-04`, BUILD_REPRO §4; commits `a346c7b`..`a6d23e7`, refined by `c2ec0e2` and `aef9f78`) | (1) `G5L-RTL` receipts stay bound to the Phase-1 BL simulator SHA-256; a BL change that alters behaviour only while an RVV vector memory operation is in flight needs no `G5L-RTL` rerun. (2) `Phase3-Linux-CF-RTL` owns `scripts/flows/rtl_linux.sh` and the `G5C-RTL` runs. (3) One `no-map` DTB node may reserve `HOST_SHARED` + `RUN_PARAMS`, exactly `[0x8F000000, 0x8FF00000)`. (4) `/dev/cacheflex` error precedence: fd ownership, version word, absent hardware, privilege, payload. (5) Guest Linux toolchain pinned: `ucb-bar` conda package `riscv-tools` 1.0.3 with its `mpfr`, `gmp`, `mpc` and `flex` runtime packages. The registry is unchanged. Details in R13 below |
| R14 | Owner answers to the six TASK-27 (Phase-4 U50 Linux) spec questions, 2026-12-28 | (1) a landed `PASS` whose artifacts are lost is withdrawn by a `BLOCKED` receipt that keeps the landed manifest byte for byte; (2) artifacts too large for git live in a durable directory outside every task worktree; (3) a `PASS` with a missing artifact file is rejected, and the registry says so (`registry_version` stays `1.0.0`); (4) `U50-V09b` gates `U50-LNX-04`/`05`, not `U50-LNX-03`; (5) the tests behind `LINUX_CF_SINGLE_TASK` and `LINUX_CF_PREEMPTIVE`, `reboot` in `U50-LNX-02`, and where `LNX-T14` belongs; (6) kernel and firmware keep `VS` = Off, and reserved OP-V encodings are an RTL erratum |
| R14, addendum | Owner answers to the three TASK-28 (reserved OP-V erratum) questions, 2026-12-29 | (1) manager sign-off: the `LINUX_SCALAR_ONLY` `G5L-RTL` receipts stay valid without a rerun after boom `abf2db00`, because that guest completes no vector instruction and the commit changes only the decoding of OP-V words and their handling in the VPU; OpenSBI enters S-mode with `VS` = 3, not Off; (2) R14 item 6 is binding without a spec edit; (3) `mtval`/`stval` = 0 on `illegal_instruction` is compliant |
| R15 | Owner answers to three further TASK-27 (Phase-4 U50 Linux) questions, 2026-12-29 | (1) `LNX-T07b` is mandatory for `LINUX_CF_PREEMPTIVE`; (2) the guest side of `LNX-T13` is a separate, test-only kernel module for `HOST_SHARED`; (3) the reserved OP-V erratum is recorded for every current bitstream, and the RTL change belongs to the work item Phase2-Ocelot-OPV-Fix |
| R17 | RTL fix of the work item Phase2-Ocelot-OPV-Fix (TASK-28), 2026-12-29; no spec edit | The reserved OP-V erratum is fixed in `generators/boom` (chipyard `80a7bec5`): reserved OP-V words raise `illegal_instruction` in the decoder and never reach the VPU, killed vector instructions leave no load-queue entry, and element-serial operations handle groups of more than 256 elements. Every bitstream made before has the erratum |
| R18 | Spec edits (`SPEC.md` §§4, 6; `U50_FPGA_HOST_SPEC.md` §2; `VERIFICATION_SPEC.md` §1) ratified 2026-12-30 | `DEC-SYS22-FPGA-BUILD-OVERLAP-2026-12-30`: permits overlapped offline U50 FPGA builds (`BUILD-06`, `BUILD-07a`, `BUILD-07b`) under strict start-order, isolation, readiness-hold, rerun-on-changed-inputs, receipt-integrity, and zero-waiver safety rules; `u50_board`, RTL sim, and functional gates stay strictly ascending `128 → 2048`, BL before CF; prose-only `registry_version` `1.0.0` exception |
| R19 | `SPE-704` (`SPE-705` on `TASK-88`, `VERIFICATION_SPEC.md` §6) | Scoped `u50_board` `runtime_mode == "none"` receipt contract for the closed 12-ID preflight/host-tooling set (`U50-B01..U50-B06`, `U50-P07`, `HOST-T01`, `HOST-T02`, `HOST-T05`, `HOST-T10`, `HOST-T11`), concrete artifact kinds, and cutoff-bounded `telemetry_source` (`2026-12-31T00:00:00Z`); compatibility exception keeping `registry_version == "1.0.0"` |

## R11 - DEC-SYS22-G5L-PARALLEL-2026-12-22: parallel G5L-RTL research widths

Mirror of the versioned human-owner decision in `SPEC.md` §4, signed off 2026-12-22 under the §2 approval authority. If
this entry and the spec ever differ, the spec wins. Aligned registry field: `hardware_profiles.qualification_order`.

**Decision.** `SYS-22` keeps the ascending order `128 -> 256 -> 512 -> 1024 -> 2048` per stage and variant, BL before CF.
For `G5L-RTL` (`linux_bl`, `rtl_sim`, `linux_guest`) only, the order becomes:

1. All 16 `G5L-RTL` cells PASS at `VLEN=128` (`results/phase3/vlen_128/qualification.details.json`) before 256 launches.
2. All 16 PASS at `VLEN=256` (`results/phase3/vlen_256/qualification.details.json`) before any of 512, 1024 or 2048
   launches.
3. Only then may 512, 1024 and 2048 run concurrently (3 Verilator processes in total).

Each research width runs its unmodified Phase-1 BL simulator (`results/phase1/vlen_{512,1024,2048}/build_receipt.json`),
executes all 16 cells, records the 128 and 256 16/16 PASS prerequisites in its `<run-dir>/sequence.json`, and emits its own
`RESULT_SCHEMA`-validated receipts before `summarize.py` writes the cross-width aggregates. A width that fails is
diagnosed, fixed and requalified under the standard rule. The exception does not relax `SYS-22` for `G3` (CF RTL),
`G5C-RTL` (`linux_cf_*`) or any U50 board flow.

**The 16 `G5L-RTL` cells per width.** `LNX-T01`, `LNX-T02`, `LNX-T03`; the 11 normal-L2 workload cells
`LNX-T04/gemm_16x16x64`, `LNX-T04/gemm_W1_s64`, `LNX-T04/gemm_W2_s64`, `LNX-T04/gemm_W3_s64`, `LNX-T04/gemm_W4_s64`,
`LNX-T04/gemm_W5_s64`, `LNX-T04/gemm_W6_s64`, `LNX-T04/gemm_W7_s64`, `LNX-T04/attention`, `LNX-T04/attention_fused`,
`LNX-T04/l2bench`; `LNX-T15`; `LNX-T16`.

**Status mapping.** Cells that a gate can't run are reported as explicit `BLOCKED` receipts, never dropped (`SYS-08`).
Each `linux_bl` width therefore reports exactly 26 cells: the 16 above, which must PASS, and 10 `BLOCKED`. `LNX-T07b` is
scoped to `G5C` only (OS_LINUX §3, `LNX-OVL-01` and its matrix row; confirmed by the owner), so
`linux_bl` emits no receipt for it.

| Cells | `G5L-RTL` (`rtl_sim`) | `G5C-RTL` (`rtl_sim`) | `G5L-U50` / `G5C-U50` (`u50_board`) |
|---|---|---|---|
| the 16 cells above (`LNX-T01..T04`, `T15`, `T16`) | PASS required | PASS required | unchanged by R11 |
| `LNX-T05..T09`, `LNX-T11`, `LNX-T12` | `BLOCKED` (needs Phase-2 CacheFlex RTL) | PASS required | unchanged by R11 |
| `LNX-T10` | `BLOCKED` (`LINUX_SCALAR_ONLY`) | PASS required | unchanged by R11 |
| `LNX-T07b` (`LNX-OVL-01`, OS_LINUX §3) | not a `G5L` cell | PASS required, with evidence separate from `LNX-T07` | unchanged by R11 |
| `LNX-T13`, `LNX-T14` | `BLOCKED` (physical U50 only) | `BLOCKED` (physical U50 only) | PASS mandatory |

On `rtl_sim`, `LNX-T01..T03`, `LNX-T15`, `LNX-T16` and the simulator harness cover what a simulation can show of
`LNX-T14`: clean guest poweroff, zero oops/panic/BUG/WARNING, `rtl_errors=0`, and progress, stall, cycle and wall-timeout
capture. That coverage never turns `LNX-T14` into a PASS.

**Rationale.** `linux_bl` boots one identical pinned `LINUX_SCALAR_ONLY` guest bundle at every width (`V` not advertised in
the DTB, driver fail-closed with `backend=none`). It exercises only scalar RV64, Sv39, CLINT/PLIC and normal-L2 paths on
the unmodified Phase-1 BL simulators. Once 128 and 256 have passed all 16 cells in sequence, the three research-width
simulators are independent and share no mutable state. Running them concurrently keeps the same per-width coverage and
provenance and is expected to cut their wall time about 3x.

**Evidence, Phase 1** (`results/phase1/`, supplied BL RTL). The BL build and the kernel-required core subset PASS at all
five widths. **Full-RVV `G1` stays OPEN: full RVV is FAIL at every width** (`bl_qualification_report.md:11-12`), because of
the ext-tier gaps of the supplied RTL; some diagnostic `vstart != 0` restart probes also hang or corrupt at every width.
A core-subset PASS does not close `G1`. This is why `G5L-RTL` runs `LINUX_SCALAR_ONLY` and `LNX-T10` is `BLOCKED`.

| VLEN | BL build | core subset (`vlen_N/core_subset.json`) | `scalar` | class | full RVV | ext checks passed |
|---:|---|---|---|---|---|---|
| 128 | PASS | PASS, 772/772 | 11/11 | `DIAGNOSTIC_BRINGUP` | FAIL | 31/47 |
| 256 | PASS | PASS, 772/772 | 11/11 | `DIAGNOSTIC_BRINGUP` | FAIL | 31/47 |
| 512 | PASS | PASS, 756/756 | 11/11 | `FUNCTIONAL_SUBSET` | FAIL | 41/63 |
| 1024 | PASS | PASS, 737/737 | 11/11 | `FUNCTIONAL_SUBSET` | FAIL | 50/84 |
| 2048 | PASS | PASS, 724/724 | 11/11 | `FUNCTIONAL_SUBSET` | FAIL | 67/107 |

**Evidence, Phase 3, `VLEN=128`.** 16/16 `G5L-RTL` cells PASS and the other 10 are `BLOCKED`, in one boot of
139,659,099 cycles with `rtl_errors=0` and 46,006.08 s of wall time. `results/phase3/vlen_128/qualification.json` has
SHA-256 `aeb5e8080d3d9aae1d51a9824a2de63f13864caa05142a561acc437131b1a776`. The run used the unmodified Phase-1 simulator:
its SHA-256 `c723681ce05a09b7f2c25bd089be436a14b00cca89d7d8b871e88282c4b5a0fa` equals the one in
`results/phase1/vlen_128/build_receipt.json`. These receipts belong to the Phase-3 work item (TASK-19, commit
`ac6008da85624dcc3d2c158327cabc55eb8ee28f`) and arrive under `results/phase3/` when it lands. For this entry they were read
from that commit and checked against the figures above.

**Not yet shown.** When R11 was written, no `VLEN=256` receipt had been committed, so step 2 was not met and the exception
could not yet be used. 512, 1024 and 2048 were `NOT_RUN`. R11 claims no `G5L-RTL` result for any width but 128.

**Registry version.** `registry_version` stays `1.0.0`. This is the owner exception that `registry.change_policy` asks for
on a prose-only reconciliation, directed by the SOLACE Manager under `SPEC.md` §2 (TASK-21). `qualification_order` is rule
text that now matches the ratified decision. No constant, encoding, offset, field or layout changed, no generated artifact
carries the text, and the regenerated `contracts/generated/*` differ only in the registry SHA-256. A bump would invalidate
every committed receipt, because validators compare `spec_revisions.interface_registry_version` with the registry.

## Addendum to R11 (2026-12-29): the VLEN=128 sign-off run and its rerun

The R11 entry above and the evidence line in `SPEC.md` §4 are dated records of the sign-off on 2026-12-22. They stay as they are.
This note only says which run `results/phase3/` holds now. It changes no rule and approves nothing.

`ABI-LNX-04` (R13) changed the guest driver and its test after the sign-off, so all five widths ran again in the R11 order: 128, then
256, then 512, 1024 and 2048 in parallel. The rerun supersedes the sign-off run as the current `G5L-RTL` result:

| `VLEN=128` run | guest bundle | cells | cycles | `rtl_errors` | wall time | SHA-256 of `results/phase3/vlen_128/qualification.json` | where |
|---|---|---|---:|---:|---:|---|---|
| sign-off run cited by R11 | `15ca3f7341c1` | 16/16 PASS | 139,659,099 | 0 | 46,006.08 s | `aeb5e8080d3d9aae1d51a9824a2de63f13864caa05142a561acc437131b1a776` | git history, commit `6c1f74d` |
| current run | `90034efb2d39` | 16/16 PASS | 142,554,932 | 0 | 46,654.03 s | `6c45cc897913010abe5fb023f1d6cbd6788f50dbdcaac4502a302f421f801ffe` | `results/phase3/` |

Both ran on the same Phase-1 simulator (SHA-256 `c723681ce05a09b7f2c25bd089be436a14b00cca89d7d8b871e88282c4b5a0fa`). The other widths are
in `experiments/phase3_linux/README.md`.

## R12 - CFPB run-parameter block and completion rules (Gate G5, TASK-22)

**Decision.** The guest cannot read the host registers, so the host passes `RESULT_ADDR`, `RESULT_SIZE` and the parameters
of a bare-metal run in one reserved page. The registry freezes its address, magic, version, header, entry layout and rules
(`memory_map.run_param_layout`); `host/include/u50_result_fmt.h` takes them from `contracts/generated/cacheflex_memmap.h` and
checks the C layout against them at compile time. The layout is the one the host tools and guest programs already used;
only `HOST_SHARED` changed: it is one page shorter (`0x00EFF000`), and the page is a region of its own.

**Completion.** `host_registers.completion_rules` writes down what the shell RTL, the host library and the mock device do.
No register, bit or error code changed.

**Card-side shell RTL enforcement (landed since TASK-24, aligned with `U50_FPGA_HOST_SPEC.md` §4).** `fpga/u50/rtl/cf_u50_hreg_ctrl.sv` validates control state first (`ERROR_CODE = 0x01`, preserving existing `ERROR_CODE` and `FAULT_PC` when `FAULT` is already latched) and then validates address/range bounds (`ERROR_CODE = 0x02`), enforcing both mutual `IMAGE`/`RESULT` overlap rejection and rejection of any `IMAGE` or `RESULT` range intersecting `[0x8FEFF000, 0x8FF00000)`. The host library permanently rejects `IMAGE`, `INPUT`, and `RESULT` ranges intersecting `[0x8FEFF000, 0x8FF00000)`, the mock device rejects `IMAGE` or `RESULT` ranges intersecting it, and guest programs check `RESULT` against it. Bitstreams packaged before that shell RTL update lacked the card-side reserved-page check and MUST disclose that historical limitation honestly when referenced; all rebuilt bitstreams include it.

**Scope.** The block belongs to bare-metal runs (`run_param_layout.boot_modes`): the write, the device sync, the guest's read
and the repeated `RESULT_ADDR` / `RESULT_SIZE` fields. A `linux_*` run gets no block. The page is reserved in every mode, because
`CONTROL.START` does not know the boot mode.

**Authorized compatibility exception - `registry_version` stays `1.0.0` for R12.** Authority: the project owner, through the
SOLACE Manager and the independent spec review, under `SPEC.md` section 2 (TASK-22, 2026-12-24). The prose-only exception of
`registry.change_policy`, which R11 used, does not apply: R12 adds the `RUN_PARAMS` and `CF_PB_*` constants and shortens
`HOST_SHARED`, so the policy alone would ask for `1.1.0`. This entry is an exception of its own and covers R12 only.

*Rationale*

* The carve-out is the top 4 KiB of the old `HOST_SHARED`, `[0x8FEFF000, 0x8FF00000)`, and serves bare-metal runs only. In the
  `linux_*` modes the block is neither written nor read. The host tools and guest programs already kept it in this page.
* The hardware `ABI_VERSION` stays `0x00010000`: no encoding, CSR, UAPI struct, host register, offset or error code changed.
* Receipts must name exactly the registry's version (`contracts/gen_contracts.py`, `contracts/cfcontracts/receipt.py`,
  `tests/oracle/cforacle/receipts.py`). The committed receipts of Phases 1, 2 and 4 name `1.0.0`, and Phase 3 (TASK-19) is writing
  `LNX-*` receipts with `1.0.0` in parallel. Keeping the version keeps this check exact and the same in all phases; a bump would
  have invalidated those receipts or needed a looser check.
* The states of version `1.0.0` can be told apart: every generated artifact and every receipt carries the registry SHA-256.

*Verification evidence*

* `scripts/check_contracts.sh`: zero drift of the generated artifacts, `test_run_param_block` (address, magic, layout, scope,
  `START` rule), `test_completion_rules`, and the rejection of receipts that name `0.9.0`, `1.0.1` or `1.1.0`.
* `scripts/check_oracle.sh`: the independent validator rejects the same versions.
* `scripts/check_host_sw.sh`: page bounds and `START` order on the mock device, the block as the guest reads it, and
  `test_lnx_run_gets_no_run_parameter_block` for the three `linux_*` modes.
* `scripts/check_fpga.sh`: the shell RTL and its completion deadlines, the landed `START` check in `fpga/u50/rtl/cf_u50_hreg_ctrl.sv` for `[0x8FEFF000, 0x8FF00000)`, and every committed U50 receipt against the unchanged validator.

*Historical bitstream note:* bitstreams packaged before the `TASK-24` shell RTL update lacked the card-side reserved-page check (only the host library, mock device, and guest enforced the reservation for those bitstreams) and MUST disclose that historical limitation honestly when referenced; all rebuilt bitstreams include the card-side enforcement.

## R13 - Phase-3 Linux cross-spec clarifications

Five clarifications, mirrored from the specs. If this entry and a spec ever differ, the spec wins.

**1. Simulator binding of `G5L-RTL` receipts** (`SPEC.md` §4). A `G5L-RTL` receipt (`LINUX_SCALAR_ONLY`, `V` disabled) is
bound to the Phase-1 BL simulator SHA-256 in its build receipt. A later BL RTL change that alters behaviour only in cycles where
an RVV vector memory operation is in flight neither invalidates a passing receipt nor requires a rerun. That includes edits to
shared LSU logic that are inert when no vector memory operation is active. `G5C-RTL` (RVV + CacheFlex Linux) must run on the
current CacheFlex + `vstart`-fixed RTL. The bound simulators (`results/phase1/vlen_N/build_receipt.json`,
`workload.simulator_sha256`), all built from Ocelot `419cb9491079f2362eb6d404791c2f588dc84243`:

| VLEN | Phase-1 BL simulator SHA-256 |
|---:|---|
| 128 | `c723681ce05a09b7f2c25bd089be436a14b00cca89d7d8b871e88282c4b5a0fa` |
| 256 | `70e4f711de9de84e2c386fbe611056c5740cb60242e715ac688a98907bafe5cc` |
| 512 | `588450bae5ba5364e43bd6c5306cd6d6add4095ca6f8ddfac50533665de27cd5` |
| 1024 | `aa0ba06d6a4c64466dc4ff02dd819082905dcac9d8123845b0129a4569ce749d` |
| 2048 | `de92247788d8e2b92d311175495eb2ad42b35856632c53b42e0308a82aeceac3` |

*The BL change since then.* The pinned chipyard `b3186e4a70f01d57d0adfa413661369541add63b` differs from the Phase-1 one only in
`generators/boom`, by four commits (`419cb949`..`feb6947c`). Three change only the vector-store path. The fourth, `5ae92d94`,
edits shared logic in `lsu.scala`: the page-table-walker (hellacache) state machine and the `s1_kill` of scalar loads. Its new
condition differs from the old one only in a cycle in which a vector load or store holds the D-cache port, which can't happen
in a boot that runs no vector instruction. `SPEC.md` §4 names `5ae92d94` as covered, and the other three meet the same rule. That
the logic is inert follows from reading the diff; no equivalence proof and no `G5L-RTL` rerun on the fixed RTL was done. A later
BL change needs the same check.

**2. Ownership** (`SPEC.md` §6, `SYS-19`).

| Work item | Owns |
|---|---|
| `Phase3-Linux-Boot-Stack` | `G5L-RTL`: the `LINUX_SCALAR_ONLY` boot and the `/dev/cacheflex` driver, UAPI and rootfs software stack |
| `Phase3-Linux-CF-RTL` (downstream; needs `G5L-RTL` and the landed Phase-2 CacheFlex + `vstart`-fixed RTL) | `scripts/flows/rtl_linux.sh` (`rtl-linux-{128,256,512,1024,2048}`) and the `G5C-RTL` runs |

Until that flow script exists, `make rtl-linux-*` keeps reporting `BLOCKED`.

**3. One reserved-memory node for `HOST_SHARED` + `RUN_PARAMS`** (`MICROARCH_HW_SPEC.md` §4 `MEM-LNX-02`; consistent with R12 and
`U50_FPGA_HOST_SPEC.md` §4, line 104). A guest Linux DTB may reserve the two contiguous regions with a single `no-map` node. The
node covers exactly their union and never reaches into a neighbour. Both regions keep their frozen base and size.

| Region | Range |
|---|---|
| `CF_SPILL_BACKING` (neighbour, outside the node) | `[0x8E000000, 0x8F000000)` |
| `HOST_SHARED` | `[0x8F000000, 0x8FEFF000)` |
| `RUN_PARAMS` | `[0x8FEFF000, 0x8FF00000)` |
| **the single node** | `[0x8F000000, 0x8FF00000)`, size `0x00F00000` |
| `MAILBOX` (neighbour, outside the node) | `[0x8FF00000, 0x90000000)` |

**4. `/dev/cacheflex` ioctl error precedence** (`ISA_ABI_SPEC.md` §5 `ABI-LNX-04`). The first step that fails decides the result.

| Step | Check | Result |
|---:|---|---|
| 1 | fd ownership: the caller is the process / address space that opened the fd. Runs before any user pointer is read and is separate from operation privilege | `-EPERM` for every ioctl on a `fork`-inherited fd, `QUERY_CAPS` included |
| 2 | the caller's UAPI version word | `-EFAULT` if unreadable; `-EPROTO` on another major or an unsupported newer minor; the same major with an equal or older supported minor is accepted |
| 3 | CacheFlex hardware absent or unsupported | `QUERY_CAPS` succeeds with `CF_CAP_SPM` cleared, but only if the full 32-byte response reaches userspace (`-EFAULT` otherwise); every other ioctl returns `-EOPNOTSUPP` (`ENOTSUP`), also for an unprivileged fd owner |
| 4 | operation privilege / capability. The seven current commands need none beyond opening and owning the fd, so this step is for future privileged commands. Privilege rejection of the current ABI is tested through step 1 and through user-mode traps on the management instructions and CSRs | `-EPERM` |
| 5 | remaining payload: copies, arguments, user pointers, alignment, handles, quota | `-EFAULT`, `-EINVAL`, `-ENOSPC`, `-EBUSY` |

**5. Guest Linux cross-toolchain** (`BUILD_REPRO_SPEC.md` §4, `LNX-023`). Probed on host `build-host`, 2026-12-25. Phase-3 build
scripts and receipts record this identity, runtime library packages included, next to the kernel, OpenSBI and rootfs SHAs.

| Item | Value |
|---|---|
| conda package | `riscv-tools`, channel `ucb-bar`, `linux-64` |
| version / build | `1.0.3` / `0_h1234567_ga1b1b14` |
| package archive | `riscv-tools-1.0.3-0_h1234567_ga1b1b14.conda` |
| package archive SHA-256 | `8716699011df2900f8f20abcec16a0c08e821cfbe7fc2dad4fc369e483d8ed49` |
| compiler path | `/workspace/.conda/pkgs/riscv-tools-1.0.3-0_h1234567_ga1b1b14/riscv-tools/bin/riscv64-unknown-linux-gnu-gcc` |
| compiler SHA-256 | `21bd10dbea240af3d5f12d5270dc4b4d3fdc3389467846ce276ef980db007053` |
| compiler version | `riscv64-unknown-linux-gnu-gcc (g2ee5e430018) 12.2.0`; GNU ld (Binutils) 2.39 |

The package is unpacked in the conda package cache, not installed in an environment, so its host libraries are not found by
default. The `lib` directories of these four packages of the same cache must be on `LD_LIBRARY_PATH`. All come from channel
`conda-forge`, `linux-64`; the library paths are below `/workspace/.conda/pkgs/`.

| Package, version, build | Archive SHA-256 | Library (soname) | Library SHA-256 | Needed by |
|---|---|---|---|---|
| `mpfr` 4.2.2 `ha2cb11d_1` | `0be79ef2ee536e0c5d3ddb4a52bbae9f26d08560623299f33db2f4c4a17c525a` | `mpfr-4.2.2-ha2cb11d_1/lib/libmpfr.so.6.2.2` (`libmpfr.so.6`) | `3c17d6de615c27377c6a2fb2dd273f7ce2271a8a08e8c0cf0688f428c36d258f` | `cc1` |
| `gmp` 6.3.0 `hfd2156b_3` | `f36c336efc874f346a53a9011f67e997f9faac505562cc18c13b6d399cfe61c7` | `gmp-6.3.0-hfd2156b_3/lib/libgmp.so.10.5.0` (`libgmp.so.10`) | `71a072c91addce36c8abd431c35a0662f942bd373b04305f06d4878066323f87` | `cc1` |
| `mpc` 1.4.1 `ha2cb11d_0` | `ab81712f560a055277a23435b17c113e4aa8b2b15d31042dbc959e236cc5c528` | `mpc-1.4.1-ha2cb11d_0/lib/libmpc.so.3.4.1` (`libmpc.so.3`) | `68424e14d2393007e2eed9db58c19a022ddd91c7f22b10ab3e87d9c48ddaecc3` | `cc1` |
| `flex` 2.6.4 `h58526e2_1004` | `5a6dba5af1127e859eefd68e77b7af062b42f85401efbb43a970da977ba3e344` | `flex-2.6.4-h58526e2_1004/lib/libfl.so.2.0.0` (`libfl.so.2`) | `e6d9e88faa0bcbc650ea0a3a50efaca42e8af2733000f6fb4fe0d84897cad8e7` | `ar`, `ranlib` |

* All five archive hashes were recomputed from the files and equal the packages' `info/repodata_record.json`. The compiler and
  library hashes equal the packages' own `info/paths.json`.
* `riscv-tools` and `flex` are the exact archives of the pinned chipyard's conda lock
  (`conda-reqs/conda-lock-reqs/conda-requirements-riscv-tools-linux-64.conda-lock.yml`). `mpfr`, `gmp` and `mpc` are not: the lock
  has 4.2.0, 6.2.1 and 1.3.1. The cached versions are inside the ranges `riscv-tools` declares, and they are the ones pinned here.
* With the four directories set, `cc1` and `ar` load these libraries, the compiler builds a test file and `ar` reads an archive.
  `cc1` still takes `libz.so.1` and the C library from the host's `/lib64`. Without the four directories, `cc1` fails on
  `libmpfr.so.6` and `ar` on `libfl.so.2`.
* `linux/toolchain.lock.json` holds these pins for the tools. `linux/scripts/bundle.py` refuses any other toolchain and records this one
  in the bundle manifest and the receipts. `check-host` (`scripts/lib/host_probe.py`) compares the host with the pins and reports a
  missing or different toolchain as a BLOCKED capability.
* Every bundle manifest since then also has the SHA-256 of the project files the guest is built from. `tests/linux/test_published_guest.py`
  compares them with the checked-out tree, so published `G5L-RTL` results of another guest fail `linux-os`.
* `/opt/tools/riscv-tools` also has a `riscv64-unknown-linux-gnu-gcc`. It is GCC 9.2.0, not this package, and must
  not be used for Phase-3 artifacts.

**Registry.** `contracts/interface_registry.json` is unchanged, so `registry_version` and the generated artifacts are too. Its
`linux_uapi.policies` state the same results without ordering them, and the `HOST_SHARED` and `RUN_PARAMS` ranges are the ones
above. `scripts/check_linux.sh` now names its gates `LNX-T01..T16`, the full `OS_LINUX_SPEC.md` §3 matrix. That is a label: it
claims no result.

## R14 - Phase-4 U50 Linux clarifications (TASK-27)

Six answers from the owner, grounded in the existing specs. No spec file changes. If this entry and a spec ever differ, the spec
wins.

**1. Withdrawing a landed receipt** (`VERIFICATION_SPEC.md` §6, `SPEC.md` §6 `SYS-08`/`SYS-09`). When the artifacts of a landed
`PASS` receipt are lost, a `BLOCKED` receipt replaces it. Its `blockers[]` names every lost path with its SHA-256. The landed
manifest stays next to it, byte for byte, as `manifest_as_landed.json` and is listed in `artifacts[]`. This was applied to the six
`BUILD-07b` receipts of TASK-24 (`results/phase4/2026-12-25/20261225T180000Z-u50-soc-r6/`), whose `.xo` and `.xclbin` files were in
a removed task worktree. New verified builds get a new `run_id`; they never overwrite that run.
`fpga/u50/scripts/withdraw_link_receipts.py` does it, and `tests/fpga/test_u50_withdraw.py` checks it.

**2. Artifacts too large for git** (`VERIFICATION_SPEC.md` §6, `BUILD_REPRO_SPEC.md` §4). Committed artifacts use repo-relative
paths. Bitstreams, kernel objects, checkpoints and large images go to a named durable directory outside every task worktree and
scratch directory **before** a receipt that names them lands. For the U50 that directory is
`/workspace/cacheflex_u50_artifacts/`. Configurations, logs, reports and superseded manifests are committed next to the receipt.

**3. A `PASS` with a missing artifact** (`VERIFICATION_SPEC.md` §6, `ISA_ABI_SPEC.md` §7 `IC-T10`). The strict rule holds: a missing
file or a different SHA-256 rejects the `PASS`. `result_schema.pass_rules` in `contracts/interface_registry.json` said that an
absent file is not checked; it now says what `contracts/validate_receipt.py` does. The validator is unchanged. This answer is the
recorded owner exception to `change_policy`: the edit changes prose only, so `registry_version` stays `1.0.0`. The generated
artifacts were regenerated because they carry the registry's SHA-256.

**4. Prerequisites of `U50-LNX-03`** (`VERIFICATION_SPEC.md` §5, `OS_LINUX_SPEC.md` §3). They are `U50-B01..B08`, `U50-LNX-01`,
`U50-LNX-02`, and a verified CacheFlex bitstream with the CSR/privilege path (`BUILD-07b`/`BUILD-08` and `U50-S01`). `U50-V09b` is
not one of them. It stays a prerequisite of `U50-LNX-04` and `U50-LNX-05`, which run RVV and CacheFlex FP16 programs.

**5. Linux completion categories and board tests** (`OS_LINUX_SPEC.md` §§2-3, `U50_FPGA_HOST_SPEC.md` §2, `VERIFICATION_SPEC.md` §5).

| Category | Needs | On `u50_board` |
|---|---|---|
| `LINUX_CF_SINGLE_TASK` | `LNX-T01..T07`, `LNX-T10`, `LNX-T11` (paired BL/CF GEMM, W1-W7), `LNX-T12` (attention), `LNX-T15`, `LNX-T16`, with the oracle matching and nonzero SPM counters; `LNX-T13` on `u50_board` | `U50-LNX-01..04` |
| `LINUX_CF_PREEMPTIVE` | all of the above, `LNX-T07b` (R15), `LNX-T08`, `LNX-T09`; `LNX-T14` on `u50_board` (so `LNX-T01..T16` complete) | `U50-LNX-01..05` |

* `reboot` in `U50-LNX-02` is a clean restart of the **guest**: a reboot through SBI SRST, or the host's `SOFT_RESET`, and then a
  second clean boot to PID 1 on the volatile bitstream. It is never a reboot of the host server and never a QSPI flash cycle.
* `LNX-T14` belongs to the on-card bring-up and recovery suite, with `U50-LNX-02`, `U50-B08`, `HOST-T07` and `HOST-T08`: cold boot
  after a volatile reload, warm reboot of the guest, capture of a deliberate guest panic, and recovery by the host watchdog, each
  with the card SKU, shell and bitstream SHA-256. The golden QSPI image is never touched.

**6. `VS` in S and M mode, and reserved OP-V encodings** (`ISA_ABI_SPEC.md` §1 `ISA-DEC-01`, §§3-5). OpenSBI and the kernel keep
`mstatus.VS`/`sstatus.VS` = Off except inside the explicit vector state save and restore routines. RTL must decode reserved OP-V
encodings as `illegal_instruction` before they are issued to the vector unit, and must release the load-queue entries of killed
vector instructions. The Ocelot RTL in the current U50 bitstreams does neither (`results/phase4/u50-linux-rvv/README.md`). A
user-mode failure that it causes on those bitstreams is reported as `FAIL` or `BLOCKED` with this cause, never masked.
Measured later on the RTL: a reserved word on a wrong path of a *user* program also stops the kernel's next vector restore, so `VS`
Off in S and M mode does not protect Linux from user code (`results/phase4/u50-linux-rvv/rtl_sim/vctx_user_reserved_word_vlen*`).

## Addendum to R14 item 6 (2026-12-29): `OCELOT-RESERVED-OPV`, owner answers to TASK-28

Three answers from the owner to the questions of the work item Phase2-Ocelot-OPV-Fix (TASK-28), whose RTL fix is R17. The text of R14
stays as it is. No spec file changes. If this entry and a spec ever differ, the spec wins.

**1. `G5L-RTL` receipts and boom commit `abf2db00`** (`SPEC.md` §2, §4 "Simulator-Revision Binding"). **Signed off by the manager,
2026-12-29:** the passing `LINUX_SCALAR_ONLY` `G5L-RTL` receipts (`results/phase3`) stay valid, and no `G5L-RTL` rerun is required for boom
`abf2db00c5a40e3665d24084922e62d2a2e57fd1` (with its parents `680e095b` and `89bfeba5`; chipyard
`80a7bec5dcdc7fa19e9a80b63852cf01565d5533`). The ground of the sign-off:

* **`VS` is on, not Off, when the guest's S-mode starts.** Stock OpenSBI sets `mstatus.VS` = 3 because `misa` has V.
* **The guest completes no vector instruction.** What the commits change can meet only OP-V words that it fetches on a wrong path.
* **The commits change only two things.** (a) The decoding of OP-V words (`0x57`): a reserved one raises `illegal_instruction` before it is
  issued to the VPU, and every instruction with another opcode is decoded as before. (b) What the VPU does with OP-V words: a killed one
  releases its load-queue entry.
* **The manager's conclusion:** this makes the handling of wrong-path OP-V words strictly safer and can't regress a scalar boot that
  already completed cleanly.

Added by TASK-28 for completeness: the same commits also widen the step counter of element-serial operations and add the
`vtype`-dependent checks at VPU issue (R17, fix 2 and 4). Both act only on OP-V words inside the VPU, so the same ground covers them.

| Fact | Evidence |
|---|---|
| S-mode is entered with `VS` = 3 (Dirty) at all five widths | `sstatus=0x8000000200000600` in the line `cacheflex: boot handoff` of `results/phase3/vlen_*/run/kernel_log.txt` |
| OpenSBI turns `VS` on because `misa` has V. The kernel clears `FS` at boot and at trap entry, not `VS` | `mstatus_init()` in OpenSBI's `sbi_hart.c`; `Boot HART Base ISA : rv64imafdcv` in `console.log`; the kernel's `head.S` and `entry.S` |
| The two patches that keep `VS` Off (R14 item 6) are in the `linux/rvv` guest only, not in the bundle `90034efb2d39` that Phase 3 booted | `guest_sources_sha256` in `results/phase3/vlen_*/run/bundle_manifest.json` |
| No vector instruction completes. The firmware contains none. The kernel's only OP-V instruction is the `vsetvl` of `cf_vrestore`, behind `cacheflex_rvv_key`, which is off. In user mode `VS` is Off and `vsetvli` raises `SIGILL` | code sections of the booted `fw_payload.elf` and `vmlinux`; `T10_DIAG` in `console.log` |

Not measured: whether those boots fetched such words on a wrong path, and whether a boot on the fixed RTL takes the same number of
cycles. The receipts stay bound to the simulator that they name. The manager's first answer of the same day gave `mstatus.VS` = Off as
the reason; it followed a wrong statement in TASK-28's question, and this entry replaces it.

**2. Reserved OP-V words and killed vector instructions** (`ISA_ABI_SPEC.md` §1 `ISA-DEC-01`, §3; `SPEC.md` §2, §6 `SYS-11`). Item 6 of R14
is binding as a ratified decision; no spec edit is awaited. Under RVV 1.0 with Zvfh a reserved OP-V (`0x57`) encoding must raise
`illegal_instruction` before it is issued to the vector unit, with no change of architectural state, and a killed vector instruction
must release its load-queue entry. R17 implements this and `opv_decode` tests it.

**3. `mtval` / `stval` of `illegal_instruction`** (`ISA_ABI_SPEC.md` §3, §4 `ISA-CSR-01`). The full 64-bit value of `ISA-CSR-01` is for the
synchronous `spm_fault` trap. For `illegal_instruction` the RISC-V privileged architecture allows 0, and software reads the word from
memory at `mepc`/`sepc`. BOOM writes 0; that is compliant, and the tests that expect 0 are correct.

## R15 - Phase-4 U50 Linux, second round of clarifications (TASK-27)

Three answers from the owner to questions that R14 left open. No spec file changes. If this entry and a spec ever differ, the spec
wins.

**1. `LNX-T07b`** (`OS_LINUX_SPEC.md` §3 `LNX-026`, `SPEC.md` §2 `SYS-08`). It is a mandatory cell of G5C, so `LINUX_CF_PREEMPTIVE`
needs all of `LINUX_CF_SINGLE_TASK` and `LNX-T07b`, `LNX-T08`, `LNX-T09` and, on `u50_board`, `LNX-T14`. The table of R14 item 5 has
it. The board session judges the category that way (`PREEMPTIVE_NEEDS` in `fpga/u50/board/linux_console.py`).

**2. The guest side of `LNX-T13`** (`ISA_ABI_SPEC.md` §5 `ABI-LNX-01..03`, `IC-004`; `MICROARCH_HW_SPEC.md` §4 `MEM-001..009`,
`MEM-LNX-01`; `OS_LINUX_SPEC.md` §3). It is a test-only out-of-tree kernel module, separate from `/dev/cacheflex`, and `/dev/mem` stays
off. Of the guest's memory it maps only the reserved `HOST_SHARED` region. It cleans and invalidates the caches explicitly for the
DMA, enforces the isolation, and reports hashes to user space. A branch whose guest kernel can load modules may build it; without it
`LNX-T13`, `LINUX_CF_SINGLE_TASK` and `LINUX_CF_PREEMPTIVE` stay `BLOCKED` and name the missing module.

The kernel of the `LINUX_RVV` guest has `CONFIG_MODULES=y`, so TASK-27 built the module: `linux/rvv/hostshm` (`cf_hostshm.ko`, not
part of the CacheFlex driver), with the program `linux/rvv/src/cf_handoff_test.c` and `u50-run --handoff` on the host. Besides
`HOST_SHARED` it maps one page that is not memory, the L2 cache controller's registers (`CF_MM_L2_CTRL_BASE`): this SoC has no
`Zicbom`, and `Flush64` is its only way to clean or invalidate a line. User space can reach neither mapping. The exchange works against
the host mock and on Spike with a model of a non-coherent cache; neither is evidence for the matrix. `LNX-T13` stays `BLOCKED` on
`rtl_sim`, as the matrix says, and on `u50_board` until it has run on the card.

**3. The reserved OP-V erratum** (`MICROARCH_HW_SPEC.md` §3 `HW-011`, `HW-018`, `HW-SAFE-01`; `ISA_ABI_SPEC.md` §1 `ISA-DEC-01`, §3;
`SPEC.md` §2 `SYS-08`). Reserved OP-V encodings must trap as `illegal_instruction` before issue, and killed vector instructions must
release their load-queue entries. Every current U50 bitstream breaks this rule. The on-card receipts, the readiness matrix and the
bundle index name the erratum (`ERRATUM` in `fpga/u50/board/board_plan.py`), and it is a blocker of `U50-LNX-03`, `U50-LNX-04` and
`U50-LNX-05`. No completion claim is weakened for it. The RTL change belongs to the work item Phase2-Ocelot-OPV-Fix
(`3rdparty/chipyard/generators/boom`, VLEN 128 to 2048); it needs new bitstreams to reach the card.

## R16 - Phase-4 U50 Linux, third round of clarifications (TASK-27)

Two answers from the owner. No spec file changes. If this entry and a spec ever differ, the spec wins.

**1. What the module of `LNX-T13` may map** (`OS_LINUX_SPEC.md` §2 `OSK-017`, §3; `MICROARCH_HW_SPEC.md` §4; it makes R15 item 2
precise). Two ranges and nothing else: the `HOST_SHARED` region that the device tree reserves and, on a core without `Zicbom`, the
4 KiB register page of the SiFive L2 cache controller (`0x02010000`, `Flush64` at `0x02010200`, as the device tree's cache-controller
node says). The page serves only to clean and invalidate 64-byte-aligned physical addresses that were checked to lie in
`HOST_SHARED`. User space gets neither mapping: no `mmap`, no flush of an address of its choice.
`linux/rvv/hostshm/cf_hostshm.c` keeps to that and refuses to load on a core whose device tree says `Zicbom`. The test
`test_the_handoff_module_is_for_the_test_alone` holds the source to it, the guest's program tries `mmap` and ranges outside the region
on every boot, and `spike_mailbox.py --zicbom` shows the refusal.

**2. Raw receipts of `u50-run`** (`VERIFICATION_SPEC.md` §6). The receipts that `u50-run` wrote on the card on 2026-12-27
(`results/phase4/u50-g5-oncard-*`) stay an archive: unchanged, with a map from SHA-256 to the files that exist
(`results/phase4/u50-g5-oncard-artifacts.json`), and counted by no gate. A gate counts only receipts that the `RESULT_SCHEMA`
validator accepts. A check that has only a raw receipt is not counted until a receipt of that kind is published for it.

## R17 - Ocelot reserved OP-V erratum, fixed (TASK-28)

The erratum of R14 item 6 and R15 item 3 (branch of TASK-27) and its RTL fix. No spec file changes; if this entry and a spec ever
differ, the spec wins. Rules: `ISA_ABI_SPEC.md` §1 `ISA-DEC-01` and §3, `MICROARCH_HW_SPEC.md` §3 `HW-011`, `HW-018`,
`HW-SAFE-01`.

**Erratum.** On every Ocelot revision before chipyard `80a7bec5` a reserved OP-V word (major opcode `0x57`) stops the core. The next
`vsetvl`, vector CSR access, vector load, store or register restore waits for ever, whichever privilege mode issued the word. A
word on a mispredicted path that is never retired does the same.

**Root cause.** Three independent faults in `3rdparty/chipyard/generators/boom`:

| Fault | Where | Effect |
|---|---|---|
| BOOM's `VDecode` matches OP-V words by format only, so every `funct6` / `vm` / `vs1` value was a legal vector instruction to it. The VPU's own check called every word legal that it did not know. | `exu/decode.scala`, `vsrc/vpu/tt_vec_illegal.sv` | The word takes an entry of the VPU's 8-entry vector load queue, and no unit ever returns a result for it. The queue drains in order, so everything after it waits. |
| Arithmetic vector instructions go to the VPU speculatively. One that was killed while it waited in the issue FIFO was still handed to the decoder. | `vsrc/vpu/tt_vpu_ovi.sv`, `tt_vec_div_unit.sv` | A killed instruction takes a load-queue entry and runs to completion: a reserved one never, a long divide after thousands of cycles. |
| The step counter of element-serial operations (`vec_autogen_s.replay_cnt`) was sized with a package constant `VLEN = 256`, whatever the width of the core. | `vsrc/vpu/tt_briscv_pkg.svh` | Above 512 steps the loop is cut short. `vslide*` and `vrgather*` (two steps per element) leave the elements from 256 on unwritten (`VLEN >= 512`). `vred*`, `vwredsum*` and `vcompress` with 1024 elements or more never finish and hang the core, executed or killed (`VLEN >= 1024`). |

**Fix.** boom `89bfeba5`, `680e095b`, `abf2db00`; chipyard `80a7bec5dcdc7fa19e9a80b63852cf01565d5533`. The CacheFlex overlay copies of
`decode.scala` and `execution-units/ovi.scala` carry the same change.

1. `RvvOpvLegal` (`exu/rvv_opv_legal.scala`) is the exact set of OP-V words that RVV 1.0 with Zvfh defines. Every other OP-V word
   raises `illegal_instruction` in BOOM's decoder: no issue slot, no OVI request, no load-queue entry. An assertion at the OVI
   request port guards it. The CacheFlex encodings use other opcodes and are untouched.
2. `tt_vec_illegal` rejects the same words again at issue, and with them the cases that depend on `vtype` or `vstart`, which the
   decoder can't see: floating point at `SEW = 8` (except the int8 <-> FP16 conversions), `vwredsum[u]` with `vstart != 0`, and masked
   `vmerge` / `vfmerge` into `v0`. These trap precisely as well.
3. A killed word leaves the issue FIFO without being handed over, so it takes no load-queue entry. A divide that was already under
   way when it was killed ends with the element in progress.
4. The step counter covers a register group of the largest supported `VLEN`.

`mtval` / `stval` of these traps is 0, as for every `illegal_instruction` that this BOOM raises. That is compliant (addendum to R14
item 6, answer 3).

**What it closes.** `BL-GAP-FP-SEW8` (floating point at `SEW = 8` did not trap) and `BL-GAP-SEW8-PERMUTE` (elements from 256 on of
`SEW = 8` permutations) of the Phase-1 report, which stays as it was signed off, about the RTL it names. The other gaps of that report
are unchanged, `BL-GAP-VDIV` included: signed 8-bit divides are still wrong, and an executed divide of more than 64 elements still
outlasts BOOM's 8192-cycle watchdog assertion, because Ocelot divides one element after the other. `opv_decode` leaves such executed
divides out; killed ones are in it.

**Left as it is.** A killed element-serial operation that has already left the FIFO runs to its end, at most about 4100 cycles at
`VLEN = 2048`. That is a delay, not a stall. `vmv<nr>r.v` with `vtype.vill` set raises no exception, as before.

**Evidence** (`results/phase2/`, Verilator, ascending widths, BL before CF, all on simulators built from the pins above):

| Suite | Result at 128, 256, 512, 1024 and 2048 |
|---|---|
| `opv_decode/`: every reserved and every legal class, executed and killed on a wrong path, with M, S and U mode in turn, `vtype`-dependent words, element-serial results against a scalar model; each followed at once by `vsetvl`, vector CSR accesses, a register group restore or loads and stores | PASS on BL and CF: 9700 cases per simulator at 128 and 256, 4074 from 512 on; `mepc`/`sepc`, cause and `mtval`/`stval` exact, no RTL assertion |
| `opv_kernel_restore/`: the programs of `results/phase4/u50-linux-rvv` that stop the core on the RTL of the U50 bitstreams, the unpatched kernel's code included | PASS on CF |
| `vstart_rvv/`: the restart regression of the previous fix, repeated | PASS on BL and CF: 1272 cases at 128, 1333 from 256 on |
| `opv_decode/regression.json`: the Phase-1 RVV suite and the CacheFlex qualification images against their published verdicts, case by case | PASS: no case that passed before fails now. RVV suite: all of it at every width, and only `arith_div` still fails (`BL-GAP-VDIV`, the same cases as before). Newly passing are the `BL-GAP-FP-SEW8` trap case at every width, the four `BL-GAP-SEW8-PERMUTE` cases at 2048, and the `vstart` probes that the previous fix repaired. CacheFlex images: program cycles within 0.5 % of the published ones. **Not run**, because a run was limited to two hours: unfused attention at 128 and all attention images at 2048. At 2048 `cf_vm` was run as two programs that share the work (`split_image.py`), not whole; both pass |

`tests/rtl` checks the two legality predicates against each other for every OP-V word class and against the assembler's own table, and
judges the published result buffers again.

**The same tests before the fix** (`opv_decode/before_fix.json`; the Phase-1 BL simulators, boom `419cb949`, which also predate the
vector restart fix; an earlier and slightly smaller case table):

| VLEN | Cases | Result |
|---|---|---|
| 128 | 3076, all but 3 of them reserved words | 2535 stop the core, 84 raise no exception, 457 pass (words on a wrong path that never reached the VPU among them) |
| 128 | 6481, legal words and illegal operands | 156 illegal operands raise no exception; 16 cases with a divide or square root at `SEW = 8` floating point stop the core; so do 2 legal divides of 128 elements (`BL-GAP-VDIV`, see above) |
| 512 | 143, element-serial results | 18 wrong, from element 256 on |
| 512 | 602, legal words killed | all pass |
| 1024 | the same 602 | 7 stop the core |
| 2048 | the same 602 | 13 stop the core |

**Receipts of earlier RTL.** `results/phase1`, `results/phase2/vlen_*` and `results/phase3` stay bound to the simulators they name. By
manager sign-off the `LINUX_SCALAR_ONLY` receipts of `results/phase3` need no rerun: that guest runs with `VS` on in its firmware and
part of its kernel but completes no vector instruction (addendum to R14 item 6, answer 1). No equivalence proof and no `G5L-RTL` rerun was
made.

**U50.** Every bitstream made so far has the erratum (`OCELOT-RESERVED-OPV` in `fpga/u50/board/board_plan.py`). `U50-LNX-03`,
`U50-LNX-04` and `U50-LNX-05` need new ones, built from these pins or later ones. `G5C-RTL` has to run on simulators of these pins.

## R18 - DEC-SYS22-FPGA-BUILD-OVERLAP-2026-12-30: overlapped offline U50 FPGA builds

*Date:* 2026-12-30
*Spec basis:* `SPEC.md` §4 (`DEC-SYS22-FPGA-BUILD-OVERLAP-2026-12-30`), `SPEC.md` §6 (`SYS-22`), `U50_FPGA_HOST_SPEC.md` §2, `VERIFICATION_SPEC.md` §1
*Mirrored in:* `contracts/interface_registry.json` (`hardware_profiles.qualification_order`)

### Scope

Offline U50 FPGA builds only — `BUILD-06` (OOC synth), `BUILD-07a` (OOC P&R), and `BUILD-07b` (Flow A `.xclbin` link) — in independent mutable build/cache/temp directories (evidenced by receipts, `build_order.json`, and committed launch scripts/args), carving out serialized/locked post-build audits (`audit_link_cattrip.py` / `link_cattrip.json`). `u50_board` (`BUILD-08`/`09`, `U50-B*..LNX*`), RTL sim (`G1`, `G3`, `G5C-RTL`), and functional gates stay strictly ascending `128 → 2048`, BL before CF.

### Binding conditions

1. **Ascending start order per stage and variant:** Per stage (`BUILD-06`/`07a`/`07b`) and variant, starts ascend by VLEN (`128 → 2048`), BL before CF per width, using `execution.start_utc` of the receipt-producing run and excluding stopped attempts without a receipt when disclosed in `build_order.json`.
2. **Independence, `BUILD-07b` acceptance, readiness holds, and reruns:** `BUILD-07b` may start before `BUILD-06`/`07a` only if it consumes none of their outputs, and `BUILD-07b` is accepted as `PASS` only after `BUILD-06` and `BUILD-07a` `PASS` in its profile. Hold qualification credit and profile/bundle readiness marks until the next-narrower width of the same stage/env/variant (and same-width same-stage BL for CF) passes or has a `SPEC.md` §4 disposition (`FAIL`/`BLOCKED`/`UNSUPPORTED`, e.g., `1024/2048` per `SPEC.md` §4, `U50_FPGA_HOST_SPEC.md` §2 `FPGA-LNX-01..02`, `MICROARCH_HW_SPEC.md` §1 `HW-015`), rerunning dependent wider/CF builds if a prerequisite fix changes inputs.
3. **Receipt integrity and full disclosure:** Every receipt is `RESULT_SCHEMA`-valid with `execution.start_utc`/`end_utc`, independent per-SLR utilization, timing (`WNS`/`TNS`/`WHS`/`THS`/`WPWS`/`TPWS`), CDC, and SHA-256 artifacts (never sharing `07a`/`07b` or cross-profile numbers), and `build_order.json` discloses all stopped/aborted/failed attempts.
4. **Safety and signoff preservation:** Keep `BUILD_REPRO_SPEC.md` §4 safety caps and full `link_signoff.py` + `audit_link_cattrip.py` gates with zero waivers.

### Pre-decision runs

Pre-decision runs are judged retroactively under conditions (1)–(4): rerun in order any profile with insufficient evidence or changed prerequisite inputs, and correct/disclose premature readiness marks in pre-decision summaries.

### `SPEC.md` §2 rationale and evidence

* **Rationale:** Isolated EDA builds from immutable pinned inputs preserve netlists, timing, CDC, and CATTRIP safety while cutting multi-hour wall time; readiness holds and reruns on input-changing fixes preserve `SYS-22`.
* **Evidence:** `results/phase4/2026-12-30/20261230T060000Z-u50-soc-r7/` (`build_order.json`, `SUMMARY.md`, 18 `BUILD-06`/`07a`/`07b` receipts for `128`/`256`/`512` BL/CF plus `1024`/`2048` dispositions), checked by `tests/fpga/test_u50_flow_receipts.py`, `link_signoff.py`, and `audit_link_cattrip.py`.

### Registry version exception (prose-only)

Per `SPEC.md` §2 and `contracts/interface_registry.json` (`registry.change_policy`), mirroring `DEC-SYS22-FPGA-BUILD-OVERLAP-2026-12-30` updates only the prose string `hardware_profiles.qualification_order` and changes no binary ABI, register/CSR offset, opcode, UAPI struct, profile table entry, or schema field in `contracts/generated/*`. Therefore `registry_version` remains `1.0.0` as an explicit prose-only exception, and the registry SHA-256 distinguishes the updated state.

## R19 - SPE-704: `u50_board` `runtime_mode == "none"` receipt contract (`TASK-88`)

### What changed
- Added `result_schema.pass_rules.u50_board_runtime_mode_none` to `contracts/interface_registry.json`, regenerated `contracts/generated/result_receipt.schema.json` via `python3 contracts/gen_contracts.py --generate`, and enforced identical validation in `contracts/cfcontracts/receipt.py` and `tests/oracle/cforacle/receipts.py`.
- Scoped relaxation of `by_environment.u50_board.paths` (guest-execution fields such as `workload.binary_sha256`, `config.board.guest_image_sha256`, `measurements.cycles`, `measurements.clock_hz_measured`, `measurements.host_transfer_s`, `correctness.output_sha256`), SW-009 `numeric.environments`, and `cf_counter_rule` (`spm_reads`/`spm_writes`/`spm_bridge_ops`) applies **solely** to the closed 12-ID `u50_board` `runtime_mode == "none"` set:
  - `{U50-B01, U50-B02, U50-B03, U50-B04, U50-B05, U50-B06, U50-P07, HOST-T01, HOST-T02, HOST-T05, HOST-T10, HOST-T11}`.
- Any other `test_id` with `environment == "u50_board"`, `runtime_mode == "none"`, `status == "PASS"` (including `U50-B07`, `U50-B08`, `U50-P05`, `HOST-T03`, and all `U50-V*`/`U50-S*`/`U50-W*`/`U50-C*`/`U50-LNX*`/`FPGA-HW*` guest tests) is rejected fail-closed.
- Guest-execution `u50_board` receipts (`runtime_mode` in `{"bare_metal", "linux_guest"}`) remain completely unchanged: full guest, numeric, and SPM counter rules still apply.
- Concrete artifact kinds and per-ID required fields for the 12-ID `none` set:
  - Common: `correctness.verdict == "PASS"`, `config.board.{sku, serial, pcie_bdf, shell_version, xrt_version, bitstream_sha256}`, and artifact `kind == "board_session"`.
  - `U50-B01`, `U50-B04`, `HOST-T01`, `HOST-T11`: `measurements.{power_w, thermal_status}` + `kind == "host_tool_receipt"`.
  - `U50-B02`, `U50-B05`: `kind == "board_tool_log"`.
  - `U50-B03`: `kind == "cattrip_attestation"`.
  - `U50-B06`, `U50-P07`: `workload.binary_sha256`, `config.board.guest_image_sha256`, `measurements.{host_transfer_s, power_w, thermal_status}`, `kind == "host_tool_receipt"`, plus cutoff-bounded `config.board.telemetry_source` (`execution.start_utc < 2026-12-31T00:00:00Z`; absent/null at or after cutoff or if `start_utc` is missing/unparseable; for `U50-B06`, `telemetry_source.test_id == "U50-B04"`; `(path, sha256)` must match `artifacts[]` and on-disk validation verifies `test_id`, `config.board.serial`, `measurements.{power_w, thermal_status}`, same `board_session` directory, and referenced `start_utc < 2026-12-31T00:00:00Z`).
  - `HOST-T10`: `workload.binary_sha256`, `config.board.guest_image_sha256`, `measurements.{power_w, thermal_status}`, `kind == "host_tool_receipt"`.
  - `HOST-T02`, `HOST-T05`: `workload.binary_sha256`, `config.board.guest_image_sha256`, `kind == "host_tool_receipt"`.

### Provenance & semantic notes on specific `none` IDs
- **`HOST-T02` and `HOST-T05` refused-ELF hashes:** Both tests verify fail-closed rejection of mismatched or invalid guest ELFs prior to execution; their `workload.binary_sha256` and `config.board.guest_image_sha256` record the SHA-256 of the refused ELF and trace to `INDEX.json` / `image_manifest` / `guest_elf`.
- **`HOST-T02` bitstream hash:** `config.board.bitstream_sha256` records the SHA-256 of the deliberately mismatched loaded `.xclbin` against which the host library/CLI refuses to load/run the guest ELF.
- **`HOST-T10` step 01:** Exercises a device-side `START_REJECTED` condition where the control register rejects the launch before any guest instruction runs, so no guest executes (`runtime_mode == "none"`).

### Rationale and compatibility exception (`registry_version == "1.0.0"`)
- Physical Alveo U50 preflight (`U50-B01..U50-B06`), DMA staging (`U50-P07`), and host-tooling/negative-path (`HOST-T01`, `HOST-T02`, `HOST-T05`, `HOST-T10`, `HOST-T11`) tests execute on the card without launching a guest binary, so requiring guest `cycles`, `clock_hz_measured`, `output_sha256`, numeric tolerances, or SPM counters was structurally unsatisfiable without misclassifying them as `build_only`.
- Matching the `R12` compatibility exception pattern, `registry_version` remains `"1.0.0"`: no binary ABI, register/CSR offset, opcode, UAPI struct, or profile table entry changes; all existing `bare_metal` and `linux_guest` `u50_board` receipts remain valid with identical semantics; only the closed 12-ID `runtime_mode == "none"` branch is tightened and formalized in `result_receipt.schema.json`.

### Verification evidence
- Contract and oracle parity tests in `tests/test_receipt_schema.py` and `tests/oracle/test_oracle_receipts.py` exercise the 12-ID allow-list, fail-closed rejection of non-allowlisted IDs, per-ID required fields and artifact kinds, `telemetry_source` pre/post-cutoff and on-disk consistency checks, and validator parity.
- Producer updates in `fpga/u50/board/board_plan.py`, `fpga/u50/scripts/run_u50_flow.py`, and `host/cli/u50_cli.c` are verified by `scripts/check_contracts.sh`, `scripts/check_oracle.sh`, `scripts/check_host_sw.sh`, `scripts/check_fpga.sh`, and `scripts/check_sw.sh`.

## Worker-level choices (needing confirmation where noted)

* **W1C semantics:** W1C applies to the instruction's explicit operand, never to merged RMW data. `csrrs`
  can't clear or forge FAULTS, and `csrrs`/`csrrc` with a zero operand is not a write (so `spm_status` reads
  normally).
* **RoCC exclusivity:** 12 overlaps with rocket `CUSTOM0*`/`CUSTOM1*` and the Rocket-only SCIE opcode
  pattern are gated (`usingRoCC` / `useSCIE`). CacheFlex configs must elaborate with `BuildRoCC == Nil`
  (`contracts/conflict_audit.json`).
* **Tolerance K for attention:** `K` = the reduction length of each contraction (`head_dim` for QK^T, `tokens`
  for PV), and `max(head_dim, tokens)` for end-to-end outputs. Confirmed by the owner (R8).
* **PLAT-01..06 split:** one check per requirement in BUILD_REPRO_SPEC §1, because the spec groups them
  without numbering. Needs confirmation.
* **pytest provisioning:** nothing may be installed. `scripts/lib/common.sh` `cf_find_pytest` uses, in order,
  `CF_PYTEST_PYTHON` (authoritative when set), `python3 -m pytest` (then `python3.13`/`3.12`/`3.11`), a `pytest`
  executable on PATH, and finally the Python interpreters bundled with EDA tools already on the server (today
  Cadence IC251's Python 3.12, pytest 8.3.3, because the system `python3` has no pytest). There is no jsonschema
  package, so `contracts/cfcontracts/minischema.py` evaluates the generated schemas and fails closed on
  unsupported keywords.
* **`spm_allocate` and ENABLE:** the confirmed spilled restore runs `spm_allocate` before the incoming
  `spm_ctl` write, so `spm_allocate` no longer requires `spm_ctl.ENABLE == 1`. ENABLE gates only the SPM data path
  (`spm_ld`/`spm_st`/`spm_cp`/`spm_wb`); `spm_deallocate` and `spm_config` never checked it.
* **Fail-closed PASS evidence (VERIFICATION_SPEC §6, CHG-6 review):** `result_schema.pass_rules` now checks
  values, not just presence. `value_formats` requires every SHA-256 path to be 64 lowercase hex and every git
  revision 40 lowercase hex. FPGA PASS needs LUT/FF/DSP/BRAM/URAM numbers >= 0 for both U50 dynamic SLRs
  (`SLR0`, `SLR1`). The SW-009 `numeric` rule makes the policy named in `correctness.tolerances` bound the
  receipt's own `norm_error`, `rtol` and `atol` (K-scaled policies also need an integer `correctness.k > 64`),
  and requires `nan_inf_count == failing_elements == 0`. `arm_reference_gem5` stays on its 5% comparator.
* **CHG-7 review fixes:** `CF-OFF` (CF RTL present, 0 SPM; BENCHMARK_PERF_SPEC §1) joins `BL*` as a zero-SPM
  variant whose PASS receipts must report zero SPM counters. Arm PASS receipts must carry the cacheflex-ae SHA
  pinned in `contracts/source_lock.json` (`pinned_revisions`), and the generated schema embeds that pin, so
  `gen_contracts.py --check` drifts when the pin moves. U50 PASS receipts require `workload.binary_sha256`
  (HREG-08..13). `check-sources`/TT-01 count untracked, non-ignored files as dirty in the parent and in every
  pinned checkout.
* **CHG-8 review fixes:** `result_schema.pass_rules.spm_ways_rule` ties `config.spm_ways` to the variant
  (BENCHMARK_PERF_SPEC §1). `BL*` and `CF-OFF` have 0 ways, `CF-SPM1/2/4` have exactly 1/2/4, and any other CF variant
  has 1..`max_spm_ways` (7), in every environment. SW-009 K now comes from `workload.shape`, frozen as
  `{op, dims}` (`numeric.shape_format`/`shape_ops`; the specs only say "shape"; owner-confirmed, R8). The `gemm` op has dims `M, N, K`
  (BLIS, reduction length `K`); `attention` uses `max(head_dim, tokens)`; `elementwise` and `data_movement` use 1.
  `fp16_accum_large_k` is valid only when that reduction length is > 64. A reported `correctness.k` must equal it, so
  a 64x64x64 GEMM is held to `atol <= 1e-3`. The JSON Schema enforces the shape format and a reduction dim > 64
  under the K-scaled policy; the `k ==` reduction-length check is validator-only. `minischema` gained
  `additionalProperties`, but only in schema form, so every dim must be an integer >= 1.
* **Domain check exit contract:** once a domain suite (`tests/{sw,rtl,linux,host,fpga}`) exists,
  `check_{sw,rtl,linux,host_sw,fpga}.sh` exit 0 only when the preflight passes and the suite has at least one
  passing test and no failures. A preflight or domain failure exits 1, and a suite that only skips counts as
  failing. Without a suite, a started domain exits 3 (NOT_RUN, never PASS), so sources without tests fail closed.
  A domain that provably has not started instead exits 0 on a passing preflight, with its gates printed as NOT_RUN
  and no PASS claimed. `check_oracle.sh` already used this rule. It is needed because this branch adds the five
  scripts, which are the checks' `needs` files, so the coordinator now runs `sw-compiler`, `host-sw`, `linux-os`
  and the other domain checks on it and treats exit 3 as a failure. "Started" (`scripts/lib/domain_state.py`) covers
  exactly the checks' `.solace/coordination.json` component paths:
  * `sw/`, `host/`, `fpga/` (sw, host_sw, fpga) and `hw/`, `linux/` (rtl, linux) exist.
  * For rtl and linux, the sources inside pinned submodules (boom, rocket-chip and sifive-cache gitlinks, the
    `generators/chipyard` tree and the chipyard `Makefile`; the FireMarshal gitlink) differ from the frozen
    Phase-0 baseline `contracts/domain_baseline.json`, or a checkout below them is dirty or off its recorded
    commit.

  Anything that cannot be verified counts as started. The baseline is frozen by hand and is never regenerated.
  `check_contracts.sh` and `check_oracle.sh` pass on real tests; until the oracle worker lands `tests/oracle`,
  `check_oracle.sh` reports the oracle domain as NOT_RUN without failing.
* **Restore details (OSK-012, R9):** `ctx.way_mask` comes from the per-thread descriptor, not the global
  `ACTIVE_WAYS` mirror, which may also cover other contexts' retained ways. Only the slots of `ctx.way_mask` inside
  the saved window are refilled, so a window smaller than a way restores without a `BOUNDS` fault.
* **Partially populated windows (OSK-012, R10):** of the two options ISA_ABI_SPEC §4 allows, the registry freezes the
  zero-fill; there is no spill-valid tracking. Before `spm_deallocate(ctx.way_mask, PRESERVE = 1)` the kernel zeroes the
  backing line of every in-window slot of `ctx.way_mask` with ordinary stores, then `fence rw, rw`. The spill then
  overwrites only live `X_STATE` lines: its L1 shootdown and ack-gated normal-L2 invalidation keep the spilled data newest,
  and slots the thread never touched refill as zeros (`V-017`, `LNX-T08`). `X_STATE` slots tagged with another `OWNER_ID`
  are wiped without a backing write, so a spill never copies cross-owner data.
* **Memory-map extra region:** the registry also freezes the testchipip `BOOT_ADDR_REG` at `0x0000_4000`, which is in the
  generated DTB and inside the boot window below `0x0010_0000`. MICROARCH_HW_SPEC §4 does not name it
  (`memory_map.spec_ratification`).
* **FW-T03 ISA string rule (TASK-16 refinement of the owner's earlier FW-T03 / CC-T10 ruling):** the single-letter
  extensions of a manifest `isa_string` (g = imafd) must equal the ELF `Tag_RISCV_arch`'s, unchanged. A multi-letter
  extension of the ELF is accepted only if the `isa_string` declares it or a declared extension implies it
  (`sw/compiler/cacheflex_asm.py` `ISA_IMPLIES` / `isa_closure`: m -> zmmul, f -> zicsr, d -> f, v -> d + zve64d +
  zvl128b, the zve* chain, zvl<N>b -> zvl<N/2>b, and unversioned i -> zicsr + zifencei). This replaces a fixed allow-list
  that accepted an `rv64imafd_zve32x` vector image declared as `rv64imafd`. The rule was checked against GCC 13.2.0's own
  `-march` expansions (`tests/sw` `test_isa_string_rule_implied_and_undeclared_extensions`).
* **Spec-text conformance:** `tests/test_contracts.py` (`test_spec_*`) parses the spec tables and frozen bullets (ISA
  encodings, CSR bitfields, prototypes and ioctls, `cf_caps_t`, SW-009, host registers and `HOST_REG_BASE`, profiles, L2
  geometry, memory map, boot modes, receipt enumerations, W1-W7, LNX-OVL-01) and compares them with the registry, so a spec
  edit that leaves the registry behind fails `check_contracts.sh`.

## Resolved discrepancies

* AUD-02 (`results/phase0/cross_spec_audit.md`, TASK-2 audit commit `fa74af3`) proposed a different subcode table and
  `spm_off % vlenb` alignment. The owner's answers (R6) keep the registry's subcode table 0x01-0x08 and adopt
  `spm_off % vlenb` for `spm_ld`/`spm_st`, replacing the earlier `spm_off % min(vlenb, 64)`. Bridge translation
  and backing faults stay on cause 24 (`BRIDGE_XLATE`, `BACKING_PMP_WRAP`).
* `COMPILER_SW_SPEC` §3 used to show a 3-field `cf_caps_t` (`abi_version`, `flags`, `vlen_bits`). With R10 it shows the
  owner-confirmed 32-byte 8-field struct (SPE-69), field for field the registry's `runtime_api.caps_struct`.
* `MICROARCH_HW_SPEC` §4 used to propose MMIO `0x0200_0000`-`0x1FFF_FFFF`, which leaves out the Chipyard UART at
  `0x5400_0000`. With R10 it ratifies the DTB-verified window `0x0200_0000`-`0x5FFF_FFFF` and the registry's regions
  (`memory_map.spec_ratification`).
* `host_registers.control_rules` START rule (TASK-13, owner answer to the U50 shell questions; SPE-132 / `HREG-01..13`,
  spec text SPE-153 / SPE-154) used to say "ENTRY_PC / IMAGE / RESULT ranges are 4-byte aligned, non-overlapping (unless
  in-place is declared)". It now states the HREG v1 rule that `host/src/u50_mock.c` and `fpga/u50/rtl/cf_u50_hreg_ctrl.sv`
  enforce: START needs `BUSY == 0`, sticky `DONE == 0`, sticky `FAULT == 0` and `HBM_READY == 1`; a state rejection sets
  `ERROR_CODE 0x01` for `BUSY`, `DONE` or `!HBM_READY`, while with `FAULT == 1` the already-latched fault code (and
  `FAULT_PC`) is kept - as for every rejected command, until `CLEAR_DONE_ERROR` or `SOFT_RESET`; then `ENTRY_PC` 4-byte
  aligned inside `[IMAGE_ADDR, IMAGE_ADDR + IMAGE_SIZE)`, `IMAGE_ADDR` / `RESULT_ADDR` 4 KiB aligned, non-zero wrap-free
  sizes inside the DRAM window, and no IMAGE / RESULT overlap at all (ABI `0x00010000` has no in-place flag), else
  `ERROR_CODE 0x02`. No constant, encoding, offset, field or layout changed; the generated artifacts differ only in the
  registry SHA-256.
* **Owner exception - `registry_version` stays `1.0.0` for the `HREG-MAP-1` reconciliation above** (granted by the SOLACE
  Manager / owner under `SPEC.md` §2, TASK-13). `change_policy` would ask for a PATCH bump, but the change is prose-only
  and reconciles the text with already-ratified SPE-132 behaviour, while `contracts/cfcontracts/receipt.py` rejects
  receipts whose `spec_revisions.interface_registry_version` differs from the registry and `tests/test_contracts.py` pins
  `1.0.0`: a bump would invalidate every committed receipt for no behavioural change. `change_policy` now names this
  exception (prose-only reconciliations keep the version; an owner exception is recorded here).
* **CC-001..005 toolchain identity (SPE-182; owner answers to TASK-16 questions).** The owner confirmed that
  `COMPILER_SW_SPEC` §2 with SPE-182 means: (1) only the GCC compiler driver maps to `gcc` (`gcc`, `*-gcc`,
  `*-gcc-<version>` with a suffix that starts with a digit), and the binutils wrappers `*-gcc-ar` / `*-gcc-nm` /
  `*-gcc-ranlib` are `tool:<escaped_basename>`; (2) binutils that the build / verification pipeline runs on its own
  products (`objdump`, `readelf` for verify-elf, disassembly and round-trip) are invoked toolchain executables
  (`tool:<escaped_basename>`); (3) compiler / C++ runtime libraries named on the link line count as linked even under
  `--as-needed`, and a GNU ld script (e.g. `libgcc_s.so` with `INPUT` / `GROUP` / `AS_NEEDED`) is recorded as the runtime
  library files it names (`libgcc_s.so.1`, `libgcc.a`), not as the script. `sw/compiler/cacheflex_asm.py`
  (`toolchain_identity`, `exec_role`, `linked_runtime_libraries`) implements this. For the pinned GCC 13.2.0 the guest
  identity is `gcc, cc1, as, collect2, ld, runtime:libgcc.a, tool:riscv64-unknown-elf-objdump,
  tool:riscv64-unknown-elf-readelf` with `commit = null` and a provenance note. It replaces the earlier fixed 7-component
  set, which always hashed `lto-wrapper` although this build never runs it.
