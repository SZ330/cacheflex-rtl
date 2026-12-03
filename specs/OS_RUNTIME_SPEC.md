# OS_RUNTIME_SPEC.md — Thread-Private SPM Management and Context-Switch Semantics

**Authority:** PAPER Section III-F and III-E; exact Linux syscalls and OS port remain **PROJECT** design work.

## 1. OS control path

The OS alone may execute SPM management instructions `spm_config`, `spm_allocate`, `spm_deallocate`. User code invokes OS/runtime service to request capacity, gain a bounded thread-private SPM handle, stage data, compute, write back and release. The OS checks permission, owner, size, alignment, way capacity and conflicting reservations before enabling ways. Ordinary kernel and application memory retains standard cache/coherence behavior.

## 2. Allocation/deallocation invariants

The allocator must not overcommit selected private-L2 ways; the set of cache-mode ways and SPM-mode ways is disjoint. Allocation is lazy and may evict a dirty cache line through normal coherence only when touched. Deallocation drains pure SPM traffic, bridges and retained destination records, then spills live contents to the page-aligned backing allocation *when preservation is requested*. Discarding is legal only when the API explicitly relinquishes contents. Return ways to cache mode lazily and prevent cross-owner stale data exposure.

## 3. Context switching

**Current platform blocker:** Ocelot `README-TT.md` documents that the vector unit does not currently generate precise exceptions. Until precise vector trap delivery and architectural no-partial-update semantics are implemented and verified in the integrated BOOM/OVI/LSU path, mark full `OS_RUNTIME` context-switch readiness `BLOCKED`. No Linux or kernel-level SPM preemption support is to be presumed merely because Chipyard can construct Linux-capable SoCs.

Before switching the running thread's SPM ownership: (1) establish precise instruction boundary by squashing younger instructions; (2) wait for all older SPM accesses and bridges **including post-retirement retained records** to drain; (3) save `spm_ctl`, `spm_base`, `spm_bound`, `spm_backing_ptr` and other approved state; (4) either keep slots resident with owner tags or spill to backing memory; (5) restore next thread's state or resolve incompatible ownership and fill from backing; (6) resume only after protection and ordering invariants hold. This is a design protocol; actual kernel preemption path requires integration and tests.

## 4. Errors/security

Enforce a privilege fault for users issuing management instructions, range/trap for accessing beyond bounds, owner mismatch denial, stale-handle denial, correct regular-space page fault behavior during `spm_cp/spm_wb`, no visibility of another thread's scratchpad, and cleanup on process exit/termination. A fault or squash cannot partially alter architectural destination state; if an implementation requires a partial transaction, it must define rollback before the ISA is approved.

## 5. Tests and gates

| ID | Scenario | Pass evidence |
|---|---|---|
| OS-01 | Single thread alloc->copy->compute->writeback->free | Independent data check plus SPM counters |
| OS-02 | Two threads alternately own same ways | No cross-owner reads, correct reload |
| OS-03 | Preempt during long `spm_cp` cache miss | No torn SPM destination, drain observed |
| OS-04 | Preempt during pending `spm_wb` install | Regular destination correct after switch |
| OS-05 | Save and restore vector+SPM state at all 3 widths | Registers and SPM contents preserved |
| OS-06 | Wrong privilege, bad bounds, bad backing pointer | Defined exception/error, zero unauthorized writes |
| OS-07 | Dirty cache line when converting to SPM | Coherent writeback performed before takeover |
| OS-08 | Deallocation while queues busy | Correct wait and no pending references to released ways |
| OS-09 | Allocate with insufficient available ways | Deterministic failure, no half-allocated state |

Minimal bare-metal code may validate instructions but does not satisfy context-switch/OS criteria. If no kernel port exists, mark OS tests `NOT_IMPLEMENTED` and keep the rest of the hardware workflow functional.

## U50 staged runtime and host-memory consistency

**Mandatory Linux research target:** `LINUX_SPEC.md` requires a real RV64 Linux guest on the FPGA, followed by a protected Linux driver/user ABI with safe preemptive RVV+SPM context changes. The current precise-vector-exception gap is a required development target, not a reason to drop the Linux goal. A nonpreemptive demonstration does not satisfy the final Linux requirement.

**Minimal stage:** implement a bare-metal guest runtime that handles boot, stack, trap vector, cache maintenance, CSR feature discovery, and a single SPM owner; expose a host stop/restart mechanism. **Mandatory Linux target:** only claim Linux/multi-thread CacheFlex compatibility if vector state, SPM owner/CSR state, pending bridges, page faults, physical backing regions and process switch isolation are all proven on this Ocelot RTL. U50 host PCIe memory copies are a separate coherence domain; require a documented producer/consumer handoff that drains CPU stores, invalidates stale cache lines, and handles timeouts/reset without leaking data. U50 HBM and PCIe address regions must be protected from untrusted guest addresses by hardware bounds checks or an equivalent verified interconnect policy.

## Related implementation scope

`OS_SPEC.md` defines the guest-kernel milestone, service ABI, trap/interrupt behavior, process context and separate bare-metal and protected-OS acceptance. The paper-specific state rules and evidence in this file remain authoritative for the CacheFlex OS mechanism.
