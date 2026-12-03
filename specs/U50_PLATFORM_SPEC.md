# U50_PLATFORM_SPEC.md — AMD Alveo U50 Board and Programming Contract

**Status:** selected target card family, no available board has been identified or exercised. **Authority:** AMD DS965 (U50 Card Data Sheet), UG1371 (U50 User Guide), UG1120 (U50 Gen3x16 XDMA base_5 platform), and AMD's U50 Support & Downloads pages. Source links appear in `SOURCE_REFERENCES.md`. This is a required hardware interface and safety specification, not an agent workflow.

## 1. Device identity and SKU requirement

`BOARD-001`: the primary target is U50 production **A-U50-P00G-PQ-G**, 0.85 V core voltage. The device is **XCU50 UltraScale+**, Vivado part **`XCU50-FSVH2104-2-E`** (UG1371). If the physical card is U50LV **A-U50-P00G-LV-G**, 0.72 V core voltage, the part is **`XCU50-FSVH2104-2LV-E`**, and the allowed Vitis shell/PCIe link modes differ. Identify the exact device before creating any Vivado project or applying an XDC. Do not use U50 power or PCIe assumptions interchangeably with U50LV. Preserve photo or part-label observation, `lspci`, XRT `xbutil examine`, installed platform and firmware version, card serial (redacted in shared logs when necessary), and part/SKU in every U50 experiment manifest.

### Physical resource facts (U50/U50LV *whole chip*)

| Resource | Device total from AMD DS965 |
|---|---:|
| LUT | 872,000 |
| Registers | 1,743,000 |
| DSP slices | 5,952 |
| RAMB36 tiles | 1,344 (47.3 Mb block RAM) |
| URAM288 tiles | 640 (180 Mb UltraRAM) |
| Distributed RAM | up to 24.6 Mb |
| HBM2 | 8 GB (2 × 4 GB stacks) |
| Physical chip layout | 2 SLRs; HBM2 is attached in SLR0 |
| Card electrical budget | 75 W total |
| Card thermal design | passive cooling; controlled server airflow required |

The 8 GB HBM2 has 32 AXI pseudo-channel interfaces. AMD lists nominal bandwidth **201 GB/s**, with **316 GB/s** as a measured peak under specified conditions; neither is a guaranteed achieved throughput for a specific Chipyard traffic pattern. Do not quote 316 GB/s as the normal sustained rate.

### Resource budgets with the *specified* AMD Gen3x16 XDMA base_5 platform

UG1120 documents a reference base_5 Vitis platform with dynamic-region resources **after static-shell deductions**:

| Dynamic resources (reference platform) | SLR0 | SLR1 | Combined |
|---|---:|---:|---:|
| LUT | 351K | 353K | 704K |
| Registers | 703K | 707K | 1,410K |
| BRAM tiles | 552 | 564 | 1,116 |
| URAM tiles | 272 | 272 | 544 |
| DSP | 2,352 | 2,568 | 4,920 |

**These are historical, shell-specific reference values—not a guarantee about a different installed Vitis platform.** The actual supported shell (`platforminfo`), kernel placement constraints, HBM-access placement, platform memory map and SLR-specific resources are authoritative for each build. FPGA fit requires per-SLR accounting and timing, not simply a lower total than the whole-chip totals.

## 2. Required development flow selection

**Flow A (preferred, conditional):** package the Chipyard-generated processor, private L2 and CacheFlex logic as a Vitis-compatible **RTL kernel** for the supported U50 XDMA platform. Use AMD's static PCIe/XRT shell, host XRT API, an AXI4-Lite control aperture, AXI4 HBM master ports and runtime memory objects where the platform permits. Define how an *autonomous* RISC-V CPU executes inside an RTL kernel; an RTL kernel wrapper is not a CPU by itself. The installed `.xpfm`, shell version, XRT and Vivado/Vitis tool versions must be compatible and fixed. Default kernel clock of **300 MHz** advertised for the UG1120 base_5 platform is a platform-generated clock, **not** an Ocelot timing closure guarantee.

**Flow B (alternative):** construct a board-aware or XDC-based **Vivado custom RTL top** containing PCIe, HBM IP, interrupts, recovery, host software access and all board-specific clock/reset/IO logic. UG1371 explicitly documents RTL/IP Integrator flows for U50. This flow is acceptable if it achieves the same on-card evidence; it does not inherit the XRT shell or safety/recovery guarantees. Do **not** mix a custom bitstream with shell-deployment assumptions unless the combined interface is verified.

`BOARD-002`: record the selected flow and reasons. `BOARD-003`: obtain the U50/U50LV board files/XDC, check checksum/version, use the actual Vivado part. `BOARD-004`: record the exact installed shell and memory/clock interface (`platforminfo` if Vitis). `BOARD-005`: ensure RTL targets the selected AMD FPGA primitives without unresolved black boxes or simulation-only constructs. `BOARD-006`: make the chosen design reproducibly buildable from the pinned submodules plus project-owned patches and IP collateral.

## 3. Mandatory electrical and safety constraints

**Critical `HBM_CATTRIP_LS` constraint (AMD UG1371):** on U50, this satellite-controller monitored signal must be driven: if using HBM IP, **OR `DRAM_0_STAT_CATTRIP` with `DRAM_1_STAT_CATTRIP`** and drive the associated pin. If not using the HBM IP, explicitly drive the signal **Low**. Leaving the pin floating causes the board to infer a catastrophic HBM temperature event and can repeatedly power-cycle the card after QSPI configuration. The documented board pin is J18, but use the official XDC for the specific SKU. Firmware/board-shell implementations that already own the pin must be identified; do not create multiple drivers. **Do not flash a persistent custom image before verifying this connection and a recovery route.**

`BOARD-007`: verify server airflow/cooling, card thermal telemetry, power rails and thermally stable idle before sustained vectors or heavy HBM traffic. The **75 W** figure is an electrical *card* limit, not a core-power budget. A reported FPGA power figure must distinguish whole-card from user kernel region. `BOARD-008`: check power and clock throttling events; abort high-load stress on unexpected resets/thermal trips. `BOARD-009`: confirm all user constraints are applied, and no relevant paths are unconstrained; provide `report_timing_summary`, CDC/clock interaction, clock/reset and power reports. `BOARD-010`: preserve the board's recovery/golden QSPI region and have a verified hardware or PCIe recovery procedure for the exact flow before changing nonvolatile flash.

## 4. Programming and validation interface

The U50 is a **PCIe host-attached card**, not a conventional USB-serial bare-metal processor evaluation board. Program data and test binaries must be supplied through an explicit host interface. For Flow A the host uses a matching AMD XRT/platform and kernel image (`.xclbin`), with status and logs captured from the host. For Flow B the user must build a custom PCIe/debug or another verified maintenance interface. JTAG access requires the appropriate Alveo programming cable, not a presumed on-board UART. A UART may be added only if an actual host-visible route is verified. Board control, boot, data/image placement and counters are specified in `HOST_CARD_INTERFACE_SPEC.md`.

`BOARD-011`: verify host PCIe enumeration and correct supported link negotiation (U50 production supports Gen3 x16 or Gen4 x8 in supported modes; U50LV at LOW voltage is Gen3 x4 with supported shell). `BOARD-012`: verify host can program/load a volatile design without modifying persistent flash. `BOARD-013`: read a design ID, protocol version, actual `vlenb`, and HBM status from the deployed logic. `BOARD-014`: prove a checked host-to-HBM-to-core-to-host data roundtrip and a bounded timed run. `BOARD-015`: provide a host-triggered halt/reset that does not leave arbitrary in-flight AXI traffic behind.

## 5. Memory and clock integration

U50 HBM has 32 pseudo channels on AXI interfaces. Memory requests from TileLink/private L2 must traverse a documented protocol bridge, interconnect, CDC and **access-control boundary** before HBM. The CPU and HBM may operate at different clocks; no implicit synchronous assumptions are allowed. SLR0 HBM location and legal shell crossing budget shall be considered in routing, QoS, buffering and constraints. `HBM-READY` and a reset-release handshake must prevent CPU fetch and stores before controller initialization. Memory carve-outs must separate guest image/data, host command/control descriptors, stack and result buffers, and any scratch reservations. Host DMA is not automatically coherent with the CPU L1/L2; enforce explicit fences/flush/invalidate or verified hardware coherence.

The paper's **private L2 is an on-chip scratchpad/cache hybrid**, whereas U50 HBM2 is off-chip main/backing memory. Never identify 8 GB HBM as the paper's private L2 or compare its bandwidth as the paper's L2-port bandwidth. `U50_MEMORY_SYSTEM_SPEC.md` provides the normative mapping and coherence contract.

## 6. U50 acceptance and explicit non-goals

`U50_BOARD_READY`: identified card SKU/part; safe card power/cooling; matching XDC/shell; legal HBM CATTRIP; PCIe interface; loaded design with measured clock and an HBM transfer; test artifacts saved. `U50_RVV_512/1024/2048_READY`: a distinct deployed configuration executing correct RVV vector and FP16 tests at that architectural VLEN. `U50_CACHEFLEX_512/1024/2048_READY`: corresponding SPM datapath, bridge, cache, and numerical tests execute on U50 with data provenance; this is stronger than vector readiness. `U50_OS_READY`: optional, requires privilege and context-switch verification in addition to the bare-metal demo.

Do not claim a hardware `PASS` from successful elaboration, FPGA synthesis, timing estimation, Vitis hardware emulation, Verilator/VCS, or paper gem5 alone. If VLEN 2048 does not fit or fails timing, preserve failed reports and classify it as `BLOCKED` or `UNSUPPORTED` for the chosen clock/part, with the narrower-width progress still valid.

## 7. AMD references

- DS965 Product Details: https://docs.amd.com/r/en-US/ds965-u50/Product-Details
- DS965 FPGA Resource Information: https://docs.amd.com/r/en-US/ds965-u50/FPGA-Resource-Information
- UG1371 User Guide: https://docs.amd.com/r/en-US/ug1371-u50-reconfig-accel
- UG1371 Creating a Vivado RTL Project: https://docs.amd.com/r/en-US/ug1371-u50-reconfig-accel/Creating-a-Vivado-RTL-Project
- UG1371 HBM Memory and CATTRIP: https://docs.amd.com/r/en-US/ug1371-u50-reconfig-accel/HBM-Memory
- UG1120 U50 Gen3x16 XDMA base_5: https://docs.amd.com/r/en-US/ug1120-alveo-platforms/U50-Gen3x16-XDMA-base_5-Platform
- U50 board files, platforms and XDC: https://www.amd.com/en/support/downloads/alveo-downloads.html/accelerators/alveo/u50.html
