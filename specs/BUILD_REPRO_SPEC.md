# BUILD_REPRO_SPEC.md — Reproducible Source, Toolchain, Bitstream and Test Artifacts

**Scope:** source integrity, deterministic build inputs, complete machine-readable evidence. This is a technical build specification, not an agent coordination policy. Source versions, hardware capacities and tests must not be silently changed to accommodate a failure.

## 1. Parent source tree and source-of-truth rule

The project SHALL retain two top-level Git submodules and a single canonical CPU compiled by Chipyard:

```text
<project>/
├─ .gitmodules
├─ SPEC.md and other *.md technical specs (this package)
├─ 3rdparty/
│  ├─ chipyard/                         # tenstorrent/chipyard @ pinned SHA, bobtail/main provenance
│  │  └─ generators/boom/               # nested Tenstorrent riscv-ocelot @ Chipyard gitlink
│  └─ riscv-ocelot/                     # direct Tenstorrent reference @ recorded SHA
├─ hw/                                  # project-owned Ocelot/Chipyard design configs, adapters, overlays
├─ patches/                             # optional versioned third-party patchsets, with base SHA
├─ fpga/u50/                            # Vivado/Vitis top, XDC board selections, IP integration, build scripts
├─ host/                                # U50 PCIe/XRT loader/control/results implementation
├─ sw/                                  # RISC-V guest runtime + compiled kernels
├─ linux/                               # project Linux config, DTB, SBI, driver/UAPI and rootfs patches
├─ tests/                               # independent reference data, tests, expected receipts
├─ experiments/paper_arm_gem5/           # pinned reference artifact, distinct from U50 work
├─ experiments/u50_rvv/                 # RVV baseline and CF run manifests, independent of paper
└─ out/                                  # ignored generated files with immutable releases/receipts
```

This directory structure (except the user-selected `3rdparty` path) is a proposed logical layout and may be adapted without changing functional requirements. `3rdparty/` contains upstream checkouts; place project-specific configurations and test files outside them where possible. If third-party modification is required, use a pinned fork or reproducible patch series and record both base SHA and applied patch checksum. **Neither the direct `3rdparty/riscv-ocelot` copy nor a new local CPU clone is automatically the compiled CPU.** Chipyard consumes its nested `generators/boom` gitlink; deviations must be intentional and documented.

## 2. Submodule initialization and verification

Perform these commands from a **real parent Git repository**. If a submodule already exists, do not run `git submodule add` over it; inspect and reuse the existing tracked gitlink:

```bash
mkdir -p 3rdparty
git submodule add -b bobtail/main https://github.com/tenstorrent/chipyard.git 3rdparty/chipyard
git submodule add -b bobtail/main https://github.com/tenstorrent/riscv-ocelot.git 3rdparty/riscv-ocelot
git -C 3rdparty/chipyard submodule update --init generators/boom

git -C 3rdparty/chipyard rev-parse HEAD
git -C 3rdparty/chipyard/generators/boom rev-parse HEAD
git -C 3rdparty/riscv-ocelot rev-parse HEAD
git -C 3rdparty/chipyard submodule status generators/boom
git submodule status
```

Chipyard's nested Ocelot SHA is pinned by **Chipyard's own gitlink**. Matching the top-level Ocelot checkout to it is an explicit choice; if they differ, either align them or record an explicit compatibility decision and prove which tree actually compiled. A build with untracked/dirty edits inside either submodule cannot be accepted as a reproducible release without a saved patch/commit. Record all required nested Chipyard dependencies, especially Rocket Chip, inclusive caches and TileLink interconnect versions, as they can change the CPU-to-L2 boundary.

## 3. Five distinct build products

1. **Upstream Ocelot baseline simulation**: supported `SmallBobcatConfig` or other documented Chipyard configuration at current `setvLen = 256`, with existing `tests/rvv/` outputs. Tenstorrent documentation includes `make -C sims/vcs CONFIG=SmallBobcatConfig debug` after setup, requiring a licensed VCS/Verdi environment. Verify tool availability first; an equivalent Verilator flow must be independently demonstrated before claiming compatibility.
2. **Three new Ocelot RVV RTL builds**: `VLEN=512,1024,2048`, each independently elaborated from parameterized RTL, with output `vlenb` proof in an ISA/RTL simulator. Do not confuse `WithVector(1..4)`'s *issue width* with VLEN. Add a documented project-owned config/patch; prove all SystemVerilog width assumptions (`tt_briscv_pkg.svh`, wrapper default `VLEN=256`, regfile, FP16, LSU, masks and debug ports) accept all three widths.
3. **U50 bitstream builds**: for each candidate width and baseline/CacheFlex switch, choose pinned Vivado/Vitis, supported U50 SKU/part/XDC, shell and host integration, export legal synthesizable Chisel-generated RTL, link to HBM/PCIe and generate `.xclbin` or `.bit`. All resource/synthesis/timing reports are per width. A failed tool run is evidence of feasibility risk, not a reason to silently reduce VLEN.
4. **Original Arm SVE CacheFlex paper reproduction**: use the separate `SZ330/cacheflex-ae` source-pin, Arm toolchain/QEMU/gem5, its `SETUP.md` and official `run_all.sh -j 8`; **191 pinned cells** and 5% reference JSON comparison. Replotting supplied measurements via `reproduce.sh` does not count as rerunning gem5. These binaries never run on RISC-V Ocelot.

## 3A. Fifth build product: Linux on the guest Ocelot

`REP-LNX-01` Produce a pinned, reproducible Linux boot bundle: Linux commit + `.config` + patches, device tree, OpenSBI/platform firmware, initramfs and rootfs build recipe, guest RV64 Linux cross-compiler/sysroot, CacheFlex kernel driver/UAPI, libcacheflex, and BL/CF Linux userspace binaries. Record whether full-image ABI, kernel modules, and initramfs are linked/built-in; archive hashes.

`REP-LNX-02` Provide separate CI/test commands and logs for Linux boot, Linux RVV validation and Linux CacheFlex preemption/performance. A bare-metal ELF is not a replacement for a Linux Image; a QEMU-only or Chipyard-only Linux boot is not the U50 on-card deliverable.

## 4. Machine and toolchain manifest

A reproducible build shall record: host CPU/OS/kernel, available RAM/storage, Git/submodule SHAs, Chisel/Scala/sbt/JDK versions, JAR cache/Scala dependencies, Verilog/SystemVerilog export options, C/Verilog simulators and licenses, GCC/LLVM/assembler RVV support, guest ISA string and ABI, Vivado/Vitis version, U50 board file/XDC checksum, `.xpfm`/shell identifier, XRT versions, PCIe driver, AMD IP versions/licenses, part/speed grade, configuration name/width, FPGA constraints, power/thermal assumptions, generated RTL SHA, synthesis script and netlist SHA, bitstream SHA, and loadable guest image SHA. Store command argv, environment selectors, stdout, stderr and tool exit codes.

Do not assume the latest version of Vitis supports the chosen historical U50 shell or that host XRT packages are interchangeable. `platforminfo`/vendor release notes and a real shell build must validate version compatibility. An exact pinned Git SHA is always more authoritative than a branch name or a GitHub page's apparent latest commit.

## 5. Build gates

`BUILD-01` clean full checkout and nested gitlink validation; `BUILD-02` upstream 256-bit RVV smoke test passes; `BUILD-03` each target VLEN generates independently synthesizable RTL and a passing vector self-check; `BUILD-04` private L2/CacheFlex RTL compiles and passes its directed tests; `BUILD-05` U50 board XDC/shell/part match and no required IP black box; `BUILD-06` per-VLEN synthesis completes; `BUILD-07` each accepted target completes placement and route with positive or zero setup/hold slack for all documented clocks and CDC checks; `BUILD-08` a hash-identified bitstream can be programmed with card recovery safety; `BUILD-09` a host-hash-identified RISC-V binary runs and returns correct data; `BUILD-10` rebuild from clean inputs produces functionally identical reports and traceable binary SHA differences if fully bit-for-bit reproducible builds are not achievable. Tool logs and resource reports must be retained for `FAIL/BLOCKED` cases.

## 6. Evidence directory and no-data behavior

For each experiment create an immutable run directory keyed by `date/run_id/design/profile`, with `manifest.json` matching `RESULT_SCHEMA.json`, build logs, commands, waveforms, stats, numerical oracle, synthesis/route reports as appropriate, timing/frequency, host PCIe buffer receipts, and status. Track source file versions, test case name, environment and board identity. Do not write empty `PASS` placeholders. `NOT_RUN` is the correct status for a provided spec that has not been executed; `UNSUPPORTED` requires documented structural/tool or device blocker evidence rather than assumption.

## 7. Reproducible build invocation conventions (to implement)

Expose consistent targets or script entry points. These are **required interfaces**, not claims that existing upstream scripts already provide them:

```text
check-sources                  -> checks top-level/nested gitlinks + dirty trees
check-host                    -> checks host toolchains, licenses, board/XRT if connected
rtl-baseline-256              -> original Bobcat RVV simulation smoke
rtl-width-512/1024/2048       -> separate elaboration and RVV test receipts
rtl-cacheflex-512/1024/2048   -> dedicated SPM/bridge RTL tests
u50-synth-512/1024/2048       -> Vivado synth of each implementation profile
u50-route-512/1024/2048       -> per-width place-route/timing/resource reports
u50-run-scalar                -> physical card scalar smoke
u50-run-rvv-512/1024/2048     -> physical card VLEN and numerical self-checks
u50-run-cacheflex-*           -> physical card SPM/bridge/gemm tests
paper-arm-rerun               -> separately pinned original gem5 191-cell run
```

A target may produce `BLOCKED` with a missing prerequisite and actionable error; it shall not produce a synthetic success result. Never place a tool-specific agent-coordination policy inside any of these technical specs.

## Full-stack implementation directories

Within the `sw/` area described above, separate implementation units for `compiler/`, `firmware/`, `os/`, `runtime/`, `kernels/`, and `oracles/` are recommended. A `host/` implementation provides the U50 XRT/PCIe library and CLI. Contract files shared between RTL/host/compiler/OS shall be generated from the approved interface registry in `INTERFACE_CONTRACTS_SPEC.md` rather than maintained as divergent constants. All introduced test interfaces are defined in `DOMAIN_ACCEPTANCE_MATRIX.csv`; directory layout is an example and may be changed without changing technical acceptance.
