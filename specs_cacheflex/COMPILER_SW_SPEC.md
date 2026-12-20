# COMPILER_SW_SPEC.md — RISC-V RVV Toolchain, CacheFlex Backend & Guest Benchmark Software

**Scope:** End-to-end RISC-V guest compiler/assembler/intrinsics toolchain, backend isolation (Arm SVE reference vs RVV BL vs RVV CF vs high-precision oracle), bare-metal and Linux guest runtime libraries, and FP16 GEMM/attention kernels.

---

## 1. Backend Separation & Capability Probing (`BE-01` – `BE-07`)

Always distinguish four backends in binaries, manifests, and receipts:
1. `arm_sve_reference` — Unmodified AArch64 GCC 15.2 (`-O3 -march=armv8.2-a+sve+fp16`) for `3rdparty/cacheflex-ae` gem5 only.
2. `riscv_rvv_baseline` — RV64/RVV FP16 kernels using conventional coherent loads/stores on Ocelot.
3. `riscv_rvv_cacheflex` — Same mathematical algorithm using ratified CacheFlex SPM instructions and runtime.
4. `scalar_or_high_precision_oracle` — Independent FP32/FP64 reference (never reported as a performance baseline).

- `BE-01` Provide a capability probe compiling and executing at each width (`128 → 256 → 512 → 1024 → 2048`), checking actual `vlenb` and RVV/FP16 support, and failing closed on mismatch.
- `BE-02` Emit legal vector arithmetic, masks, tails, and stripmining for arbitrary M/N/K edges.
- `BE-03` Verify deterministic source → object → disassembly round-trip for all seven ratified custom opcodes; silent assembly to NOP is forbidden.
- `BE-04..06` Keep separate lowering paths for `spm_ld`, `spm_st`, `spm_cp`, `spm_wb` with explicit memory clobbers, aliasing barriers, and side-effect annotations so the optimizer never CSEs, speculates, or reorders bridges unsafely; never emit privileged management ops in user binaries.
- `BE-07` Produce readable disassembly and instruction histograms proving BL has zero SPM ops and CF executes actual SPM/bridge instructions.

---

## 2. Compiler & Toolchain Requirements (`CC-001` – `CC-021`)

- `CC-001..005` Reproducible C/C++ → ELF → loadable image pipeline recording exact compiler commit whenever established by toolchain metadata (`pkgversion`/`--version`/`-v`) or source/build records (or `commit=null` with an explicit provenance note only for prebuilt host toolchains whose source revision cannot be established, e.g. the pinned host GCC 13.2.0 in `BUILD_REPRO_SPEC.md` §4 configured with `--with-pkgversion=g`), plus a deterministic toolchain binary content identity covering every toolchain executable actually invoked and every compiler/C++ runtime library linked by that build: assign fixed executable base roles by tool function from actual invocations before resolving realpaths (mapping target-prefixed or version/variant-suffixed names to their canonical role, e.g. `riscv64-unknown-elf-gcc` / `*-gcc-*` → `gcc`, `*-g++*` → `g++`, `*-as` → `as`, `*-ld` / `*-ld.bfd` / `*-ld.gold` → `ld`, `lld` / `*-ld.lld` → `lld`, `clang-*` → `clang`, `clang++-*` → `clang++`, `*-objcopy` / `llvm-objcopy` → `objcopy`, keeping each invoked base role distinct even when two invoked drivers such as `clang` and `clang++` resolve to the same realpath) — for GCC builds, from `{gcc, g++, cc1, cc1plus, as, ld, lld, collect2, lto-wrapper, lto1, objcopy}` if and only if invoked; for LLVM/Clang builds, from `{clang, clang++, as, lld, ld, objcopy}` if and only if invoked (with `clang`/`clang++` covering the integrated assembler when used); assign any other invoked compiler/binutils/LLVM toolchain executable (e.g. `ar`, `ranlib`, `strip`, `objdump`, `readelf`) the base role `tool:<escaped_basename>`; and assign every linked compiler or C++ runtime library file (static archive or shared library, e.g. `libgcc`, `libgcc_s`, `libstdc++`, `libclang_rt`, `libc++`, `libc++abi`) the base role `runtime:<escaped_basename>`, where `<escaped_basename>` percent-encodes the raw basename bytes of the resolved realpath for `%`, `#`, `:`, and all bytes outside `0x20`–`0x7E` as uppercase `%XX`. Within every base role (fixed executable, `tool:*`, and `runtime:*`), deduplicate entries by resolved realpath and compute each entry's lowercase SHA-256 over the file contents at its resolved realpath; use `<base_role>` directly when a base role has one distinct realpath, or sort its entries by lowercase SHA-256 file-content digest in ASCII order and assign `<base_role>#0`, `<base_role>#1`, ... when multiple distinct realpaths share that base role. Record each component's lowercase SHA-256 under its unique `<role>` and compute the aggregate toolchain identity as the lowercase SHA-256 over ASCII lines `<role>:<sha256_hex>\n` sorted in ASCII byte order by `<role>`, alongside target triple, `-march`, `-mabi`, flags, linker script, and output artifact SHA-256. Extending LLVM/GCC (plus exact-encoding assembler/intrinsic support generated from `contracts/interface_registry.json`) is the primary path; an independent from-scratch compiler (`CC-018`) is optional and must never block reference-compiler execution. Distinguish fixed `VLEN` from dynamic `vl`/`SEW`/`LMUL`; match mathematical operations and FP16 rounding between BL and CF.
- `CC-006..011` Consume the ratified Phase-0 instruction/CSR table (`ISA_ABI_SPEC.md`); support assembler/disassembler or verified exact-encoding shim; lower `spm_cp`/`spm_wb` as ordered cross-domain memory ops honoring post-retirement fences; preserve privilege separation; reject ABI/ISA/VLEN mismatches, unmapped segments, and oversized images at link/package time.
- `CC-012..015` Support FP16 conversion, load/store, and FMA (if hardware FP16 lacks an op, document emulation and mark performance non-equivalent); support VLEN-aware output-stationary register-blocked GEMM (`Mc/Nc/Kc` tuning; Arm's `mr=8, nr=3*(VLEN/16)` is a reference, not an RVV instruction-count requirement) and fused/unfused attention.
- `CC-016..017` Test before and after `-O3`, against an independent sequential oracle (emulators must model custom SPM ops if used for coverage; authoritative ISA verification is Ocelot RTL). Emit a build/compiler capability report with toolchain versions, supported/unsupported ops, golden disassemblies, and test receipts.
- `CC-019..021` **Mandatory Linux userspace toolchain:** Build RV64 Linux user ELF binaries against the guest Linux sysroot/libc (distinct from bare-metal CRT/linker scripts), provide `libcacheflex` headers/library wrapping `/dev/cacheflex`, verify ELF `hwcap`/VLEN discovery and RVV context preservation across signals/preemption, and label scalar-only Linux builds `LINUX_SCALAR_ONLY` until precise RVV traps are closed.

**Compiler Unit Tests (`CC-T01..T10`):** `CC-T01` compile/link/disassemble round-trip; `CC-T02` `vlenb` = `16/32/64/128/256` across `128 → 2048`; `CC-T03` `vsetvli`/zero/tail/mask/SEW/LMUL on RTL; `CC-T04` FP16 FMA/rounding/NaN/Inf vs oracle; `CC-T05` all 7 CF ops decode & user privileged ops trap; `CC-T06` `-O3` alias/fence/bridge ordering matches golden trace; `CC-T07` irregular GEMM & FlashAttention vs oracle; `CC-T08` bad ISA/ABI/memory fails closed; `CC-T09` BL/CF instruction & SPM counter evidence; `CC-T10` unavailable ISA feature rejected rather than silently emulated.

---

## 3. Guest Software, Runtime & FP16 Kernels (`SW-001` – `SW-016`)
```c
// Frozen 32-byte payload shared 1:1 by cf_query_caps() and /dev/cacheflex QUERY_CAPS ioctl
typedef struct {
  uint32_t abi_version;
  uint32_t spm_isa_version;
  uint32_t hardware_profile_id;
  uint32_t vlen_bits;
  uint32_t max_l2_ways;
  uint32_t active_spm_ways;
  uint32_t spm_slot_bytes;
  uint32_t flags;
} cf_caps_t;
int cf_query_caps(cf_caps_t *caps);
int cf_gemm_fp16(const uint16_t *A, const uint16_t *B, uint16_t *C,
                 size_t M, size_t N, size_t K, size_t lda, size_t ldb, size_t ldc,
                 unsigned algorithm, void *workspace, size_t workspace_bytes);
int cf_attention_fp16(const void *Q, const void *K, const void *V,
                      void *Out, size_t tokens, size_t heads, size_t head_dim,
                      unsigned algorithm, void *workspace, size_t workspace_bytes);
```

- `SW-001..004` Bare-metal RV64 guest support library (startup, memory map, exception mailbox, cycle/perf counters, deterministic seeded input generator with input/output SHA-256 — never assume Linux/UART/disk on U50). Stable CacheFlex runtime API returning `NOT_SUPPORTED` cleanly when unavailable, using the single 32-byte `cf_caps_t` payload above for both `cf_query_caps()` and Linux `/dev/cacheflex` `QUERY_CAPS` (`IC-001`). Strictly distinguish guest binaries, host tools, oracles, and Arm reference binaries.
- `SW-005..008` Kernel modes: `SCALAR_ORACLE`, `RVV_BL`, `RVV_CF`, plus `UNFUSED_ATTN` / `FUSED_FLASH_ATTN`. Implement all seven canonical GEMM shapes **W1–W7** (`BENCHMARK_PERF_SPEC.md` §2) plus edge shapes (`M/N/K=1`, odd dims, short tails, non-unit strides, misalignment) with no pad-data bleed across slot boundaries. Allow independent optimal `Mc/Nc/Kc` tiling for BL and CF with full sweep logs. Compose single-layer metrics from named constituent operators without claiming end-to-end LLM text generation.
- `SW-009` **Numerical Tolerance Policy (ratified in `contracts/interface_registry.json`):**
  - Independent FP32/FP64 oracle checks elementwise combined allclose `|actual - ref| <= atol + rtol * max(|ref|, 1e-4)`, Frobenius relative error (`||actual - ref||_F / max(||ref||_F, 1e-4)`), and NaN/Inf counts (`0` for finite inputs). Deterministic finite inputs are pinned to `[-0.25, 0.25]` for GEMM and `[-0.5, 0.5]` for attention (`Q/K/V`).
  - Ratified thresholds for FP16 storage: FP32-widening / `K <= 64` requires `atol <= 1e-3`, `rtol <= 2e-3`, Frobenius rel err `<= 2e-3`; pure-FP16 accum (`vfmacc.vv` SEW=16, large GEMM/attention) requires `atol <= 1e-2 * sqrt(K / 64.0)`, `rtol <= 1e-2`, Frobenius rel err `<= 1e-2`. Never reuse the Arm gem5 plotter's 1.5% checksum check as an FPGA arithmetic oracle.
- `SW-010..013` Enforce guest memory bounds and host/guest DMA ownership handoff; never execute privileged SPM ops from user mode; handle SPM capacity exhaustion via documented smaller legal tile, explicit cache-only fallback status, or error (never claim CF traffic without SPM ops); flush/fence/clean up on exit, trap, or host cancellation.
- `SW-014..016` **Mandatory Linux guest software:** Build RV64 Linux user binaries + shared `libcacheflex` against guest Linux sysroot; execute W1–W7 GEMM, L2 microbenchmarks, and attention under guest Linux separating syscall/driver/scheduler overhead from core cycles; add multi-process, multi-thread, signal, `fork`/`exec`, and interrupted-bridge stress tests.

**Software Acceptance Tests (`SW-T01..T10`):** `SW-T01` startup/mailbox/memory integrity; `SW-T02` capability discovery vs hardware profile; `SW-T03` W1–W7 numeric & edge tests across `128 → 2048` (BL/CF); `SW-T04` fused/unfused attention & K/V bounds; `SW-T05` dirty-source & writeback visibility; `SW-T06` allocation failure/fallback classification; `SW-T07` repeat-run determinism; `SW-T08` injected checksum error produces `FAIL`; `SW-T09` host ownership handoff; `SW-T10` disassembly + counter proof of SPM/bridge execution.
