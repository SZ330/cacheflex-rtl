# U50_MEMORY_SYSTEM_SPEC.md — CacheFlex Private L2, HBM2, AXI and Host DMA

**Status:** proposed project-specific interconnect and memory contract. The original CacheFlex private-L2 requirements derive from the paper; the U50 mapping is a new RISC-V/FPGA implementation. See `MICROARCH_SPEC.md` for required queue and SPM coherence semantics and `U50_PLATFORM_SPEC.md` for physical HBM facts.

## 1. Memory hierarchy and architectural boundaries

Required conceptual data path:

```text
host application / XRT / PCIe DMA  ------> host-visible HBM buffers
                                           ^
                                           |  explicitly noncoherent unless proven otherwise
RV64 Ocelot instruction fetch ----> L1I --+-- coherent interconnect / TileLink-AXI bridge --> U50 HBM2
RV64 Ocelot normal load/store ---> L1D ----> private 512KiB L2 cache ways --+
                                                               ^           |
RVV/CacheFlex SPM LSQ ----------------> dedicated banked SPM read/write ----+
SPM bridge ops (cp/wb) --------------- coordinated normal/SPM pipelines ------+
```

`MEM-001`: a **single CPU's private on-chip L2** shall be physically allocated before any shared memory/memory controller. If Chipyard's selected cache controller is shared or inclusive at a different SoC boundary, neither its capacity nor its coherence policy may be silently treated as a paper-identical private L2. `MEM-002`: the CacheFlex SPM shall reuse SRAM **from the same L2 cache ways**; a separately instantiated 512KiB scratchpad may be a useful functional prototype but is a different architecture and cannot be labeled way-repurposed CacheFlex. `MEM-003`: other active L2 ways shall continue to process ordinary tag/replacement/coherence requests correctly. `MEM-004`: host DMA shall not directly modify protected SPM slots.

## 2. L2 parameter and allocation model

Reference architectural configuration: **512 KiB capacity; 8 ways; 64-byte line; 1,024 sets; 8,192 lines/slots; 64 KiB SRAM data per way**. One cache line is one 64-byte SPM slot. The paper's Figure 4 illustrative configuration uses ways 0–5 for SPM and ways 6–7 as normal cache; this is **an example allocation**, not a requirement to fix six ways in every workload. Allocate a configurable, contiguous and capacity-checked per-thread SPM window based on the selected ways and set indices. SPM address encoding, slot-to-way mapping and legal region boundaries must be versioned in the ISA and runtime specification.

`MEM-005`: on first SPM use after a way enters SPM mode, clean regular-cache victims must invalidate and dirty victims must write back through legal coherence, without double ownership or data loss. `MEM-006`: the extra X/SPM cache-line state must not be treated as normal valid coherent cache data. `MEM-007`: tagged SPM owner and bounds shall be checked before each load, store or bridge side effect. `MEM-008`: deallocation must drain outstanding SPM operations and retained bridge state and spill/discard according to the documented OS policy; only then may ways return to cache. `MEM-009`: no SPM data from a previous owner may be exposed when a way is reallocated.

## 3. VLEN, FP16 and physical transfer sizes

| Architectural RVV VLEN | `vlenb` | FP16 elements per LMUL=1 | 64-byte SPM slots spanned by full vector |
|---:|---:|---:|---:|
| 512 bits | 64 bytes | 32 | 1 |
| 1024 bits | 128 bytes | 64 | 2 |
| 2048 bits | 256 bytes | 128 | 4 |

`MEM-010`: a complete architectural SPM transfer is one architecturally ordered instruction, even if issued as multiple sub-transactions. Multiple 64-byte slots shall be correctly ordered, byte-enabled, fault-atomic under the defined exception policy, and checked for overflow. No falsely assumed 2048-bit fabric port is permitted. For each width record `VLEN`, actual `setvMemDataBits`, AXI beat width, beats/transaction, bank conflict stalls and physical SRAM replication or muxing. `MEM-011`: handle arbitrary legal tails, masks, LMUL and SEW (according to the ISA support matrix), including the final partial slot without corrupting adjacent data.

## 4. U50 HBM2 mapping and HBM-IP constraints

U50 has **two 4GB HBM stacks**, **8GB total**, **32 AXI pseudo-channel interfaces** and the HBM controller is attached to **SLR0**. The DMA and CPU paths must use a legal supported AXI topology; interconnect width, ID space, burst/response ordering, clock crossing, bank/pseudo-channel selection and timeout behavior must be enumerated rather than assumed. The project shall supply a deterministic logical-to-physical HBM mapping in its chosen U50 shell or RTL IP integration, and shall reserve memory for guest images, tensors, stack, self-test results, host descriptors and logs with explicit sizes. Do not allocate beyond available HBM addressable by the installed platform.

**Proposed CPU-visible memory regions (require confirmation against generated Chipyard and U50 platform maps):** boot ROM/local scratch RAM below 0x00100000; device MMIO at 0x10000000; guest HBM mapped beginning at 0x0000000080000000. A contiguous 8GB guest HBM region would end *exclusive* at 0x0000000280000000, but actual host/HBM shell topology may require multiple disjoint windows or a smaller first-stage aperture. These example base addresses are a proposed design contract, **not** vendor-provided U50 HBM addresses. Record the finally approved address map in a machine-readable manifest and test for overlap with Chipyard's existing CLINT/PLIC/debug ROM, page table, DMA and TileLink windows before implementation.

`MEM-012`: guard every HBM master request with address/range checks for guest-authorized buffers. `MEM-013`: initialize HBM and confirm controller readiness before releasing CPU reset. `MEM-014`: verify burst splitting at 4KiB boundaries, byte strobes, AXI IDs and response backpressure; detect and report bus faults/timeouts. `MEM-015`: keep CDC and SLR0/SLR1 crossings explicit with constraints and stress tests. `MEM-016`: document whether HBM ECC/parity is enabled; do not assume ECC silently. `MEM-017`: use AMD's required CATTRIP wiring, never omit it in a custom top-level design.

## 5. Host DMA vs guest CPU cache coherency

The host's XRT/DMA traffic and the Ocelot cache hierarchy are **not presumed coherent**. A host-write followed by guest-read must use an explicit handoff, e.g. host sync-to-device; program/descriptor visibility fence; guest invalidation of cacheable target ranges; then release/start. A guest-write followed by host-read must flush/clean all relevant dirty guest cache lines and establish a producer fence, report completion, then host sync-from-device. An alternate uncached shared-memory window is permitted only if buffer attributes, ordering and throughput costs are specified and tested.

`MEM-018`: prove the protocol at cold and warm cache with CPU and host accessing the same buffer on alternating ownership turns. `MEM-019`: prove reset and cancellation cannot expose uninitialized host buffers as successful results. `MEM-020`: isolate SPM addresses from guest physical HBM and CPU MMIO addresses; no VA-to-SPM translation or DMA alias is implicit. `MEM-021`: maintain correct source/destination visibility for `spm_cp`/`spm_wb` while normal cache lines may be dirty, shared or in-flight.

## 5A. Linux-capable guest memory and CacheFlex

`MEM-LNX-01` Provide valid Linux guest RAM mappings and reserved-memory descriptions for firmware, kernel, initramfs, DTB, page tables, DMA and CacheFlex spill backing. HBM-backed guest pages are normal cacheable memory; SPM ways remain a separate kernel-managed slot namespace, not ordinary Linux page frames. Confirm host/guest DMA ownership transitions and page-fault-safe `spm_cp/spm_wb` bridges under the Linux driver contract in `LINUX_SPEC.md`.

## 6. Required measurements and invariants

Each configuration must log baseline vs CacheFlex: normal-cache reads/writes, L1D/L2 misses, SPM loads/stores, `spm_cp`/`spm_wb`, bank arbitration wait cycles, outstanding bridge count, HBM bytes and per-port utilization, host DMA bytes/latency, core cycles, achieved clock and device SLR placement. The top shall expose legal counters or trace endpoints. Do not report paper ASIC L2 hit latency or access-energy as FPGA measurements. If the U50 realization uses a new L2, changes prefetch policies, reduces bank ports or shares SPM bandwidth with ordinary L2, report that implementation delta and classify the result as `PROJECT_EXTENSION` with optional Figure 8-style comparisons.

## 7. Tests and acceptance

`MS-01` normal cache load/store including conflict eviction; `MS-02` dirty-cache victim first SPM takeover; `MS-03` 1/2/4-slot 512/1024/2048-bit SPM roundtrip; `MS-04` `spm_cp` ordinary dirty-source visibility; `MS-05` `spm_wb` output host DMA visibility; `MS-06` branch squash and precise-fault side effects; `MS-07` two-owner isolation; `MS-08` pressure with 32 concurrent SPM loads, 48 concurrent stores or equivalent queue-full boundary testing (if paper-equivalent queue sizes), all with randomized backpressure; `MS-09` 4KiB boundary and HBM channel/SLR boundary; `MS-10` reset during pending traffic; `MS-11` randomized bank conflicts; `MS-12` host/guest alternating ownership. PASS requires an independent data oracle, no lost or duplicate transactions, traceable counters and completed RTL/U50 results labeled with their environment.
