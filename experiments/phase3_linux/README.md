# Phase 3 — G5L-RTL: normal-L2 RV64 Linux on the Phase-1 Ocelot BL RTL

Boots the guest Linux bundle (`linux/`, built by `linux/scripts/bundle.py`) on the unmodified
Phase-1 Verilator simulators (`experiments/phase1_bl_qual`, one per VLEN) and turns each boot
into result_schema 1.0.0 receipts under `results/phase3/vlen_<N>/`.

```
source linux/env.sh
python3 linux/scripts/bundle.py all                 # OpenSBI + Image + DTB + initramfs + driver -> $P3_OUT/bundle
python3 experiments/phase3_linux/scripts/qualify.py --vlen 128   # then 256, 512, 1024, 2048 (SYS-22)
```

`qualify.py --vlen N` refuses to start unless VLEN N-1's G5L-RTL cells are PASS. It records that
check in `sequence.json`, takes an immutable snapshot of the bundle, and then runs the steps below:

| step | script | output |
|---|---|---|
| boot | `run_boot.py` | `console.log` (HTIF console), `console.tsv` (line arrival times), `harness.log`, `run.json`, `log_buf.bin` + `printk_infos.bin` (kernel ring buffer dumped at exit) |
| parse | `parse_boot_log.py` | `boot_evidence.json` (OpenSBI/kernel facts, `@@CF` markers) |
| oracle | `oracle_check.py` | `oracle.json`: GEMM bit-exact vs `fp16(gemm_ref_fp32)`, FP64 policy for GEMM and attention |
| kernel log | `kmsg.py` | `kernel_log.txt` (complete printk ring buffer) |
| receipts | `make_receipts.py` | `receipts/*.json`, `qualification.json` (+ `.details.json`), `coverage/`, `run/` |
| aggregates | `summarize.py` | `linux_qualification_summary.json`, `readiness_matrix.json` (+ `.details.json` with the Linux readiness keys) |

The guest's work comes from `linux/rootfs/init` and `linux/rootfs/cf-run-tests`, which run one pass
of the `sw/linux` programs and then power off. The cells are:

- **Evaluated from the boot:**
  - `LNX-T01` firmware → OpenSBI → Linux entry;
  - `LNX-T02` PID 1 with static and dynamic user ELFs;
  - `LNX-T03` timers, traps, VM, syscalls, fork/exec, signals and preemption;
  - `LNX-T04` cells: scalar FP16 GEMM 16×16×64, W1–W7 at 1/64 scale, attention unfused and fused, L2 latency plus memcpy;
  - `LNX-T15` the CacheFlex-capable kernel on normal L2 performs zero SPM operations;
  - `LNX-T16` driver/UAPI discovery, fail-closed behaviour and ABI mismatch.
- **BLOCKED:**
  - `LNX-T10` is labelled `LINUX_SCALAR_ONLY`, because the Phase-1 RTL fails the `vstart != 0` restart probes;
  - `LNX-T05..T09` and `T11..T12` need the CacheFlex RTL;
  - `LNX-T13..T14` are U50 on-card tests.

A cell is PASS only when its evidence is present in the log and every check holds. Missing evidence makes it FAIL.
Every run cell also requires a clean simulator run: the harness `RESULT verdict=PASS exit_code=0` and `rtl_errors=0`, with no Verilator `%Error` in the console stream.
`run/assertions.log` lists every assertion message. The kernel carries two RTL erratum workarounds, `ocelot_sfence_addr` and `ocelot_sc_fail_count` (see `linux/README.md` and `results/phase3/diagnostics/`). Both work around Phase-1 RTL assertions that fire on correct guest behaviour. LNX-T01 checks that the kernel reports exactly the errata the bundle enables.
`tests/linux/test_receipt_pipeline.py` checks this on synthetic logs.

`make rtl-linux-N` (`scripts/run_rtl.sh linux N`) remains the CacheFlex-profile flow (G5C-RTL).
It still writes a BLOCKED receipt: the Phase-2 CacheFlex RTL has landed, but its G3 gate is open and the G5C flow script `scripts/flows/rtl_linux.sh` does not exist yet. That script and the G5C-RTL runs belong to `Phase3-Linux-CF-RTL` (`SPEC.md` §6, `SYS-19`).

## Status and cost

**The published receipts cover bundle `15ca3f7341c1`, not the current driver.** `ISA_ABI_SPEC.md` §5 fixed the order of the `/dev/cacheflex` error checks (`ABI-LNX-04`) after these runs. `linux/driver` and `cf_uapi_test` now follow it, so a bundle built today has another driver and another `cf-tools`, the one ELF that holds all the guest programs, including the T02 to T04 ones. Its kernel `Image`, BusyBox and OpenSBI code are the same, and so are the workload results on Spike. The new bundle passes the new checks on Spike (`results/phase3/diagnostics/abi_lnx_04`), but no RTL simulation has run it. New `LNX-T16` receipts require those checks, so regenerating the receipts of the old runs with today's `make_receipts.py` gives FAIL for that cell.

| VLEN | run | result |
|---|---|---|
| 128 | `g5l_vlen128_d`, bundle `15ca3f7341c1` | **PASS**: every G5L-RTL cell; harness PASS, `rtl_errors=0`. PID 1 at 0.27 s guest after 4.5 h, poweroff at 1.14 s; 139.7 Mcycles in 12.8 h at 3.0 kHz |
| 256 | `g5l_vlen256_a`, same bundle | **PASS**: every G5L-RTL cell; harness PASS, `rtl_errors=0`. Poweroff at 1.14 s guest; 139.7 Mcycles in 14.9 h at 2.6 kHz. GEMM, attention and memcpy outputs are identical to VLEN 128's |
| 512 | `g5l_vlen512_b`, same bundle | **PASS**: every G5L-RTL cell; harness PASS, `rtl_errors=0`. 139.5 Mcycles in 19.3 h at 2.0 kHz. GEMM, attention and memcpy outputs are identical to VLEN 128's |
| 1024 | `g5l_vlen1024_b`, same bundle | **PASS**: every G5L-RTL cell; harness PASS, `rtl_errors=0`. 139.5 Mcycles in 29.2 h at 1.3 kHz. GEMM, attention and memcpy outputs are identical to VLEN 128's |
| 2048 | `g5l_vlen2048_b`, same bundle | **PASS**: every G5L-RTL cell; harness PASS, `rtl_errors=0`. 139.7 Mcycles in 61.0 h at 0.64 kHz. GEMM, attention and memcpy outputs are identical to VLEN 128's |

In total, 80 cells PASS (16 per width) and 50 are BLOCKED (10 per width). 512, 1024 and 2048 ran in parallel from 2026-12-23 05:49Z.

A first attempt at 512, 1024 and 2048 (`g5l_vlen<N>_a`, 2026-12-23 04:33Z) was killed from outside at about 05:43Z when the coordination system restarted. It has no RTL message and no verdict.

All five Phase-1 configurations generate a byte-identical hardware DTS, so one bundle serves every width. `bundle_manifest.json` records the Chipyard commit, so a bundle rebuilt after an RTL-only Chipyard change gets another manifest hash than `15ca3f7341c1`. Compare the artifact hashes in the manifest instead. A clean build of the qualified sources (commit `b9adf25`) gives the same `dram_image`, the image the simulators load, bit for bit (`results/phase3/diagnostics/bundle_reproduction`). Only `opensbi_fw_payload` differs, by the build path in its debug information.

The guest toolchain is pinned in `linux/toolchain.lock.json`. `bundle.py` refuses any other, and new receipts list its conda packages (`tools.guest_toolchain_packages`). The published receipts are older than those pins and stay as they are; `results/phase3/toolchain_provenance.json` records the packages for them.

These results are for the Phase-1 BL RTL, Ocelot `419cb949`. The vector `vstart` fix that landed on 2026-12-25 (Ocelot `feb6947c`) is not in these simulators, and no G5L-RTL boot has run on it. `SPEC.md` §4 lets the receipts stand: they are bound to the simulator that ran, and a BL change that acts only while a vector memory operation is in flight needs no rerun. This guest executes none (`rv64imafdc` user code, user vector use traps with SIGILL, `rvv=off` in the kernel). That the fix is inert here is from reading the diff (decision R13), not from a run. Each receipt takes its Chipyard and Ocelot revisions from the `results/phase1/vlen_N/build_receipt.json` that names the simulator's sha256 (from git history if that file has since been replaced), not from the checked-out tree. `make_receipts.py` refuses a simulator that no such receipt names.

Do not quote the `l2bench` times as L2 latency. The cell checks correctness (checksums), and each working set is timed once over 512 accesses. One interruption of about 120 us (12,500 cycles), most likely a kernel timer tick, lands in some samples: in the 1 MiB loop at VLEN 256 and 512 (58 cycles per access instead of 34 to 35), and at 256 KiB between the clock and cycle-counter reads at 128 and 2048 (287 and 290 us instead of 167 to 168, with cycles per access unchanged). Samples without it agree across the widths: 13 to 14 cycles per access at 16 KiB, 30 at 256 KiB and 34 to 35 at 1 MiB.

The wall time grows with VLEN because the simulator gets slower, not because the guest does more: 12.8 h at 128, 14.9 h at 256, 19.3 h at 512, 29.2 h at 1024 and 61.0 h at 2048. A killed run cannot resume and starts again from the beginning. Widths normally run one after another. To continue the sequence and publish each width:
```
for v in 256 512 1024 2048; do python3 experiments/phase3_linux/scripts/qualify.py --vlen $v || break; done
```
Then commit `results/phase3/`.

The human owner approved a parallel rule on 2026-12-22 (`SYS-22`, decision `DEC-SYS22-G5L-PARALLEL-2026-12-22`, spec edit `Spec-SYS22-G5L-Parallel`): once 128 and then 256 pass all 16 G5L-RTL cells, the research widths 512, 1024 and 2048 may run concurrently. `qualify.py` honours this only when the `SPEC.md` passed with `--spec` (default: `specs_cacheflex/SPEC.md`) carries the rule in section 4. A width counts as passed only when its width status and each of the 16 cells (`G5L_RTL_CELLS`: T01, T02, T03, the 11 T04 cells, T15, T16) are PASS. Every width must also run the unmodified Phase-1 simulator, whose sha256 must equal `results/phase1/vlen_N/build_receipt.json`. `sequence.json` records the rule, the decision, the section-4 hash, the 128/256 cell states and the simulator provenance. Concurrent runs:
```
for v in 512 1024 2048; do python3 experiments/phase3_linux/scripts/qualify.py --vlen $v --no-summarize & done; wait
python3 experiments/phase3_linux/scripts/summarize.py      # once; it also takes an exclusive lock on results/phase3
```
Concurrent runs of one bundle share its snapshot safely.

Before an RTL run, check the bundle on Spike, where a boot takes under a minute: `scripts/spike_boot.py` (earlier results: `results/phase3/diagnostics/spike_precheck`). What Spike reproduces:
- the MAILBOX reserved-memory failure;
- the L1D failed-SC count, through `sc_fail_replay.py` on a Spike commit log;
- the receipt-pipeline bugs.

Spike cannot show RTL assertions such as the NBDTLB `sfence.vma` check.
