# PLATFORM_INTEGRATION_SPEC.md — Tenstorrent Ocelot + Chipyard Source, Build, and Version Contract

**Status:** Target CPU and SoC selected; AMD **Alveo U50 FPGA is the target**; exact installed U50/U50LV SKU, VLEN implementation, private-L2 mapping, precise vector exceptions, host integration and on-card CacheFlex remain NOT VERIFIED. This is a technical source/build/interface specification, **not** an agent or manager workflow.

## 1. Required third-party source layout

The host project shall track these two **real Git submodules** within the parent repository's exactly named `3rdparty/` directory:

```text
<parent-project>/
├── .gitmodules                         # tracked by parent project
├── 3rdparty/
│   ├── chipyard/                      # tenstorrent/chipyard @ pinned commit; branch bobtail/main
│   │   └── generators/boom/           # EXISTING nested submodule: tenstorrent/riscv-ocelot @ Chipyard-pinned commit
│   └── riscv-ocelot/                  # direct parent-level submodule: tenstorrent/riscv-ocelot @ pinned commit
├── ...                               # parent-project-owned designs, patches, adapters, tests
```

Source repositories: `https://github.com/tenstorrent/chipyard.git` and `https://github.com/tenstorrent/riscv-ocelot.git`. **Both default branches are named `bobtail/main`** (a single branch name containing `/`); the user-provided Chipyard `/tree/bobtail/main` URL identifies a branch, not a directory. Capture each commit SHA in the parent repository's gitlinks; do **not** depend on moving branch heads during reproducibility runs.

Initial parent-project setup, run **only in the parent project's Git working tree** after checking whether submodules already exist:

```bash
mkdir -p 3rdparty
git submodule add -b 'bobtail/main' https://github.com/tenstorrent/chipyard.git 3rdparty/chipyard
git submodule add -b 'bobtail/main' https://github.com/tenstorrent/riscv-ocelot.git 3rdparty/riscv-ocelot
# Chipyard already declares Ocelot at generators/boom; initialize that specific nested dependency.
git -C 3rdparty/chipyard submodule update --init generators/boom
git submodule status
git -C 3rdparty/chipyard submodule status generators/boom
```

For cloning an existing parent repository use `git submodule update --init 3rdparty/chipyard 3rdparty/riscv-ocelot` and initialize `generators/boom` **within** Chipyard as above. Further Chipyard nested dependencies are selected and initialized per its own setup scripts and requirements; do not assume two top-level submodules alone constitute a buildable SoC. Preserve `3rdparty/chipyard/.gitmodules`, use `git submodule status` and `git diff --submodule=log` as verification, and avoid recursive initialization of every large optional dependency unless required for the chosen build.

**No direct modifications to Tenstorrent's public GitHub repositories are authorized or implied by this spec.** This package does not know the URL of the user's actual parent repository, so it cannot claim to have added submodules there. Implementation may use project-owned adapters, config fragments, or versioned patch sets (with pinned base SHA). If forked patches are required, record fork URL/commit and ensure the parent tracks the intended fork gitlink.

## 2. Single canonical CPU used for a Chipyard build

Tenstorrent Chipyard's `bobtail/main` `.gitmodules` already declares:

```ini
[submodule "generators/boom"]
    path = generators/boom
    url = https://github.com/tenstorrent/riscv-ocelot.git
```

Thus **Chipyard compiles its nested `3rdparty/chipyard/generators/boom`**, not the separate `3rdparty/riscv-ocelot` directory. The direct submodule is an explicitly pinned upstream source/reference for inspection and preparing changes; it is **not** a second independent processor. The current observed `generators/boom` gitlink in Chipyard `bobtail/main` is `b2c6d5a8eef1ab93cb70304cb3f878d54f492886`; this is a source observation, **not a permanent desired pin**. Record the actual commits at setup time.

`PLAT-01` Verify both submodules exist and have the expected remotes, branch provenance, SHA and clean status. `PLAT-02` Verify Chipyard's nested Ocelot SHA; the standalone Ocelot checkout and nested build checkout must use the **same source revision** for any direct comparison, or contain an explicit documented/approved patch delta. `PLAT-03` Reject builds that accidentally compile the standalone copy while attributing results to the nested copy. `PLAT-04` Record the complete dependency revisions (Chipyard + generators/boom + necessary Rocket/TileLink/cache dependencies). `PLAT-05` If source changes are needed, maintain their diff and tested base revision in project-controlled source/patches; avoid untracked edits in third-party trees. `PLAT-06` Record license and reuse notices of both sources and third-party components. A CI build must not fetch fresh moving branch HEADs to replace the parent gitlink pins.

Quick version evidence (run after initialization):

```bash
git -C 3rdparty/chipyard rev-parse HEAD
git -C 3rdparty/riscv-ocelot rev-parse HEAD
git -C 3rdparty/chipyard/generators/boom rev-parse HEAD
git -C 3rdparty/chipyard submodule status generators/boom
git status --short
git diff --submodule=log
```

Do not assume `git submodule add -b` has automatically aligned the two Ocelot gitlinks: the nested commit is controlled by Chipyard, not by the independent checkout's selected branch. If the SHAs differ, synchronize explicitly (and update committed gitlinks) or document a versioned compatibility decision before running tests.

## 3. Upstream capability facts that affect the target

Verified against Tenstorrent source on `bobtail/main`:

| Observation | Upstream path | Required project action |
|---|---|---|
| Ocelot extends BOOM/SonicBOOM, with a vector unit using an extended Open Vector Interface, in-order vector issue, a request queue/PNR, detached vector load/store unit and augmented LSU | `riscv-ocelot/README-TT.md` | Identify where CacheFlex access/bridge instructions enter issue/commit, OVI and both LSU domains; do not assume the existing vector LSU already implements SPM ordering. |
| Upstream documents **no precise vector exception support** | `riscv-ocelot/README-TT.md` | Blocking capability gap for faulting speculative CacheFlex instructions, context switching and paper-mechanism compatibility until RTL proves a precise-boundary solution. |
| `BoomCoreParams` contains `enableVector`, `setvLen` and `setvMemDataBits` | `riscv-ocelot/src/main/scala/common/parameters.scala` | Parameterize and test complete relevant RTL; the presence of a parameter alone is not proof of the target widths. |
| `WithVector(coreWidth: Int)` currently **hardcodes `setvLen = 256`** and sets `setvMemDataBits` to DCache `rowBits` | `riscv-ocelot/src/main/scala/common/config-mixins.scala` | Add project-owned VLEN-aware configuration/patch; audit all width-dependent arrays, shifts, counters, debug interfaces and bus serialization; do not treat the `WithVector(1..4)` integer as VLEN. |
| `SmallBobcatConfig`, `MediumBobcatConfig`, `LargeBobcatConfig`, `MegaBobcatConfig` choose `WithVector(1..4)` for issue width | `chipyard/generators/chipyard/src/main/scala/config/BobcatConfigs.scala` | Use one pinned existing configuration to establish the **unmodified 256-bit reference**, then create distinct 512/1024/2048-bit configuration names and capture elaboration artifacts. |
| Chipyard includes `tests/rvv/` with vector bring-up, memory, segment and speculation tests | `chipyard/tests/rvv/` | Run supported tests as upstream baseline; extend with independent FP16, tail/mask and CacheFlex tests for each target width. |
| VFP RTL includes FP16 data signals and operations | `riscv-ocelot/src/main/resources/vsrc/vpu/tt_vfp_unit.sv` | Establish by end-to-end tests which FP16 operations, IEEE semantics and toolchain ISA strings actually work; signal names are not an FP16 compliance certificate. |

## 4. Precise width and ISA conformance requirements

The three intended new RISC-V core configurations are **VLEN=512, 1024, 2048 bits**. Upstream `WithVector`'s observed VLEN=256 **does not satisfy any of these** and cannot be relabeled. For each candidate width, separately record `setvLen`, `setvMemDataBits`, effective lane count and SRAM widths, completed Chisel elaboration, generated RTL, executed `vlenb` (64/128/256 bytes), `vsetvli` behavior, FP16 vector FMA correctness, masked/tail stores, fully live vector-register save/restore, random stalls and any synthesis/clock bottlenecks. Log whether the vector memory path transfers 1/2/4 CacheFlex 64-byte slots over a narrower physical bus; a serialized implementation is acceptable if architecturally correct. Absence of precise vector exceptions must never be silently worked around by a simulator-only implementation while labeling the hardware equivalent.

The 512-KiB 8-way private-L2/64-byte-line cache hierarchy, bank-arbitrated SPM read port, SPM LSQ (32 LQ/48 SQ in the paper), owner checks, and dual-LSQ bridge handling are **CacheFlex targets**, not currently verified Ocelot/Chipyard features. Chipyard may expose shared/outer cache generators whose topology differs from the paper's **per-core private L2**. `PLAT-07` identify the chosen coherent cache module and exact core-private path/transaction interface before deciding whether to adapt an existing block or add a private L2. `PLAT-08` prove line/way capacity, dirty eviction/coherence, source non-allocation and remaining normal-cache ways; do not count a separate new SRAM as repurposed L2. `PLAT-09` prove exception, replay, squash/commit, PNR and detached vector-memory ordering relationships with CacheFlex bridges. `PLAT-10` preserve the scalar and conventional RVV baseline behavior when CacheFlex is disabled.

## 5. Test/build gates for this source combination

| Gate | Stimulus and evidence | PASS definition |
|---|---|---|
| `TT-01` Checkout integrity | Pin/check outer, nested, and direct Ocelot revisions; inspect `.gitmodules` | Reproducible clean source state; any mismatches accounted for |
| `TT-02` Unmodified scalar SoC | Run documented Chipyard scalar smoke in available supported simulator | Executable runs and output matches oracle; not only successful elaboration |
| `TT-03` Unmodified Bobcat RVV | Run existing `SmallBobcatConfig` (or validated larger profile) + selected `tests/rvv` | Core executes vector tests at its **observed** width, expected baseline artifacts saved |
| `TT-04` Width variants | Generate independent VLEN=512/1024/2048 configuration artifacts | Three Chisel/RTL elaborations and simulator readback `vlenb=64/128/256`; failures marked BLOCKED |
| `TT-05` FP16 and full-register fidelity | FP16 arithmetic, vector masked load/store and register roundtrip | Every tested element correct against independent oracle at each configured width |
| `TT-06` Core memory readiness | Trace vector LSU, scalar LSU, PNR, ROB retirement, exception and flush, cache hierarchy | Documented implementable hooks for SPM queue, bridge atomics/ordering and precise traps; missing paths are blockers |
| `TT-07` CacheFlex datapath | SPM load/store/copy/writeback + lazy way conversion | Data-correct in RTL sim with nonzero SPM access/bridge counters, no coherence violation |
| `TT-08` Exception/OS correctness | Page faults, squash, concurrent LSQ hazards, preemption | Precise architectural effects and retained-order state demonstrated or `NOT_IMPLEMENTED`; without this, no paper equivalence |
| `TT-09` FPGA suitability | U50/U50LV part-specific synth/place-route/on-board runs separately per width | Report measured fit, timing, bitstream, executed tests. No presumptive support until actual U50 SKU, deployed bitstream and hardware tests are verified |

A documented Tenstorrent Ocelot/Chipyard **simulation launch example** from `riscv-ocelot/image-guide.md` is `make -C sims/vcs CONFIG=SmallBobcatConfig debug` after the documented setup and with a licensed VCS installation; it is not a ready-made 512/1024/2048 build command. The same guide documents optional Verilator `RocketConfig` smoke and Chipyard `tests/rvv/` binaries. Do not promise an unsupported simulator/configuration combination; validate build dependencies (including proprietary VCS/Verdi when needed) first. Keep all generated outputs outside source submodules where practical.

## 6. Evidence required for any claimed readiness

Every report records parent SHA and `.gitmodules`, Chipyard commit, nested Ocelot commit, direct Ocelot commit, patchset hash, chosen `CONFIG`, simulator/toolchain version and license availability, VLEN bits, `vlenb`, `SEW`/`LMUL`/active `vl`, vector memory beat width, L1/L2 topology, FP16 execution checks, exception status, measured cache traffic, test seed, source/binary hashes, test logs and exact outcome `PASS|FAIL|BLOCKED|NOT_RUN`. The paper's Arm SVE gem5 result set remains a **separate** reproduction environment (see `PAPER_REPRO_SPEC.md`). A 12nm ASIC area number or Arm-gem5 speedup is not Ocelot FPGA evidence.

## 7. Upstream references (frozen when implementing)

- https://github.com/tenstorrent/riscv-ocelot/tree/bobtail/main
- https://github.com/tenstorrent/riscv-ocelot/blob/bobtail/main/README-TT.md
- https://github.com/tenstorrent/riscv-ocelot/blob/bobtail/main/src/main/scala/common/config-mixins.scala
- https://github.com/tenstorrent/riscv-ocelot/blob/bobtail/main/src/main/scala/common/parameters.scala
- https://github.com/tenstorrent/riscv-ocelot/blob/bobtail/main/image-guide.md
- https://github.com/tenstorrent/chipyard/tree/bobtail/main
- https://github.com/tenstorrent/chipyard/blob/bobtail/main/.gitmodules
- https://github.com/tenstorrent/chipyard/blob/bobtail/main/generators/chipyard/src/main/scala/config/BobcatConfigs.scala

## 7A. Selected-SoC Linux guest target

`SRC-LNX-01` The pinned Chipyard-nested Ocelot, TileLink/interconnect, boot ROM and U50 target configuration shall also build and execute a real RV64 Linux guest with a compatible supervisor VM, SBI, timer/interrupt controller and DTB. A generic upstream Chipyard or BOOM Linux demo does not qualify the selected Ocelot + vector + U50 configuration. Maintain version-pinned Linux/firmware build sources and Linux+CacheFlex driver patches distinct from Tenstorrent submodule changes.

## 8. Ocelot/Chipyard-to-U50 FPGA export and host integration

The selected FPGA is a **production Alveo U50 PCIe accelerator card**. Chipyard's standard simulation harness and FireSim targets are **not proof of U50 support**; any U50-specific bridge and FPGA shell integration must be developed and tested. Export or elaborate the *single* canonical Chipyard nested Ocelot instance into a synthesizable SoC top, identify all vendor-incompatible behavioral or simulation-only constructs, and define one authoritative compilation path from Chisel through generated Verilog/SystemVerilog to Vivado.

The U50 top must provide a board/platform clock+reset tree, reset sequencing after HBM initialization, host AXI-Lite control registers, RISC-V instruction/data address mapping, AXI-compatible access to HBM2 via a legal interconnect, a debugging/trace data path, and synchronization for independent clock domains. The interface between BOOM's TileLink fabric/private-L2 and the selected HBM access path must be explicitly documented and verified with protocol assertions; do **not** treat an unmodified Rocket Chip/Chipyard DDR controller model as an FPGA-ready U50 HBM controller.

Choose and freeze one of the two board integration strategies in `U50_PLATFORM_SPEC.md` before accepting a hardware bitstream: (A) a Vitis-compatible RTL kernel with the AMD U50 shell/XRT, or (B) a Vivado board-aware custom RTL top with complete PCIe/HBM/control integration and a documented recovery path. The planned default is **A, conditional on a licensed, supported platform version and the ability to package an autonomous RISC-V RTL kernel**. Record every IP license, simulator and shell dependency; a source-only synthesis proof need not wait for licensed hardware access, but a hardware PASS must have a genuine board receipt.

The U50 may be physically constrained in 2048-bit vector mode. The build shall not claim that syntactically parameterized RVV or a software-emulated long vector is a proven 2048-bit implementation. More-specific memory, FPGA, host and measurement requirements are in `U50_MEMORY_SYSTEM_SPEC.md`, `FPGA_SPEC.md`, `HOST_CARD_INTERFACE_SPEC.md`, and `U50_TEST_SPEC.md`.
