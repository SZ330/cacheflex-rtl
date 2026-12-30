# Run 20261230T060000Z-u50-soc-r7: what its receipts do not say

The six U50 profiles of VLEN 128, 256 and 512, built from Ocelot `abf2db00`.  All 18 receipts (BUILD-06, BUILD-07a and BUILD-07b of
each profile) are PASS.  They stay as they were written; this page adds what a reader needs to judge them.  Times are UTC on
2026-12-30.  All starts, ends and overlaps are in [build_order.json](build_order.json).

Nothing here says that the order of these builds complies with `SPEC.md` section 4.  As that section stands, the next width starts only
after the one before it has passed, and four BUILD-07b runs (BL 256, CF 256, BL 512, CF 512) did not wait for that.  An exception,
`DEC-SYS22-FPGA-BUILD-OVERLAP-2026-12-30`, was approved on 2026-12-30 but was not yet in the `SPEC.md` of this tree when this was
written.

## The order of the builds

* The six links (BUILD-07b) overlapped, up to three FPGA jobs at a time.
* CF overlapped BL of the same width in BUILD-07b at all three widths, and at 512 also in BUILD-06 and BUILD-07a.  CF always started
  later.
* All links but the one of BL 128 also ran before BUILD-06 and BUILD-07a of their own profile.
* The three receipts of a profile were committed together, after all three builds had passed: BL 128 at 06:12:58, CF 128 at 08:45:52,
  BL 256 at 09:46:30, CF 256 at 10:37:50, BL 512 at 12:10:40, CF 512 at 12:34:13.

## A stopped first attempt: BUILD-07a of CF 512

The receipt shows the second attempt and does not mention the first.

| Time | What |
|---|---|
| 10:26:53 - 10:57:51 | synthesis of CF 512 (kept) |
| 10:57:51 - 10:59:51 | first floorplan |
| 10:59:52 | first placement starts, before the one of BL 512 (11:13:07) |
| 11:29:04 | stopped by hand for that reason, during placement, and restarted from floorplan |
| 11:29:04 - 11:31:04 | second floorplan; BUILD-06 ends in the receipt |
| 11:31:04 - 12:33:43 | second placement, routing and reports: the BUILD-07a of the receipt |

* It was no failure: the placement had not finished and had given no result.
* **The interval of the BUILD-06 receipt of CF 512, 10:26:53 - 11:31:04, contains the stopped placement.**  It is not the time that the
  synthesis took.
* Log: `/workspace/cacheflex_u50_artifacts/t37_opv_r7/logs/U50CacheFlexVLEN512.place.stopped-0330.log` (local time in the name),
  SHA-256 `64b6dc53c23424a02f438d69cecd6f45025c913d9d61522d8b0f8479c0ee1889`.

## Three READY marks that were too early

`STATUS.md` in `/workspace/cacheflex_u50_artifacts/u50_link_opv_r7/` called three bundles READY while builds of their profiles were
still missing.  The marks looked only at the links and the audit of pin J18.  They were not valid at those times.

| Marked READY | Bundle | Had not passed at that time | All its builds PASS and committed |
|---|---|---|---|
| 06:09 | `u50-linux-20261230-r14-vlen128` | BUILD-06 and BUILD-07a of CF 128 | 08:45:52 |
| 07:56 | `u50-linux-20261230-r14-vlen128-256` | BUILD-06 and BUILD-07a of CF 128, BL 256 and CF 256 | 10:37:50 |
| 09:57 | `u50-linux-20261230-r14` | BUILD-07a of CF 256; BUILD-06 and BUILD-07a of BL 512 and CF 512 | 12:34:13 |

`STATUS.md` was corrected afterwards and marks no bundle READY now.  No file of these bundles has run on a card.

## The source commit of the BL 128 kernel is not recorded

The receipt of BUILD-07b of BL 128 does not say from which commit its kernel was packaged.  Another work item (TASK-35) packaged and
linked it from its own work tree.  `source_revisions.parent` is the commit at which the receipt was written, not that one.  What is known:

* `HEAD` of that work tree was `2e186b87` or a checkpoint on it; its next commit, `4e8facd`, is from 05:33:14, after the link had ended.
* The 14 shell and adapter sources in the kernel's `xo.json` have the SHA-256 of the same files at `7b2f950`, the base of this branch.
* The RTL export has the digest of the staged export: Ocelot `abf2db00c5a40e3665d24084922e62d2a2e57fd1`, Chipyard
  `80a7bec5dcdc7fa19e9a80b63852cf01565d5533`.

The other five kernels were packaged and linked from a `git archive` of `90e0c18`.

## No shared build directory: where the evidence is

| Fact | Evidence |
|---|---|
| each profile has its own working directory in every stage | receipts (`execution.cwd`) |
| each link has its own temp, log, report, IP cache and platform IP directory | receipts (`execution.argv`) |
| each link has its own `TMPDIR` and private `HOME` for Vivado | **not in the receipts**: `link_queue.py`, `run_u50_flow.py` (`vivado_env`), and the paths in the logs of the links |
| the IP caches of the five links of this branch began as copies of the r6 cache, which was only read | **not in the receipts**: `link_queue.py` (`seed_cache`).  **These five caches were deleted after sign-off**, so they cannot be looked at any more |
| the IP cache of BL 128 is no copy: its files are from the time of its own link | **not in the receipts**: the directory, which is still there |
| no link used a result of BUILD-06 or BUILD-07a: its input is the `.xo`, which has RTL and no netlist or checkpoint | the receipts name the `.xo`; **what is in it** comes from the file |
| the `.xo` of the five links of this branch is older than BUILD-06 of the same profile | **not in the receipts**: the logs of the queue and the times of the files |

* The output directory of the BL 128 link, `u50_link_opv_r7/`, is the parent of `links/`, where the other five were built.  None of them
  used the build, cache or IP directory of BL 128.
* The audit of pin J18 and `link_cattrip.json` are common to all profiles.  They run after a link has ended, one at a time under a lock.
