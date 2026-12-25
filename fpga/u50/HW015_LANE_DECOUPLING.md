# HW-015: micro-beat lane decoupling on the Alveo U50

<!-- written by fpga/u50/scripts/hw015_eval.py from hw015_evaluation.json; do not edit -->

`MICROARCH_HW_SPEC.md` section 1 requires this evaluation when the full-width lanes (`DLEN == VLEN`, `VLEN / 64` lanes)
fail placement or timing. It is an estimate from measured netlists. Nothing here is implemented, and VLEN is never reduced:
a decoupled unit still has VLEN-bit registers and takes `VLEN / DLEN` beats per register.

Method: the modules of the vector unit that would shrink with DLEN are replaced by the measured ones of the narrower build
of the same variant, then the whole is scaled by the saving `opt_design` made on the full-width netlist.

- **lanes**: only the execution lanes (`vecu`).
- **lanes + memory**: also the load queue, the store buffer and the mask unit.

The register file and the scoreboard keep their VLEN size. No LUTs are added for the beat sequencer or its muxes, so the
estimates lean low. Vivado also moves logic between modules when it rebuilds the hierarchy (compare the scoreboards at
VLEN 256), so a difference of a few percent means little.

## Measured sizes

| Profile | LUTs after synth | LUTs after opt | Fits the chip | Fits base_5 | Routed | `vecu` | load queue | store buffer | mask unit | register file | scoreboard |
|---|---:|---:|---|---|---|---:|---:|---:|---:|---:|---:|
| OcelotReference128 | 241,882 | 240,920 | yes | yes | yes | 52,646 | 5,035 | 18,238 | 6,460 | 6,709 | 18,740 |
| U50CacheFlexVLEN128 | 252,299 | 251,323 | yes | yes | yes | 52,374 | 5,061 | 18,238 | 6,460 | 6,702 | 19,593 |
| OcelotReference256 | 326,967 | 325,575 | yes | yes | yes | 102,352 | 9,191 | 21,655 | 8,460 | 13,874 | 7,601 |
| U50CacheFlexVLEN256 | 338,438 | 336,991 | yes | yes | yes | 102,986 | 8,633 | 21,655 | 8,525 | 13,887 | 32,324 |
| U50CacheBaselineVLEN512 | 498,284 | 496,585 | yes | yes | yes | 207,232 | 9,817 | 26,344 | 19,133 | 27,979 | 39,824 |
| U50CacheFlexVLEN512 | 503,568 | 502,187 | yes | yes | yes | 199,688 | 7,296 | 26,343 | 19,127 | 27,396 | 54,553 |
| U50CacheBaselineVLEN1024 | 876,287 | 841,158 | yes | no | no | 382,235 | 34,878 | 52,142 | 42,124 | 69,894 | 91,028 |
| U50CacheFlexVLEN1024 | 879,370 | 850,604 | yes | no | no | 380,498 | 30,134 | 52,142 | 42,164 | 70,568 | 110,455 |
| U50CacheBaselineVLEN2048 | 1,882,832 | 1,820,007 | no | no | no | 826,492 | 75,635 | 119,094 | 200,058 | 124,998 | 234,766 |
| U50CacheFlexVLEN2048 | 1,888,776 | 1,827,354 | no | no | no | 808,956 | 90,785 | 123,904 | 200,058 | 127,049 | 230,029 |

The base_5 dynamic region has 704,000 LUTs. The largest profile that has routed here uses 502,187 after `opt_design`.

## Estimates for the widths that do not fit

### U50CacheBaselineVLEN1024

| Option | DLEN | Lanes | Beats per register | LUTs after opt (estimate) | Share of base_5 | Fits |
|---|---:|---:|---:|---:|---:|---|
| lanes | 512 | 8 | 2 | 673,171 | 96% | yes |
| lanes | 256 | 4 | 4 | 572,495 | 81% | yes |
| lanes | 128 | 2 | 8 | 524,782 | 74% | yes |
| lanes + memory | 512 | 8 | 2 | 602,281 | 86% | yes |
| lanes + memory | 256 | 4 | 4 | 486,259 | 69% | yes |
| lanes + memory | 128 | 2 | 8 | 429,356 | 61% | yes |

Conclusion: narrower execution lanes alone fit from DLEN 512 (673171 LUTs, 96% of the region, 2 beats per register); no DLEN reaches the largest size that has routed here (502187); narrower lanes, load queue, store buffer and mask unit fit from DLEN 512 (602281 LUTs, 86% of the region, 2 beats per register) and reach the size that has routed here from DLEN 256.

### U50CacheFlexVLEN1024

| Option | DLEN | Lanes | Beats per register | LUTs after opt (estimate) | Share of base_5 | Fits |
|---|---:|---:|---:|---:|---:|---|
| lanes | 512 | 8 | 2 | 675,709 | 96% | yes |
| lanes | 256 | 4 | 4 | 582,170 | 83% | yes |
| lanes | 128 | 2 | 8 | 533,214 | 76% | yes |
| lanes + memory | 512 | 8 | 2 | 606,379 | 86% | yes |
| lanes + memory | 256 | 4 | 4 | 499,344 | 71% | yes |
| lanes + memory | 128 | 2 | 8 | 441,630 | 63% | yes |

Conclusion: narrower execution lanes alone fit from DLEN 512 (675709 LUTs, 96% of the region, 2 beats per register); no DLEN reaches the largest size that has routed here (502187); narrower lanes, load queue, store buffer and mask unit fit from DLEN 512 (606379 LUTs, 86% of the region, 2 beats per register) and reach the size that has routed here from DLEN 256.

### U50CacheBaselineVLEN2048

| Option | DLEN | Lanes | Beats per register | LUTs after opt (estimate) | Share of base_5 | Fits |
|---|---:|---:|---:|---:|---:|---|
| lanes | 1024 | 16 | 2 | 1,390,574 | 198% | no |
| lanes | 512 | 8 | 4 | 1,221,410 | 174% | no |
| lanes | 256 | 4 | 8 | 1,120,030 | 159% | no |
| lanes | 128 | 2 | 16 | 1,071,982 | 152% | no |
| lanes + memory | 1024 | 16 | 2 | 1,133,794 | 161% | no |
| lanes + memory | 512 | 8 | 4 | 893,245 | 127% | no |
| lanes + memory | 256 | 4 | 8 | 776,410 | 110% | no |
| lanes + memory | 128 | 2 | 16 | 719,109 | 102% | no |

Conclusion: narrower execution lanes alone do not fit at any DLEN (smallest estimate 1071982 LUTs at DLEN 128); narrower lanes, load queue, store buffer and mask unit do not fit at any DLEN (smallest estimate 719109 LUTs at DLEN 128).

### U50CacheFlexVLEN2048

| Option | DLEN | Lanes | Beats per register | LUTs after opt (estimate) | Share of base_5 | Fits |
|---|---:|---:|---:|---:|---:|---|
| lanes | 1024 | 16 | 2 | 1,412,829 | 201% | no |
| lanes | 512 | 8 | 4 | 1,237,899 | 176% | no |
| lanes | 256 | 4 | 8 | 1,144,342 | 162% | no |
| lanes | 128 | 2 | 16 | 1,095,376 | 156% | no |
| lanes + memory | 1024 | 16 | 2 | 1,131,963 | 161% | no |
| lanes + memory | 512 | 8 | 4 | 887,690 | 126% | no |
| lanes + memory | 256 | 4 | 8 | 780,633 | 111% | no |
| lanes + memory | 128 | 2 | 16 | 722,907 | 103% | no |

Conclusion: narrower execution lanes alone do not fit at any DLEN (smallest estimate 1095376 LUTs at DLEN 128); narrower lanes, load queue, store buffer and mask unit do not fit at any DLEN (smallest estimate 722907 LUTs at DLEN 128).
