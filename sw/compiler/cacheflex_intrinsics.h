/*
 * cacheflex_intrinsics.h - exact-encoding CacheFlex intrinsics for RV64/RVV guests (GCC 13.2.0).
 *
 * Every encoding is derived from contracts/generated/cacheflex_isa.h (CF_MATCH_* words and the
 * CF_INSN_* field shifts); nothing here duplicates an opcode, funct3/funct7 or CSR number.  The
 * instructions are emitted with GNU as ".insn r" directives whose opcode/funct3/funct7 come from
 * "i" operands, so the assembler produces the frozen bit pattern and the unused fields are always
 * encoded as x0 (ISA-DEC-01: rd = 0 for spm_config/spm_cp/spm_wb, rs2 = 0 for spm_allocate/
 * spm_deallocate/spm_ld/spm_st, funct7 / inst[31:26] = 0 apart from the spm_ld/spm_st vm bit).
 *
 * Ordering (BE-04..06, CC-006..011): every CacheFlex statement is "asm volatile" with a "memory"
 * clobber, so GCC never CSEs, hoists, sinks, speculates or reorders a CacheFlex op against another
 * CacheFlex op or against any C load/store.  The bridges additionally name the 64 B regular-memory
 * line they read (spm_cp) or write (spm_wb) as "m" operands, the explicit aliasing annotation.
 * Vector blocks clobber the vector registers they use plus "vl"/"vtype".
 *
 * Privilege separation (BE-04..06): user code gets only spm_ld/spm_st/spm_cp/spm_wb and fences.
 * spm_config/spm_allocate/spm_deallocate and the 0x5C0..0x5C4 CSR accessors exist only when the
 * translation unit defines CF_PRIVILEGED (firmware monitor / OS kernel objects).
 *
 * Global ISA (CC-T10): translation units are compiled with -march=rv64imafdv; vector FP16 only ever
 * appears inside ".option push / .option arch, +zvfh / .option pop" regions, never scalar FP16.
 *
 * Host builds (CF_HOST_EMU, no __riscv) route every op to the architectural host model in
 * sw/hostemu/cf_emu.h so the identical C call sites can be tested on x86.
 */
#ifndef CACHEFLEX_INTRINSICS_H
#define CACHEFLEX_INTRINSICS_H

#include <stddef.h>
#include <stdint.h>

#include "cacheflex_isa.h"

#if defined(__riscv) && !defined(CF_HOST_EMU)
#define CF_TARGET_RVV 1
#else
#define CF_TARGET_RVV 0
#endif

/* CC-T10 / guest_abi.fp16_isa_gating: BOOM has no scalar Zfh/Zfhmin, so a global -march that advertises
 * them (or Zvfh, which implies Zfhmin) is rejected at compile time instead of being silently used. */
#if CF_TARGET_RVV && (defined(__riscv_zfh) || defined(__riscv_zfhmin) || defined(__riscv_zvfh) || \
                      defined(__riscv_zvfhmin))
#error "CC-T10: compile with -march=rv64imafdv; FP16 lives only in scoped .option arch,+zvfh vector asm"
#endif

/* CF_VARIANT_CF = 1: riscv_rvv_cacheflex build; 0: riscv_rvv_baseline build (zero SPM ops, BE-07). */
#ifndef CF_VARIANT_CF
#error "define CF_VARIANT_CF (1 = CacheFlex build, 0 = baseline build with zero SPM instructions)"
#endif

#if !CF_TARGET_RVV
#include "cf_emu.h"
#endif

#define CF_INLINE static inline __attribute__((always_inline))

/* ---- encoding fields, all derived from the frozen match words ---------------------------- */
#define CF_INSN_OPCODE_OF(match) ((match) & 0x7Fu)
#define CF_INSN_FUNCT3_OF(match) (((match) >> CF_INSN_FUNCT3_SHIFT) & 0x7u)
#define CF_INSN_FUNCT7_OF(match) (((match) >> CF_INSN_FUNCT7_SHIFT) & 0x7Fu)
/* spm_ld/spm_st: vm = inst[25] = bit 0 of the .insn r funct7 operand */
#define CF_INSN_VM_IN_FUNCT7 (1u << (CF_INSN_VM_SHIFT - CF_INSN_FUNCT7_SHIFT))

CF_STATIC_ASSERT(CF_INSN_OPCODE_OF(CF_MATCH_SPM_LD) == CF_OPCODE_CUSTOM_0, "spm_ld in custom-0");
CF_STATIC_ASSERT(CF_INSN_OPCODE_OF(CF_MATCH_SPM_CONFIG) == CF_OPCODE_CUSTOM_1, "spm_config in custom-1");
CF_STATIC_ASSERT(CF_ENCODE_SPM_LD(8, 10, 1) == (CF_MATCH_SPM_LD | (8u << CF_INSN_RD_SHIFT) |
                 (10u << CF_INSN_RS1_SHIFT) | (CF_INSN_VM_IN_FUNCT7 << CF_INSN_FUNCT7_SHIFT)),
                 "spm_ld vm bit is .insn funct7 bit 0");
CF_STATIC_ASSERT(CF_ENCODE_SPM_CP(10, 11) == (CF_MATCH_SPM_CP | (10u << CF_INSN_RS1_SHIFT) |
                 (11u << CF_INSN_RS2_SHIFT)), "spm_cp field layout");

/* ---- named "i" operands for asm blocks that embed CacheFlex ops --------------------------- */
/* Use with CF_ASM_SPM_LD()/CF_ASM_SPM_ST() inside a larger asm statement (e.g. a microkernel),
 * listing the matching CF_ASM_*_OPERANDS among the asm inputs. */
#define CF_ASM_SPM_LD_OPERANDS                                                                  \
  [cf_ld_op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_LD)), [cf_ld_f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_LD)), \
  [cf_ld_f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_LD) | CF_INSN_VM_IN_FUNCT7)
#define CF_ASM_SPM_LD_MASKED_OPERANDS                                                           \
  [cf_ldm_op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_LD)), [cf_ldm_f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_LD)), \
  [cf_ldm_f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_LD))
#define CF_ASM_SPM_ST_OPERANDS                                                                  \
  [cf_st_op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_ST)), [cf_st_f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_ST)), \
  [cf_st_f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_ST) | CF_INSN_VM_IN_FUNCT7)
#define CF_ASM_SPM_ST_MASKED_OPERANDS                                                           \
  [cf_stm_op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_ST)), [cf_stm_f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_ST)), \
  [cf_stm_f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_ST))

/* vreg: literal vector register number (e.g. 24); rs1: asm operand or register name string. */
#define CF_ASM_SPM_LD(vreg, rs1) ".insn r %[cf_ld_op], %[cf_ld_f3], %[cf_ld_f7], x" #vreg ", " rs1 ", x0\n\t"
#define CF_ASM_SPM_LD_MASKED(vreg, rs1) ".insn r %[cf_ldm_op], %[cf_ldm_f3], %[cf_ldm_f7], x" #vreg ", " rs1 ", x0\n\t"
#define CF_ASM_SPM_ST(vreg, rs1) ".insn r %[cf_st_op], %[cf_st_f3], %[cf_st_f7], x" #vreg ", " rs1 ", x0\n\t"
#define CF_ASM_SPM_ST_MASKED(vreg, rs1) ".insn r %[cf_stm_op], %[cf_stm_f3], %[cf_stm_f7], x" #vreg ", " rs1 ", x0\n\t"

/* The 64 B line a bridge reads or writes, for "m" aliasing annotations. */
typedef struct { unsigned char b[CF_BRIDGE_BYTES]; } cf_line_t;

/* ---- generic barriers ---------------------------------------------------------------------- */
CF_INLINE void cf_compiler_barrier(void) { __asm__ volatile("" ::: "memory"); }

/* Full RVWMO fence: also waits for retained post-retirement bridge records (ISA-10, HW-010). */
CF_INLINE void cf_fence_rw(void) {
#if CF_TARGET_RVV
  __asm__ volatile("fence rw, rw" ::: "memory");
#else
  cf_emu_fence();
#endif
}

CF_INLINE unsigned long cf_read_vlenb(void) {
#if CF_TARGET_RVV
  unsigned long v;
  __asm__ volatile("csrr %0, vlenb" : "=r"(v));
  return v;
#else
  return cf_emu_vlenb();
#endif
}

#if CF_VARIANT_CF
/* ======================= user-level CacheFlex operations (privilege U) ======================= */

/* spm_cp: coherent, non-allocating 64 B read of regular VA reg_va into SPM slot spm_off. */
CF_INLINE void cf_spm_cp(const void *reg_va, uint64_t spm_off) {
#if CF_TARGET_RVV
  __asm__ volatile(".insn r %[op], %[f3], %[f7], x0, %[va], %[off]"
                   :
                   : [op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_CP)), [f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_CP)),
                     [f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_CP)), [va] "r"(reg_va), [off] "r"(spm_off),
                     "m"(*(const cf_line_t *)reg_va)
                   : "memory");
#else
  cf_emu_spm_cp(reg_va, spm_off);
#endif
}

/* spm_wb: 64 B SPM slot spm_off -> coherent full-line write of regular VA reg_va. */
CF_INLINE void cf_spm_wb(uint64_t spm_off, void *reg_va) {
#if CF_TARGET_RVV
  __asm__ volatile(".insn r %[op], %[f3], %[f7], x0, %[off], %[va]"
                   : "=m"(*(cf_line_t *)reg_va)
                   : [op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_WB)), [f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_WB)),
                     [f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_WB)), [off] "r"(spm_off), [va] "r"(reg_va)
                   : "memory");
#else
  cf_emu_spm_wb(spm_off, reg_va);
#endif
}

/* spm_ld of active_bytes bytes (SEW = 8, vl = active_bytes <= vlenb) into dst via v8. */
CF_INLINE void cf_spm_ld_bytes(void *dst, uint64_t spm_off, size_t active_bytes) {
#if CF_TARGET_RVV
  __asm__ volatile("vsetvli zero, %[n], e8, m1, tu, mu\n\t"
                   CF_ASM_SPM_LD(8, "%[off]")
                   "vse8.v v8, (%[dst])"
                   :
                   : [n] "r"(active_bytes), [off] "r"(spm_off), [dst] "r"(dst), CF_ASM_SPM_LD_OPERANDS
                   : "v8", "vl", "vtype", "memory");
#else
  cf_emu_spm_ld(dst, spm_off, active_bytes);
#endif
}

/* spm_st of active_bytes bytes from src (SEW = 8, byte enables = active elements only). */
CF_INLINE void cf_spm_st_bytes(uint64_t spm_off, const void *src, size_t active_bytes) {
#if CF_TARGET_RVV
  __asm__ volatile("vsetvli zero, %[n], e8, m1, tu, mu\n\t"
                   "vle8.v v8, (%[src])\n\t"
                   CF_ASM_SPM_ST(8, "%[off]")
                   :
                   : [n] "r"(active_bytes), [off] "r"(spm_off), [src] "r"(src), CF_ASM_SPM_ST_OPERANDS
                   : "v8", "vl", "vtype", "memory");
#else
  cf_emu_spm_st(spm_off, src, active_bytes);
#endif
}

/* Masked byte-range forms: only elements i in [lo, hi) of the vlenb span at the vlenb-aligned
 * spm_off are active (v0.t).  mem_base addresses element 0 of the span on the regular side; only
 * active elements are read/written there, so mem_base itself may point before the buffer.
 * Requires lo < hi <= vlenb.  The upper bound is compared inclusively because the scalar operand is
 * truncated to SEW = 8: at VLEN 2048, hi = vlenb = 256 would become 0 and select no element. */
CF_INLINE void cf_spm_st_range_masked(uint64_t spm_off, uintptr_t mem_base, size_t lo, size_t hi) {
#if CF_TARGET_RVV
  __asm__ volatile("vsetvli t0, zero, e8, m1, tu, mu\n\t"
                   "vid.v v1\n\t"
                   "vmsltu.vx v2, v1, %[lo]\n\t"
                   "vmsleu.vx v3, v1, %[last]\n\t"
                   "vmandn.mm v0, v3, v2\n\t"
                   "vle8.v v8, (%[src]), v0.t\n\t"
                   CF_ASM_SPM_ST_MASKED(8, "%[off]")
                   :
                   : [lo] "r"(lo), [last] "r"(hi - 1u), [src] "r"(mem_base), [off] "r"(spm_off),
                     CF_ASM_SPM_ST_MASKED_OPERANDS
                   : "t0", "v0", "v1", "v2", "v3", "v8", "vl", "vtype", "memory");
#else
  cf_emu_spm_st_range(spm_off, mem_base, lo, hi);
#endif
}

CF_INLINE void cf_spm_ld_range_masked(uintptr_t mem_base, uint64_t spm_off, size_t lo, size_t hi) {
#if CF_TARGET_RVV
  __asm__ volatile("vsetvli t0, zero, e8, m1, tu, mu\n\t"
                   "vid.v v1\n\t"
                   "vmsltu.vx v2, v1, %[lo]\n\t"
                   "vmsleu.vx v3, v1, %[last]\n\t"
                   "vmandn.mm v0, v3, v2\n\t"
                   CF_ASM_SPM_LD_MASKED(8, "%[off]")
                   "vse8.v v8, (%[dst]), v0.t"
                   :
                   : [lo] "r"(lo), [last] "r"(hi - 1u), [dst] "r"(mem_base), [off] "r"(spm_off),
                     CF_ASM_SPM_LD_MASKED_OPERANDS
                   : "t0", "v0", "v1", "v2", "v3", "v8", "vl", "vtype", "memory");
#else
  cf_emu_spm_ld_range(mem_base, spm_off, lo, hi);
#endif
}

#endif /* CF_VARIANT_CF */

/* ===================== privileged management ops and CSRs (S/M only) ======================== */
#if defined(CF_PRIVILEGED)
#if !CF_VARIANT_CF
#error "CF_PRIVILEGED management ops are only available in CacheFlex (CF_VARIANT_CF=1) builds"
#endif

/* x[rs1] way operand (spm_allocate / spm_deallocate) */
#define CF_WAY_OPERAND(ways, preserve) \
  ((((uint64_t)(ways)) & CF_WAY_OPERAND_WAYS_MASK) | (((uint64_t)((preserve) ? 1u : 0u)) << CF_WAY_OPERAND_PRESERVE_SHIFT))
/* Callers validate operands before issue so legal code never relies on a trap. */
CF_INLINE int cf_way_operand_legal(uint64_t rs1, int dealloc) {
  uint64_t reserved = dealloc ? CF_WAY_OPERAND_RESERVED_MASK
                              : (CF_WAY_OPERAND_RESERVED_MASK | CF_WAY_OPERAND_PRESERVE_MASK);
  return (rs1 & reserved) == 0 && (rs1 & CF_WAY_OPERAND_WAYS_MASK) != 0;
}

CF_INLINE void cf_spm_config(uint64_t selector, uint64_t data) {
#if CF_TARGET_RVV
  __asm__ volatile(".insn r %[op], %[f3], %[f7], x0, %[sel], %[val]"
                   :
                   : [op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_CONFIG)),
                     [f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_CONFIG)),
                     [f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_CONFIG)), [sel] "r"(selector), [val] "r"(data)
                   : "memory");
#else
  cf_emu_spm_config(selector, data);
#endif
}

CF_INLINE uint64_t cf_spm_allocate(uint64_t way_operand) {
  uint64_t rd;
#if CF_TARGET_RVV
  __asm__ volatile(".insn r %[op], %[f3], %[f7], %[rd], %[rs1], x0"
                   : [rd] "=r"(rd)
                   : [op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_ALLOCATE)),
                     [f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_ALLOCATE)),
                     [f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_ALLOCATE)), [rs1] "r"(way_operand)
                   : "memory");
#else
  rd = cf_emu_spm_allocate(way_operand);
#endif
  return rd;
}

CF_INLINE uint64_t cf_spm_deallocate(uint64_t way_operand) {
  uint64_t rd;
#if CF_TARGET_RVV
  __asm__ volatile(".insn r %[op], %[f3], %[f7], %[rd], %[rs1], x0"
                   : [rd] "=r"(rd)
                   : [op] "i"(CF_INSN_OPCODE_OF(CF_MATCH_SPM_DEALLOCATE)),
                     [f3] "i"(CF_INSN_FUNCT3_OF(CF_MATCH_SPM_DEALLOCATE)),
                     [f7] "i"(CF_INSN_FUNCT7_OF(CF_MATCH_SPM_DEALLOCATE)), [rs1] "r"(way_operand)
                   : "memory");
#else
  rd = cf_emu_spm_deallocate(way_operand);
#endif
  return rd;
}

/* CSR accessors: the CSR number is an "i" operand taken from CF_CSR_*; every access is volatile
 * with a memory clobber because spm_ctl/spm_status reflect live engine state (ISA-CSR-01). */
#if CF_TARGET_RVV
#define CF__CSR_READ(csr)                                                     \
  __extension__({                                                             \
    uint64_t cf__v;                                                           \
    __asm__ volatile("csrr %0, %1" : "=r"(cf__v) : "i"(csr) : "memory");      \
    cf__v;                                                                    \
  })
#define CF__CSR_SWAP(csr, val)                                                \
  __extension__({                                                             \
    uint64_t cf__o;                                                           \
    __asm__ volatile("csrrw %0, %1, %2" : "=r"(cf__o) : "i"(csr), "r"((uint64_t)(val)) : "memory"); \
    cf__o;                                                                    \
  })
#define CF__CSR_SET(csr, mask)                                                \
  __extension__({                                                             \
    uint64_t cf__o;                                                           \
    __asm__ volatile("csrrs %0, %1, %2" : "=r"(cf__o) : "i"(csr), "r"((uint64_t)(mask)) : "memory"); \
    cf__o;                                                                    \
  })
#define CF__CSR_CLEAR(csr, mask)                                              \
  __extension__({                                                             \
    uint64_t cf__o;                                                           \
    __asm__ volatile("csrrc %0, %1, %2" : "=r"(cf__o) : "i"(csr), "r"((uint64_t)(mask)) : "memory"); \
    cf__o;                                                                    \
  })
#else
#define CF__CSR_READ(csr) cf_emu_csr_read(csr)
#define CF__CSR_SWAP(csr, val) cf_emu_csr_rw(csr, (uint64_t)(val))
#define CF__CSR_SET(csr, mask) cf_emu_csr_rs(csr, (uint64_t)(mask))
#define CF__CSR_CLEAR(csr, mask) cf_emu_csr_rc(csr, (uint64_t)(mask))
#endif

CF_INLINE uint64_t cf_csr_read_spm_ctl(void) { return CF__CSR_READ(CF_CSR_SPM_CTL); }
CF_INLINE uint64_t cf_csr_read_spm_base(void) { return CF__CSR_READ(CF_CSR_SPM_BASE); }
CF_INLINE uint64_t cf_csr_read_spm_bound(void) { return CF__CSR_READ(CF_CSR_SPM_BOUND); }
CF_INLINE uint64_t cf_csr_read_spm_backing(void) { return CF__CSR_READ(CF_CSR_SPM_BACKING_PTR); }
/* spm_status is read-only: no write accessor exists (writes trap illegal_instruction). */
CF_INLINE uint64_t cf_csr_read_spm_status(void) { return CF__CSR_READ(CF_CSR_SPM_STATUS); }

/* csrrw: RW fields <- val, FAULTS <- FAULTS & ~val[39:32] (W1C). Returns the old value. */
CF_INLINE uint64_t cf_csr_swap_spm_ctl(uint64_t val) { return CF__CSR_SWAP(CF_CSR_SPM_CTL, val); }
CF_INLINE uint64_t cf_csr_set_spm_ctl(uint64_t mask) { return CF__CSR_SET(CF_CSR_SPM_CTL, mask); }
CF_INLINE uint64_t cf_csr_clear_spm_ctl(uint64_t mask) { return CF__CSR_CLEAR(CF_CSR_SPM_CTL, mask); }
CF_INLINE uint64_t cf_csr_swap_spm_base(uint64_t v) { return CF__CSR_SWAP(CF_CSR_SPM_BASE, v); }
CF_INLINE uint64_t cf_csr_swap_spm_bound(uint64_t v) { return CF__CSR_SWAP(CF_CSR_SPM_BOUND, v); }
CF_INLINE uint64_t cf_csr_swap_spm_backing(uint64_t v) { return CF__CSR_SWAP(CF_CSR_SPM_BACKING_PTR, v); }

/* Field helpers (all masks/shifts from cacheflex_isa.h). */
CF_INLINE uint64_t cf_spm_ctl_compose(unsigned enable, unsigned preserve_default, unsigned owner_id) {
  return (((uint64_t)(enable & 1u)) << CF_SPM_CTL_ENABLE_SHIFT) |
         (((uint64_t)(preserve_default & 1u)) << CF_SPM_CTL_PRESERVE_DEFAULT_SHIFT) |
         ((((uint64_t)owner_id) << CF_SPM_CTL_OWNER_ID_SHIFT) & CF_SPM_CTL_OWNER_ID_MASK);
  /* FAULTS[39:32] = 0: a csrrw of this value preserves (never forges) hardware fault bits. */
}
#define CF_SPM_CTL_FIELD(v, F) ((unsigned)(((v) & CF_SPM_CTL_##F##_MASK) >> CF_SPM_CTL_##F##_SHIFT))
#define CF_SPM_STATUS_FIELD(v, F) ((unsigned)(((v) & CF_SPM_STATUS_##F##_MASK) >> CF_SPM_STATUS_##F##_SHIFT))

#endif /* CF_PRIVILEGED */

#endif /* CACHEFLEX_INTRINSICS_H */
