# CPU_READINESS_SPEC.md — Tenstorrent Ocelot CPU Readiness on Alveo U50

**Authority:** PROJECT feasibility extension. The CacheFlex paper's Arm SVE gem5 core is a *comparison reference*, not proof that any RISC-V FPGA CPU is ready.

## 1. Inputs

The **selected CPU RTL source** is `https://github.com/tenstorrent/riscv-ocelot` on a pinned commit from `bobtail/main`; the **selected SoC source** is `https://github.com/tenstorrent/chipyard/tree/bobtail/main`, pinned in parent `3rdparty/chipyard`. `3rdparty/riscv-ocelot` is a separate top-level submodule, while `3rdparty/chipyard/generators/boom` is Chipyard’s existing nested Ocelot submodule. Reproducibility requires all three commit IDs and any applied patches to be recorded and reconciled (see `PLATFORM_INTEGRATION_SPEC.md`). The **AMD Alveo U50 board family is selected**; confirm actual U50/U50LV SKU, Vivado part, HBM2 interfaces, installed shell, BRAM/URAM and tool versions before hardware-fit claims. The original paper used DDR4; the U50 uses HBM2.

## 2. Capability checklist and proof method

| ID | Capability | Evidence required | Criticality |
|---|---|---|---|
| CPU-01 | RV64 base, MMU/privilege appropriate to runtime | ISA manual, RTL, trap execution | Required for chosen Linux-class path |
| CPU-02 | Full vector RTL and FP16 vector arithmetic, not just advertised V extension | Build flags, `vlenb`, masked arithmetic, numerical test | Required for FP16 GEMM |
| CPU-03 | Compile/instantiate VLEN 512/1024/2048, no hardcoded 512-bit register assumptions | three elaboration logs, registers and datapath assertions | Required for all-width claim |
| CPU-04 | Tail/mask/stripmining behavior correct at all widths | exhaustive short and odd shapes, masked loads/stores | Required |
| CPU-05 | OoO issue/rename/ROB and ability to integrate SPM LSQ | RTL interface inspection and demonstrator | Required for paper mechanism equivalence |
| CPU-06 | Private, physically accessible L2 with way-level control and 64B line size | cache RTL hierarchy, ways/banks, replacement logic | Required for CacheFlex realization |
| CPU-07 | Ability to reserve ways, add bank-arbitrated SPM access without corrupting normal cache | waveform, cache and bus model, timing | Required |
| CPU-08 | Full fault/flush/squash/LSQ hooks for cross-domain bridge | exception/ROB and LSQ analysis | Required |
| CPU-09 | Privileged CSR and context save/restore hooks | trap and switch test | Required for OS support |
| CPU-10 | Working compiler, linker, emulator, bare-metal image build | tool versions and smoke logs | Required for SW integration |
| CPU-11 | FPGA fit at each VLEN (logic, SRAM, routing, clock) | independent utilization/timing report | Required for FPGA demonstration |
| CPU-12 | Trace/measurement infrastructure | cycle counter, SPM traffic counters, waveform access | Required for performance claims |

| CPU-13 | Two parent submodules and Chipyard-nested Ocelot build source aligned | `.gitmodules`, nested gitlink SHA, build source path, version-pinned patch log | Required for reproducibility |
| CPU-14 | End-to-end VLEN scaling from upstream `setvLen=256` to target widths | separate Chisel config, full RTL elaboration, `vlenb`, FP16/masked and multi-beat memory tests at each width | Required; **NOT demonstrated upstream** |
| CPU-15 | Precise vector traps across OoO PNR/OVI/LSU and coherent SPM bridges | fault/squash/ROB commit assertions; complete architectural destination rollback | Required for paper-mechanism equivalence; **upstream known gap** |
| CPU-16 | Truly private L2/way-level direct SPM read path | Chipyard TileLink topology, cache capacity/ways/line, coherence and bank paths | Required; **not inferred from general Chipyard cache support** |

Do not mark a criterion `YES` based solely on a marketing feature list. Record **YES + evidence**, **NO**, or **UNKNOWN**. For YES, identify whether functionality exists upstream or requires an extension.

## 2A. Linux readiness is a mandatory project gate

`CPU-17` Prove **on the selected Ocelot configuration**, not generic BOOM: S-mode/U-mode, supervisor VM (e.g. Sv39), `satp`, `sfence.vma`, TLBs, fault delegation, timer/external interrupts, SBI communications and privileged memory isolation. Record a working RV64 Linux Image/DTB/initramfs boot to PID 1 in RTL and separately on U50; a BOOM README Linux-checkmark is insufficient.

`CPU-18` Validate scalar Linux independently of RVV and CacheFlex, then RVV Linux userspace and protected CacheFlex Linux processes. The documented absent precise vector exceptions must be addressed to qualify full preemptive Linux vector/CacheFlex behavior; scalar Linux with vector disabled may be a milestone but never the final Linux+CacheFlex pass.

## 3. Readiness sequence

**Probe A — repository and toolchain.** Verify parent Git submodules and the nested `generators/boom` gitlink, build an unmodified Tenstorrent Chipyard/Ocelot baseline with a supported simulator, record commits and tool availability, and execute scalar and provided RVV sanity tests before local changes. If no device is chosen, stop the hardware-fit verdict here while preparing parameterization and drivers.

**Probe B — RVV vector basic.** Observe upstream VLEN=256 before porting: current `WithVector(coreWidth)` in `common/config-mixins.scala` hardcodes `setvLen = 256`, and its integer argument is **issue width, not VLEN**. New Chisel configurations must explicitly parameterize `setvLen` and dependent vector/LSU widths. At each target VLEN, read `vlenb` (should be 64/128/256 bytes for VLEN=512/1024/2048), confirm `vsetvli`/`vl` semantics for FP16 with LMUL=1, test masked tails and FP16 vector FMA, then compare with an independent scalar or high-precision reference. Treat unsupported FP16 as blocking rather than silently substituting FP32.

**Probe C — memory and OoO suitability.** Inspect the Ocelot OVI-connected vector issue/request queues, PNR and detached vector LSU, alongside BOOM scalar LSU. Upstream `README-TT.md` states vector exceptions are not precise: this is a **blocking finding** for faulting/squashed CacheFlex bridges and preemption until verified remedied. Trace simultaneous ordinary LSQ and vector accesses; inspect ROB flush/retire hooks; confirm L2 ways can be partitioned while leaving at least one functional cache way. Inspect replacement policy, invalidation/writeback and per-way bank conflicts.

**Probe D — FPGA feasibility.** Synthesize unmodified configurations first, then an SPM subsystem estimate, recording LUT/FF/BRAM/URAM/DSP, achieved frequency, high-fanout and routing bottlenecks. Reevaluate with 2048-bit datapaths and 4x64B SPM slot access. Do not infer FPGA fit from gem5, and do not assert the paper's 2.5GHz model clock on FPGA.

## 4. Readiness report format

`chipyard_commit`, `ocelot_nested_commit`, `ocelot_direct_commit`, `source_patchset`, `chipyard_config`, `cpu_id`, `cpu_commit`, `isa_extensions`, `vlen_bits`, `ooo_capability`, `l1d_bytes`, `l2_bytes/ways/line`, `l2_way_reconfiguration`, `compiler`, `simulator`, `fpga_part`, `resource_estimate`, `fmax_mhz`, `blockers`, `decision_required`, `test_artifacts`, `readiness_level`.

Allowed readiness levels: `NOT_EVALUATED`, `SOFTWARE_ONLY`, `RTL_SIM_READY`, `FPGA_SYNTHESIS_READY`, `FPGA_FUNCTIONAL_READY`, `PAPER_MECHANISM_COMPATIBLE`. Do not collapse these to a single "ready" Boolean.

## 5. Exit criteria

Tenstorrent Ocelot earns `PAPER_MECHANISM_COMPATIBLE` only if it has credible OoO integration points, a reconfigurable 512KiB-class private L2 design supporting 64B slots, dual LSQ support or a documented feasible addition, and legal SPM runtime behavior for all three widths. Lack of any item may still support a useful reduced-scope prototype, but shall be labeled accordingly.

## 6. U50 board-specific readiness checklist

`U50-CPU-01` Read actual card SKU (`A-U50-P00G-PQ-G` or `A-U50-P00G-LV-G`), board ID, serial, image/shell version, XRT status and host PCIe enumeration; preserve raw output. Do not assume U50 and LV use the same supported shell.

`U50-CPU-02` Establish the exact Vivado FPGA part and board XDC; verify clock, reset, `HBM_CATTRIP_LS`, HBM controller, PCIe wrapper and cooling before programming. `U50-CPU-03` Prove bare-metal code can be loaded by a host interface, booted, halted and inspected (even if no OS can boot). `U50-CPU-04` Prove that Chipyard's L2 is core-private or implement a **new core-private, 8-way, 512 KiB** cache with normal-cache/way-reassignment semantics; a shared SoC-level L2 is not automatically equivalent.

`U50-CPU-05` Produce VLEN-specific synthesis reports per SLR and post-route timing. The 256-bit upstream baseline is an additional diagnostic configuration, not a paper width. `U50-CPU-06` Measure the actual vector datapath and HBM transaction width (they may be narrower than VLEN) and prove correct segmentation of 64/128/256-byte architectural vectors. `U50-CPU-07` Verify that full-machine exceptions, replay/commit hooks and thread owner isolation meet `MICROARCH_SPEC.md`; if not, classify the result as a bounded functional subset.

For each width and feature store one of `PASS`, `FAIL`, `BLOCKED`, `UNSUPPORTED` or `NOT_RUN`, a reproducible command, exact SHA, supporting artifact, first failing assumption, and whether the result is RTL simulation, synthesis or U50 board execution. Board feasibility is not a yes/no conclusion for all vector widths jointly.
