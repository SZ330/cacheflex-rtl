/*
 * GENERATED FILE - DO NOT EDIT.
 * Source: contracts/interface_registry.json v1.0.0
 * Registry SHA-256: a002af6f61e7daf06bea9237e9de4bfa3125108c543c7e75bb58bd1e1a481b2c
 * Regenerate: python3 contracts/gen_contracts.py --generate ; verify: --check
 */
#ifndef CACHEFLEX_ISA_H
#define CACHEFLEX_ISA_H

#if defined(__KERNEL__)
#include <linux/types.h>
#else
#include <stdint.h>
#endif

#ifndef CF_STATIC_ASSERT
#if defined(__cplusplus)
#define CF_STATIC_ASSERT(c, m) static_assert(c, m)
#else
#define CF_STATIC_ASSERT(c, m) _Static_assert(c, m)
#endif
#endif

#define CF_REGISTRY_VERSION "1.0.0"
#define CF_REGISTRY_SHA256 "a002af6f61e7daf06bea9237e9de4bfa3125108c543c7e75bb58bd1e1a481b2c"
#define CF_PROJECT_ABI_VERSION 0x00010000u
#define CF_SPM_ISA_VERSION 0x0100u

/* Opcode spaces */
#define CF_OPCODE_CUSTOM_0 0x0Bu
#define CF_OPCODE_CUSTOM_1 0x2Bu

/* Instruction word fields */
#define CF_INSN_OPCODE_SHIFT 0
#define CF_INSN_RD_SHIFT 7
#define CF_INSN_FUNCT3_SHIFT 12
#define CF_INSN_RS1_SHIFT 15
#define CF_INSN_RS2_SHIFT 20
#define CF_INSN_VM_SHIFT 25
#define CF_INSN_FUNCT7_SHIFT 25
#define CF_INSN_REG_MASK 0x1Fu

/* spm_config: spm_config rs1, rs2 (custom-1, privilege S) */
#define CF_MATCH_SPM_CONFIG 0x0000002Bu
#define CF_MASK_SPM_CONFIG 0xFE007FFFu
#define CF_FUNCT3_SPM_CONFIG 0x0u
#define CF_OP_ID_SPM_CONFIG 0u
#define CF_ENCODE_SPM_CONFIG(rs1, rs2) ((uint32_t)(CF_MATCH_SPM_CONFIG | ((((uint32_t)(rs2)) & 0x1Fu) << 20) | ((((uint32_t)(rs1)) & 0x1Fu) << 15)))
#define CF_IS_SPM_CONFIG(w) ((((uint32_t)(w)) & CF_MASK_SPM_CONFIG) == CF_MATCH_SPM_CONFIG)

/* spm_allocate: spm_allocate rd, rs1 (custom-1, privilege S) */
#define CF_MATCH_SPM_ALLOCATE 0x0000102Bu
#define CF_MASK_SPM_ALLOCATE 0xFFF0707Fu
#define CF_FUNCT3_SPM_ALLOCATE 0x1u
#define CF_OP_ID_SPM_ALLOCATE 1u
#define CF_ENCODE_SPM_ALLOCATE(rd, rs1) ((uint32_t)(CF_MATCH_SPM_ALLOCATE | ((((uint32_t)(rs1)) & 0x1Fu) << 15) | ((((uint32_t)(rd)) & 0x1Fu) << 7)))
#define CF_IS_SPM_ALLOCATE(w) ((((uint32_t)(w)) & CF_MASK_SPM_ALLOCATE) == CF_MATCH_SPM_ALLOCATE)

/* spm_deallocate: spm_deallocate rd, rs1 (custom-1, privilege S) */
#define CF_MATCH_SPM_DEALLOCATE 0x0000202Bu
#define CF_MASK_SPM_DEALLOCATE 0xFFF0707Fu
#define CF_FUNCT3_SPM_DEALLOCATE 0x2u
#define CF_OP_ID_SPM_DEALLOCATE 2u
#define CF_ENCODE_SPM_DEALLOCATE(rd, rs1) ((uint32_t)(CF_MATCH_SPM_DEALLOCATE | ((((uint32_t)(rs1)) & 0x1Fu) << 15) | ((((uint32_t)(rd)) & 0x1Fu) << 7)))
#define CF_IS_SPM_DEALLOCATE(w) ((((uint32_t)(w)) & CF_MASK_SPM_DEALLOCATE) == CF_MATCH_SPM_DEALLOCATE)

/* spm_ld: spm_ld vd, (rs1)[, v0.t] (custom-0, privilege U) */
#define CF_MATCH_SPM_LD 0x0000000Bu
#define CF_MASK_SPM_LD 0xFDF0707Fu
#define CF_FUNCT3_SPM_LD 0x0u
#define CF_OP_ID_SPM_LD 3u
#define CF_ENCODE_SPM_LD(vd, rs1, vm) ((uint32_t)(CF_MATCH_SPM_LD | ((((uint32_t)(vm)) & 0x1u) << 25) | ((((uint32_t)(rs1)) & 0x1Fu) << 15) | ((((uint32_t)(vd)) & 0x1Fu) << 7)))
#define CF_IS_SPM_LD(w) ((((uint32_t)(w)) & CF_MASK_SPM_LD) == CF_MATCH_SPM_LD)

/* spm_st: spm_st vs3, (rs1)[, v0.t] (custom-0, privilege U) */
#define CF_MATCH_SPM_ST 0x0000100Bu
#define CF_MASK_SPM_ST 0xFDF0707Fu
#define CF_FUNCT3_SPM_ST 0x1u
#define CF_OP_ID_SPM_ST 4u
#define CF_ENCODE_SPM_ST(vs3, rs1, vm) ((uint32_t)(CF_MATCH_SPM_ST | ((((uint32_t)(vm)) & 0x1u) << 25) | ((((uint32_t)(rs1)) & 0x1Fu) << 15) | ((((uint32_t)(vs3)) & 0x1Fu) << 7)))
#define CF_IS_SPM_ST(w) ((((uint32_t)(w)) & CF_MASK_SPM_ST) == CF_MATCH_SPM_ST)

/* spm_cp: spm_cp rs1, rs2 (custom-0, privilege U) */
#define CF_MATCH_SPM_CP 0x0000200Bu
#define CF_MASK_SPM_CP 0xFE007FFFu
#define CF_FUNCT3_SPM_CP 0x2u
#define CF_OP_ID_SPM_CP 5u
#define CF_ENCODE_SPM_CP(rs1, rs2) ((uint32_t)(CF_MATCH_SPM_CP | ((((uint32_t)(rs2)) & 0x1Fu) << 20) | ((((uint32_t)(rs1)) & 0x1Fu) << 15)))
#define CF_IS_SPM_CP(w) ((((uint32_t)(w)) & CF_MASK_SPM_CP) == CF_MATCH_SPM_CP)

/* spm_wb: spm_wb rs1, rs2 (custom-0, privilege U) */
#define CF_MATCH_SPM_WB 0x0000300Bu
#define CF_MASK_SPM_WB 0xFE007FFFu
#define CF_FUNCT3_SPM_WB 0x3u
#define CF_OP_ID_SPM_WB 6u
#define CF_ENCODE_SPM_WB(rs1, rs2) ((uint32_t)(CF_MATCH_SPM_WB | ((((uint32_t)(rs2)) & 0x1Fu) << 20) | ((((uint32_t)(rs1)) & 0x1Fu) << 15)))
#define CF_IS_SPM_WB(w) ((((uint32_t)(w)) & CF_MASK_SPM_WB) == CF_MATCH_SPM_WB)

/* CSRs (supervisor custom block) */
#define CF_CSR_SPM_CTL 0x5C0u
#define CF_CSR_SPM_BASE 0x5C1u
#define CF_CSR_SPM_BOUND 0x5C2u
#define CF_CSR_SPM_BACKING_PTR 0x5C3u
#define CF_CSR_SPM_STATUS 0x5C4u

/* spm_ctl fields (RW) */
#define CF_SPM_CTL_ENABLE_SHIFT 0
#define CF_SPM_CTL_ENABLE_WIDTH 1
#define CF_SPM_CTL_ENABLE_MASK 0x0000000000000001ull
#define CF_SPM_CTL_ACTIVE_WAYS_SHIFT 1
#define CF_SPM_CTL_ACTIVE_WAYS_WIDTH 8
#define CF_SPM_CTL_ACTIVE_WAYS_MASK 0x00000000000001FEull
#define CF_SPM_CTL_PRESERVE_DEFAULT_SHIFT 9
#define CF_SPM_CTL_PRESERVE_DEFAULT_WIDTH 1
#define CF_SPM_CTL_PRESERVE_DEFAULT_MASK 0x0000000000000200ull
#define CF_SPM_CTL_RESERVED0_SHIFT 10
#define CF_SPM_CTL_RESERVED0_WIDTH 6
#define CF_SPM_CTL_RESERVED0_MASK 0x000000000000FC00ull
#define CF_SPM_CTL_OWNER_ID_SHIFT 16
#define CF_SPM_CTL_OWNER_ID_WIDTH 16
#define CF_SPM_CTL_OWNER_ID_MASK 0x00000000FFFF0000ull
#define CF_SPM_CTL_FAULTS_SHIFT 32
#define CF_SPM_CTL_FAULTS_WIDTH 8
#define CF_SPM_CTL_FAULTS_MASK 0x000000FF00000000ull
#define CF_SPM_CTL_RESERVED1_SHIFT 40
#define CF_SPM_CTL_RESERVED1_WIDTH 24
#define CF_SPM_CTL_RESERVED1_MASK 0xFFFFFF0000000000ull

/* spm_base fields (RW) */
#define CF_SPM_BASE_BASE_SHIFT 0
#define CF_SPM_BASE_BASE_WIDTH 64
#define CF_SPM_BASE_BASE_MASK 0xFFFFFFFFFFFFFFFFull
#define CF_SPM_BASE_ALIGN_BYTES 64u

/* spm_bound fields (RW) */
#define CF_SPM_BOUND_BOUND_SHIFT 0
#define CF_SPM_BOUND_BOUND_WIDTH 64
#define CF_SPM_BOUND_BOUND_MASK 0xFFFFFFFFFFFFFFFFull
#define CF_SPM_BOUND_ALIGN_BYTES 64u

/* spm_backing_ptr fields (RW) */
#define CF_SPM_BACKING_PTR_PTR_SHIFT 0
#define CF_SPM_BACKING_PTR_PTR_WIDTH 64
#define CF_SPM_BACKING_PTR_PTR_MASK 0xFFFFFFFFFFFFFFFFull
#define CF_SPM_BACKING_PTR_ALIGN_BYTES 4096u

/* spm_status fields (RO) */
#define CF_SPM_STATUS_VLENB_SHIFT 0
#define CF_SPM_STATUS_VLENB_WIDTH 16
#define CF_SPM_STATUS_VLENB_MASK 0x000000000000FFFFull
#define CF_SPM_STATUS_MAX_WAYS_SHIFT 16
#define CF_SPM_STATUS_MAX_WAYS_WIDTH 8
#define CF_SPM_STATUS_MAX_WAYS_MASK 0x0000000000FF0000ull
#define CF_SPM_STATUS_ACTIVE_WAYS_SHIFT 24
#define CF_SPM_STATUS_ACTIVE_WAYS_WIDTH 8
#define CF_SPM_STATUS_ACTIVE_WAYS_MASK 0x00000000FF000000ull
#define CF_SPM_STATUS_PENDING_BRIDGES_SHIFT 32
#define CF_SPM_STATUS_PENDING_BRIDGES_WIDTH 8
#define CF_SPM_STATUS_PENDING_BRIDGES_MASK 0x000000FF00000000ull
#define CF_SPM_STATUS_SPM_ISA_VERSION_SHIFT 40
#define CF_SPM_STATUS_SPM_ISA_VERSION_WIDTH 16
#define CF_SPM_STATUS_SPM_ISA_VERSION_MASK 0x00FFFF0000000000ull
#define CF_SPM_STATUS_NUM_SETS_LOG2_SHIFT 56
#define CF_SPM_STATUS_NUM_SETS_LOG2_WIDTH 8
#define CF_SPM_STATUS_NUM_SETS_LOG2_MASK 0xFF00000000000000ull
#define CF_SPM_STATUS_MAX_WAYS_VALUE 8u
#define CF_SPM_STATUS_SPM_ISA_VERSION_VALUE 0x0100u
#define CF_SPM_STATUS_NUM_SETS_LOG2_VALUE 10u

/* spm_fault: custom synchronous exception, delegable via medeleg[24] */
#define CF_CAUSE_SPM_FAULT 24u
#define CF_MEDELEG_SPM_FAULT_BIT 24
#define CF_SPM_FAULT_BOUNDS 0x01u
#define CF_SPM_FAULT_ALIGN 0x02u
#define CF_SPM_FAULT_OWNER_DISABLED 0x03u
#define CF_SPM_FAULT_ILLEGAL_BITMAP_SELECTOR 0x04u
#define CF_SPM_FAULT_BACKING_PMP_WRAP 0x05u
#define CF_SPM_FAULT_BUS_DENIED_CORRUPT 0x06u
#define CF_SPM_FAULT_CAPACITY_BUSY 0x07u
#define CF_SPM_FAULT_BRIDGE_XLATE 0x08u
#define CF_SPM_CTL_FAULT_BIT_BOUNDS 32
#define CF_SPM_CTL_FAULT_BIT_ALIGN 33
#define CF_SPM_CTL_FAULT_BIT_OWNER_DISABLED 34
#define CF_SPM_CTL_FAULT_BIT_ILLEGAL_BITMAP_SELECTOR 35
#define CF_SPM_CTL_FAULT_BIT_BACKING_PMP_WRAP 36
#define CF_SPM_CTL_FAULT_BIT_BUS_DENIED_CORRUPT 37
#define CF_SPM_CTL_FAULT_BIT_CAPACITY_BUSY 38
#define CF_SPM_CTL_FAULT_BIT_BRIDGE_XLATE 39
#define CF_SPM_FAULT_TVAL_SUBCODE_SHIFT 56
#define CF_SPM_FAULT_TVAL_SUBCODE_WIDTH 8
#define CF_SPM_FAULT_TVAL_SUBCODE_MASK 0xFF00000000000000ull
#define CF_SPM_FAULT_TVAL_OP_ID_SHIFT 52
#define CF_SPM_FAULT_TVAL_OP_ID_WIDTH 4
#define CF_SPM_FAULT_TVAL_OP_ID_MASK 0x00F0000000000000ull
#define CF_SPM_FAULT_TVAL_RESERVED_SHIFT 48
#define CF_SPM_FAULT_TVAL_RESERVED_WIDTH 4
#define CF_SPM_FAULT_TVAL_RESERVED_MASK 0x000F000000000000ull
#define CF_SPM_FAULT_TVAL_OPERAND_SHIFT 0
#define CF_SPM_FAULT_TVAL_OPERAND_WIDTH 48
#define CF_SPM_FAULT_TVAL_OPERAND_MASK 0x0000FFFFFFFFFFFFull
#define CF_SPM_FAULT_TVAL(subcode, op_id, operand) ((((uint64_t)(subcode)) << CF_SPM_FAULT_TVAL_SUBCODE_SHIFT) | (((uint64_t)(op_id) & 0xFull) << CF_SPM_FAULT_TVAL_OP_ID_SHIFT) | (((uint64_t)(operand)) & CF_SPM_FAULT_TVAL_OPERAND_MASK))

/* spm_allocate / spm_deallocate rs1 operand */
#define CF_WAY_OPERAND_WAYS_SHIFT 0
#define CF_WAY_OPERAND_WAYS_WIDTH 8
#define CF_WAY_OPERAND_WAYS_MASK 0x00000000000000FFull
#define CF_WAY_OPERAND_PRESERVE_SHIFT 8
#define CF_WAY_OPERAND_PRESERVE_WIDTH 1
#define CF_WAY_OPERAND_PRESERVE_MASK 0x0000000000000100ull
#define CF_WAY_OPERAND_RESERVED_SHIFT 9
#define CF_WAY_OPERAND_RESERVED_WIDTH 55
#define CF_WAY_OPERAND_RESERVED_MASK 0xFFFFFFFFFFFFFE00ull

/* spm_config selectors (x[rs1]) */
#define CF_SPM_CONFIG_SEL_SPM_CTL 0u
#define CF_SPM_CONFIG_SEL_SPM_BASE 1u
#define CF_SPM_CONFIG_SEL_SPM_BOUND 2u
#define CF_SPM_CONFIG_SEL_SPM_BACKING_PTR 3u

/* SPM / private-L2 reference geometry */
#define CF_SPM_L2_BYTES 524288u
#define CF_SPM_L2_WAYS 8u
#define CF_SPM_LINE_BYTES 64u
#define CF_SPM_SETS 1024u
#define CF_SPM_WAY_BYTES 65536u
#define CF_SPM_LOG2_WAY_BYTES 16u
#define CF_SPM_SLOT_BYTES 64u
#define CF_SPM_SLOTS_TOTAL 8192u
#define CF_SPM_MIN_NORMAL_WAYS 1u
#define CF_SPM_MAX_SPM_WAYS 7u
#define CF_BRIDGE_BYTES 64u

#endif /* CACHEFLEX_ISA_H */
