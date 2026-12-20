// Phase-2 CacheFlex bare-metal test runtime (on top of the Phase-1 p1_rt).
//
// Every CacheFlex instruction and every CSR instruction a test issues through these wrappers is executed with
// fixed operand registers (rs1 = a0/x10, rs2 = a1/x11, rd = a2/x12) and logged into the result buffer as an
// oracle-replay record: instruction word, privilege, integer operands, rd before/after, vtype/vl/vstart, v0 and
// the vector register before/after, bridge source/destination lines and the trap (cause, tval, epc, target
// privilege, vstart at trap).  experiments/phase2_cf_rtl/scripts/cfcheck.py replays the records on the
// independent architectural model (tests/oracle/cforacle/archmodel.py) and compares every observable.
// All encodings come from the generated contracts/generated/cacheflex_isa.h (no hand-written constants).
#ifndef CF_RT_H
#define CF_RT_H

#include "p1_rt.h"
#include "cacheflex_isa.h"

#define CF_X_RS1 10
#define CF_X_RS2 11
#define CF_X_RD 12

enum { CF_PRIV_U = 0, CF_PRIV_S = 1, CF_PRIV_M = 3 };

// ---- record ids (result buffer) ---------------------------------------------------------------------------
enum {
  CF_REC_OP = 1,       // one executed instruction (see cf_op_rec_t)
  CF_REC_POKE = 2,     // memory written by the test that the model must know (meta[0] = PA)
  CF_REC_OBS = 3,      // observed memory (meta[0] = PA), compared with the model's coherent view
  CF_REC_PMP = 4,      // PMP layout the test programmed (data: n x {base, length, perms})
  CF_REC_BUSFAULT = 5, // bus fault the harness injects (meta: PA, kind, ops, count)
  CF_REC_CASE = 6,     // start of a named case (data: NUL-terminated name)
  CF_REC_NOTE = 7,     // free-form observation (meta[0..6]) for the case verdict
  CF_REC_SFENCE = 8,   // sfence.vma (full flush) executed
  CF_REC_SYNC = 9,     // model back door: meta[0] = what (1 = satp/medeleg/mstatus snapshot)
};

// OP record kinds (meta[0] bits 47:40)
enum { CF_K_SCALAR = 0, CF_K_VEC = 1, CF_K_CP = 2, CF_K_WB = 3 };

// ---- privilege / traps ------------------------------------------------------------------------------------
extern volatile int cf_priv;
void cf_run_in(uint64_t priv, void (*fn)(void));
void cf_rt_init(uint64_t test_id);   // mtvec/stvec, PMP (all memory RWX for S/U), result buffer

typedef struct {
  uint64_t count;
  uint64_t cause, tval, epc, vstart, to, insn;   // insn: 32-bit word at epc (precise-epc check)
} cf_trap_t;
extern volatile cf_trap_t cf_trap;
extern volatile int cf_trap_fatal;    // 1: any trap other than the CF ecall is fatal
extern volatile uint64_t cf_trap_resume;   // != 0: the next synchronous trap resumes here (squash tests)
// Optional M-mode ecall service (f = trap frame: f[10..17] = a0..a7, f[32] = mepc); returns 1 if it served the
// call (the handler then resumes after the ecall), 0 to treat the ecall as an ordinary trap.
extern int (*cf_mcall_hook)(uint64_t *f);
// Machine timer interrupts (CLINT): when cf_irq_period != 0 every MTI is counted and re-armed
// mtimecmp = mtime + (cf_irq_period >> (cf_rand() & 3)) ; the interrupted instruction is re-executed.
extern volatile uint64_t cf_irq_period, cf_irq_count;
void cf_irq_start(uint64_t period);
void cf_irq_stop(void);
#define CF_CLINT_MTIMECMP 0x2004000ull
#define CF_CLINT_MTIME 0x200BFF8ull
#define CF_L2_FLUSH64 0x2010200ull   // InclusiveCache control: Flush64 (write PA -> flush that line)
static inline void cf_l2_flush_line(uint64_t pa) {
  __asm__ volatile("fence rw, rw" ::: "memory");
  *(volatile uint64_t *)(uintptr_t)CF_L2_FLUSH64 = pa;
  __asm__ volatile("fence rw, rw" ::: "memory");
}

// ---- logging ------------------------------------------------------------------------------------------------
extern int cf_log_on;
void cf_case(const char *name);
#define cf_end() cf_case("(end)")      // closes the last case (call before p1_finish)
void cf_poke_rec(uint64_t pa, const void *data, uint32_t n);
void cf_obs(uint64_t pa, uint32_t n);             // M-mode physical read + OBS record
void cf_note(uint64_t a, uint64_t b, uint64_t c, uint64_t d);
void cf_pmp_rec(const uint64_t *entries, int n);  // n x {base, length, perms bitmask r=1 w=2 x=4}
void cf_busfault_rec(uint64_t pa, int corrupt, int ops, int64_t count);
void cf_sync_rec(void);

// ---- vector helpers -----------------------------------------------------------------------------------------
static inline uint64_t cf_vlenb(void) { return p1_csrr(vlenb); }
static inline uint64_t cf_vsetvl(uint64_t avl, uint64_t vtype) {
  uint64_t vl;
  __asm__ volatile("vsetvl %0, %1, %2" : "=r"(vl) : "r"(avl), "r"(vtype) : "memory");
  return vl;
}
#define CF_VTYPE(sew_log, lmul) (((uint64_t)(sew_log) << 3) | (uint64_t)(lmul))  // vsew code, vlmul code
#define CF_E8 0
#define CF_E16 1
#define CF_E32 2
#define CF_E64 3
#define CF_M1 0
#define CF_MF2 7
#define CF_MF4 6
#define CF_MF8 5
#define CF_M2 1

// whole-register moves between memory and v<N> (independent of vtype/vl; vstart must be 0)
#define CF_VSAVE(N, p) __asm__ volatile("vs1r.v v" #N ", (%0)" ::"r"(p) : "memory")
#define CF_VLOAD(N, p) __asm__ volatile("vl1re8.v v" #N ", (%0)" ::"r"(p) : "memory")

// ---- record of one executed instruction --------------------------------------------------------------------
typedef struct {
  uint32_t word;
  int kind, vreg;
  uint64_t a0, a1, a2_before, a2_after;
  uint64_t vtype, vl, vstart_before, vstart_after;
  uint64_t trap_count_before;
  const uint8_t *v0, *vbefore, *vafter;   // vlenb bytes each (vector ops)
  const uint8_t *line;                     // 64 B bridge source (cp, before) / destination (wb, after)
  int line_valid;
} cf_op_t;
void cf_log_op(const cf_op_t *op);

extern uint8_t cf_vbuf[3][256] __attribute__((aligned(64)));

// ---- scalar CacheFlex ops (rs1 = a0, rs2 = a1, rd = a2); rd sentinel = CF_RD_SENTINEL ----------------------
#define CF_RD_SENTINEL 0x5A5AC0DEC0DE5A5AULL

#define CF_SCALAR_OP(WORD, A0, A1, RES)                                                    \
  do {                                                                                     \
    cf_op_t _o = {0};                                                                      \
    _o.word = (WORD);                                                                      \
    _o.kind = CF_K_SCALAR;                                                                 \
    _o.a0 = (A0);                                                                          \
    _o.a1 = (A1);                                                                          \
    _o.a2_before = CF_RD_SENTINEL;                                                         \
    _o.trap_count_before = cf_trap.count;                                                  \
    register uint64_t _a0 __asm__("a0") = _o.a0;                                           \
    register uint64_t _a1 __asm__("a1") = _o.a1;                                           \
    register uint64_t _a2 __asm__("a2") = _o.a2_before;                                    \
    __asm__ volatile(".word %3" : "+r"(_a0), "+r"(_a1), "+r"(_a2) : "i"(WORD) : "memory"); \
    _o.a2_after = _a2;                                                                     \
    cf_log_op(&_o);                                                                        \
    (RES) = _a2;                                                                           \
  } while (0)

static inline uint64_t cf_spm_config(uint64_t sel, uint64_t val) {
  uint64_t r;
  CF_SCALAR_OP(CF_ENCODE_SPM_CONFIG(CF_X_RS1, CF_X_RS2), sel, val, r);
  return r;
}
static inline uint64_t cf_spm_allocate(uint64_t ways) {
  uint64_t r;
  CF_SCALAR_OP(CF_ENCODE_SPM_ALLOCATE(CF_X_RD, CF_X_RS1), ways, 0, r);
  return r;
}
static inline uint64_t cf_spm_deallocate(uint64_t ways) {
  uint64_t r;
  CF_SCALAR_OP(CF_ENCODE_SPM_DEALLOCATE(CF_X_RD, CF_X_RS1), ways, 0, r);
  return r;
}
// Raw word with the same operand registers (strict-decode / reserved-field probes)
#define cf_raw(WORD, A0, A1) ({ uint64_t _r; CF_SCALAR_OP((WORD), (A0), (A1), _r); _r; })

// ---- bridges ------------------------------------------------------------------------------------------------
// spm_cp: va = x[rs1], off = x[rs2]; spm_wb: off = x[rs1], va = x[rs2].
// snap: 1 = the 64 B line at va is readable at the current privilege (recorded for the model).
void cf_spm_cp(uint64_t va, uint64_t off, int snap);
void cf_spm_wb(uint64_t off, uint64_t va, int snap);

// ---- CSR instructions on the CacheFlex CSRs (and others) with logging ---------------------------------------
#define CF_CSR_INSN(F3, CSR, RS1, RD) \
  ((uint32_t)(0x73u | ((uint32_t)(RD) << 7) | ((uint32_t)(F3) << 12) | ((uint32_t)(RS1) << 15) | ((uint32_t)(CSR) << 20)))
#define CF_CSRRW 1
#define CF_CSRRS 2
#define CF_CSRRC 3
#define CF_CSRRWI 5
#define CF_CSRRSI 6
#define CF_CSRRCI 7
// register forms use rs1 = a0; immediate forms put the uimm in the rs1 field; rd = a2
#define cf_csr(F3, CSR, V) cf_raw(CF_CSR_INSN((F3), (CSR), ((F3) >= 5 ? (V) : CF_X_RS1), CF_X_RD), ((F3) >= 5 ? 0 : (V)), 0)
#define cf_csr_x0(F3, CSR) cf_raw(CF_CSR_INSN((F3), (CSR), 0, CF_X_RD), 0, 0)   // csrrs/csrrc rd, csr, x0

// ---- vector SPM ops ------------------------------------------------------------------------------------------
// cf_vop_<ld|st>_v<N>[_m](off, vstart): v<N> is the destination (ld) / source (st); _m = masked by v0.
void cf_vop_prepare(int vreg_snap_done);
#define CF_DEF_VOP(NAME, ENC, N, VM)                                                                    \
  static inline void NAME(uint64_t off, uint64_t vstart) {                                              \
    cf_op_t _o = {0};                                                                                   \
    _o.word = ENC(N, CF_X_RS1, VM);                                                                     \
    _o.kind = CF_K_VEC;                                                                                 \
    _o.vreg = N;                                                                                        \
    _o.a0 = off;                                                                                        \
    _o.a2_before = CF_RD_SENTINEL;                                                                      \
    _o.a2_after = CF_RD_SENTINEL;                                                                       \
    _o.vtype = p1_csrr(vtype);                                                                          \
    _o.vl = p1_csrr(vl);                                                                                \
    CF_VSAVE(0, cf_vbuf[0]);                                                                            \
    CF_VSAVE(N, cf_vbuf[1]);                                                                            \
    _o.vstart_before = vstart;                                                                          \
    _o.trap_count_before = cf_trap.count;                                                               \
    register uint64_t _a0 __asm__("a0") = off;                                                          \
    __asm__ volatile("csrw vstart, %1\n\t.word %2" : "+r"(_a0) : "r"(vstart), "i"(ENC(N, CF_X_RS1, VM)) \
                     : "memory");                                                                       \
    _o.vstart_after = p1_csrr(vstart);                                                                  \
    CF_VSAVE(N, cf_vbuf[2]);                                                                            \
    _o.v0 = cf_vbuf[0];                                                                                 \
    _o.vbefore = cf_vbuf[1];                                                                            \
    _o.vafter = cf_vbuf[2];                                                                             \
    cf_log_op(&_o);                                                                                     \
  }
CF_DEF_VOP(cf_ld_v8, CF_ENCODE_SPM_LD, 8, 1)
CF_DEF_VOP(cf_ld_v8_m, CF_ENCODE_SPM_LD, 8, 0)
CF_DEF_VOP(cf_ld_v16, CF_ENCODE_SPM_LD, 16, 1)
CF_DEF_VOP(cf_ld_v16_m, CF_ENCODE_SPM_LD, 16, 0)
CF_DEF_VOP(cf_ld_v24, CF_ENCODE_SPM_LD, 24, 1)
CF_DEF_VOP(cf_st_v8, CF_ENCODE_SPM_ST, 8, 1)
CF_DEF_VOP(cf_st_v8_m, CF_ENCODE_SPM_ST, 8, 0)
CF_DEF_VOP(cf_st_v16, CF_ENCODE_SPM_ST, 16, 1)
CF_DEF_VOP(cf_st_v16_m, CF_ENCODE_SPM_ST, 16, 0)
CF_DEF_VOP(cf_st_v24, CF_ENCODE_SPM_ST, 24, 1)
// masked spm_ld with vd = v0 (strictly illegal) and spm_st with vs3 = v0 (legal: v0 is data and mask)
CF_DEF_VOP(cf_ld_v0_m, CF_ENCODE_SPM_LD, 0, 0)
CF_DEF_VOP(cf_st_v0_m, CF_ENCODE_SPM_ST, 0, 0)

// ---- misc ------------------------------------------------------------------------------------------------------
uint64_t cf_rand(void);                // splitmix64 stream (seed via cf_srand)
void cf_srand(uint64_t seed);
void cf_fill(void *p, uint32_t n, uint64_t salt);
static inline void cf_fence(void) { __asm__ volatile("fence rw, rw" ::: "memory"); }
void cf_sfence_all(void);              // sfence.vma x0, x0 (+ record)
static inline uint64_t cf_spm_ctl(void) { return p1_csrr(0x5C0); }

// SPM geometry from the generated contract header
#define CF_WAY_BYTES ((uint64_t)CF_SPM_WAY_BYTES)
#define CF_LINE ((uint64_t)CF_SPM_LINE_BYTES)
#define CF_TVAL(sub, op, opnd) CF_SPM_FAULT_TVAL((sub), (op), (opnd))
#define CF_CTL_FAULT(sub) (1ull << (CF_SPM_CTL_FAULTS_SHIFT + (sub) - 1))

#endif
