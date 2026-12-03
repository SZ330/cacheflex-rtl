# LINUX_SPEC.md — Mandatory Linux Boot and CacheFlex-on-Linux Target

**Version:** 1.0 (2026-11-21). **Classification:** PROJECT REQUIREMENT, not a capability claimed by the CacheFlex paper or current Tenstorrent Ocelot/Chipyard repositories.

**Scope:** boot an actual RV64 Linux kernel on the Tenstorrent Ocelot CPU instantiated through Tenstorrent Chipyard on an AMD Alveo U50; then provide a Linux-integrated CacheFlex implementation that runs correct user-space kernels and survives OS scheduling, faults, context switches, and process teardown. The Linux **guest runs on the Ocelot core in the FPGA**; the separate host Linux/XRT controlling the PCIe U50 does **not** satisfy this requirement. All named performance tests shall compare a conventional L2 baseline (BL) against CacheFlex (CF) on the same guest software stack and hardware profile.

## 1. Required outcomes and non-substitutions

`LNX-001` Treat Linux boot and Linux+CacheFlex as **mandatory long-term project deliverables**, not optional research extensions. Their present status is `NOT_IMPLEMENTED`/`NOT_RUN` until evidence exists. Early bring-up may use bare metal and a custom monitor, but neither counts as completing this Linux target.

`LNX-002` Qualify *separate* outcomes for (A) upstream-compatible normal-cache Ocelot Linux, (B) Linux boot with CacheFlex hardware present but disabled, (C) Linux boot with CacheFlex enabled and one protected user process using SPM, and (D) fully preemptive/multi-process Linux CacheFlex operation. Label each outcome independently at `rtl_sim`, `fpga_hardware_emulation` where applicable, and `u50_board`; no emulator or RTL test counts as an on-board Linux boot.

`LNX-003` Support VLEN=512,1024,2048 as **distinct synthesized configurations**. For each width report independently whether Linux boots, standard RVV userspace executes, CacheFlex userspace executes, context switching works, and the U50 implementation builds/boots. The current Tenstorrent 256-bit configuration may be used only as a preparatory diagnostic. Do not convert failed widths into successful narrower configurations.

`LNX-004` Preserve the paper's Arm SVE/gem5 experimental results as historical reproduction, and label all RISC-V Linux/U50 BL-vs-CF results as new project experiments. Linux boot itself is not a paper reproduction.

## 2. Prerequisite CPU/SoC and boot environment

`LNX-005` Establish and test a real RV64 Linux-capable privileged environment: supported and functional S-mode and U-mode, supervisor MMU (e.g., Sv39 where selected), page-table walks and TLBs, `satp`/`sfence.vma`, privilege transitions, fault and interrupt delegation, CSR semantics, PMP/protection and user/kernel address isolation. Do not infer these from BOOM's generic README or from another Chipyard configuration. Record actual Ocelot parameters and RTL test evidence.

`LNX-006` Provide timer interrupts, interrupt-controller routing, standard SBI services, an early console or reliable host-visible logging channel, sufficient accessible RAM for Linux and root filesystem, and a functional kernel-to-host completion/diagnostic channel. Console may use validated UART, virtio console or a project-defined MMIO ring buffer/driver; a PCIe host terminal is **not** automatically a RISC-V UART.

`LNX-007` Implement or adapt an M-mode resident firmware/SBI layer (OpenSBI is the preferred reference, subject to board integration), followed by an S-mode Linux kernel. Define which firmware component sets up machine trap delegation, physical memory protection, timer servicing, reset/shutdown and other advertised SBI calls. Test SBI implementation, version/probe and failing services instead of assuming the generic OpenSBI image will work unchanged with this memory map.

`LNX-008` Supply a versioned device tree (DTB/DTS) describing the *actual* SoC: boot hart, CPUs/ISA extensions, interrupt controller, clocks/timebase, chosen console, HBM-backed usable RAM, reserved firmware/host DMA regions, MMIO controllers and CacheFlex capabilities. Descriptions shall match working hardware; do not advertise the RVV V extension or CacheFlex features to Linux until their corresponding architectural, trap, and context handling is conformant.

`LNX-009` Produce pinned build artifacts for Linux kernel `Image`, a minimal initramfs containing a real `/init` process (BusyBox or equivalent is acceptable), DTB, OpenSBI/boot firmware, kernel configuration, memory map, module or built-in CacheFlex driver, guest user binaries and a boot manifest. Read/write persistent disk and networking are **not** prerequisites; booting an initramfs to a usable shell or verified userspace process is sufficient for the first Linux gate.

`LNX-010` Follow the documented RISC-V Linux entry contract for the selected non-UEFI flow: `a0` = boot hart ID, `a1` = physical DTB address, `satp` = 0 on kernel entry, correct privilege and interrupt state, and a suitably aligned kernel image (normally 2 MiB for RV64). Reserve resident firmware memory correctly. Any alternative boot flow must document and test its own applicable Linux boot contract.

`LNX-011` Prove all kernel image, initramfs, page tables, stacks, DMA buffers and user allocations remain in actually mapped U50 memory, taking account of the selected U50 shell, accessible HBM aperture, DDR/BRAM windows if present, and cacheability. HBM controller readiness, clock/reset synchronization, PCIe loading and instruction-cache visibility precede CPU start. No QEMU-virt physical address is assumed valid on U50.

## 3. Bare Linux boot acceptance (CacheFlex disabled)

`LNX-012` First demonstrate the normal-cache version of **this Ocelot/Chipyard system** executing the Linux kernel, mounting the initramfs, launching PID 1 and running at least one userspace ELF. Capture a complete boot log and independent evidence for `uname`, `/proc/cpuinfo`, memory enumeration, guest clock/timer activity and system call execution. The result must distinguish kernel boot, userspace launch, and sustained operation; a kernel banner followed by a crash is a failure.

`LNX-013` Run ordinary Linux userspace tests for `fork`/`exec`, multiple processes, scheduler tick, timer interrupt, virtual-memory faults, user/kernel protection, memory allocation and a scalar GEMM or memcpy baseline. A standard RVV program may be enabled only after vector exception/context state correctness is verified; otherwise Linux boot proceeds with the V extension **not advertised/disabled** and the result is labeled `LINUX_SCALAR_ONLY`.

`LNX-014` Verify warm/cold boots, kernel panic visibility, reset/recovery and a watchdog or host timeout; the host must never mistake a stalled Linux guest for successful kernel execution.

## 4. CacheFlex Linux kernel and userspace integration

`LNX-015` Implement a **project-owned Linux kernel integration** for CacheFlex, with hardware feature discovery, ABI negotiation, privileged `spm_config`/`spm_allocate`/`spm_deallocate`, per-thread or per-process owner descriptors consistent with the approved thread-private ISA, resource accounting, backing memory, cleanup and observability. A proposed first interface is `/dev/cacheflex` with versioned `ioctl` requests and a `libcacheflex` userspace API; this is a **design proposal, not an upstream Linux interface**. Freeze the final UAPI with numbers, structures, alignment, pointer handling, compat behavior and error codes before use.

`LNX-016` User processes shall request SPM through protected kernel calls, not execute privileged allocation opcodes directly. Validate all handles, generations, quotas, lengths, overflows and ownership; reject fabricated or cross-process handles, and revoke on close/exit/error. A pure `spm_ld`/`spm_st` slot address is a separate domain, not a user virtual or physical memory mapping.

`LNX-017` Linux copy-in/out semantics must account for valid user VAs, faults, page permissions, pinning/residency or explicit staging buffers, host/HBM cache coherence and bridge completion fences. A rejected user pointer, an unmapped page, revoked backing allocation or process death must leave no unauthorized or partially visible architectural destination update. Do not presume ordinary `copy_to_user()` automatically makes SPM bridges precise.

`LNX-018` Integrate CacheFlex ownership with **real Linux scheduler and task lifecycle**, not a stand-alone demonstration loop. Context switching, blocking syscalls, timer preemption, process migration (if multiple harts), signals, `fork`, `exec`, `exit`, driver close, OOM/termination and module unload must either preserve, drain/spill, fence and restore the whole SPM/RVV architectural state correctly or follow an explicitly approved fail-closed policy. No previous task may access another task's repurposed cache ways. Kernel scheduling of non-CacheFlex tasks must remain correct when CacheFlex is idle or active.

`LNX-019` Implement and verify precise vector/CacheFlex fault behavior across Ocelot's OoO ROB/PNR/OVI vector unit, normal LSQ and SPM LSQ. The Tenstorrent README currently documents missing precise vector exceptions; **this is a major engineering task, not grounds to remove Linux support from the target**. Until it is solved, it is permissible to run **scalar Linux** or a bounded, explicitly nonpreemptive experimental mode, but these modes do not meet the complete Linux+CacheFlex acceptance criteria.

`LNX-020` Preserve and restore all architecturally required scalar/FP/RVV state, including vector register contents, `vl`, `vtype`, `vstart`, mask/vector control and status, plus CacheFlex control/base/bounds/owner/backing and pending bridge state. Respect Linux's existing RVV userspace policy and signal/context handling. At each fixed hardware VLEN confirm the Linux-reported VLEN matches the RTL CSR `vlenb` and the compiled userspace runtime's capabilities.

`LNX-021` Expose a documented Linux userspace path for CacheFlex FP16 GEMM and attention: a baseline cache-only executable and a CacheFlex-enabled executable/library using the **same inputs and independently checked outputs**, with capability discovery, explicit allocation/fallback status, time/cycle/counter collection and safe cleanup. At least one end-to-end C/C++ guest userspace program must be built with the project's RISC-V compiler and run on the Linux guest, not just in a host or bare-metal harness.

`LNX-022` Add standard Linux observability as appropriate: clear `dmesg`/boot logging, driver feature report, allocation counts, current SPM way bitmap, bridge read/write counts, trap/fault counts and context-save/spill statistics. Counters must not expose another process's data. PCIe-host DMA and guest kernel cache coherency must use the host/guest handoff protocol even when Linux is present.

## 5. Build, interoperability and reproducibility

`LNX-023` The Linux build shall pin Linux kernel release/commit and config, OpenSBI/firmware revision, rootfs source, cross-compiler revision, CacheFlex Linux UAPI/driver revision, parent Chipyard and nested/direct Ocelot git SHAs, FPGA shell, device-tree SHA, bitstream SHA, guest artifact hashes and the selected VLEN profile. Rebuilds shall produce identifiable inputs and archived logs; never claim a standard Linux distribution booted unless that distribution was actually tested.

`LNX-024` Preserve interoperability between the bare-metal runtime and Linux user API without requiring that their service entry mechanisms match. The seven ISA instruction semantics and capability version are single source of truth. The Linux kernel driver may use a different control path than the bare-metal monitor, but must not change hardware instruction meaning or silently omit required SPM fences.

`LNX-025` Support paired conventional-L2 and CacheFlex workloads **under Linux** at each available VLEN; record end-to-end wall time, CPU cycles, cache/SPM counters, HBM traffic, kernel allocation/bridge/scheduler costs and independent numerical accuracy. Separately compare microbenchmarks of Linux userspace L2 behavior and SPM operations, with matched CPU frequency, cache size/ways before conversion, U50 shell and input data. Attribute changes due to kernel scheduling and memory management explicitly rather than treating the results as bare-metal equivalents.

## 6. Mandatory test matrix and acceptance

| Test ID | Required observation | Minimum evidence |
|---|---|---|
| LNX-T01 | Firmware -> SBI -> Linux entry | UART/MMIO console trace, hart ID/DTB/satp and kernel image manifest |
| LNX-T02 | Kernel reaches PID 1 | Complete boot log, `/init` exit/shell receipt and userspace ELF execution |
| LNX-T03 | Timers, traps, VM, process and syscall health | Guest `uname`, VM/fault and scheduler tests, no kernel oops |
| LNX-T04 | Conventional L2 Linux correctness | BL microbenchmark and FP16/scalar oracle outputs |
| LNX-T05 | CacheFlex device discovery and ABI | Driver load/built-in log, `/dev/cacheflex`/chosen UAPI and feature report |
| LNX-T06 | Normal user process alloc/copy/compute/writeback/release | Correct result, matching SPM counters and no leaked handles |
| LNX-T07 | User privilege, invalid pointer, stale handle and capacity | EPERM/EFAULT/ENOSPC equivalents; zero unauthorized modification |
| LNX-T08 | Two Linux tasks stress scheduler, SPM context and RVV state | Preemption and task-switch trace, exact per-task state restoration |
| LNX-T09 | `fork`/`exec`/`exit`/signal/kill during bridge | Safe cleanup, no other-owner exposure and no torn writes |
| LNX-T10 | Linux `vlenb` and RVV at three target widths | Correct 64/128/256 byte VLEN and numerical/mask/tail tests |
| LNX-T11 | W1–W7 GEMM under Linux: BL vs CF | Same tensors, independent oracle, cycles/time and memory/SPM traffic |
| LNX-T12 | Linux fused/unfused attention: BL vs CF | Correct FP16 result, per-width feature and timeout receipts |
| LNX-T13 | Host <-> Linux guest HBM/PCIe handoff | DMA fencing/flush/invalidate, memory isolation and result hashes |
| LNX-T14 | Linux cold/warm boot, trap, timeout, recovery on U50 | Device ID, shell/bitstream hashes, boot log and recovery evidence |
| LNX-T15 | CacheFlex disabled: Linux remains functional | Ordinary cache behavior, scheduling and no spurious SPM operations |
| LNX-T16 | Driver/UAPI compatibility and regression | ABI version rejection, module/built-in compatibility, compiler output tests |

`LNX-026` For each test, width and environment, report `PASS`, `FAIL`, `BLOCKED`, `UNSUPPORTED`, or `NOT_RUN` with actual raw logs and input/revision hashes. Do not collapse `kernel_banner`, `PID1`, `LINUX_SCALAR_ONLY`, `LINUX_RVV`, `LINUX_CF_SINGLE_TASK`, and `LINUX_CF_PREEMPTIVE` into one success Boolean. A Linux+CacheFlex completion claim requires the protected multi-task evidence, correct vector/CacheFlex exception semantics and at least one **on-card U50** paired BL/CF workload at a specified VLEN. All three widths remain required engineering targets; failed placement/timing at a width is a documented limitation, not a forged pass.

## 7. References and implementation boundaries

**Project source:** `SPEC.md`, `OS_SPEC.md`, `OS_RUNTIME_SPEC.md`, `HARDWARE_SPEC.md`, `MICROARCH_SPEC.md`, `CPU_READINESS_SPEC.md`, `FIRMWARE_SPEC.md`, `ABI_SPEC.md`, `COMPILER_SPEC.md`, `SOFTWARE_SPEC.md`, `FPGA_SPEC.md`, `HOST_SOFTWARE_SPEC.md`, `HOST_CARD_INTERFACE_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md`, `VERIFICATION_SPEC.md`, `U50_TEST_SPEC.md`, `INTEGRATION_TEST_SPEC.md`, `MEASUREMENT_SPEC.md`.

**External engineering references (not claims that this port exists):** Linux RISC-V boot requirements `https://www.kernel.org/doc/html/latest/arch/riscv/boot.html`; Linux RISC-V Vector Extension support `https://cdn.kernel.org/doc/html/latest/arch/riscv/vector.html`; OpenSBI `https://github.com/riscv-software-src/opensbi`; Tenstorrent Ocelot vector limitations `https://github.com/tenstorrent/riscv-ocelot/blob/bobtail/main/README-TT.md`.
