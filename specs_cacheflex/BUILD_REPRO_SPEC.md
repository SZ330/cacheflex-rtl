# BUILD_REPRO_SPEC.md — Authoritative `SZ330` Source Layout, Build Products & Provenance

**Scope:** Authoritative Git submodule contract, canonical CPU build source rule, build products, reproducible invocation targets, and immutable evidence archiving.

---

## 1. Authoritative Repository & Submodule Layout (`PLAT-01` – `PLAT-10`)

The parent repository tracks the project-selected `SZ330` forks as pinned Git submodules under `3rdparty/`:

```text
cacheflex-minipncel/
├── .gitmodules
├── .solace/coordination.json             # SOLACE project components, specs, checks & read-only submodules
├── specs_cacheflex/                      # 9 authoritative technical specifications
├── contracts/                            # Phase-0 ratified interface_registry.json & generated headers/tables
├── 3rdparty/
│   ├── chipyard/                         # https://github.com/SZ330/chipyard @ pinned SHA (bobtail/main)
│   │   ├── generators/boom/              # CANONICAL CPU BUILD SOURCE: SZ330/riscv-ocelot @ pinned SHA
│   │   ├── generators/sifive-cache/      # SiFive InclusiveCache L2 source
│   │   ├── generators/rocket-chip/       # Core Rocket/TileLink infrastructure
│   │   └── software/firemarshal/         # Linux/OpenSBI/Buildroot infrastructure
│   ├── riscv-ocelot/                     # https://github.com/SZ330/riscv-ocelot (read-only reference mirror; sync on release)
│   ├── cacheflex-ae/                     # https://github.com/SZ330/cacheflex-ae (Arm SVE gem5 reference)
│   └── figures4papers/                   # https://github.com/SZ330/figures4papers (read-only plotting helper)
├── hw/                                   # Project-owned Chisel/SV overlays & U50 RTL top
├── fpga/u50/                             # Vivado/Vitis scripts, XDC, shell integration
├── host/                                 # U50 PCIe/XRT C/C++ library & CLI
├── sw/                                   # compiler/, firmware/, os/, runtime/, kernels/, oracles/
├── linux/                                # Kernel config, DTB, OpenSBI, /dev/cacheflex driver & rootfs overlays
├── tests/                                # Independent test vectors, suites & receipt validator
├── experiments/                          # arm_reference_gem5/ (immutable 191 cells) & u50_rvv/ (BL/CF & extensions)
└── out/                                  # Git-ignored build outputs & immutable timestamped run receipts
```

- **Single Canonical CPU Source (`PLAT-01..06`):**
  - Chipyard's canonical compiled CPU is **`3rdparty/chipyard/generators/boom`**. All Ocelot implementation changes land there (or via versioned overlays in `hw/`).
  - `3rdparty/riscv-ocelot` is marked **read-only during active SOLACE task execution** to avoid dual-submodule merge conflicts, and is fast-forward synchronized to `3rdparty/chipyard/generators/boom`'s SHA at release milestones. Never attribute a build to `generators/boom` if another tree was compiled.
  - Pin exact commit SHAs (never moving branch heads), record all required nested Chipyard dependency SHAs (`rocket-chip`, `rocket-chip/hardfloat`, `rocket-chip/cde`, `sifive-cache`, `sifive-blocks`, `testchipip`, `fpga/fpga-shells`, `firemarshal` + its `linux`/`opensbi`/`buildroot`/`busybox` nested submodules, `tools/*`), and preserve upstream licenses and all existing `SZ330` corrective work (`VLEN=128..2048` + Wave 1–2 RVV fixes).
- **L2 & Integration Provenance (`PLAT-07..10`):**
  - Document the exact `3rdparty/chipyard/generators/sifive-cache` (`InclusiveCache`) topology and the ratified Phase-0 L2 decision; prove line/way capacity, dirty eviction, non-allocating `spm_cp`, normal-way preservation, precise ROB/PNR/LSU ordering, and unchanged BL behavior when CacheFlex is disabled.

---

## 2. Source & Platform Readiness Gates (`TT-01` – `TT-09`, `SRC-LNX-01`)

| Gate | Requirement | PASS Criterion |
|---|---|---|
| `TT-01` | Checkout & gitlink integrity | Clean pinned SHAs for parent, Chipyard, nested `generators/boom`, and required nested deps |
| `TT-02` | Supplied-fork scalar baseline | Scalar smoke runs on simulator and matches oracle (not elaboration-only) |
| `TT-03` | Supplied-fork RVV `VLEN=128` baseline | `SmallBobcatV128Config` passes `vlenb=16`, RVV smoke, and FP16 oracle before advancing |
| `TT-04` | Ascending width qualification | `VLEN=256 → 512 → 1024 → 2048` independently elaborate and pass `vlenb=32/64/128/256` & functional checks in order |
| `TT-05` | FP16 & full-register fidelity | FP16 FMA, masked/tail loads/stores, and full-reg roundtrips match oracle at each width (`128 → 2048`) |
| `TT-06` | Core memory & trap hooks | Documented, verified hooks across ROB, OVI/PNR, regular LSU, SPM LSQ, and L2 |
| `TT-07` | CacheFlex RTL datapath | `spm_ld/st/cp/wb` + lazy way conversion pass RTL sim with nonzero SPM counters & zero coherence errors |
| `TT-08` | Exceptions, ordering & OS | `O-01..12`, precise traps, squash, and context switch pass (`FAIL` if broken; `BLOCKED` if prereq missing) |
| `TT-09` | U50 FPGA suitability | Part-specific synth, SLR timing, bitstream, and on-card execution ascending `128 → 2048` |
| `SRC-LNX-01` | Selected-SoC RV64 Linux guest | Real RV64 Linux boots to PID 1 on pinned Ocelot/Chipyard via FireMarshal/Buildroot + OpenSBI + DTB |

---

## 3. Five Build Products & Build Gates (`BUILD-01` – `BUILD-10`, `REP-LNX-01..02`)

1. **Diagnostic Ocelot RVV RTL (`128 → 256`):** Elaborated and simulated from `3rdparty/chipyard` using Verilator (or licensed VCS if available), proving `vlenb=16/32`, FP16, masks, and precise traps on `SZ330` forks.
2. **Research-Width Ocelot BL & CF RTL (`512 → 1024 → 2048`):** Independent elaborations and RTL simulations for all six research BL/CF profiles (`MICROARCH_HW_SPEC.md` §2).
3. **Alveo U50 Bitstreams & Host Software:** Synthesizable SoC top exported from Chipyard, linked to U50 shell/HBM2/CATTRIP constraints, generating `.xclbin`/`.bit` + host XRT/PCIe library & CLI.
4. **Guest RV64 Linux Boot Bundle (`REP-LNX-01..02`):** Pinned Linux kernel + `.config` + DTB + OpenSBI + Buildroot/FireMarshal initramfs + RV64 Linux sysroot + `/dev/cacheflex` driver/UAPI + `libcacheflex` + BL/CF user binaries.
5. **Arm SVE gem5 Reference Artifact:** Isolated build/rerun of `3rdparty/cacheflex-ae` (`build/ARM/gem5.opt`, `m5op.o`, 191 pinned cells, 5% comparator).

**Build Gates (`BUILD-01..10`):** `01` clean gitlink validation; `02` diagnostic `128 → 256` RVV smoke; `03` independent synthesizable RTL & self-check per width `128 → 2048`; `04` CacheFlex L2/LSQ RTL directed pass; `05` U50 part/XDC/shell match with zero black boxes; `06` per-width Vivado synthesis; `07` place-and-route `WNS/TNS >= 0` & CDC pass; `08` volatile bitstream load preserving golden flash; `09` host-loaded guest binary & verified readback; `10` clean rebuild reproducibility & retained logs for `FAIL`/`BLOCKED` cases.

---

## 4. Standard Reproducible Entry Points & Immutable Evidence Archive

Expose consistent Makefile / script entry points (returning actionable `BLOCKED` if host lacks Vivado/U50/gem5, never fake `PASS`):

```text
check-sources                     # Validate parent & nested gitlinks + clean working tree
check-host                        # Probe Verilator/Chisel/RISC-V GCC/LLVM/Vivado/Vitis/XRT/U50/gem5
check-contracts                   # Validate contracts/interface_registry.json & generated tables/headers
rtl-bl-{128,256,512,1024,2048}    # Elaborate & run BL RVV/FP16 RTL qualification per width
rtl-cf-{128,256,512,1024,2048}    # Elaborate & run CacheFlex RTL & O-01..12 ordering suite per width
rtl-linux-{128,256,512,1024,2048} # Boot RV64 Linux + /dev/cacheflex tests in RTL sim per width
u50-synth-{128,256,512,1024,2048} # Vivado synthesis & per-SLR resource reports
u50-route-{128,256,512,1024,2048} # Place-and-route, timing & bitstream generation
u50-run-{scalar,rvv,cf,linux}     # Physical Alveo U50 execution & host receipt capture
arm-reference-rerun               # Isolated 191-cell Arm SVE gem5 reproduction (3rdparty/cacheflex-ae)
```

Store every run under `out/<date>/<run_id>/<profile>/` with `manifest.json` (validating against `VERIFICATION_SPEC.md` §6), exact `argv`, tool/container versions, stdout/stderr, counters, oracle diffs, waveforms/reports, and SHA-256 checksums.

### Verified Host Toolchains & Safe Build Parallelism
- Native host tools available on this workstation (verify in `check-host`):
  - RISC-V RVV 1.0 + `zvfh` GCC 13.2.0: `/opt/eda_tools/vortex_tools/riscv64-gnu-toolchain/bin/riscv64-unknown-elf-gcc`
  - Verilator 5.026: `/opt/eda_tools/vortex_tools/verilator/bin/verilator` (and `module load verilator` / `vcs/X-2025.06`)
  - Chisel / Scala: `/workspace/local_tools/bin/chisel-env.sh` (`sbt`, `firtool 1.99.1`, `mill`, `java`)
  - AMD Vivado & Vitis 2025.1: `/opt/eda_tools/AMD/2025.1/{Vivado,Vitis}/bin` (`module load vivado/25.1`)
  - Host C/C++: `module load gcc/gcc14` (`/opt/rh/gcc-toolset-14/root/usr/bin`)
  - RV64 Linux guest cross-toolchain (`riscv64-unknown-linux-gnu-*`): `ucb-bar` `riscv-tools 1.0.3` (`0_h1234567_ga1b1b14`, unpacked in the host/Chipyard conda cache), run with the cached `mpfr`, `gmp`, `mpc`, and `flex` conda runtime libraries (`libmpfr.so.6`, `libfl.so.2`, etc.) on `LD_LIBRARY_PATH`; Phase-3 build scripts, `contracts/decision_log.md`, and provenance receipts MUST record and pin the exact conda package names, versions, binary paths, and SHA-256 hashes (including those shared-library packages) alongside kernel/OpenSBI/rootfs SHAs (`LNX-023`), with `scripts/lib/host_probe.py` (`check-host`) extended to probe this toolchain in `Phase3-Linux-Boot-Stack`.
- **Server-Safety Cap:** Keep `TMPDIR` and build/sbt/ivy caches on `/data2` (root `/` has limited space) and cap per-job parallelism (`make -j8` to `-j16` max, `SBT_OPTS="-Xmx8g -Xss8m"`, never unbounded `-j` or `-j$(nproc)`).
