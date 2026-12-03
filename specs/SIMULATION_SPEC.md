# SIMULATION_SPEC.md — RTL Simulation, Independent Models, Formal Checks and Hardware Emulation

**Scope:** correctness evidence before physical U50 deployment. Simulated CPU, simulated SoC, Vitis hardware emulation, original Arm gem5 and real U50 are different environments and must never be confused in logs or conclusions.

## 1. Required environments and source isolation

`SIM-001` Provide at least one documented Ocelot/Chipyard reference simulation using its selected pinned `bobtail/main` versions and currently working **256-bit** vector configuration. Tenstorrent's documented VCS Bobcat flow is a starting reference, not proof the local VCS license or an equivalent Verilator configuration is installed.

`SIM-002` Provide separate Ocelot baseline RTL simulations for `VLEN=512,1024,2048` and CacheFlex RTL simulations for the same widths. Testbench and simulator results must record actual hardware `vlenb`, compiler ISA string and generated RTL SHA. An RTL build that merely elaborates without numerical or instruction execution is `ELABORATED`, not `PASS` for functional CPU readiness.

`SIM-003` Develop an independent **architectural reference model** for the seven SPM operations, distinct normal/SPM address spaces, 64-byte slot layout, owner and bounds checks, lazy way conversion, bridge ordering and precise no-effect-on-fault behavior. This model may be an interpreter or transaction-level model. Its implementation must be independently tested against small hand-calculated directed cases to avoid reproducing the RTL's bugs.

`SIM-004` Keep the original **Arm SVE gem5 CacheFlex** artifact unmodified in a separately pinned experiment tree. Its Figure 2/7/8/9/Table IV matrix contains 191 original simulation cells; added RVV/U50 tests must not be counted as official paper reproduction or evaluated using the paper's hardware microarchitecture clock/energy model.

`SIM-005` If a high-level RISC-V emulator is used, prove it models the chosen RVV features and custom SPM instructions. An emulator that treats `spm_*` as illegal or stubs the operations out may validate only ordinary RVV guest startup, not CacheFlex behavior. Vitis `hw_emu` is board-platform emulation, not a physical U50 test.

## 2. Microarchitectural stimulus and monitors

`SIM-006` Instantiate independent monitors/scoreboards for normal LSU, SPM LSQ, ROB/PNR, vector register state, L2 state/X/owner, HBM AXI/TileLink, and host DMA control. Compare architectural commits and memory events against an oracle, not just stdout/checksum.

`SIM-007` Exercise random response latency, bank conflicts, arbitration backpressure, HBM/page boundary splits, queue fill/empty, branch squash, replay, timeouts, reset, guest traps, two SPM owners and completion after ROB retirement. Include directed RAW/WAW/WAR ordering cases from Figure 5 of the paper, for both `spm_cp` and `spm_wb`.

`SIM-008` Define exactly-once completion assertions, no illegal X-to-cache transitions, no foreign-owner read, no pending bridge record forgotten, no observable speculative side effect, no reference to an out-of-bounds slot and no mistaken standard-memory alias to SPM. Add a liveness watchdog with bounded assumptions and clear differentiation between deadlock and slow finite HBM response.

`SIM-009` Verify vector masks/tails/`vsetvli`, representative `SEW`/`LMUL`, FP16 FMA and exception behavior independently at all widths. Include a trap precisely between multibeat portions of a 2048-bit access. Until correct precise trap semantics are demonstrated, report an explicit blocker for full protected OS acceptance.

`SIM-010` Verify the host register map and firmware: access permissions, commands, reset states, image validation, sequence races, mailbox completion, timeout and MMIO/HBM distinction. All failing tests must preserve reproducible seeds, waveforms and exact instructions/addresses.

## 3. Verification layers and run contracts

| Layer | Required inputs | Proof / output |
|---|---|---|
| Pure architecture | Hand-checked SPM instruction sequences | Independent interpreter/transaction reference |
| Hardware units | Vector datapath, cache controller, dual LSQ and bridge | Unit tests + assertions and coverage |
| SoC RTL | Pinned Ocelot/Chipyard top at every width | Guest ELF execute, commit trace, SPM counters and errors |
| U50 functional platform | Selected shell/control/HBM model | `hw_emu` or interface simulation with platform metadata |
| Original paper | Pinned Arm/gem5 artifact | Original 191-cell simulation outputs/compare |
| Physical U50 | Programmed and identified card | Separate `U50_BOARD` receipt with readback and telemetry |

`SIM-011` Maintain a test catalog with stable IDs, oracle, exact profile, random seed, required environment, expected state and test result. Each test returns `PASS`, `FAIL`, `BLOCKED`, `NOT_RUN` or `UNSUPPORTED`, never a fake PASS based on documentation or a different environment.

## 4. Acceptance

`SIM-T01` stock RVV smoke; `SIM-T02` target vlenb + arithmetic; `SIM-T03` exception/mask/tail tests; `SIM-T04` SPM roundtrip; `SIM-T05` way-conversion dirty victim; `SIM-T06` bridge alias hazards; `SIM-T07` squashed/faulting bridges with zero architectural effects; `SIM-T08` two-owner isolation; `SIM-T09` randomized queue/AXI/backpressure; `SIM-T10` firmware/host register protocol; `SIM-T11` BL vs CF numerical equivalence; `SIM-T12` continuous GEMM and attention execution; `SIM-T13` complete original paper comparator. An environment may qualify independently without making claims about another environment.

**Normative references:** `VERIFICATION_SPEC.md`, `U50_TEST_SPEC.md`, `PAPER_REPRO_SPEC.md`, `MICROARCH_SPEC.md`, `ISA_SPEC.md`, `BUILD_REPRO_SPEC.md`.
