# ADR-L2-001: CacheFlex L2 topology: extend SiFive `InclusiveCache`

- **Status:** Accepted (Phase 0, ratified by the Manager; frozen in `contracts/interface_registry.json` v1.0.0)
- **Requirements:** `CPU-06`, `CPU-07`, `CPU-16`, `PLAT-07..10`, `HW-006..008`, `HW-BYPASS-01`, `ISA-VSTART-01`,
  `ISA-SPILL-01`, `ISA-BUS-01`, `CONV-ACTIVE-SLOT`
- **Pinned sources:** `3rdparty/chipyard` @ `0e7b0247`, `generators/sifive-cache` @ `02e002b3`,
  `generators/boom` @ `419cb949`, `generators/rocket-chip` @ `25230cf0` (`contracts/source_lock.json`).
  All paths below are relative to `3rdparty/chipyard/generators/sifive-cache/design/craft/inclusivecache/src/`
  unless stated otherwise.

## Context

CacheFlex turns ways of the private 512 KiB, 8-way, 64 B-line L2 into an architecturally visible scratchpad
(SPM) without a separate SRAM. `MICROARCH_HW_SPEC.md` (`CPU-06`) leaves the choice open between:

1. **Extending the existing SiFive `InclusiveCache`** that the supplied Bobcat configs already instantiate
   (`chipyard/src/main/scala/config/AbstractConfig.scala:63`, `WithInclusiveCache`), or
2. **Building a new tile-private L2** between the BOOM L1s and the system bus.

The supplied geometry already matches the spec: `WithInclusiveCache(nWays = 8, capacityKB = 512, ...)` in
`Configs.scala:46-58` gives `sets = 512 KiB / (64 B * 8 ways * nBanks)` = 1024 sets with one bank. With one
BOOM tile per SoC (`WithNSmallBooms(1)` in every `SmallBobcat*Config`) the shared coherence manager is private
to that tile in practice.

## Decision

**Extend `InclusiveCache` in place.** The tile-private L2 alternative is rejected (see Alternatives). Every
CacheFlex profile uses one L2 bank (`nBanks = 1`) and one BOOM tile. The `BL` profiles instantiate the
unmodified cache behaviour: all CacheFlex logic is parameter-gated and inert when CacheFlex is disabled
(`PLAT-07..10` "unchanged BL behaviour").

### Ratified design points

| # | Change | Hook (file:line @ pinned SHA) |
|---|---|---|
| D1 | `subBankingFactor = 8` (the default is 4) so the BankedStore row holds a full 64 B SPM slot per access and SPM, inner and outer ports can be arbitrated without starving normal traffic | `Configs.scala:50,58` (`portFactor = subBankingFactor`); `BankedStore.scala:76-81` (`rowBytes`, `numBanks`) |
| D2 | Directory state widened from 2 to **3 bits** to add **`X_STATE`** (SPM-owned slot) next to `INVALID/BRANCH/TRUNK/TIP` | `Parameters.scala:180,260-264` (`stateBits = 2`, state encodings) |
| D3 | `DirectoryEntry` gains a **16-bit `owner`** written on conversion from `spm_ctl.OWNER_ID` | `Directory.scala:29-35` (`dirty/state/clients/tag`), SRAM `cc_dir` at `Directory.scala:67` |
| D4 | **`io.ways` way-mask hook:** active SPM ways are excluded from victim selection, and `X_STATE` entries never produce a normal hit | victim LFSR and one-hot `Directory.scala:114-120` (mask at `:119`); hit vector `Directory.scala:129-133` (mask at `:130`) |
| D5 | **Dedicated BankedStore SPM port** (64 B slot read/write) arbitrated with `sinkC`/`sourceD` | `BankedStore.scala:59-71` (port list), ordering rules `:94-98` |
| D6 | **Dedicated outer bypass `sourceId`** (one extra id after the MSHR ids) for non-allocating `spm_cp` fetches, `spm_wb` writes and deallocation spills. These never allocate or evict a normal way (`HW-BYPASS-01`) | outer client `IdRange(0, out_mshrs)` at `InclusiveCache.scala:78` |
| D7 | **Directory same-tag bypass and MSHR probe race guards (`HW-SAFE-01`):** no normal MSHR may allocate, probe or write back a slot in `X_STATE` or in a way that is mid-conversion or mid-deallocation. The Directory's same-set write bypass also forwards the new `X_STATE`/owner, so a lookup racing a conversion never hits the old normal line. Conversion is an MSHR-serialised flow: a clean victim is invalidated, a dirty victim is written back exactly once, then the slot enters `X_STATE` with its owner | `MSHR.scala:84`; MSHR banks `Scheduler.scala:70-74`; write bypass `Directory.scala:108-109,125-138` |

### Lazy, active-slot conversion (`CONV-ACTIVE-SLOT`)

* `spm_allocate` only flips the way mask (D4). No flush happens; resident normal lines stay valid until touched.
* A committing `spm_ld`/`spm_st` converts exactly the 64 B slots touched by active elements. `spm_cp`
  converts its destination slot and `spm_wb` its source slot. On first conversion every byte the access does
  not write is zeroed. A squashed or faulting instruction converts nothing.
* Owner checks are **read-only Directory lookups** across every 64 B slot of the full span
  `[spm_off, spm_off + span)`. A converted `X_STATE` slot owned by another `OWNER_ID` raises `spm_fault`
  `OWNER_DISABLED` (0x03).

### `vl == 0` / `vstart >= vl` (`ISA-VSTART-01`, Phase-0 erratum 2)

All pre-checks run exactly as for `vl > 0`: VS/vill/LMUL, `ENABLE`, alignment, full-span bounds and allocation,
then read-only Directory owner lookups across every 64 B slot covering `[spm_off, spm_off + vlenb)`. That is 1
slot at VLEN 128/256/512, 2 at 1024 and 4 at 2048. A mismatching converted slot traps `OWNER_DISABLED`. The
lookups **never trigger a lazy conversion**. If everything passes, the op retires as a no-op with `vstart := 0`.
This needs a Directory read path that returns `state/owner` without starting an MSHR flow.

### `spm_deallocate` (Phase-0 erratum 3, `ISA-SPILL-01`, `ISA-BUS-01`)

* Blocks new SPM issue, drains the SPM LSQ and retained bridge records.
* In both modes, **only `X_STATE` slots are invalidated/wiped**. Lines still in normal state (`!= X_STATE`),
  left resident by lazy conversion, are preserved intact: never invalidated, written back or zeroed.
* `PRESERVE = 1` runs as a two-phase protocol over the compacted backing layout
  `PA = spm_backing_ptr + k * 64 KiB + set * 64`:
  0. Atomic pre-checks: 4 KiB alignment, no 64-bit wrap, and PMP/PMA on every 4 KiB page of the deallocated
     ways' span. Failure gives `BACKING_PMP_WRAP` with zero side effects.
  1. **Write-permission pre-probe:** one outer zero-mask `PutPartialData` (mask = 0) per backing line on the
     bypass `sourceId` (D6). Any `denied || corrupt` AccessAck gives `BUS_DENIED_CORRUPT` with zero writes and
     zero state change.
  2. **Spill:** only live `X_STATE` slots tagged with the current `OWNER_ID` are written. Unconverted slots and
     slots owned by another `OWNER_ID` get no backing write. For each spilled line, in ascending `(k, set)`
     order: L1 shootdown, a coherent full-line `PutFullData`, and **ack-gated** invalidation of any matching
     normal-L2 hit. The hit is invalidated only after that line's AccessAck returns `!denied && !corrupt`. The
     OS zero-fills the in-window backing range before the spill (OSK-012), so lines that are not spilled read
     back as zeros, never stale bytes.
  * **Transient failure:** if line `i` returns `denied || corrupt` after phase 1 passed, hardware halts and
    raises `BUS_DENIED_CORRUPT` (operand = failing line PA). Lines `0..i-1` form a committed spill prefix
    identical to the oracle's. The failing line's normal-L2 hit, every `X_STATE` slot, `ACTIVE_WAYS` and `rd`
    are unmodified, so the kernel can retry the whole deallocation.
* `PRESERVE = 0` wipes the selected ways' `X_STATE` slots with no backing write.

### Related frozen decisions this ADR depends on

* **CSR layout (AUD-02):** `spm_ctl` `ENABLE[0]`, `ACTIVE_WAYS[8:1]` (RO mirror of the D4 mask),
  `PRESERVE_DEFAULT[9]`, `OWNER_ID[31:16]` (the D3 owner source), `FAULTS[39:32]` W1C. `spm_status` `VLENB[15:0]`,
  `MAX_WAYS[23:16]` = 8, `ACTIVE_WAYS[31:24]`, `PENDING_BRIDGES[39:32]`, `ISA_VER[55:40]` = 0x0100,
  `NUM_SETS_LOG2[63:56]` = 10 (the D2/D3 Directory geometry).
* **RoCC exclusivity:** CacheFlex decode reuses custom-0/custom-1 patterns that BOOM decodes only when
  `usingRoCC` (`boom/src/main/scala/exu/decode.scala:622`). CacheFlex configs require `BuildRoCC == Nil`
  (`contracts/conflict_audit.json`, `AUDIT-RTL-02`).
* **Cause 24:** rocket `delegable_exceptions` (`rocket-chip/src/main/scala/rocket/CSR.scala:410`) must add
  `spm_fault` (24) and an OpenSBI overlay under `linux/opensbi/` sets `medeleg[24]` (`AUDIT-RTL-01`).
* **FP16 ISA gating:** BOOM FDecode (`boom/src/main/scala/exu/decode.scala:294-332`) has no scalar
  half-precision ops (FLH/FSH/FCVT.S.H), and standard Zvfh implies Zfhmin. So no ISA string or DTB advertises
  `zvfh`, `zfhmin` or `zfh`, and the global `-march` is `rv64imafdv`. Vector FP16 uses scoped
  `.option arch, +zvfh` regions or exact encodings (`guest_abi.fp16_isa_gating`). No L2 change depends on it.

## Alternatives considered

**Tile-private L2 between the BOOM L1s and the system bus (rejected).**

* It duplicates the 512 KiB SRAM, TileLink coherence and outer-memory plumbing that `InclusiveCache` already
  provides and has qualified. The new component would need its own dirty-eviction, probe and release logic
  before any CacheFlex work could start.
* It breaks the "unchanged BL behaviour" guarantee: BL profiles would compare against a different L2 than the
  supplied fork, invalidating the baseline (`TT-02..05`).
* It adds a cache level, or replaces the coherence manager, in every Bobcat config. That increases U50
  SLR/timing risk (`TT-09`) and diverges from the pinned Chipyard topology recorded in `source_lock.json`.
* The only benefit would be a tile-local SPM port. D5 gives the same benefit inside `InclusiveCache` with a
  dedicated BankedStore port.

## Consequences

* RTL changes are confined to `generators/sifive-cache` (D1-D7) and the BOOM SPM LSQ/bridge path, all landing
  in the canonical tree (`PLAT-01`) or versioned overlays in `hw/`.
* Directory SRAM width grows by `1 (state) + 16 (owner)` bits per entry when CacheFlex is enabled. BL profiles
  keep the original width.
* The verification plan must prove:
  - zero normal-way allocation or eviction on `spm_cp` misses (`V-021`);
  - normal-line preservation across `spm_deallocate`;
  - the committed-prefix behaviour on transient bus errors (`V-020`);
  - read-only owner checks at `vl == 0` (`V-022`).

## Open items (tracked in `contracts/readiness_matrix.json`)

`CPU-06`, `CPU-07`, `CPU-09` and `CPU-16` stay `NO` until D1-D7 are implemented and verified in RTL. This ADR
freezes the topology and the hook points only.
