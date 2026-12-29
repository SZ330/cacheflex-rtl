# ISA_ABI_SPEC.md — CacheFlex Custom ISA, Runtime ABI, Linux UAPI & Interface Registry

**Scope:** Single source of truth for the seven CacheFlex instructions, SPM address/domain semantics, narrow diagnostic sub-slot semantics, privileged CSRs, guest runtime ABI, Linux `/dev/cacheflex` UAPI, and cross-stack interface freeze rules.

**Ratification Rule:** Proposed concrete defaults in §§1–4 below must be verified for zero encoding/CSR conflicts against `3rdparty/chipyard/generators/boom` and the RISC-V toolchain in **Phase 0**, then frozen in a versioned machine-readable registry (`contracts/interface_registry.json`) with **human or designated review-agent approval**. No downstream RTL, compiler, OS, or host task may invent ad-hoc encodings or duplicate constants.

---

## 1. Seven Required CacheFlex Instructions
| Mnemonic | Operands (semantic) | Privilege | Architectural Effect | Ratified Phase-0 Encoding |
|---|---|---|---|---|
| `spm_config` | `rs1` (selector `0..3`), `rs2` (data) | S/M privileged | Update SPM CSR (`0=ctl,1=base,2=bound,3=backing`); `sel>=4` traps `spm_fault` | `custom-1` (`0x2B`), `funct3=000`, `funct7=0`, `rd=0` |
| `spm_allocate` | `rs1` (`[7:0]` way mask, `[63:8]=0`), `rd` (active) | S/M privileged | Assign L2 ways to SPM (leaving `>=1` cache way); illegal mask/upper bits trap `spm_fault` atomically | `custom-1` (`0x2B`), `funct3=001`, `funct7=0`, `rs2=0` |
| `spm_deallocate` | `rs1` (`[7:0]` mask, `[8]` preserve, `[63:9]=0`), `rd` | S/M privileged | Drain SPM/bridges, spill (`preserve=1`) or wipe (`0`), return ways; illegal mask/flags trap `spm_fault` atomically | `custom-1` (`0x2B`), `funct3=010`, `funct7=0`, `rs2=0` |
| `spm_ld` | `vd`, `rs1` (`spm_off`), `vm` (`inst[25]`) | User | Load single vector reg `vd` (`EMUL=1`) from thread-private SPM slot(s) | `custom-0` (`0x0B`), `funct3=000`, `[31:26]=0`, `vm=[25]`, `rs2=0` |
| `spm_st` | `vs3`, `rs1` (`spm_off`), `vm` (`inst[25]`) | User | Store single vector reg `vs3` (`EMUL=1`) to thread-private SPM slot(s) | `custom-0` (`0x0B`), `funct3=001`, `[31:26]=0`, `vm=[25]`, `rs2=0` |
| `spm_cp` | `rs1` (`reg_va`), `rs2` (`spm_off`) | User | Non-allocating coherent `64 B` read → SPM slot (64 B aligned) | `custom-0` (`0x0B`), `funct3=010`, `funct7=0`, `rd=0` |
| `spm_wb` | `rs1` (`spm_off`), `rs2` (`reg_va`) | User | Read `64 B` SPM slot → coherent regular-memory write (64 B aligned) | `custom-0` (`0x0B`), `funct3=011`, `funct7=0`, `rd=0` |

*Notes:* Encodings are frozen in `contracts/interface_registry.json` with zero RV64GCV/Ocelot overlap; `spm_cp`/`spm_wb` transfer a fixed **64 B** single slot across all widths (`128 → 2048`), requiring 64 B alignment on `spm_off` and `reg_va` (misaligned traps `spm_fault`).
- **Strict Decode & Reserved-Bit Check (`ISA-DEC-01`):** Hardware decode MUST check unused `rd == 0` (`spm_config`/`spm_cp`/`spm_wb`), unused `rs2 == 0` (`spm_allocate`/`spm_deallocate`/`spm_ld`/`spm_st`), and reserved `funct7`/`inst[31:26] == 0`; any non-zero bit MUST raise `illegal_instruction` with zero state change.

## 2. SPM Address Space, Way Conversion, and Narrow Sub-Slot Semantics
- **Independent thread-private namespace:** Each converted 64-byte L2 line is one **SPM slot** addressed by logical offset within `[spm_base, spm_bound)` owned by `owner_id`. SPM offsets are **not** guest virtual or physical memory pointers; pure `spm_ld`/`spm_st` bypass regular TLB, associative tag match, and coherence probes.
- **Bounds, `LMUL <= 1` & multi-slot span:** `spm_ld`/`spm_st` operate on a single architectural vector register (`LMUL <= 1`, `EMUL = 1`; `LMUL > 1` traps `illegal_instruction`). Bounds checks cover `[spm_off, spm_off + vlenb)` before any architectural side effect.
  - At `VLEN = 512 / 1024 / 2048` (`LMUL <= 1`): full-width vector = `64 / 128 / 256` bytes = `1 / 2 / 4` contiguous 64-byte slots (`spm_off % vlenb == 0`; misaligned traps `spm_fault`).
- **Diagnostic narrow widths (`VLEN = 128 / 256`) sub-slot contract (ratified):**
  - The physical SPM slot size remains **64 bytes** across all widths.
  - At `VLEN = 128` (`vlenb = 16 B`) and `VLEN = 256` (`vlenb = 32 B`), `spm_ld`/`spm_st` access naturally aligned `16 B` / `32 B` sub-slots within a 64-byte slot (`spm_off % vlenb == 0`; misaligned access traps).
  - Write byte-enables update only active unmasked bytes within the addressed sub-slot; **unaffected bytes in the same 64-byte slot and inactive/tail elements must be preserved** according to RVV `vta`/`vma` policy (default: tail-undisturbed / mask-undisturbed for memory writes).
  - `spm_cp`/`spm_wb` operate on fixed **64 B** slot granularity across all widths (`128 → 2048`), enforcing 64 B alignment, bounds, owner, and zero-partial-effect-on-fault atomicity.
- **Full `vstart != 0`, `vl == 0`, and Conversion Granularity Semantics (`ISA-VSTART-01`):**
  - Full RVV `vstart != 0` resume MUST be supported for BOTH **unmasked and masked** `spm_ld`/`spm_st` across all widths (`128 → 2048`); rejecting `vstart != 0` with `illegal_instruction` is forbidden, and any upstream Ocelot `tt_vpu_ovi` store hang at `vstart * SEW >= 32 B` MUST be fixed/mitigated for **both unmasked and masked** stores.
  - **`vl == 0` and `vstart >= vl` parity (frozen):** All pre-checks (`VS != Off`, `vill == 0`, `LMUL <= 1`, `ENABLE == 1`, alignment, full-span bounds `[spm_off, spm_off + vlenb)`, and read-only Directory owner checks across all 64 B slots covering `[spm_off, spm_off + vlenb)`) MUST execute before retiring as a no-op with `vstart := 0` and zero lazy conversions or memory side effects.
  - **Active-slot lazy conversion (frozen):** Only 64 B slots touched by an active element (`i in [vstart, vl)` with `vm == 1 || v0[i] == 1`) convert lazily. On first conversion of an unconverted slot, untouched bytes are deterministically zeroed (and first `spm_ld` to an unconverted slot returns zeros), preventing cross-owner leaks.
- **Lazy way conversion & `X` state:**
  - `spm_allocate` must not bulk-flush L2. On first SPM access to a slot in an allocated way, a clean resident cache line invalidates and a dirty resident line performs coherent writeback before acquiring state `X` and current `owner_id`.
  - Non-SPM ways remain conventional coherent cache ways.
  - `spm_deallocate` blocks new SPM issue, drains all SPM LSQ entries and post-retirement retained bridge records, spills live `X_STATE` slots to `spm_backing_ptr` (if `preserve=1`) or wipes/invalidates ONLY `X_STATE` slots (if `preserve=0`, preserving untouched clean/dirty normal cache lines `state != X_STATE` intact), and returns ways lazily to cache mode.
  - **Coherent & Fully Checked `preserve` Spill (`ISA-SPILL-01`):** On `spm_deallocate(preserve=1)`: (1) compacted backing PA is `PA(w, set) = spm_backing_ptr + k * 65536 + set * 64` where `k` (`0..m-1`) is ascending rank of way `w` in `dealloc_ways`; (2) Phase-1 atomic pre-checks MUST verify 4 KiB alignment, 64-bit wraparound, PMP/PMA/aperture write permissions on **every 4 KiB page** of `[spm_backing_ptr, spm_backing_ptr + m * 65536)` (deallocated ways only), and zero-mask outer `PutPartialData(mask=0)` write-permission pre-probes before mutating any way; (3) each spilled `X_STATE` line performs L1 shootdown + coherent outer `PutFullData` with normal-L2 hit invalidation deferred until `!denied && !corrupt` `AccessAck`; and (4) any TileLink `denied`/`corrupt` response raises precise `spm_fault` per §3 `ISA-BUS-01`.

## 3. Ordering, Speculation, and Precise Exception Rules
- **Dual-LSQ discipline:** `spm_ld`/`spm_st` enter only the dedicated SPM LSQ. `spm_cp`/`spm_wb` allocate coordinated entries in **both** the regular LSU/LSQ and SPM LSQ.
- **Coherence, Translation, Protection & Visibility:**
  - `spm_cp` performs a full Sv39 virtual-to-physical TLB translation (when `satp.MODE != Bare`), PMP/PMA permission check, and **non-allocating / non-destructive** coherent read (seeing newest older coherent stores without allocating into normal L2 ways) and cannot architecturally update SPM until commit.
  - `spm_wb` reads newest older SPM stores and performs a full Sv39 TLB + PMP/PMA checked coherent write visible under RVWMO (updating/invalidating any normal-L2 hit without allocating into normal L2 ways on miss).
  - **Mandatory `sfence.vma` / `satp` TLB Invalidation (`ISA-TLB-01`):** Any private or shared TLB used by `spm_cp`/`spm_wb`/bridges MUST wire real `sfence.vma` and `satp` invalidation signals from the core; hardcoding `sfence.valid := false.B` or retaining stale PTEs across `sfence.vma` is strictly forbidden.
  - **Bus-Error Faulting (`ISA-BUS-01`):** Any TileLink/AXI `denied` or `corrupt` response on `spm_cp`, `spm_wb`, or `preserve` spill MUST raise a precise `Causes.spm_fault` (`24`), latch `BUS_DENIED_CORRUPT`, and report the faulting address in 64-bit `mtval`/`stval`; silently ignoring or `printf`-only handling is strictly forbidden. Single-slot ops (`spm_cp`/`spm_wb`) and all `spm_deallocate(preserve=1)` Phase-1 faults (align/wrap/per-4KiB-page PMP/PMA/aperture + zero-mask `PutPartialData(mask=0)` pre-probes) MUST leave strictly zero observable RAM writes, zero dirty normal-L2 loss (normal-L2 hit invalidation gated on `!denied && !corrupt` `AccessAck`), and zero SPM/way/`rd` mutation.
  - Bridges may retire from the ROB before data installation completes, **provided** destination-side ordering records are retained until installation completes so younger conflicting loads/stores, fences, and context switches never observe stale data.
- **Precise traps & zero torn state:** A squashed or faulting instruction (page fault, bounds fault, owner mismatch, privilege fault, interrupt, or branch mispredict — including mid-transfer on multi-beat 1024/2048-bit accesses) must leave **zero architectural destination side effects**. For multi-line `spm_deallocate(preserve=1)`, on an unpredictable transient/dynamic mid-spill outer TileLink `denied||corrupt` at line `i > 0` after Phase-1 probing succeeded, hardware MUST halt remaining writes immediately, preserve the failing line's normal-L2 hit, all `X_STATE` SPM slots, `ACTIVE_WAYS`, and `rd` unmodified (retryable without SPM data loss), latch `BUS_DENIED_CORRUPT`, deliver failing `PA(w, set)` in 64-bit `mtval`/`stval`, and raise `Causes.spm_fault` (`24`), with lines `0..i-1` already acknowledged in the backing buffer defined as a committed spill prefix (matching the reference oracle identically).
  - Until Ocelot's BOOM/OVI/LSU precise vector+bridge trap path is verified, preemptive OS/Linux CacheFlex claims are marked `BLOCKED` (while non-preemptive bare-metal or `LINUX_SCALAR_ONLY` may proceed and be labeled explicitly).

## 4. Privileged SPM State & Proposed CSR Map
| Logical Register | Proposed Phase-0 CSR (Supervisor R/W) | Purpose & Save/Restore Rule |
|---|---|---|
| `spm_ctl` | `0x5C0` | `[0]` ENABLE, `[8:1]` ACTIVE_WAYS (RO), `[9]` PRESERVE_DEFAULT, `[15:10]=0`, `[31:16]` OWNER_ID, `[39:32]` FAULTS (W1C), `[63:40]=0` (WARL) |
| `spm_base` | `0x5C1` | Base logical SPM byte/slot offset; bounds-checked on every access |
| `spm_bound` | `0x5C2` | Exclusive upper SPM byte/slot bound; bounds-checked across full vector span |
| `spm_backing_ptr` | `0x5C3` | Page-aligned physical/kernel backing address for spill/fill; validated for ownership & lifetime |
| `spm_status` (RO) | `0x5C4` | `[15:0]` VLENB (`16..256`), `[23:16]` MAX_WAYS, `[31:24]` ACTIVE_WAYS, `[39:32]` PENDING_BRIDGES, `[55:40]` ISA_VER (`0x0100`), `[63:56]` NUM_SETS_LOG2 (`10`); write traps `illegal_instruction` |

*Note:* If supervisor custom CSRs `0x5C0..0x5C4` conflict with any Chipyard/Ocelot CSR, Phase 0 selects the next free custom S-mode CSR block (`0x5C0..0x5FF`) and freezes it in `contracts/interface_registry.json`. User-mode access to management instructions or privileged CSRs must raise an illegal-instruction trap.
- **Strict CSR & Exception Delivery Rules (`ISA-CSR-01`):**
  - `spm_ctl.faults` bits MUST be hardware-set and software sticky **W1C** (writing `1` clears, writing `0` preserves; software MUST NOT be able to write/forge `1` into fault bits).
  - `csrrw`/`csrrs`/`csrrc` act synchronously on live state; writes to RO `0x5C4` trap `illegal_instruction`. **Context switch (`OSK-012`):** never write raw `spm_ctl` or save global `ACTIVE_WAYS` as `ctx.way_mask`. *Save (drained):* store `ENABLE`/`PRESERVE_DEFAULT`/`OWNER_ID`/`base/bound/backing` in `ctx`, verify `ctx.way_mask` subset of `ACTIVE_WAYS[8:1]`, OR `FAULTS[39:32]` into `ctx.latched_faults`, W1C-clear HW `FAULTS` (`0xFF<<32`), then retain `ctx.way_mask` or zero-fill the in-window backing buffer (defining deterministic zeros for unwritten/untouched slots, or maintain spill-valid tracking) before `spm_deallocate(ctx.way_mask, preserve=1)`. *Restore (retained):* skip `spm_allocate`/refill; write `base/bound/backing` + `spm_ctl` with incoming `ENABLE`/`PRESERVE_DEFAULT`/`OWNER_ID` & `FAULTS=0`. *Restore (spilled):* write `base/bound/backing`, `spm_allocate(ctx.way_mask)`, install incoming `OWNER_ID`/`PRESERVE_DEFAULT` + `ENABLE=1` (`FAULTS=0`) **before** refilling in-window `[spm_base, spm_bound)` slots via `spm_cp` (zero-filled/tracked so untouched slots never install stale backing bytes — tested in `V-017` & `LNX-T08`), drain `PENDING_BRIDGES==0`, then restore final `ctx.enable`; fault history stays in `ctx.latched_faults`.
  - `spm_fault` uses `Causes.spm_fault=24` (`CSR.scala` unmasks `medeleg[24]`), exact `mepc/sepc`, and full 64-bit `mtval/stval` (`boom/exu/core.scala`, not truncated vaddr): `[63:56]`=subcode (`0x01..0x08`), `[55:52]`=`op_id` (`0..6`), `[47:0]`=faulting offset/PA/operand.

## 5. Guest Runtime ABI & Linux `/dev/cacheflex` UAPI

Maintain two separately versioned contracts: **(A) Guest RV64/RVV ABI** (standard Linux RV64/RVV calling convention, stack alignment, caller/callee vector preservation, `vl`/`vtype`/`vstart` save/restore; full LMUL=1 register = `16/32/64/128/256` bytes across `128..2048` bits), and **(B) CacheFlex SPM ABI** (bare-metal monitor calls + Linux `/dev/cacheflex` ioctl UAPI implementing identical seven-instruction hardware semantics).

```c
// Stable user-facing runtime API (inline intrinsics permitted for hot path)
int cf_spm_alloc(size_t bytes, unsigned flags, cf_spm_handle_t *out);
int cf_spm_release(cf_spm_handle_t handle, unsigned preserve);
int cf_spm_copy_in(cf_spm_handle_t h, size_t spm_off, const void *regular_src, size_t bytes);
int cf_spm_copy_out(void *regular_dst, cf_spm_handle_t h, size_t spm_off, size_t bytes);
int cf_spm_load_vector(cf_spm_handle_t h, size_t spm_off, void *vector_result, size_t active_bytes);
int cf_spm_store_vector(cf_spm_handle_t h, size_t spm_off, const void *vector_src, size_t active_bytes);
int cf_spm_fence(cf_spm_handle_t h);
```

- **Linux UAPI (`ABI-LNX-01..03`):** Expose `/dev/cacheflex` with versioned `ioctl` commands (`QUERY_CAPS`, `ALLOC`, `COPY_IN`, `COPY_OUT`, `FENCE`, `RELEASE`, `STATUS`) generated from a single UAPI header. Validate user pointers, sizes, alignment, handle generations, `fork`/`exec` policy (handles closed/invalidated on `exec`; not shared unsafely across `fork`), and fail closed (`ENOTSUP`) on hardware lacking CacheFlex.
- **`/dev/cacheflex` Error Precedence (`ABI-LNX-04`):** Driver `ioctl` validation MUST enforce strict fail-closed precedence while preserving inherited-fd rejection, `QUERY_CAPS` discovery, and backward-compatible minor-version rules (`contracts/interface_registry.json`): (1) fd-ownership validation (separate from operation privilege) runs first, before dereferencing any user pointer, and returns `-EPERM` for any ioctl on a `fork`-inherited fd whose owning opening process/address space does not match the caller; (2) for requests from the fd owner, reading the caller's UAPI version word runs next (returning `-EFAULT` if unreadable), followed by version comparison returning `-EPROTO` on major mismatch or unsupported newer minor version while accepting matching major with equal or older supported minor version; (3) absent/unsupported CacheFlex hardware is handled next — `QUERY_CAPS` populates capabilities with `CF_CAP_SPM` cleared and succeeds only if copying the full 32-byte response to userspace succeeds (returning `-EFAULT` on copy failure), whereas all non-`QUERY_CAPS` ioctls (`ALLOC`, `COPY_IN`, `COPY_OUT`, `FENCE`, `RELEASE`, `STATUS`) return `-EOPNOTSUPP` (`-ENOTSUP`), including for unprivileged fd owners; (4) operation privilege/capability checks (`-EPERM`) follow — the seven current userspace commands (`QUERY_CAPS`, `ALLOC`, `COPY_IN`, `COPY_OUT`, `FENCE`, `RELEASE`, `STATUS`) require no extra capability beyond opening and owning the fd, so step (4) applies to any future privileged/admin ioctl commands while current-ABI privilege rejection is tested via step (1) inherited-fd `-EPERM` and direct U-mode management-instruction traps; (5) remaining payload copy/argument, user-pointer, alignment, handle, and quota validation (`-EFAULT`/`-EINVAL`/`-ENOSPC`/`-EBUSY`) runs last.
- **Host vs. Guest Boundary:** Host PCIe/XRT control registers (`U50_FPGA_HOST_SPEC.md`) are completely distinct from guest CacheFlex CSRs. Host DMA into guest HBM is non-coherent; explicit cache clean/invalidate and DMA sync handoffs are mandatory.

---

## 6. Cross-Stack Interface Registry Requirements (`IC-001` – `IC-007`)

- `IC-001` All binaries, hardware manifests, and runtimes embed `project_abi_version`, `spm_isa_version`, `hardware_profile_id`, `vlen_bits`, `source_sha`, `build_id`, and `schema_version`; mismatches fail closed.
- `IC-002` Maintain a single versioned machine-readable registry (`contracts/interface_registry.json`) covering: SPM custom ISA/CSRs, guest RVV ABI, SPM runtime/Linux UAPI, hardware profiles, memory map, host control registers, image manifest format, and receipt schema.
- `IC-003` Generate C headers, Scala parameter constants, and assembler/disassembler tables from the registry rather than hand-editing duplicate constants; validate generated outputs against golden fixtures.
- `IC-004` Enforce thread-private SPM handle/slot separation; host PCIe never accesses SPM slots as HBM addresses.
- `IC-005` Freeze exact byte/mask/tail/alignment/sub-slot and no-partial-update-on-fault semantics across RTL, compiler, OS, and oracle before opcode freeze completes.
- `IC-006` Enforce two-sided host/guest HBM ownership handoff (clean/invalidate + DMA sync) before guest consumption or host completion readback.
- `IC-007` OS context-switch contract covers full RVV + CacheFlex CSR/owner/spill state and requires precise traps; mark full OS profile `BLOCKED` if unmet rather than weakening semantics.

---

## 7. Required ISA, ABI & Interface Conformance Tests

- **ISA (`ISA-01..10`):** `ISA-01` user privilege trap on mgmt ops; `ISA-02` legal/illegal way bitmaps; `ISA-03` bounds fault incl. last-slot crossing; `ISA-04` cross-thread owner trap; `ISA-05` coherent source page/protection fault with zero SPM update; `ISA-06` squashed bridge with zero update; `ISA-07` SPM register round-trip; `ISA-08` `spm_cp`/`spm_wb` with dirty cache lines; `ISA-09` normal cache ways unaffected while SPM active; `ISA-10` fences wait on all older in-flight bridges and any applicable retained post-retirement bridge records (implementations completing bridges by ROB retirement—reaching coherent destination visibility before or atomically on the retirement/commit event per §3 and `contracts/interface_registry.json:548`—satisfy `ISA-10` by proving via RTL assertions that every successful bridge reaches coherent visibility by retirement, exercising fence/deallocate plus in-flight-overlap preemption boundaries per `V-016`/`O-10`, running a directed fence case proving retirement proceeds with a younger bridge outstanding, and verifying live `PENDING_BRIDGES` counts multiple outstanding records—not a 1-bit busy flag, per `contracts/interface_registry.json:1013–1017`—and reads `0` at every quiesced boundary CSR read). Repeat `ISA-03/07/08/10` across all 5 widths (`128 → 2048`) and bank/slot boundaries.
- **ABI (`ABI-01..10`):** `ABI-01` C/C++ codegen calls; `ABI-02` cross-object linking; `ABI-03` user-mode privilege denial; `ABI-04` save/restore across interrupts/preemption; `ABI-05` two competing threads; `ABI-06` vector register preservation across calls; `ABI-07` restart after page fault without double commit; `ABI-08` repeated alloc/dealloc across widths; `ABI-09` unsupported-hardware fallback capability report; `ABI-10` zero stale data leak on owner reuse.
- **Interface (`IC-T01..T10`):** `IC-T01` compiler/assembler vs RTL decoder agreement; `IC-T02` CSR/privilege vs monitor/kernel; `IC-T03` host register map vs RTL/API; `IC-T04` image manifest vs hardware profile; `IC-T05` shared memory map across linker/host/OS/RTL; `IC-T06` byte/mask/tail/sub-slot oracle vs RTL; `IC-T07` error codes & state transitions; `IC-T08` ABI version mismatch fail-closed; `IC-T09` BL/CF bitstream profile readback; `IC-T10` receipt validator rejects missing evidence.
