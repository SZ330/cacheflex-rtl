# OS_SPEC.md — Guest OS, Kernel Services, Protection and Preemption

**Scope:** the RISC-V guest operating-system architecture and privileged services required for CacheFlex. **Three milestones are intentionally distinct:** a trusted nonpreemptive bare-metal runtime, successful RISC-V Linux boot, and a fully CacheFlex-aware protected/preemptive Linux OS. Linux+CacheFlex is a mandatory end target, not an optional extension. The original paper describes OS-visible state and context-switch requirements but does **not** provide an upstream Linux port or a finished RISC-V operating system.

## 1. OS targets and excluded assumptions

`OSK-001` Deliver an independently testable bootable **bare-metal monitor** that initializes the guest environment, owns all privileged CacheFlex management operations and exports a well-defined service interface to benchmark code. This milestone may run without paging or task preemption if it clearly reports this limitation. It must not be described as a general-purpose protected OS.

`OSK-002` Define a separately gated full **guest kernel/OS** target with protected user/supervisor transitions, trap/interrupt handling, process/thread state, virtual memory, scheduling, memory ownership, SPM system calls and teardown. A small project-owned kernel may be built for experimentation, but it **cannot replace the mandatory Linux boot and Linux+CacheFlex target** specified in `LINUX_SPEC.md`; the CacheFlex paper does not dictate an existing Linux port.

`OSK-003` Do not claim protected preemption, precise signals or Linux-class semantics until the Ocelot VPU's documented **lack of precise vector exceptions** is resolved and validated against OVI/PNR/ROB behavior. While incomplete, report nonpreemptive execution separately and mark protected context-switch qualification `BLOCKED`.

## 2. Boot, privilege and memory management

`OSK-004` The kernel entry contract specifies active privilege mode, stack, trap vector, interrupt state, `satp`/MMU state, boot memory ranges and host mailbox location. Do not assume U50 provides UART, a keyboard, filesystem or real-time clock. Early boot reports failures through a host-visible fault/status register.

`OSK-005` Enumerate and reserve boot ROM, local RAM, HBM windows, MMIO registers, host-owned DMA descriptors, guest heap/stack, SPM spill/fill backing and optional page tables. Reject overlaps and addresses outside the actual programmed U50 shell. Treat SPM slot addresses as a **separate** non-virtual domain, never as an MMU mapping.

`OSK-006` Privileged `spm_config`, `spm_allocate`, `spm_deallocate` instructions are kernel-only. Every user request must be checked for size, alignment, ownership, way bitmap, bounds, overflow, quota and current running thread. A user request cannot bypass owner checks through a stale handle or MMIO alias.

`OSK-007` A per-thread SPM descriptor stores: configuration ABI version, selected-way bitmap, slot base/bound, owner generation ID, backing allocation pointer and size, preservation policy, status, and outstanding bridge count if software-visible. It must be saved/restored at an architecturally precise point with the complete ordinary RVV context. Actual physical CSR addresses are fixed in the approved ISA artifact, not inferred from logical names.

`OSK-008` For an OS supporting paging, regular-memory source/destination addresses in `spm_cp/wb` use normal translation, permission and fault behavior. No destination update may occur on an unresolved or faulting bridge. An allocator must reserve/pin or otherwise protect backing pages during any active DMA/spill/bridge operation according to documented VM rules.

## 3. Proposed kernel/service ABI (project-defined)

The following operations are **semantic APIs**, not claims of existing system-call numbers:

```text
spm_query(capabilities_out)
spm_create(bytes, allocation_flags) -> protected_handle
spm_copy_in(handle, slot_offset, normal_va, bytes)
spm_copy_out(normal_va, handle, slot_offset, bytes)
spm_release(handle, preserve_or_discard)
spm_fence(handle) -> completion_status
spm_status(handle) -> allocation_and_error_counters
```

`OSK-009` Freeze the syscall or monitor-call IDs and error convention in a versioned ABI. Return explicit `EINVAL`, `EPERM`, `ENOSPC`, `EFAULT`, `EBUSY`, `ENOTSUP` equivalents; never return success with silently partial transfer. The exact calling convention, alignment, aggregate transfer granularity and fence behavior are requirements to decide in `ABI_SPEC.md` and `ISA_SPEC.md`.

`OSK-010` Implement a nonblocking or blocking allocation policy with deterministic failure behavior. Allocation never overcommits physical selected ways. Dirty cache victims are drained by coherent writeback on lazy conversion, not by pretending converted ways start empty. One thread's quota may be less than total L2 capacity; preserve at least the cache-mode ways required by the approved configuration.

`OSK-011` Support `preserve` and `discard` release policies. A preserving release must wait for all SPM/bridge side effects, spill live slots to valid backing memory and confirm memory visibility; discard must explicitly revoke access and wipe/initialize contents before reassignment to another owner. No old owner may access retained slots after handle revocation.

## 4. Context switches, traps and concurrency

`OSK-012` A legal preemption boundary is: block new issue for prior owner; squash younger speculative work; resolve/drain older accesses, both SPM LSQ domains and **post-retirement retained bridge records**; save ordinary integer/FP/RVV controls/registers; save SPM registers; retain protected slots or spill them; restore next owner context and backing; resume only when no conflicting prior-owner operation remains. Preserve `vstart`, mask, active `vl`, `vtype` and vector CSRs as required by the chosen guest ABI.

`OSK-013` A regular-memory page fault during `spm_cp` or `spm_wb`, an asynchronous interrupt, a branch mispredict and a protection fault cannot leave a torn architectural SPM or regular destination. If Ocelot cannot yet provide this guarantee, the test is `BLOCKED`, not omitted from the full OS target.

`OSK-014` Support at least two guest threads alternately acquiring the same L2 ways and concurrent requests with controlled serialization. Owner IDs include generation or equivalent anti-reuse protection. No stale data exposure, invalid wakeup or lost completion is permitted.

`OSK-015` Process termination, cancellation or watchdog reset invalidates handles, stops further bridge installation, synchronizes outstanding work and returns or preserves cache ways according to the written policy. Return a structured error to the host; do not report partial output as a completed benchmark.

`OSK-016` For host/guest HBM shared buffers, provide explicit software protocol for host-to-device and device-to-host visibility; do not assume PCIe DMA is CPU-cache coherent. The OS is responsible for its cache flush/invalidate primitives or a proven uncached mapping, plus fences and ownership handoff.

`OSK-017` The eventual protected-OS milestone shall include a minimal demonstrable scheduler, two task address spaces or an explicit protection model, privileged system calls, complete register/context save-restore, interrupt/trap entry and exit, and bounded SPM ownership changes. A **required Linux port** shall demonstrate these functions through real Linux kernel and task paths; a stand-alone teaching kernel is supplementary and cannot satisfy Linux acceptance.

## 4A. Mandatory Linux kernel integration target

`OSK-018` Boot a real RV64 Linux kernel to PID 1 on Ocelot/Chipyard, including platform-correct MMU/S-mode, SBI, device tree, timer/interrupts, memory map and host-observable console. A Linux banner without a functioning userspace program does not pass. First test with normal L2 and CacheFlex disabled, then with CacheFlex integrated; a host x86 Linux process is not guest Linux.

`OSK-019` Implement a Linux-facing CacheFlex service (proposed `/dev/cacheflex` plus a versioned ioctl UAPI, subject to ABI freeze), including privileged way allocation, process/thread owner generation, quota and backing-store policy, cleanup on exit/signal and a C/C++ userspace API usable by GEMM/attention.

`OSK-020` Prove ordinary Linux scheduling and user faults remain correct with CacheFlex enabled. Vector/SPM state is saved/restored through actual Linux preemption and task-switch paths; incomplete precise vector traps permit a clearly labeled scalar-only Linux milestone, **not** Linux+CacheFlex completion. `LINUX_SPEC.md` LNX-T01 through LNX-T16 define required evidence.

## 5. Verification and tiered acceptance

| Test ID | Test | Bare-metal | Protected OS |
|---|---|---|---|
| OSK-T01 | Boot and privileged SPM allocate / release | Required | Required |
| OSK-T02 | Guest user-mode privileged-instruction denial | If user mode supported | Required |
| OSK-T03 | Wrong owner, stale handle, out-of-bounds and quota | Required | Required |
| OSK-T04 | Dirty-victim allocation + preserving/discarding release | Required | Required |
| OSK-T05 | Two contexts alternate same ways without leakage | Simulated service sequence | Required |
| OSK-T06 | Full RVV + SPM context restore at 512/1024/2048 | Not applicable to nonpreemptive stage | Required |
| OSK-T07 | Trap/interrupt during pending bridge, exactly-once effects | Explicitly gated | Required |
| OSK-T08 | Page-fault/error handling and cleanup | According to monitor support | Required |
| OSK-T09 | Warm cache host/guest DMA handoff | Required | Required |
| OSK-T10 | Guest abort/reset and slot ownership revocation | Required | Required |

Bare-metal success requires a correct monitor/guest service interface and data results. Full OS success additionally requires precise traps, RVV/SPM context isolation, privileged user/kernel separation and complete exception/concurrency tests. Neither achievement is inferred from Chipyard's generic ability to boot a different Linux-capable SoC.

**Normative references:** `LINUX_SPEC.md`, `OS_RUNTIME_SPEC.md` (paper-context semantics), `ABI_SPEC.md`, `ISA_SPEC.md`, `FIRMWARE_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md`, `HOST_CARD_INTERFACE_SPEC.md`, `VERIFICATION_SPEC.md`.
