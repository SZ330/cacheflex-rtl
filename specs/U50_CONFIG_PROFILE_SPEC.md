# U50_CONFIG_PROFILE_SPEC.md — Concrete Ocelot/Chipyard Configuration Matrix

**Authority:** project-design extension; Tenstorrent `riscv-ocelot` currently sets `setvLen=256` in `WithVector`. The names below are required **new build identifiers**, not classes already present upstream. This specification gives an explicit target parameter matrix without promising fit/timing on the physical card.

## 1. Architectural and microarchitectural parameters

| Build profile | BL or CF | `BoomCoreParams.setvLen` | RVV `vlenb` | Full LMUL=1 FP16 count | SPM 64B slot count |
|---|---|---:|---:|---:|---:|
| `OcelotReference256` | stock diagnostic | 256 | 32 | 16 | n/a |
| `U50CacheBaselineVLEN512` | BL | 512 | 64 | 32 | n/a |
| `U50CacheFlexVLEN512` | CF | 512 | 64 | 32 | 1 |
| `U50CacheBaselineVLEN1024` | BL | 1024 | 128 | 64 | n/a |
| `U50CacheFlexVLEN1024` | CF | 1024 | 128 | 64 | 2 |
| `U50CacheBaselineVLEN2048` | BL | 2048 | 256 | 128 | n/a |
| `U50CacheFlexVLEN2048` | CF | 2048 | 256 | 128 | 4 |

All three target VLENs must preserve full RVV architectural state, `vsetvli` active element behavior, tail/mask and FP16 FMA results. The baseline/CF variants shall have the same vector issue, arithmetic, cache/HBM clock and tiling policy **except** for the architectural CacheFlex SPM modifications. The `WithVector(coreWidth)` integer in upstream config files represents a vector **issue interface width**, not VLEN bits. Do not rename `WithVector(4)` as a 512-bit/2048-bit mode.

## 2. Parameterization audit

`CFG-01` modify `WithVector` through a project-owned versioned patch or configuration overlay so that VLEN comes from a single numeric setting rather than hardcoded 256. `CFG-02` audit all Ocelot Chisel `setvLen`/`vLen` and SystemVerilog `VLEN=256`/`VLEN=128` defaults, including `tt_briscv_pkg.svh`, `tt_vec_regfile.sv`, `tt_vfp_unit.sv`, `tt_vec_idp.sv`, `tt_mask_fsm.sv`, `core_harness.v`, debug interfaces and OVI/LSU path; eliminate truncation, overflow and incorrect bit-count assumptions. `CFG-03` verify that fixed-width counters/iterators scale to 256 bytes and 128 FP16 elements, including `LMUL`, memory-burst segmentation and `vstart` handling. `CFG-04` keep `setvMemDataBits` and actual DCache `rowBits` as separately reported quantities; they are not necessarily equal to VLEN. `CFG-05` maintain clean disabled-CacheFlex operation, with unchanged scalar behavior.

`CFG-06` expose a machine-readable profile manifest containing `build_profile`, `VLEN_BITS`, `ELEN`, allowed `SEW` and `LMUL`, supported FP16/FP32/FP64 RVV features, `setvMemDataBits`, physical FP16 lane count, RISC-V toolchain ISA string, BootROM/guest addresses, ISA extension version and FPGA result status. `CFG-07` ensure the actual guest `vlenb` CSR corresponds to the generated RTL profile, and that the host U50 `VLEN_BITS` register gives the same configuration. `CFG-08` require widths 512/1024/2048 as **three physical hardware configurations**, not a runtime software switch if the synthesized datapath is fixed. `CFG-09` prove that the width can be compiled and run with a legal hardware LSQ/OVI configuration and correct OoO precision/bridge checks when CacheFlex is enabled.

## 3. Test and outcome matrix

`CFG-T01` upstream 256-bit profile passes RVV bring-up; `CFG-T02` each target BL profile elaborates; `CFG-T03` each CF profile elaborates; `CFG-T04` per-profile RVV numerical and SPM test receipts; `CFG-T05` per-profile U50 timing and resource report; `CFG-T06` per-profile bitstream and host upload/execute data receipts on real card. If a width fails, mark its `rtl`, `synthesis`, `placed_routed`, `board` status **independently**. An explicit `fpga_board=UNSUPPORTED` at VLEN 2048 does not invalidate a 2048-bit RTL-correctness pass, and is not permission to change the user requirement silently.

## 3A. Mandatory per-width Linux qualification

`CFG-LNX-01` For each of the six project BL/CF VLEN profiles, record independently the `linux_kernel_build`, `linux_boot_pid1_rtl`, `linux_boot_pid1_u50`, `linux_rvv_userspace`, `linux_cacheflex_userspace`, `linux_two_task_preemption` and `linux_bl_cf_benchmark` status. The upstream 256-bit diagnostic is additional and not a substitute. A scalar-only Linux boot shall not cause Linux RVV or CacheFlex claims to pass.

## 4. Relationship to paper configurations

The paper's labels `VL=4`, `VL=8`, `VL=16` correspond to vector registers of **512, 1024 and 2048 bits** in Arm SVE. The RISC-V build identifiers contain `VLEN` in bits; the RVV CSR `vl` is the active element count, determined by software `vsetvli`/`vsetvl` and SEW/LMUL. Do not use “VL=16” as an RVV active-element setting. For a full `SEW=16, LMUL=1` vector the max active element counts are **32/64/128**, respectively; RVV stripmining will use smaller values for short or tail iterations.
