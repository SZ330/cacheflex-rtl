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

## Worker-level choices (needing confirmation where noted)

* **W1C semantics:** W1C applies to the instruction's explicit operand, never to merged RMW data. `csrrs`
  can't clear or forge FAULTS, and `csrrs`/`csrrc` with a zero operand is not a write (so `spm_status` reads
  normally).
* **RoCC exclusivity:** 12 overlaps with rocket `CUSTOM0*`/`CUSTOM1*` and the Rocket-only SCIE opcode
  pattern are gated (`usingRoCC` / `useSCIE`). CacheFlex configs must elaborate with `BuildRoCC == Nil`
  (`contracts/conflict_audit.json`).
* **Tolerance K for attention:** `K` = the reduction length of each contraction, and `max(head_dim, tokens)`
  for end-to-end outputs. This is a clarification and still needs confirmation.
* **PLAT-01..06 split:** one check per requirement in BUILD_REPRO_SPEC §1, because the spec groups them
  without numbering. Needs confirmation.
* **pytest provisioning:** nothing may be installed, so the check scripts use an interpreter already on the
  server that provides pytest (currently Cadence IC251's bundled Python 3.12, pytest 8.3.3). There is no
  jsonschema package, so `contracts/cfcontracts/minischema.py` evaluates the generated schemas and fails
  closed on unsupported keywords.

## Open discrepancies (reported to the Manager)

* AUD-02 (`results/phase0/cross_spec_audit.md` on `solace/task/TASK-2`) also proposes a different subcode
  table (0x03 OWNER, 0x04 ILLEGAL_WAY_BITMAP, 0x05 SPM_DISABLED, 0x06 BACKING_PMP_WRAP,
  0x07 BUS_DENIED_CORRUPT, 0x08 CONFIG_SELECTOR). It also proposes `spm_off % vlenb` alignment and standard
  page/access-fault causes for `spm_cp`/`spm_wb`. The registry keeps the R1-ratified values: subcodes
  0x01-0x08 as above, `spm_off % min(vlenb, 64)` alignment, and `BRIDGE_XLATE`/`BACKING_PMP_WRAP` via cause 24.
* `COMPILER_SW_SPEC` §3 still shows a 3-field `cf_caps_t`. The registry follows R2's 32-byte struct.
