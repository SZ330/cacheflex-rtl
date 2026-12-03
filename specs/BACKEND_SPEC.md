# BACKEND_SPEC.md — Compiler/Assembler Backend and FP16 Benchmark Kernels

**Authority:** PAPER Sections II-B and IV; original benchmark toolchain uses AArch64 GCC 15.2, `-O3 -march=armv8.2-a+sve+fp16`, Arm Compute Library-derived SVE FP16 inline assembly, and a custom CacheFlex mnemonic-to-encoding pass. RVV lowering is a **PROJECT** extension.

## 1. Backends must remain distinguishable

`arm_sve_paper`: build the reference binaries with the documented Arm GNU toolchain and paper encoding pass, run unchanged paper cells in CacheFlex gem5. `riscv_rvv_baseline`: FP16 RVV kernels using conventional coherent loads/stores. `riscv_rvv_cacheflex`: same algorithm and numerical semantics with SPM instructions and runtime. `scalar_or_high_precision_oracle`: independent correctness oracle not measured as the performance baseline. Every result includes `backend_id`, architecture, `VLEN_bits`, compiler flags and implementation revision.

## 2. Compiler requirements

The RISC-V target for new code generation is **Ocelot through Chipyard**, not an unspecified RVV core. Record a tested Chipyard `CONFIG`, nested `generators/boom` Ocelot SHA and exact compiler `-march/-mabi`/library support. Begin with the upstream `SmallBobcatConfig` (or another documented working Bobcat configuration) to prove the existing 256-bit vector pipeline; the upstream `WithVector(n)` argument selects issue width and currently fixes **VLEN=256**, so standalone 512/1024/2048-bit configurations must be added and verified. Target variants at 512/1024/2048 are project deliverables, **not existing upstream capabilities**. The presence of FP16 VFP RTL does not prove an end-to-end standards-compliant FP16 vector instruction pipeline; actual assembler+execution tests are mandatory.

`BE-01` Provide a toolchain capability probe that compiles and executes at each width, detects supported RVV/FP16 extensions, reads actual vector register bytes, and rejects mismatches. `BE-02` Emit legal vector arithmetic, mask operations, tail handling and strip-mining for arbitrary M/N/K boundaries. `BE-03` Provide deterministic source-to-object decoding tests for proposed SPM custom opcodes; do not assume they are legal base RISC-V mnemonics. `BE-04` Maintain separate lowering paths for `spm_ld`, `spm_st`, `spm_cp`, `spm_wb` with explicit ordering/side-effect annotations so scheduling cannot reorder them unsafely. `BE-05` Keep privileged management out of unprivileged binaries except via syscall/runtime. `BE-06` Ensure instructions in volatile asm/intrinsics carry appropriate memory clobbers and register constraints without hiding memory effects from the optimizer. `BE-07` Supply readable disassembly and instruction histograms proving use of expected loads and SPM instructions.

Vector FMA and load/store types must match the FP16 paper path. Build flags for a future RISC-V processor are **not prescribed** until the exact compiler ISA string, ABI and device support are confirmed; an illustrative RVV `-march` is not executable evidence.

## 3. GEMM and attention kernel behavior

For GEMM, preserve `C[M,N] = A[M,K] × B[K,N]`, packed A/B panels, outer blocking factors `Kc`, `Mc`, `Nc`, and the output-stationary register-resident accumulation strategy. The paper's SVE compute loop has an optimized `mr=8, nr=3×VL` organization; treat its RVV mapping as an explicit porting/design task, not a claim that a different vector ISA executes identical instruction count. Keep baseline and SPM operations mathematically equivalent, with separate optimal tiling selected for each implementation as in Figure 7. Do not force one tiling on both and call it the paper method.

Use the seven canonical shapes in `GEMM_WORKLOADS.csv` and in the paper's Table III. For attention, provide both unfused attention and FlashAttention-like fused attention, and distinguish cache-only K/V placement from explicitly staged SPM K/V tiles. The full-layer results are **compositions of constituent operators** at the model-defined multiplicities, not measurements of a complete LLM runtime or generated tokens.

## 4. Required test matrix

| Suite | 512 | 1024 | 2048 | Pass condition |
|---|---|---|---|---|
| Compile/disassemble FP16/Mask/Tail | Required | Required | Required | Legal instruction stream, correct active elements |
| Pack/unpack and tile bounds | Required | Required | Required | Correct odd-size and edge-block output |
| GEMM W1–W7 baseline | Required | Required | Required | Independent numerical oracle passes |
| GEMM W1–W7 CacheFlex | Required | Required | Required | Same accuracy and SPM traffic observed |
| Attention standalone | Required | Project extension | Required | Independent fused/unfused check |
| Full-layer contribution | Required | Project extension | Required | Correct operator multiplicities and checksums |

## 5. Numerical reproducibility

The reference artifact validates logical-output sum/L1/weighted-L1 receipts and compares baseline/SPM checksums in Figure 7 within **1.5%** (artifact criterion, not general permission to accept incorrect arithmetic). The FPGA port shall first validate against an independent numerical oracle with human-approved per-operator absolute/relative tolerances and then compare baseline vs SPM under identical inputs. Record error distribution, not just one checksum; for deterministic bitwise-expectation smoke tests use exact receipts where applicable.

## 6. Outputs

Cross-compiler/assembler revision; build scripts; named baseline/SPM binaries at each width; disassembly snapshots; tiling manifest, source checksums, numerical oracle reports, cycle and instruction counters, and `BACKEND_REPORT.md` with exact build/test commands. No passing benchmark may have a missing correctness receipt.

## U50 binary and memory-loader contract

A U50 binary shall be built for `rv64*` with only features actually validated in the chosen Ocelot profile. The packaging step shall emit a loadable image and `.elf` metadata (entry point, memory region sizes, ISA architecture string, vector requirements, checksum, binary SHA), with a host loader that places the image in the `HOST_CARD_INTERFACE_SPEC.md` memory map and verifies loaded bytes before `CORE_START`. Do not assume U50 XRT directly executes RISC-V ELF files, or that upstream Arm `cacheflex-ae` binaries can run on Ocelot. Preserve ABI and metadata for VLEN=512/1024/2048 and allow per-width instruction selection at compile/run time. Isolate guest compiler backend from XRT host compiler.

## Related compiler implementation scope

`COMPILER_SPEC.md` defines the end-to-end guest compiler, custom instruction encoding/assembler support, user intrinsics, linker/image checks and compile/RTL test gates. This file remains the reference for paper-aligned kernels, numerical equivalence and Arm-vs-RVV separation.
