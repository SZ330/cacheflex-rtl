# On-card session of Gate G5

This directory is the top of the deployment bundle (`fpga/u50/scripts/make_bundle.py`).  It runs on the host that has the
Alveo U50, in a session that is authorized to use the card.  Nothing here synthesizes, links or simulates: bitstreams and
guest images are built on the build host and only copied.

1. **Copy** (from the build host; `kernels/` stays there):
   `rsync -a --exclude kernels BUNDLE/ <board host>:cacheflex_u50_runs/<bundle id>/`
2. **Check** every hash: `python3 board_session.py check`
3. **Build** the host tools against the installed XRT: `source /opt/xilinx/xrt/setup.sh && python3 board_session.py build`
4. **Look at the commands** first, nothing runs: `python3 board_session.py plan --vlens 128`
5. **Run**, ascending VLEN, BL before CF:
   `python3 board_session.py run --device <user BDF> --mgmt <management BDF> --out results --attest U50-B03="<who compared J18 with which XDC, when>"`

`run` starts with the preflight U50-B01..B08 and stops there unless all of it passes.  U50-B03 comes first: a person
compares pin J18, its IOSTANDARD and its pull with the installed UG1371 master XDC, and without that `--attest` no command
runs and nothing is loaded.  Every session needs a new `--out` directory.  `run` stops before the next VLEN
when a test failed, and at once when power reaches 75 W, a temperature limit is reached or telemetry is lost.  The card
is programmed only through `--program X.xclbin` of the `u50-*` tools, which is volatile; the golden QSPI image is read
before and after and never written.

What the linked designs show about J18, for that comparison: the static shell drives the pin with a register that samples the
CATTRIP output of the HBM, IOSTANDARD is LVCMOS18, no part of the kernel is connected, and **no pull is set on the pad**, while
`U50_FPGA_HOST_SPEC.md` section 1 expects `PULLDOWN` (`link_cattrip.json` beside the link receipts, `scripts/audit_link_cattrip.py`).
Whether that is what the master XDC and AR#72607 want of the shell is for the person who attests U50-B03 to decide.

Results are `results/session.json` and one directory per step with the command, its output and the receipt of the tool
(RESULT_SCHEMA, environment `u50_board`).  Tests that need numbers pass only when the host oracle recomputed the raw
result buffer the guest wrote to HBM.  The directed CacheFlex programs (U50-S02, S03, S06, S08, S09, S10) log every
instruction instead, and the next step, `replay`, repeats the log on the ISA model.  A `trap`, `timeout`, `exit`,
`reject` or `interrupt` step passes when the receipt shows exactly that failure, so the receipt of such a step says
`FAIL` and the session says `PASS`.

Without an `.xclbin` for a profile its tests are recorded as `BLOCKED`.  To add one: link it on the build host
(`fpga/u50/scripts/link_u50.py`), make a new bundle with `--xclbin`, and copy that.
