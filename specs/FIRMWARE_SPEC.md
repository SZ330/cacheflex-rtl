# FIRMWARE_SPEC.md — U50 Guest Boot ROM, Loader and Exception Monitor

**Scope:** the first code executed by the RISC-V core and the stable path from a PCIe host-provided ELF/image to a guest benchmark or OS kernel. The U50 is a host-attached accelerator card; it does not automatically boot a RISC-V guest from its platform firmware.

## 1. Image and boot protocol

`FW-001` Implement or configure a synthesizable reset/boot ROM and a guest startup image. The source of the ROM may be Chipyard's existing BootROM mechanism only after its generated addresses, core reset vector and U50 integration are confirmed. The external host must be able to stage a guest executable and data without relying on RISC-V Linux or a UART.

`FW-002` Define a versioned guest image manifest containing: magic, version, length, architecture (`RV64`), endianness, ISA extension requirements, `VLEN_bits`, CacheFlex ISA/ABI version, CPU reset vector or entry point, loadable segment addresses and permissions, stack region, BSS size, trap vector, mailbox address, content SHA-256 and an optional signature policy. No implicit fixed HBM address is permitted unless frozen in the approved board memory map.

`FW-003` Reject ELF files with a different machine/endianness, unsupported ISA features, incompatible `vlenb`, out-of-range segments, overlapping critical memory regions, corrupted hashes, invalid entry point or executable/data overlap with protected MMIO. The loader must validate every `p_paddr` or defined loader translation, including integer overflow and alignment.

`FW-004` A reproducible boot sequence must establish clock/reset stable; HBM controller initialized and ready; local instruction/boot memory available; host upload DMA completed and visible to instruction fetch; any required instruction-cache invalidation/fence performed; stack, traps and privilege configured; then deassert CPU reset or issue a start command. A timeout or missing HBM readiness must not release the CPU into an unknown address.

`FW-005` On entry, firmware reports build/image/profile IDs, actual `vlenb` and supported features into a host mailbox and must fail closed on mismatch. It must initialize BSS, data, stack alignment, global pointer, trap vector, timer/counter controls and platform IRQs as required by the approved guest ABI.

## 2. Trap and diagnostic boundary

`FW-006` The first-stage monitor must record machine cause, faulting PC/address, privilege mode, vector state diagnostics (`vl`, `vtype`, `vstart` where supported), CacheFlex error code/owner and pending bridge counters. A trap must never be reported as a successful benchmark completion. Do not assume the unmodified Ocelot VPU provides precise vector traps.

`FW-007` Provide a minimal versioned monitor-call ABI for privileged SPM management and counters during bare-metal bring-up; it should be replaceable by the OS syscalls described in `OS_SPEC.md` without changing the seven CacheFlex hardware instruction semantics. A rejected/unavailable service must return a defined error.

`FW-008` Support soft reset and cancellation from the host with a bounded timeout. Reset must quiesce guest caches, SPM and outstanding HBM/AXI traffic or explicitly classify the reset as destructive and invalidate all prior results. Protect the host's card recovery image/shell; firmware must never write management flash or reprogram PCIe configuration without an explicitly approved board-management flow.

## 3. Memory and consistency

`FW-009` Guest firmware must not assume XRT exposes physical BAR writes to arbitrary guest HBM addresses. The chosen host/XRT RTL-kernel or Vivado flow must implement and test the guest upload, download, control and DMA address translation explicitly.

`FW-010` Define regular guest cacheability for ROM, MMIO, HBM text/data and host-shared buffers. Host-uploaded code needs instruction-fetch visibility, and guest results need clean/fence/synchronization before host DMA read. The SPM slot namespace must remain separate from normal guest physical memory.

`FW-011` All guest memory bounds and peripheral addresses come from a single versioned map shared with linker scripts, host software, core/cache protection and test manifests. Where the existing Chipyard boot peripherals conflict with proposed HBM windows, the conflict must be resolved and tested rather than hidden by a hardcoded address constant.

## 3A. Required Linux firmware/boot capability

`FW-012` Alongside the bare-metal image format, support a selectable Linux boot bundle containing an S-mode RV64 Linux `Image`, DTB, initramfs, and M-mode SBI firmware (OpenSBI or an equivalent conformant platform port). Ensure the host knows all load addresses and image SHA-256 values; no U50 shell feature is assumed to provide an SBI firmware by default.

`FW-013` Implement and test the RISC-V Linux non-UEFI handoff: `a0` hart ID, `a1` physical DTB address, `satp=0`, correct S-mode entry, kernel 2 MiB RV64 alignment where applicable, valid protected firmware reservations, interrupt/timer behavior and a working console/host log. A bare-metal mailbox does not qualify as Linux userspace.

`FW-014` Preserve independent boot modes: bare-metal tests, Linux normal-L2 baseline, Linux with CacheFlex RTL present/disabled, and Linux with CacheFlex enabled. A boot failure in the CF mode shall not silently fall back to bare-metal or normal-L2 while reporting success. Test reset and host recovery for a hung kernel, and report Linux kernel boot/PID1 status separately from card enumeration.

## 4. Test and acceptance

`FW-T01` boot ROM fetches expected first instruction; `FW-T02` valid image loads and reports correct hashes; `FW-T03` wrong VLEN and ISA ABI version are rejected; `FW-T04` out-of-bounds/overlap/corrupt ELF rejected; `FW-T05` BSS/stack/data and `fence.i` work; `FW-T06` machine trap captures correct PC/cause; `FW-T07` host reset from idle/running/pending DMA gives safe status; `FW-T08` capability discovery matches generated RTL; `FW-T09` back-to-back warm launches work; `FW-T10` host and guest see coherent results only after explicit handoff.

Deliver firmware source, ROM initialization artifact with SHA, linker script, image manifest schema, guest startup ELF, trap monitor, and machine-readable boot/failure receipts for RTL and U50 separately.

**Normative references:** `LINUX_SPEC.md`, `HOST_CARD_INTERFACE_SPEC.md`, `OS_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md`, `ABI_SPEC.md`, `BUILD_REPRO_SPEC.md`.
