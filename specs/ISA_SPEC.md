# ISA_SPEC.md — CacheFlex Instruction and Memory Semantics

**Authority:** PAPER Table I, Sections III-A–III-F, adapted as a **PROJECT** RISC-V extension proposal. Encodings and CSR addresses remain human-owned decisions.

## 1. Required instructions

| Mnemonic | Operands (paper notation) | Privilege | Architectural effect |
|---|---|---|---|
| `spm_config` | `addr, data` | OS privileged | Update valid control/status configuration |
| `spm_allocate` | L2-way bitmap | OS privileged | Assign selected private L2 ways to thread SPM mode |
| `spm_deallocate` | L2-way bitmap | OS privileged | Drain and return ways to normal cache mode |
| `spm_ld` | `{spm_addr}, #reg` | User | SPM slot(s) to architectural vector register |
| `spm_st` | `#reg, {spm_addr}` | User | Vector register to SPM slot(s) |
| `spm_cp` | `[addr], {spm_addr}` | User | Coherent regular-memory read, install copy in SPM |
| `spm_wb` | `{spm_addr}, [addr]` | User | SPM read, coherent regular-memory write |

The mnemonics describe **semantics**; the Arm paper's encoding scheme is not a RISC-V standard. Choose custom instruction bit patterns and CSR addresses only after human approval. Produce an unambiguous encoding map with legal operands, constraints, assembler/disassembler golden bytes, illegal instruction tests, and version ID. Support a fallback software runtime with the *same functional API* for non-CacheFlex CPUs, but label its timing non-equivalent.

## 2. SPM address/domain contract

SPM mode maps each converted 64-byte L2 line to a directly addressed **slot** identified by way and set index. SPM addresses belong to a thread-private space, not regular virtual memory. Legal accesses are bounded by `spm_base`/`spm_bound` and current owner. Ordinary memory uses the standard translation/coherence path; pure SPM load/store bypasses those operations. L2 tags may hold owner thread ID; non-SPM ways remain conventional. Software cannot access another thread's resident slots.

A full vector load/store spans 1, 2, or 4 contiguous 64B slots at widths 512/1024/2048 bits respectively. Decode must enforce bounds across the *entire* transaction, not just the first slot. Predication, tail, partial writes, alignment, and cross-bank behavior must be explicitly specified for the RVV port; any unspecified property is blocked for approval rather than guessed. `spm_cp` and `spm_wb` are bridge operations; their exact per-operation transfer granularity/encoding is part of the target contract and shall be fixed before implementing a compiler intrinsic.

## 3. Ordering and speculation

**Ocelot integration constraint:** Tenstorrent Ocelot’s `README-TT.md` explicitly states vector instructions do **not** currently provide precise exceptions. The project must prove a precise architectural boundary and prevent any squashed or faulting `spm_cp/spm_wb` destination effects when integrating the BOOM ROB, OVI vector queue/PNR, detached vector LSU and regular LSU. Until proven, mark the precise-exception and OS-compatibility sections `BLOCKED` rather than weakening ISA guarantees.

`spm_ld/spm_st` go only to a dedicated SPM LSQ. `spm_cp` and `spm_wb` have coordinated entries in the regular and SPM LSQs. Correctly enforce RAW, WAW, WAR for bridge and non-bridge operations, with address-conflict squash/replay and in-order architectural retirement. `spm_cp` reads the most recent coherent source value without allocating/evicting its source line and cannot architecturally update its destination until commit. The source must be validated through normal translation/permission checks. `spm_wb` must use the ordinary coherent write path, with completion visible according to normal memory ordering. Buffered retirement may precede installation, but retained ordering metadata and fences must prevent stale observations. Squashed or faulting bridges have **no architectural destination effect**.

## 4. Way conversion and state

SPM allocation must not bulk flush all cache lines. A slot converts lazily on first SPM use: a valid clean resident line is invalidated and a dirty one is written back through the normal coherence path before SPM ownership. Deallocation drains all outstanding and retained bridge state, preserves live data by spilling when required by policy (or discards only with explicit ownership/lifetime semantics), then lazily re-enables cache mode. Use a distinct `X` SPM coherence state; old `X` entries are treated invalid when the way returns to cache mode.

## 5. Privilege/exception testing

`ISA-01` privileged operation rejected in user mode; `ISA-02` legal way bitmap; `ISA-03` bounds fault, including last-slot crossing; `ISA-04` cross-thread owner check; `ISA-05` coherent source page/protection fault with no SPM update; `ISA-06` squashed bridge with no update; `ISA-07` SPM register round-trip; `ISA-08` copy/writeback after dirty cache/source changes; `ISA-09` cache ways still work when other ways are SPM; `ISA-10` barriers wait for retained destination records.

Repeat `ISA-03`, `ISA-07`, `ISA-08`, and `ISA-10` for VLEN=512/1024/2048 and across bank/slot boundaries. Match `ISA_SPEC.md` with `ABI_SPEC.md` and `MICROARCH_SPEC.md` through a shared reviewed version identifier.

## U50 capability and versioning note

U50 does not change the required seven CacheFlex instruction classes or SPM state semantics. The proposed RISC-V custom encoding is a **project ISA extension**, not part of upstream RVV 1.0. The `VLEN=512/1024/2048` settings represent physical architectural maximum vector register widths, while the active RVV `vl` is the number of active elements. The RISC-V guest's SPM operations use thread-private SPM slot addresses; they are **not** host PCIe MMIO operations and do not directly address HBM. The host's PCIe control register layout is project-defined in `HOST_CARD_INTERFACE_SPEC.md`, not an ISA opcode. The contract must state whether per-SPM instruction granularity is 64 B, VLEN-wide with multiple slots, and what tail/predication semantics are; absent formal definition must block opcode freeze.
