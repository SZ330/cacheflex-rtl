# MICROARCH_SPEC.md — CacheFlex OoO and L2 Scratchpad Integration

**Authority:** PAPER Sections III-A–III-F, Table II, Figures 3–6. Required for **paper-mechanism compatibility**, independent of whether the chosen FPGA can fit the design.

## 1. Paper-equivalent simulation configuration

| Element | Canonical paper setting |
|---|---|
| CPU | Armv8-A OoO, 2.5 GHz, single core |
| Fetch/commit | 5-wide fetch, 5-wide µop commit |
| Issue/dispatch/writeback | 8-wide |
| Structures | 128 ROB, 80 IQ, 32 regular LQ, 48 regular SQ |
| SPM LSU | 32 SPM LQ, 48 SPM SQ |
| Register files | 128 integer, 192 FP, 192 vector physical registers |
| Functional units | 2 integer ALUs, 2 vector/FP units; 2 load + 1 store ports |
| L1I/L1D | 64 KiB each, 4-way LRU, 64B lines, stride prefetch degree 4 |
| L2 | Private 512 KiB, 8-way LRU, 64B lines, AMPM prefetch (queue 32) |
| L3 | Shared 4 MiB, 16-way LRU, BOP prefetch (queue 32) |
| Main memory | Dual-channel DDR4-2400 8x8, 17-17-17 |

The experiment repository is the authoritative source for exact `gem5 -P` bus/latency overrides and case-specific SPM port counts (`spmLoadPorts=2` for VL4/8 and `1` for VL16 in its Figure 7 pinned cells; SPM store ports `1`). Preserve those flags for original artifact runs. Do **not** assume these cycles/frequencies are achievable after FPGA place-and-route.

## 2. Memory organization and allocation

**Tenstorrent integration target and gap:** Ocelot is a BOOM-based out-of-order core with an OVI-connected vector request queue/point-of-no-return (PNR), detached vector LSU and augmented scalar LSU. Chipyard incorporates it at `generators/boom` and provides TileLink-based cache/SoC integration. Locate the *actual* core-private and outer cache boundaries in the pinned Chipyard build; a generic Chipyard L2/shared cache is **not automatically** the private 512 KiB, 8-way, 64-byte-line L2 required for paper-mechanism fidelity. The design must either adapt a verified per-core private L2 block or explicitly add the needed private organization, preserving the regular coherence path. Investigate OVI/PNR, ROB and scalar/vector LSU ordering and precise-exception behavior before inserting CacheFlex queues/bridges. Upstream documentation states precise vector exceptions are currently missing. No source-level SPM design is assumed to exist in Ocelot upstream.

Partition selected private L2 ways into SPM mode at runtime; leave remaining ways functional as a coherent normal L2. Each 64B line in an SPM-designated way represents one SPM slot after lazy conversion. A 512/1024/2048-bit vector touches 1/2/4 slots. SPM slots bypass regular virtual translation, associative tag match and coherence probes; the bridge operations still use coherent regular-memory transactions. Avoid adding new SRAM arrays as a substitute for reclaiming L2 and then claiming equal physical cost. The published design includes a dedicated bank-arbitrated SPM read path and reuses L2 pipelines where possible.

The cache state adds `X` for SPM. On first slot use, a valid cache line converts lazily with clean invalidate/dirty writeback. Tag storage includes thread owner ID. `spm_deallocate` drains pending SPM accesses and returns ways lazily; new cache mode treats residual X as invalid. Bounds checks cover the full multi-slot vector transaction.

## 3. Dual-LSQ and bridge behavior

Separate SPM LQ/SQ for pure SPM memory operations. Add entries in **both** domains for bridge operations:

| Hazard/test | Required behavior |
|---|---|
| `spm_cp`: older coherent store → bridge source read | Read newest legally ordered value |
| `spm_cp`: pending destination → younger SPM load (RAW) | Hold or squash/replay until installed; never read old slot |
| `spm_cp`: pending destination → younger SPM store (WAW) | Ordered behind pending install |
| `spm_cp`: source access with older regular loads (WAR) | Architectural destination commit cannot precede older retirement |
| `spm_wb`: older SPM store → source | Obtain correct latest SPM value |
| `spm_wb`: pending regular destination → younger same-address load/store | Block until coherent installation; no store-to-load forwarding from bridge placeholder |
| `spm_wb`: source and younger conflicting SPM store (WAR) | Preserve read-before-overwrite ordering |
| Branch squash / exception | No squashed or faulting architectural update |
| Barrier / context switch | Wait on retained installation/order state, not merely retired ROB slot |

Bridges may retire like buffered stores before their data is installed, but destination-side ordering state must persist until installation completion. The coherent `spm_cp` read is non-destructive/non-allocating; source remains in its cache if present and is not filled on a miss. `spm_wb` uses normal coherent ownership/installation and acknowledgement. Do not implement a raw DMA copy or SPM store that ignores LSQ hazards and call it paper-equivalent.

## 4. RTL modules/interfaces (implementation plan)

A partition controller holds way-mode bitmaps, owner tags and slot bounds. An SPM LSQ handles address/data queues, disambiguation, replay and ROB commit hooks. A bridge engine translates one architectural bridge into regular and SPM domain transactions and tracks retained ordering metadata. An L2 SPM frontend arbitrates SRAM banks and the dedicated SPM read datapath. An OS-state block exposes privilege/CSRs and drain/spill/fill handshakes. These module boundaries are **proposed**, not implementation filenames in the paper.

Use transaction IDs and invariants to prove one completed architectural operation yields the expected state and no duplicate writes on replay. State machine must accept variable source latency (including full LLC/DRAM miss), backpressure, interleavings, and cache dirty evictions.

## 5. Required verification

**Platform-specific proof:** Run unit-level tests first at the currently exposed upstream VLEN=256 to validate the baseline Ocelot queue/LSU transaction interfaces, then separate project configurations at VLEN 512/1024/2048. Probe flush/recovery across PNR and detached vector LSU, source page faults, L2 bank arbitration under TileLink backpressure and owner transitions. A hardware SPM protocol implemented as a memory-mapped accelerator or new SRAM region alone does not establish the CacheFlex repurposed-private-L2 design.

At each VLEN, test one-/multi-slot accesses, bank boundaries, partial/unaligned policy, SPM/normal-way concurrency, ready/valid stall, aliasing and non-aliasing bridge queues, branch mispredict recovery, source-page exceptions, context preemption, retained order state, L2 dirty replacement and L3 coherence interactions. Run randomized address-dependent producer/consumer tests with an independent sequential reference model; collect LSQ occupancy, redirects, replay, SPM reads/writes, cache traffic and completion latencies.

## 6. Published area accounting is not FPGA area accounting

PAPER: 7,084 µm² for SPM LSQ, 1,293 µm² for L2-related logic, 8,377 µm² total; **2.02% of the baseline L2 area** including the LSQ, from a 12nm ASIC implementation. The L2-only increase is 0.31%. FPGA LUTs, FFs, BRAM, URAM, DSP, Fmax and board energy must be measured separately. These published figures are comparison references, not pass criteria for FPGA resource use.

## U50 adaptation and RTL timing model

The published Arm gem5 CPU, 2.5 GHz clock, DDR4 memory controller, L2 prefetcher and 12 nm area/energy model are **paper reference data only**. U50 implementation shall map a **private 512 KiB, 8-way, 64 B line** L2 and legal 64 B SPM slots into BRAM/URAM banks without introducing a separate SPM capacity silently. Track `spmSlotsPerVector = VLEN/512` (1,2,4 at the required widths), actual memory-beat segmentation, arbitration delays, dual-LSQ structural hazards and timing impact of added bank ports. Chipyard's existing L2 topology and TileLink protocol shall be surveyed before selecting a private-L2 insertion point; generic inclusive or shared cache is not automatically a paper-equivalent private L2. HBM2 is **off-chip backing memory**, not a replacement for the private L2's on-chip SRAM. See `U50_MEMORY_SYSTEM_SPEC.md` for address and coherence requirements.
