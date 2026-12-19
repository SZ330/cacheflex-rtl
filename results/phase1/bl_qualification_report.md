# Phase 1 — BL (SZ330 Ocelot) RVV qualification in Verilator

Generated 2026-12-19T06:26:54+00:00 by `experiments/phase1_bl_qual/scripts/make_report.py`.

Sources: parent `fc9798de327cd583f4e161bcc1e29ca8e4589555`, Chipyard `0e7b02473accdf99ce06bf4e4b1036bcf86e6f78`, Ocelot (nested `generators/boom`) `419cb9491079f2362eb6d404791c2f588dc84243` — no Chipyard/Ocelot source modified.

## Per-width verdicts (ascending order, SYS-22)

| VLEN | vlenb | config | build | scalar | vcfg | traps | arith_int | arith_fp | strip | vmem | vload_lmul8 | vlse_directed | vstart | qualification |
|---:|---:|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 128 | 16 | `SmallBobcatV128Config` | PASS | PASS (gate 11/11, ext 0/0) | PASS (gate 7/7, ext 0/0) | PASS (gate 15/15, ext 0/2) | PASS (gate 340/340, ext 42/48) | PASS (gate 126/126, ext 6/6) | PASS (gate 70/70, ext 0/0) | PASS (gate 94/94, ext 0/0) | PASS (gate 62/62, ext 0/0) | FAIL (gate 30/38, ext 0/0) | diag: CORRUPT 21, HANG 24, OK 51 | **FAIL** |
| 256 | 32 | `SmallBobcatConfig` | PASS | PASS (gate 11/11, ext 0/0) | PASS (gate 7/7, ext 0/0) | PASS (gate 15/15, ext 0/2) | PASS (gate 340/340, ext 42/48) | PASS (gate 126/126, ext 6/6) | PASS (gate 70/70, ext 0/0) | PASS (gate 94/94, ext 0/0) | PASS (gate 62/62, ext 0/0) | FAIL (gate 30/38, ext 0/0) | diag: HANG 48, OK 88 | **FAIL** |
| 512 | 64 | `SmallBobcatV512Config` | PASS | PASS (gate 11/11, ext 0/0) | PASS (gate 7/7, ext 0/0) | PASS (gate 15/15, ext 0/2) | PASS (gate 340/340, ext 40/48) | PASS (gate 126/126, ext 6/6) | PASS (gate 70/70, ext 0/0) | PASS (gate 94/94, ext 0/0) | FAIL (gate 58/62, ext 0/0) | FAIL (gate 30/38, ext 0/0) | diag: HANG 88, OK 76 | **FAIL** |
| 1024 | 128 | `SmallBobcatV1024Config` | PASS | PASS (gate 11/11, ext 0/0) | PASS (gate 7/7, ext 0/0) | PASS (gate 15/15, ext 0/2) | PASS (gate 340/340, ext 36/48) | PASS (gate 126/126, ext 6/6) | PASS (gate 70/70, ext 0/0) | FAIL (gate 93/94, ext 0/0) | FAIL (gate 52/62, ext 0/0) | FAIL (gate 31/40, ext 0/0) | diag: HANG 96, OK 80 | **FAIL** |
| 2048 | 256 | `SmallBobcatV2048Config` | PASS | PASS (gate 11/11, ext 0/0) | PASS (gate 7/7, ext 0/0) | PASS (gate 15/15, ext 0/2) | PASS (gate 340/340, ext 26/48) | PASS (gate 126/126, ext 6/6) | PASS (gate 70/70, ext 0/0) | FAIL (gate 93/94, ext 0/0) | PASS (gate 62/62, ext 0/0) | FAIL (gate 35/50, ext 0/0) | diag: HANG 96, OK 80 | **FAIL** |

Gating tests: scalar, vcfg, traps, arith_int, arith_fp, strip and vmem (gate tier), plus the directed load checks vload_lmul8 and vlse_directed. Those two were added after vmem gate failures at 1024 and 2048 and run at every width. `ext` cases (integer divide/permute, FP divide/sqrt, optional-trap conformance) and the vstart probe are reported but do not gate the width.

## Gating failures

- VLEN=128 `vlse_directed`: FAIL
  - #17 vlse8 stride=-64 off=52 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
  - #25 vlse8 stride=-32 off=52 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
  - #27 vlse8 stride=-63 off=52 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
  - #29 vlse8 stride=-65 off=52 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
  - #31 vlse8 stride=-128 off=52 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
  - #33 vlse16 stride=-64 off=0 vl=8: 8 element(s) wrong [0..7]: 8 read zero, 0 = preceding prime load's data, 0 other
  - #35 vlse32 stride=-64 off=0 vl=4: 4 element(s) wrong [0..3]: 4 read zero, 0 = preceding prime load's data, 0 other
  - #37 vlse64 stride=-64 off=0 vl=2: 2 element(s) wrong [0..1]: 2 read zero, 0 = preceding prime load's data, 0 other
- VLEN=256 `vlse_directed`: FAIL
  - #17 vlse8 stride=-64 off=52 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other
  - #25 vlse8 stride=-32 off=52 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other
  - #27 vlse8 stride=-63 off=52 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other
  - #29 vlse8 stride=-65 off=52 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other
  - #31 vlse8 stride=-128 off=52 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other
  - #33 vlse16 stride=-64 off=0 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
  - #35 vlse32 stride=-64 off=0 vl=8: 8 element(s) wrong [0..7]: 8 read zero, 0 = preceding prime load's data, 0 other
  - #37 vlse64 stride=-64 off=0 vl=4: 4 element(s) wrong [0..3]: 4 read zero, 0 = preceding prime load's data, 0 other
- VLEN=512 `vload_lmul8`: FAIL
  - #4 vle8 m8 v8 off=2 vl=512 rb=vs8r: v13: 6 B wrong from byte 0 (got 01060f141d2207a5 exp 53f18f2dcb6907a5); v14: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v15: 6 B wrong from byte 0 (got 80878e959ca307a5 exp 53f18f2dcb6907a5)
  - #5 vle8 m8 v8 off=2 vl=512 rb=vse8 per register: v13: 6 B wrong from byte 0 (got 01060f141d2207a5 exp 53f18f2dcb6907a5); v14: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v15: 6 B wrong from byte 0 (got 80878e959ca307a5 exp 53f18f2dcb6907a5)
  - #6 vle8 m8 v8 off=2 vl=511 rb=vs8r: v13: 6 B wrong from byte 0 (got 01060f141d2207a5 exp 53f18f2dcb6907a5); v14: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v15: 6 B wrong from byte 0 (got 80878e959ca307a5 exp 53f18f2dcb6907a5)
  - #7 vle8 m8 v8 off=2 vl=511 rb=vse8 per register: v13: 6 B wrong from byte 0 (got 01060f141d2207a5 exp 53f18f2dcb6907a5); v14: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v15: 6 B wrong from byte 0 (got 80878e959ca307a5 exp 53f18f2dcb6907a5)
- VLEN=512 `vlse_directed`: FAIL
  - #17 vlse8 stride=-64 off=52 vl=64: 64 element(s) wrong [0..63]: 64 read zero, 0 = preceding prime load's data, 0 other
  - #25 vlse8 stride=-32 off=52 vl=64: 64 element(s) wrong [0..63]: 64 read zero, 0 = preceding prime load's data, 0 other
  - #27 vlse8 stride=-63 off=52 vl=64: 64 element(s) wrong [0..63]: 64 read zero, 0 = preceding prime load's data, 0 other
  - #29 vlse8 stride=-65 off=52 vl=64: 64 element(s) wrong [0..63]: 64 read zero, 0 = preceding prime load's data, 0 other
  - #31 vlse8 stride=-128 off=52 vl=64: 64 element(s) wrong [0..63]: 64 read zero, 0 = preceding prime load's data, 0 other
  - #33 vlse16 stride=-64 off=0 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other
  - #35 vlse32 stride=-64 off=0 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
  - #37 vlse64 stride=-64 off=0 vl=8: 8 element(s) wrong [0..7]: 8 read zero, 0 = preceding prime load's data, 0 other
- VLEN=1024 `vmem`: FAIL
  - #10 vle e16 m8 vl=512  stride=0: elem 320: got 0xd73e allowed ['0x5e42']; elem 321: got 0x2d73 allowed ['0x36aa']; elem 322: got 0x8f83 allowed ['0x9c88']
- VLEN=1024 `vload_lmul8`: FAIL
  - #4 vle8 m8 v8 off=2 vl=1024 rb=vs8r: v11: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v12: 6 B wrong from byte 0 (got c7c0c9d2dbe4c462 exp 10ae4cea8826c462); v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462)
  - #5 vle8 m8 v8 off=2 vl=1024 rb=vse8 per register: v11: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v12: 6 B wrong from byte 0 (got c7c0c9d2dbe4c462 exp 10ae4cea8826c462); v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462)
  - #6 vle8 m8 v8 off=2 vl=1023 rb=vs8r: v11: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v12: 6 B wrong from byte 0 (got c7c0c9d2dbe4c462 exp 10ae4cea8826c462); v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462)
  - #7 vle8 m8 v8 off=2 vl=1023 rb=vse8 per register: v11: 6 B wrong from byte 0 (got 40474e555c638725 exp d3710fad4be98725); v12: 6 B wrong from byte 0 (got c7c0c9d2dbe4c462 exp 10ae4cea8826c462); v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462)
  - #20 vle16 m8 v8 off=2 vl=512 rb=vs8r: v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462); v14: 6 B wrong from byte 0 (got c5c2cbd0d9e6019f exp 4deb8927c563019f); v15: 6 B wrong from byte 0 (got 44434a515867019f exp 4deb8927c563019f)
  - #21 vle16 m8 v8 off=2 vl=512 rb=vse8 per register: v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462); v14: 6 B wrong from byte 0 (got c5c2cbd0d9e6019f exp 4deb8927c563019f); v15: 6 B wrong from byte 0 (got 44434a515867019f exp 4deb8927c563019f)
  - #22 vle16 m8 v8 off=2 vl=511 rb=vs8r: v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462); v14: 6 B wrong from byte 0 (got c5c2cbd0d9e6019f exp 4deb8927c563019f); v15: 6 B wrong from byte 0 (got 44434a515867019f exp 4deb8927c563019f)
  - #23 vle16 m8 v8 off=2 vl=511 rb=vse8 per register: v13: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462); v14: 6 B wrong from byte 0 (got c5c2cbd0d9e6019f exp 4deb8927c563019f); v15: 6 B wrong from byte 0 (got 44434a515867019f exp 4deb8927c563019f)
  - #56 vle16 m8 v16 off=2 vl=512 rb=vs8r: v21: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462); v22: 6 B wrong from byte 0 (got c5c2cbd0d9e6019f exp 4deb8927c563019f); v23: 6 B wrong from byte 0 (got 44434a515867019f exp 4deb8927c563019f)
  - #59 vle16 m8 v16 off=2 vl=512 rb=vse8 per register: v21: 6 B wrong from byte 0 (got 464148535a65c462 exp 10ae4cea8826c462); v22: 6 B wrong from byte 0 (got c5c2cbd0d9e6019f exp 4deb8927c563019f); v23: 6 B wrong from byte 0 (got 44434a515867019f exp 4deb8927c563019f)
- VLEN=1024 `vlse_directed`: FAIL
  - #13 vlse8 stride=-4 off=52 vl=128: 64 element(s) wrong [64..127]: 0 read zero, 0 = preceding prime load's data, 64 other
  - #17 vlse8 stride=-64 off=52 vl=128: 128 element(s) wrong [0..127]: 128 read zero, 0 = preceding prime load's data, 0 other
  - #27 vlse8 stride=-32 off=52 vl=128: 128 element(s) wrong [0..127]: 128 read zero, 0 = preceding prime load's data, 0 other
  - #29 vlse8 stride=-63 off=52 vl=128: 128 element(s) wrong [0..127]: 128 read zero, 0 = preceding prime load's data, 0 other
  - #31 vlse8 stride=-65 off=52 vl=128: 127 element(s) wrong [0..127]: 127 read zero, 0 = preceding prime load's data, 0 other
  - #33 vlse8 stride=-128 off=52 vl=128: 128 element(s) wrong [0..127]: 128 read zero, 0 = preceding prime load's data, 0 other
  - #35 vlse16 stride=-64 off=0 vl=64: 64 element(s) wrong [0..63]: 64 read zero, 0 = preceding prime load's data, 0 other
  - #37 vlse32 stride=-64 off=0 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other
  - #39 vlse64 stride=-64 off=0 vl=16: 16 element(s) wrong [0..15]: 16 read zero, 0 = preceding prime load's data, 0 other
- VLEN=2048 `vmem`: FAIL
  - #34 vlse e8 m1 vl=256  stride=-2: elem 131: got 0x3f allowed ['0xcb']; elem 132: got 0xd8 allowed ['0x92']; elem 133: got 0x9 allowed ['0x8']
- VLEN=2048 `vlse_directed`: FAIL
  - #0 vlse8 stride=-2 off=52 vl=256: 123 element(s) wrong [131..255]: 123 read zero, 0 = preceding prime load's data, 0 other
  - #3 vlse8 stride=-2 off=52 vl=256: 123 element(s) wrong [131..255]: 123 read zero, 0 = preceding prime load's data, 0 other
  - #5 vlse8 stride=-2 off=52 vl=256: 125 element(s) wrong [131..255]: 0 read zero, 125 = preceding prime load's data, 0 other
  - #13 vlse8 stride=-4 off=52 vl=256: 190 element(s) wrong [66..255]: 0 read zero, 0 = preceding prime load's data, 190 other
  - #17 vlse8 stride=-64 off=52 vl=256: 256 element(s) wrong [0..255]: 256 read zero, 0 = preceding prime load's data, 0 other
  - #29 vlse8 stride=-2 off=52 vl=132: 1 element(s) wrong [131..131]: 1 read zero, 0 = preceding prime load's data, 0 other
  - #31 vlse8 stride=-2 off=52 vl=192: 61 element(s) wrong [131..191]: 2 read zero, 0 = preceding prime load's data, 59 other
  - #33 vlse8 stride=-2 off=0 vl=256: 125 element(s) wrong [129..255]: 123 read zero, 0 = preceding prime load's data, 2 other
  - #37 vlse8 stride=-32 off=52 vl=256: 254 element(s) wrong [0..255]: 254 read zero, 0 = preceding prime load's data, 0 other
  - #39 vlse8 stride=-63 off=52 vl=256: 256 element(s) wrong [0..255]: 256 read zero, 0 = preceding prime load's data, 0 other
  - #41 vlse8 stride=-65 off=52 vl=256: 255 element(s) wrong [0..255]: 255 read zero, 0 = preceding prime load's data, 0 other
  - #43 vlse8 stride=-128 off=52 vl=256: 254 element(s) wrong [0..255]: 254 read zero, 0 = preceding prime load's data, 0 other
  - #45 vlse16 stride=-64 off=0 vl=128: 128 element(s) wrong [0..127]: 128 read zero, 0 = preceding prime load's data, 0 other
  - #47 vlse32 stride=-64 off=0 vl=64: 64 element(s) wrong [0..63]: 64 read zero, 0 = preceding prime load's data, 0 other
  - #49 vlse64 stride=-64 off=0 vl=32: 32 element(s) wrong [0..31]: 32 read zero, 0 = preceding prime load's data, 0 other

### Root cause: unit-stride load into the upper registers of an LMUL=8 group

Found by vmem gate case 10 at VLEN=1024 (`vle16.v` e16 m8 vl=512, source 2 B past a 64 B line): the first
6 B of v13, v14 and v15 kept their previous contents. The failure is deterministic: it reproduces
bit-identically from a cold start at case 10 and in a full rerun (`logs/diag_vmem10_{cold,rerun}.log`).
`scripts/diag_lmul8.py` (`tests/diag_lmul8.c`, results in `vlen_N/diag_lmul8.json`) isolates it:

- **Load side, not store side.** Per-register `vse8.v` readback shows the same bytes as `vs8r.v`.
- **Trigger: base address not 8-byte aligned.** Line offset 2 fails; offsets 0, 8 and 64 are clean at
  every EEW.
- **Seen only with LMUL=8 and vl > 256.** The registers whose first element index is ≥ 320 lose their
  first `8 - (base mod 8)` bytes, which keep their old value:
  - e8 m8 at 512: v13–v15;
  - e8 m8 at 1024: v11–v15;
  - e16 m8 at 1024: v13–v15, or v21–v23 for a v16 group.
- **Not seen in these cases.** vl = VLMAX−1 gives the same result as VLMAX. An e8 **m4** group with
  vl = 512 at 1024 (v15 starts at element 384) is clean, as are 128/256, where vl ≤ 256.
- **Width-specific: VLEN=2048 is clean.** All 62 records pass at 2048, including e8 m8 at vl = 2048 and
  e16 m8 at vl = 1024 from line offset 2. So the defect depends on the 512/1024 build parameters
  (lane count / OVI beat width), not on the RVV-visible vl alone.
- **Where the suite stood.** The 512 suite's random cases never hit this case and the directed check
  catches it. 1024's vmem#10 hit it.
- **Not root-caused in RTL.** The location in the Ocelot OVI load-data/sequence path (element index or
  partial-beat handling) is still open; that is Phase-2 work.

This is a gating load-correctness defect at VLEN 512 and 1024. The regression is `diag_lmul8.py`.

### Root cause: strided loads with a negative stride (every width)

Found by vmem gate case 34 at VLEN=2048 (`vlse8.v` vl=256, stride −2): elements 131–255 held the data
that case 32 (`vlse8.v`, stride +64, two instructions earlier) had loaded at the same indices.
`scripts/diag_vlse.py` (`tests/diag_vlse.c`, results in `vlen_N/diag_vlse.json`) runs every target after a
stride-64 "prime" load and reproduces the failure deterministically, including from a cold start:

- **|stride| ≥ 32 B, negative:** every element reads **zero** at every width. Covered: e8 at −32/−63/
  −64/−65/−128, and e16/e32/e64 at −64.
- **Small negative strides:** only elements more than about 256 B below the base go wrong, so the bad
  region begins mid-line. Seen at 2048 with stride −2 (from element 131, or 129 with a line-aligned base)
  and at 1024/2048 with stride −4 (from element 64/66). Those elements read zeros or stale load-buffer
  data. At 128–512, e8 m1 never spans more than 256 B with these strides.
- **Clean:** positive strides +1/2/4/64 at every width; e16 at stride −4; strided stores (`vsse`),
  including negative strides, in the vmem suite.
- **Why the suite missed it at 128–1024:** its negative-stride cases (−2/−8/−16) stayed inside the
  256 B window. The directed check catches the defect at every width.
- **Not root-caused in RTL.** Likely in the negative-stride address/sequence handling of the Ocelot
  strided-load path (VGen/OVI); still open, Phase-2 work.

This is a gating load-correctness defect at every width. The regression is `diag_vlse.py`.

## Build (elaboration → Verilog → Verilator → C++)

| VLEN | elab s | verilog s | verilate s | compile s | simulator SHA-256 | Verilog tree SHA-256 |
|---:|---:|---:|---:|---:|---|---|
| 128 | 248.8 | 341.6 | 63.7 | 196.1 | `c723681ce05a09b7…` | `d353c9820d65c0ce…` |
| 256 | 52.4 | 223.7 | 78.4 | 220.8 | `70e4f711de9de84e…` | `97b8dfd5f24954b1…` |
| 512 | 51.4 | 233.7 | 76.5 | 240.5 | `588450bae5ba5364…` | `e5d383b73ecd6826…` |
| 1024 | 31.3 | 147.5 | 75.1 | 220.7 | `aa0ba06d6a4c6446…` | `35ec5dc89b4f9cb6…` |
| 2048 | 31.4 | 148.5 | 107.5 | 369.5 | `de92247788d8e2b9…` | `fe3693d25dca1918…` |

Elaboration at 256+ reuses the Chipyard classes sbt compiled during the first (VLEN=128) build; 128's elab time includes that Scala compile.

## Findings (non-gating `ext` failures, RTL assertions)

### VLEN=128

- `traps` #6 vfadd.vv at SEW=8 (reserved FP width): 0 traps (expected 1)
- `traps` #16 misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `arith_int` #340 vdiv.vv e8 m1 vl=16 tu/mu: elem 0: got 0x1 allowed ['0x0']; elem 2: got 0x0 allowed ['0x22']
- `arith_int` #341 vdiv.vv e8 m2 vl=32 tu/mu: elem 2: got 0x32 allowed ['0xde']; elem 3: got 0x0 allowed ['0x1']
- `arith_int` #342 vdiv.vv e8 m2 vl=15 masked ta/ma: elem 6: got 0x1 allowed ['0x0']; elem 8: got 0x2 allowed ['0x0']
- `arith_int` #352 vrem.vv e8 m1 vl=16 tu/mu: elem 1: got 0x6f allowed ['0x2b']; elem 2: got 0x75 allowed ['0x2d']
- `arith_int` #353 vrem.vv e8 m2 vl=32 tu/mu: elem 0: got 0x6c allowed ['0x26']; elem 3: got 0x4a allowed ['0xb']
- `arith_int` #354 vrem.vv e8 m1 vl=5 masked ta/mu: elem 0: got 0x20 allowed ['0xc2']; elem 2: got 0x5e allowed ['0xde']
- RTL assertion: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=256

- `traps` #6 vfadd.vv at SEW=8 (reserved FP width): 0 traps (expected 1)
- `traps` #16 misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `arith_int` #340 vdiv.vv e8 m1 vl=32 tu/mu: elem 2: got 0x1 allowed ['0x0']; elem 3: got 0x0 allowed ['0x1']
- `arith_int` #341 vdiv.vv e8 m2 vl=64 tu/mu: elem 1: got 0x2 allowed ['0x0']; elem 2: got 0x4 allowed ['0xfd']
- `arith_int` #348 vdivu.vv e8 m4 vl=14 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #352 vrem.vv e8 m1 vl=32 tu/mu: elem 1: got 0x3c allowed ['0xb5']; elem 3: got 0xc allowed ['0xf4']
- `arith_int` #353 vrem.vv e8 m2 vl=64 tu/mu: elem 0: got 0x3b allowed ['0xdb']; elem 1: got 0x4c allowed ['0xb5']
- `arith_int` #354 vrem.vv e8 m2 vl=57 masked ta/mu: elem 5: got 0x83 allowed ['0xe7']; elem 7: got 0x8f allowed ['0xfd']
- RTL assertion: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=512

- `traps` #6 vfadd.vv at SEW=8 (reserved FP width): 0 traps (expected 1)
- `traps` #16 misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `arith_int` #340 vdiv.vv e8 m1 vl=64 tu/mu: elem 2: got 0x0 allowed ['0xff']; elem 6: got 0x0 allowed ['0xdc']
- `arith_int` #341 vdiv.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #342 vdiv.vv e8 m4 vl=162 tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #347 vdivu.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #348 vdivu.vv e8 m2 vl=10 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #352 vrem.vv e8 m1 vl=64 tu/mu: elem 0: got 0x28 allowed ['0xd9']; elem 2: got 0x53 allowed ['0x14']
- `arith_int` #353 vrem.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #359 vremu.vv e8 m2 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- RTL assertion: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=1024

- `traps` #6 vfadd.vv at SEW=8 (reserved FP width): 0 traps (expected 1)
- `traps` #16 misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `arith_int` #340 vdiv.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #341 vdiv.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #342 vdiv.vv e8 mf2 vl=13 masked tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #346 vdivu.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #347 vdivu.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #348 vdivu.vv e8 m2 vl=228 masked ta/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #352 vrem.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #353 vrem.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #354 vrem.vv e8 m4 vl=138 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #358 vremu.vv e8 m1 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #359 vremu.vv e8 m2 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #360 vremu.vv e8 m4 vl=350 ta/ma: HANG: pipeline wedged during this case (re-launched past it)
- RTL assertion: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

### VLEN=2048

- `traps` #6 vfadd.vv at SEW=8 (reserved FP width): 0 traps (expected 1)
- `traps` #16 misaligned vle32 (handle or trap mcause 4/5): RTL assertion failed while this probe ran
- `arith_int` #340 vdiv.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #341 vdiv.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #342 vdiv.vv e8 m1 vl=158 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #344 vdiv.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #346 vdivu.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #347 vdivu.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #348 vdivu.vv e8 m4 vl=114 masked tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #350 vdivu.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #352 vrem.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #353 vrem.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #354 vrem.vv e8 m2 vl=16 masked tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #356 vrem.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #357 vrem.vv e64 m4 vl=87 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #358 vremu.vv e8 m1 vl=256 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #359 vremu.vv e8 m2 vl=512 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #360 vremu.vv e8 m2 vl=106 masked ta/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #362 vremu.vv e64 m4 vl=128 tu/mu: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #363 vremu.vv e64 m4 vl=100 masked tu/ma: HANG: pipeline wedged during this case (re-launched past it)
- `arith_int` #365 vslideup.vx e8 m2 vl=512 tu/mu: elem 363: got 0xba allowed ['0x20']; elem 364: got 0x2 allowed ['0x2d']
- `arith_int` #366 vslideup.vx e8 m4 vl=959 masked tu/mu: elem 833: got 0xb4 allowed ['0xe6']; elem 840: got 0xfe allowed ['0x10']
- `arith_int` #371 vslidedown.vx e8 m2 vl=512 tu/mu: elem 256: got 0x7f allowed ['0x92']; elem 257: got 0xfe allowed ['0x16']
- `arith_int` #377 vrgather.vv e8 m2 vl=512 tu/mu: elem 256: got 0x7a allowed ['0xe9']; elem 257: got 0x80 allowed ['0x1d']
- RTL assertion: `BoomCore.sv:1505 assert__assert_13 @[Counters.scala:50:31, core.scala:1479:{10,11,30}]`
- RTL assertion: `LoadGen.sv:870 assert__assert_15 @[loadgen.scala:298:{11,12}]`

## vstart ≠ 0 diagnostic probe (Phase-2 evidence)

### VLEN=128

| kind | SEW | LMUL | vstart | byte offset | ≥32 B | outcome | detail |
|---|---:|---|---:|---:|---|---|---|
| vse | 8 | 1 | 1 | 1 | no | OK |  |
| vse | 8 | 1 | 15 | 15 | no | OK |  |
| vse | 8 | 2 | 1 | 1 | no | OK |  |
| vse | 8 | 2 | 16 | 16 | no | CORRUPT | 16 byte(s) differ (first +16, 0 below vstart) |
| vse | 8 | 2 | 31 | 31 | no | CORRUPT | 1 byte(s) differ (first +31, 0 below vstart) |
| vse | 8 | 4 | 1 | 1 | no | OK |  |
| vse | 8 | 4 | 16 | 16 | no | CORRUPT | 48 byte(s) differ (first +16, 0 below vstart) |
| vse | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 63 | 63 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 1 | 2 | no | OK |  |
| vse | 16 | 1 | 7 | 14 | no | OK |  |
| vse | 16 | 2 | 1 | 2 | no | OK |  |
| vse | 16 | 2 | 8 | 16 | no | CORRUPT | 16 byte(s) differ (first +16, 0 below vstart) |
| vse | 16 | 2 | 15 | 30 | no | CORRUPT | 2 byte(s) differ (first +30, 0 below vstart) |
| vse | 16 | 4 | 1 | 2 | no | OK |  |
| vse | 16 | 4 | 8 | 16 | no | CORRUPT | 48 byte(s) differ (first +16, 0 below vstart) |
| vse | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 31 | 62 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 1 | 4 | no | OK |  |
| vse | 32 | 1 | 3 | 12 | no | OK |  |
| vse | 32 | 2 | 1 | 4 | no | OK |  |
| vse | 32 | 2 | 4 | 16 | no | CORRUPT | 16 byte(s) differ (first +16, 0 below vstart) |
| vse | 32 | 2 | 7 | 28 | no | CORRUPT | 4 byte(s) differ (first +28, 0 below vstart) |
| vse | 32 | 4 | 1 | 4 | no | OK |  |
| vse | 32 | 4 | 4 | 16 | no | CORRUPT | 48 byte(s) differ (first +16, 0 below vstart) |
| vse | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 15 | 60 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 1 | 8 | no | OK |  |
| vse | 64 | 2 | 1 | 8 | no | OK |  |
| vse | 64 | 2 | 2 | 16 | no | CORRUPT | 16 byte(s) differ (first +16, 0 below vstart) |
| vse | 64 | 2 | 3 | 24 | no | CORRUPT | 8 byte(s) differ (first +24, 0 below vstart) |
| vse | 64 | 4 | 1 | 8 | no | OK |  |
| vse | 64 | 4 | 2 | 16 | no | CORRUPT | 48 byte(s) differ (first +16, 0 below vstart) |
| vse | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 7 | 56 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 1 | 1 | no | OK |  |
| vse_m | 8 | 1 | 15 | 15 | no | OK |  |
| vse_m | 8 | 2 | 1 | 1 | no | OK |  |
| vse_m | 8 | 2 | 16 | 16 | no | CORRUPT | 8 byte(s) differ (first +16, 0 below vstart) |
| vse_m | 8 | 2 | 31 | 31 | no | CORRUPT | 1 byte(s) differ (first +31, 0 below vstart) |
| vse_m | 8 | 4 | 1 | 1 | no | OK |  |
| vse_m | 8 | 4 | 16 | 16 | no | CORRUPT | 23 byte(s) differ (first +16, 0 below vstart) |
| vse_m | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 63 | 63 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 1 | 2 | no | OK |  |
| vse_m | 16 | 1 | 7 | 14 | no | OK |  |
| vse_m | 16 | 2 | 1 | 2 | no | OK |  |
| vse_m | 16 | 2 | 8 | 16 | no | CORRUPT | 14 byte(s) differ (first +16, 0 below vstart) |
| vse_m | 16 | 2 | 15 | 30 | no | CORRUPT | 2 byte(s) differ (first +30, 0 below vstart) |
| vse_m | 16 | 4 | 1 | 2 | no | OK |  |
| vse_m | 16 | 4 | 8 | 16 | no | CORRUPT | 30 byte(s) differ (first +16, 0 below vstart) |
| vse_m | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 31 | 62 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 1 | 4 | no | OK |  |
| vse_m | 32 | 1 | 3 | 12 | no | OK |  |
| vse_m | 32 | 2 | 1 | 4 | no | OK |  |
| vse_m | 32 | 2 | 4 | 16 | no | CORRUPT | 8 byte(s) differ (first +16, 0 below vstart) |
| vse_m | 32 | 2 | 7 | 28 | no | OK |  |
| vse_m | 32 | 4 | 1 | 4 | no | OK |  |
| vse_m | 32 | 4 | 4 | 16 | no | CORRUPT | 36 byte(s) differ (first +16, 0 below vstart) |
| vse_m | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 15 | 60 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 1 | 8 | no | OK |  |
| vse_m | 64 | 2 | 1 | 8 | no | OK |  |
| vse_m | 64 | 2 | 2 | 16 | no | OK |  |
| vse_m | 64 | 2 | 3 | 24 | no | OK |  |
| vse_m | 64 | 4 | 1 | 8 | no | OK |  |
| vse_m | 64 | 4 | 2 | 16 | no | CORRUPT | 16 byte(s) differ (first +32, 0 below vstart) |
| vse_m | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 7 | 56 | yes | HANG | no forward progress within the watchdog window |
| vle | 8 | 1 | 1 | 1 | no | OK |  |
| vle | 8 | 1 | 15 | 15 | no | OK |  |
| vle | 8 | 4 | 1 | 1 | no | OK |  |
| vle | 8 | 4 | 32 | 32 | yes | OK |  |
| vle | 8 | 4 | 63 | 63 | yes | OK |  |
| vle | 64 | 1 | 1 | 8 | no | OK |  |
| vle | 64 | 4 | 1 | 8 | no | OK |  |
| vle | 64 | 4 | 4 | 32 | yes | OK |  |
| vle | 64 | 4 | 7 | 56 | yes | OK |  |
| vadd | 8 | 1 | 1 | 1 | no | OK |  |
| vadd | 8 | 1 | 15 | 15 | no | OK |  |
| vadd | 8 | 4 | 1 | 1 | no | OK |  |
| vadd | 8 | 4 | 32 | 32 | yes | OK |  |
| vadd | 8 | 4 | 63 | 63 | yes | OK |  |
| vadd | 64 | 1 | 1 | 8 | no | OK |  |
| vadd | 64 | 4 | 1 | 8 | no | OK |  |
| vadd | 64 | 4 | 4 | 32 | yes | OK |  |
| vadd | 64 | 4 | 7 | 56 | yes | OK |  |

### VLEN=256

| kind | SEW | LMUL | vstart | byte offset | ≥32 B | outcome | detail |
|---|---:|---|---:|---:|---|---|---|
| vse | 8 | 1 | 1 | 1 | no | OK |  |
| vse | 8 | 1 | 16 | 16 | no | OK |  |
| vse | 8 | 1 | 31 | 31 | no | OK |  |
| vse | 8 | 2 | 1 | 1 | no | OK |  |
| vse | 8 | 2 | 16 | 16 | no | OK |  |
| vse | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 63 | 63 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 1 | 1 | no | OK |  |
| vse | 8 | 4 | 16 | 16 | no | OK |  |
| vse | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 64 | 64 | yes | OK |  |
| vse | 8 | 4 | 127 | 127 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 1 | 2 | no | OK |  |
| vse | 16 | 1 | 8 | 16 | no | OK |  |
| vse | 16 | 1 | 15 | 30 | no | OK |  |
| vse | 16 | 2 | 1 | 2 | no | OK |  |
| vse | 16 | 2 | 8 | 16 | no | OK |  |
| vse | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 31 | 62 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 1 | 2 | no | OK |  |
| vse | 16 | 4 | 8 | 16 | no | OK |  |
| vse | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 32 | 64 | yes | OK |  |
| vse | 16 | 4 | 63 | 126 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 1 | 4 | no | OK |  |
| vse | 32 | 1 | 4 | 16 | no | OK |  |
| vse | 32 | 1 | 7 | 28 | no | OK |  |
| vse | 32 | 2 | 1 | 4 | no | OK |  |
| vse | 32 | 2 | 4 | 16 | no | OK |  |
| vse | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 15 | 60 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 1 | 4 | no | OK |  |
| vse | 32 | 4 | 4 | 16 | no | OK |  |
| vse | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 16 | 64 | yes | OK |  |
| vse | 32 | 4 | 31 | 124 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 1 | 8 | no | OK |  |
| vse | 64 | 1 | 2 | 16 | no | OK |  |
| vse | 64 | 1 | 3 | 24 | no | OK |  |
| vse | 64 | 2 | 1 | 8 | no | OK |  |
| vse | 64 | 2 | 2 | 16 | no | OK |  |
| vse | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 7 | 56 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 1 | 8 | no | OK |  |
| vse | 64 | 4 | 2 | 16 | no | OK |  |
| vse | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 8 | 64 | yes | OK |  |
| vse | 64 | 4 | 15 | 120 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 1 | 1 | no | OK |  |
| vse_m | 8 | 1 | 16 | 16 | no | OK |  |
| vse_m | 8 | 1 | 31 | 31 | no | OK |  |
| vse_m | 8 | 2 | 1 | 1 | no | OK |  |
| vse_m | 8 | 2 | 16 | 16 | no | OK |  |
| vse_m | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 63 | 63 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 1 | 1 | no | OK |  |
| vse_m | 8 | 4 | 16 | 16 | no | OK |  |
| vse_m | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 64 | 64 | yes | OK |  |
| vse_m | 8 | 4 | 127 | 127 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 1 | 2 | no | OK |  |
| vse_m | 16 | 1 | 8 | 16 | no | OK |  |
| vse_m | 16 | 1 | 15 | 30 | no | OK |  |
| vse_m | 16 | 2 | 1 | 2 | no | OK |  |
| vse_m | 16 | 2 | 8 | 16 | no | OK |  |
| vse_m | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 31 | 62 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 1 | 2 | no | OK |  |
| vse_m | 16 | 4 | 8 | 16 | no | OK |  |
| vse_m | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 32 | 64 | yes | OK |  |
| vse_m | 16 | 4 | 63 | 126 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 1 | 4 | no | OK |  |
| vse_m | 32 | 1 | 4 | 16 | no | OK |  |
| vse_m | 32 | 1 | 7 | 28 | no | OK |  |
| vse_m | 32 | 2 | 1 | 4 | no | OK |  |
| vse_m | 32 | 2 | 4 | 16 | no | OK |  |
| vse_m | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 15 | 60 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 1 | 4 | no | OK |  |
| vse_m | 32 | 4 | 4 | 16 | no | OK |  |
| vse_m | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 16 | 64 | yes | OK |  |
| vse_m | 32 | 4 | 31 | 124 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 1 | 8 | no | OK |  |
| vse_m | 64 | 1 | 2 | 16 | no | OK |  |
| vse_m | 64 | 1 | 3 | 24 | no | OK |  |
| vse_m | 64 | 2 | 1 | 8 | no | OK |  |
| vse_m | 64 | 2 | 2 | 16 | no | OK |  |
| vse_m | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 7 | 56 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 1 | 8 | no | OK |  |
| vse_m | 64 | 4 | 2 | 16 | no | OK |  |
| vse_m | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 8 | 64 | yes | OK |  |
| vse_m | 64 | 4 | 15 | 120 | yes | HANG | no forward progress within the watchdog window |
| vle | 8 | 1 | 1 | 1 | no | OK |  |
| vle | 8 | 1 | 31 | 31 | no | OK |  |
| vle | 8 | 4 | 1 | 1 | no | OK |  |
| vle | 8 | 4 | 32 | 32 | yes | OK |  |
| vle | 8 | 4 | 64 | 64 | yes | OK |  |
| vle | 8 | 4 | 127 | 127 | yes | OK |  |
| vle | 64 | 1 | 1 | 8 | no | OK |  |
| vle | 64 | 1 | 3 | 24 | no | OK |  |
| vle | 64 | 4 | 1 | 8 | no | OK |  |
| vle | 64 | 4 | 4 | 32 | yes | OK |  |
| vle | 64 | 4 | 8 | 64 | yes | OK |  |
| vle | 64 | 4 | 15 | 120 | yes | OK |  |
| vadd | 8 | 1 | 1 | 1 | no | OK |  |
| vadd | 8 | 1 | 31 | 31 | no | OK |  |
| vadd | 8 | 4 | 1 | 1 | no | OK |  |
| vadd | 8 | 4 | 32 | 32 | yes | OK |  |
| vadd | 8 | 4 | 64 | 64 | yes | OK |  |
| vadd | 8 | 4 | 127 | 127 | yes | OK |  |
| vadd | 64 | 1 | 1 | 8 | no | OK |  |
| vadd | 64 | 1 | 3 | 24 | no | OK |  |
| vadd | 64 | 4 | 1 | 8 | no | OK |  |
| vadd | 64 | 4 | 4 | 32 | yes | OK |  |
| vadd | 64 | 4 | 8 | 64 | yes | OK |  |
| vadd | 64 | 4 | 15 | 120 | yes | OK |  |

### VLEN=512

| kind | SEW | LMUL | vstart | byte offset | ≥32 B | outcome | detail |
|---|---:|---|---:|---:|---|---|---|
| vse | 8 | 1 | 1 | 1 | no | OK |  |
| vse | 8 | 1 | 16 | 16 | no | OK |  |
| vse | 8 | 1 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 63 | 63 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 1 | 1 | no | OK |  |
| vse | 8 | 2 | 16 | 16 | no | OK |  |
| vse | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 127 | 127 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 1 | 1 | no | OK |  |
| vse | 8 | 4 | 16 | 16 | no | OK |  |
| vse | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 255 | 255 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 1 | 2 | no | OK |  |
| vse | 16 | 1 | 8 | 16 | no | OK |  |
| vse | 16 | 1 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 31 | 62 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 1 | 2 | no | OK |  |
| vse | 16 | 2 | 8 | 16 | no | OK |  |
| vse | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 63 | 126 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 1 | 2 | no | OK |  |
| vse | 16 | 4 | 8 | 16 | no | OK |  |
| vse | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 127 | 254 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 1 | 4 | no | OK |  |
| vse | 32 | 1 | 4 | 16 | no | OK |  |
| vse | 32 | 1 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 15 | 60 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 1 | 4 | no | OK |  |
| vse | 32 | 2 | 4 | 16 | no | OK |  |
| vse | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 31 | 124 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 1 | 4 | no | OK |  |
| vse | 32 | 4 | 4 | 16 | no | OK |  |
| vse | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 63 | 252 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 1 | 8 | no | OK |  |
| vse | 64 | 1 | 2 | 16 | no | OK |  |
| vse | 64 | 1 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 7 | 56 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 1 | 8 | no | OK |  |
| vse | 64 | 2 | 2 | 16 | no | OK |  |
| vse | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 15 | 120 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 1 | 8 | no | OK |  |
| vse | 64 | 4 | 2 | 16 | no | OK |  |
| vse | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 31 | 248 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 1 | 1 | no | OK |  |
| vse_m | 8 | 1 | 16 | 16 | no | OK |  |
| vse_m | 8 | 1 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 63 | 63 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 1 | 1 | no | OK |  |
| vse_m | 8 | 2 | 16 | 16 | no | OK |  |
| vse_m | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 127 | 127 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 1 | 1 | no | OK |  |
| vse_m | 8 | 4 | 16 | 16 | no | OK |  |
| vse_m | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 255 | 255 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 1 | 2 | no | OK |  |
| vse_m | 16 | 1 | 8 | 16 | no | OK |  |
| vse_m | 16 | 1 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 31 | 62 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 1 | 2 | no | OK |  |
| vse_m | 16 | 2 | 8 | 16 | no | OK |  |
| vse_m | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 63 | 126 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 1 | 2 | no | OK |  |
| vse_m | 16 | 4 | 8 | 16 | no | OK |  |
| vse_m | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 127 | 254 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 1 | 4 | no | OK |  |
| vse_m | 32 | 1 | 4 | 16 | no | OK |  |
| vse_m | 32 | 1 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 15 | 60 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 1 | 4 | no | OK |  |
| vse_m | 32 | 2 | 4 | 16 | no | OK |  |
| vse_m | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 31 | 124 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 1 | 4 | no | OK |  |
| vse_m | 32 | 4 | 4 | 16 | no | OK |  |
| vse_m | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 63 | 252 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 1 | 8 | no | OK |  |
| vse_m | 64 | 1 | 2 | 16 | no | OK |  |
| vse_m | 64 | 1 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 7 | 56 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 1 | 8 | no | OK |  |
| vse_m | 64 | 2 | 2 | 16 | no | OK |  |
| vse_m | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 15 | 120 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 1 | 8 | no | OK |  |
| vse_m | 64 | 4 | 2 | 16 | no | OK |  |
| vse_m | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 31 | 248 | yes | HANG | no forward progress within the watchdog window |
| vle | 8 | 1 | 1 | 1 | no | OK |  |
| vle | 8 | 1 | 32 | 32 | yes | OK |  |
| vle | 8 | 1 | 63 | 63 | yes | OK |  |
| vle | 8 | 4 | 1 | 1 | no | OK |  |
| vle | 8 | 4 | 32 | 32 | yes | OK |  |
| vle | 8 | 4 | 64 | 64 | yes | OK |  |
| vle | 8 | 4 | 255 | 255 | yes | OK |  |
| vle | 64 | 1 | 1 | 8 | no | OK |  |
| vle | 64 | 1 | 4 | 32 | yes | OK |  |
| vle | 64 | 1 | 7 | 56 | yes | OK |  |
| vle | 64 | 4 | 1 | 8 | no | OK |  |
| vle | 64 | 4 | 4 | 32 | yes | OK |  |
| vle | 64 | 4 | 8 | 64 | yes | OK |  |
| vle | 64 | 4 | 31 | 248 | yes | OK |  |
| vadd | 8 | 1 | 1 | 1 | no | OK |  |
| vadd | 8 | 1 | 32 | 32 | yes | OK |  |
| vadd | 8 | 1 | 63 | 63 | yes | OK |  |
| vadd | 8 | 4 | 1 | 1 | no | OK |  |
| vadd | 8 | 4 | 32 | 32 | yes | OK |  |
| vadd | 8 | 4 | 64 | 64 | yes | OK |  |
| vadd | 8 | 4 | 255 | 255 | yes | OK |  |
| vadd | 64 | 1 | 1 | 8 | no | OK |  |
| vadd | 64 | 1 | 4 | 32 | yes | OK |  |
| vadd | 64 | 1 | 7 | 56 | yes | OK |  |
| vadd | 64 | 4 | 1 | 8 | no | OK |  |
| vadd | 64 | 4 | 4 | 32 | yes | OK |  |
| vadd | 64 | 4 | 8 | 64 | yes | OK |  |
| vadd | 64 | 4 | 31 | 248 | yes | OK |  |

### VLEN=1024

| kind | SEW | LMUL | vstart | byte offset | ≥32 B | outcome | detail |
|---|---:|---|---:|---:|---|---|---|
| vse | 8 | 1 | 1 | 1 | no | OK |  |
| vse | 8 | 1 | 16 | 16 | no | OK |  |
| vse | 8 | 1 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 127 | 127 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 1 | 1 | no | OK |  |
| vse | 8 | 2 | 16 | 16 | no | OK |  |
| vse | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 255 | 255 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 1 | 1 | no | OK |  |
| vse | 8 | 4 | 16 | 16 | no | OK |  |
| vse | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 511 | 511 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 1 | 2 | no | OK |  |
| vse | 16 | 1 | 8 | 16 | no | OK |  |
| vse | 16 | 1 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 63 | 126 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 1 | 2 | no | OK |  |
| vse | 16 | 2 | 8 | 16 | no | OK |  |
| vse | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 127 | 254 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 1 | 2 | no | OK |  |
| vse | 16 | 4 | 8 | 16 | no | OK |  |
| vse | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 255 | 510 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 1 | 4 | no | OK |  |
| vse | 32 | 1 | 4 | 16 | no | OK |  |
| vse | 32 | 1 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 31 | 124 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 1 | 4 | no | OK |  |
| vse | 32 | 2 | 4 | 16 | no | OK |  |
| vse | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 63 | 252 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 1 | 4 | no | OK |  |
| vse | 32 | 4 | 4 | 16 | no | OK |  |
| vse | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 127 | 508 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 1 | 8 | no | OK |  |
| vse | 64 | 1 | 2 | 16 | no | OK |  |
| vse | 64 | 1 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 15 | 120 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 1 | 8 | no | OK |  |
| vse | 64 | 2 | 2 | 16 | no | OK |  |
| vse | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 31 | 248 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 1 | 8 | no | OK |  |
| vse | 64 | 4 | 2 | 16 | no | OK |  |
| vse | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 63 | 504 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 1 | 1 | no | OK |  |
| vse_m | 8 | 1 | 16 | 16 | no | OK |  |
| vse_m | 8 | 1 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 127 | 127 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 1 | 1 | no | OK |  |
| vse_m | 8 | 2 | 16 | 16 | no | OK |  |
| vse_m | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 255 | 255 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 1 | 1 | no | OK |  |
| vse_m | 8 | 4 | 16 | 16 | no | OK |  |
| vse_m | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 511 | 511 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 1 | 2 | no | OK |  |
| vse_m | 16 | 1 | 8 | 16 | no | OK |  |
| vse_m | 16 | 1 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 63 | 126 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 1 | 2 | no | OK |  |
| vse_m | 16 | 2 | 8 | 16 | no | OK |  |
| vse_m | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 127 | 254 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 1 | 2 | no | OK |  |
| vse_m | 16 | 4 | 8 | 16 | no | OK |  |
| vse_m | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 255 | 510 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 1 | 4 | no | OK |  |
| vse_m | 32 | 1 | 4 | 16 | no | OK |  |
| vse_m | 32 | 1 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 31 | 124 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 1 | 4 | no | OK |  |
| vse_m | 32 | 2 | 4 | 16 | no | OK |  |
| vse_m | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 63 | 252 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 1 | 4 | no | OK |  |
| vse_m | 32 | 4 | 4 | 16 | no | OK |  |
| vse_m | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 127 | 508 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 1 | 8 | no | OK |  |
| vse_m | 64 | 1 | 2 | 16 | no | OK |  |
| vse_m | 64 | 1 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 15 | 120 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 1 | 8 | no | OK |  |
| vse_m | 64 | 2 | 2 | 16 | no | OK |  |
| vse_m | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 31 | 248 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 1 | 8 | no | OK |  |
| vse_m | 64 | 4 | 2 | 16 | no | OK |  |
| vse_m | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 63 | 504 | yes | HANG | no forward progress within the watchdog window |
| vle | 8 | 1 | 1 | 1 | no | OK |  |
| vle | 8 | 1 | 32 | 32 | yes | OK |  |
| vle | 8 | 1 | 64 | 64 | yes | OK |  |
| vle | 8 | 1 | 127 | 127 | yes | OK |  |
| vle | 8 | 4 | 1 | 1 | no | OK |  |
| vle | 8 | 4 | 32 | 32 | yes | OK |  |
| vle | 8 | 4 | 64 | 64 | yes | OK |  |
| vle | 8 | 4 | 511 | 511 | yes | OK |  |
| vle | 64 | 1 | 1 | 8 | no | OK |  |
| vle | 64 | 1 | 4 | 32 | yes | OK |  |
| vle | 64 | 1 | 8 | 64 | yes | OK |  |
| vle | 64 | 1 | 15 | 120 | yes | OK |  |
| vle | 64 | 4 | 1 | 8 | no | OK |  |
| vle | 64 | 4 | 4 | 32 | yes | OK |  |
| vle | 64 | 4 | 8 | 64 | yes | OK |  |
| vle | 64 | 4 | 63 | 504 | yes | OK |  |
| vadd | 8 | 1 | 1 | 1 | no | OK |  |
| vadd | 8 | 1 | 32 | 32 | yes | OK |  |
| vadd | 8 | 1 | 64 | 64 | yes | OK |  |
| vadd | 8 | 1 | 127 | 127 | yes | OK |  |
| vadd | 8 | 4 | 1 | 1 | no | OK |  |
| vadd | 8 | 4 | 32 | 32 | yes | OK |  |
| vadd | 8 | 4 | 64 | 64 | yes | OK |  |
| vadd | 8 | 4 | 511 | 511 | yes | OK |  |
| vadd | 64 | 1 | 1 | 8 | no | OK |  |
| vadd | 64 | 1 | 4 | 32 | yes | OK |  |
| vadd | 64 | 1 | 8 | 64 | yes | OK |  |
| vadd | 64 | 1 | 15 | 120 | yes | OK |  |
| vadd | 64 | 4 | 1 | 8 | no | OK |  |
| vadd | 64 | 4 | 4 | 32 | yes | OK |  |
| vadd | 64 | 4 | 8 | 64 | yes | OK |  |
| vadd | 64 | 4 | 63 | 504 | yes | OK |  |

### VLEN=2048

| kind | SEW | LMUL | vstart | byte offset | ≥32 B | outcome | detail |
|---|---:|---|---:|---:|---|---|---|
| vse | 8 | 1 | 1 | 1 | no | OK |  |
| vse | 8 | 1 | 16 | 16 | no | OK |  |
| vse | 8 | 1 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 1 | 255 | 255 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 1 | 1 | no | OK |  |
| vse | 8 | 2 | 16 | 16 | no | OK |  |
| vse | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 2 | 511 | 511 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 1 | 1 | no | OK |  |
| vse | 8 | 4 | 16 | 16 | no | OK |  |
| vse | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 8 | 4 | 1023 | 1023 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 1 | 2 | no | OK |  |
| vse | 16 | 1 | 8 | 16 | no | OK |  |
| vse | 16 | 1 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 1 | 127 | 254 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 1 | 2 | no | OK |  |
| vse | 16 | 2 | 8 | 16 | no | OK |  |
| vse | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 2 | 255 | 510 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 1 | 2 | no | OK |  |
| vse | 16 | 4 | 8 | 16 | no | OK |  |
| vse | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 16 | 4 | 511 | 1022 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 1 | 4 | no | OK |  |
| vse | 32 | 1 | 4 | 16 | no | OK |  |
| vse | 32 | 1 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 1 | 63 | 252 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 1 | 4 | no | OK |  |
| vse | 32 | 2 | 4 | 16 | no | OK |  |
| vse | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 2 | 127 | 508 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 1 | 4 | no | OK |  |
| vse | 32 | 4 | 4 | 16 | no | OK |  |
| vse | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 32 | 4 | 255 | 1020 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 1 | 8 | no | OK |  |
| vse | 64 | 1 | 2 | 16 | no | OK |  |
| vse | 64 | 1 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 1 | 31 | 248 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 1 | 8 | no | OK |  |
| vse | 64 | 2 | 2 | 16 | no | OK |  |
| vse | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 2 | 63 | 504 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 1 | 8 | no | OK |  |
| vse | 64 | 4 | 2 | 16 | no | OK |  |
| vse | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse | 64 | 4 | 127 | 1016 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 1 | 1 | no | OK |  |
| vse_m | 8 | 1 | 16 | 16 | no | OK |  |
| vse_m | 8 | 1 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 1 | 255 | 255 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 1 | 1 | no | OK |  |
| vse_m | 8 | 2 | 16 | 16 | no | OK |  |
| vse_m | 8 | 2 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 2 | 511 | 511 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 1 | 1 | no | OK |  |
| vse_m | 8 | 4 | 16 | 16 | no | OK |  |
| vse_m | 8 | 4 | 32 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 48 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 64 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 8 | 4 | 1023 | 1023 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 1 | 2 | no | OK |  |
| vse_m | 16 | 1 | 8 | 16 | no | OK |  |
| vse_m | 16 | 1 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 1 | 127 | 254 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 1 | 2 | no | OK |  |
| vse_m | 16 | 2 | 8 | 16 | no | OK |  |
| vse_m | 16 | 2 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 2 | 255 | 510 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 1 | 2 | no | OK |  |
| vse_m | 16 | 4 | 8 | 16 | no | OK |  |
| vse_m | 16 | 4 | 16 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 24 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 32 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 16 | 4 | 511 | 1022 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 1 | 4 | no | OK |  |
| vse_m | 32 | 1 | 4 | 16 | no | OK |  |
| vse_m | 32 | 1 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 1 | 63 | 252 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 1 | 4 | no | OK |  |
| vse_m | 32 | 2 | 4 | 16 | no | OK |  |
| vse_m | 32 | 2 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 2 | 127 | 508 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 1 | 4 | no | OK |  |
| vse_m | 32 | 4 | 4 | 16 | no | OK |  |
| vse_m | 32 | 4 | 8 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 12 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 16 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 32 | 4 | 255 | 1020 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 1 | 8 | no | OK |  |
| vse_m | 64 | 1 | 2 | 16 | no | OK |  |
| vse_m | 64 | 1 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 1 | 31 | 248 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 1 | 8 | no | OK |  |
| vse_m | 64 | 2 | 2 | 16 | no | OK |  |
| vse_m | 64 | 2 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 2 | 63 | 504 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 1 | 8 | no | OK |  |
| vse_m | 64 | 4 | 2 | 16 | no | OK |  |
| vse_m | 64 | 4 | 4 | 32 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 6 | 48 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 8 | 64 | yes | HANG | no forward progress within the watchdog window |
| vse_m | 64 | 4 | 127 | 1016 | yes | HANG | no forward progress within the watchdog window |
| vle | 8 | 1 | 1 | 1 | no | OK |  |
| vle | 8 | 1 | 32 | 32 | yes | OK |  |
| vle | 8 | 1 | 64 | 64 | yes | OK |  |
| vle | 8 | 1 | 255 | 255 | yes | OK |  |
| vle | 8 | 4 | 1 | 1 | no | OK |  |
| vle | 8 | 4 | 32 | 32 | yes | OK |  |
| vle | 8 | 4 | 64 | 64 | yes | OK |  |
| vle | 8 | 4 | 1023 | 1023 | yes | OK |  |
| vle | 64 | 1 | 1 | 8 | no | OK |  |
| vle | 64 | 1 | 4 | 32 | yes | OK |  |
| vle | 64 | 1 | 8 | 64 | yes | OK |  |
| vle | 64 | 1 | 31 | 248 | yes | OK |  |
| vle | 64 | 4 | 1 | 8 | no | OK |  |
| vle | 64 | 4 | 4 | 32 | yes | OK |  |
| vle | 64 | 4 | 8 | 64 | yes | OK |  |
| vle | 64 | 4 | 127 | 1016 | yes | OK |  |
| vadd | 8 | 1 | 1 | 1 | no | OK |  |
| vadd | 8 | 1 | 32 | 32 | yes | OK |  |
| vadd | 8 | 1 | 64 | 64 | yes | OK |  |
| vadd | 8 | 1 | 255 | 255 | yes | OK |  |
| vadd | 8 | 4 | 1 | 1 | no | OK |  |
| vadd | 8 | 4 | 32 | 32 | yes | OK |  |
| vadd | 8 | 4 | 64 | 64 | yes | OK |  |
| vadd | 8 | 4 | 1023 | 1023 | yes | OK |  |
| vadd | 64 | 1 | 1 | 8 | no | OK |  |
| vadd | 64 | 1 | 4 | 32 | yes | OK |  |
| vadd | 64 | 1 | 8 | 64 | yes | OK |  |
| vadd | 64 | 1 | 31 | 248 | yes | OK |  |
| vadd | 64 | 4 | 1 | 8 | no | OK |  |
| vadd | 64 | 4 | 4 | 32 | yes | OK |  |
| vadd | 64 | 4 | 8 | 64 | yes | OK |  |
| vadd | 64 | 4 | 127 | 1016 | yes | OK |  |

## Scalar FP16 (Zfhmin) absence

BOOM's scalar FPU decode has no half-precision ops and the DTS ISA string is `rv64imafdcvZicsr_Zifencei_Zihpm` (no Zfh/Zfhmin/Zvfh). All images are built with `-march=rv64imafdv` (MICROARCH_HW_SPEC §1 FP16 policy; no C, no zvfh/zfhmin/zfh); FP16 vector arithmetic is emitted as plain V mnemonics on uint16_t data with NaN-boxed `.vf` scalars (`fmv.d.x`), and `build_tests.sh` rejects any image containing scalar FP16 instructions. Raw-encoded probes in `scalar.c`:

- VLEN=128: zfhmin_absent=True {"flh f0,0(t1) (Zfhmin)": "illegal-instruction trap", "fcvt.s.h f0,f0 (Zfhmin)": "illegal-instruction trap"}
- VLEN=256: zfhmin_absent=True {"flh f0,0(t1) (Zfhmin)": "illegal-instruction trap", "fcvt.s.h f0,f0 (Zfhmin)": "illegal-instruction trap"}
- VLEN=512: zfhmin_absent=True {"flh f0,0(t1) (Zfhmin)": "illegal-instruction trap", "fcvt.s.h f0,f0 (Zfhmin)": "illegal-instruction trap"}
- VLEN=1024: zfhmin_absent=True {"flh f0,0(t1) (Zfhmin)": "illegal-instruction trap", "fcvt.s.h f0,f0 (Zfhmin)": "illegal-instruction trap"}
- VLEN=2048: zfhmin_absent=True {"flh f0,0(t1) (Zfhmin)": "illegal-instruction trap", "fcvt.s.h f0,f0 (Zfhmin)": "illegal-instruction trap"}

## Method

**Build** (`scripts/build_sim.sh <vlen>`): unmodified Chipyard `sims/verilator` make targets (`-j1`:
host GNU make 4.2.1 lacks grouped targets) with `ENABLE_CUSTOM_FIRRTL_PASS=1` (SFC lowers to Low FIRRTL),
then the host firtool-1.99.1 through `scripts/bin/firtool` (drops `--dedup/--emit-metadata/
--repl-seq-mem-circuit`, relabels FIRRTL 1.1.0 → 2.0.0, remaps DontTouch annotations onto Low-FIRRTL
leaves; every rewrite logged in `logs/firtool_argv.log.gz` and `firtool_dontouch_remap_report.txt`).
Verilator 5.026 adds `--no-timing` (SimJTAG `#0.1` delays) and `-Wno-ENUMVALUE` (Ocelot `tt_id.sv:367`).
Caps: `make -j8`, `SBT_OPTS=-Xmx8g -Xss8m`, ≤ 8 concurrent simulations, TMPDIR on /data2.

**Harness** (`harness/`): fesvr is absent on this host, so the Chipyard TSI host/DRAM/DTM C++ is replaced by
a minimal TSI host (`p1_tsi.cc`, testchipip SerialAdapter protocol) that wakes hart 0 via CLINT MSIP,
serves a tohost/fromhost mailbox (putchar/puts/exit), watches a progress word (stall watchdog), and dumps the
program's result buffer coherently over TSI after exit (or after a hang/assertion storm). DRAM is preloaded
via `+loadmem` into the testchipip `mm_magic_t` model. RTL assertions run enabled (`--assert`); failures
are counted, attributed to the current probe via the progress word, and reported; a per-cycle storm (e.g.
BOOM's "Pipeline has hung" idle watchdog, `core.scala:1479`) turns assertions off and triggers the dump.

**Tests** (`tests/`, `scripts/gen_tests.py`, seed 0xCAFEF1E5 ^ VLEN): GCC 13.2.0 `-march=rv64imafdv
-mabi=lp64d`, bare-metal M-mode. scalar (TT-02), vcfg (vlenb, vsetvl rules), traps (precise vector traps),
arith_int / arith_fp (full-register `.vv/.vx/.vf` at SEW 8..64, LMUL mf2..m4, masks, vta/vma, FP16/32/64
including vfmacc/vfadd/vfmul), strip (odd-length stripmining, vl = 0), vmem (unit/strided/indexed/segment/
whole-register/mask loads & stores + streaming backpressure kernels), vstart (vstart ≠ 0 probe matrix with
re-launch past each hang). Generated tests re-launch past any case that wedges the core or trips an RTL
assertion (`gen_first`), so every case gets a verdict. Directed gating checks: `scripts/diag_lmul8.py`
(full LMUL-group unit-stride loads) and `scripts/diag_vlse.py` (strided loads, ± strides, primed buffers).

**Oracle** (`scripts/oracle.py`, `scripts/oracle_hand.py`, `scripts/p1lib.py`): independent Python model;
FP via exact rational arithmetic with a single IEEE-754 RNE rounding (subnormals, overflow, canonical NaN);
elementwise FP is compared bit-exactly (0 ULP; atol = rtol = 0); tail/mask-agnostic elements accept
"undisturbed or all-ones" per RVV 1.0.

**Receipts**: `results/phase1/vlen_N/receipts/<test>.json` (RESULT_SCHEMA, `rtl_sim`/`bare_metal`),
`build_receipt.json` (`build_only`), `qualification.json`, simulation logs and oracle verdicts.
`128/256` are `DIAGNOSTIC_BRINGUP`; `512/1024/2048` functional qualification is `FUNCTIONAL_SUBSET`.

Reproduce one width: `bash experiments/phase1_bl_qual/scripts/build_sim.sh N && bash
experiments/phase1_bl_qual/scripts/build_tests.sh N && (source experiments/phase1_bl_qual/env.sh &&
python3 experiments/phase1_bl_qual/scripts/run_suite.py --vlen N && python3
experiments/phase1_bl_qual/scripts/make_receipts.py --vlen N)`.

