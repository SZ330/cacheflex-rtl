# U50_FPGA_HOST_SPEC.md — AMD Alveo U50 Platform, Safety, Register ABI & Host Control Software

**Scope:** Authoritative hardware-platform, electrical safety, synthesis/timing, PCIe/XRT host-card register ABI, and host Linux loader/CLI contract for deploying Ocelot+CacheFlex on **AMD Alveo U50**. Host x86 Linux/XRT controls the card and is strictly distinct from the guest RISC-V CPU and guest RV64 Linux. The U50 card is located at user@u50-board-host.local.

---

## 1. Physical Board SKU & Resource Budgets (`BOARD-001` – `BOARD-015`)
- **Flow A Complete Vitis Toolchain Requirement (`BOARD-VITIS-01`):** Flow A `v++ --link` (`system_link`) of RTL kernels requires a **complete** AMD Vitis 2025.1 installation containing `scripts/xsd/k2f.xsl` (Vivado ML Standard with Vitis HLS-only omits `scripts/xsd/k2f.xsl` and rejects every RTL kernel). `contracts/host_tools.json` and `check-host` MUST probe for `scripts/xsd/k2f.xsl`, record the path of the complete Vitis installation when present, and otherwise mark Flow A `v++ --link` (`BUILD-07b` / `u50-route-*`) as `BLOCKED` with `config.platform_blocker` naming the missing `scripts/xsd/k2f.xsl` (this Flow A check does not alter or waive Flow B safety/preflight prerequisites).
- `BOARD-001` Identify exact physical card SKU before building bitstreams or applying XDCs:
  - Production **U50** (`A-U50-P00G-PQ-G`, 0.85 V, Vivado part `XCU50-FSVH2104-2-E`, PCIe Gen3x16/Gen4x8)
  - Low-voltage **U50LV** (`A-U50-P00G-LV-G`, 0.72 V, Vivado part `XCU50-FSVH2104-2LV-E`, Gen3x4 with LV shell)
  - Never treat U50 and U50LV shells, clocks, or power limits as interchangeable. Archive `lspci`, `xbutil examine`, `platforminfo`, and firmware versions.
  - The physical Alveo U50 host is `user@u50-board-host.local` (authoritative for Phase 4; preflight probes on that host are read-only).

| Resource (AMD DS965 / UG1120) | Whole-Chip Total | `base_5` Dynamic SLR0 | `base_5` Dynamic SLR1 | `base_5` Combined Dynamic |
|---|---:|---:|---:|---:|
| LUT | 872,000 | 351K | 353K | 704K |
| Registers (FF) | 1,743,000 | 703K | 707K | 1,410K |
| DSP Slices | 5,952 | 2,352 | 2,568 | 4,920 |
| RAMB36 Tiles | 1,344 (47.3 Mb) | 552 | 564 | 1,116 |
| URAM288 Tiles | 640 (180 Mb) | 272 | 272 | 544 |
| HBM2 (SLR0 attached) | 8 GB (2×4 GB, 32 AXI PCs; nominal 201 GB/s, peak 316 GB/s) | — | — | — |
| Electrical / Thermal | 75 W card limit; passive cooling (server airflow required) | — | — | — |

*Note:* Dynamic-region numbers are historical UG1120 `base_5` references; actual installed shell `platforminfo` is authoritative. Never quote 316 GB/s HBM peak as sustained workload bandwidth or 300 MHz shell clock as an Ocelot timing guarantee. Routed shell-only (pre-SoC) platform receipts (`U50-P02`, `environment: "fpga_placed_routed"`, `variant: "U50-SHELL-GUEST-STUB"`) sign off timing (`WNS >= 0`, `TNS >= 0`) at the nominal `300 MHz` `ap_clk`, whereas synthesis-only `U50-P01` reports post-synthesis estimates only (`VERIFICATION_SPEC.md` §6); per-width Ocelot SoC clock targets are established separately during full-SoC `BUILD-07`.

- `BOARD-002..006` Choose and freeze integration flow (ratified by human or review-agent approval before bitstream sign-off):
  - **Flow A (preferred, conditional):** Vitis RTL kernel (`.xclbin`) inside supported AMD U50 XDMA/XRT static shell with AXI4-Lite control and AXI4 HBM masters. `ap_ctrl_none` (free-running kernel) with `HOST_REG_BASE = 0x0` is the normative Flow A default; `ap_ctrl_hs` (registers at `HOST_REG_BASE = 0x100`) is optional when explicitly selected in both kernel metadata and host driver.
  - **Flow B (alternative):** Board-aware Vivado custom RTL top (UG1371) with PCIe, HBM IP, host driver, and verified recovery flow.
  - Verify board files/XDC checksums, eliminate simulation-only/DPI constructs, and keep builds reproducible from pinned submodules.
- `BOARD-007..010` **Mandatory Electrical & Board Safety (`ALV-001` – `ALV-009`):**
  - **`HBM_CATTRIP_LS` (AMD UG1371 / AR#72607, pin J18 / official SKU XDC):** On `XCU50-FSVH2104-2-E`, pin `J18` is in HP Bank 68 in **SLR1** (while HBM2 is in SLR0) with `IOSTANDARD LVCMOS18` (the AMD UG1371 master XDC specifies `PACKAGE_PIN J18`, `IOSTANDARD LVCMOS18`, and `PULLDOWN true` for board-level/Flow B constraints). Under **both Flow A and Flow B**, `U50-B03` comparison against the installed AMD UG1371 master XDC on `user@u50-board-host.local` MUST be completed **before any physical board load**.
    - **Flow A (Vitis `.xclbin` in AMD static shell):** The AMD static shell exclusively owns `HBM_CATTRIP_LS` (`J18`) and sets its pad properties (user kernels and kernel XDCs MUST NOT constrain, touch, or re-drive `J18`). Because the `xilinx_u50_gen3x16_xdma_5_202210_1` static shell actively drives `J18` as an output from a shell HBM CATTRIP register, its routed checkpoints show `IOSTANDARD LVCMOS18` in Bank 68 (SLR1) with pad `PULLTYPE` unset (`NONE`/empty); this shell-owned configuration is **acceptable** under Flow A. The linked-checkpoint audit (`fpga/u50/scripts/audit_link_cattrip.py`) MUST verify per `.xclbin` SHA-256 that: (1) `J18` is a single `OUT` port in HP Bank 68 (SLR1) with `IOSTANDARD LVCMOS18`; (2) `J18` has an actively enabled, non-tristate output buffer (e.g., `OBUF`, or an output buffer whose tristate/output-enable is tied permanently enabled, never floating/high-Z) driven exclusively by a static-shell register outside the kernel sampling HBM CATTRIP, with zero kernel cells on the path; and (3) observed pad `PULLTYPE` is `PULLDOWN` or unset/`NONE` (explicitly rejecting `PULLUP`, `KEEPER`, or any other pull value). Before any physical board load (`U50-B03`, `VERIFICATION_SPEC.md` §5), the `U50-B03` attestation MUST identify **each covered `.xclbin` by its SHA-256 digest** (matching the passing `audit_link_cattrip.py` record) and confirm the observed pin/bank/`IOSTANDARD` (`J18`, Bank 68, `LVCMOS18`), observed `PULLTYPE` (`PULLDOWN` or unset/`NONE`), and active shell-only drive against the installed AMD UG1371 master XDC on `user@u50-board-host.local`; the board runner (`fpga/u50/board/board_session.py`) MUST refuse to load any `.xclbin` whose SHA-256 is not covered by that verified audit and `U50-B03` attestation, and `U50-B03` MUST **reject** `PULLUP`, `KEEPER`, any wrong pin/bank/`IOSTANDARD`, any undriven/floating/tristate pad, or any kernel driver or XDC touching `J18`.
    - **Flow B (custom Vivado board top):** Board XDCs (`fpga/u50/xdc/board/*.xdc`) MUST apply `PACKAGE_PIN J18`, `IOSTANDARD LVCMOS18`, and `PULLDOWN true`; confirm XDC pin/`IOSTANDARD`/pull against the installed AMD UG1371 master XDC on `user@u50-board-host.local` during `U50-B03` **before any physical board load**. If instantiating HBM IP, OR `DRAM_0_STAT_CATTRIP` and `DRAM_1_STAT_CATTRIP` onto `HBM_CATTRIP_LS` (with async/false-path SLR0→SLR1 handling); if omitting HBM IP, explicitly drive `J18` **Low** (never create multiple drivers or leave floating!). Floating `HBM_CATTRIP_LS` causes repeated card shutdown/recovery risk.
  - Respect 75 W card power limit and passive airflow; verify thermal telemetry before stress; abort on thermal/power throttling.
  - Close timing (`WNS >= 0`, `TNS >= 0`) with zero unconstrained datapath clocks and explicit CDC/SLR0↔SLR1 constraints.
  - Use volatile programming by default; **never** overwrite golden QSPI recovery flash without a verified recovery route.
- `BOARD-011..015` Verify PCIe enumeration, volatile image load, design ID/`vlenb`/HBM readback, host↔HBM↔core↔host roundtrip, and clean host halt/reset quiescing AXI traffic.

---

## 2. Synthesis, Timing & Completion Categories (`FPGA-LNX-01..02`)
Qualify FPGA synthesis, placement/routing, and on-card execution in **ascending VLEN order `128 → 256 → 512 → 1024 → 2048`** separately for BL and CF (`SPEC.md` §4), subject for offline U50 FPGA build stages (`BUILD-06`, `BUILD-07a`, `BUILD-07b`) only to versioned decision `DEC-SYS22-FPGA-BUILD-OVERLAP-2026-12-30` (`SPEC.md` §4; `contracts/decision_log.md` `R18`; physical on-card execution `u50_board` remains strictly ascending BL before CF). Report per-SLR LUT/FF/BRAM/URAM/DSP, WNS/TNS, achieved clock, congestion, serialized beats, and bitstream SHA-256.

- **Flow-A Vitis Link & Timing/CDC Gate (`BUILD-07b`):** `BUILD-07b` PASS requires the full Flow-A link sign-off (`fpga/u50/scripts/link_signoff.py`): a completed `v++ --link`, routed setup/hold/pulse-width timing clean inside the shell (`WNS >= 0`, `TNS >= 0`, `WHS >= 0`, `THS >= 0`, `WPWS >= 0`, `TPWS >= 0`), zero unrouted nets and zero black boxes, every clock listed in the `.xclbin` AND `ap_clk` in the routed checkpoint reaching at least the stated kernel clock frequency, SHA-256 checksums of `.xo`, `link.cfg`, `.xpfm`, `hw.xsa`, and `.xclbin`, and a `report_cdc` of the kernel instance with zero Critical, Warning, unclocked, or unconstrained CDC endpoints (while archiving the whole-design `report_cdc` alongside it). Under Flow A (`ap_ctrl_none` free-running kernel), a Vitis kernel-level `interrupt` output port is **optional and not required**: the normative supported Flow A completion method is **host polling of `STATUS` (§3, `HOST_REG_BASE + 0x0014`) for completion (`DONE`/`FAULT`) and quiescence (`STATUS.BUSY == 0` required before reusing guest memory or issuing `START`, per §4 and `contracts/interface_registry.json` `host_registers.completion_rules`)**, while **`IRQ_STATUS` (§3, `HOST_REG_BASE + 0x001C`) remains fully implemented as RW1C completion/fault status and is read by the host after the poll loop for the run receipt**. Omitting the optional `interrupt` port on the Flow A kernel top (`cacheflex_top`) prevents the locked U50 platform's non-`ASYNC_REG` interrupt input flop from injecting an unfixable `CDC-2` Warning into kernel `report_cdc` while keeping `BUILD-07b`'s strict zero-Critical/zero-Warning kernel CDC gate intact (`cf_u50_shell_top` retains its registered `interrupt` output for Flow B).
- **Separate FPGA status categories (never collapse into one Boolean):**
  - `FPGA_ELABORATION_PASS` → `FPGA_SYNTHESIS_PASS` → `FPGA_TIMING_PASS` → `FPGA_FUNCTIONAL_PASS` → `SPM_OS_PASS` → `CACHEFLEX_MECHANISM_EQUIVALENT`.
  - Board readiness tags: `U50_BOARD_READY`, `U50_SCALAR_READY`, `U50_RVV_{128,256,512,1024,2048}_READY`, `U50_CF_FUNCTIONAL_{...}`, `U50_CF_FULL_MECHANISM_{...}`, `U50_OS_READY`.
  - **Shell-only (pre-SoC) platform receipts:** Before Ocelot SoC RTL integration, U50 shell builds emit receipts with `runtime_mode: "none"`, `classification: "DIAGNOSTIC_BRINGUP"`, `architecture: "riscv64"`, `build_profile: "none"`, and `variant: "U50-SHELL-GUEST-STUB"`: `test_id: "U50-P01"` (`environment: "fpga_synthesis"`) reports post-synthesis utilization and timing estimates only (`VERIFICATION_SPEC.md` §6, shell `FPGA_SYNTHESIS_PASS`), whereas `test_id: "U50-P02"` (`environment: "fpga_placed_routed"`) signs off routed `WNS/TNS >= 0` at `ap_clk = 300 MHz` (shell `FPGA_TIMING_PASS`). Shell-only receipts never claim `U50_SCALAR_READY`, `U50_RVV_*_READY`, or per-width full-SoC `BUILD-06`/`BUILD-07` closure (`BUILD_REPRO_SPEC.md` §3).
  - **FPGA shell tests & entry-point wrapper requirement:** FPGA shell verification tests MUST reside under `tests/fpga/**` (validated by `scripts/check_fpga.sh`). Wrapper scripts `scripts/flows/u50_synth.sh` and `scripts/flows/u50_route.sh` MUST be landed so `Makefile` targets `u50-synth-<w>` / `u50-route-<w>` (`BUILD_REPRO_SPEC.md` §4) delegate to `fpga/u50/scripts/run_u50_flow.py`, while preserving per-width full-SoC `BUILD-06`/`BUILD-07` gates (reporting honest `BLOCKED` for unintegrated SoC widths rather than substituting shell-only results).
- `FPGA-LNX-01..02` Build U50 bitstreams + host boot path launching **RV64 guest Linux on Ocelot** (normal L2 → CF disabled → CF single-task → CF preemptive two-task). Report width-specific routing/timing blockers honestly as `BLOCKED`/`UNSUPPORTED` rather than dropping or shrinking widths.

---

## 3. Host-to-Card Control Register Map (Little-Endian, 32-bit Word Accesses)
Distinct from guest RISC-V CacheFlex CSRs (`ISA_ABI_SPEC.md` §4). All offsets below are relative to parameterized **`HOST_REG_BASE`** frozen in `contracts/interface_registry.json`: **`0x0000`** under Flow B or Flow A `ap_ctrl_none`, and **`0x0100`** under Flow A `ap_ctrl_hs`/`ap_ctrl_chain` (avoiding collision with AMD XRT `CTRL/GIE/IER/ISR` at `0x0000..0x000C`).

| Relative Offset (`HOST_REG_BASE +`) | Register | Access | Semantics |
|---:|---|---|---|
| `0x0000` | `DEVICE_ID` | RO | Magic `0x43465535` (`"CFU5"`) |
| `0x0004` | `ABI_VERSION` | RO | `[31:16]` major, `[15:0]` minor (initial `0x00010000`) |
| `0x0008` | `CAPABILITIES` | RO | bit0 RVV, bit1 CacheFlex/SPM, bit2 HBM, bit3 counters, bit4 guest reset, bit5 precise vector traps |
| `0x000C` | `VLEN_BITS` | RO | Hardware architectural VLEN: **`128`, `256`, `512`, `1024`, or `2048`** |
| `0x0010` | `CONTROL` | WO/W1P | bit0 `START`, bit1 `HALT`, bit2 `SOFT_RESET`, bit3 `CLEAR_DONE_ERROR` (illegal combos rejected) |
| `0x0014` | `STATUS` | RO | bit0 BUSY, bit1 HALTED, bit2 DONE (sticky), bit3 FAULT (sticky), bit4 HBM_READY, bit5 SPM_ENABLED |
| `0x0018` | `ERROR_CODE` | RO | `0x00` OK; `0x01` illegal cmd/state; `0x02` bad image/bounds; `0x03` HBM/AXI err; `0x04` guest trap; `0x05` timeout; `0x06` SPM/owner fault; `0x07` output check fail; `0x08` ABI/VLEN mismatch |
| `0x001C` | `IRQ_STATUS` | RW1C | Completion / fault interrupt status |
| `0x0020..24` | `ENTRY_PC_LO/HI` | RW | 64-bit guest entry PC (latched on accepted `START`) |
| `0x0028..2C` | `IMAGE_ADDR_LO/HI` | RW | 64-bit guest HBM image base address |
| `0x0030..34` | `IMAGE_SIZE_LO/HI` | RW | 64-bit uploaded image byte length |
| `0x0038..3C` | `RESULT_ADDR_LO/HI` | RW | 64-bit guest HBM result-buffer base address |
| `0x0040` | `RESULT_SIZE` | RW | Result buffer byte limit (`<= 4 GiB`) |
| `0x0044` | `TIMEOUT_CYCLES` | RW | Core-cycle watchdog (`0` = disabled only in debug) |
| `0x0048..64` | `CYCLE`, `SPM_READS`, `SPM_WRITES`, `HBM_BYTES` (`_LO/_HI`) | RO | 64-bit counters (reading `_LO` latches `_HI`, or atomic `SNAPSHOT`) |
| `0x0068` | `HEARTBEAT` | RO | Monotonic forward-progress counter / run state |
| `0x006C..70` | `FAULT_PC_LO/HI` | RO | Guest faulting PC (if trapped) |
| `0x0074` | `RUN_ID` | RW | Host-provided unique run token echoed on completion |
| `0x0078` | `RESULT_CHECKSUM` | RO | Optional diagnostic CRC32 (never replaces independent host oracle) |
| `0x007C` | `RESERVED` | RO | Reads `0`; writes ignored |

- **Register Protocol Rules (`HREG-01` – `HREG-13`):**
  - `HREG-01..07` Guest starts halted until `HBM_READY`; `START` validates `BUSY == 0`, sticky `DONE == 0` and `FAULT == 0` (must be cleared via `CLEAR_DONE_ERROR` or `SOFT_RESET` before restart), and `HBM_READY == 1` (else reject with `ERROR_CODE = 0x01`, preserving any already-latched fault code when `FAULT == 1`), plus `ENTRY_PC` 4-byte aligned inside `[IMAGE_ADDR, IMAGE_ADDR + IMAGE_SIZE)`, `IMAGE_ADDR` and `RESULT_ADDR` 4 KiB aligned, non-zero wrap-free sizes inside the guest DRAM window, and no `IMAGE`/`RESULT` buffer overlap (ABI v1 `0x00010000` has no in-place flag) (else `ERROR_CODE = 0x02`), matching `SPE-132`, `contracts/interface_registry.json` (`HREG-MAP-1`), host library/mock, and FPGA RTL (under Flow A, `ap_ctrl_none` with `HOST_REG_BASE = 0x0` is default and `ap_ctrl_hs` at `0x100` is optional); host syncs DMA to device before `START` and guest invalidates caches before reading; guest cleans/fences before `DONE`; `HALT`/`SOFT_RESET` quiesces CPU/AXI/SPM cleanly with no stale `DONE`; timeouts/faults preserve error receipts; outgoing guest HBM requests are range-guarded against host BARs/control fabric.
  - `HREG-08..13` Bounds-check all descriptors against overflow; forbid overlapping in/out buffers—retaining the host-side prohibition against any separately declared input buffer overlapping `RESULT` (rejected with `U50_E_OVERLAP`, verified by `HOST-T10`, unless explicitly in-place in a future ABI version) alongside the card's strict ABI v1 (`0x00010000`) non-overlap check between `IMAGE` and `RESULT` buffers (rejecting any overlap with `ERROR_CODE = 0x02`, as ABI v1 defines no in-place flag); prevent unvalidated physical HBM/host access; verify warm/cold alternating ownership + mid-run abort; capture guest logs via HBM ring buffer (no assumed UART); emit SHA-traceable receipts (`binary_sha256`, `bitstream_sha256`, `run_id`, `vlenb`, clock, oracle verdict).
  - `CARD-LNX-01` Stage Linux boot bundle (OpenSBI + Linux `Image` + DTB + initramfs), publish verified guest physical addresses/lengths, trigger S-mode handoff, stream complete guest console logs + distinct PID-1 readiness, and enforce kernel panic/watchdog recovery.

## 4. Host Control Library & CLI (`HOST-001` – `HOST-011`, `HOST-LNX-01..02`)
```c
int u50_open(const char *selector, u50_device_t **device);
int u50_read_caps(u50_device_t *, cf_device_caps_t *caps);
int u50_program(u50_device_t *, const char *bitstream_or_xclbin);
int u50_load_guest(u50_device_t *, const char *elf_path, const char *manifest_path);
int u50_upload(u50_device_t *, uint64_t guest_pa, const void *, size_t);
int u50_run(u50_device_t *, uint64_t entry, uint64_t timeout_ms);
int u50_download(u50_device_t *, void *, uint64_t guest_pa, size_t);
int u50_reset(u50_device_t *, unsigned reset_mode);
int u50_get_counters(u50_device_t *, cf_counter_snapshot_t *);
int u50_close(u50_device_t *);
```

- `HOST-001..004` C/C++ library + mock-device unit tests + scriptable JSON CLI (`u50-info`, `u50-load`, `u50-run`, `u50-dump`, `u50-reset`, `u50-bench`). Check SKU, PCIe BDF, XRT/shell/image IDs, and device lock before writes; use legal XRT BO/register APIs under Flow A; return `UNSUPPORTED` for unimplemented ops.
- `HOST-005..008` Log guest PA, size, HBM bank/PC, BO, sync direction, and AXI status; enforce explicit non-coherent host/guest DMA sync; handle PCIe removal, wrong shell, HBM calibration failure, guest trap, watchdog timeout, and thermal trip cleanly without touching golden flash; check airflow/power telemetry before perf runs.
- `HOST-009..011` Non-interactive JSON CLI emitting `RESULT_SCHEMA`-valid receipts (`u50_board` or `fpga_hardware_emulation`); safe counter snapshot reads without disturbing guest SPM state.
- **Reserved Run-Parameter Page, Bare-Metal `CFPB`, Bounded Flush & Card-Side Reserved-Page Enforcement:** Per `contracts/interface_registry.json`, the guest page `[0x8FEFF000, 0x8FF00000)` is reserved in **every boot mode**, while the `CFPB` run-parameter block (magic `0x42504643`) placed in that page is **bare-metal only**. `START` validates control state first (`ERROR_CODE = 0x01`, **except** when `FAULT` is already latched, in which case a rejected `START` preserves the existing `ERROR_CODE` and `FAULT_PC`), then validates address/range bounds (`ERROR_CODE = 0x02`). Completion or fault cache write-back is bounded and MUST NEVER suppress `FAULT`, `ERROR_CODE`, or `FAULT_PC`: a fault is held internally during cache write-back, and the subsequent AXI drain has a bounded reporting deadline—if AXI transactions remain outstanding at expiry, the card MUST publish `FAULT` while keeping `BUSY == 1` until every outstanding AXI transaction is answered, and the host MUST wait for `BUSY == 0` before reusing guest memory. The host library permanently rejects `IMAGE`, `INPUT`, and `RESULT` ranges intersecting the reserved page `[0x8FEFF000, 0x8FF00000)`, the mock device rejects `IMAGE` or `RESULT` ranges intersecting that reserved page, guest programs check `RESULT` against it, and the card-side shell RTL (`fpga/u50/rtl/cf_u50_hreg_ctrl.sv`, landed since `TASK-24` / `contracts/decision_log.md` `R12`) enforces both mutual `IMAGE`/`RESULT` overlap rejection and rejection of any `IMAGE` or `RESULT` range intersecting `[0x8FEFF000, 0x8FF00000)` with `ERROR_CODE = 0x02` (after state validation). Bitstreams packaged before that shell RTL update lacked the card-side reserved-page check and MUST disclose that historical limitation honestly when referenced; all rebuilt bitstreams include it.
- `HOST-LNX-01..02` Accept versioned Linux boot manifests, capture full console through PID 1, distinguish `linux_bl` / `linux_cf_disabled` / `linux_cf_enabled`, and fail cleanly on hang/timeout.

**Host Integration Tests (`HOST-T01..T12`):** `HOST-T01` board/shell enum; `HOST-T02` wrong card/image rejection; `HOST-T03` HBM BO alignment/upload/download; `HOST-T04` scalar boot/run/readback; `HOST-T05` guest ABI/`vlenb` mismatch rejection; `HOST-T06` warm-cache DMA handoff; `HOST-T07` repeated launch/reset; `HOST-T08` trap & timeout receipts; `HOST-T09` host SIGINT produces no false PASS; `HOST-T10` bad PCIe/AXI address rejection; `HOST-T11` power/thermal telemetry; `HOST-T12` per-width BL/CF receipts ascending `128 → 2048`.
