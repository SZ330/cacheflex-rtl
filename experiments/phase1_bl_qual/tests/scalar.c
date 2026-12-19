// Phase-1 BL qualification: scalar smoke (TT-02).
// Integer ALU / M-extension / memory / AMO / FP64 results are dumped and
// recomputed by the oracle; CSR and trap behaviour is recorded per probe.
#include "p1_rt.h"

extern const uint8_t scalar_pool[];
#define N 64
#define P_INT 0
#define P_FP (P_INT + N * 8)
#define P_MEM (P_FP + N * 8)

#define OP2(op, dst, a, b) __asm__ volatile(op " %0, %1, %2" : "=r"(dst) : "r"(a), "r"(b))

static void alu(void) {
  const uint64_t *v = (const uint64_t *)(scalar_pool + P_INT);
  p1_rec_t *r = p1_out_rec(1, N * 28 * 8);
  uint64_t *o = (uint64_t *)p1_rec_data(r);
  for (int i = 0; i < N; i++) {
    uint64_t a = v[i], b = v[(i * 7 + 3) % N], x;
    uint64_t *q = o + i * 28;
    OP2("add", x, a, b); q[0] = x;     OP2("sub", x, a, b); q[1] = x;
    OP2("sll", x, a, b); q[2] = x;     OP2("srl", x, a, b); q[3] = x;
    OP2("sra", x, a, b); q[4] = x;     OP2("slt", x, a, b); q[5] = x;
    OP2("sltu", x, a, b); q[6] = x;    OP2("xor", x, a, b); q[7] = x;
    OP2("or", x, a, b); q[8] = x;      OP2("and", x, a, b); q[9] = x;
    OP2("mul", x, a, b); q[10] = x;    OP2("mulh", x, a, b); q[11] = x;
    OP2("mulhu", x, a, b); q[12] = x;  OP2("mulhsu", x, a, b); q[13] = x;
    OP2("div", x, a, b); q[14] = x;    OP2("divu", x, a, b); q[15] = x;
    OP2("rem", x, a, b); q[16] = x;    OP2("remu", x, a, b); q[17] = x;
    OP2("addw", x, a, b); q[18] = x;   OP2("subw", x, a, b); q[19] = x;
    OP2("sllw", x, a, b); q[20] = x;   OP2("srlw", x, a, b); q[21] = x;
    OP2("sraw", x, a, b); q[22] = x;   OP2("mulw", x, a, b); q[23] = x;
    OP2("divw", x, a, b); q[24] = x;   OP2("divuw", x, a, b); q[25] = x;
    OP2("remw", x, a, b); q[26] = x;   OP2("remuw", x, a, b); q[27] = x;
  }
}

#define FOP2(op, dst, a, b) \
  __asm__ volatile("fmv.d.x ft0, %1\n\tfmv.d.x ft1, %2\n\t" op " ft2, ft0, ft1\n\tfmv.x.d %0, ft2" \
                   : "=r"(dst) : "r"(a), "r"(b) : "ft0", "ft1", "ft2")
#define FCMP(op, dst, a, b) \
  __asm__ volatile("fmv.d.x ft0, %1\n\tfmv.d.x ft1, %2\n\t" op " %0, ft0, ft1" \
                   : "=r"(dst) : "r"(a), "r"(b) : "ft0", "ft1")

static void fp64(void) {
  const uint64_t *v = (const uint64_t *)(scalar_pool + P_FP);
  p1_rec_t *r = p1_out_rec(2, N * 12 * 8);
  uint64_t *o = (uint64_t *)p1_rec_data(r);
  p1_csrw(fcsr, 0);
  for (int i = 0; i < N; i++) {
    uint64_t a = v[i], b = v[(i * 5 + 1) % N], c = v[(i * 11 + 7) % N], x;
    uint64_t *q = o + i * 12;
    FOP2("fadd.d", x, a, b); q[0] = x;
    FOP2("fsub.d", x, a, b); q[1] = x;
    FOP2("fmul.d", x, a, b); q[2] = x;
    FOP2("fdiv.d", x, a, b); q[3] = x;
    __asm__ volatile("fmv.d.x ft0, %1\n\tfsqrt.d ft2, ft0\n\tfmv.x.d %0, ft2" : "=r"(x) : "r"(a) : "ft0", "ft2");
    q[4] = x;
    __asm__ volatile("fmv.d.x ft0, %1\n\tfmv.d.x ft1, %2\n\tfmv.d.x ft3, %3\n\t"
                     "fmadd.d ft2, ft0, ft1, ft3\n\tfmv.x.d %0, ft2"
                     : "=r"(x) : "r"(a), "r"(b), "r"(c) : "ft0", "ft1", "ft2", "ft3");
    q[5] = x;
    FOP2("fmin.d", x, a, b); q[6] = x;
    FOP2("fmax.d", x, a, b); q[7] = x;
    FCMP("feq.d", x, a, b); q[8] = x;
    FCMP("flt.d", x, a, b); q[9] = x;
    FCMP("fle.d", x, a, b); q[10] = x;
    FOP2("fsgnjn.d", x, a, b); q[11] = x;
  }
  r->meta[0] = p1_csrr(fflags);
}

static uint64_t scratch[8] __attribute__((aligned(64)));

static void mem(void) {
  const uint8_t *m = scalar_pool + P_MEM;
  p1_rec_t *r = p1_out_rec(3, 40 * 8);
  uint64_t *o = (uint64_t *)p1_rec_data(r);
  int k = 0;
  for (int i = 0; i < 8; i++) o[k++] = (uint64_t)(int64_t)((const volatile int8_t *)m)[i];
  for (int i = 0; i < 8; i++) o[k++] = ((const volatile uint8_t *)m)[i];
  for (int i = 0; i < 4; i++) o[k++] = (uint64_t)(int64_t)((const volatile int16_t *)m)[i];
  for (int i = 0; i < 4; i++) o[k++] = ((const volatile uint16_t *)m)[i];
  for (int i = 0; i < 2; i++) o[k++] = (uint64_t)(int64_t)((const volatile int32_t *)m)[i];
  for (int i = 0; i < 2; i++) o[k++] = ((const volatile uint32_t *)m)[i];
  o[k++] = ((const volatile uint64_t *)m)[0];
  // stores of every width, read back as doublewords                     (29)
  volatile uint64_t *s = scratch;
  for (int i = 0; i < 8; i++) s[i] = 0;
  ((volatile uint8_t *)s)[3] = 0x11;
  ((volatile uint16_t *)s)[3] = 0x2233;
  ((volatile uint32_t *)s)[3] = 0x44556677u;
  s[2] = 0x8899aabbccddeeffull;
  for (int i = 0; i < 3; i++) o[k++] = s[i];  // (32)
  // AMOs and LR/SC
  uint64_t old, sc_fail;
  __asm__ volatile("amoadd.d %0, %2, (%1)" : "=r"(old) : "r"(&s[4]), "r"(5ull) : "memory");
  s[5] = 7;
  uint64_t oldw;
  __asm__ volatile("amoswap.w %0, %2, (%1)" : "=r"(oldw) : "r"(&s[5]), "r"(0xdeadbeefull) : "memory");
  __asm__ volatile("1: lr.d t0, (%1)\n\taddi t0, t0, 9\n\tsc.d %0, t0, (%1)\n\tbnez %0, 1b"
                   : "=&r"(sc_fail) : "r"(&s[6]) : "t0", "memory");
  o[k++] = old;    // 0
  o[k++] = s[4];   // 5
  o[k++] = oldw;   // 7
  o[k++] = s[5];   // 0x00000000deadbeef
  o[k++] = s[6];   // 9
  o[k++] = sc_fail;
  r->meta[0] = k;
}

// ---- traps & CSRs ------------------------------------------------------------
#define TRAP_PROBE(id, insn_asm, ...)                                              \
  do {                                                                             \
    uint64_t pc, c0 = p1_trap.count;                                               \
    p1_trap_mode = P1_TRAP_SKIP;                                                   \
    __asm__ volatile("la %0, 1f\n\t" "1:\n\t" insn_asm : "=&r"(pc) : __VA_ARGS__ : "t2", "ft0", "memory"); \
    p1_rec_t *r = p1_out_rec(id, 0);                                               \
    r->meta[0] = p1_trap.count - c0;                                               \
    r->meta[1] = p1_trap.mcause;                                                   \
    r->meta[2] = p1_trap.mepc;                                                     \
    r->meta[3] = pc;                                                               \
    r->meta[4] = p1_trap.mtval;                                                    \
    r->meta[5] = p1_trap.insn;                                                     \
  } while (0)

static volatile uint64_t mis_buf[4] __attribute__((aligned(64))) = {0x0807060504030201ull,
                                                                     0x100f0e0d0c0b0a09ull};

static void traps_csrs(void) {
  p1_rec_t *r = p1_out_rec(10, 0);
  r->meta[0] = p1_csrr(misa);
  r->meta[1] = p1_csrr(mhartid);
  r->meta[2] = p1_csrr(mstatus);
  uint64_t c0 = p1_rdcycle(), i0 = p1_rdinstret();
  for (volatile int i = 0; i < 10; i++) {
  }
  r->meta[3] = p1_rdcycle() - c0;
  r->meta[4] = p1_rdinstret() - i0;
  r->meta[5] = p1_csrr(marchid);
  r->meta[6] = p1_csrr(mimpid);
  TRAP_PROBE(11, ".option push\n\t.option norvc\n\tecall\n\t.option pop", "r"(0));
  TRAP_PROBE(12, ".option push\n\t.option norvc\n\tebreak\n\t.option pop", "r"(0));
  TRAP_PROBE(13, ".word 0xc0001073", "r"(0));                     // unimp: csrrw x0,cycle,x0
  TRAP_PROBE(14, "csrr t2, 0x600", "r"(0));                     // hstatus: no H extension
  TRAP_PROBE(15, "ld t2, 0(%1)", "r"(0x90000000ul));            // load access fault
  TRAP_PROBE(16, "sd zero, 0(%1)", "r"(0x90000000ul));          // store access fault
  {
    uint64_t pc, c0 = p1_trap.count, val = 0;
    __asm__ volatile("la %0, 1f\n\t1:\n\tlw %1, 0(%2)" : "=&r"(pc), "=&r"(val)
                     : "r"((uintptr_t)mis_buf + 1) : "memory");
    p1_rec_t *q = p1_out_rec(17, 0);                             // misaligned lw
    q->meta[0] = p1_trap.count - c0;
    q->meta[1] = p1_trap.mcause;
    q->meta[2] = p1_trap.mepc;
    q->meta[3] = pc;
    q->meta[4] = p1_trap.mtval;
    q->meta[5] = (uintptr_t)mis_buf + 1;
    q->meta[6] = val;
  }
  // Scalar half-precision (Zfh/Zfhmin) is not implemented by BOOM's FPU:
  // flh f0,0(t1) = 0x00031007 ; fcvt.s.h f0,f0 = 0x40200053 (raw encodings:
  // the image is built without Zfh/Zfhmin, see build_tests.sh)
  {
    register uintptr_t t1v __asm__("t1") = (uintptr_t)mis_buf;
    TRAP_PROBE(18, ".word 0x00031007", "r"(t1v));
  }
  TRAP_PROBE(19, ".word 0x40200053", "r"(0));
}

int main(void) {
  p1_out_init(1);
  p1_trap_reset();
  p1_trap_mode = P1_TRAP_FATAL;
  p1_printf("[p1] scalar VLEN=%d start\n", VLEN_BITS);
  p1_set_progress(1); alu();
  p1_set_progress(2); fp64();
  p1_set_progress(3); mem();
  p1_set_progress(4); traps_csrs();
  p1_trap_mode = P1_TRAP_FATAL;
  return p1_finish("scalar");
}
