# SOFTWARE_SPEC.md — Guest Applications, Kernels, Libraries and Benchmark Inputs

**Scope:** software that executes on the RISC-V Ocelot CPU, excluding the host PCIe/XRT driver (specified separately), compiler internals and kernel privileged services. This is a **PROJECT** software port; original Arm SVE binaries are not executable on RISC-V.

## 1. Required software products

`SW-001` Build a **guest** RV64 bare-metal support library with startup, memory layout, exception reporting, timer/cycle and performance-counter access, deterministic input initialization and a result mailbox. It must coexist with the host loader defined by `HOST_CARD_INTERFACE_SPEC.md` and must not assume Linux, `/dev`, UART or disk are present on the U50.

`SW-002` Build one stable CacheFlex runtime API conforming to `ABI_SPEC.md`, with capability detection and explicit `NOT_SUPPORTED` return when CacheFlex instructions, precise traps or resources are unavailable. The API shall allocate, copy in, operate on, copy out, and release thread-private SPM storage. Cache-only kernels must run without SPM facilities.

`SW-003` Distinguish **guest binaries**, **host programs**, **scalar oracle programs**, and **original paper Arm/gem5 programs** in build products, names, machine-readable manifests and execution logs. A successful QEMU/Spike software run alone is not evidence that the custom SPM opcodes ran on physical Ocelot.

`SW-004` Implement a deterministic input generator using explicit seeds, shapes, strides and tensor formats; record data/hash and expected-result hash. Never compare two independently randomized baseline/CacheFlex inputs. All run receipts must specify actual `vlenb`, `vl`, `SEW`, `LMUL`, and kernel source revision.

## 2. Kernel and library interfaces (proposed, not upstream APIs)

```c
// Guest-side types and prototypes; exact calling convention is fixed in ABI_SPEC.md.
typedef struct { uint32_t abi_version; uint32_t flags; uint32_t vlen_bits; } cf_caps_t;
int cf_query_caps(cf_caps_t *caps);
int cf_gemm_fp16(const uint16_t *A, const uint16_t *B, uint16_t *C,
                 size_t M, size_t N, size_t K, size_t lda, size_t ldb, size_t ldc,
                 unsigned algorithm, void *workspace, size_t workspace_bytes);
int cf_attention_fp16(const void *Q, const void *K, const void *V,
                      void *Out, size_t tokens, size_t heads, size_t head_dim,
                      unsigned algorithm, void *workspace, size_t workspace_bytes);
```

`SW-005` Kernel modes shall include: scalar/reference, RVV cache-only baseline, RVV CacheFlex SPM (when available), and for attention both unfused and FlashAttention-like fused modes. The `algorithm` values and workspace requirements must be versioned; an unavailable algorithm must produce a capability error rather than silently execute a different path.

`SW-006` GEMM computes the same mathematical operation and input layout in baseline and CacheFlex variants: `C[M,N] = A[M,K] * B[K,N]` with explicit FP16 storage and documented accumulation/rounding policy. Include packing/unpacking of A/B panels, bounds-aware output-stationary microkernels, buffer management and valid `Kc/Mc/Nc` tuning. Baseline and CacheFlex may each use their **own optimized tiling** as in the paper, but the selected tilings and tuning process must be recorded.

`SW-007` Implement all seven `GEMM_WORKLOADS.csv` shapes W1–W7 with finite, reproducible inputs and independent oracle checks. Include odd dimensions, zero/short tails, non-unit strides, misalignments and workspace-boundary tests outside the paper shapes. Avoid pad data influencing output, even when a 2048-bit register spans four 64B SPM slots.

`SW-008` Implement attention operators with explicit shapes, scaling, softmax precision, mask/casuality contract, K/V tile layout, fusion strategy and intermediate storage. Reconstruct layer-level results only from named constituent operator timings and published operator multiplicities; do not call them full LLM inference latency or text generation.

`SW-009` Distinguish `FP16` input/output from actual accumulation precision. The independent oracle shall compute a higher-precision reference and report max absolute error, max relative error (with a guard near zero), an aggregate norm and counts of NaN/Inf. Numerical tolerances are an approved per-operation parameter, not an implicit reuse of the paper's 1.5% **checksum-consistency** audit.

## 3. Memory, threading and safety

`SW-010` Guest images, stack, heap, tensor buffers, result mailbox and SPM backing regions must fit the approved boot/HBM map; report actual physical range/length. Guest pointers must never be interpreted as SPM-slot addresses unless specifically converted by the ABI. All host-visible buffers obey the explicit host/guest DMA ownership transition protocol.

`SW-011` User libraries must not execute the privileged `spm_config`, `spm_allocate` or `spm_deallocate` opcodes directly in user mode; use OS/runtime services. On bare metal, privileged operations may be executed through a defined trusted service layer only.

`SW-012` An SPM allocation is a bounded resource. If allocation fails or the kernel's tiles exceed capacity, the implementation must either choose a **documented** smaller legal tile, fall back to the cache-only algorithm with an explicit status, or report an error. Do not silently claim CacheFlex memory traffic when no SPM instruction executed.

`SW-013` Implement cleanup on normal exit, error, guest trap and host cancellation. Buffers must not be returned as valid results until all required SPM writebacks, fences and cache flush/synchronization are complete.

## 3A. Mandatory guest Linux application target

`SW-014` Supply independently buildable Linux guest user-space binaries and a shared public `libcacheflex` API for both a conventional L2 version and a CacheFlex version. Build against the selected RISC-V Linux sysroot, not the bare-metal startup CRT; run a real Linux process on the Ocelot hardware with correct system-call/UAPI negotiation.

`SW-015` Under Linux, run W1–W7 GEMM, ordinary L2/SPM microbenchmarks and relevant attention kernels in BL and CF configurations, matching numerical inputs, VLEN, cache/clock profile and board environment. Record Linux scheduling, syscall/driver, allocation, copy and teardown overheads separately from core arithmetic time.

`SW-016` Add multi-process, multithread, signal/termination, `fork/exec` and interrupted/failed bridge tests that exercise the actual kernel CacheFlex API. A scalar Linux boot with CF unavailable is an intermediate state; full user-space CF correctness depends on the OS, compiler and RTL requirements in `LINUX_SPEC.md`.

## 4. Tests and completion

`SW-T01` startup + mailbox + memory integrity; `SW-T02` capability-discovery consistency with hardware profile; `SW-T03` numeric and boundary tests for W1–W7, BL/CF, each 512/1024/2048 VLEN; `SW-T04` attention fused/unfused numeric tests and K/V tile bounds; `SW-T05` cache dirty-source and writeback-visibility tests; `SW-T06` allocation failure/fallback classification; `SW-T07` repeat-run determinism and random-seed replay; `SW-T08` controlled checksum mismatch proves result is marked FAIL; `SW-T09` host ownership handoff; `SW-T10` exact disassembly and counter proof that SPM kernels contain and exercise bridge/SPM instructions.

Deliver versioned source, build configuration, guest ELF and binary image, manifest, kernel test vectors, independent oracle, benchmark script/runner and full raw results. For width-specific inability to execute, use `BLOCKED` or `UNSUPPORTED`, never a synthetic pass.

**Normative references:** `LINUX_SPEC.md`, `BACKEND_SPEC.md`, `COMPILER_SPEC.md`, `ABI_SPEC.md`, `OS_SPEC.md`, `PAPER_REPRO_SPEC.md`, `HOST_CARD_INTERFACE_SPEC.md`.
