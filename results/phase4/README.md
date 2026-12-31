# results/phase4 - Alveo U50: linked kernels and board tests

Phase 4 evidence since 2026-12-25.  The flow, its gates and how to repeat it are in [fpga/u50/README.md](../../fpga/u50/README.md).
Earlier shell-only, out-of-context and board-preflight receipts stay in `fpga/u50/evidence/`.  The status of every gate and
profile, with the path and SHA-256 of its receipt, is in `fpga/u50/evidence/readiness_matrix.json`; a `BLOCKED` row also
carries the reason, the prerequisite and the next action of its receipt.  `complete` there means that every test has a receipt, not
that every test passed.

| Directory | What |
|---|---|
| `2026-12-30/20261230T060000Z-u50-soc-r7/<profile>/BUILD-06`, `BUILD-07a`, `BUILD-07b` | the six profiles built again from Ocelot `abf2db00`, which has the fix of `OCELOT-RESERVED-OPV`: out of context, and linked into `xilinx_u50_gen3x16_xdma_5_202210_1` |
| `2026-12-30/20261230T060000Z-u50-soc-r7/link_cattrip.json` | the audit of pin J18 (`HBM_CATTRIP_LS`) of those six links, per `.xclbin` SHA-256; the bundle r14 carries it |
| `2026-12-30/20261230T060000Z-u50-soc-r7/SUMMARY.md` | what the receipts of that run do not say: a stopped first attempt, READY marks that were too early, the unrecorded source commit of one kernel, and which evidence is only in scripts and logs |
| `2026-12-30/20261230T060000Z-u50-soc-r7/build_order.json` | when each of its builds started and ended, and which overlapped |
| `2026-12-30/20261230T100300Z-u50-bundle-r14/INDEX.json` | index of the deployment bundle `u50-linux-20261230-r14`: those six `.xclbin` files, the LINUX_RVV guest of r13, the bare-metal images, the board programs; SHA-256 per file |
| `u50-r7-oncard/` | **real Alveo U50 on-card runs of that bundle** on `u50-board-host.local`, as collected: session `20261230T082400Z-u50-r7-vlen128-256`, with its VLEN 128 and 256 subset (42 PASS, 0 FAIL), and session `20261230T142900Z-u50-r7-vlen512-and-all6` (50 PASS, 1 FAIL); see "On-card runs of the r7 kernels".  `SUMMARY.json` has the counts, and the status and SHA-256 of every receipt in the two rows below; `u50-r7-oncard-artifacts.json` says where the files are that the receipts name |
| `2026-12-30/20261230T142900Z-u50-preflight-r6/u50-board-preflight/<test>` | the preflight U50-B01..B08 from the second session: 8 PASS |
| `2026-12-30/20261230T142900Z-u50-board-r16/u50-board/<test>` | the on-card tests from both sessions: U50-V09b PASS, U50-LNX-05 FAIL, 65 BLOCKED (not run, or not on every profile they apply to) |
| `2026-12-30/20261230T100300Z-u50-board-r15/u50-board/<test>` | the on-card tests of that bundle before it ran on the card: BLOCKED; superseded by `u50-board-r16` |
| `2026-12-25/20261225T180000Z-u50-soc-r6/<profile>/BUILD-06`, `BUILD-07a` | the run before it, Ocelot `feb6947c`: Vivado synthesis, and placement and routing, of shell and SoC out of context |
| `2026-12-25/20261225T180000Z-u50-soc-r6/<profile>/BUILD-07b` | `v++ --link` into `xilinx_u50_gen3x16_xdma_5_202210_1` and its sign-off inside the shell |
| `2026-12-25/20261225T180000Z-u50-soc-r6/link_cattrip.json` | what drives pin J18 (`HBM_CATTRIP_LS`) in each linked design; the first, diagnostic record |
| `2026-12-25/20261225T180000Z-u50-soc-r6/cosim.json` | RTL co-simulation with the guest images of the earlier bundle |
| `2026-12-26/20261226T084000Z-u50-bundle-r5/link_cattrip.json` | the audit of pin J18 per `.xclbin` SHA-256 that the bundle carries (U50_FPGA_HOST_SPEC section 1, BOARD-007..010) |
| `2026-12-26/20261226T084000Z-u50-bundle-r5/cosim.json` | RTL co-simulation of the same shell and SoCs with the guest images of the bundle, with U50-V09b |
| `2026-12-26/20261226T090400Z-u50-preflight-r5/u50-board-preflight/<test>` | the preflight U50-B01..B08: BLOCKED |
| `2026-12-26/20261226T101800Z-u50-board-r7/u50-board/<test>` | the on-card tests: BLOCKED, with the commands and the bundle that each needs |
| `2026-12-26/20261226T090500Z-u50-board-r6/` | the same for the bundle `u50-g5-20261226-r5`; superseded |
| `2026-12-26/20261226T061000Z-u50-board-r5/` | the same for the earlier bundle `u50-g5-20261226-r4`; superseded |
| `u50-g5-oncard-128-256/20261227T015500Z-vlen128-256-full/` | **real Alveo U50 on-card run** (`VLEN=128, 256`, BL & CF) on `u50-board-host.local`: **207 PASS, 0 FAIL**, 24 BLOCKED |
| `u50-g5-oncard-all6/20261227T073500Z-vlen512-full/` | **real Alveo U50 on-card run** (`VLEN=512`, BL & CF) on `u50-board-host.local`: **105 PASS, 0 FAIL**, 12 BLOCKED |
| `u50-g5-oncard-all6/20261227T101800Z-u50-linux-all6/` | **real Alveo U50 live RV64 Linux 6.2 boot & `/dev/cacheflex` suite** across all 6 bitstreams (9 boot configs: `linux_bl`, `linux_cf_disabled`, `linux_cf_enabled`): **9/9 PASS** |
| `u50-g5-oncard-all6/INDEX.json`, `link_cattrip.json`, `b03.json` | 6-bitstream deployment bundle index, pin `J18` (`HBM_CATTRIP_LS`) audit (6/6 PASS), and signed `U50-B03` attestation |
| `u50-linux-rvv/rtl_sim/<run>` | the LINUX_RVV guest and its vector save and restore code on the RTL: no on-card result ([README](u50-linux-rvv/README.md)) |
| `2026-12-30/20261230T015500Z-u50-bundle-r13/INDEX.json` | index of the deployment bundle `u50-linux-20261229-r13`: the six `.xclbin` files of the on-card runs, the LINUX_RVV guest, the bare-metal images, the board programs; SHA-256 per file; superseded: its `.xclbin` files have `OCELOT-RESERVED-OPV` |
| `2026-12-30/20261230T015500Z-u50-board-r14/u50-board/<test>` | the on-card tests of that bundle: BLOCKED |
| `2026-12-29/20261229T165900Z-u50-bundle-r12/`, `2026-12-29/20261229T165900Z-u50-board-r13/` | the same for the bundle `u50-linux-20261229-r12`; superseded: same `.xclbin` files, kernel, firmware and driver; its `cf_handoff_test` did not verify SPM activation during LNX-T13, and its host runtime/CLI did not have the stalled-heartbeat hang detector or host boot-mode checks |
| `2026-12-29/20261229T163300Z-u50-bundle-r11/`, `2026-12-29/20261229T163300Z-u50-board-r12/` | the same for the bundle `u50-linux-20261229-r11`; superseded: same `.xclbin` files, kernel, firmware, driver and programs; its module for LNX-T13 did not ask whether the core has Zicbom (decision log R16) |
| `2026-12-29/20261229T152000Z-u50-bundle-r10/`, `2026-12-29/20261229T152000Z-u50-board-r11/` | the same for the bundle `u50-linux-20261229-r10`; superseded: same `.xclbin` files, kernel, firmware and driver; its guest has no module and program for LNX-T13, its `u50-run` no `--handoff`, and its receipts do not say for every test how the erratum of reserved OP-V words can show |
| `2026-12-29/20261229T110200Z-u50-bundle-r9/`, `2026-12-29/20261229T110200Z-u50-board-r10/` | the same for the bundle `u50-linux-20261229-r9`; superseded: same guest and `.xclbin` files; its test plan and README did not say yet that user programs with RVV can stop this guest, and its bare-metal images carry an older commit |
| `2026-12-28/20261229T002100Z-u50-bundle-r8/`, `2026-12-29/20261229T002100Z-u50-board-r9/` | the same for the bundle `u50-linux-20261228-r8`; superseded: same kernel, firmware and driver, but its test plan is older than the owner's answers in `contracts/decision_log.md` R14, and its guest runs W1 to W5 at reduced sizes |
| `2026-12-28/20261228T163000Z-u50-bundle-r7/`, `2026-12-28/20261228T163000Z-u50-board-r8/` | the same for the bundle `u50-linux-20261228-r7`; superseded: its guest kernel still has the stall in `cf_vsave`/`cf_vrestore` ([README](u50-linux-rvv/README.md)), do not run it on a card |

## On-card runs of the r7 kernels (2026-12-30, bundle `u50-linux-20261230-r14`)

`fpga/u50/scripts/archive_r7_oncard.py` makes the preflight and board receipts and `SUMMARY.json` from the two archived sessions.  A row of
the matrix is PASS only when the test passed on every profile it applies to.

| Test | VLEN 128, 256 (BL, CF) | VLEN 512 (BL, CF) | Receipt |
|---|---|---|---|
| U50-B01..B08 | PASS, once per session, on BL 128 | - | PASS |
| U50-V09b | 4/4 PASS | does not apply | PASS |
| U50-S01 (CF only) | 2/2 PASS | 1/1 PASS | BLOCKED: no `.xclbin` of VLEN 1024 and 2048 |
| U50-LNX-01, 02, 03, LNX-T13, T14 | 4/4 PASS | 2/2 PASS | BLOCKED: the same |
| U50-LNX-04 | 4/4 PASS, in session `vlen128-256` only | not run | BLOCKED: VLEN 512 not run, and the same |
| U50-LNX-05 | 4/4 PASS | BL PASS, CF **FAIL** | FAIL |

* **U50-LNX-05 on CF 512 stays FAIL, as the session recorded it.**  The session found a check `gemm_16x80x64/RVV_BL/cold65` without a verdict.
  That is a damaged line of the console ring buffer (`cold65 pack_cycles=...`, line 205 of
  `U50CacheFlexVLEN512/U50-LNX-05/01/console.txt`), not a wrong result: the next line is the whole check, `cold PASS`, and the
  program ends with `@@CF RESULT U50-LNX-04/bl PASS checks=10 failed=0`.  The host tools of this bundle are older than the console
  fix of TASK-82.  No run on the card has shown yet that this fix prevents the damage, so the test has to run again.
* VLEN 1024 and 2048 have no `.xclbin`: in `20261224T132052Z-u50-soc-r5` they needed 841,158 (BL) and 850,604 (CF) LUTs of the 704,000 of the
  base_5 region, and 1,820,007 and 1,827,354 LUTs of the 871,680 of the device.  `u50-soc-r7` did not build them again.
* U50-B06: `u50-load` of this bundle does not read power and temperature.  The receipt has those of U50-B04 of the same session, three
  seconds earlier, and says so in `config.board.telemetry_source`.

## Kernels linked into the platform (Vitis 2025.1, `xcu50-fsvh2104-2-e`, stated clock 50 MHz)

| Profile | WNS / WHS ns, whole design | WNS ns, kernel | kernel LUT (SLR0 / SLR1) | FF | BRAM | DSP | `ap_clk` MHz | BUILD-07b | SHA-256 of the `.xclbin` |
|---|---|---|---|---|---|---|---|---|---|
| BL 128 | +0.028 / +0.009 | +1.632 | 240,272 (114,420 / 125,852) | 93,293 | 133 | 171 | 50 | PASS | `60a0415f4c0a4dcd` |
| CF 128 | +0.055 / +0.009 | +1.741 | 249,826 (144,315 / 105,511) | 97,814 | 139 | 171 | 50 | PASS | `437bc721512bf397` |
| BL 256 | +0.049 / +0.009 | +0.094 | 325,366 (125,512 / 199,854) | 107,195 | 133 | 277 | 50 | PASS | `b637f526aa5b3421` |
| CF 256 | +0.055 / +0.009 | +1.319 | 334,373 (185,020 / 149,353) | 111,595 | 139 | 277 | 50 | PASS | `189765a9e662707a` |
| BL 512 | +0.018 / +0.009 | +0.326 | 490,330 (222,692 / 267,638) | 134,603 | 133 | 489 | 50 | PASS | `e8121a98b7665432` |
| CF 512 | +0.017 / +0.009 | +0.418 | 501,271 (233,979 / 267,292) | 140,302 | 139 | 489 | 50 | PASS | `c1dab0b0cd1e54cf` |

* From the receipts of `20261230T060000Z-u50-soc-r7`; the sign-off reports are beside them.
* **These links overlapped; they were not run one after another.**  Start of `v++` and end of the sign-off on 2026-12-30, UTC:

  | Link | Start | End |
  |---|---|---|
  | BL 128 | 03:07:42 | 05:31:51 |
  | CF 128 | 04:08:41 | 06:06:12 |
  | BL 256 | 04:08:58 | 06:34:32 |
  | CF 256 | 05:37:06 | 07:52:12 |
  | BL 512 | 06:11:56 | 09:24:55 |
  | CF 512 | 06:40:36 | 09:52:53 |

  The starts ascend, BL before CF, but every wider link started before the narrower one of its variant had ended.  `SPEC.md` section 4
  says to advance only after the preceding width has passed the same stage; whether these links satisfy it is an open spec question.
  All but BL 128 also started before BUILD-06 and BUILD-07a of the same profile.  In BUILD-06 and BUILD-07a every width of a variant
  ended before its next one started; CF 512 overlapped BL 512.  `build_order.json` of that run has all times.
  Its [SUMMARY.md](2026-12-30/20261230T060000Z-u50-soc-r7/SUMMARY.md) discloses what else its receipts leave out.
* The links of the run before it, `20261225T180000Z-u50-soc-r6`, landed as PASS (`manifest_as_landed.json`) and are BLOCKED since
  2026-12-28: the `.xo` and `.xclbin` files were only in the work tree that linked them, which was removed, and VERIFICATION_SPEC
  section 6 rejects a PASS with a missing artifact.  `config.withdrawn` names the lost files.  A later link of the same kernels, with
  other digests, is kept in `/workspace/cacheflex_u50_artifacts/u50_link_r6/`; it has no BUILD-07b receipt.  Those files ran on the
  card on 2026-12-27.
* Whole design means the routed design with the platform.  Its worst paths are the platform's own; the kernel's is in the next column.
  The clocks listed in every `.xclbin` are `hbm_aclk` 450, `KERNEL_CLK` 500 and `DATA_CLK` 50 MHz; `DATA_CLK` is the kernel's `ap_clk`.
* `report_cdc` of the kernel has no finding.  `report_cdc` of the whole design is archived beside it; what it finds inside the
  platform's IP is counted in the receipt, not judged.
* VLEN 1024 and 2048 have no `.xclbin`: they need more LUTs than the platform's dynamic region has.  They were not built again; their
  receipts are BLOCKED and cite the run that found this.

## Not in git

`.xo` and `.xclbin` files are too large for git.  Each receipt names them with their SHA-256.  They are in `/workspace/cacheflex_u50_artifacts/` on
the build host, outside every work tree:

* `u50-linux-20261230-r14/`: the deployment bundle whose index is `fpga/u50/bundle/INDEX.json`; `make_bundle.py check --all <dir>`
  compares every file with the index.  `u50-linux-20261230-r14-vlen128/` and `-vlen128-256/` are subsets with the same files, made
  while the wider links were still running.
* `u50_link_opv_r7/`: its six `.xclbin` files with link summary, reports and routed checkpoint (`links/<profile>/`), and `STATUS.md`, the
  log of these links; `kernels_opv_r7/<profile>/` (VLEN 128 and 256) and `t37_opv_r7/kernels/<profile>/` (VLEN 512): their `.xo` and
  `link.cfg`.  The receipts of `20261230T060000Z-u50-soc-r7` name files in all three directories; when one is deleted, its BUILD-07b is
  no PASS any more.
* `staged_opv_r7/`: the RTL exports of these kernels; `guest_images_opv_r7/`: the bare-metal images of the bundle.
* `u50-linux-20261229-r13/`: the bundle before it, made at commit `4424e18`.
* `linux-rvv-guest-20261229-r13/`: the LINUX_RVV guest of that bundle as `linux/rvv/build_rvv_guest.py` made it, with its
  `manifest.json`.
* `u50-linux-20261229-r9/`, `-r10/`, `-r11/`, `-r12/`, `linux-rvv-guest-20261229/`, `linux-rvv-guest-20261229-r11/`,
  `linux-rvv-guest-20261229-r12/`: the four bundles before it and their guests.
* `u50-linux-20261228-r8/`, `linux-rvv-guest-20261228/`: the bundle before those and its guest, which the long RTL boots run
  ([README](u50-linux-rvv/README.md)).
* `kernels/<profile>/` and `u50_link_r6/`: the `.xo` and `.xclbin` files of the on-card runs of 2026-12-27.

The `.xo` and `.xclbin` files of `20261225T180000Z-u50-soc-r6` are the exception: they are lost (see above).

The on-card receipts of `u50-g5-oncard-128-256/` and `u50-g5-oncard-all6/` name their files by the paths of the board host.
[u50-g5-oncard-artifacts.json](u50-g5-oncard-artifacts.json) gives, for every SHA-256 in them, the file in this tree or below that
directory which has it (`fpga/u50/scripts/locate_oncard_artifacts.py` writes it, and fails if one is missing).
[u50-r7-oncard-artifacts.json](u50-r7-oncard-artifacts.json) does the same for `u50-r7-oncard/`.

The `receipt.json` files of the two `u50-g5-oncard-*` directories are the raw output of `u50-run`, one for each run.  They are not gate receipts:

* `validate_receipt` rejects every one that says PASS, because of the board host's paths and because `config.spm_ways` is missing.
* "PASS" in the tables below is the verdict of `board_session.py` on a test, or, for the nine Linux boots, a reading of the console.
  The receipts of those nine boots say BLOCKED: `u50-run` had no host oracle for them.
* 81 raw receipts say FAIL.  All are of tests that provoke it (HOST-T02, T05, T08, T09, T10, U50-C04, U50-P06, U50-S14), which passed.
* The readiness matrix counts none of these runs.  Its board rows are from the sessions of the present bundle, `u50-r7-oncard/`.

## On-card Alveo U50 results (2026-12-27, `u50-board-host.local`)

All 6 routable profiles (`VLEN=128, 256, 512`, BL & CF, 50 MHz `DATA_CLK`) were linked from the pinned RTL (`solace/integration` `a8f2a01`, Chipyard `b3186e4a`, Boom-Ocelot `feb6947c`), audited for pin `J18` (`HBM_CATTRIP_LS`, 6/6 PASS in `u50-g5-oncard-all6/link_cattrip.json`), attested via `U50-B03` (`u50-g5-oncard-all6/b03.json`), and executed on physical Xilinx Alveo U50 silicon (`A-U50-P00G-PQ-G`, serial `XFL000000000`, PCIe user `0000:01:00.1`, mgmt `0000:01:00.0`, shell `xilinx_u50_gen3x16_xdma_base_5`, XRT `2.17.319`, Ubuntu `22.04.5 LTS` kernel `6.8.0-149-generic`).

* **Overall on-card verdict:** **312 PASS, 0 FAIL, 36 BLOCKED** (`2,574` checksum-verified result files collected from `u50-board-host.local`). The 6 `BLOCKED` entries per profile are `U50-LNX-01..05` (awaiting `TASK-19` guest Linux images) and optional `U50-W06`.
* **Live card telemetry (920 samples across all runs):** board power **16.59–17.66 W** (limit `75 W`), FPGA **65–70 °C**, HBM **60–65 °C**, throttling `false`.

| Profile | Session | `.xclbin` SHA-256 (prefix) | PASS | FAIL | BLOCKED |
|---|---|---|---:|---:|---:|
| `OcelotReference128` | `u50-g5-oncard-128-256/20261227T015500Z-vlen128-256-full` | `11fc9d18b37071b7` | 53 | 0 | 6 |
| `U50CacheFlexVLEN128` | `u50-g5-oncard-128-256/20261227T015500Z-vlen128-256-full` | `339ac81280a43fbb` | 56 | 0 | 6 |
| `OcelotReference256` | `u50-g5-oncard-128-256/20261227T015500Z-vlen128-256-full` | `4d6e738350e6f899` | 42 | 0 | 6 |
| `U50CacheFlexVLEN256` | `u50-g5-oncard-128-256/20261227T015500Z-vlen128-256-full` | `2445d5b7a81619df` | 56 | 0 | 6 |
| `U50CacheBaselineVLEN512` | `u50-g5-oncard-all6/20261227T073500Z-vlen512-full` | `0d71ec84f0febd48` | 51 | 0 | 6 |
| `U50CacheFlexVLEN512` | `u50-g5-oncard-all6/20261227T073500Z-vlen512-full` | `d9727fb363dc39ad` | 54 | 0 | 6 |

### Measured on-card ROI cycles (50 MHz, BL vs CF, 0 bitwise mismatches)

| Workload | Shape | VLEN=128 BL → CF (Speedup) | VLEN=256 BL → CF (Speedup) | VLEN=512 BL → CF (Speedup) |
|---|---|---|---|---|
| `GEMM W1` | `128×11008×4096` | 13,715.8M → 13,933.1M (0.984×) | 7,205.4M → 7,129.4M (1.011×) | 4,226.2M → 3,637.5M (**1.162×**) |
| `GEMM W2` | `256×4096×4096` | 10,096.0M → 10,235.7M (0.986×) | 5,271.4M → 5,207.1M (1.012×) | 3,062.8M → 2,668.4M (**1.148×**) |
| `GEMM W3` | `256×2048×2048` | 2,522.1M → 2,558.5M (0.986×) | 1,317.5M → 1,302.2M (1.012×) | 766.1M → 667.5M (**1.148×**) |
| `GEMM W4` | `512×768×768` | 700.6M → 709.0M (0.988×) | 366.3M → 361.1M (1.014×) | 213.6M → 186.4M (**1.146×**) |
| `GEMM W5` | `2048×2048×2048` | 19,821.7M → 20,095.1M (0.986×) | 10,350.9M → 10,240.5M (1.011×) | 6,010.9M → 5,303.9M (**1.133×**) |
| `GEMM W6` | `2048×2048×64` | 622.2M → 654.4M (0.951×) | 323.9M → 329.8M (0.982×) | 173.8M → 166.8M (**1.042×**) |
| `GEMM W7` | `784×1024×256` | 470.6M → 478.1M (0.984×) | 244.2M → 242.1M (1.009×) | 140.2M → 123.6M (**1.134×**) |
| `A2048` Unfused | `T=2048, H=1, d=64` | 1,396.2M → 1,436.7M (0.972×) | 755.6M → 756.7M (0.999×) | 445.6M → 413.3M (**1.078×**) |
| `A2048` FlashAttn | `T=2048, H=1, d=64` | 1,420.7M → 1,445.9M (0.983×) | 782.5M → 786.5M (0.995×) | 476.0M → 466.7M (**1.020×**) |
| `A4096` Unfused | `T=4096, H=1, d=64` | 5,626.3M → 5,786.0M (0.972×) | 3,056.6M → 3,061.7M (0.998×) | 1,817.2M → 1,692.7M (**1.074×**) |
| `A4096` FlashAttn | `T=4096, H=1, d=64` | 5,701.4M → 5,751.1M (0.991×) | 3,147.1M → 3,153.5M (0.998×) | 1,922.0M → 1,901.2M (**1.011×**) |
| `A256H2` Unfused | `T=256, H=2, d=128` | 83.3M → 85.1M (0.979×) | 44.8M → 44.5M (1.005×) | 26.4M → 24.0M (**1.100×**) |
| `A256H2` FlashAttn | `T=256, H=2, d=128` | 85.0M → 87.9M (0.967×) | 46.1M → 46.6M (0.990×) | 27.3M → 26.1M (**1.047×**) |

### Live RV64 Linux 6.2 boot & `/dev/cacheflex` on physical Alveo U50 (`u50-g5-oncard-all6/20261227T101800Z-u50-linux-all6`)

Using the exact same 6 signed-off `.xclbin` bitstreams (no FPGA rebuild) plus the software-only OpenSBI MEM-MAP-1 mailbox console/reset backend (`fpga/u50/linux/0001-u50-mailbox-console-reset.patch`, `0002-u50-fw-jump-fdt-addr.patch`) and `TASK-19`'s `bundle_90034efb2d39` Linux 6.2.0-cacheflex `Image` + `initramfs.cpio` + `cacheflex.ko`:

* **All 9/9 boot configurations passed** (`kernel_banner_seen=true`, `pid1_seen=true`, `panic_seen=false`, clean `poweroff -f` with `exit_code=0`, `@@CF DONE` / `@@CF POWEROFF`, **~3.15–3.20 s** wall time per full boot + test suite at 50 MHz, **16.7–17.0 W**, FPGA **64 °C**).
* On all 3 `linux_bl` and 3 `linux_cf_disabled` boots: `cf_hello` (static & dynamic), `cf_lnx_sys` (25/25: timers, signals, VM, fork/exec, preemption), `cf_rvv_probe`, `cf_gemm`, `cf_attention`, `cf_l2bench`, and `cf_uapi_test` (32/32 fail-closed + 30/30 `DIAG_SWMODEL`) all passed with `STATUS.SPM_ENABLED=false` and `spm_ops=0`.
* On all 3 `linux_cf_enabled` boots (`VLEN=128, 256, 512` CF): OpenSBI delegated `spm_fault` (cause 24) to S-mode (`medeleg[24]=1`), Linux probed real CacheFlex hardware (`hw=present`, `hw_vlenb=16/32/64`), `/dev/cacheflex` loaded `backend=hw` and executed **425 real hardware SPM ops**, **385 bridge transfers**, **17–18 SPM context switches**, and **1 preserve-spill** with `STATUS.SPM_ENABLED=true`, while verifying user-mode SPM instructions (3/3) and CSRs 0x5c0..0x5c4 (10/10) raise `SIGILL`.

| Profile | Boot Mode | Verdict | Cycles (50 MHz) | Wall | `hw_vlenb` | `STATUS.SPM_ENABLED` | HW `spm_ops` | SPM `ctx_save` | Power / Temp |
|---|---|---|---:|---:|---:|---|---:|---:|---|
| `OcelotReference128` | `linux_bl` | **PASS** | 159,129,769 | 3.18 s | 16 | `false` | 0 | 0 | 16.7 W / 64 °C |
| `U50CacheFlexVLEN128` | `linux_cf_disabled` | **PASS** | 159,512,950 | 3.20 s | 16 | `false` | 0 | 0 | 16.7 W / 64 °C |
| `U50CacheFlexVLEN128` | `linux_cf_enabled` | **PASS** | 157,413,274 | 3.15 s | 16 | `true` | 425 | 17 | 16.7 W / 64 °C |
| `OcelotReference256` | `linux_bl` | **PASS** | 159,025,913 | 3.18 s | 32 | `false` | 0 | 0 | 16.8 W / 64 °C |
| `U50CacheFlexVLEN256` | `linux_cf_disabled` | **PASS** | 159,514,179 | 3.20 s | 32 | `false` | 0 | 0 | 16.8 W / 64 °C |
| `U50CacheFlexVLEN256` | `linux_cf_enabled` | **PASS** | 157,373,879 | 3.15 s | 32 | `true` | 425 | 17 | 16.8 W / 64 °C |
| `U50CacheBaselineVLEN512` | `linux_bl` | **PASS** | 159,026,119 | 3.18 s | 64 | `false` | 0 | 0 | 17.0 W / 64 °C |
| `U50CacheFlexVLEN512` | `linux_cf_disabled` | **PASS** | 159,455,427 | 3.19 s | 64 | `false` | 0 | 0 | 17.0 W / 64 °C |
| `U50CacheFlexVLEN512` | `linux_cf_enabled` | **PASS** | 157,283,748 | 3.15 s | 64 | `true` | 425 | 18 | 17.0 W / 64 °C |

## On the card (pre-run workflow reference)

The earlier `2026-12-26/*-u50-board-r*` directories record the pre-board BLOCKED receipts generated before a card host was attached.  To repeat an on-card run from a bundle:

```sh
python3 fpga/u50/scripts/board_remote.py push    --bundle /workspace/cacheflex_u50_artifacts/u50-linux-20261230-r14 --execute --authorized-by "<who, when>"
python3 fpga/u50/scripts/board_remote.py build   --bundle /workspace/cacheflex_u50_artifacts/u50-linux-20261230-r14 --execute --authorized-by "<who, when>"
# on the board host, in cacheflex_u50_runs/u50-linux-20261230-r14: write the form of U50-B03, which a person then fills in
python3 board_session.py attest --out b03.json
# again on the build host
python3 fpga/u50/scripts/board_remote.py run     --bundle /workspace/cacheflex_u50_artifacts/u50-linux-20261230-r14 --session g5-1 --execute --authorized-by "<who, when>" \
    --device 0000:01:00.1 --mgmt 0000:01:00.0 -- --attest U50-B03=b03.json
python3 fpga/u50/scripts/board_remote.py collect --bundle /workspace/cacheflex_u50_artifacts/u50-linux-20261230-r14 --session g5-1 --execute --authorized-by "<who, when>"
```

Without `--execute` each line only prints its commands.  `run` loads only `.xclbin` files whose SHA-256 is in the audit record and in
the filled-in form ([fpga/u50/board/README.md](../../fpga/u50/board/README.md)), and stops at 75 W, at a temperature limit and when
telemetry is lost.  Guest Linux with the CacheFlex driver (U50-LNX-03) waits for
U50-LNX-01, U50-LNX-02 and U50-S01, guest Linux with RVV (U50-LNX-04 and -05) for a PASS of U50-V09b on BL and on CF at every width up to its own.  `collect` writes to
`results/phase4/<bundle id>/<session>/`.

### Guest Linux with RVV: bundle `u50-linux-20261230-r14`

The same steps with this bundle.  `board_session.py` loads nothing without a form of U50-B03 that covers the `.xclbin` files.  The form of
2026-12-30 (`OcelotReference128/U50-B03/attestation.json` of the second session in `u50-r7-oncard/`) covers these six, on that card; for
another card or other files a person fills in a new one (`board_session.py attest`).  On the board host, in the unpacked bundle:

```sh
python3 board_session.py check
python3 board_session.py build
python3 board_session.py run --device 0000:01:00.1 --mgmt 0000:01:00.0 --out linux-1 --vlens 128,256,512 --attest U50-B03=b03.json \
    --tests U50-B01,U50-B02,U50-B03,U50-B04,U50-B05,U50-B06,U50-B07,U50-B08,U50-S01,U50-V09b,U50-LNX-01,U50-LNX-02,U50-LNX-03,U50-LNX-04,U50-LNX-05,LNX-T14
```

The bundle files are not in git.  They are made again from the images of `sw` and `experiments/u50_rvv` (`ENV=u50_board`), the guest of
`linux/rvv/build_rvv_guest.py` and the six `.xclbin` files:

```sh
python3 fpga/u50/scripts/make_bundle.py make --bundle-id <id> --images <dir> --linux <guest bundle> --xclbin <dir> \
    --staged <staged RTL exports> --cattrip results/phase4/2026-12-30/20261230T060000Z-u50-soc-r7/link_cattrip.json \
    --index <INDEX.json> --out <dir>
```
