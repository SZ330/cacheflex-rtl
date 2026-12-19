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
| R5 | Manager, AUD-02 bitfield reconciliation | `spm_ctl`: `ENABLE[0] ACTIVE_WAYS[8:1] PRESERVE_DEFAULT[9] RES[15:10] OWNER_ID[31:16] FAULTS[39:32] RES[63:40]`; `spm_status`: `VLENB[15:0] MAX_WAYS[23:16] ACTIVE_WAYS[31:24] PENDING_BRIDGES[39:32] SPM_ISA_VERSION[55:40] NUM_SETS_LOG2[63:56]` |
| R6 | Owner answers, Phase-0 spec edits SPE-63..SPE-72 approved | `spm_ld`/`spm_st` need `spm_off % vlenb == 0` (LMUL <= 1); `spm_cp`/`spm_wb` fixed 64 B with `spm_off` and `reg_va` 64 B aligned; `spm_base`/`spm_bound` 64 B aligned; `spm_backing_ptr` 4 KiB aligned; mtval subcodes 0x01-0x08 and `OP_ID[55:52]`, `[51:48]` = 0, `OPERAND[47:0]` confirmed; 32-byte 8-field `cf_caps_t` confirmed; OSK-012 restore split into retained and spilled paths, installing the incoming `OWNER_ID` before any `spm_cp` refill (`spm_ctl.context_switch`); pytest discovery `CF_PYTEST_PYTHON`, then `python3 -m pytest`, then `pytest` on PATH |
| R7 | Owner confirmation (SPE-66) | `spm_base`/`spm_bound` bits [5:0] WARL 0 on CSR and `spm_config` writes, kernel `EINVAL` for unaligned windows; `spm_backing_ptr` 4 KiB alignment checked atomically before any spill write (`BACKING_PMP_WRAP`, 0x05); OSK-012 restore: retained = regs, `spm_ctl` (saved ENABLE/PRESERVE_DEFAULT/OWNER_ID, FAULTS = 0), verify; spilled = regs, `spm_allocate` (same absolute ways), `spm_ctl` (incoming OWNER_ID, ENABLE = 1, FAULTS = 0), `spm_cp` refill, `PENDING_BRIDGES == 0`, saved ENABLE, verify |
| R8 | Owner confirmation (CHG-8 receipt conventions) | `workload.shape` = `{op, dims}` (`gemm` M, N, K; `attention` tokens, head_dim; `elementwise`; `data_movement`) is authoritative; SW-009 K for end-to-end attention = `max(head_dim, tokens)`, per contraction `head_dim` (QK^T) or `tokens` (PV); grid receipts use the BENCHMARK_PERF_SPEC §1 mode names, functional/directed receipts may use `BL`/`BL-*` (0 SPM ways) and `CF`/`CF-*` (1..`max_spm_ways`) |
| R9 | Manager, OSK-012 multi-task alignment (SPE-76 spec review) | Save, check and spill the per-thread `ctx.way_mask`, never the global `ACTIVE_WAYS[8:1]` (which may hold other tasks' retained ways): verify `(ctx.way_mask & ~ACTIVE_WAYS) == 0` and spill with `spm_deallocate(ctx.way_mask, PRESERVE = 1)`; the spilled restore refills with `spm_cp` only the spilled slots inside the saved `[spm_base, spm_bound)` window (windows smaller than a 64 KiB way never trap `BOUNDS`), then waits for `PENDING_BRIDGES == 0` before restoring the saved ENABLE |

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
* **Domain check exit contract:** `check_{sw,rtl,linux,host_sw,fpga}.sh` exit 0 only when their preflight
  passes and their domain suite (`tests/{sw,rtl,linux,host,fpga}`) exists with at least one passing test and no
  failures. A missing suite exits 3 (NOT_RUN), a preflight or domain failure exits 1, and a suite that only
  skips counts as failing. `check_contracts.sh` and `check_oracle.sh` pass on real tests now; until the oracle
  worker lands `tests/oracle`, `check_oracle.sh` reports the oracle domain as NOT_RUN without failing.
* **Restore details (OSK-012, R9):** `ctx.way_mask` comes from the per-thread descriptor, not the global
  `ACTIVE_WAYS` mirror, which may also cover other contexts' retained ways. Only the slots of `ctx.way_mask` inside
  the saved window are refilled, so a window smaller than a way restores without a `BOUNDS` fault.

## Resolved discrepancies

* AUD-02 (`results/phase0/cross_spec_audit.md`, TASK-2 audit commit `fa74af3`) proposed a different subcode table and
  `spm_off % vlenb` alignment. The owner's answers (R6) keep the registry's subcode table 0x01-0x08 and adopt
  `spm_off % vlenb` for `spm_ld`/`spm_st`, replacing the earlier `spm_off % min(vlenb, 64)`. Bridge translation
  and backing faults stay on cause 24 (`BRIDGE_XLATE`, `BACKING_PMP_WRAP`).
* `COMPILER_SW_SPEC` §3 still shows a 3-field `cf_caps_t` (`abi_version`, `flags`, `vlen_bits`). The owner confirmed
  the 32-byte 8-field struct (SPE-69) and the registry follows it; the spec text changes through that approved edit,
  which is not yet in this tree.
* `MICROARCH_HW_SPEC` §4 proposes MMIO `0x0200_0000`-`0x1FFF_FFFF`, which leaves out the Chipyard UART at
  `0x5400_0000`. The registry ratifies the DTB-verified window `0x0200_0000`-`0x5FFF_FFFF` and records the change in
  `memory_map.spec_proposal_delta` (§4 asks for ratification against the generated DTB).
