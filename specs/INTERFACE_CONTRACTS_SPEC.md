# INTERFACE_CONTRACTS_SPEC.md — Cross-Stack Versioned API and Data Contract

**Purpose:** define a single place to freeze *interfaces* that hardware, compiler, OS, firmware and host software must share. Values explicitly labeled **OPEN** are design decisions; this file intentionally does not invent unsupported RISC-V encodings or board address windows.

## 1. Version and compatibility policy

`IC-001` All generated binaries, hardware configuration manifests and runtime libraries must declare `project_abi_version`, `spm_isa_version`, `hardware_profile_id`, `vlen_bits`, `source_sha`, `build_id` and a schema version. An incompatible version is a hard error, not interpreted with guesswork.

`IC-002` Freeze a machine-readable interface registry alongside source with the following canonical records:

| Contract | Required fields | Source-of-truth document |
|---|---|---|
| SPM custom ISA | encoding/CSR table, legal operands, privilege, faults, per-op transfer semantics | `ISA_SPEC.md` |
| Guest RVV ABI | calling convention, register save/restore, vector controls and stack | `ABI_SPEC.md` |
| SPM runtime ABI | handles, sizes, flags, alignment, errors, fences, preserve/discard | `ABI_SPEC.md`, `OS_SPEC.md` |
| Hardware profile | VLEN/ELEN/SEW/LMUL/features, cache geometry, clock and protocol widths | `U50_CONFIG_PROFILE_SPEC.md` |
| Memory map | ROM/guest HBM/MMIO/SPM/host mailbox/buffer permissions and sizes | `U50_MEMORY_SYSTEM_SPEC.md` |
| Host control | register offsets, access widths, commands, state transitions and error codes | `HOST_CARD_INTERFACE_SPEC.md`, `U50_REGISTER_MAP.csv` |
| Image format | ELF/manifest fields, entry, checksum, memory range and ISA requirements | `FIRMWARE_SPEC.md` |
| Results | test/profile/environment IDs, source hashes, raw metrics, evidence and outcome | `RESULT_SCHEMA.json` |

`IC-003` Register maps, object encodings, RVV profile IDs, syscall numbers, state layouts and external binary formats may not be duplicated as independently edited constants in multiple codebases. Prefer generating headers/Scala parameters/assembler tables from the approved registry, then checking generated artifacts against golden fixtures.

## 2. Required hardware/software transaction rules

`IC-004` `SPM` is thread-private and its addresses are not normal pointers. User API functions accept handles and offsets; hardware receives bounded slot IDs and current owner. Host PCIe code never directly reads or writes SPM slots as regular HBM addresses.

`IC-005` For pure `spm_ld/st`, architectural vector length, masks, tails and slot span must have documented effect on every byte, including inactive lanes. For `spm_cp/wb`, freeze an explicit transfer granularity and no-partial-update-on-fault guarantee. All layers must use the same contract; a remaining ambiguity blocks opcode finalization and dependent intrinsics.

`IC-006` Host/guest shared HBM data follows a two-sided ownership handoff with cache clean/invalidate and DMA sync, even when all software runs on one physical card. A host completion status cannot precede required guest cache and bridge visibility.

`IC-007` The OS context-switch contract must include normal RVV state and CacheFlex control/ownership/spill state, and requires precise trap behavior. Where the current Ocelot vector unit cannot meet this guarantee, the full OS profile is marked not ready rather than weakening interface semantics.

## 3. Interface conformance tests

`IC-T01` generated compiler/assembler ISA table and RTL decoder agree for every opcode; `IC-T02` CSR and privileged modes agree with monitor/kernel; `IC-T03` host register map CSV agrees with actual RTL and API; `IC-T04` startup image manifest is validated against generated hardware profile; `IC-T05` shared memory boundaries agree across linker, host, OS and RTL; `IC-T06` byte/mask/tail semantics agree between independent oracle and RTL; `IC-T07` all error codes and completion transitions are exercised; `IC-T08` old/new ABI version mismatch fails safely; `IC-T09` each BL/CF bitstream reports correct profile; `IC-T10` receipt validation rejects missing on-board evidence.

## 4. Required deliverables

An approved interface registry, generated machine-readable files and headers, schema and validation scripts, interface test corpus, version migration policy, and release manifest with all pinned SHAs. The design may remain partly implemented, but no successful cross-stack build may use unresolved or mutually inconsistent values for required interfaces.

**Normative references:** `ISA_SPEC.md`, `ABI_SPEC.md`, `U50_REGISTER_MAP.csv`, `U50_CONFIG_PROFILES.csv`, `RESULT_SCHEMA.json`, `FIRMWARE_SPEC.md`, `HOST_CARD_INTERFACE_SPEC.md`.
