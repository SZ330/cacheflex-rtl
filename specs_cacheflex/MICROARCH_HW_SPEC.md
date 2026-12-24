# MICROARCH_HW_SPEC.md — Ocelot Readiness, Microarchitecture, Private L2 & Hardware Profiles

**Scope:** Authoritative hardware RTL specification for Ocelot (`3rdparty/chipyard/generators/boom`), CacheFlex microarchitecture (dual-LSQ, bridges, private L2 way repurposing), HBM/SoC memory contract, readiness gates, and the 10-profile VLEN configuration matrix.

---

## 1. Current `SZ330` Ocelot/Chipyard Baseline & Architectural Reality
Do not assume upstream Tenstorrent limitations remain unfixed, and do not assume local fixes are bug-free—independently verify everything on the pinned `SZ330` SHAs:

- **VLEN parameterization:** `SZ330/riscv-ocelot` + `SZ330/chipyard` already parameterize `WithVector(coreWidth, vLen)` for **`128, 256, 512, 1024, 2048`** (`SmallBobcatV128Config`, `SmallBobcatConfig`, `SmallBobcatV512Config`, `SmallBobcatV1024Config`, `SmallBobcatV2048Config`). However, Ocelot currently instantiates **`DLEN == VLEN` (`NUM_LANE = VLEN / 64`, i.e. 2/4/8/16/32 lanes)**. For U50 FPGA fit at `1024/2048`, record actual SLR utilization and evaluate micro-beat lane decoupling (`HW-015`) if full-width lanes fail placement/timing.
- **RVV correctness, FP16/`Zvfh`/`Zfhmin` ISA policy & exceptions:** `SZ330/riscv-ocelot` includes Wave 1–2 fixes for RVV illegal decode, `vstart`, `VS=Off`, LSU address canonicalization, and FPU edge cases. Ocelot implements vector FP16 arithmetic in `vpu/tt_vfp_unit.sv`, while BOOM's scalar FPU (`decode.scala:294–332`, `FPU.scala`) lacks **`Zfhmin`** (`FLH`/`FSH`/`FCVT.S.H`) and **`Zfh`**. Because standard RISC-V `Zvfh` requires `Zfhmin`, ISA strings, DTBs, and global C compiler `-march` flags MUST **NOT** advertise or target `zvfh`, `zfhmin`, or `zfh` unless and until `Zfhmin` is implemented and qualified in BOOM (`CC-T10`); until then, compile C/C++ with `-march=rv64imafdv` and emit vector-only FP16 `.vv` ops (`vle16`/`vse16` + scoped inline asm/encodings on `uint16_t` buffers). Prove precise vector+bridge trap rollback across BOOM ROB, OVI request queue/PNR, the OVI vector memory path through BOOM's LSU `VGenIO` port (`lsu/lsu.scala`), and the new SPM LSQ.
- **L2 Cache Strategy (Phase-0 Ratified Decision):** Extending SiFive `InclusiveCache` (`3rdparty/chipyard/generators/sifive-cache`, 512 KiB, 8-way, 64 B lines, single-core core-private L2) is **ratified**: add `subBankingFactor = 8` for a dedicated bank-arbitrated full-line 64 B sideband SPM port, 3-bit line state (`X_STATE`) + 16-bit `owner_id`, lazy clean-invalidate / dirty-writeback way conversion, a dedicated non-allocating outer bypass `sourceId` for `spm_cp` (zero normal-way allocation), coherent normal-L2 hit invalidation/update for `spm_wb` and `preserve` spills, and Directory same-tag bypass / MSHR probe race guards (`HW-SAFE-01`). Never count a separate extra SRAM scratchpad as repurposed L2 (`HW-006`, `MEM-002`).

## 2. Configuration Profile Matrix (`CFG-01` – `CFG-09`, `CFG-LNX-01`)

| Build Profile | Mode | `VLEN` (bits) | `vlenb` (B) | FP16 (LMUL=1) | 64B SPM Slots / Vec | Category |
|---|---|---:|---:|---:|---|---|
| `OcelotReference128` | BL | 128 | 16 | 8 | n/a | Diagnostic bring-up |
| `U50CacheFlexVLEN128` | CF | 128 | 16 | 8 | 1/4 slot (sub-slot) | Diagnostic bring-up |
| `OcelotReference256` | BL | 256 | 32 | 16 | n/a | Diagnostic bring-up |
| `U50CacheFlexVLEN256` | CF | 256 | 32 | 16 | 1/2 slot (sub-slot) | Diagnostic bring-up |
| `U50CacheBaselineVLEN512` | BL | 512 | 64 | 32 | n/a | Research target |
| `U50CacheFlexVLEN512` | CF | 512 | 64 | 32 | 1 | Research target |
| `U50CacheBaselineVLEN1024` | BL | 1024 | 128 | 64 | n/a | Research target |
| `U50CacheFlexVLEN1024` | CF | 1024 | 128 | 64 | 2 | Research target |
| `U50CacheBaselineVLEN2048` | BL | 2048 | 256 | 128 | n/a | Research target |
| `U50CacheFlexVLEN2048` | CF | 2048 | 256 | 128 | 4 | Research target |

- `CFG-01..05` Parameterize `VLEN` from a single source-of-truth config (`WithVector(coreWidth, vLen)` where `coreWidth` is issue width, not VLEN); audit all Chisel/SV widths, counters, `vstart`, masks, and memory burst segmentation; report `setvMemDataBits`, DCache `rowBits`, and physical lane count separately; keep disabled-CF baseline untouched.
- `CFG-06..09` Emit a versioned profile manifest matching guest `vlenb` CSR and host `VLEN_BITS` register; treat widths as distinct physical hardware builds; require legal LSQ/OVI/bridge precision when CF enabled.
- `CFG-LNX-01` Track per-profile Linux readiness (`linux_kernel_build`, `linux_boot_pid1_rtl`, `linux_boot_pid1_u50`, `linux_rvv_userspace`, `linux_cacheflex_userspace`, `linux_two_task_preemption`, `linux_bl_cf_benchmark`) independently for all profiles.

---

## 3. Core Hardware & Microarchitecture Requirements (`HW-001` – `HW-019`)
- `HW-001..005` Canonical BOOM/Ocelot core from `3rdparty/chipyard/generators/boom`; single versioned parameter manifest propagated into Chisel, SV, guest `vlenb`, and host registers; full RVV 1.0 needed by kernels (`vsetvli`/`vsetvl`, FP16 FMA if advertised, tails, masks, `vstart`, `vl=0`, stripmining); preserve scalar and non-SPM vector behavior identically when CF disabled.
- `HW-006..008` Repurpose actual on-chip private-L2 SRAM ways (`512 KiB`, `8 ways`, `64 B lines`, `1,024 sets`, `8,192 slots`, `64 KiB/way` reference geometry; measure actual BRAM/URAM mapping). Lazy conversion on first SPM touch: clean victims invalidate; dirty victims write back coherently; line enters `X` state with `owner_id`. Full-transaction bounds check across all 1/2/4 slots (or sub-slot at 128/256).
  - **True Non-Allocating Outer Bypass (`HW-BYPASS-01`):** `spm_cp` MUST NOT route through allocating normal-L2 TileLink `Get` fills; on an L2 miss, it MUST fetch coherently via a non-allocating outer bypass/sideband path so zero normal L2 ways are allocated or evicted. Likewise, `spm_wb` and `spm_deallocate(preserve)` spills MUST coherently update or invalidate any matching normal-L2 hit (never leaving stale data in normal L2 ways) while writing around normal L2 ways on miss.
  - **High-Throughput Full-Line SPM Datapath (`HW-BW-01`):** Direct `spm_ld`/`spm_st` MUST stream full 64 B lines (or full `vlenb` sub-slots at `128/256`) over a dedicated bank-arbitrated sideband SPM port (with a private outer pinning/bridge port), NOT serialized through uncached 8 B L1D MMIO beats.
  - **Concurrency, Deadlock & VPU Safety (`HW-SAFE-01`):**
    1. Guard `InclusiveCache` Directory same-tag bypass and MSHR probe paths against races when SPM ways are allocated, lazily converted, or invalidated concurrently with normal cache misses or host/`tohost` traffic.
    2. Guard BOOM's PTW vs. vector-LSU interlock under Sv39 paging so page-table walks for vector or bridge operations cannot deadlock the LSU/PTW interface.
    3. Fix or cleanly mitigate the upstream Ocelot `tt_vpu_ovi` store hang when `vstart * SEW >= 32 B` for **both unmasked and masked** stores, including rounding the start register group down to the 64-byte beat in `tt_store_buffer.sv` so a store restarting at a register after the first register in its 64-byte beat cannot hang at `VLEN=128` or `VLEN=256` (or wider widths) on BL or CF. Verification MUST include explicit directed **masked and unmasked regular RVV store** regressions on both BL and CF at both `VLEN=128` and `VLEN=256` where `vstart` selects a register **after the first register in its 64-byte beat** (such as `e8`/`m8` with `vstart=32` and `vl>32`, not merely an unaligned element offset in a register starting a beat or the existing `LMUL=1` SPM `V-022` case). This RTL fix is a mandatory prerequisite of **RVV demand paging** on the Alveo U50 (scalar-only Linux `LINUX_SCALAR_ONLY` remains governed by scalar VM-fault gates).
    4. Wire real core `sfence.vma` and `satp` flushes into every TLB used by CacheFlex bridges, validate every 4 KiB page of a `preserve` spill range (only across actually deallocated ways) with 64-bit wraparound protection, and trap precisely on any TileLink `denied`/`corrupt` beat.
    5. Known upstream Ocelot simulation limitation (strided/indexed regular vector memory only, not `spm_ld`/`spm_st`): at `VLEN=2048`, long separate-line strided loads (~23 cycles per separate 64 B line) can exceed BoomCore's 8192-cycle no-commit watchdog assertion in simulation on both BL and CF-OFF (in `results/phase2/known_limitations/long_strided_load/repro.json`, historical reproduction reference `cd09d59`, `vlse16.v` `e16/m4` with 128 B stride passes at `vl=256` with assertions enabled, trips the watchdog at `vl=384/416/448` on both BL and CF-OFF with assertions enabled, and passes at `vl=384/416/448` on both with assertions disabled). Separate conservative SW rule (keeping BL unchanged per `CFG-05`/`HW-005`): shared BL/CF kernels MUST strip-mine `vlse/vsse/vlxe/vsxe` to `<= 256` distinct 64 B cache lines per instruction (`vl * nf <= 256` aligned; `<= 128` if unaligned line-crossing; optional CF-only RTL fix not required; retain BL+CF repro receipt).
- `HW-009..010` Pure `spm_ld`/`spm_st` use the dedicated SPM LSQ and bypass TLB/tag/coherence. `spm_cp`/`spm_wb` allocate paired entries in **both** regular LSU/LSQ and SPM LSQ and enforce all RAW/WAW/WAR hazards:

| Hazard / Scenario | Required Microarchitectural Behavior |
|---|---|
| `spm_cp`: older coherent store → source | Read newest legally ordered coherent value (non-allocating) |
| `spm_cp`: pending dest → younger `spm_ld` (RAW) | Hold or squash/replay until installed; never read stale slot |
| `spm_cp`: pending dest → younger `spm_st` (WAW) | Order younger store behind pending install |
| `spm_cp`: older regular load → bridge (WAR) | Architectural destination update cannot precede older retirement |
| `spm_wb`: older `spm_st` → source | Capture newest legally ordered SPM value |
| `spm_wb`: pending regular dest → younger load/store | Block until coherent installation; no forwarding from placeholder |
| `spm_wb`: source → younger conflicting `spm_st` (WAR) | Preserve read-before-overwrite ordering |
| Branch squash / exception / reset | Zero architectural destination effect; no orphaned ordering metadata |
| Barrier / context switch / deallocate | Fence: drain older in-flight bridges and any applicable retained post-retirement records; context switch (`OS_LINUX_SPEC.md:23–25`): mandatory block outgoing issue → squash younger speculative ops → drain older work and retained records; `spm_deallocate`: block new issue and drain SPM LSQ + retained records (by-retirement completion—visible before or atomically on commit—satisfies post-retirement drain via `O-10`/`ISA-10` RTL proofs) |

- `HW-011..013` Precise trap rollback across ROB/PNR/OVI/regular-LSQ/SPM-LSQ (including mid-multibeat traps); privilege-check `spm_config`/`spm_allocate`/`spm_deallocate`; bounds+owner-check all user ops; drain/revoke/wipe-or-spill cleanly on deallocation, context switch, or reset with zero cross-owner leakage.
- `HW-014..017` Strictly synthesizable hardware top (no DPI/behavioral models); legal AXI/TileLink backpressure, CDC, and 4 KiB burst splitting; keep architectural `VLEN` decoupled from external memory beat width (serialize legally over narrower buses); expose host control/reset/counters without overflow; include protocol/ordering assertions.
- `HW-018..019` Mandatory Linux hardware readiness: S/U privilege modes, Sv39 MMU, `satp`/`sfence.vma`, TLBs, trap/interrupt delegation, timer/PLIC/CLINT, SBI path, console/mailbox, and full preemptive RVV+SPM state capture.

**HW-SAFE-01 Known Upstream Ocelot Vector-Memory Errata (Software Restriction):** Two pre-existing upstream Ocelot (`SZ330/riscv-ocelot`) baseline defects outside the CacheFlex datapath and kernel shapes are documented as known limitations rather than fixed in the current baseline: (a) `vlseg` segment loads occupying 8 vector registers (`nf * EMUL == 8`) return wrong data at `VLEN >= 512` and `vl = VLMAX` (specifically `vlseg2e8/m4`, `vlseg4e8/m2`, `vlseg8e8/m1`, `vlseg2e16/m4`, `vlseg4e16/m2`, `vlseg2e32/m4`, `vlseg4e32/m2`, `vlseg8e32/m1`; `vlseg8e16/m1` passes, and all nine shapes pass at `VLEN = 256`); and (b) indexed stores (`vsuxei*`/`vsoxei*`) with index `EEW < SEW` spanning more than one index register (`index EMUL > 1`, e.g., `vsuxei16` on `e64/m8`, `vsuxei32` on `e64/m8`, `vsuxei16` on `e32/m8`) use wrong indices even at `vstart = 0`. Guest kernels, runtime libraries, and compiler lowering MUST NOT emit these two shapes on the current Ocelot baseline (neither is required by CacheFlex ops, W1–W7 FP16 GEMM, FlashAttention, L2 microbenchmarks, or Linux RVV context save/restore), and the CPU readiness matrix and full-RVV qualification records MUST retain and disclose them explicitly as known upstream Ocelot baseline limitations.

**Arm Reference Microarchitecture (Comparison Only — Not FPGA Targets):** Single-core 2.5 GHz Armv8-A OoO, 5-wide fetch/commit, 8-wide issue/WB, 128 ROB, 80 IQ, 32 reg LQ / 48 reg SQ, 32 SPM LQ / 48 SPM SQ, 64 KiB 4-way L1I/L1D, 512 KiB 8-way private L2 (AMPM prefetcher), 4 MiB shared L3, dual-channel DDR4-2400; 12 nm ASIC overhead = `8,377 µm²` (`2.02%` of L2 area). If U50 reduces queue depths or SPM port counts (`spmLoadPorts`), record as a documented `PROJECT_EXTENSION`.

## 4. Memory System, HBM2, and Host DMA Contract (`MEM-001` – `MEM-021`, `MEM-LNX-01`)
```text
Host XRT / PCIe DMA  <====>  Host-visible HBM2 buffers  (NON-COHERENT: explicit flush/inv handoff)
                                     ^
Ocelot L1I / L1D  --->  Private 512 KiB 8-way L2 (normal ways + X-state SPM ways) ---> TileLink-AXI/CDC ---> U50 HBM2 (SLR0, 32 PCs, 8 GB)
Ocelot SPM LSQ    --->  Dedicated bank-arbitrated SPM read/write path ----^
Bridge Engine     --->  Coordinated regular + SPM queues ----------------^
```

- `MEM-001..009` Core-private L2 SRAM reuse (ways disjoint between cache and SPM); non-SPM ways maintain normal coherence/replacement; host DMA never touches SPM slots; lazy clean-invalidate / dirty-writeback on first SPM touch; `X` state invisible to normal cache; owner+bounds check before side effects; drain+spill/discard on release with zero leakage.
- `MEM-010..011` Multi-slot (`1/2/4` slots at `512/1024/2048`) and sub-slot (`16B/32B` at `128/256`) transfers act as single architecturally ordered ops with legal byte-enables and no adjacent-byte corruption.
- `MEM-012..017` Guard all HBM master requests against out-of-range guest addresses; hold CPU reset until `HBM_READY`; enforce AXI 4 KiB burst boundaries, strobes, IDs, timeouts, explicit SLR0/SLR1 CDC constraints, documented HBM ECC policy, and mandatory `HBM_CATTRIP_LS` wiring.
  - *Ratified guest physical map (aligned to verified Chipyard DTB & U50 shell in `contracts/interface_registry.json`):* Debug `0x0000_0000`, Error `0x0000_3000`, BootROM `0x0001_0000`, SerialTL `0x0002_0000`, MMIO `0x0200_0000`–`0x5FFF_FFFF` (CLINT `0x0200_0000`, L2 Control `0x0201_0000`, PLIC `0x0C00_0000`, UART `0x5400_0000`), and guest RAM / HBM2 starting `0x8000_0000` (bounded by actual shell aperture).
- `MEM-018..021` Prove alternating host/guest DMA ownership at cold and warm cache; reset/cancel cannot expose uninitialized buffers; isolate SPM from guest physical HBM/MMIO; `spm_cp`/`spm_wb` handle dirty L1/L2 lines coherently.
- `MEM-LNX-01` Provide valid Linux RAM/reserved-memory DTB entries (firmware, kernel, initramfs, DTB, DMA, spill backing); SPM ways remain a kernel-managed slot namespace, never Linux page frames.

## 5. CPU & U50 Readiness Checklist (`CPU-01` – `CPU-18`, `U50-CPU-01` – `U50-CPU-07`)

Record `YES + evidence`, `NO`, or `UNKNOWN` per item; never collapse readiness into a single Boolean (use `NOT_EVALUATED | SOFTWARE_ONLY | RTL_SIM_READY | FPGA_SYNTHESIS_READY | FPGA_FUNCTIONAL_READY | CACHEFLEX_MECHANISM_COMPATIBLE`):

- `CPU-01` RV64 base + S/U privilege + Sv39 MMU; `CPU-02` Full RVV + FP16 arithmetic verified against oracle; `CPU-03` Elaboration & datapath scaling across `128 → 2048`; `CPU-04` Tails/masks/stripmining at all widths; `CPU-05` OoO ROB/rename/LSU hooks for SPM LSQ; `CPU-06` Private 512 KiB 8-way 64 B-line L2 way control (`InclusiveCache` extension vs private L2 ratified); `CPU-07` Bank-arbitrated SPM path without corrupting normal ways; `CPU-08` Fault/flush/squash/bridge hooks; `CPU-09` Privileged CSR & context save/restore; `CPU-10` Toolchain + bare-metal image build; `CPU-11` Per-VLEN U50 resource/timing fit; `CPU-12` Cycle/SPM/cache/HBM counters; `CPU-13` Submodule & nested `generators/boom` SHA alignment; `CPU-14` Revalidated `128 → 2048` end-to-end RVV/FP16/multi-beat execution; `CPU-15` Precise vector+bridge traps across OVI/PNR/ROB/LSU; `CPU-16` Verified private-L2 topology; `CPU-17` Ocelot S-mode/Sv39/SBI/DTB Linux boot to PID 1 (RTL + U50); `CPU-18` Scalar Linux → RVV Linux → preemptive CacheFlex Linux progression.
- `U50-CPU-01..07` Card SKU/shell/PCIe ID; Vivado part/XDC/CATTRIP/HBM/cooling; bare-metal host boot/halt/readback; core-private L2 proof; per-SLR synth & post-route timing ascending `128 → 2048`; physical bus beat-segmentation measurement; full exception/owner/ordering check.
- **Memory Subsystem Acceptance (`MS-01..12`):** `MS-01` normal cache + conflict eviction; `MS-02` dirty-victim first SPM takeover; `MS-03` sub-slot & 1/2/4-slot roundtrip (`128 → 2048`); `MS-04` `spm_cp` dirty-source visibility; `MS-05` `spm_wb` host DMA visibility; `MS-06` branch squash & precise fault; `MS-07` two-owner isolation; `MS-08` queue-full backpressure stress; `MS-09` 4 KiB & HBM/SLR boundary; `MS-10` reset mid-traffic; `MS-11` randomized bank conflicts; `MS-12` alternating host/guest DMA ownership.
