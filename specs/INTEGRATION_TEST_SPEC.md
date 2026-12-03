# INTEGRATION_TEST_SPEC.md — End-to-End Cross-Stack Acceptance

**Scope:** confirm each completed subsystem works across its neighbors, including CPU/RTL, ISA, compiler, guest OS/runtime, firmware, host software, U50 memory and physical FPGA deployment. This is a technical acceptance spec, not a management or agent workflow.

## 1. Environment and status classification

`IT-001` Every result must identify **exactly one** execution environment (`paper_gem5`, `isa_model`, `rtl_sim`, `fpga_hardware_emulation`, `fpga_synthesis`, `fpga_placed_routed`, or `u50_board`) using the exact `RESULT_SCHEMA.json` enumeration. Record software/RTL/tool revision, VLEN, actual `vlenb`, input hashes, numeric error, test ID and a status from `PASS`, `FAIL`, `BLOCKED`, `NOT_RUN`, `UNSUPPORTED`. Board test claims always require a verified physical device ID and loadable image SHA.

`IT-002` The mandatory comparison pairs are BL (CacheFlex disabled) versus CF (CacheFlex enabled) at VLEN=512,1024,2048. Both share the same input tensors, numerical reference, ISA feature assumptions, device/shell and nominal clock constraints; legal implementation-specific tiling choices shall be recorded separately. Any change in cache hierarchy, FP16 throughput, HBM mapping or shell configuration between variants must be disclosed.

`IT-003` The upstream 256-bit Ocelot vector configuration is a **diagnostic baseline**, not a substitute for one of the three requested widths. Unsupported/failed width cells remain in all matrices. Neither FPGA placement failure nor missing board access can be converted into a PASS by using RTL or hw_emu results.

## 2. Required cross-layer interfaces and qualification

| Test ID | Interface | Required test |
|---|---|---|
| IT-101 | Parent Git -> Chipyard -> Ocelot | Nested/source SHAs and patches match compiled RTL |
| IT-102 | Config -> RTL -> ISA | Hardware `vlenb` and host profile agree with requested width |
| IT-103 | Compiler -> opcode decode | Golden assembler bytes execute correct seven instruction classes |
| IT-104 | Compiler -> guest ABI | Prologue, stack, RVV state and runtime calls agree |
| IT-105 | Runtime/OS -> L2 owner | Allocate/way bitmap/slot bounds/retention and trap checks |
| IT-106 | RVV -> SPM LSQ | Masked 1-/2-/4-slot load/store, no adjacent-slot corruption |
| IT-107 | Bridge -> cache hierarchy | Dirty-source `spm_cp`, writeback `spm_wb` and RAW/WAW/WAR |
| IT-108 | OoO -> precise exception | Fault/squash/reset produce no architectural bridge side effect |
| IT-109 | Firmware -> host control | Boot staging, start, trap, completion, timeout, safe reset |
| IT-110 | Guest cache -> HBM -> PCIe DMA | Warm-cache host/guest alternating ownership |
| IT-111 | Chipyard RTL -> U50 FPGA | Correct part/shell/clock/XDC, no black box, timing signoff |
| IT-112 | Host -> U50 board | Card ID, loaded bitstream, guest image and hash-traceable result receipt |
| IT-113 | GEMM SW -> compiler -> RTL | W1–W7 all-width numeric/counter receipts for BL/CF |
| IT-114 | Attention SW -> compiler -> RTL | Fused/unfused and K/V tile numeric receipts |
| IT-115 | Paper source -> gem5 | 191 official cells, input provenance and comparator report |
| IT-116 | FPGA power/bandwidth telemetry | Repeated controlled BL/CF observations with provenance |

## 3. Width-dependent workload matrix

`IT-004` For each of the three physical VLEN profiles, run scalar/ordinary RVV smoke, FP16 arithmetic, guest boot, CacheFlex instruction semantics, slot conversion, dual-LSQ bridge hazards, GEMM W1–W7 in BL and CF, and appropriate fused-attention tests. At each width include at least one workload with short tails, one memory-capacity/stall stress case and one randomized backpressure/exception case.

`IT-005` The **original paper** matrix must not be expanded silently: Figures 2 and 7 are 512/1024/2048; Figure 8 is 2048 only; Figure 9 and Table IV use 512/2048. Added 1024-bit Figure 8/9/Table IV or any Ocelot/U50 number is `PROJECT_EXTENSION`, not `PAPER_REPRODUCTION`.

`IT-006` Test success requires a valid independent numeric oracle, the right instruction/telemetry evidence, and status of preceding interface prerequisites. A faster kernel with wrong data or with no CacheFlex SPM traffic **fails** a CacheFlex performance claim. Do not fabricate expected FPGA speedup, bandwidth, frequency or energy from the Arm paper.

## 3A. Linux cross-stack acceptance

`IT-117` Firmware/bootloader -> M-mode SBI -> S-mode Linux: validate reset vector, `a0` hart ID, `a1` DTB, disabled `satp` at handoff, memory map, timers/interrupts, and PID 1 process startup in normal-L2 RTL and U50 modes. `IT-118` Linux kernel -> CacheFlex custom ISA: verify privileged driver service, exact physical way allocation, VM access permission and full bridge fence; direct user privileged management must fail. `IT-119` Linux scheduler -> RVV/SPM: validate precise faults and state persistence across preemption, `fork/exec`, signal and process termination. `IT-120` Linux user libraries -> compiler -> U50: execute same W1–W7 input tensors and L2 microbenchmarks in BL and CF, measure counters/time and compare independent numerical oracles. A Linux boot without CF user execution is a **separate intermediate**, not completed Linux CacheFlex integration.

## 4. Deliverable classes and terminal outcomes

- **Design complete:** versioned source/configuration/architecture/ABI manifests; no unresolved normative ambiguity for the implemented subset.
- **Verified simulation:** directed and randomized RTL/SoC passing receipts with independent model; blockers named.
- **FPGA compiled:** routed image for a real U50 part/shell with constrained timing, resource and CDC report. This is not on-board execution.
- **FPGA demonstrated:** matching programmed physical U50 ID, authenticated bitstream/image IDs, on-board guest execution and readback, and correctness/telemetry receipts.
- **Research reproduced:** original Arm gem5 paper matrix separately rerun and passing its own audit/comparison.

`IT-007` Build outputs shall be reproducible from pinned parent and nested submodules. Store raw stdout/stderr, runner/command, source revisions, profile, numerical reference and error distribution, device telemetry, waveform/trace if applicable, and explicit causal failure classification. These are test results only; no agent delegation or review-page rules belong here.

**Normative references:** `U50_ACCEPTANCE_MATRIX.csv` (existing board tests), `VERIFICATION_SPEC.md`, `U50_TEST_SPEC.md`, `PAPER_REPRO_SPEC.md`, `BUILD_REPRO_SPEC.md`, `MEASUREMENT_SPEC.md`.
