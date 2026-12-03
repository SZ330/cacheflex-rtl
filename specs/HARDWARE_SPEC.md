# HARDWARE_SPEC.md — Ocelot/RVV/CacheFlex RTL Design Requirements

**Scope:** RISC-V microprocessor architecture, core/vector RTL, the CacheFlex private-L2 mechanism, and its SoC interfaces. This is a new **PROJECT implementation**, not existing Tenstorrent functionality. All requirements are subject to the pinned source versions in `PLATFORM_INTEGRATION_SPEC.md`.

## 1. Hardware configuration and correctness targets

`HW-001` Select Tenstorrent `riscv-ocelot` inside Tenstorrent `chipyard` as the single canonical BOOM-based OoO RV64 core. In the parent project store both source repositories as Git submodules under `3rdparty/`; the Chipyard build consumes `3rdparty/chipyard/generators/boom`. Track direct versus nested gitlinks and actual patched sources.

`HW-002` Preserve a separately runnable stock Ocelot RVV diagnostic configuration at the upstream 256-bit VLEN before modification. Define separately synthesized baseline and CacheFlex profiles at **VLEN=512,1024,2048 bits**. The three target widths are separate hardware configurations, not runtime `vl` settings. The upstream `WithVector(coreWidth)` argument is not VLEN.

`HW-003` Expose a single versioned parameter manifest for `VLEN`, `ELEN`, supported `SEW`, `LMUL`, vector issue width, `vMemDataBits`, physical vector lanes, cache parameters, clock domains and build ID. The configuration must propagate into Chisel, external SystemVerilog, generated RTL, guest `vlenb` and the host-readable configuration register. Reject mismatches at elaboration and boot.

`HW-004` Implement RVV 1.0 behaviors needed by the kernels: legal vector arithmetic and loads/stores, `vsetvli`/`vsetvl`, FP16 vector multiply/FMA if claimed supported, tails, masked lanes, `vstart`, `vl=0`, and stripmining. Do not advertise `Zvfh` or another extension until a runnable compiler/ISA test proves it. Fully validate 512/1024/2048-bit register, mask, writeback, and memory datapath scaling; width parameters alone are not proof.

`HW-005` Preserve ordinary scalar memory operations, non-SPM vector memory operations, coherent cache behavior and normal traps with CacheFlex enabled and disabled. CacheFlex must not silently change baseline compute throughput, cache policy or DRAM address ranges beyond documented configuration differences.

## 2. Mandatory blocks and integration contracts

| Block | Required functional contract | Detailed source |
|---|---|---|
| BOOM decode / retirement | Decode project-defined CacheFlex instructions, track speculation, traps and in-order retirement | `ISA_SPEC.md`, `MICROARCH_SPEC.md` |
| RVV / OVI vector unit | Correct register state, masks, FP16 operations and detached vector memory handshake at each VLEN | `U50_CONFIG_PROFILE_SPEC.md` |
| Ordinary LSU and LSQ | Normal virtual-address translation, permissions, cache ordering and memory-model behavior | `MICROARCH_SPEC.md` |
| Dedicated SPM LSU/LSQ | Physically indexed SPM loads and stores, dependency checking, replay, bounds and owner checks | `MICROARCH_SPEC.md` |
| Bridge coordinator | Paired regular/SPM operations for `spm_cp` and `spm_wb` with correct commit/retention behavior | `ISA_SPEC.md`, `MICROARCH_SPEC.md` |
| Private L2 CacheFlex controller | 512KiB/8-way/64B reference cache with runtime way repurposing and X state | `U50_MEMORY_SYSTEM_SPEC.md` |
| SoC fabric | Coherent core-facing cache interface and legally bridged AXI/HBM path | `PLATFORM_INTEGRATION_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md` |
| Debug/performance block | Cycle, instruction, SPM/bridge/cache/HBM stall counters and optional trace | `MEASUREMENT_SPEC.md` |

`HW-006` Implement the paper-equivalent **on-chip private L2 way reuse** rather than presenting a separate SRAM scratchpad as equivalent. A separate-SPM prototype may be recorded as a `FUNCTIONAL_PROTOTYPE` but cannot pass the way-repurposing acceptance test.

`HW-007` Preserve the paper's architectural reference: 512KiB L2, eight ways, 64-byte lines, 1,024 sets, 8,192 64-byte slots, and capacity of 64KiB per way. Each selected way converts **lazily** on first SPM use: clean victims invalidate; dirty victims perform coherent writeback; each converted line acquires X/SPM state and a protected owner. Normal cache ways continue to function. The final SRAM primitive choice (BRAM/URAM) must be measured, not assumed.

`HW-008` SPM slot addressing is an independent thread-private domain, not a pointer to guest virtual memory or HBM. A full-width vector spans 1/2/4 slots at VLEN 512/1024/2048, potentially over multiple bank beats. The design must check the whole transaction's bounds and deliver one defined architectural effect despite split physical transfers.

`HW-009` Pure `spm_ld`/`spm_st` use the dedicated SPM LSQ and bypass regular TLB/tag/coherence operations. `spm_cp` performs a permission-checked coherent source read and orders an SPM destination write; `spm_wb` orders an SPM read and coherent regular destination write. Both bridge operations occupy and coordinate records in **both** domains.

`HW-010` Resolve RAW, WAW and WAR conflicts for all ordered access pairs, including address aliasing discovered after issue. Prove that speculative or faulting bridges leave **no architectural destination effect**, and that younger conflicting instructions cannot observe a bridge before its data installation even if its ROB record has retired. A branch mispredict, exception or reset must not orphan destination ordering metadata.

`HW-011` Address Ocelot's documented lack of precise vector exceptions. Provide a design and tests for trap/PNR/ROB and vector/regular/SPM LSQ interaction, including what happens on a fault mid-transfer. If precision is unimplemented, label preemptive OS/SMP-related claims `BLOCKED` and distinguish an explicitly defined nonpreemptive bare-metal mode.

`HW-012` SPM management instructions (`spm_config`, `spm_allocate`, `spm_deallocate`) must be privilege-checked. The unprivileged four access/bridge instructions must not permit access outside the current owner/range. Any final RISC-V instruction and CSR encodings are **project decisions**, not Arm paper opcodes or standardized RVV encodings.

`HW-013` Any deallocation, context switch or soft reset must stop new accesses, drain outstanding SPM and bridge work, apply the selected preserve/discard policy and revoke ownership before cache ways are reused. Under no circumstances may stale previous-owner SPM data leak.

## 3. FPGA-oriented implementation constraints

`HW-014` Generate synthesizable RTL without testbench DPI, non-synthesizable memory models or unsupported simulator-only constructs inside the hardware top. All exposed AXI/TileLink channels shall provide reset/ready-valid/backpressure behavior, error signaling and clock-domain crossing contracts; bridge burst splitting must honor protocol boundaries.

`HW-015` Keep the physical vector-register width distinct from the number of arithmetic lanes and external memory bus width. A 2048-bit vector does **not** imply a 2048-bit AXI or SRAM port; implement and measure a legal multibeat transfer path. Register-file read/write ports, bank conflicts and fanout must be included in synthesis/timing results.

`HW-016` Integrate with the U50 host-control interface for hard/soft reset, boot status, exception reporting, observability, and PCIe/HBM access without assuming the unmodified Chipyard harness implements the U50 shell. The available dynamic region after the shell, not whole-device LUT/BRAM, determines fit.

`HW-017` Add assertions or independently checking monitors for no dropped/duplicated requests, no early bridge visibility, no simultaneous owner, legal state transitions, correct strobe granularity and bounded outstanding queues. Ensure counters do not silently overflow across benchmark duration.

## 3A. Mandatory Linux-compatible hardware target

`HW-018` In addition to bare-metal RTL/FPGA execution, provide working RV64 Linux-capable S/U privilege modes, supervisor address translation, trap/interrupt/timer path, SBI interface to M-mode firmware, boot memory/console paths and stable execution in the U50 environment. Verify these on the actual Ocelot/Chipyard configuration, not another BOOM profile.

`HW-019` Support fully preemptive Linux CacheFlex by resolving precise vector exceptions, accurate bridge replay/rollback, dual-domain LSU quiescence, thread owner tagging and complete vector/SPM architectural state capture. A Linux kernel banner without correct user-space scheduling, traps and CacheFlex isolation is not a hardware completion receipt; see `LINUX_SPEC.md`.

## 4. Acceptance evidence

At **each** target VLEN: provide emitted RTL + source hash, configuration manifest, simulator trace of `vlenb`, independent RVV/FP16 numerical tests, baseline/cache equivalence tests, CacheFlex ISA execution and memory-order tests, synthesis/placement/timing per U50 resource class, and board execution where feasible. Queue-size and SPM bandwidth targets in the **paper** must be recorded as `PAPER_REFERENCE`; a physically reduced queue/port implementation is a new variant and must be reported as such. No standalone cache-only SPM prototype may satisfy the final `HW-006` requirement.

**Normative references:** `LINUX_SPEC.md`, `MICROARCH_SPEC.md`, `ISA_SPEC.md`, `U50_MEMORY_SYSTEM_SPEC.md`, `PLATFORM_INTEGRATION_SPEC.md`, `U50_CONFIG_PROFILE_SPEC.md`, `VERIFICATION_SPEC.md`, `FPGA_SPEC.md`.
