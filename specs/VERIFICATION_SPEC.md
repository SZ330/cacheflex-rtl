# VERIFICATION_SPEC.md — Functional, Ordering, and Cross-Width Verification

**Scope:** The architectural contracts in `ISA_SPEC.md`, `ABI_SPEC.md`, `MICROARCH_SPEC.md`, `OS_RUNTIME_SPEC.md` and `BACKEND_SPEC.md`. **Status:** normative verification requirements, not evidence that a design has passed. **Source:** CacheFlex paper Sections III–IV and Figures 3–6; the FPGA/RVV verification environment is a project extension.

## 1. Verification objective and independent oracles

Prove that the normal-memory baseline and CacheFlex configuration execute the same program-visible computation and that CacheFlex's direct L2 SPM does not violate memory ordering, thread ownership, privilege, rollback, or OS context preservation. Testing must cover **VLEN = 512, 1024, and 2048 bits** independently. A run at one width cannot stand in for another. For paper reproduction, the official Arm SVE values are `VL=4,8,16`; do not label those as RVV `vl=4,8,16`.

Required oracle layers:

1. **Instruction reference model:** scalar, sequential semantics for every SPM instruction, conversion, trap, and operation result. Maintain independent test stimulus and expected bytes.
2. **Numerical reference:** high-precision or independent scalar FP16 GEMM/attention implementation; compare every requested output and report maximum absolute error, maximum relative error under a declared near-zero convention, mismatch count, and checksums. Define numerical tolerances before running the experiment, not after observing a failure.
3. **Memory-order oracle:** address-keyed transaction history for regular and SPM domains, modeling program order, commit, copy completion, coherent write visibility, and context switches.
4. **Official artifact checks:** preserve the paper repo's per-cell run checks, three logical-output checksum receipts, output activity counters, and the original 5% reference comparison for published figure metrics. This is **in addition to**, not a replacement for, independent correctness tests.

## 2. Required vector-width parameterization

| Parameter | 512-bit | 1024-bit | 2048-bit |
|---|---:|---:|---:|
| Width in bytes | 64 | 128 | 256 |
| FP16 elements for LMUL=1 (max) | 32 | 64 | 128 |
| 64-byte SPM slots per full-width transfer | 1 | 2 | 4 |
| Minimum independent result sets | 1 | 1 | 1 |

Verify exact configured hardware `VLEN`, actual runtime active element `vl`, `SEW`, `LMUL`, masks, and physical data beats for each run. If the datapath is narrower than VLEN, prove the multi-beat protocol transfers all bytes and preserves ordering. Choose alignment, mixed-mask, and partial transfer semantics as an explicit ISA decision; until decided, such tests are blocked and may not be marked passed.

## 3. Directed ISA and data-path suite

| ID | Stimulus | Required observable result |
|---|---|---|
| V-001 | SPM allocation with legal and illegal way bitmaps | Only selected ways change modes; illegal request traps/fails atomically |
| V-002 | `spm_st` then `spm_ld`, each width | Exact vector bytes and register state; no regular-cache tag/TLB path for pure SPM |
| V-003 | Access last legal slot; access crossing upper bound | Legal last slot succeeds; crossing access faults without partial architectural write |
| V-004 | SPM vector spanning 1, 2, 4 slots and bank boundaries | Correct concatenation and byte ordering under stalls |
| V-005 | First use of clean L2 line after way conversion | Clean line invalidated through normal protocol; SPM slot becomes owned X state |
| V-006 | First use of dirty L2 line after way conversion | Dirty line coherently written back before slot takeover |
| V-007 | Cache traffic on non-SPM ways while SPM active | Standard tag/coherence/replacement behavior unaffected |
| V-008 | `spm_cp` from L1 hit, L2 hit, and full miss | Newest coherent source copied; no source invalidation or cache allocation solely from copy |
| V-009 | `spm_wb` to normal memory, including competing cached copies | Coherent write visible when acknowledged; data matches SPM source |
| V-010 | User issues `spm_config`, `spm_allocate`, `spm_deallocate` | Privilege exception; no management state updated |
| V-011 | Illegal/faulting regular source of bridge | Precise fault; no architectural destination update |
| V-012 | Branch misprediction or exception squashes a bridge | No destination side effects from squashed operation |
| V-013 | Repeated allocate/deallocate and same-way reuse | No stale owner data or X-state reappearance in cache mode |
| V-014 | Data and address bus backpressure; variable latency | No lost/duplicated transaction, deadlock or early acknowledgement |
| V-015 | Normal cache and SPM read contention | Dedicated/shared SPM path behavior follows selected implementation config |
| V-016 | Thread preemption while bridge destination is pending | Drain/retained-state semantics preserve old thread data and new owner isolation |
| V-017 | Dirty, clean, evicted, and nonresident SPM backing policy | Correct spill/fill or explicit discard, no data leak |
| V-018 | Ordinary scalar or non-SPM workload with CacheFlex idle | Identical architected result; no unintended changes to regular caching |

Each test shall run in a deterministic directed form and, where meaningful, in randomized sequence form with logged seed. At least V-002, V-003, V-004, V-008, V-009, V-011, V-012, V-014, and V-016 must be exercised at all three widths.

## 4. Cross-domain memory ordering suite

The paper's dual-LSQ rules in Figure 5 require **both** sides of each bridge to enforce hazards. The following are architecturally mandatory; a simplistic DMA-like implementation is insufficient.

| ID | Older event / newer event | Correct ordering |
|---|---|---|
| O-01 | Ordinary store A; `spm_cp` from A | Copy sees newest legally ordered A |
| O-02 | Pending `spm_cp` into SPM a; `spm_ld(a)` | Younger load holds or replays until install |
| O-03 | Pending `spm_cp` into a; `spm_st(a)` | WAW: younger store remains behind install |
| O-04 | Older ordinary load; `spm_cp` | In-order retirement protects WAR/commit-gated destination |
| O-05 | `spm_st(a)`; `spm_wb(a -> A)` | Writeback captures the ordered SPM value |
| O-06 | Pending `spm_wb(a -> A)`; load A | RAW: no forwarding of pending bridge data; wait until coherent installation |
| O-07 | Pending `spm_wb(a -> A)`; store A | WAW: newer coherent store remains ordered |
| O-08 | `spm_wb` reading a; younger `spm_st(a)` | WAR: source data captured before overwrite |
| O-09 | Bridge on a/A and unrelated access on b/B | Unrelated operations may progress; no false global serialization |
| O-10 | Committed bridge retires before install; fence or context switch | Retained destination-side record blocks completion until visible |
| O-11 | Faulting or squashed bridge after partial internal work | Architectural destination remains unchanged |
| O-12 | Multiple in-flight bridges with different source latencies | Final state follows legal order; no double completion or stale data |

**Assertion examples:** a destination cannot become visible before permitted commit; a younger conflicting access cannot consume stale bytes; a retired-but-pending bridge remains tracked; single-thread architectural memory order is conserved; SPM occupancy and ownership never exceed allocated capacity. Record assertion coverage and violations with cycle number, transaction ID, ROB/LSQ state, and dump paths.

## 4A. Mandatory Linux validation

`V-LNX-01` Test an actual RV64 Linux boot-to-PID1 on Ocelot with ordinary L2, then CF-disabled and CF-enabled modes, at each VLEN profile in RTL and attempted U50 physical implementations. Kernel banner alone is not success; check SBI/DTB/hart/`satp`, timer, MMU/fault, console, initramfs, userspace syscalls and guest recovery. Any host x86 Linux log is not a guest Linux boot log.

`V-LNX-02` Once the precise vector exception path is implemented, run Linux RVV and CacheFlex user binaries with two preempted tasks, bridge page faults, invalid user buffers, process termination, owner reuse and `fork/exec`, proving register/SPM state and memory isolation. Missing precise vector support blocks full CF Linux success but not scalar Linux boot testing.

`V-LNX-03` Test all `LINUX_SPEC.md` LNX-T01..T16 with independent oracle and source/hash receipts. Paired BL/CF Linux W1–W7 and L2 microbenchmark comparisons are required separately from bare-metal or gem5 results.

## 5. Privilege, OS, and security suite

Tests must include two threads, separate backing allocations, forced preemption during a long `spm_cp`, forced preemption during pending `spm_wb`, incorrect owner ID, stale handle, bad pointer, page permission fault, interrupted vector computation and successful context restoration. Ordinary vector register saves/restores and SPM state saves/restores are both required; the two are not interchangeable. A bare-metal execution counts as an ISA datapath test but **not** an OS context-switch test. Confirm no thread accesses another thread's residual X-state slots.

## 6. Numerical and benchmark verification

Use all seven Table III GEMM shapes (see `GEMM_WORKLOADS.csv`) for baseline and SPM at 512/1024/2048. Test small synthetic edge shapes as well: M/N/K = 1, values just below and above a vector/tile boundary, non-multiples of vector length, odd N, and last partial panel. Perform attention correctness checks for fused and unfused implementations, with causal and noncausal options supported by the chosen kernel. Confirm that full-layer composition multiplies component times/energies by the declared model operator counts without hiding failures.

The upstream Figure 7 audit uses three receipts: `CHECKSUM_LOGICAL`, `CHECKSUM_LOGICAL_L1`, `CHECKSUM_LOGICAL_WEIGHTED_L1`; for baseline-vs-SPM pairs it enforces a **1.5%** relative consistency threshold. The upstream `tests/smoke_gem5.sh` checks exact receipts and `system.l2.spmReads > 0` in its reference VL16/W7 cell. These are *artifact-specific* tests, not sufficient numerical ground truth for an independent RVV/FPGA port.

## 7. Simulation and RTL methodology

**Tenstorrent-specific regression entry point:** capture the pinned Chipyard and both direct/nested Ocelot commits; run the unmodified Bobcat configuration and supplied `tests/rvv/` bring-up/speculation/memory tests as baseline evidence. The existing `WithVector` sets `VLEN=256`; this is an upstream sanity test **separate from** the required 512/1024/2048 project target widths. Build three new width-specific configs and confirm active `vlenb`, FP16 arithmetic, masking, full register preservation and vector LSU serialization. Require directed precise fault/squash/PNR tests before enabling CacheFlex bridge or OS-equivalence assertions; the upstream documented absence of precise vector exceptions is a known uncovered requirement. Include an assertion that source tree used by simulation is the Chipyard-nested Ocelot checkout, with recorded SHA and patchset hash. The standalone Ocelot copy is a reference checkout and must not be silently substituted.

Support a bounded-size testbench that compiles without a complete OS; exhaustive local logic tests for way bitmap, range check and one-slot conversion; constrained-random and directed full-system RTL tests; and assertions or formal checks for queue/ownership invariants where tractable. Keep a reproducible seed and event trace for each randomized failure. Coverage bins must include every (width × instruction), every (width × bridge source-location: L1/L2/full miss), every hazard in O-01...O-12, and all ownership/preemption state transitions. Unreached mandatory bins are reported as **not covered**.

For implementations lacking OoO integration, mark O-01...O-12 / speculative testing **NOT_IMPLEMENTED** rather than replacing them with software-serial tests and declaring paper equivalence.

## 8. Evidence schema and acceptance

For each case record: `test_id`, source commit, ISA/ABI revision, target CPU/board if any, `implementation` (`paper_gem5`, `riscv_iss`, `rtl`, `fpga`), architecture, `VLEN_bits`, `SEW`, `LMUL`, active `vl`, input seed, binary hash, full command, start/end marker, result (`PASS|FAIL|BLOCKED|NOT_RUN`), comparison tolerance, oracle, output digest, SPM counters, assertion and coverage reports, raw log paths, and blockers. A gate passes only if its mandatory tests **actually ran** and all passed. A build, synthesized design, or generated figure is never proof of hardware functional correctness by itself.

## U50 qualification and safety additions

Beyond CPU CacheFlex tests, every on-board U50 claim requires `U50_TEST_SPEC.md`: physical SKU and PCI ID, correct CATTRIP connection (even when the HBM IP is omitted), power/cooling/clock safety, HBM calibration, host PCIe enumeration, AXI ID/ready-valid protocol assertions, CPU/HBM/host data-coherency tests, soft reset, timeout recovery, SLR crossing/CDC, resource and timing sign-off, independent 512/1024/2048 on-card data checks. Do not claim a test passed on U50 because it passed in RTL, gem5, Vitis hardware emulation or a different FPGA. Unsupported board modes shall be marked `UNSUPPORTED`, not silently dropped. The Vitis shell's dynamic resource usage and U50LV voltage must be reflected in timing/power results.

## Supplemental full-stack tests

See `SIMULATION_SPEC.md` for verification-environment separation and independent SPM oracle; `INTEGRATION_TEST_SPEC.md` for cross-stack admission tests; `DOMAIN_ACCEPTANCE_MATRIX.csv` for named new-domain test IDs. The original `U50_ACCEPTANCE_MATRIX.csv` remains the physical U50 test catalog.
