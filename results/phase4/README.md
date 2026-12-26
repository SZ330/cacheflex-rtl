# results/phase4 - Alveo U50: linked kernels and board tests

Phase 4 evidence since 2026-12-25.  The flow, its gates and how to repeat it are in [fpga/u50/README.md](../../fpga/u50/README.md).
Earlier shell-only, out-of-context and board-preflight receipts stay in `fpga/u50/evidence/`.  The status of every gate and
profile, with the path and SHA-256 of its receipt, is in `fpga/u50/evidence/readiness_matrix.json`; a `BLOCKED` row also
carries the reason, the prerequisite and the next action of its receipt.  `complete` there means that every test has a receipt, not
that every test passed.

| Directory | What |
|---|---|
| `2026-12-25/20261225T180000Z-u50-soc-r6/<profile>/BUILD-06`, `BUILD-07a` | Vivado synthesis, and placement and routing, of shell and SoC out of context |
| `2026-12-25/20261225T180000Z-u50-soc-r6/<profile>/BUILD-07b` | `v++ --link` into `xilinx_u50_gen3x16_xdma_5_202210_1` and its sign-off inside the shell |
| `2026-12-25/20261225T180000Z-u50-soc-r6/link_cattrip.json` | what drives pin J18 (`HBM_CATTRIP_LS`) in each linked design; the first, diagnostic record |
| `2026-12-25/20261225T180000Z-u50-soc-r6/cosim.json` | RTL co-simulation with the guest images of the earlier bundle |
| `2026-12-26/20261226T084000Z-u50-bundle-r5/link_cattrip.json` | the audit of pin J18 per `.xclbin` SHA-256 that the bundle carries (U50_FPGA_HOST_SPEC section 1, BOARD-007..010) |
| `2026-12-26/20261226T084000Z-u50-bundle-r5/cosim.json` | RTL co-simulation of the same shell and SoCs with the guest images of the bundle, with U50-V09b |
| `2026-12-26/20261226T090400Z-u50-preflight-r5/u50-board-preflight/<test>` | the preflight U50-B01..B08: BLOCKED |
| `2026-12-26/20261226T101800Z-u50-board-r7/u50-board/<test>` | the on-card tests: BLOCKED, with the commands and the bundle that each needs |
| `2026-12-26/20261226T090500Z-u50-board-r6/` | the same for the bundle `u50-g5-20261226-r5`; superseded |
| `2026-12-26/20261226T061000Z-u50-board-r5/` | the same for the earlier bundle `u50-g5-20261226-r4`; superseded |

## Kernels linked into the platform (Vitis 2025.1, `xcu50-fsvh2104-2-e`, stated clock 50 MHz)

| Profile | WNS / WHS ns, whole design | WNS ns, kernel | kernel LUT (SLR0 / SLR1) | FF | BRAM | DSP | `ap_clk` MHz | BUILD-07b | `.xclbin` SHA-256 |
|---|---|---|---|---|---|---|---|---|---|
| BL 128 | +0.055 / +0.009 | +1.183 | 238,220 (115,237 / 122,983) | 93,290 | 133 | 171 | 50 | PASS | `029d1bbab6516dd6` |
| CF 128 | +0.055 / +0.009 | +2.110 | 247,395 (143,398 / 103,997) | 97,599 | 139 | 171 | 50 | PASS | `0a4a153f66ded73e` |
| BL 256 | +0.037 / +0.009 | +0.456 | 322,302 (125,540 / 196,762) | 107,115 | 133 | 277 | 50 | PASS | `dbb51c0b9b03dce5` |
| CF 256 | +0.055 / +0.009 | +0.924 | 333,832 (183,378 / 150,454) | 111,631 | 139 | 277 | 50 | PASS | `63d9c584f8e064ce` |
| BL 512 | +0.055 / +0.009 | +0.862 | 491,370 (222,083 / 269,287) | 134,656 | 133 | 489 | 50 | PASS | `c0541170ea1d5e16` |
| CF 512 | +0.033 / +0.009 | +0.586 | 499,254 (233,042 / 266,212) | 139,510 | 139 | 489 | 50 | PASS | `f0b6fb5fbafb1f28` |

* Whole design means the routed design with the platform.  Its worst paths are the platform's own; the kernel's is in the next column.
  The clocks listed in every `.xclbin` are `hbm_aclk` 450, `KERNEL_CLK` 500 and `DATA_CLK` 50 MHz; `DATA_CLK` is the kernel's `ap_clk`.
* `report_cdc` of the kernel has no finding.  `report_cdc` of the whole design is archived beside it; what it finds inside the
  platform's IP is counted in the receipt, not judged.
* VLEN 1024 and 2048 have no `.xclbin`: they need more LUTs than the platform's dynamic region has.  They were not built again; their
  receipts are BLOCKED and cite the run that found this.

## Not in git

`.xo` and `.xclbin` files are too large for git.  Each receipt names them with their SHA-256.

## On the card

Nothing in this directory was measured on a card.  The tests need two things that the build session did not have: a shell on the board
host, and a person who compares pin J18 with the UG1371 master XDC of the installed card (U50-B03) before anything is loaded.  With the
bundle `u50-g5-20261226-r6` (its index is `fpga/u50/bundle/INDEX.json`), from a session that may open remote shells:

```sh
python3 fpga/u50/scripts/board_remote.py push    --bundle out/bundle/u50-g5-20261226-r6 --execute --authorized-by "<who, when>"
python3 fpga/u50/scripts/board_remote.py build   --bundle out/bundle/u50-g5-20261226-r6 --execute --authorized-by "<who, when>"
# on the board host, in cacheflex_u50_runs/u50-g5-20261226-r6: write the form of U50-B03, which a person then fills in
python3 board_session.py attest --out b03.json
# again on the build host
python3 fpga/u50/scripts/board_remote.py run     --bundle out/bundle/u50-g5-20261226-r6 --session g5-1 --execute --authorized-by "<who, when>" \
    --device 0000:01:00.1 --mgmt 0000:01:00.0 -- --attest U50-B03=b03.json
python3 fpga/u50/scripts/board_remote.py collect --bundle out/bundle/u50-g5-20261226-r6 --session g5-1 --execute --authorized-by "<who, when>"
```

Without `--execute` each line only prints its commands.  `run` loads only `.xclbin` files whose SHA-256 is in the audit record and in
the filled-in form ([fpga/u50/board/README.md](../../fpga/u50/board/README.md)), and stops at 75 W, at a temperature limit and when
telemetry is lost.  Guest Linux with RVV (U50-LNX-04 and -05) waits for a PASS of U50-V09b on BL and on CF at every width up to its own.  `collect` writes to
`results/phase4/<bundle id>/<session>/`.
