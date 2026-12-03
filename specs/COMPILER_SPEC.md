# COMPILER_SPEC.md — RISC-V RVV Compiler, Assembler, Intrinsics and CacheFlex Code Generation

**Scope:** compile, assemble, link, package, disassemble and independently validate executable **RISC-V guest** code for Tenstorrent Ocelot. The project's RISC-V CacheFlex ISA is a **new custom extension**. The original CacheFlex paper used an AArch64 SVE toolchain and must remain a distinct build.

## 1. Compiler architecture and implementation boundary

`CC-001` Provide a reproducible end-to-end guest toolchain: C/C++ (or documented kernel language) source -> IR or direct codegen -> RISC-V assembly -> ELF object -> linked ELF -> board-loadable image. Link against the approved startup/runtime ABI and preserve symbol/debug/disassembly metadata. Record exact compiler commit, target triple, ISA string, ABI, codegen flags, linker script and image SHA.

`CC-002` An LLVM/GCC **extension** is an acceptable first implementation for valid workloads, while a project-built independent compiler may be pursued as a **separately verified research extension**. Do not claim a compiler was built from scratch solely because GCC emits inline assembly. A new compiler, if attempted, needs a specified language subset, AST/IR semantics, RV64/RVV legalization, register allocation, emission and validation against the same ABI/tests.

`CC-003` The backend shall not assume upstream hardware provides full `Zvfh`, vector memory modes, exception precision or wider-than-256-bit VLEN. Generate and run a capability probe for every claimed ISA feature; reject an ISA string or intrinsic if the target configuration cannot execute it. Compiler-generated `vlenb` and hardware-reported `vlenb` must agree.

`CC-004` Distinguish fixed architectural **VLEN** (512/1024/2048) from per-instruction active RVV `vl`, `SEW` and `LMUL`. Vectorize stripmined loops across arbitrary dimensions with legal `vsetvli`/`vsetvl`, masks, tails and fractional/multiple register groups as supported by the approved profile. An implementation may initially constrain `LMUL` modes, but it must reject unsupported modes and publish the coverage gap.

`CC-005` Compile baseline and CacheFlex binaries with matched mathematical operations, FP16 rounding and accumulation assumptions, vector resource budgets and benchmark inputs. Document when a performance difference is due to different legal tilings, extra bridge instructions, register pressure or caching, and do not conflate host compilation flags with guest ISA flags.

## 2. Custom instruction and CSR support

`CC-006` Adopt the **approved** seven-instruction semantics in `ISA_SPEC.md`. Before final coding, freeze a versioned machine-readable instruction table with name, instruction format, operand classes, bit fields, privilege, side effects and CSR numbers; prevent overlap with standard RISC-V and with any upstream custom instructions. No opcode or CSR address is deemed finalized by this file.

`CC-007` Supply either (a) assembler/disassembler support in the chosen toolchain or (b) a minimal exact-encoding assembler shim with reproducible round-trip tests. The production compiler must emit inspectable machine code; an unrecognized mnemonic that silently assembles to a NOP is forbidden.

`CC-008` Provide compiler IR intrinsic definitions or equivalent constrained inline-assembly shims for: SPM load, SPM store, coherent copy in, coherent writeback and privilege-gated configuration services. Express correct read/write memory side effects, potential traps, barriers and aliasing constraints to the optimizer. Never CSE, speculate, vectorize across or reorder a bridge when doing so violates the ISA memory contract.

`CC-009` Lower `spm_cp` and `spm_wb` as ordered memory-domain operations, not register-only copies. No software transformation may assume they complete at ROB retirement if installation is outstanding. Fences, completion waits and observability must be consistent with `MICROARCH_SPEC.md` and `OS_SPEC.md`.

`CC-010` The optimizer must preserve user/kernel privilege separation. User-level API calls for allocation become runtime service calls, not direct privileged opcodes; only trusted kernel/firmware compilation units may emit management operations.

`CC-011` Ensure the linker and binary packager reject incompatible ABI/ISA/feature versions, undefined trap-service symbols, executable sections outside the approved guest memory map and oversized images. The image manifest contains entry point, ELF class/endianness, machine, `-march`, `-mabi`, VLEN assumption, custom ISA ABI version, stack requirements and checksum.

## 3. FP16 GEMM and attention lowering

`CC-012` Support reproducible FP16 conversion, load/store and multiply-accumulate code sequences with a tested accumulation type; if an instruction is unavailable, use a documented scalar or vectorized emulation path and record its performance status as non-equivalent. Correct NaN/Inf handling and active masks must be tested.

`CC-013` Support register-blocked GEMM kernels using VLEN-aware packing, output-stationary accumulators, flexible `M/N/K` dimensions, and `Mc/Nc/Kc` tuning. The paper's Arm `8 × 3VL` microkernel is a reference, **not** a promise of identical RVV register usage/instruction count.

`CC-014` Generate equivalent cache-only and CacheFlex variants that can share input/expected-output data and report the number of normal loads/stores, SPM accesses, bridge operations and vector FMAs. Any automated vectorization or loop-interchange pass must preserve SPM buffer lifetime and exact initialization/use/writeback order.

`CC-015` Support fused and unfused attention kernels using explicit tensor strides, tiling and numerical precision; measure codegen and generated instruction characteristics separately from arithmetic correctness.

`CC-018` If the project implements its own compiler rather than extending LLVM/GCC, define and implement a testable source-language subset, parsing/semantic checks, typed IR, optimization passes, RVV instruction selection, register allocation, assembler/object emission and ABI validation. Test it differentially against the approved reference compiler on scalar and vector programs. This compiler research milestone must not block running trusted reference-compiler binaries on the FPGA; it must be reported as a distinct implementation outcome.

## 3A. Mandatory Linux toolchain target

`CC-019` The compiler shall also build working **RV64 Linux userspace** programs against the selected Linux sysroot/libc (or other approved Linux-compatible runtime), not just freestanding bare-metal ELF images. Provide separate cross-toolchain configurations, libraries, PIE/static/dynamic linking as supported by the selected rootfs, syscall ABI, and reproducible executable/ELF metadata. A bare-metal linker script must never be reused blindly for Linux user-space processes.

`CC-020` Provide tested RISC-V Linux C/C++ headers and a versioned CacheFlex userspace library for the kernel UAPI (initial proposal: `/dev/cacheflex` ioctls); map hardware features and user handle ownership through kernel interfaces. The compiler's custom-instruction passes shall not emit privileged management instructions in user ELF. The Linux build shall support BL and CF forms of GEMM/attention at VLEN 512/1024/2048, reporting precise numeric results from the **guest Linux** process.

`CC-021` Verify Linux executable loader compatibility, ELF hwcap/ISA and VLEN discovery, actual process entry, syscall and signal interaction, RVV state preservation across preemption and trap, and legal register ABI. Userspace V shall be enabled/advertised only after the Ocelot/Linux RVV exception and context-switch gap is closed; otherwise supply and label a scalar-only Linux build as an intermediate milestone.

## 4. Compiler unit tests and integration gates

| Test ID | Required check |
|---|---|
| CC-T01 | Source -> object -> linked ELF -> disassembly round trip; no illegal custom encodings |
| CC-T02 | `vlenb` matches 64/128/256 bytes for the 512/1024/2048 profiles |
| CC-T03 | `vsetvli`, zero/tail/mask and legal `SEW`/`LMUL` are correct on RTL |
| CC-T04 | FP16 FMA, rounding, NaN/Inf and numerical-oracle comparison |
| CC-T05 | All seven CacheFlex instructions decode; user privileged operations trap |
| CC-T06 | Optimized aliasing/fence/bridge ordering matches a golden instruction trace |
| CC-T07 | Irregular GEMM dimensions and FlashAttention match independent results |
| CC-T08 | Wrong ISA/profile version and unmapped guest memory fail closed |
| CC-T09 | All baseline/CF kernel pairs expose instruction and SPM counter evidence |
| CC-T10 | An RTL run with an unavailable ISA feature is rejected, not silently emulated |

`CC-016` Run tests both before and after optimization where applicable, and on at least one independent interpreter/golden oracle for ordinary RISC-V semantics. Because common emulators will not necessarily recognize the new SPM opcodes, custom instruction emulation must be implemented and validated before claiming emulator coverage. The authoritative end-to-end ISA test is the actual Ocelot RTL with a matching hardware revision; U50 execution is a separate gate.

`CC-017` Deliver a `COMPILER_REPORT.md` with tested toolchain versions, supported feature table, list of unimplemented instructions, compilation commands, disassembly golden files and test receipts. Label software fallback, emulator, RTL and board outcomes separately.

**Normative references:** `LINUX_SPEC.md`, `BACKEND_SPEC.md` (paper-related kernel/tiling requirements), `ISA_SPEC.md`, `ABI_SPEC.md`, `SOFTWARE_SPEC.md`, `U50_CONFIG_PROFILE_SPEC.md`, `VERIFICATION_SPEC.md`.
