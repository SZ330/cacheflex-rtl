# host/: Alveo U50 host control library and JSON CLI

This directory implements U50_FPGA_HOST_SPEC.md §§3-4:

- requirements HOST-001..011, HOST-LNX-01..02 and CARD-LNX-01;
- register protocol rules HREG-01..13;
- the mock-device side of the HOST-T01..T12 integration tests.

```
make -C host [BUILD_DIR=DIR]        # libu50host.a, bin/u50-{info,load,run,dump,reset,bench,oracle}, unit tests
make -C host test                   # C unit tests (mock device) + C++ API check
make -C host U50_WITH_XRT=1         # also link the XRT native backend (needs $XILINX_XRT)
bash scripts/check_host_sw.sh       # preflight + tests/host (builds host/ into a scratch dir)
```

## Layout

| Path | Contents |
|------|----------|
| `include/u50_host.h` | Public C API (usable from C++): the spec's `u50_open` … `u50_close`, plus `u50_run_ex`, `u50_bo_write` / `u50_sync`, `u50_load_linux`, telemetry and cancel helpers. Defines the host-only `cf_device_caps_t` / `cf_counter_snapshot_t`. |
| `include/u50_mailbox_ext.h` | Guest telemetry and Linux handoff blocks in the reserved tail of the mailbox header page. |
| `src/u50_host.c` | Device open / identify / lock; DMA (BO shadow, sync, ownership, range checks, DMA log); START / poll / DONE / FAULT protocol; console ring capture; reset modes; counter snapshots; programming guard. |
| `src/u50_load.c` | FW-MANIFEST-1 validation, ELF64 + IC-001 `.cacheflex.abi` stamp checks, segment staging with readback verification, Linux boot bundles. |
| `src/u50_mock.c` | Register-accurate HREG-MAP-1 model with guest DRAM. It executes CFMG scripted guests (`include/u50_mock_guest.h`). |
| `src/u50_xrt.c`, `src/u50_xrt_impl.cpp` | XRT backend. Without `U50_WITH_XRT` it fails closed with `BLOCKED`. |
| `src/u50_receipt.c` | RESULT_SCHEMA receipts and the status policy. |
| `include/u50_result_fmt.h` | Raw result image (`CFRB`) and run parameters (`CFPB`) shared with the guest programs. |
| `src/u50_oracle.c` | Independent reference of every result section, computed on the host from the seed alone: bit-exact, or FP64 accumulation for the FP16 GEMM and attention outputs. |
| `cli/u50_cli.c` | Multi-call CLI selected by `argv[0]`. |
| `tools/gen_u50_registry.py` | Generates the registry-derived strings and key lists. |
| `tests/` | C unit tests and the C++ header check. |

The pytest integration suite (HOST-T01..T12, Linux) lives in `tests/host/`.

## Devices

Select a device with `--device`. If you don't, the CLI uses `$U50_DEVICE`, and then `xrt:0`. The default is the hardware, never the mock.

- `xrt[:index|BDF]`
  - The physical U50, or XRT hw_emu when `XCL_EMULATION_MODE=hw_emu`.
  - Without XRT support built in, or without a card, every tool returns a `BLOCKED` receipt.
- `mock[:k=v,...]` — register/DMA protocol model, for example `mock:vlen=1024,mode=bl,state=/path/card.state`.
  - `state=` persists the modelled card between processes and serialises access with a `flock`.
  - Other keys inject faults and environments: `vlen`, `mode`, `sku`, `shell`, `flow`, `dram`, `hbm_cal`, `hbm_fail`, `temp`, `hbm_temp=<C>|none`, `power`, `throttle`, `airflow`, `telemetry=none`, `thermal_trip`, `remove_after`, `ignore_watchdog`, `unprogrammed`, `clock_mhz`.
  - Mock receipts are bring-up diagnostics, never hardware evidence:
    - they carry `environment = "build_only"`, `runtime_mode = "none"`, `classification = "DIAGNOSTIC_BRINGUP"` and `host.backend = "mock"`;
    - the guest's mode (`bare_metal` / `linux_guest`) is kept in `host.runtime_mode_requested`;
    - they are never `PASS`: a successful mock run is `BLOCKED` with blocker reason `mock_device_only`;
    - the mock's modelled counters, clock and telemetry are reported under `host.*`, never under `measurements`.
  - A physical-board command (`xrt`) on a host without XRT or a card is `BLOCKED` with blocker reason `mock_device_only`.

## Guest buffers and the HREG v1 protocol

- Every guest physical address the host hands over must be 4 KiB aligned: `IMAGE_ADDR`, `RESULT_ADDR`, input buffers, every `u50_bo_write` / `u50_sync` / `u50_upload` / `u50_download` range, and each manifest segment. The Linux Image must be 2 MiB aligned.
- Sizes are any positive byte length inside the DRAM window, with no 64-bit wraparound.
- HREG v1 (`ABI_VERSION 0x00010000`) has no in-place mode. If the image or input overlaps the result buffer, the run is rejected with `OVERLAP`; the device itself rejects it with `ERROR_CODE 0x02`.
- The run-parameter page `RUN_PARAMS` (`[0x8FEFF000, 0x8FF00000)`) is reserved. An image, input or result buffer that overlaps it is rejected with `OVERLAP` before `START`.
- Guest memory belongs to the guest until `STATUS.BUSY` is 0. The shell can publish `STATUS.FAULT` while `BUSY` is still set, when issued AXI transactions do not drain in time. `u50-run` then waits one more second for `BUSY` to clear, reports the device's fault and, if `BUSY` stays set, `recovery: not_quiesced`. The write response of `SOFT_RESET` does not mean that the reset has completed; `u50-reset` waits for `BUSY == 0`.
- While `STATUS.FAULT` is set, the first latched `ERROR_CODE` and `FAULT_PC` are kept until `CONTROL.CLEAR_DONE_ERROR`. Later rejected commands do not overwrite them.
- Stalled-heartbeat hang detector: while `STATUS.BUSY` is set, `u50_run_ex()` polls `CF_HREG_HEARTBEAT` (`0x0068`) and tracks monotonic progress. If `CF_HREG_HEARTBEAT` does not advance for the configured stall window (default `120000` ms, configurable via `--heartbeat-stall-ms <ms>` / `--stall-ms <ms>` or `CF_U50_HEARTBEAT_STALL_MS` with CLI > env > default precedence; `0` disables), the host aborts promptly with outcome `HANG` (`timed_out: "heartbeat_stall"`), records frozen heartbeat / stall elapsed & window ms / pre-reset `STATUS` / `FAULT_PC` / counters under `host.run.heartbeat_stall`, and executes `SOFT_RESET` recovery (`recovery: "soft_reset_ok"`).
- Telemetry gate:
  - Runs abort at 85 C on either the FPGA or the HBM sensor, and at or above the 75 W card power limit.
  - `U50_TEMP_LIMIT_C` can lower the temperature limit. A higher value is clamped to 90 C.
  - Missing power, FPGA or HBM telemetry blocks the run (`TELEMETRY`).

## Manifests and Linux bundles

- An optional per-segment `file` is resolved relative to the manifest's directory.
  - Empty paths, absolute paths, `..` components and symlinks that leave the directory are rejected (`MANIFEST`).
  - Each segment's SHA-256 is verified before upload.
- In Linux modes `config.linux.image_sha256` covers the kernel Image.
- `artifacts[]` records a SHA-256 for each of: `opensbi`, `linux_image`, `dtb`, `initramfs`, `boot_manifest`, and any staged `guest_elf`.
- The PID-1 readiness marker defaults to `CACHEFLEX_PID1_READY`. A manifest can override it with `pid1_ready_marker`.

## Raw results and the numerical oracle

The console is telemetry. A guest's own `PASS` line or `CFRES` checksum never decides a numerical result.

- `u50_accept`, `gemm_bench` and `attn_bench` write the raw bytes they computed into the result buffer (`RESULT_ADDR`, `RESULT_SIZE`; `--result-gpa`, `--result-size`) as one `CFRB` image.
- `--oracle SECTION[,...]` downloads that image after `DONE`, recomputes every section and requires the named ones. A section that is missing, incomplete or outside its tolerance fails the run.
- `u50-oracle --image FILE --oracle SECTION[,...] [--vlen BITS] [--variants bl|cf]` checks a saved image without a device.
- The host clears the first page of the buffer before `START`, so results of an earlier run are never read as new ones.
- `--param NAME=VALUE` sets a run parameter. Parameters go to the guest in the `CFPB` block of the page `RUN_PARAMS` (registry: `memory_map.run_param_layout`), because the guest cannot read `RESULT_ADDR` from the host registers.
- `--handoff N` exchanges data with a running Linux guest through `HOST_SHARED` (LNX-T13): in each of N rounds (at most 16) the host writes new data by DMA, the guest discards its cached copies, hashes the data and answers, and the host reads the answer by DMA. `host.handoff` in the receipt has both sides' SHA-256 of every round, the number of lines the guest still read as old data, and the state of the guard pages. A failed exchange makes the run a `FAIL`; a good one does not make it a `PASS`, because it says nothing about the rest of the guest program. The rules and the layout are in `include/u50_handoff.h`. This is the only host access to guest DRAM outside the mailbox while the guest runs, and it cannot leave `HOST_SHARED`.
- `--no-spm` declares that the program does not use the SPM. On a CacheFlex card the receipt variant is then `CF-OFF`. A `CF-ON` run without SPM activity cannot `PASS`, and neither can a `BL` or `CF-OFF` run with it.
- `u50-bench` runs CFMG scripted guests, which only the mock executes. On a card, run `u50-run` once per profile.

## Mailbox extension

The frozen mailbox fields (`0x00..0x77`) never move. The host-owned blocks live in the reserved tail of the 4 KiB header page (`include/u50_mailbox_ext.h`). Both are cleared before every `START`.

| Offset | Block | Direction | Contents |
|--------|-------|-----------|----------|
| `0xF80` | guest telemetry (`CFGT`, v1) | guest → host | `spm_bridge_ops`, `spm_lsq_ops` |
| `0xFC0` | Linux handoff (`CFLH`, v1) | host → guest | `kernel_gpa`, `dtb_gpa`, `initramfs_gpa`, `initramfs_size` |

HREG-MAP-1 only has the CYCLE, SPM_READS, SPM_WRITES and HBM_BYTES counters, and `u50_get_counters` reads them atomically. The finer SPM bridge and LSQ counters come from the guest telemetry block:

- every guest on a card with `CF_HREG_CAP_CACHEFLEX_SPM` must publish a valid block before signalling DONE (the mock's scripted guest does; `U50_MG_F_NO_TELEMETRY` models one that does not);
- they are `0` on a card without the CacheFlex SPM capability;
- they are `null` when the block is missing or invalid on a CacheFlex card, which blocks `PASS`.

`u50-dump --mailbox` decodes both blocks.

## Exit codes and receipts

Each tool prints one receipt to stdout as a JSON object (`u50-bench` and `--repeat` print a JSON array). Use `--receipt FILE` to also write it to a file. Use `--out-root DIR` to write `DIR/<date>/<run_id>/<profile>/manifest.json`.

| Exit code | Meaning |
|-----------|---------|
| `0` | `PASS` |
| `1` | `FAIL` |
| `2` | `BLOCKED`, `NOT_RUN` or `UNSUPPORTED` |
| `130` | Interrupted (`SIGINT` / `SIGTERM`) |
| `64` | Usage error |

On `xrt`, `PASS` requires all of the following:

- the independent host oracle (`--oracle` / `--expect-sha256` / `--expect-file` / `--oracle-json`) returns `PASS`;
- a manifest-validated guest;
- every RESULT_SCHEMA PASS evidence path for the environment.

Anything missing becomes a `BLOCKED` receipt that lists what is missing.

`source_revisions` comes from `SOURCE_REVISIONS.json` in the source root when that file exists, and from git otherwise. The deployment bundle has that file, because the board host has no checkout.
