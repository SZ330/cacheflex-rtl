# On-card session of Gate G5

This directory is the top of the deployment bundle (`fpga/u50/scripts/make_bundle.py`).  It runs on the host that has the
Alveo U50, in a session that is authorized to use the card.  Nothing here synthesizes, links or simulates: bitstreams and
guest images are built on the build host and only copied.

1. **Copy** (from the build host; `kernels/` stays there):
   `rsync -a --exclude kernels BUNDLE/ <board host>:cacheflex_u50_runs/<bundle id>/`
2. **Check** every hash: `python3 board_session.py check`
3. **Build** the host tools against the installed XRT: `source /opt/xilinx/xrt/setup.sh && python3 board_session.py build`
4. **Look at the commands** first, nothing runs: `python3 board_session.py plan --vlens 128`
5. **Compare pin J18 (U50-B03)**, a person, before anything is loaded: `python3 board_session.py attest --out b03.json` writes the
   form for the `.xclbin` files of the bundle, and the person fills it in (below)
6. **Run**, ascending VLEN, BL before CF:
   `python3 board_session.py run --device <user BDF> --mgmt <management BDF> --out results --attest U50-B03=b03.json`

`run` starts with the preflight U50-B01..B08 and stops there unless all of it passes; U50-B03 is the first, and without a valid
form no command runs.  Every session needs a new `--out` directory.  `run` stops before the next VLEN when a test failed, and at
once when power reaches 75 W, a temperature limit is reached or telemetry is lost.  The card is programmed only through
`--program X.xclbin` of the `u50-*` tools, which is volatile; the golden QSPI image is read before and after and never written.

## U50-B03: pin J18 (`HBM_CATTRIP_LS`)

`U50_FPGA_HOST_SPEC.md` section 1 lets the runner load an `.xclbin` only when two files cover its SHA-256.  `cattrip_gate.py` has the
rules, and `run` hashes every `.xclbin` again right before the command that loads it.

* **The audit**, `evidence/link_cattrip.json`: what `scripts/audit_link_cattrip.py` read from the routed design on the build host.
  J18 is one output port in bank 68 (SLR1) with `LVCMOS18`; its pull is `PULLDOWN` or not set; one output buffer without a tristate
  drives it, from one register of the static shell that samples CATTRIP of the HBM; no cell of the kernel is on the way and no input
  of the link names the pin.  In all six linked designs **no pull is set**, which the specification accepts.
* **The attestation**, the filled-in form.  Who and when (UTC, `2026-12-26T09:30:00Z`); the absolute path and the SHA-256 of the
  UG1371 master XDC installed on the board host; and for every `.xclbin` the pin, bank, `IOSTANDARD` and pull seen in the audit, and
  `true` for "driven by the static shell only" and for "agrees with the master XDC".  Leave out an `.xclbin` that must not be loaded.

`run` rejects the whole form, and loads nothing, when a field is empty or differs from the audit, when the pull is `PULLUP`, `KEEPER`
or anything else, when it was made for another host or another audit, or when the lines of J18 in the master XDC cannot be read or
say something else.  A master XDC with `PULLDOWN` and a design without a pull do not contradict each other: whether they agree is for the
person to say.  The form is copied into the results.

A Flow B image needs the same comparison, of `fpga/u50/xdc/board/*.xdc` with the master XDC, before it is loaded.  There is no
Flow B image and no program that loads one here.

## Guest Linux (U50-LNX-01..05, LNX-T13, LNX-T14)

`guest/linux/` has one set of OpenSBI, kernel and initramfs, a device tree per boot mode and test list, and one manifest per
profile, boot mode and test list.  The device tree decides which programs `init` starts:

| boot mode | test list | programs | used by |
|---|---|---|---|
| `linux_bl` | `scalar` | scalar system tests and the five scalar workloads of LNX-T04, `/dev/cacheflex` must be absent | U50-LNX-01, 02, 03, LNX-T14 (BL) |
| `linux_cf_disabled` | `scalar` | the same on a CacheFlex card with the driver off | U50-LNX-01, 02, 03, LNX-T14 (CF) |
| `linux_cf_enabled` | `context` | driver, privileges, RVV and SPM state of preempted, forked and killed tasks | U50-LNX-03, 05 (CF) |
| `linux_bl`, `linux_cf_disabled` | `context` | the RVV part of it; no driver | U50-LNX-05 (BL, CF) |
| `linux_bl`, `linux_cf_enabled` | `kernels` | vector operations, GEMM W1..W7 at full size and attention against the scalar reference in the guest | U50-LNX-04 |
| `linux_bl`, `linux_cf_disabled` | `panic` | none: `init` is `/bin/false`, so the kernel panics | LNX-T14 |
| `linux_bl`, `linux_cf_disabled` | `hang` | none: `init` is `/bin/sleep`, so the watchdog of the host fires | LNX-T14 |

Each boot ends with `poweroff`, which OpenSBI turns into mailbox state DONE and exit code 0.  The receipt of `u50-run` stays `BLOCKED`
for a guest that is not bare metal; `board_session.py` judges the console of the boot with `linux_console.py` and records the
completion categories one by one: `kernel_banner`, `PID1`, `LINUX_SCALAR_ONLY`, `LINUX_RVV`, `LINUX_CF_SINGLE_TASK` and
`LINUX_CF_PREEMPTIVE`.  A test passes only when the categories it asks for are reached and all its programs passed; what else failed
in the same boot is in the record of the step.  The card's SPM counters must be zero in every boot but those that run the CacheFlex
programs (`linux_cf_enabled` with the `context` or `kernels` list), and not zero there.

No single boot shows a CacheFlex category.  They stand for lists of tests (contracts/decision_log.md R14), so `board_session.py` judges
them at the end of a session from all its Linux boots of a VLEN and prints what is missing; `session.json` has it under `linux`:

* `LINUX_CF_SINGLE_TASK`: U50-LNX-01..04 on BL and CF, with LNX-T01..T07, T10..T13, T15 and T16 shown by their boots.
* `LINUX_CF_PREEMPTIVE`: that, U50-LNX-05, LNX-T07b, T08, T09 and T14.

**A guest that stops while user programs may use RVV** (U50-LNX-03 to 05) is a `FAIL`, and the reasons name erratum
`OCELOT-RESERVED-OPV` of these bitstreams as a possible cause (`ERRATUM` in `board_plan.py`).  It is likely to happen: both boots of
this guest on the RTL at VLEN 128 stopped, one in U50-LNX-03 and one in U50-LNX-04.  Do not repeat the test to get a PASS:
report the FAIL with its output directory.  Only new bitstreams repair it (RTL change: work item Phase2-Ocelot-OPV-Fix).

**LNX-T13** exchanges data between the host and the running guest, in all three boot modes: `u50-run --handoff 8` on this side, and in
the guest the test-only kernel module `cf_hostshm` with its program (`linux/rvv/hostshm`, contracts/decision_log.md R15, R16; it is not
`/dev/cacheflex`, and there is no `/dev/mem`).  In every round the host writes new data by DMA, the guest discards its cached
copies, reads and hashes; then the other way round with a clean.  The test passes when the hashes of both sides agree in every round, the
pages around the data are untouched, the guest was refused everything outside its own window, and the system tests pass after the
module is gone.  `host.handoff` in the receipt has the host's side with the hash of every round.  User programs may not use RVV in these
boots, so the erratum above does not reach them.

* U50-LNX-04 and 05 run RVV user code under demand paging: U50-V09b has to pass first, in the same session.
* U50-LNX-03 needs U50-LNX-01, U50-LNX-02 and U50-S01 in the same session, and not U50-V09b.
* U50-LNX-02 boots, resets the guest from the host and boots again to PID 1 on the same loaded bitstream: that is the reboot the test asks
  for.  It never reboots the host and never touches the QSPI.  A `reboot` inside the guest ends in OpenSBI with exit code 2, because
  only the host can load the images again.
* LNX-T14 loads the bitstream of another VLEN and then its own (cold boot), boots again after a reset (warm boot), and boots after a
  kernel panic and after a guest that never ends.  `u50-run` says `FAIL` for these two, which is what the step expects, and
  resets the guest by itself; the next boot shows that this worked.
* The `kernels` boots have a limit of 4 hours.  Their real length on the card is not known yet.
* `python3 linux_console.py --mode linux_cf_enabled console.txt` judges a stored console again.

## Results

Results are `results/session.json` and one directory per step with the command, its output and the receipt of the tool
(RESULT_SCHEMA, environment `u50_board`).  Tests that need numbers pass only when the host oracle recomputed the raw
result buffer the guest wrote to HBM.  The directed CacheFlex programs (U50-S02, S03, S06, S08, S09, S10) log every
instruction instead, and the next step, `replay`, repeats the log on the ISA model.  A `trap`, `timeout`, `exit`,
`reject` or `interrupt` step passes when the receipt shows exactly that failure, so the receipt of such a step says
`FAIL` and the session says `PASS`.

Without an `.xclbin` for a profile its tests are recorded as `BLOCKED`.  To add one: link it on the build host
(`fpga/u50/scripts/link_u50.py`), audit its pin J18, make a new
bundle with `--xclbin` and `--cattrip`, and copy that.
