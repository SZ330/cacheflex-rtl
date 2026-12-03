# HOST_SOFTWARE_SPEC.md — U50 Host Driver Adapter, Loader and Control Tools

**Scope:** host Linux userspace software to discover, program, control and inspect the AMD Alveo U50 running the project RISC-V/CacheFlex RTL. This is separate from **guest RISC-V** software. Use AMD XRT through a proven supported U50 platform where practical; an independent PCIe driver is a new design target, not an assumed requirement.

## 1. Host package and selected device boundary

`HOST-001` Provide an implementation of `HOST_CARD_INTERFACE_SPEC.md` as a reusable C++ or C library plus CLI, with executable build/test commands. The adapter must check actual U50 versus U50LV variant, PCIe BDF/device identity, XRT version, deployed shell/platform ID, FPGA image ID and available HBM banks before any guest image write.

`HOST-002` If a Vitis RTL kernel/XRT is used, access registers and device BOs via legal XRT APIs and the actual kernel argument/register offsets; do **not** assume a raw PCIe BAR mapping or that the default XRT kernel scheduler will automatically execute RISC-V ELF content. A custom Vivado PCIe top must instead define its own driver/MMIO/DMA interface and document platform compatibility.

`HOST-003` The host owns the lifecycle of a per-device run: open/lock device, validate platform, load matching configuration image, allocate approved HBM BOs, stage the guest program and input tensors, synchronize buffers, start the guest, poll status with timeout, stop/reset on failure, synchronize results, verify checksums, and close/release. No two host processes may concurrently corrupt the same guest HBM/CPU state.

`HOST-004` Implement at minimum the semantic API below; actual names may vary if the versioned contract is maintained:

```c
int u50_open(const char *selector, u50_device_t **device);
int u50_read_caps(u50_device_t *, cf_device_caps_t *caps);
int u50_program(u50_device_t *, const char *bitstream_or_xclbin);
int u50_load_guest(u50_device_t *, const char *elf_path, const char *manifest_path);
int u50_upload(u50_device_t *, uint64_t guest_pa, const void *, size_t);
int u50_run(u50_device_t *, uint64_t entry, uint64_t timeout_ms);
int u50_download(u50_device_t *, void *, uint64_t guest_pa, size_t);
int u50_reset(u50_device_t *, unsigned reset_mode);
int u50_get_counters(u50_device_t *, cf_counter_snapshot_t *);
int u50_close(u50_device_t *);
```

The hardware may expose only a subset of these operations at first; unsupported operations must return `UNSUPPORTED`. The final C ABI is frozen with a header, version field and matching hardware register-map CSV before acceptance.

## 2. DMA, memory and safety

`HOST-005` Every transfer records guest physical address, size, HBM bank/pseudo-channel, BO/buffer identity, alignment, sync direction, transfer count and completion status. Reject arithmetic overflow, forbidden MMIO/ROM addresses, out-of-range HBM windows and device-side AXI faults. The physical HBM mapping is established by the selected shell; 8 GB total installed does not guarantee one contiguous guest region.

`HOST-006` Implement a host/guest ownership protocol, including an explicit host-to-device sync before guest access and device-to-host sync after guest cache clean and completion. For warm-cache handoff tests, fail on stale data. Host DMA traffic is **not presumed coherent** with private CPU caches or SPM storage.

`HOST-007` Detect and handle PCIe device removal, wrong/old shell, bitstream-load failure, XRT error, HBM calibration failure, guest trap, watchdog timeout, thermal trip, soft-reset failure and interrupted host processes. Make errors recoverable where board documentation permits. Never overwrite management flash or a golden recovery image as part of ordinary benchmark execution.

`HOST-008` Before a U50 power/performance run, confirm required server airflow, thermal telemetry availability, card power limits and nonthrottled operation. If the board is unmonitored or throttles, record the limitation and avoid energy claims unsupported by telemetry.

## 3. CLI and result interfaces

`HOST-009` Supply CLI entry points such as `u50-info`, `u50-load`, `u50-run`, `u50-dump`, `u50-reset` and `u50-bench`, or equivalent commands with stable option names. They must be scriptable/noninteractive with JSON outputs, nonzero exit status on failure and meaningful timeouts.

`HOST-010` Every run emits a receipt conforming to `RESULT_SCHEMA.json` with environment `U50_BOARD`, or `VITIS_HW_EMULATION` when that is what ran. Mandatory fields include board ID, shell ID, bitstream SHA, Ocelot/Chipyard SHA, design profile, actual `vlenb`, program SHA, input/output SHA, numeric verification, guest cycles, achieved clock, wall time, telemetry provenance, test case and status.

`HOST-011` Provide an optional trace/performance view reading counters and exception logs over the approved control path, with safe snapshot semantics. Counter reads must not produce invalid SPM events or corrupt concurrent guest traffic.

## 3A. Linux guest boot bundle and control

`HOST-LNX-01` Accept a versioned Linux guest boot manifest identifying kernel Image, DTB, initramfs, OpenSBI/platform firmware, rootfs and driver/UAPI versions; stage each image in verified FPGA-accessible memory, perform the documented cache/fence handoff, start the selected Ocelot hart and capture full guest Linux console output through PID 1. Host x86 Linux/XRT is a prerequisite to card control but does not satisfy guest Linux boot.

`HOST-LNX-02` The host CLI shall report normal-L2 Linux, CacheFlex-disabled Linux and CF-enabled Linux as distinct modes; support bounded kernel startup/run timeouts, crash dumps/exception logs and safe reset, with hashes for binaries and bitstream. No fake successful result when the host times out waiting for guest Linux user-space readiness.

## 4. Integration tests

`HOST-T01` enumerate board + shell; `HOST-T02` wrong-card and mismatched image rejection; `HOST-T03` HBM BO upload/download and alignment; `HOST-T04` complete scalar boot/run/readback; `HOST-T05` guest ABI and `vlenb` mismatch rejection; `HOST-T06` warm-cache transfer consistency; `HOST-T07` repeated launch/reset; `HOST-T08` guest exception and timeout evidence; `HOST-T09` interrupt process during run without false PASS; `HOST-T10` bad PCIe/BAR/AXI address rejection; `HOST-T11` board telemetry/time trace; `HOST-T12` 512/1024/2048 baseline/CacheFlex profile identity and per-width receipts.

Deliver source, host library headers, CLI usage, platform qualification scripts, conformance tests, log parsing and data receipt examples; do not claim a physical U50 test without actual card logs.

**Normative references:** `HOST_CARD_INTERFACE_SPEC.md`, `U50_PLATFORM_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md`, `FIRMWARE_SPEC.md`, `MEASUREMENT_SPEC.md`, `BUILD_REPRO_SPEC.md`.
