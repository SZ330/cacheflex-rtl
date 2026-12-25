# RTL changes that wait for the next bitstream rebuild

The shell RTL in `fpga/u50/rtl` is the RTL of the current build receipts (BUILD-06, BUILD-07a) and of the packaged kernels. Every receipt records its SHA-256, so any edit makes all of them stale. A rebuild of all ten profiles takes about 23 hours of Vivado time. Changes that are finished but not worth a rebuild of their own are kept here as patches. They go in with the rebuild on the current Ocelot pin, whose fix of `tt_store_buffer.sv` (HW-SAFE-01 item 3) needs new bitstreams anyway.

| Patch | Change | Until then |
|---|---|---|
| `0001-start-rejects-run-param-page.patch` | `CONTROL.START` rejects an `IMAGE` or `RESULT` range that overlaps the run-parameter page `[0x8FEFF000, 0x8FF00000)` with `ERROR_CODE = 0x02` (`host_registers.control_rules`). Two comparators in the bounds check of `cf_u50_hreg_ctrl.sv`; the check that `IMAGE` and `RESULT` do not overlap each other stays. | **The card does not check the page.** It does reject an `IMAGE` and a `RESULT` that overlap each other. The host library refuses a run with an image, input or result buffer over the page before it writes `START`, the mock device answers `0x02` for an image or result, and the guest programs refuse such a result buffer. A host that writes the registers without the library is not stopped. |

Apply a patch from the repository root, then rebuild every width from BUILD-06 on:

```
patch -p1 < fpga/u50/pending/0001-start-rejects-run-param-page.patch
python3 fpga/u50/scripts/gen_hreg_pkg.py --check
```

`tests/fpga/test_u50_rtl.py` applies the patch to a copy of the shell and runs its register tests, so it stays applicable.
