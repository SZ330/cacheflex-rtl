# HOST_CARD_INTERFACE_SPEC.md — PCIe/XRT Host Control and Guest Boot ABI

**Status:** **proposed project ABI**, not an existing Tenstorrent/AMD interface. The register map below is a concrete design target to keep host code, FPGA RTL and tests consistent. The selected U50 shell may require wrapping this bank behind an AMD Vitis RTL-kernel control interface. Version and verify the final mapping before shipping binaries.

## 1. Architecture and host control responsibilities

The processor is an **autonomous RISC-V CPU implemented inside FPGA fabric**. A Linux host connected to the Alveo U50 over PCIe controls it; the host is not executing guest instructions. The host shall (a) enumerate/identify card and shell; (b) load guest image and test buffers into U50-attached memory; (c) synchronize/transfer ownership and assert CPU release from reset; (d) read completion/fault/status and counters; (e) retrieve and independently validate result bytes; (f) recover a wedged or faulting run without unsafe persistent flash changes. The guest runtime/CacheFlex ISA remain distinct from PCIe host commands.

Flow A uses a *supported* Vitis RTL kernel `.xclbin` and XRT buffers; AMD's platform handles PCIe, deployment, memory transfers and clocks subject to its own ABI. The implementation must adapt the internal register scheme to legal kernel control semantics (`ap_ctrl_hs`, `ap_ctrl_chain`, or a documented free-running model). Do not assume arbitrary custom BAR offsets are exposed directly to user software by XRT. Flow B requires a separately designed PCIe host access bridge and kernel driver; it may implement the same register map as a BAR aperture after legal PCIe configuration.

## 2. Proposed control-aperture register map (little endian, 32-bit word accesses)

| Byte offset | Name | Access | Semantics |
|---:|---|---|---|
| 0x0000 | `DEVICE_ID` | RO | Magic `0x43465535` (project tag, not an AMD device ID) |
| 0x0004 | `ABI_VERSION` | RO | major in [31:16], minor in [15:0]; initial proposal `0x00010000` |
| 0x0008 | `CAPABILITIES` | RO | bit0 RVV, bit1 CacheFlex/SPM, bit2 HBM, bit3 counter telemetry, bit4 guest reset, bit5 vector precise faults; other bits zero until specified |
| 0x000C | `VLEN_BITS` | RO | exactly 256 diagnostic or 512/1024/2048 target, according to elaborated hardware |
| 0x0010 | `CONTROL` | WO, W1P | bit0 `START`, bit1 `HALT`, bit2 `SOFT_RESET`, bit3 `CLEAR_DONE_ERROR`; illegal simultaneous control requests are rejected |
| 0x0014 | `STATUS` | RO | bit0 BUSY, bit1 HALTED, bit2 DONE (sticky), bit3 FAULT (sticky), bit4 HBM_READY, bit5 SPM_ENABLED |
| 0x0018 | `ERROR_CODE` | RO | 0 success; nonzero project-defined terminal error code (see below) |
| 0x001C | `IRQ_STATUS` | RW1C | completed/fault event bits; semantics frozen in ABI version |
| 0x0020 | `ENTRY_PC_LO` | RW | low 32 bits of guest entry PC; write only while idle |
| 0x0024 | `ENTRY_PC_HI` | RW | high 32 bits of guest entry PC; write only while idle |
| 0x0028 | `IMAGE_ADDR_LO` | RW | low 32 bits of image address within guest-visible HBM |
| 0x002C | `IMAGE_ADDR_HI` | RW | high 32 bits of image address |
| 0x0030 | `IMAGE_SIZE_LO` | RW | low 32 bits of uploaded image size (bytes) |
| 0x0034 | `IMAGE_SIZE_HI` | RW | high 32 bits of image size |
| 0x0038 | `RESULT_ADDR_LO` | RW | low 32 bits of result-buffer address |
| 0x003C | `RESULT_ADDR_HI` | RW | high 32 bits of result-buffer address |
| 0x0040 | `RESULT_SIZE` | RW | result bytes and bounds, initially <=4GiB; avoid unbounded DMA |
| 0x0044 | `TIMEOUT_CYCLES` | RW | max guest/core cycles before terminal timeout (0=disabled only in trusted debug mode) |
| 0x0048 | `CYCLE_LO` | RO | low half of 64-bit captured core cycle counter |
| 0x004C | `CYCLE_HI` | RO | high half of 64-bit captured core cycle counter |
| 0x0050 | `SPM_READS_LO` | RO | low half of SPM load counter |
| 0x0054 | `SPM_READS_HI` | RO | high half of SPM load counter |
| 0x0058 | `SPM_WRITES_LO` | RO | low half of SPM store counter |
| 0x005C | `SPM_WRITES_HI` | RO | high half of SPM store counter |
| 0x0060 | `HBM_BYTES_LO` | RO | low half of measured HBM transfer bytes |
| 0x0064 | `HBM_BYTES_HI` | RO | high half of measured HBM transfer bytes |
| 0x0068 | `HEARTBEAT` | RO | monotonic forward-progress counter or documented run state |
| 0x006C | `FAULT_PC_LO` | RO | low half of guest faulting PC, if available |
| 0x0070 | `FAULT_PC_HI` | RO | high half of faulting PC, if available |
| 0x0074 | `RUN_ID` | RW | host-provided unique nonsecret run token, echoed in completion record |
| 0x0078 | `RESULT_CHECKSUM` | RO | optional diagnostic CRC32 of output region; never replaces independent host numerical oracle |
| 0x007C | `RESERVED` | RO | returns 0 |

Host writes of 64-bit address pairs commit **only on accepted START**; the FPGA shall latch a coherent pair. Counter read semantics: reading `*_LO` latches `*_HI` until the corresponding HI read, or all counter values are exposed through a single `SNAPSHOT` action if the implementation selects it. The rule must be consistent and tested. All reserved bits shall read 0, and writes shall not cause side effects. Endianness shall be little-endian for all host and guest structures. Pulse commands shall never retrigger from a held `1`.

## 3. Command, state and exception requirements

`HOST-01` power-on or image load leaves the guest core halted until HBM and control interfaces are initialized. `HOST-02` `START` accepted only when idle/HBM_READY, image address/size/result window and entry PC are aligned, bounded and legal. `HOST-03` host must sync/copy data to the device **before** publishing START; guest must invalidate appropriate cache lines before consuming host-written buffers. `HOST-04` a normal completion writes the output, performs guest data-cache clean/fence and sets DONE with `RUN_ID`; host then waits/synchronizes device data back before reading. `HOST-05` HALT and SOFT_RESET quiesce outstanding CPU/AXI requests, drain or cancel in-flight SPM bridges safely and record reason; no stale DONE allowed on the next run. `HOST-06` timeout/fault preserves an error receipt and never returns a success checksum. `HOST-07` arbitrary guest addresses shall not access host BARs, other tenants or control/status fabric; guard all outgoing HBM requests.

Suggested error values (freeze before implementation): `0x01` illegal command/state; `0x02` bad image/entry/bounds; `0x03` HBM not ready or AXI error; `0x04` guest synchronous trap; `0x05` watchdog timeout; `0x06` SPM/owner violation; `0x07` runtime output validation failure; `0x08` incompatible ABI/VLEN/ISA. Implementations may extend values with a version bump; unknown error values must be propagated verbatim.

## 4. Guest firmware image contract

A manifest shall accompany each ELF or flat image with: `image_sha256`, source SHA, CPU model/config/ISA extension string, `VLEN_BITS`, SPM ISA version, reset/entry PC, physical load regions, segment sizes, BSS initialization policy, stack, result descriptor address/length, input checksum, endian mode, and expected test identifier. The upload tool shall reject mismatched VLEN or incompatible ISA configuration rather than running an incorrect binary. Guest `misa`/`vlenb`/SPM capability readback at runtime must match the manifest. HBM page tables and memory carve-outs must be validated before jumping to the entry point.

For the first bare-metal bring-up, static-linked images and a single guest hart are sufficient. Booting Linux or supporting host-initiated guest processes is a later feature with independent MMU, privilege, interrupt, vector/CSRs and SPM context-switch tests.

## 5. Host API contract (proposed)

Required library operations, regardless of implementation language:

```text
open_card(selector) -> Device {sku, shell, xrt, abi, vlen_bits}
load_image(elf_or_flat, manifest) -> ImageReceipt {hbm_segments, sha256}
write_buffer(address, host_bytes) -> DmaReceipt {bytes, sha256}
execute(run_id, entry_pc, input_descriptor, result_address, timeout) -> RunReceipt
read_buffer(address, length) -> bytes
read_counters() -> CounterSnapshot
soft_reset() -> ResetReceipt
close() -> void
```

All APIs must return explicit errors, never fabricate a hardware-success status, and support timeouts and deterministic log files. The host executable name is an implementation choice; command examples in test specs are **interface-level examples**, not claims that a CLI already exists. Host protocol unit tests must operate with a mock device as well as the deployed U50 image.

## 6. Data ownership, security and independent tests

`HOST-08` resource descriptors must be bounds-checked (start, length, overflow and access rights). `HOST-09` prevent overlapping input/output apertures unless the test explicitly supports in-place operation. `HOST-10` no access to arbitrary physical HBM channels or host memory through unvalidated guest addresses. `HOST-11` verify cold/warm cache and multi-run host-to-guest data-consistency cycles, including midrun abort. `HOST-12` collect debug logs via host-visible HBM ring or result buffer, not by assuming a UART. `HOST-13` output must include per-run `binary_sha256`, `bitstream_sha256`, `run_id`, `status`, `vlenb`, clock, checksum and independent numerical oracle verdict.

## 6A. Linux guest boot extension

`CARD-LNX-01` The host-controlled guest loader shall stage a Linux bundle (OpenSBI/firmware, kernel Image, DTB, initramfs), publish each validated guest physical address and length, start the RV64 kernel through the approved S-mode handoff, and retrieve complete guest console output and a separate PID-1-ready signal. Host Linux running XRT alone does not count. Include timeout, kernel panic and watchdog/recovery status in the interface contract.

## 7. Acceptance

`HOST_ABI_READY` requires host library+mock tests, programmed U50 enumeration, version/capability read, image upload verified by readback, guest executes a scalar self-check, completion/result readback, fault and timeout receipts, repeat-run reset and host/CPU buffer-visibility tests. On-card output must be from a deployed `.xclbin` or `.bit`; emulator-only test evidence shall be labeled separately. A working host XRT shell alone is not evidence that Ocelot or CacheFlex runs in the FPGA.
