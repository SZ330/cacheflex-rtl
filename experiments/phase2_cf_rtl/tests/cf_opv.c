// V-023 / HW-011: OP-V words (opcode 0x57) that are reserved in RVV 1.0 + Zvfh, executed and on wrong paths (BL and
// CacheFlex simulators).
//
// A reserved OP-V word must raise illegal_instruction and change nothing.  Fetched on a wrong path it must leave nothing
// behind either: an entry of the vector load queue that a killed word keeps stops the next vsetvl, vector CSR access or
// vector register restore for ever, at every privilege.  The same holds for a legal vector instruction that is killed.
//
// The cases come from a table that scripts/opv_decode.py writes (OPV_TABLE, one opv_case_t per case); the image only
// executes and records, the verdict is the script's.  Each case patches its word into a slot of one of 16 stubs:
//   how     0 executed; 1 behind a return with a wrong return-stack prediction; 2 behind an older instruction that
//           traps; 3 behind a taken branch that was trained not taken; 4 executed, and vd is compared with a scalar model:
//           the operations that Ocelot runs one element after the other (reductions, vcompress, slides, gathers), whose
//           loop count must reach every element of a group, or the word never leaves the load queue
//   follow  what comes directly afterwards: 0 vsetvl; 1 vector CSRs; 2 vl8re8.v / vs8r.v (context restore);
//           3 whole-register, unit-stride loads and stores
// The harness pokes opv_first / opv_last to run a slice (sharding, continuing after a hang).
#include "cf_rt.h"

typedef struct {
  uint32_t word;
  uint8_t vtype;     // vtype[7:0]; 0xFF: a reserved vtype (vill)
  uint8_t how, priv, follow;   // priv: 3 = M, 1 = S, 0 = U; bit 4: the trap is not delegated to S-mode
  uint8_t lead, count;         // slot[lead .. lead + count) hold the word, the other slots a nop
  uint8_t vstart, vlsel;       // vlsel: 0 = VLMAX, else min(vlsel, VLMAX)
  uint32_t rsv;
} opv_case_t;

enum { HOW_EXEC = 0, HOW_RET, HOW_XCPT, HOW_BR, HOW_DATA };
#define SLOTS 12
#define MISALIGNED 1       // address of the older load that traps (cause 4)
#define REC_OPV 0x5701
#define REC_DATA 0x5702
#define REC_OPV_END 0x57FF
#define X8_IN 0x1357924680ACE024ull
#define SEED_REGS 0x2222333344445555ull
#define VS_CLEAN (2ull << 9)
#define VS_BITS (3ull << 9)

__asm__(".section .rodata\n.balign 64\n.globl opv_table\nopv_table:\n.incbin \"" OPV_TABLE "\"\n.globl opv_table_end\n"
        "opv_table_end:\n.previous\n");
extern const opv_case_t opv_table[], opv_table_end[];

// in .data (crt clears .bss after the harness poke)
volatile uint64_t opv_first __attribute__((section(".data"))) = 0;
volatile uint64_t opv_last __attribute__((section(".data"))) = ~0ull;

// ---- state shared with the assembly (offsets are used below) ---------------------------------------------------------
volatile struct {
  uint64_t save0, save1;                                      // 0, 8: t0, t1 of the interrupted code
  uint64_t count, cause, epc, tval, status, vstart, vl, vtype, fcsr, vcsr, to;   // 16 .. 96
  uint64_t resume;                                            // 104: 0 = the next instruction
} opv_tr __attribute__((aligned(64)));
struct {
  uint64_t avl, vtype, vstart, status, num;                   // 0 .. 32
  const uint8_t *regs8, *regs16;                              // 40, 48: register image of v8.. and v16..
  uint8_t *scratch;                                           // 56
  uint64_t x8, x24, f24;                                      // 64, 72, 80
  uint64_t o_x8, o_f8, o_vl0, o_vtype0, o_vl, o_vtype, o_vcsr, o_vstart;   // 88 .. 144
} opv_io __attribute__((aligned(64)));

// ---- trap entries: record, skip (or go to opv_tr.resume); causes other than 2 and 4 go to the runtime -------
#define TRAP_ENTRY(NAME, X, XRET, TO, OTHER)                                                                           \
  __asm__(".text\n.option push\n.option norvc\n.balign 64\n" #NAME ":\n"                                               \
          "  csrrw sp, " X "scratch, sp\n  sd t0, 0(sp)\n  sd t1, 8(sp)\n  csrr t0, " X "cause\n  li t1, 2\n"          \
          "  beq t0, t1, 3f\n  li t1, 4\n  bne t0, t1, 2f\n3:\n  sd t0, 24(sp)\n  ld t0, 16(sp)\n  addi t0, t0, 1\n  sd t0, 16(sp)\n"                    \
          "  csrr t0, " X "status\n  sd t0, 48(sp)\n  csrr t0, " X "tval\n  sd t0, 40(sp)\n"                           \
          "  csrr t0, vstart\n  sd t0, 56(sp)\n  csrr t0, vl\n  sd t0, 64(sp)\n  csrr t0, vtype\n  sd t0, 72(sp)\n"    \
          "  csrr t0, fcsr\n  sd t0, 80(sp)\n  csrr t0, vcsr\n  sd t0, 88(sp)\n  li t0, " TO "\n  sd t0, 96(sp)\n"     \
          "  csrw vstart, zero\n  csrr t0, " X "epc\n  sd t0, 32(sp)\n  ld t1, 104(sp)\n  bnez t1, 1f\n"               \
          "  addi t1, t0, 4\n1:\n  csrw " X "epc, t1\n  ld t1, 8(sp)\n  ld t0, 0(sp)\n"                                \
          "  csrrw sp, " X "scratch, sp\n  " XRET "\n"                                                                 \
          "2:\n  ld t1, 8(sp)\n  ld t0, 0(sp)\n  csrrw sp, " X "scratch, sp\n  j " OTHER "\n.option pop\n");           \
  extern void NAME(void);
TRAP_ENTRY(opv_mtrap, "m", "mret", "3", "cf_trap_entry")
TRAP_ENTRY(opv_strap, "s", "sret", "1", "cf_strap_entry")

// ---- the stubs -------------------------------------------------------------------------------------------------------
// Register operands of the probed words: x8 / f8 = destination, x24 / f24 = scalar source; v8.., v16.., v24.. groups.
#define S_(x) #x
#define S(x) S_(x)
#define SLOW "  div t0, a4, a5\n  div t0, t0, a5\n  div t0, t0, a5\n"
#define REGION(NAME) NAME "_slot:\n  .rept " S(SLOTS) "\n  nop\n  .endr\n"
#define BEFORE_EXEC(NAME) REGION(NAME) NAME "_older:\n"
#define BEFORE_RET(NAME)                                                                          \
  "  la a0, 9f\n  jal ra, 8f\n" REGION(NAME) "7:  j 7b\n"                                          \
  "8:\n" SLOW "  andi t0, t0, 0\n  add ra, a0, t0\n" NAME "_older:\n  ret\n"
// The older instruction must trap late: a decode-time exception stops the frontend before the word is issued.
#define BEFORE_XCPT(NAME) \
  SLOW "  andi t0, t0, 0\n" NAME "_older:\n  ld t0, " S(MISALIGNED) "(t0)\n" REGION(NAME) "7:  j 7b\n"
#define BEFORE_BR(NAME) SLOW NAME "_older:\n  bnez t0, 9f\n" REGION(NAME)
#define FOLLOW0 "  vsetvl t3, t1, t2\n"
#define FOLLOW1 "  csrr t3, vl\n  csrr t4, vtype\n  csrr t5, vcsr\n  csrw vcsr, t5\n  csrw vstart, zero\n"
#define FOLLOW2 "  vl8re8.v v8, (a6)\n  vs8r.v v8, (a3)\n"
#define FOLLOW3 "  vs1r.v v16, (a3)\n  vl1re8.v v16, (t6)\n  vsetvli t3, zero, e8, m8, ta, ma\n  vle8.v v16, (t6)\n" \
                "  vse8.v v16, (a3)\n"
#define STUB(NAME, BEFORE, FOLLOW)                                                                                     \
  __asm__(".text\n.option push\n.option norvc\n.balign 64\n.type " #NAME ", @function\n" #NAME ":\n"                    \
          "  addi sp, sp, -64\n  sd ra, 0(sp)\n  sd s0, 8(sp)\n  sd s8, 16(sp)\n  fsd fs0, 24(sp)\n  fsd fs8, 32(sp)\n" \
          "  sd s1, 40(sp)\n  la s1, opv_io\n  ld t1, 0(s1)\n  ld t2, 8(s1)\n  ld t4, 16(s1)\n  ld a7, 24(s1)\n"        \
          "  ld a4, 32(s1)\n  li a5, 3\n  ld a6, 40(s1)\n  ld t6, 48(s1)\n  ld a3, 56(s1)\n  ld s0, 64(s1)\n"           \
          "  fmv.d.x fs0, s0\n  ld s8, 72(s1)\n  fld fs8, 80(s1)\n  vsetvl t3, t1, t2\n  csrr t5, vtype\n"              \
          "  sd t3, 104(s1)\n  sd t5, 112(s1)\n  csrw vstart, t4\n" #NAME "_pre:\n  nop\n" BEFORE(#NAME) "9:\n"         \
          #NAME "_cont:\n" FOLLOW "  vsetvl t3, t1, t2\n  csrr t4, vtype\n  csrr t5, vcsr\n  csrr t6, vstart\n"         \
          "  csrr t3, vl\n  sd s0, 88(s1)\n  fsd fs0, 96(s1)\n  sd t3, 120(s1)\n  sd t4, 128(s1)\n  sd t5, 136(s1)\n"   \
          "  sd t6, 144(s1)\n  ld ra, 0(sp)\n  ld s0, 8(sp)\n  ld s8, 16(sp)\n  fld fs0, 24(sp)\n  fld fs8, 32(sp)\n"   \
          "  ld s1, 40(sp)\n  addi sp, sp, 64\n  ret\n.option pop\n");                                                  \
  extern void NAME(void);                                                                                              \
  extern uint32_t NAME##_slot[], NAME##_pre[], NAME##_older[], NAME##_cont[];
#define STUBS(N, BEFORE) \
  STUB(st_##N##0, BEFORE, FOLLOW0) STUB(st_##N##1, BEFORE, FOLLOW1) STUB(st_##N##2, BEFORE, FOLLOW2) \
  STUB(st_##N##3, BEFORE, FOLLOW3)
STUBS(exec, BEFORE_EXEC)
STUBS(ret, BEFORE_RET)
STUBS(xcpt, BEFORE_XCPT)
STUBS(br, BEFORE_BR)

typedef struct {
  void (*fn)(void);
  uint32_t *slot, *pre, *older, *cont;
} stub_t;
#define E(N) { st_##N, st_##N##_slot, st_##N##_pre, st_##N##_older, st_##N##_cont }
#define ROW(N) { E(N##0), E(N##1), E(N##2), E(N##3) }
static const stub_t STUB_OF[4][4] = { ROW(exec), ROW(ret), ROW(xcpt), ROW(br) };

// ---- register image ----------------------------------------------------------------------------------------------------
static uint64_t vb;
static uint8_t regs_in[32 * 256] __attribute__((section(".noinit"), aligned(64)));
static uint8_t regs_out[32 * 256] __attribute__((section(".noinit"), aligned(64)));
static uint8_t scratch[8 * 256] __attribute__((section(".noinit"), aligned(64)));

static void load_regs(void) {
  __asm__ volatile("vl8re8.v v0, (%0)\n\tvl8re8.v v8, (%1)\n\tvl8re8.v v16, (%2)\n\tvl8re8.v v24, (%3)"
                   ::"r"(regs_in), "r"(regs_in + 8 * vb), "r"(regs_in + 16 * vb), "r"(regs_in + 24 * vb) : "memory");
}
static uint32_t changed_regs(void) {                       // bit n: v<n> differs from the image
  __asm__ volatile("vs8r.v v0, (%0)\n\tvs8r.v v8, (%1)\n\tvs8r.v v16, (%2)\n\tvs8r.v v24, (%3)"
                   ::"r"(regs_out), "r"(regs_out + 8 * vb), "r"(regs_out + 16 * vb), "r"(regs_out + 24 * vb) : "memory");
  uint32_t m = 0;
  for (uint64_t r = 0; r < 32; r++) {
    const uint64_t *a = (const uint64_t *)(regs_in + r * vb), *b = (const uint64_t *)(regs_out + r * vb);
    uint64_t d = 0;
    for (uint64_t i = 0; i < vb / 8; i++) d |= a[i] ^ b[i];
    if (d) m |= 1u << r;
  }
  return m;
}
static void clear_scratch(void) {
  for (uint64_t i = 0; i < vb; i++) ((uint64_t *)scratch)[i] = 0;
}
static int scratch_ok(int follow) {
  const uint64_t *a = (const uint64_t *)(regs_in + (follow == 2 ? 8 : 16) * vb), *b = (const uint64_t *)scratch;
  uint64_t d = 0;
  for (uint64_t i = 0; i < vb; i++) d |= a[i] ^ b[i];
  return d == 0;
}

// ---- one case ------------------------------------------------------------------------------------------------------------
#define NOP 0x00000013u
static void patch(const stub_t *s, const opv_case_t *c, int arm) {
  for (int i = 0; i < SLOTS; i++) s->slot[i] = arm && i >= c->lead && i < c->lead + c->count ? c->word : NOP;
  // directly before the slots: mstatus / sstatus with VS = Clean (csrw xstatus, a7), so a trap shows whether VS changed
  s->pre[0] = cf_priv == CF_PRIV_M ? CF_CSR_INSN(CF_CSRRW, 0x300, 17, 0)
              : cf_priv == CF_PRIV_S ? CF_CSR_INSN(CF_CSRRW, 0x100, 17, 0) : NOP;
  __asm__ volatile("fence rw, rw\n\tfence.i" ::: "memory");
}

static uint64_t status_vs_clean;

static void run_case(uint64_t idx, const opv_case_t *c) {
  const stub_t *s = &STUB_OF[c->how][c->follow];
  p1_set_progress(idx + 1);
  opv_io.avl = c->vlsel ? c->vlsel : ~0ull;
  opv_io.vtype = c->vtype == 0xFF ? 4 : c->vtype;          // vlmul = 4 is reserved
  opv_io.vstart = c->vstart;
  opv_io.status = status_vs_clean;
  opv_tr.resume = 0;
  if (c->how == HOW_BR) {                                   // the branch falls through three times, over nops
    opv_io.num = 0;
    patch(s, c, 0);
    for (int i = 0; i < 3; i++) s->fn();
  }
  patch(s, c, 1);
  opv_io.num = ~0ull >> 1;
  if (c->follow >= 2) clear_scratch();
  if (c->how == HOW_XCPT) opv_tr.resume = (uint64_t)(uintptr_t)s->cont;
  opv_tr.count = 0;
  opv_tr.cause = opv_tr.epc = opv_tr.tval = opv_tr.to = 0;
  __asm__ volatile("fence rw, rw" ::: "memory");
  s->fn();
  const uint64_t n = opv_tr.count;
  const int mem_ok = c->follow < 2 || scratch_ok(c->follow);
  const uint32_t mask = changed_regs();
  if (mask) load_regs();
  const uint64_t slot = (uint64_t)(uintptr_t)(s->slot + c->lead), older = (uint64_t)(uintptr_t)s->older;
  const uint64_t where = opv_tr.epc == slot ? 1 : opv_tr.epc == older ? 2 : 0;    // exact epc: the word / the older one
  p1_rec_t *r = p1_out_rec(REC_OPV, 0);
  r->meta[0] = idx | (uint64_t)c->word << 32;
  r->meta[1] = (n & 0xFF) | opv_tr.cause << 8 | opv_tr.to << 16 | where << 24 | (uint64_t)mem_ok << 32 |
               (uint64_t)(opv_io.o_x8 != X8_IN) << 33 | (uint64_t)(opv_io.o_f8 != X8_IN) << 34 |
               (uint64_t)cf_priv << 40;
  r->meta[2] = opv_tr.tval;
  r->meta[3] = mask | ((opv_tr.status & VS_BITS) >> 9) << 32 | (opv_tr.fcsr & 0xFF) << 40 | (opv_tr.vcsr & 7) << 48;
  r->meta[4] = opv_io.o_vl0 | opv_tr.vl << 16 | opv_io.o_vl << 32 | opv_tr.vstart << 48;
  r->meta[5] = opv_io.o_vtype0;
  r->meta[6] = opv_tr.vtype ^ opv_io.o_vtype0;              // 0: vtype at the trap is that before the word
  if (opv_io.o_vtype != opv_io.o_vtype0 || opv_io.o_vstart != 0) r->meta[1] |= 1ull << 35;
  p1_csrw(fcsr, 0);
  p1_csrw(vcsr, 0);
}

// ---- element-serial operations against a scalar model -------------------------------------------------------------------
static uint8_t src1[8 * 256] __attribute__((section(".noinit"), aligned(64)));      // v24..

static inline uint64_t el(const uint8_t *b, uint64_t i, int sew) {                  // element i, zero-extended
  switch (sew) {
    case 0: return b[i];
    case 1: return ((const uint16_t *)b)[i];
    case 2: return ((const uint32_t *)b)[i];
    default: return ((const uint64_t *)b)[i];
  }
}
static inline int64_t sx(uint64_t x, int sew) { return (int64_t)(x << (64 - (8 << sew))) >> (64 - (8 << sew)); }

static void run_data_case(uint64_t idx, const opv_case_t *c) {
  const int f6 = c->word >> 26, f3 = c->word >> 12 & 7, vm = c->word >> 25 & 1, sew = c->vtype >> 3, lm = c->vtype & 7;
  const uint64_t vlmax = (lm < 4 ? vb << lm : vb >> (8 - lm)) >> sew, vl = c->vlsel && c->vlsel < vlmax ? c->vlsel : vlmax;
  const uint64_t uimm = c->word >> 15 & 31, x = opv_io.x24, ones = ~0ull >> (64 - (8 << sew));
  const int gather = f6 == 0x0C && f3 == 0, gather16 = f6 == 0x0E && f3 == 0;
  p1_set_progress(idx + 1);
  for (uint64_t i = 0; i < vb; i++) ((uint64_t *)src1)[i] = ((const uint64_t *)(regs_in + 24 * vb))[i];
  if (gather || gather16)                                   // indices of the whole group and some beyond it
    for (uint64_t i = 0; i < vlmax; i++) {
      const uint64_t k = (i * 0x9E3779B1u >> 7) % (vlmax + vlmax / 8 + 1);
      if (gather16 || sew == 1) ((uint16_t *)src1)[i] = k;
      else if (sew == 0) src1[i] = k;
      else if (sew == 2) ((uint32_t *)src1)[i] = k;
      else ((uint64_t *)src1)[i] = k;
    }
  load_regs();
  __asm__ volatile("vl8re8.v v24, (%0)"::"r"(src1) : "memory");
  const stub_t *s = &STUB_OF[HOW_EXEC][c->follow];
  opv_io.avl = c->vlsel ? c->vlsel : ~0ull;
  opv_io.vtype = c->vtype;                                  // tail and mask undisturbed: every byte of vd is defined
  opv_io.vstart = 0;
  opv_io.status = status_vs_clean;
  patch(s, c, 1);
  opv_tr.count = 0;
  opv_tr.resume = 0;
  s->fn();
  __asm__ volatile("vs8r.v v8, (%0)"::"r"(regs_out) : "memory");
  const uint8_t *vd = regs_in + 8 * vb, *vs2 = regs_in + 16 * vb;
  uint64_t bad = 0, first = 0, acc = 0, got_n = 0;
  int dsew = sew;                                           // element width of vd
#define ACTIVE(i) (vm || (regs_in[(i) >> 3] >> ((i) & 7) & 1))
#define CHECK(i, want) do { const uint64_t w_ = (want); if (el(regs_out, i, dsew) != w_ && bad++ == 0) first = (i); } while (0)
  uint64_t done;                                            // elements of vd compared so far
  if (f3 == 2 && f6 == 0x17) {                              // vcompress.vm
    for (uint64_t i = 0; i < vl; i++)
      if (src1[i >> 3] >> (i & 7) & 1) { CHECK(got_n, el(vs2, i, sew)); got_n++; }
    done = got_n;
  } else if ((f3 == 2 && f6 < 8) || (f3 == 0 && f6 >= 0x30)) {   // vredsum, vredminu, vredmax; vwredsumu
    dsew = f3 == 0 ? sew + 1 : sew;
    acc = el(src1, 0, dsew);
    for (uint64_t i = 0; i < vl; i++) {
      if (!ACTIVE(i)) continue;
      const uint64_t e = el(vs2, i, sew);
      if (f6 == 4) acc = e < acc ? e : acc;
      else if (f6 == 7) acc = sx(e, sew) > sx(acc, sew) ? e : acc;
      else acc += e;
    }
    CHECK(0, dsew == 3 ? acc : acc & ~(~0ull << (8 << dsew)));
    done = 1;
  } else {
    for (uint64_t i = 0; i < vl; i++) {
      uint64_t k, want = 0;
      if (gather) k = el(src1, i, sew);
      else if (gather16) k = ((const uint16_t *)src1)[i];
      else if (f6 == 0x0C) k = f3 == 3 ? uimm : x;          // vrgather.vi / .vx
      else if (f3 == 6) k = f6 == 0x0E ? i - 1 : i + 1;     // vslide1up.vx / vslide1down.vx
      else k = f6 == 0x0E ? i - (f3 == 3 ? uimm : x) : i + (f3 == 3 ? uimm : x);   // vslideup / vslidedown
      if (f3 == 6 && (f6 == 0x0E ? i == 0 : i == vl - 1)) want = x & ones;
      else if (f6 == 0x0E && !gather16 && k >= vlmax) want = el(vd, i, sew);       // below the offset of vslideup
      else if (k < vlmax) want = el(vs2, k, sew);
      CHECK(i, ACTIVE(i) ? want : el(vd, i, sew));
    }
    done = vl;
  }
  for (uint64_t b = done << dsew; b < 8 * vb; b++)          // the rest of v8..v15
    if (regs_out[b] != vd[b] && bad++ == 0) first = b >> dsew;
  p1_rec_t *r = p1_out_rec(REC_DATA, 0);
  r->meta[0] = idx | (uint64_t)c->word << 32;
  r->meta[1] = bad;
  r->meta[2] = first;
  r->meta[3] = opv_tr.count;
  r->meta[4] = vl | opv_io.o_vl0 << 16;
  load_regs();
}

static uint64_t batch_at, batch_end;
static void run_batch(void) {
  for (; batch_at < batch_end; batch_at++)
    (opv_table[batch_at].how == HOW_DATA ? run_data_case : run_case)(batch_at, &opv_table[batch_at]);
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  cf_log_on = 0;
  vb = cf_vlenb();
  const uint64_t total = (uint64_t)(opv_table_end - opv_table);
  cf_srand(SEED_REGS);
  for (uint64_t i = 0; i < 4 * vb; i++) ((uint64_t *)regs_in)[i] = cf_rand();
  p1_csrw(mtvec, (uint64_t)(uintptr_t)opv_mtrap);
  p1_csrw(stvec, (uint64_t)(uintptr_t)opv_strap);
  p1_csrw(mscratch, (uint64_t)(uintptr_t)&opv_tr);
  p1_csrw(sscratch, (uint64_t)(uintptr_t)&opv_tr);
  opv_io.regs8 = regs_in + 8 * vb;
  opv_io.regs16 = regs_in + 16 * vb;
  opv_io.scratch = scratch;
  opv_io.x8 = X8_IN;
  opv_io.x24 = 3;
  opv_io.f24 = 0x3FF8000000000000ull;
  load_regs();
  uint64_t at = opv_first, end = opv_last < total ? opv_last : total;
  while (at < end) {
    const uint8_t pr = opv_table[at].priv, priv = pr & 3;
    batch_at = at;
    while (at < end && opv_table[at].priv == pr) at++;
    batch_end = at;
    p1_csrw(medeleg, pr & 16 ? 0 : 1u << 2 | 1u << 4);
    if (priv == CF_PRIV_M) {
      status_vs_clean = (p1_csrr(mstatus) & ~VS_BITS) | VS_CLEAN;
      run_batch();
    } else {
      status_vs_clean = (p1_csrr(sstatus) & ~VS_BITS) | VS_CLEAN;
      cf_run_in(priv, run_batch);
    }
  }
  p1_rec_t *r = p1_out_rec(REC_OPV_END, 0);
  r->meta[0] = total;
  r->meta[1] = end;
  return p1_finish("cf_opv");
}
