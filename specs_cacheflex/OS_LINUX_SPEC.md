# OS_LINUX_SPEC.md — Firmware, Bare-Metal Monitor, OS Runtime & Mandatory RV64 Linux + CacheFlex

**Scope:** Authoritative contract for guest boot ROM/firmware, bare-metal monitor, OS SPM resource/context management, and the **mandatory RV64 guest Linux + CacheFlex** deliverable. Three milestones are strictly separate and never interchangeable: **(1) Bare-metal monitor**, **(2) Normal-L2 guest Linux boot to PID 1**, and **(3) Protected, preemptive Linux + CacheFlex**.

---

## 1. Boot ROM, Firmware & Image Loader (`FW-001` – `FW-014`)

- `FW-001..005` Synthesizable reset/boot ROM and versioned guest image manifest (magic, version, RV64/LE, ISA string, `vlen_bits`, `spm_isa_version`, entry PC, segment addresses/permissions, stack, BSS, trap vector, mailbox, SHA-256). Reject mismatched `vlenb`/ISA, out-of-range/overlapping segments, overflow, or corrupt hashes. Release CPU reset only after clocks, HBM calibration, host upload DMA, and `fence.i`/icache sync complete. On entry, report build/profile/`vlenb` to mailbox and fail closed on mismatch.
- `FW-006..008` Trap monitor captures `mcause`, `mepc`, `mtval`, privilege, RVV CSRs (`vl`, `vtype`, `vstart`), CacheFlex error/owner, and pending bridge counts; a trap never yields `PASS`. Export versioned bare-metal monitor-call ABI for privileged SPM ops. Support host soft-reset/cancel with bounded drain or destructive invalidation; never modify persistent QSPI golden recovery flash.
- `FW-009..011` Explicit upload/download/DMA sync through chosen U50 host flow (no assumed raw BAR access); explicit cacheability & `fence.i` for uploaded code; single shared memory map from `contracts/interface_registry.json`.
- `FW-012..014` **Mandatory Linux boot bundle:** Support OpenSBI (M-mode resident SBI firmware) + S-mode RV64 Linux `Image` (2 MiB aligned) + DTB + initramfs with non-UEFI RISC-V handoff (`a0` = hart ID, `a1` = physical DTB, `satp = 0`, S-mode). Keep four distinct boot modes (`bare_metal`, `linux_bl`, `linux_cf_disabled`, `linux_cf_enabled`) with fail-closed behavior and watchdog recovery.

**Firmware Tests (`FW-T01..T10`):** `FW-T01` BootROM first fetch; `FW-T02` valid image hash/load; `FW-T03` VLEN/ABI mismatch rejected; `FW-T04` corrupt/overlapping ELF rejected; `FW-T05` BSS/stack/`fence.i`; `FW-T06` trap PC/cause capture; `FW-T07` host reset mid-run/DMA; `FW-T08` capability matches RTL; `FW-T09` back-to-back warm launches; `FW-T10` host/guest cache-coherent handoff.

---

## 2. Guest OS Services, Protection & Context-Switch Protocol (`OSK-001` – `OSK-020`)

- `OSK-001..003` Bare-metal monitor owns privileged SPM ops for non-preemptive bring-up; full protected OS requires S/U isolation, paging, scheduling, syscalls, and teardown — satisfied by the mandatory Linux port (a small teaching kernel is supplementary only). Protected preemption requires verified Ocelot precise vector+bridge traps; until proven, mark preemptive OS qualification `BLOCKED` and label non-preemptive/scalar runs explicitly.
- `OSK-004..008` Validate boot memory map (no overlap with ROM/MMIO/DMA/page tables; SPM is never an MMU mapping). Restrict `spm_config`/`spm_allocate`/`spm_deallocate` to kernel mode; check size, alignment, way bitmap, quota, overflow, and owner generation ID on every request. Maintain per-thread SPM descriptor (`abi_version`, way bitmap, base/bound, owner generation, backing ptr/size, policy, pending bridge count). Pin/protect backing pages during active spill/bridge ops; page faults during `spm_cp`/`spm_wb` must leave zero torn destination writes.
- `OSK-009..011` Semantic kernel service contract (`spm_query`, `spm_create`, `spm_copy_in`, `spm_copy_out`, `spm_release`, `spm_fence`, `spm_status`) with explicit `EINVAL/EPERM/ENOSPC/EFAULT/EBUSY/ENOTSUP` errors. Never overcommit L2 ways; preserve minimum normal cache ways; support `preserve` (drain + spill to backing) and `discard` (drain + revoke + wipe before reuse).
- `OSK-012..017` **Legal Preemption / Context-Switch Boundary:**
  1. Block new issue for outgoing thread; squash younger speculative ops.
  2. Drain all older SPM accesses, both LSQ domains, and **post-retirement retained bridge records**.
  3. Save scalar/FP/RVV state (`v0..v31`, `vl`, `vtype`, `vstart`, `vcsr`) and SPM CSRs (`spm_ctl`, `spm_base`, `spm_bound`, `spm_backing_ptr`).
  4. Retain owner-tagged slots or spill live slots to backing memory.
  5. Restore incoming thread's state/owner (filling from backing if needed) and verify isolation invariants before resuming.
  - Handle process exit/signal/watchdog teardown cleanly; enforce explicit non-coherent host/guest DMA cache maintenance.
- `OSK-018..020` Mandatory RV64 Linux boot to PID 1, `/dev/cacheflex` kernel driver + UAPI, and verified Linux preemption/fault safety.

**OS Tests (`OSK-T01..T10` & `OS-01..09`):**
- `OSK-T01/OS-01` alloc→copy→compute→wb→free; `OSK-T02/OS-06` user privilege/bounds/backing denial; `OSK-T03` stale handle & quota; `OSK-T04/OS-07` dirty-victim takeover + preserve/discard; `OSK-T05/OS-02` two threads alternating same ways without leakage; `OSK-T06/OS-05` full RVV+SPM context save/restore ascending `128 → 2048`; `OSK-T07/OS-03/OS-04` preemption/trap mid-`spm_cp` miss and pending `spm_wb` install; `OSK-T08` page-fault cleanup; `OSK-T09` warm-cache host/guest DMA handoff; `OSK-T10/OS-08/OS-09` busy-queue dealloc, OOM/insufficient-way failure, and abort/reset revocation.

---

## 3. Mandatory Guest RV64 Linux Boot & CacheFlex Integration (`LNX-001` – `LNX-026`)
**Strategy:** Reuse and validate Chipyard's existing **FireMarshal / Buildroot** + OpenSBI Linux infrastructure (`3rdparty/chipyard/software/firemarshal`) as the starting point, updating kernel/firmware/rootfs/toolchain only where technically justified.
- **Phase-0 Firmware, RTL & Kernel Alignment (`LNX-OVL-01`, scoped to `G5C`):** Because FireMarshal pins OpenSBI 1.2 (read-only submodule lacking `medeleg[24]`) and Linux 6.2.0 (`entry.S` `excp_vect_table` falls through to `do_trap_unknown` for cause 24):
  1. **RTL prerequisite (`ISA-CSR-01`):** Unmask `medeleg[24]` in `rocket-chip/src/main/scala/rocket/CSR.scala` and forward the full 64-bit XLEN `spm_fault` metadata payload for cause 24 into `mtval`/`stval` in `boom/src/main/scala/exu/core.scala` (not truncated vaddr).
  2. **OpenSBI & Linux patches:** Build OpenSBI via a versioned overlay under `linux/opensbi/` setting `medeleg[24]` (without mutating read-only `opensbi`); patch `boards/default/linux/arch/riscv/kernel/entry.S` (`excp_vect_table[24]`) and `traps.c` (`do_trap_spm_fault`) to decode 64-bit `stval`, latch per-task fault metadata in `struct cacheflex_ctx`, and deliver `SIGSEGV`/`SIGBUS` cleanly (never `do_trap_unknown`), alongside RVV+SPM context switch and `/dev/cacheflex`.
  3. **Directed Cause-24 Delivery Test (`LNX-T07b`, in addition to `LNX-T07`):** Retaining all existing `LNX-T07` checks (privilege, bad VA, stale handle, quota, zero unauthorized writes), `G5C` MUST also pass `LNX-T07b` with separate evidence: trigger synchronous `spm_fault` from userspace and verify **direct U→S delivery** with `medeleg[24]` set by OpenSBI, `do_trap_spm_fault` dispatch, exact `sepc` & 64-bit `stval`, and clean signal delivery without kernel oops.

- `LNX-001..004` Mandatory deliverables, separately qualified across `(A) normal-L2 Linux`, `(B) CF-present/disabled Linux`, `(C) CF-enabled single-task Linux`, and `(D) preemptive multi-task Linux+CacheFlex`, independently labeled per environment (`rtl_sim`, `fpga_hardware_emulation`, `u50_board`) and ascending VLEN `128 → 256 → 512 → 1024 → 2048` per `SPEC.md` §4 (`SYS-22`, including `DEC-SYS22-G5L-PARALLEL-2026-12-22` allowing `G5L-RTL` parallel `512/1024/2048` after `128` and `256` sequentially pass all 16 `G5L-RTL` cells).
- `LNX-005..011` Verify actual Ocelot S/U modes, Sv39 MMU, TLBs, `satp`/`sfence.vma`, interrupts/timers (CLINT/PLIC), OpenSBI services (plus `medeleg[24]` delegation for `G5C`, keeping normal-L2 `G5L` independently qualifiable), host-visible console (UART, virtio, or MMIO ring buffer — never assume host terminal = UART), accurate DTB (do not advertise `V` or CacheFlex in DTB until trap/context handling works; gate `zvfh` on BOTH trap/context handling AND implemented/qualified `Zfhmin`, never advertising `zvfh`/`zfhmin`/`zfh` before `Zfhmin` is qualified), pinned `Image` + initramfs (`/init` via BusyBox) + DTB + SBI, valid non-UEFI handoff, and verified U50 HBM memory map.
- `LNX-012..014` **Bare Linux Boot Gate:** Reach PID 1, execute real RV64 user ELF, log `uname`, `/proc/cpuinfo`, memory map, timer ticks, `fork`/`exec`, VM faults, user/kernel protection, and scalar GEMM/memcpy. If RVV traps are incomplete, boot with `V` disabled and label `LINUX_SCALAR_ONLY`. Verify warm/cold reboot, panic capture, and host watchdog recovery: in `G5L-RTL` (`rtl_sim`), clean guest poweroff, zero kernel oops/panic/BUG/WARNING (HTIF console + dumped `printk` ring buffer `kernel_log.txt`), zero RTL assertions (`rtl_errors=0`), and simulation progress/stall/cycle/wall-timeout watchdog capture (`+progress=<jiffies> +stall`, `+max-cycles`, wall timeout failing closed with full logs) are covered across the 16 `G5L-RTL` cells (`LNX-T01..T03`, `LNX-T04/*`, `LNX-T15`, `LNX-T16`), while physical board cold/warm reboot, panic recovery, and host PCIe watchdog reset are covered by `LNX-T14` (reported `BLOCKED` on `rtl_sim` without physical U50 hardware and mandatory PASS on `G5L-U50`/`G5C-U50`).
- `LNX-015..022` **CacheFlex Linux Kernel Driver & Userspace:**
  - Implement `/dev/cacheflex` kernel driver + frozen `ioctl` UAPI + `libcacheflex` (matching `ISA_ABI_SPEC.md` §5).
  - Enforce privilege, handle generation, quotas, user VA pinning/page-fault safety (never presume `copy_to_user()` alone makes bridges precise), full Linux scheduler hook integration (`switch_to`, timer preemption, signals, `fork`/`exec`/`exit`, driver `release`, OOM, module unload), and complete RVV+SPM state save/restore matching hardware `vlenb`.
  - Expose `dmesg`/sysfs observability (feature report, way bitmap, alloc/bridge/trap/spill counters without leaking data) and run paired BL/CF C/C++ GEMM and attention userspace binaries built with the project toolchain.
- `LNX-023..026` Pin kernel/SBI/rootfs/toolchain/driver/DTB/bitstream SHAs; preserve seven-op ISA compatibility with bare-metal monitor; measure paired BL/CF Linux workloads separating syscall/driver/scheduling cost from core cycles; report per-test statuses without collapsing `kernel_banner`, `PID1`, `LINUX_SCALAR_ONLY`, `LINUX_RVV`, `LINUX_CF_SINGLE_TASK`, and `LINUX_CF_PREEMPTIVE`. Full Linux+CacheFlex completion (`G5C`) requires multi-task preemption, precise traps, and paired BL/CF proof (separately gated for RTL `G5C-RTL` and on-card `G5C-U50`).

### Mandatory Linux Test Matrix (`LNX-T01` – `LNX-T16`)
| ID | Check | Required Evidence |
|---|---|---|
| `LNX-T01` | Firmware → OpenSBI → Linux entry | Console trace, hart/`a1` DTB/`satp=0`, manifest |
| `LNX-T02` | Kernel reaches PID 1 | Full boot log, `/init` & user ELF execution |
| `LNX-T03` | Timers, traps, VM, syscalls, scheduler | `uname`, VM fault & `fork`/`exec` pass, no oops |
| `LNX-T04` | Normal-L2 Linux correctness | BL microbench + scalar/FP16 oracle outputs (11 cells: `gemm_16x16x64`, `gemm_W1_s64..W7_s64`, `attention`, `attention_fused`, `l2bench`) |
| `LNX-T05` | CacheFlex driver & UAPI discovery | Driver log, `/dev/cacheflex` feature report |
| `LNX-T06` | Single-process alloc/copy/compute/wb/free | Oracle match, SPM counters >0, zero handle leak |
| `LNX-T07` | Privilege, bad VA, stale handle, quota | `EPERM`/`EFAULT`/`ENOSPC`, zero unauthorized writes |
| `LNX-T07b` | Directed cause-24 direct U→S delivery (`LNX-OVL-01`, `G5C` only; not a `G5L` cell) | `medeleg[24]` set by OpenSBI, `do_trap_spm_fault` dispatch, exact `sepc` & 64-bit `stval`, clean signal delivery, no oops |
| `LNX-T08` | Two-task preemption & RVV+SPM switch | Preemption trace, exact state restore (`128 → 2048`) |
| `LNX-T09` | `fork`/`exec`/`exit`/signal/kill mid-bridge | Safe cleanup, zero leakage, no torn writes |
| `LNX-T10` | Linux `vlenb` & RVV across widths | `16/32/64/128/256` B readback + numeric/mask/tail |
| `LNX-T11` | Linux W1–W7 GEMM: BL vs CF | Equal inputs, oracle, cycles/time, SPM/HBM counters |
| `LNX-T12` | Linux fused/unfused attention: BL vs CF | FP16 oracle, per-width feature & timeout receipts |
| `LNX-T13` | Host ↔ Linux guest HBM/PCIe handoff | DMA fence/flush/invalidate, isolation, hashes (U50 board gate; explicit `BLOCKED` receipt on `rtl_sim`, mandatory PASS on `G5L-U50`/`G5C-U50`) |
| `LNX-T14` | Cold/warm boot, panic, watchdog recovery | Card SKU/shell/bitstream SHAs, recovery log (U50 board gate; explicit `BLOCKED` receipt on `rtl_sim`, where `LNX-T01..T03`/`T15`/`T16` + harness cover clean shutdown, zero oops/panic, and progress/stall/timeout capture; mandatory PASS on `G5L-U50`/`G5C-U50`) |
| `LNX-T15` | CacheFlex disabled regression | Normal cache/scheduler intact, zero SPM ops |
| `LNX-T16` | Driver/UAPI compat & ABI mismatch | Version rejection fails closed, compiler tests |
