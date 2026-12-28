# RV64 guest Linux boot bundle (REP-LNX-01..02, FW-012..014, LNX-005..011)

```
source linux/env.sh
python3 linux/scripts/bundle.py all        # -> $P3_OUT/bundle (build cache; nothing written under 3rdparty/)
```

| piece | source | notes |
|---|---|---|
| sources | `sources.lock.json` | FireMarshal gitlinks: Linux 6.2 `71bece66`, OpenSBI 1.2+ `5ccebf0a`, BusyBox 1.36 `70f77e46`. `bundle.py sources` refuses drift and exports each tree with `git archive` before patching it out of tree |
| OpenSBI | `opensbi/patches/` | `0001`: HTIF console for the Phase-1 RTL host (line-buffered `puts`, never a bare `putchar`, whose bit 0 the host reads as exit). `0002`: `medeleg[24]` (spm_fault) delegation, WARL-reported. `0003`: printc `console_tbuf` overflow fix (a dropped 256th character in OpenSBI 1.2). `0004`: `cacheflex_defconfig`, only the FDT drivers this SoC uses (each compiled-in driver costs a full FDT scan at boot). Generic platform `fw_payload` (Image at `0x80200000`, FDT at `0x88000000`) |
| kernel | `patches/linux/`, `kernel/config` (from `kernel/cacheflex.config`) | `0001`: CacheFlex core: CSR probe and boot mode, cause-24 trap, per-task SPM/RVV context hooks gated on detected hardware (zero SPM operations on normal L2), boot-handoff evidence, `/sys/kernel/cacheflex` counters. `0002`: RTL erratum `ocelot_sfence_addr`. The Ocelot BOOM NBDTLB (`tlb.scala:339`) asserts on every `sfence.vma` with an address, because its store/load-queue ports never carry the sfence address. Page flushes therefore use the full `sfence.vma`. The kernel prints `cacheflex: errata ocelot_sfence_addr: ...` and the manifest lists the enabled errata. `0003`: memblock allocates bottom-up until `/reserved-memory` is scanned. The pinned 6.2 commit `50e63dd8ed92` scans it only after the top-down early page tables and unflattened DT have taken the last pages of RAM, so the no-map MAILBOX region failed with `-EBUSY`. LNX-T01 now requires every `dram_layout` region to show as `Reserved` in `/proc/iomem`. `0004`: RTL erratum `ocelot_sc_fail_count`. The BOOM L1D asserts once 100 SCs to one address fail in a row (`dcache.scala:704`). `restore_all`'s reservation-clearing `sc.d zero, a2, PT_EPC(sp)` fails by design, and for every user-mode trap at the same address, so the trap return adds a second failing SC to `PT_STATUS(sp)` |
| DTB | `dts/cacheflex-linux-bl.dtsi` + Phase-1 generated DTS (`scripts/mkdtb.py`) | Removes `v` from `riscv,isa` (LINUX_SCALAR_ONLY) and never advertises `zvfh`/`zfh`/`zfhmin` or CacheFlex. Sets the HTIF console, `bootargs`, initrd and the dram_layout reserved-memory. `mkdtb.py` re-checks the result |
| driver | `driver/` | `/dev/cacheflex`, frozen UAPI `contracts/generated/cacheflex_uapi.h`. Policy core `cf_core.c` is shared with `tests/linux/cf_core_unit.c`; its `cfc_check_request()` fixes the order of the ioctl error checks (`ABI-LNX-04`). The seven commands need no capability beyond opening and owning the fd |
| initramfs | `rootfs/`, `sw/linux` | Static BusyBox (`allnoconfig` + `busybox.fragment`). The glibc 2.33 runtime for the dynamic ELFs, `libcacheflex.so.1`, the `cf-tools` multi-call binary of the `sw/linux` programs and the driver module. `/init` runs `cf-run-tests` once, then powers off |
| image | `bundle.py image` | Flat DRAM image (OpenSBI `0x80000000`, initramfs `0x84000000`) plus a `+loadmem` hex. `bundle_manifest.json` holds every SHA-256, the pins, the patch-set hashes and the toolchain identity |

Toolchain: Chipyard's pinned riscv-tools 1.0.3 `riscv64-unknown-linux-gnu` (GCC 12.2.0, glibc 2.33), from the conda package cache (`env.sh`). `toolchain.lock.json` pins that package and its four library packages by version and SHA-256. `bundle.py` refuses any other toolchain, and `check-host` probes for this one.
The kernel version string always says `#7`, the build number of the qualified Image, so a clean build reproduces it.
Builds run with `OCELOT_JOBS` ≤ 8, and `TMPDIR` and all products live on `/data2`.
