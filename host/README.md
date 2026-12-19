# host/: Alveo U50 host control library and JSON CLI

This directory implements U50_FPGA_HOST_SPEC.md §§3-4:

- requirements HOST-001..011, HOST-LNX-01..02 and CARD-LNX-01;
- register protocol rules HREG-01..13;
- the mock-device side of the HOST-T01..T12 integration tests.

```
make -C host [BUILD_DIR=DIR]        # libu50host.a, bin/u50-{info,load,run,dump,reset,bench}, unit tests
make -C host test                   # C unit tests (mock device) + C++ API check
make -C host U50_WITH_XRT=1         # also link the XRT native backend (needs $XILINX_XRT)
bash scripts/check_host_sw.sh       # preflight + tests/host (builds host/ into a scratch dir)
```

## Layout

| Path | Contents |
|------|----------|
| `include/u50_host.h` | Public C API (usable from C++): the spec's `u50_open` … `u50_close`, plus `u50_run_ex`, `u50_bo_write` / `u50_sync`, `u50_load_linux`, telemetry and cancel helpers. |
| `src/u50_host.c` | Device open / identify / lock; DMA (BO shadow, sync, ownership, range checks, DMA log); START / poll / DONE / FAULT protocol; console ring capture; reset modes; counter snapshots; programming guard. |
| `src/u50_load.c` | FW-MANIFEST-1 validation, ELF64 + IC-001 `.cacheflex.abi` stamp checks, segment staging with readback verification, Linux boot bundles. |
| `src/u50_mock.c` | Register-accurate HREG-MAP-1 model with guest DRAM. It executes CFMG scripted guests (`include/u50_mock_guest.h`). |
| `src/u50_xrt.c`, `src/u50_xrt_impl.cpp` | XRT backend. Without `U50_WITH_XRT` it fails closed with `BLOCKED`. |
| `src/u50_receipt.c` | RESULT_SCHEMA receipts and the status policy. |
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
  - Other keys inject faults and environments: `vlen`, `mode`, `sku`, `shell`, `flow`, `dram`, `hbm_cal`, `hbm_fail`, `temp`, `power`, `throttle`, `airflow`, `telemetry=none`, `thermal_trip`, `remove_after`, `ignore_watchdog`, `unprogrammed`, `clock_mhz`.
  - Mock receipts are labelled `fpga_hardware_emulation` with `host.backend = "mock"`.
  - Mock receipts are never `PASS`: a successful mock run is `BLOCKED`, with a blocker naming the missing hw_emu/board evidence. The mock's modelled counters, clock and telemetry are reported under `host.*`, never under `measurements`.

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

- the independent host oracle (`--expect-sha256` / `--expect-file` / `--oracle-json`) returns `PASS`;
- a manifest-validated guest;
- every RESULT_SCHEMA PASS evidence path for the environment.

Anything missing becomes a `BLOCKED` receipt that lists what is missing.
