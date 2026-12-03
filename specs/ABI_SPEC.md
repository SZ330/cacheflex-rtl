# ABI_SPEC.md — Compiler, Runtime, Privileged OS, and Thread-State Contract

**Authority:** PAPER III-F defines privileged state and context-switch behavior; function signatures below are a **PROJECT proposed interface**, not API names claimed by the paper.

## 1. ABI layers and versions

**Target platform:** the new RISC-V ABI shall be validated specifically against Tenstorrent Ocelot through the pinned Tenstorrent Chipyard `bobtail/main` source. The upstream CPU currently reports no precise vector exceptions; trap delivery, vector `vstart` behavior, signal handling, kernel entry/exit and vector/SPM save/restore must therefore be demonstrated before enabling privileged/user SPM context switching. A bare-metal runtime can be tested independently, but shall not be described as a working OS ABI.

Maintain two separately versioned contracts: (A) the ordinary target ABI (AArch64 SVE for original reproducibility, approved RV64/RVV ABI for new FPGA work), and (B) the CacheFlex SPM API/CSR ABI. Never reinterpret SVE `VL` values 4/8/16 as the RVV runtime active-lane register `vl`. Record the actual `VLEN` bits, selected `SEW`, `LMUL`, and `vl` per vector operation.

## 2. OS-visible architectural SPM state

| Register | Paper purpose | Required save/restore behavior |
|---|---|---|
| `spm_ctl` | mode and enable | Saved per thread at a precise boundary |
| `spm_base` / `spm_bound` | valid slot range | Check against every byte/slot touched |
| `spm_backing_ptr` | page-aligned physical-memory spill/fill region | Verify ownership, bounds and allocation lifetime |
| Owner thread ID (stored in L2 tag repurposed metadata) | protect thread-private retained slots | Mismatch must trap/resolve before access |

These are logical register names in the paper. A RISC-V implementation must select legal privileged CSR addresses or a memory-mapped alternative after approval, including precise trap behavior and privileged/user visibility. The physical vector architectural context (register bank, mask, vector control) also must be saved/restored according to the approved target ABI; at VLEN=2048, each full LMUL=1 register is 256 bytes.

## 3. Proposed high-level runtime calls (requires approval)

```c
// Proposed stable user-facing API, not a CacheFlex-paper API.
int cf_spm_alloc(size_t bytes, unsigned flags, cf_spm_handle_t *out);
int cf_spm_release(cf_spm_handle_t handle, unsigned preserve);
int cf_spm_copy_in(cf_spm_handle_t h, size_t spm_off,
                   const void *regular_src, size_t bytes);
int cf_spm_copy_out(void *regular_dst, cf_spm_handle_t h,
                    size_t spm_off, size_t bytes);
int cf_spm_load_vector(cf_spm_handle_t h, size_t spm_off,
                       void *vector_result, size_t active_bytes);
int cf_spm_store_vector(cf_spm_handle_t h, size_t spm_off,
                        const void *vector_src, size_t active_bytes);
```

The final ABI must define handle ownership, locking, error codes, alignment, transfer granularity, page-fault behavior, alignment traps, bounded SPM capacity, and vector mask/tail semantics. Functions above are *conceptual* and need not force scalar marshaling in a performant inline intrinsic implementation. Include an unsupported-hardware fallback with explicit capability reporting.

## 4. Call, signal, and context-switch rules

The approved vector ABI defines which registers are caller/callee preserved, the stack alignment, and preservation of vector length controls; do not assume a fixed RVV register calling convention without specifying compiler/ABI version. No lazy SPM ownership transfer on a context switch until younger ops are squashed and all older SPM/bridge instructions and retained destination-side records have drained. OS saves the SPM control state, protects owner-tagged resident contents, and either retains or spills/restores SPM data. Signals, exceptions, and process teardown follow the same precise-boundary and owner isolation rules. The backing pointer must refer to a suitably sized, page-aligned controlled region.

## 5. ABI interop tests

`ABI-01` compiler-generated calls from C/C++; `ABI-02` cross-object linking; `ABI-03` user-mode access denied to privileged management; `ABI-04` state save/restore across interrupts, voluntary switch and preemption; `ABI-05` two competing threads with distinct handles; `ABI-06` vector register preservation across function calls; `ABI-07` restart after a page fault without double commit; `ABI-08` allocation/deallocation lifetime under repeated 512/1024/2048 configurations; `ABI-09` unsupported-hardware fallback returns accurately labeled capability; `ABI-10` no stale SPM data after reuse by a new owner.

Each test records program binary, compiler version, vector width, OS image and checksum/trap log. A Linux boot is not implicitly proven by a bare-metal harness; maintain separate result fields.

## Linux guest UAPI (mandatory target)

`ABI-LNX-01` Define and freeze a Linux versioned UAPI for protected CacheFlex access, initially proposed as `/dev/cacheflex` query/allocate/copy-in/copy-out/fence/release/status ioctls with matching userspace library. Assign actual ioctl numbers and C layouts only through an approved machine-readable header; ensure user/kernel pointer size, alignment, lifetime, error conventions, feature negotiation, `fork/exec` policy and backward compatibility are tested.

`ABI-LNX-02` Keep Linux standard RV64 syscall, ELF, signal and RVV userspace ABI intact. The project CacheFlex hardware instructions are an additive custom ISA and are never represented as standard Linux RVV operations. Confirm Linux `vlenb`/capability and task-preserved V/SPM state at 512/1024/2048 independent configurations before enabling a privileged Linux CF driver.

`ABI-LNX-03` The bare-metal monitor ABI and the Linux driver UAPI are separately versioned entry mechanisms; both implement identical approved seven-operation hardware semantics but cannot be called interchangeable without a documented translation. Linux kernel feature detection must fail closed on unsupported hardware.

## Host-versus-guest ABI boundary on U50

On U50 there are **two separate public contracts**: (1) the guest RISC-V CacheFlex ABI (guest syscalls/CSR owner state, context and exception semantics) specified here; (2) the host-controlled FPGA process ABI (PCIe/XRT register offsets, HBM image descriptors, command/status counters) specified by `HOST_CARD_INTERFACE_SPEC.md`. Do not call a host MMIO register a CacheFlex CSR. On-card bare-metal is the minimal verified runtime; multi-process OS scheduling requires separate trap, vector context, backing-store and isolation evidence. Host DMA into the guest's memory is non-coherent unless an explicit coherency protocol exists; the guest must invalidate/flush appropriately before consuming producer data or releasing results.
