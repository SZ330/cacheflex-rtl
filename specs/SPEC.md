# SPEC.md — CacheFlex FPGA CPU Readiness and Paper-Aligned Co-Design

**Version:** 2.1 (U50 full-stack specification with mandatory Linux boot and CacheFlex Linux support, 2026-11-21). **Status:** Tenstorrent CPU/Chipyard source selected; **AMD Alveo U50 production is the target board**, with precise SKU/serial, deployment shell, tooling, VLEN fit, CacheFlex semantics and hardware tests unverified.

## 1. Objective

Specify and validate a hardware/software co-design that can (i) assess whether a specific FPGA-capable CPU can implement CacheFlex, (ii) develop the missing ISA/compiler/runtime/RTL/verification components, (iii) demonstrate functional execution of vectors with VLEN=512,1024,2048 bits, and (iv) reproduce the *published* CacheFlex experiments in the original Arm SVE gem5 artifact before making separate claims about an RVV FPGA implementation, and (v) **boot RISC-V Linux on this Ocelot/U50 system and execute CacheFlex-aware Linux userspace programs with correct OS protection, scheduling, trap behavior and BL-vs-CF performance comparisons.** Deliver tooling and validated interfaces even when a full OoO FPGA processor or performance target is not yet feasible.

## 2. Scope boundaries

**PAPER:** single Armv8-A SVE OoO core; private L2 partially converted to a software-managed scratchpad; dedicated SPM LSQ; coherent explicit bridges; seven FP16 GEMM shapes; fused attention; full LLaMA-3.2-1B/BERT-Base *layer* components in prefill; 12nm ASIC area/energy estimation. Original experiments use 512/1024/2048 for Figs 2/7, but 2048 only for Fig 8 and 512/2048 only for Fig 9/Table IV.

**PROJECT:** use Tenstorrent `riscv-ocelot` (BOOM-based RVV CPU) and `tenstorrent/chipyard` `bobtail/main` as Git submodules in parent `3rdparty/`; determine whether this selected CPU and the AMD Alveo U50 FPGA can implement the design; port the architectural idea to RVV/custom RISC-V instructions; maintain toolchain/OS interfaces and executable tests; extend unreported paper cases (e.g., Fig 9 at VLEN=1024) as **new** experiments. No multi-core scaling result, ASIC 2.5 GHz FPGA claim, or paper-identical energy without a calibrated power model.

## 3. System architecture contract

**Target implementation source contract:** The selected CPU is Tenstorrent `riscv-ocelot`, its SoC framework is Tenstorrent `chipyard`, and its target PCIe accelerator card is AMD Alveo U50; both must be tracked as parent-project Git submodules beneath `3rdparty/`. Use `PLATFORM_INTEGRATION_SPEC.md` for exact paths, version alignment, Chisel/config integration and hardware readiness gates. Chipyard already vendors Ocelot as its nested `generators/boom` submodule; that nested checkout is the Chipyard build source. The CPU target is **not yet** a demonstrated VLEN=512/1024/2048 or private-L2 CacheFlex implementation; upstream sets 256-bit VLEN in `WithVector` and documents absent precise vector exceptions. These are blockers to prove resolved, not omissions permitted by the specification.

The programmable path is `application -> compiler / asm / encoder -> OS/runtime SPM interface -> CPU OoO decode/commit -> ordinary LSQ and dedicated SPM LSQ -> L1D and repurposed private L2 -> L3/DRAM`. The SPM domain is thread-private, non-coherent and directly addressed; `spm_cp`/`spm_wb` are the only specified coherent regular-memory bridges. Ordinary non-SPM L2 ways remain cache ways. Architecture, OS, and compiler teams must agree on the same versioned ISA and ABI artifacts before integration.

## 4. Required vector width configuration

| Paper Arm SVE notation | Architectural SVE width | Proposed RVV FPGA VLEN | Vector bytes | 64-byte SPM slots per full vector |
|---:|---:|---:|---:|---:|
| VL=4 | 512 bits | 512 bits | 64 | 1 |
| VL=8 | 1024 bits | 1024 bits | 128 | 2 |
| VL=16 | 2048 bits | 2048 bits | 256 | 4 |

For FP16, a full-width, LMUL=1 RVV vector can contain 32/64/128 elements respectively. Software must be vector-length agnostic and correctly mask tails; RVV's *runtime active element count* `vl` is not the fixed hardware VLEN. Required support for alternate `SEW`, `LMUL`, and stripmining must be defined by the approved target architecture.

## 5. Top-level requirements (shall)

`SYS-01` Record the chosen CPU RTL revision, ISA extensions, vector datapath, OoO behavior, cache organization, prefetch features, board, device and tool versions, and gaps in a readiness matrix.

`SYS-02` Freeze a versioned ISA/ABI contract for seven CacheFlex instructions; propose any RISC-V encodings for approval rather than inventing official opcodes.

`SYS-03` Provide conventional/cache baseline and CacheFlex/SPM variants running identical FP16 numerical workloads with independent correctness references.

`SYS-04` Support all three VLEN bit widths in source build, emulation, RTL configuration and relevant FPGA implementation, or explicitly mark each unsupported stage.

`SYS-05` Test SPM owner isolation, slot conversion, dirty eviction, cross-domain RAW/WAW/WAR ordering, squash, exceptions, retired bridge completion, and context switches.

`SYS-06` Keep canonical Figure 2/7/8/9/Table IV paper cells and the associated best tilings untouched; any added 1024-bit case is stored in `extensions/` and excluded from paper comparison.

`SYS-07` Maintain traceability for every experiment: config+revision, VLEN, shape, tiling, baseline/CF variant, executable, output checksum, logs, gem5/RTL stats, clock, and environment.

`SYS-08` Enforce explicit pass/fail/blocked labels. Never change an approved spec, substitute a narrower vector, or drop failed cells to make an aggregate look successful.

`SYS-09` Commit output summaries and raw artifacts separately. Changes to architecture semantics, selection of the final CPU/board, and claims of paper-equivalent performance must be based on an explicitly approved technical baseline and supporting measurements.

`SYS-10` The parent repository shall have Git submodule entries for `3rdparty/chipyard` and `3rdparty/riscv-ocelot`, pinned to reproducible SHAs. The build must identify and validate the Chipyard-nested `generators/boom` Ocelot gitlink and reject unexplained source divergence.

`SYS-11` The Ocelot/Chipyard implementation shall include a reproducible baseline RVV (currently `setvLen=256`) before attempting project target VLENs 512/1024/2048. No upstream support claim may rely only on parameter presence or source-level FP16 logic.

`SYS-12` The precise vector exception gap, OVI/PNR commit ordering, and private-L2 topology must be explicitly measured/designed before asserting CacheFlex is paper-mechanism equivalent.

`SYS-13` The design target is AMD Alveo U50 production (`A-U50-P00G-PQ-G`, unless the physically available board is an LV SKU). Device/board identification, CATTRIP protection, host PCIe integration, HBM access, power/airflow checks and physical timing closure are required before on-card tests.

`SYS-14` Provide a versioned PCIe-host-to-RISC-V control/data interface and a reproducible host-mediated boot/run/result mechanism. On-card bare-metal execution is the first runtime milestone; **Linux boot and Linux-integrated CacheFlex support are mandatory, separately verified end targets** rather than optional extensions. Bare-metal success cannot substitute for Linux boot or protected CacheFlex Linux operation.

`SYS-15` Distinguish *U50 native hardware*, *U50 platform hardware emulation*, *Ocelot RTL simulation*, *paper Arm gem5*, and *unexecuted specifications*. Never mark a hardware pass from simulation results.

`SYS-16` All U50 hardware modes shall account for physical device variant, HBM2 subsystem, SLR crossings, XRT/Vivado/Vitis build constraints, board thermal protection, and exact deployed shell version.

`SYS-17` Build and boot a real RV64 guest Linux kernel on Ocelot instantiated by the selected Chipyard configuration, first with conventional L2, then with CacheFlex RTL present and enabled. Provide Linux kernel/Image, real initramfs/PID1, DTB, M-mode SBI firmware, timer/interrupt/MMU/console support and host-visible complete boot evidence. This is distinct from host Linux running XRT.

`SYS-18` Linux integration of CacheFlex is a first-class research deliverable: privileged kernel allocation, versioned userspace API, precise RVV/SPM exception handling, scheduler context save/restore, memory protection, fault/exit cleanup and real user-space GEMM/attention workloads. Both Linux BL and Linux CF shall be tested at VLEN 512/1024/2048 in independently marked build/simulation/FPGA modes.

`SYS-19` The OS and compiler are not benchmark-only utilities: they shall be developed and tested as hardware/software co-design products capable of producing and running Linux CacheFlex programs. Ocelot's current lack of precise vector exceptions is a required engineering blocker to investigate and resolve, not a reason to remove the Linux goal; a scalar-only Linux boot is an intermediate milestone and must be labeled accordingly.

## 6. Linked design and test contracts

`LINUX_SPEC.md`, `OS_SPEC.md`, `COMPILER_SPEC.md`, `PLATFORM_INTEGRATION_SPEC.md`, `CPU_READINESS_SPEC.md`, `ISA_SPEC.md`, `ABI_SPEC.md`, `BACKEND_SPEC.md`, `MICROARCH_SPEC.md`, `OS_RUNTIME_SPEC.md`, `U50_PLATFORM_SPEC.md`, `U50_CONFIG_PROFILE_SPEC.md`, `HOST_CARD_INTERFACE_SPEC.md`, and `U50_MEMORY_SYSTEM_SPEC.md` define design requirements. `VERIFICATION_SPEC.md`, `U50_TEST_SPEC.md`, `PAPER_REPRO_SPEC.md`, `BUILD_REPRO_SPEC.md`, and `FPGA_SPEC.md` define reproducibility, test coverage and evidence. `RESULT_SCHEMA.json` specifies machine-readable run receipts. `GEMM_WORKLOADS.csv` and `PAPER_EXPERIMENT_MATRIX.csv` define paper-anchored test inputs. This package contains **no coordination or agent-management specification**; it defines technical interfaces and objective success conditions only.

## 7. Stage gates

| Gate | Requirement | Evidence | Result scope |
|---|---|---|---|
| G0 Source lock | Paper and all external source versions fixed | PDF identification, parent gitlinks, Chipyard and nested/direct Ocelot SHAs, reference manifests | Research setup |
| G1 CPU readiness | Ocelot and U50 support evaluated for all three VLENs | Capability matrix, U50 preflight, synthesis estimates, open blockers | Feasibility only |
| G2 ISA/ABI correctness | Proposed opcodes/OS contract approved; instructions checked | Decode tests, emulator and compiler test logs | ISA interface |
| G3 RTL functional | SPM/LSQ/bridge and OS-state tests pass | Formal/directed/randomized logs and coverage | Functional hardware |
| G4 Paper artifact | Official gem5 run suite and JSON comparison pass | 191 canonical runs, smoke and comparator results | Paper reproduction |
| G5 FPGA demonstrator | U50 shell/board, bitstream and independent on-card numerical vector tests pass | PCIe/XRT host logs, HBM checks, timing, resource and waveform/counter evidence | U50 FPGA execution |
| G5L Linux guest boot | Real Linux kernel reaches PID 1 and runs RV64 user ELF on the selected Ocelot SoC; normal L2, first in RTL and then U50 | Complete kernel/SBI/DTB/rootfs logs and card identity | Linux baseline boot; not yet CacheFlex/Linux completion |
| G5C Linux + CacheFlex | Linux kernel driver/UAPI, protected user SPM operations, precise vector/SPM preemption, paired BL/CF workload, at least one U50 board demonstration | Kernel and userspace receipts, two-task isolation, fault tests, memory counters | Linux CacheFlex completed for proven widths |
| G6 Cross-platform analysis | Properly labeled new RVV results and error/bandwidth analysis | Paired BL/CF measurements and caveats | New research, not paper duplication |

Each gate is an independently reportable technical outcome; later-gate blockers do not erase valid lower-level results.

## 8. Undecided design parameters

Exact U50/U50LV board SKU, Ocelot/Chipyard pinned versions and integration patch set, cache porting strategy, microarchitecture clocks, L2 physical organization, custom RISC-V instruction encoding, trap ABI, OS distribution, memory subsystem timing, numerical tolerances, and FPGA resource/thermal budgets are not specified by the paper. Log as `decision_required` with alternatives and impact. If the target core is in-order or RVV-only with no OoO SPM LSQ, it can pass a **functional subset**, not full paper-microarchitecture equivalence.

## 9. Verification evidence requirements

A feature is verified only when it has a frozen spec revision, implementation commit, independently executable test, reproducible command, expected/observed result, and raw log. Aggregate speedup cannot override a failed correctness or memory-safety test.

## 10. U50 target platform and physical board gates

**U50 target is selected, not yet demonstrated.** The primary intended SKU is `A-U50-P00G-PQ-G` (0.85 V). If the actual available card is `A-U50-P00G-LV-G` (0.72 V), apply the LV-specific shell/PCIe/clock requirements instead; the two variants are not silently interchangeable. AMD UG1371 lists Vivado part strings `XCU50-FSVH2104-2-E` for U50 and `XCU50-FSVH2104-2LV-E` for U50LV. Record PCI IDs, serial, flash/platform version, and the installed board file/XDC. All board-dependent design facts and safety requirements are in `U50_PLATFORM_SPEC.md`.

**Host-first execution model.** The U50 is a PCIe card. The project shall provide a reproducible host-visible interface to upload firmware and workload buffers, release and halt the core, read counters and outputs, and recover a failed run. The leading option is an XRT/Vitis platform RTL-kernel wrapper with AXI-Lite control and AXI HBM access; an entirely custom Vivado/PCIe image is an alternate path requiring equivalent host-control, flash-recovery and physical-board proof. Neither is preexisting Ocelot functionality. The host-facing register protocol is specified in `HOST_CARD_INTERFACE_SPEC.md` and must not be confused with RISC-V CacheFlex CSRs in `ABI_SPEC.md`.

**Baseline scope.** Prove an unmodified, 256-bit Ocelot/Chipyard RVV simulator first. Validate 512/1024/2048 independently in RTL simulation and synthesis, then in U50 bitstreams where feasible. Implementing CPU+L1+L2+HBM and a working host control channel is necessary for a real CacheFlex hardware demo; a standalone vector arithmetic IP test is a useful subset but not a CPU/CacheFlex completion.

**Physical-board safety.** AMD UG1371 requires driving `HBM_CATTRIP_LS` correctly: combine both HBM IP CATTRIP outputs when HBM is instantiated, or explicitly drive Low if HBM is not used. A floating pin can trigger repeated card shutdown/reset and create recovery risk. Respect the 75 W card limit, 8 GB HBM and passive-cooling requirements. Do not flash persistent QSPI without a verified recovery path and golden-region protection. `U50_PLATFORM_SPEC.md` is normative for these gates.

**U50 demonstration is not paper reproduction.** The original paper's Arm gem5 DDR4 modeling, 2.5 GHz CPU, 12 nm area, and energy-per-access estimates shall not be presented as measurements from the U50. Hardware comparisons must be same-card baseline vs CacheFlex at a measured FPGA operating frequency, with matching workload and numerical validation.

## 11. Explicit full-stack domain specifications

`HARDWARE_SPEC.md` governs Ocelot/RVV/CacheFlex hardware RTL; `SOFTWARE_SPEC.md` covers guest applications and FP16 kernels; `COMPILER_SPEC.md` covers compiler/assembler/code generation and optional independent compiler research; `OS_SPEC.md` and `LINUX_SPEC.md` specify bare-metal services, mandatory Linux boot and protected CacheFlex Linux operation; `FIRMWARE_SPEC.md` specifies boot and trap entry; `HOST_SOFTWARE_SPEC.md` specifies the U50 host/XRT loader; `SIMULATION_SPEC.md` specifies reference models and RTL evidence; `INTERFACE_CONTRACTS_SPEC.md` is the cross-stack interface freeze; `HW_SW_CODESIGN_SPEC.md` defines coupled tiling/way/width experiments; `INTEGRATION_TEST_SPEC.md` defines integration acceptance. These complement, rather than supersede, the existing detailed ISA, ABI, microarchitecture, FPGA, memory, paper-reproduction and test specifications. The manager is free to choose how engineering tasks are organized; there is no agent-coordination prescription.

## 12. Dedicated L2-vs-CacheFlex benchmark requirement

`SYS-20` In addition to W1–W7 GEMM and attention applications, independently measure **conventional L2 cache performance vs CacheFlex L2/SPM performance** at VLEN=512,1024,2048. Use `L2_PERFORMANCE_SPEC.md` and its `L2_EXPERIMENT_MATRIX.csv` as the authoritative protocol for hit/miss latency, cache bandwidth, conflict/dirty eviction, SPM load/store, coherent staging, way-conversion overhead and full execution ROI. Preserve the same private-L2 physical SRAM, CPU profile and U50 setup for paired modes. Compare both the normal-L2 impact of repurposing ways and the potential SPM benefit; do not assume any speedup. A failure or unsupported U50 configuration must be reported with evidence.
