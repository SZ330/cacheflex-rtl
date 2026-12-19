# Phase 1: BL (SZ330 Ocelot) RVV qualification in Verilator

Generated 2026-12-19T09:32:51Z by `experiments/phase1_bl_qual/scripts/make_report.py` from the per-width receipts.

Sources: parent `cf5cd45bc537eaa47488754a65ae4b4b91be7ad1` (commit the runs used), Chipyard `0e7b02473accdf99ce06bf4e4b1036bcf86e6f78`, Ocelot (nested `generators/boom`) `419cb9491079f2362eb6d404791c2f588dc84243`. No Chipyard, BOOM or Ocelot source was modified.

## Verdicts

Each width has two verdicts:

- **Full RVV (CPU-02 / TT-03|TT-04)**, in `vlen_N/manifest.json`. It passes only if every core *and* ext check passes, so it stays **FAIL** while any ext gap is open. Ext gaps are fixed in Phase 2.
- **Core subset**, in `vlen_N/core_subset.json`. It passes only if 100% of the kernel-required core checks pass; ext failures are documented. It is classified `FUNCTIONAL_SUBSET` at 512–2048 and `DIAGNOSTIC_BRINGUP` at 128/256 (SYS-23).

Phase-1 G1 (SPEC.md section 7, BL readiness): ext-tier failures are baseline supplied-Ocelot RTL gaps, recorded FAIL with causal evidence per VERIFICATION_SPEC section 4 IT-007: directed trigger isolation (failing addresses, strides, vl/element indices, expected-vs-actual zero/stale/other classification), raw simulation logs, and the firing RTL assertion/watchdog site where there is one (LoadGen.sv:870, core.scala:1479). Exact RTL line localization of the non-asserting gaps (negative-stride vlse/vsse, LMUL=8 with vl > 256) is Phase-2 (G3) work. These gaps keep the full-RVV verdict FAIL but do not block Phase-1 G1, which needs 100% core at every width plus documented ext gaps (owner rulings SPE-113..116, SPE-134..137).

| VLEN | vlenb | build profile (config) | build | full RVV | core subset | core checks | ext checks | vstart≠0 probe | suite run (UTC) |
|---:|---:|---|---|---|---|---|---|---|---|
| 128 | 16 | `OcelotReference128` (`SmallBobcatV128Config`) | PASS | **FAIL** | **PASS** (DIAGNOSTIC_BRINGUP) | 772/772 | 31/47 | CORRUPT 21, HANG 24, OK 51 | 2026-12-19T06:47:21 → 06:54:16 |
| 256 | 32 | `OcelotReference256` (`SmallBobcatConfig`) | PASS | **FAIL** | **PASS** (DIAGNOSTIC_BRINGUP) | 772/772 | 31/47 | HANG 48, OK 88 | 2026-12-19T06:54:59 → 07:02:50 |
| 512 | 64 | `U50CacheBaselineVLEN512` (`SmallBobcatV512Config`) | PASS | **FAIL** | **PASS** (FUNCTIONAL_SUBSET) | 756/756 | 41/63 | HANG 88, OK 76 | 2026-12-19T07:02:56 → 07:16:49 |
| 1024 | 128 | `U50CacheBaselineVLEN1024` (`SmallBobcatV1024Config`) | PASS | **FAIL** | **PASS** (FUNCTIONAL_SUBSET) | 737/737 | 50/84 | HANG 96, OK 80 | 2026-12-19T07:45:34 → 08:08:38 |
| 2048 | 256 | `U50CacheBaselineVLEN2048` (`SmallBobcatV2048Config`) | PASS | **FAIL** | **PASS** (FUNCTIONAL_SUBSET) | 724/724 | 67/107 | HANG 96, OK 80 | 2026-12-19T08:08:47 → 09:09:18 |

Tiering: core/ext per owner rulings SPE-113..116 and SPE-134..137: ext = integer vdiv*/vrem* (arith_div), SEW=8 slide/gather with vl > 256, negative-stride vlse/vsse, LMUL=8 with vl > 256, FP at SEW=8 (known BL gap), misaligned vle32 (upstream LoadGen RTL assertion); vstart != 0 probes are diagnostic; everything else is core, including indexed, segment and fault-only-first loads.

**SYS-22 diagnostic exception.** Advancing to width N+1 after capturing width N's full failure receipt and root-cause diagnosis is a Phase-1 supplied-BL diagnostic characterization exception while width N's full-RVV G1/TT-03/TT-04 qualification gates remain open (FAIL).

### Per-test verdicts (full RVV / core)

| test | 128 | 256 | 512 | 1024 | 2048 |
|---|---|---|---|---|---|
| `scalar` | PASS / PASS (core 11/11, ext 0/0) | PASS / PASS (core 11/11, ext 0/0) | PASS / PASS (core 11/11, ext 0/0) | PASS / PASS (core 11/11, ext 0/0) | PASS / PASS (core 11/11, ext 0/0) |
| `vcfg` | PASS / PASS (core 7/7, ext 0/0) | PASS / PASS (core 7/7, ext 0/0) | PASS / PASS (core 7/7, ext 0/0) | PASS / PASS (core 7/7, ext 0/0) | PASS / PASS (core 7/7, ext 0/0) |
| `traps` | FAIL / PASS (core 15/15, ext 0/2) | FAIL / PASS (core 15/15, ext 0/2) | FAIL / PASS (core 15/15, ext 0/2) | FAIL / PASS (core 15/15, ext 0/2) | FAIL / PASS (core 15/15, ext 0/2) |
| `arith_int` | PASS / PASS (core 364/364, ext 0/0) | PASS / PASS (core 364/364, ext 0/0) | PASS / PASS (core 364/364, ext 0/0) | PASS / PASS (core 364/364, ext 0/0) | FAIL / PASS (core 360/360, ext 0/4) |
| `arith_fp` | PASS / PASS (core 132/132, ext 0/0) | PASS / PASS (core 132/132, ext 0/0) | PASS / PASS (core 132/132, ext 0/0) | PASS / PASS (core 132/132, ext 0/0) | PASS / PASS (core 132/132, ext 0/0) |
| `strip` | PASS / PASS (core 70/70, ext 0/0) | PASS / PASS (core 70/70, ext 0/0) | PASS / PASS (core 70/70, ext 0/0) | PASS / PASS (core 70/70, ext 0/0) | PASS / PASS (core 70/70, ext 0/0) |
| `vmem` | PASS / PASS (core 88/88, ext 6/6) | PASS / PASS (core 88/88, ext 6/6) | PASS / PASS (core 88/88, ext 6/6) | FAIL / PASS (core 86/86, ext 7/8) | FAIL / PASS (core 84/84, ext 9/10) |
| `vstart` | FAIL / DIAGNOSTIC (diag 51/96 probes OK) | FAIL / DIAGNOSTIC (diag 88/136 probes OK) | FAIL / DIAGNOSTIC (diag 76/164 probes OK) | FAIL / DIAGNOSTIC (diag 80/176 probes OK) | FAIL / DIAGNOSTIC (diag 80/176 probes OK) |
| `vload_lmul8` | PASS / PASS (core 62/62, ext 0/0) | PASS / PASS (core 62/62, ext 0/0) | FAIL / PASS (core 46/46, ext 12/16) | FAIL / PASS (core 28/28, ext 24/34) | PASS / PASS (core 16/16, ext 46/46) |
| `vlse_directed` | FAIL / PASS (core 23/23, ext 7/15) | FAIL / PASS (core 23/23, ext 7/15) | FAIL / PASS (core 23/23, ext 7/15) | FAIL / PASS (core 24/24, ext 7/16) | FAIL / PASS (core 29/29, ext 6/21) |
| `arith_div` | FAIL / N/A (core 0/0, ext 18/24) | FAIL / N/A (core 0/0, ext 18/24) | FAIL / N/A (core 0/0, ext 16/24) | FAIL / N/A (core 0/0, ext 12/24) | FAIL / N/A (core 0/0, ext 6/24) |

## Phase-1 readiness matrix

This matrix covers the MICROARCH_HW_SPEC §5 rows Phase 1 owns (`results/phase1/readiness_matrix.json`). `contracts/readiness_matrix.json` is Phase-0 owned and is not edited here.

| id | title | answer (full RVV) | core subset | level | open gaps (per width) |
|---|---|---|---|---|---|
| CPU-01 | RV64 base (scalar smoke, CSRs, precise scalar traps) | YES | YES | RTL_SIM_READY | none |
| CPU-02 | Full RVV + FP16 arithmetic verified against oracle | NO | NO | NOT_EVALUATED | 128: traps: 1 ext:rtl_assertion, 1 ext:wrong_result / arith_div: 6 ext:wrong_result / vlse_directed: 8 ext:wrong_result / vstart: 21 diag:corrupt, 24 diag:hang; 256: traps: 1 ext:rtl_assertion, 1 ext:wrong_result / arith_div: 1 ext:hang, 5 ext:wrong_result / vlse_directed: 8 ext:wrong_result / vstart: 48 diag:hang; 512: traps: 1 ext:rtl_assertion, 1 ext:wrong_result / arith_div: 6 ext:hang, 2 ext:wrong_result / vload_lmul8: 4 ext:wrong_result / vlse_directed: 8 ext:wrong_result / vstart: 88 diag:hang; 1024: traps: 1 ext:rtl_assertion, 1 ext:wrong_result / arith_div: 12 ext:hang / vmem: 1 ext:wrong_result / vload_lmul8: 10 ext:wrong_result / vlse_directed: 9 ext:wrong_result / vstart: 96 diag:hang; 2048: traps: 1 ext:rtl_assertion, 1 ext:wrong_result / arith_int: 4 ext:wrong_result / arith_div: 18 ext:hang / vmem: 1 ext:wrong_result / vlse_directed: 15 ext:wrong_result / vstart: 96 diag:hang |
| CPU-03 | Elaboration & datapath scaling across VLEN 128 -> 2048 | YES | YES | RTL_SIM_READY | none |
| CPU-04 | Tails/masks/stripmining at all widths | NO | YES | RTL_SIM_READY | 2048: arith_int: 4 ext:wrong_result |
| CPU-14 | Revalidated 128 -> 2048 end-to-end RVV/FP16/multi-beat execution | NO | YES | RTL_SIM_READY | 128: vlse_directed: 8 ext:wrong_result; 256: vlse_directed: 8 ext:wrong_result; 512: vload_lmul8: 4 ext:wrong_result / vlse_directed: 8 ext:wrong_result; 1024: vmem: 1 ext:wrong_result / vload_lmul8: 10 ext:wrong_result / vlse_directed: 9 ext:wrong_result; 2048: vmem: 1 ext:wrong_result / vlse_directed: 15 ext:wrong_result |

### Known supplied-BL baseline gaps (confirmed)

- **BL-GAP-ZVFH-DTS** (tier `known_bl_gap`): the supplied SZ330 Ocelot BL advertises no Zvfh/Zfh/Zfhmin (DTS riscv,isa = rv64imafdcvZicsr_Zifencei_Zihpm) although the Ocelot VPU executes vector FP16; BOOM's scalar FPU lacks Zfhmin (flh and fcvt.s.h raise illegal instruction, mcause 2). per MICROARCH_HW_SPEC.md section 1 and OS_LINUX_SPEC.md section 3 (LNX-005..011) ISA strings, DTBs and -march must not advertise/target zvfh/zfhmin/zfh until Zfhmin is qualified: tests are built with -march=rv64imafdv and vector FP16 is issued as scoped SEW=16 V encodings. Evidence: logs/dts.txt, verdicts/scalar.json (Zfhmin probe).
- **BL-GAP-FP-SEW8** (tier `ext`): vfadd.vv at SEW=8 (a reserved FP element width without Zvfbf*/Zvfofp8) executes without raising an illegal-instruction exception. documented supplied-BL RTL gap (owner ruling: ext known-BL-gap tier). Evidence: verdicts/traps.json case 6.

## Full-RVV gaps (ext tier and diagnostics) per width

### VLEN=128

- `traps` #6 [ext, wrong_result] vfadd.vv at SEW=8 (reserved FP width) [known supplied-BL gap BL-GAP-FP-SEW8]: 0 traps (expected 1)
- `traps` #16 [ext, rtl_assertion] misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `vstart` (diagnostic): vse corrupt ×12, vse hang ×12, vse_m corrupt ×9, vse_m hang ×12
- `vlse_directed` #17 [ext, wrong_result] vlse8.v m1 stride=-64 base line+52 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `vlse_directed` #25 [ext, wrong_result] vlse8.v m1 stride=-32 base line+52 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `vlse_directed` #27 [ext, wrong_result] vlse8.v m1 stride=-63 base line+52 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `vlse_directed` #29 [ext, wrong_result] vlse8.v m1 stride=-65 base line+52 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `vlse_directed` #31 [ext, wrong_result] vlse8.v m1 stride=-128 base line+52 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `vlse_directed` #33 [ext, wrong_result] vlse16.v m1 stride=-64 base line+0 vl=8 (target): 8 element(s) wrong [0..7]: 8 zero, 0 stale, 0 other
- `vlse_directed` #35 [ext, wrong_result] vlse32.v m1 stride=-64 base line+0 vl=4 (target): 4 element(s) wrong [0..3]: 4 zero, 0 stale, 0 other
- `vlse_directed` #37 [ext, wrong_result] vlse64.v m1 stride=-64 base line+0 vl=2 (target): 2 element(s) wrong [0..1]: 2 zero, 0 stale, 0 other
- `arith_div` #340 [ext, wrong_result] vdiv.vv e8 m1 vl=16 tu/mu: elem 0: got 0x1 allowed ['0x0']
- `arith_div` #341 [ext, wrong_result] vdiv.vv e8 m2 vl=32 tu/mu: elem 2: got 0x32 allowed ['0xde']
- `arith_div` #342 [ext, wrong_result] vdiv.vv e8 m2 vl=15 masked ta/ma: elem 6: got 0x1 allowed ['0x0']
- `arith_div` #352 [ext, wrong_result] vrem.vv e8 m1 vl=16 tu/mu: elem 1: got 0x6f allowed ['0x2b']
- `arith_div` #353 [ext, wrong_result] vrem.vv e8 m2 vl=32 tu/mu: elem 0: got 0x6c allowed ['0x26']
- `arith_div` #354 [ext, wrong_result] vrem.vv e8 m1 vl=5 masked ta/mu: elem 0: got 0x20 allowed ['0xc2']
- RTL assertion fired: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion fired: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=256

- `traps` #6 [ext, wrong_result] vfadd.vv at SEW=8 (reserved FP width) [known supplied-BL gap BL-GAP-FP-SEW8]: 0 traps (expected 1)
- `traps` #16 [ext, rtl_assertion] misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `vstart` (diagnostic): vse hang ×24, vse_m hang ×24
- `vlse_directed` #17 [ext, wrong_result] vlse8.v m1 stride=-64 base line+52 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `vlse_directed` #25 [ext, wrong_result] vlse8.v m1 stride=-32 base line+52 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `vlse_directed` #27 [ext, wrong_result] vlse8.v m1 stride=-63 base line+52 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `vlse_directed` #29 [ext, wrong_result] vlse8.v m1 stride=-65 base line+52 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `vlse_directed` #31 [ext, wrong_result] vlse8.v m1 stride=-128 base line+52 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `vlse_directed` #33 [ext, wrong_result] vlse16.v m1 stride=-64 base line+0 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `vlse_directed` #35 [ext, wrong_result] vlse32.v m1 stride=-64 base line+0 vl=8 (target): 8 element(s) wrong [0..7]: 8 zero, 0 stale, 0 other
- `vlse_directed` #37 [ext, wrong_result] vlse64.v m1 stride=-64 base line+0 vl=4 (target): 4 element(s) wrong [0..3]: 4 zero, 0 stale, 0 other
- `arith_div` #340 [ext, wrong_result] vdiv.vv e8 m1 vl=32 tu/mu: elem 2: got 0x1 allowed ['0x0']
- `arith_div` #341 [ext, wrong_result] vdiv.vv e8 m2 vl=64 tu/mu: elem 1: got 0x2 allowed ['0x0']
- `arith_div` #348 [ext, hang] vdivu.vv e8 m4 vl=14 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #352 [ext, wrong_result] vrem.vv e8 m1 vl=32 tu/mu: elem 1: got 0x3c allowed ['0xb5']
- `arith_div` #353 [ext, wrong_result] vrem.vv e8 m2 vl=64 tu/mu: elem 0: got 0x3b allowed ['0xdb']
- `arith_div` #354 [ext, wrong_result] vrem.vv e8 m2 vl=57 masked ta/mu: elem 5: got 0x83 allowed ['0xe7']
- RTL assertion fired: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion fired: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=512

- `traps` #6 [ext, wrong_result] vfadd.vv at SEW=8 (reserved FP width) [known supplied-BL gap BL-GAP-FP-SEW8]: 0 traps (expected 1)
- `traps` #16 [ext, rtl_assertion] misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `vstart` (diagnostic): vse hang ×44, vse_m hang ×44
- `vload_lmul8` #4 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=512 readback vs8r: v13: 6 B wrong at bytes 0..5 (got 01060f141d2207a5 exp 53f18f2dcb6907a5)
- `vload_lmul8` #5 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=512 readback vse8 per register: v13: 6 B wrong at bytes 0..5 (got 01060f141d2207a5 exp 53f18f2dcb6907a5)
- `vload_lmul8` #6 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=511 readback vs8r: v13: 6 B wrong at bytes 0..5 (got 01060f141d2207a5 exp 53f18f2dcb6907a5)
- `vload_lmul8` #7 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=511 readback vse8 per register: v13: 6 B wrong at bytes 0..5 (got 01060f141d2207a5 exp 53f18f2dcb6907a5)
- `vlse_directed` #17 [ext, wrong_result] vlse8.v m1 stride=-64 base line+52 vl=64 (target): 64 element(s) wrong [0..63]: 64 zero, 0 stale, 0 other
- `vlse_directed` #25 [ext, wrong_result] vlse8.v m1 stride=-32 base line+52 vl=64 (target): 64 element(s) wrong [0..63]: 64 zero, 0 stale, 0 other
- `vlse_directed` #27 [ext, wrong_result] vlse8.v m1 stride=-63 base line+52 vl=64 (target): 64 element(s) wrong [0..63]: 64 zero, 0 stale, 0 other
- `vlse_directed` #29 [ext, wrong_result] vlse8.v m1 stride=-65 base line+52 vl=64 (target): 64 element(s) wrong [0..63]: 64 zero, 0 stale, 0 other
- `vlse_directed` #31 [ext, wrong_result] vlse8.v m1 stride=-128 base line+52 vl=64 (target): 64 element(s) wrong [0..63]: 64 zero, 0 stale, 0 other
- `vlse_directed` #33 [ext, wrong_result] vlse16.v m1 stride=-64 base line+0 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `vlse_directed` #35 [ext, wrong_result] vlse32.v m1 stride=-64 base line+0 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `vlse_directed` #37 [ext, wrong_result] vlse64.v m1 stride=-64 base line+0 vl=8 (target): 8 element(s) wrong [0..7]: 8 zero, 0 stale, 0 other
- `arith_div` #340 [ext, wrong_result] vdiv.vv e8 m1 vl=64 tu/mu: elem 2: got 0x0 allowed ['0xff']
- `arith_div` #341 [ext, hang] vdiv.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #342 [ext, hang] vdiv.vv e8 m4 vl=162 tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #347 [ext, hang] vdivu.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #348 [ext, hang] vdivu.vv e8 m2 vl=10 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #352 [ext, wrong_result] vrem.vv e8 m1 vl=64 tu/mu: elem 0: got 0x28 allowed ['0xd9']
- `arith_div` #353 [ext, hang] vrem.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #359 [ext, hang] vremu.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- RTL assertion fired: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion fired: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=1024

- `traps` #6 [ext, wrong_result] vfadd.vv at SEW=8 (reserved FP width) [known supplied-BL gap BL-GAP-FP-SEW8]: 0 traps (expected 1)
- `traps` #16 [ext, rtl_assertion] misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `vmem` #10 [ext, wrong_result] vle e16 m8 vl=512  stride=0: elem 320: got 0xd73e allowed ['0x5e42']
- `vstart` (diagnostic): vse hang ×48, vse_m hang ×48
- `vload_lmul8` #4 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=1024 readback vs8r: v11: 6 B wrong at bytes 0..5 (got 40474e555c638725 exp d3710fad4be98725)
- `vload_lmul8` #5 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=1024 readback vse8 per register: v11: 6 B wrong at bytes 0..5 (got 40474e555c638725 exp d3710fad4be98725)
- `vload_lmul8` #6 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=1023 readback vs8r: v11: 6 B wrong at bytes 0..5 (got 40474e555c638725 exp d3710fad4be98725)
- `vload_lmul8` #7 [ext, wrong_result] vle8.v m8 v8 src line+2 vl=1023 readback vse8 per register: v11: 6 B wrong at bytes 0..5 (got 40474e555c638725 exp d3710fad4be98725)
- `vload_lmul8` #20 [ext, wrong_result] vle16.v m8 v8 src line+2 vl=512 readback vs8r: v13: 6 B wrong at bytes 0..5 (got 464148535a65c462 exp 10ae4cea8826c462)
- `vload_lmul8` #21 [ext, wrong_result] vle16.v m8 v8 src line+2 vl=512 readback vse8 per register: v13: 6 B wrong at bytes 0..5 (got 464148535a65c462 exp 10ae4cea8826c462)
- `vload_lmul8` #22 [ext, wrong_result] vle16.v m8 v8 src line+2 vl=511 readback vs8r: v13: 6 B wrong at bytes 0..5 (got 464148535a65c462 exp 10ae4cea8826c462)
- `vload_lmul8` #23 [ext, wrong_result] vle16.v m8 v8 src line+2 vl=511 readback vse8 per register: v13: 6 B wrong at bytes 0..5 (got 464148535a65c462 exp 10ae4cea8826c462)
- `vload_lmul8` #56 [ext, wrong_result] vle16.v m8 v16 src line+2 vl=512 readback vs8r: v21: 6 B wrong at bytes 0..5 (got 464148535a65c462 exp 10ae4cea8826c462)
- `vload_lmul8` #59 [ext, wrong_result] vle16.v m8 v16 src line+2 vl=512 readback vse8 per register: v21: 6 B wrong at bytes 0..5 (got 464148535a65c462 exp 10ae4cea8826c462)
- `vlse_directed` #13 [ext, wrong_result] vlse8.v m1 stride=-4 base line+52 vl=128 (target): 64 element(s) wrong [64..127]: 0 zero, 0 stale, 64 other
- `vlse_directed` #17 [ext, wrong_result] vlse8.v m1 stride=-64 base line+52 vl=128 (target): 128 element(s) wrong [0..127]: 128 zero, 0 stale, 0 other
- `vlse_directed` #27 [ext, wrong_result] vlse8.v m1 stride=-32 base line+52 vl=128 (target): 128 element(s) wrong [0..127]: 128 zero, 0 stale, 0 other
- `vlse_directed` #29 [ext, wrong_result] vlse8.v m1 stride=-63 base line+52 vl=128 (target): 128 element(s) wrong [0..127]: 128 zero, 0 stale, 0 other
- `vlse_directed` #31 [ext, wrong_result] vlse8.v m1 stride=-65 base line+52 vl=128 (target): 127 element(s) wrong [0..127]: 127 zero, 0 stale, 0 other
- `vlse_directed` #33 [ext, wrong_result] vlse8.v m1 stride=-128 base line+52 vl=128 (target): 128 element(s) wrong [0..127]: 128 zero, 0 stale, 0 other
- `vlse_directed` #35 [ext, wrong_result] vlse16.v m1 stride=-64 base line+0 vl=64 (target): 64 element(s) wrong [0..63]: 64 zero, 0 stale, 0 other
- `vlse_directed` #37 [ext, wrong_result] vlse32.v m1 stride=-64 base line+0 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `vlse_directed` #39 [ext, wrong_result] vlse64.v m1 stride=-64 base line+0 vl=16 (target): 16 element(s) wrong [0..15]: 16 zero, 0 stale, 0 other
- `arith_div` #340 [ext, hang] vdiv.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #341 [ext, hang] vdiv.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #342 [ext, hang] vdiv.vv e8 mf2 vl=13 masked tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #346 [ext, hang] vdivu.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #347 [ext, hang] vdivu.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #348 [ext, hang] vdivu.vv e8 m2 vl=228 masked ta/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #352 [ext, hang] vrem.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #353 [ext, hang] vrem.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #354 [ext, hang] vrem.vv e8 m4 vl=138 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #358 [ext, hang] vremu.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #359 [ext, hang] vremu.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #360 [ext, hang] vremu.vv e8 m4 vl=350 ta/ma: HANG: pipeline wedged during this case (re-launched past it)
- RTL assertion fired: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion fired: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=2048

- `traps` #6 [ext, wrong_result] vfadd.vv at SEW=8 (reserved FP width) [known supplied-BL gap BL-GAP-FP-SEW8]: 0 traps (expected 1)
- `traps` #16 [ext, rtl_assertion] misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `arith_int` #365 [ext, wrong_result] vslideup.vx e8 m2 vl=512 tu/mu: elem 363: got 0xba allowed ['0x20']
- `arith_int` #366 [ext, wrong_result] vslideup.vx e8 m4 vl=959 masked tu/mu: elem 833: got 0xb4 allowed ['0xe6']
- `arith_int` #371 [ext, wrong_result] vslidedown.vx e8 m2 vl=512 tu/mu: elem 256: got 0x7f allowed ['0x92']
- `arith_int` #377 [ext, wrong_result] vrgather.vv e8 m2 vl=512 tu/mu: elem 256: got 0x7a allowed ['0xe9']
- `vmem` #34 [ext, wrong_result] vlse e8 m1 vl=256  stride=-2: elem 131: got 0x3f allowed ['0xcb']
- `vstart` (diagnostic): vse hang ×48, vse_m hang ×48
- `vlse_directed` #0 [ext, wrong_result] vlse8.v m1 stride=-2 base line+52 vl=256 (target): 123 element(s) wrong [131..255]: 123 zero, 0 stale, 0 other
- `vlse_directed` #3 [ext, wrong_result] vlse8.v m1 stride=-2 base line+52 vl=256 (target): 123 element(s) wrong [131..255]: 123 zero, 0 stale, 0 other
- `vlse_directed` #5 [ext, wrong_result] vlse8.v m1 stride=-2 base line+52 vl=256 (target): 125 element(s) wrong [131..255]: 0 zero, 125 stale (= prime record 4 data), 0 other
- `vlse_directed` #13 [ext, wrong_result] vlse8.v m1 stride=-4 base line+52 vl=256 (target): 190 element(s) wrong [66..255]: 0 zero, 0 stale, 190 other
- `vlse_directed` #17 [ext, wrong_result] vlse8.v m1 stride=-64 base line+52 vl=256 (target): 256 element(s) wrong [0..255]: 256 zero, 0 stale, 0 other
- `vlse_directed` #29 [ext, wrong_result] vlse8.v m1 stride=-2 base line+52 vl=132 (target): 1 element(s) wrong [131..131]: 1 zero, 0 stale, 0 other
- `vlse_directed` #31 [ext, wrong_result] vlse8.v m1 stride=-2 base line+52 vl=192 (target): 61 element(s) wrong [131..191]: 2 zero, 0 stale, 59 other
- `vlse_directed` #33 [ext, wrong_result] vlse8.v m1 stride=-2 base line+0 vl=256 (target): 125 element(s) wrong [129..255]: 123 zero, 0 stale, 2 other
- `vlse_directed` #37 [ext, wrong_result] vlse8.v m1 stride=-32 base line+52 vl=256 (target): 254 element(s) wrong [0..255]: 254 zero, 0 stale, 0 other
- `vlse_directed` #39 [ext, wrong_result] vlse8.v m1 stride=-63 base line+52 vl=256 (target): 256 element(s) wrong [0..255]: 256 zero, 0 stale, 0 other
- `vlse_directed` #41 [ext, wrong_result] vlse8.v m1 stride=-65 base line+52 vl=256 (target): 255 element(s) wrong [0..255]: 255 zero, 0 stale, 0 other
- `vlse_directed` #43 [ext, wrong_result] vlse8.v m1 stride=-128 base line+52 vl=256 (target): 254 element(s) wrong [0..255]: 254 zero, 0 stale, 0 other
- `vlse_directed` #45 [ext, wrong_result] vlse16.v m1 stride=-64 base line+0 vl=128 (target): 128 element(s) wrong [0..127]: 128 zero, 0 stale, 0 other
- `vlse_directed` #47 [ext, wrong_result] vlse32.v m1 stride=-64 base line+0 vl=64 (target): 64 element(s) wrong [0..63]: 64 zero, 0 stale, 0 other
- `vlse_directed` #49 [ext, wrong_result] vlse64.v m1 stride=-64 base line+0 vl=32 (target): 32 element(s) wrong [0..31]: 32 zero, 0 stale, 0 other
- `arith_div` #340 [ext, hang] vdiv.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #341 [ext, hang] vdiv.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #342 [ext, hang] vdiv.vv e8 m1 vl=158 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #344 [ext, hang] vdiv.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #346 [ext, hang] vdivu.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #347 [ext, hang] vdivu.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #348 [ext, hang] vdivu.vv e8 m4 vl=114 masked tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #350 [ext, hang] vdivu.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #352 [ext, hang] vrem.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #353 [ext, hang] vrem.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #354 [ext, hang] vrem.vv e8 m2 vl=16 masked tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #356 [ext, hang] vrem.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #357 [ext, hang] vrem.vv e64 m4 vl=87 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #358 [ext, hang] vremu.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #359 [ext, hang] vremu.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #360 [ext, hang] vremu.vv e8 m2 vl=106 masked ta/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #362 [ext, hang] vremu.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_div` #363 [ext, hang] vremu.vv e64 m4 vl=100 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- RTL assertion fired: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion fired: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### Integer divide (`arith_div`, ext): failure modes

`vdiv*`/`vrem*` run in their own image, `arith_div` (test id 11), so a divider hang cannot touch a core run.
The watchdogs are the same as for every test: BOOM's `Pipeline has hung` assertion (`core.scala:1479`, 8192
idle cycles) and the harness's `+stall`/`+max-cycles` limits. The harness then re-launches the image past
the hung case. Each case's mode (`wrong_result` or `hang`) is listed above and recorded in
`vlen_N/receipts/arith_div.json` → `qualification.failures`.

### Root cause: unit-stride load into the upper registers of an LMUL=8 group (ext)

This was found by vmem case 10 at VLEN=1024 (`vle16.v` e16 m8 vl=512, source 2 B past a 64 B line): the
first 6 B of v13–v15 kept their previous contents. The directed check `vload_lmul8` (`tests/diag_lmul8.c`)
isolates it:

- It is on the load side. Per-register `vse8.v` readback shows the same bytes as `vs8r.v`.
- The trigger is a base address that is not 8-byte aligned. Line offset 2 fails; offsets 0, 8 and 64 are
  clean.
- It needs LMUL=8 with vl > 256. The registers whose first element index is ≥ 320 lose their first
  `8 − (base mod 8)` bytes, which keep their old value. vl = VLMAX−1 behaves like VLMAX. An e8 m4 group with
  vl = 512 is clean.
- Per the owner ruling, LMUL=8 with vl > 256 is ext. These records stay full-RVV failures, while every core
  record (LMUL ≤ 4, or LMUL=8 with vl ≤ 256) must pass.
- The RTL location (Ocelot OVI load data/sequence path) is still open and is Phase-2 work.

### Root cause: strided loads with a negative stride (ext)

This was found by vmem case 34 at VLEN=2048 (`vlse8.v` vl=256, stride −2). The directed check
`vlse_directed` (`tests/diag_vlse.c`) runs each target after a stride-64 "prime" load:

- With a negative stride of magnitude ≥ 32 B, every element (or all but one or two) reads zero, at every
  width, for e8 at −32/−63/−64/−65/−128 and for e16/e32/e64 at −64.
- With small negative strides, the elements more than about 256 B below the base read wrong data. That
  data is zeros, the preceding prime load's data at the same index, or other values (`vlse_directed`
  receipts split each record into these three classes). At 128–512, e8 m1 at strides −1/−2/−4 never spans
  that far.
- Positive strides, the stride-64 primes and the suite's strided stores are clean.
- Per the owner ruling, negative-stride strided accesses are ext.
- The RTL location (negative-stride address/sequence handling in the Ocelot VGen/OVI strided-load path) is
  still open and is Phase-2 work.

## SYS-22 ordering evidence

| VLEN | build started | simulator compiled | last build change | suite run started | suite run finished | build after previous build | run after previous run |
|---:|---|---|---|---|---|---|---|
| 128 | 2026-12-19T01:47:42Z | 2026-12-19T01:53:37Z | 2026-12-19T02:24:15Z | 2026-12-19T06:47:21 | 2026-12-19T06:54:16 | — | — |
| 256 | 2026-12-19T02:20:32Z | 2026-12-19T02:30:12Z | 2026-12-19T02:30:12Z | 2026-12-19T06:54:59 | 2026-12-19T07:02:50 | True | True |
| 512 | 2026-12-19T02:32:29Z | 2026-12-19T02:47:47Z | 2026-12-19T02:47:47Z | 2026-12-19T07:02:56 | 2026-12-19T07:16:49 | True | True |
| 1024 | 2026-12-19T03:21:10Z | 2026-12-19T03:29:05Z | 2026-12-19T03:29:05Z | 2026-12-19T07:45:34 | 2026-12-19T08:08:38 | True | True |
| 2048 | 2026-12-19T03:29:54Z | 2026-12-19T03:40:51Z | 2026-12-19T03:40:51Z | 2026-12-19T08:08:47 | 2026-12-19T09:09:18 | True | True |

The per-stage rule (owner ruling) is that width N+1 may be built once width N's build passes, and N+1's suite runs only after N's run has completed, with N's full failure receipt captured. `run_suite.py` refuses to start width N until width N−1's `run_results.json` records a finished run and a status for every test.

Run notes for this rerun:

- Builds: the simulators come from the original ascending-order builds. The timestamps above are taken
  from each width's `build_timing.json`; later harness relinks appear in `build_receipt.json` →
  `build.stage_history`.
- VLEN=256: `run_suite.py` started about one second before commit `3793a64`, so its run record says
  `phase1_scripts_dirty: true` at parent `cf5cd45`. The only uncommitted files at that moment were the
  post-run tools that commit added (`make_receipts.py`, `make_report.py`, `firtool_recheck.py`,
  `qualify_all.sh`). Everything the run executes (generator, test sources, `build_tests.sh`,
  `run_suite.py`, oracles, harness) is identical to `cf5cd45`.
- VLEN=1024: a first attempt started at 07:16:51Z was killed by the agent's 30-minute background-task
  limit before any `run_results.json` was written. Its partial outputs were discarded (`qualify_width.sh`
  clears the width) and 1024 was rerun from scratch. The run timestamps above are from that rerun, which
  started after 512's run had finished.
- Chipyard pin: every build and run used `3rdparty/chipyard` at `0e7b0247` (`tools/cde` at `384c06b`),
  and the receipts record those revisions. The coordinator later auto-committed the sbt build output under
  the read-only `tools/cde/target/` to the submodule task branches (cde `1e0048c`, chipyard `869c9ba2`).
  It was then reverted and re-pointed (cde `4bf5cf6`; chipyard `218c5aef`, `53dd163d`), and the end state
  was tree-identical to the pins. Those task branches were moved back to the pins, like every other
  submodule's task branch. The parent's chipyard gitlink is the `contracts/source_lock.json` pin
  `0e7b0247` (BUILD_REPRO_SPEC section 1, TT-01), which is the revision that was qualified.

## Build, lowering and determinism

| VLEN | elab s | verilog s | verilate s | compile s | simulator SHA-256 | firtool re-run deterministic | re-emitted files identical to build |
|---:|---:|---:|---:|---:|---|---|---|
| 128 | 248.8 | 341.6 | 63.7 | 196.1 | `c723681ce05a09b7…` | True | 641/660 |
| 256 | 52.4 | 223.7 | 78.4 | 220.8 | `70e4f711de9de84e…` | True | 643/662 |
| 512 | 51.4 | 233.7 | 76.5 | 240.5 | `588450bae5ba5364…` | True | 643/662 |
| 1024 | 31.3 | 147.5 | 75.1 | 220.7 | `aa0ba06d6a4c6446…` | True | 643/662 |
| 2048 | 31.4 | 148.5 | 107.5 | 369.5 | `de92247788d8e2b9…` | True | 641/660 |

Lowering path (also recorded in every `manifest.json` → `lowering`):

1. Chisel 3.5.6 generator (sbt; unmodified Chipyard Makefile `firrtl` target) -> CHIRRTL chipyard.TestHarness.SmallBobcatV128Config.fir (FIRRTL 1.1.0)
2. Scala FIRRTL compiler -X low (official ENABLE_CUSTOM_FIRRTL_PASS=1 switch) -> Low FIRRTL .sfc.fir
3. firtool shim scripts/bin/firtool: relabel 'FIRRTL version 1.1.0' -> 2.0.0 in a sibling copy (.sfc.fir2.fir), drop --dedup/--emit-metadata/--repl-seq-mem-circuit (defaults / removed in firtool 1.99.1), remap DontTouch targets of flattened aggregates to Low-FIRRTL leaves (scripts/bin/p1_fix_annos.py)
4. CIRCT firtool-1.99.1 --split-verilog -> SystemVerilog in gen-collateral/ (lowering options from Chipyard common.mk: noAlwaysComb, disallowLocalVariables, verifLabels, ...)
5. Chipyard uniquify-module-names.py + MacroCompiler (unmodified) -> final file lists
6. Verilator 5.026 --cc (-Wno-ENUMVALUE, --no-timing for the SimJTAG #0.1 delays) -> C++ -> g++ 14

Shim `experiments/phase1_bl_qual/scripts/bin/firtool` sha256 `347d20ea991ac8a7796d1c8236caa9e411cdcf2e6a1a22811734dfe0ed5bc7ea`; annotation fixer sha256 `139df08ecf57f04247eb0ad1ef1802c915322b27350ffb8b214b332f74a77fc7`; `CIRCT firtool-1.99.1` sha256 `80a6502fb999dd597a02b6ae5f9c5d3c97d757796f56f843a59408e4b98c62dc`.
Synthesizability (lint_elaboration_only, not fpga_synthesis): firtool lowering options target synthesizable SV (noAlwaysComb, disallowLocalVariables); simulation-only constructs are guarded by `ifndef SYNTHESIS` in the emitted code. Verilator 5.026 elaborates and compiles the complete design (lint waivers only: ENUMVALUE in Ocelot tt_id.sv; --no-timing for the TestHarness-only SimJTAG delays). Limits: no FPGA/ASIC synthesis run in Phase 1: Vivado synthesis of the same SV is u50-synth-<w> (U50-CPU-05 / U50-V07).

Elaboration at 256 and above reuses the Chipyard classes that sbt compiled during the first (VLEN=128) build, so 128's elab time includes that Scala compile. Sources other than the harness were not rebuilt for this rerun; the simulators are the ones the build receipts hash.

## vstart ≠ 0 diagnostic probe

| VLEN | kind | < 32 B: OK / CORRUPT / HANG | ≥ 32 B: OK / CORRUPT / HANG |
|---:|---|---|---|
| 128 | vse | 15 / 12 / 0 | 0 / 0 / 12 |
| 128 | vse_m | 18 / 9 / 0 | 0 / 0 / 12 |
| 128 | vle | 5 / 0 / 0 | 4 / 0 / 0 |
| 128 | vadd | 5 / 0 / 0 | 4 / 0 / 0 |
| 256 | vse | 28 / 0 / 0 | 4 / 0 / 24 |
| 256 | vse_m | 28 / 0 / 0 | 4 / 0 / 24 |
| 256 | vle | 6 / 0 / 0 | 6 / 0 / 0 |
| 256 | vadd | 6 / 0 / 0 | 6 / 0 / 0 |
| 512 | vse | 24 / 0 / 0 | 0 / 0 / 44 |
| 512 | vse_m | 24 / 0 / 0 | 0 / 0 / 44 |
| 512 | vle | 4 / 0 / 0 | 10 / 0 / 0 |
| 512 | vadd | 4 / 0 / 0 | 10 / 0 / 0 |
| 1024 | vse | 24 / 0 / 0 | 0 / 0 / 48 |
| 1024 | vse_m | 24 / 0 / 0 | 0 / 0 / 48 |
| 1024 | vle | 4 / 0 / 0 | 12 / 0 / 0 |
| 1024 | vadd | 4 / 0 / 0 | 12 / 0 / 0 |
| 2048 | vse | 24 / 0 / 0 | 0 / 0 / 48 |
| 2048 | vse_m | 24 / 0 / 0 | 0 / 0 / 48 |
| 2048 | vle | 4 / 0 / 0 | 12 / 0 / 0 |
| 2048 | vadd | 4 / 0 / 0 | 12 / 0 / 0 |

Full probe lists are in `bl_qualification_summary.json` → `widths.N.failures.vstart` and in `vlen_N/verdicts/vstart.json`.

## Method

**Build** (`scripts/build_sim.sh <vlen>`) uses the unmodified Chipyard `sims/verilator` make targets
(`-j1`, because host GNU make 4.2.1 lacks grouped targets) with `ENABLE_CUSTOM_FIRRTL_PASS=1`, then the host
firtool-1.99.1 through the logged shim. Verilator 5.026 runs with `--no-timing` and `-Wno-ENUMVALUE`.
Server-safety caps: `make -j8`, `SBT_OPTS=-Xmx8g -Xss8m`, at most 8 concurrent simulations, TMPDIR on /data2.
The firtool determinism re-check (`scripts/firtool_recheck.py`) is pinned to one CPU.

**Harness** (`harness/`). fesvr is absent on this host, so a minimal TSI host (`p1_tsi.cc`, testchipip
SerialAdapter protocol) replaces the Chipyard TSI/DTM C++. It:
- starts hart 0 via CLINT MSIP and serves the tohost/fromhost mailbox over TSI;
- runs the cycle watchdogs;
- dumps the program's result buffer coherently over TSI after exit, a hang, or an assertion storm.

RTL assertions are enabled (`--assert`) and each failure is attributed to the running case through the
progress word.
source ELF (riscv64-unknown-elf-gcc 13.2.0, two-step compile with fixed object paths: byte-reproducible) -> flat image of its PT_LOAD contents at 0x80000000 (objcopy -O binary) -> 64-bit hex words (scripts/elf2hex.py) -> +loadmem=<hex> +loadmem_addr=80000000 preloads the testchipip SimDRAM backing store before reset; the program is started by a TSI (SerialAdapter) write of the hart's CLINT MSIP and tohost/fromhost are polled over TSI (experiments/phase1_bl_qual/harness/p1_tsi.cc). workload.binary_sha256 = source ELF, workload.loaded_image_sha256 = the +loadmem hex actually loaded.

deterministic cycle watchdogs, a timeout after launch is FAIL: +max-cycles per launch, +stall cycles without a progress-word change (HANG), BOOM's 8192-idle-cycle 'Pipeline has hung' assertion (core.scala:1479), plus a wall-clock guard per launch; a hung or asserting case is recorded FAIL and the image is relaunched past it (+poke gen_first / traps_skip).

**Tests** (`tests/`, `scripts/gen_tests.py`, seed 0xCAFEF1E5 ^ VLEN) are built with GCC 13.2.0
`-march=rv64imafdv -mabi=lp64d` (MICROARCH_HW_SPEC §1: no zvfh/zfhmin/zfh). Vector FP16 is issued as
SEW=16 V encodings on `uint16_t` data with NaN-boxed `.vf` scalars, and `build_tests.sh` rejects any image
that contains scalar FP16 instructions. The suite is:

| test | id | contents |
|---|---:|---|
| `scalar` | 1 | scalar smoke (TT-02) |
| `vcfg` | 2 | vlenb, vsetvl rules |
| `traps` | 3 | precise vector traps |
| `arith_int` | 4 | integer arithmetic, SEW 8..64, LMUL mf2..m4, masks, vta/vma, permutes |
| `arith_fp` | 5 | FP16/32/64 arithmetic, FMA, div/sqrt |
| `strip` | 6 | stripmining, vl = 0 |
| `vmem` | 7 | unit/strided/indexed/segment/whole-register/mask memory forms, backpressure kernels |
| `vstart` | 8 | vstart ≠ 0 probe matrix (diagnostic) |
| `vload_lmul8` | 9 | directed check |
| `vlse_directed` | 10 | directed check |
| `arith_div` | 11 | ext tier |

**Oracle** (`scripts/oracle.py`, `oracle_hand.py`, `p1lib.py`, `diag_*.py`) is an independent Python model.
FP uses exact rational arithmetic with a single IEEE-754 RNE rounding, and results are compared bit-exactly
(policy `exact_bitwise`: atol = rtol = 0). Tail- or mask-agnostic elements accept "undisturbed or all-ones".

**Receipts** (RESULT_SCHEMA 1.0.0) are written under `results/phase1/vlen_N/`:
- `manifest.json` (full RVV) and `core_subset.json`;
- `build_receipt.json` (`build_only`);
- `receipts/<test>.json` (`rtl_sim`, `bare_metal`).

Each is validated by `contracts/cfcontracts` (schema and registry rules, artifact hashes on disk). The
supplied BL has no SPM/LSQ hardware, so its SPM counters are uninstrumented integer 0 with
`measurements.spm_counters_instrumented: false`.

Reproduce, in ascending order:
`bash experiments/phase1_bl_qual/scripts/build_sim.sh N`, then
`bash experiments/phase1_bl_qual/scripts/qualify_width.sh N` for N = 128 256 512 1024 2048, then
`python3 experiments/phase1_bl_qual/scripts/make_report.py`.
Re-validate with `python3 contracts/validate_receipt.py results/phase1/vlen_*/manifest.json
results/phase1/vlen_*/core_subset.json results/phase1/vlen_*/build_receipt.json results/phase1/vlen_*/receipts/*.json`.

