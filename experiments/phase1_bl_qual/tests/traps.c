// Phase-1 BL qualification: precise vector traps (illegal instruction and
// memory faults). Each probe records the trap CSRs plus the architectural
// state the RVV 1.0 precise-trap rules constrain; oracle_hand.py judges.
//
// Record meta: [0] traps taken, [1] mcause, [2] mepc - pc(probe insn),
//              [3] mtval, [4] vstart at trap, [5] vl after, [6] a1 at trap.
// Record data: probe specific (v8 image and/or the memory window below TOP).
#include "p1_rt.h"

#define TOP 0x90000000ul  // first unmapped byte above the 256 MiB DRAM
#define WIN 64            // memory window [TOP-WIN, TOP) captured by store probes
#define OLD32 0x5a5a5a5au
#define MEMSENT 0xeeeeeeeeu

// Probes the runner can skip (bit i = probe i) when re-running past a hang.
volatile uint64_t traps_skip __attribute__((section(".tohost"), aligned(64))) = 0;

static volatile uint32_t *const win = (volatile uint32_t *)(TOP - WIN);
static uint32_t idx_buf[64] __attribute__((aligned(64)));
static uint8_t mis_buf[256] __attribute__((aligned(64)));

static void win_fill(void) {
  for (int i = 0; i < WIN / 4; i++) win[i] = 0xa0000000u + i;  // loads read these
}
static void win_sent(void) {
  for (int i = 0; i < WIN / 4; i++) win[i] = MEMSENT;
}
static void win_save(uint8_t *d) {
  for (int i = 0; i < WIN / 4; i++) ((uint32_t *)d)[i] = win[i];
}

static p1_rec_t *fin(uint32_t id, uint32_t nbytes, uint64_t pc, uint64_t vl) {
  p1_rec_t *r = p1_out_rec(id, nbytes);
  r->meta[0] = p1_trap.count;
  r->meta[1] = p1_trap.mcause;
  r->meta[2] = p1_trap.count ? p1_trap.mepc - pc : ~0ull;
  r->meta[3] = p1_trap.mtval;
  r->meta[4] = p1_trap.vstart;
  r->meta[5] = vl;
  r->meta[6] = p1_trap.a1;
  return r;
}

// v8 := OLD32 everywhere, then vl = 4 at e32/m1 (tail undisturbed, mask undisturbed)
#define PRE_V8 "vsetvli t0, zero, e32, m1, ta, ma\n\tvmv.v.x v8, %[old]\n\t" \
               "vsetivli zero, 4, e32, m1, tu, mu\n\t"
#define V8_OUT(vlenb) (uint32_t)(vlenb)

// ---- illegal-instruction probes ----------------------------------------------
static void p_vill(int id, uint64_t vt) {
  uint64_t pc, vl, vto;
  __asm__ volatile(
      "vsetvl %[vl], %[four], %[vt]\n\t"
      "csrr %[vto], vtype\n\t"
      "la %[pc], 1f\n\t"
      "1: vadd.vv v8, v8, v8\n\t"
      : [pc] "=&r"(pc), [vl] "=&r"(vl), [vto] "=&r"(vto)
      : [four] "r"(4ul), [vt] "r"(vt) : "memory");
  p1_rec_t *r = fin(id, 16, pc, vl);
  ((uint64_t *)p1_rec_data(r))[0] = vt;
  ((uint64_t *)p1_rec_data(r))[1] = vto;
}

static void p_misaligned_group(int id) {
  uint64_t pc;
  __asm__ volatile(
      "vsetivli zero, 4, e32, m2, ta, ma\n\t"
      "la %[pc], 1f\n\t"
      "1: vadd.vv v9, v10, v12\n\t"  // v9 is not a legal m2 group
      : [pc] "=&r"(pc) :: "memory");
  fin(id, 0, pc, p1_csrr(vl));
}

static void p_vs_off(int id) {
  uint64_t pc;
  __asm__ volatile("vsetivli zero, 4, e32, m1, ta, ma" ::: "memory");
  p1_csrc(mstatus, 3ul << 9);
  __asm__ volatile(
      "la %[pc], 1f\n\t"
      "1: vadd.vv v8, v8, v8\n\t"
      : [pc] "=&r"(pc) :: "memory");
  uint64_t ms = p1_csrr(mstatus);
  p1_csrs(mstatus, 3ul << 9);
  p1_rec_t *r = fin(id, 8, pc, p1_csrr(vl));
  ((uint64_t *)p1_rec_data(r))[0] = ms;
}

static void p_reduction_vstart(int id) {
  uint64_t pc, vs_after;
  __asm__ volatile(
      "vsetivli zero, 4, e32, m1, ta, ma\n\t"
      "csrwi vstart, 1\n\t"
      "la %[pc], 1f\n\t"
      "1: vredsum.vs v8, v16, v24\n\t"
      "csrr %[vs], vstart\n\t"
      : [pc] "=&r"(pc), [vs] "=&r"(vs_after) :: "memory");
  p1_csrw(vstart, 0);
  p1_rec_t *r = fin(id, 8, pc, p1_csrr(vl));
  ((uint64_t *)p1_rec_data(r))[0] = vs_after;
}

static void p_fp_e8(int id) {
  uint64_t pc;
  __asm__ volatile(
      "vsetivli zero, 4, e8, m1, ta, ma\n\t"
      "la %[pc], 1f\n\t"
      "1: vfadd.vv v8, v16, v24\n\t"  // SEW=8 FP is reserved without Zvfbf*/Zvfofp8
      : [pc] "=&r"(pc) :: "memory");
  fin(id, 0, pc, p1_csrr(vl));
}

static void p_mew(int id) {
  uint64_t pc;
  __asm__ volatile(
      "vsetivli zero, 4, e8, m1, ta, ma\n\t"
      "mv a0, %[buf]\n\t"
      "la %[pc], 1f\n\t"
      "1: .word 0x12050407\n\t"  // vle8.v v8,(a0) with mew=1 (reserved EEW)
      : [pc] "=&r"(pc) : [buf] "r"(mis_buf) : "a0", "memory");
  fin(id, 0, pc, p1_csrr(vl));
}

// ---- memory-fault probes -------------------------------------------------------
static void p_vle_fault(int id, uint64_t vlenb) {
  uint64_t pc, vl;
  win_fill();
  p1_rec_t *r;
  uint8_t tmp[256] __attribute__((aligned(64)));
  __asm__ volatile(
      PRE_V8
      "li a1, 0x111\n\t"
      "la %[pc], 1f\n\t"
      "1: vle32.v v8, (%[a])\n\t"
      "li a1, 0x222\n\t"
      "csrr %[vl], vl\n\t"
      "vs1r.v v8, (%[o])\n\t"
      : [pc] "=&r"(pc), [vl] "=&r"(vl)
      : [old] "r"((uint64_t)OLD32), [a] "r"(TOP - 8), [o] "r"(tmp) : "t0", "a1", "memory");
  r = fin(id, V8_OUT(vlenb), pc, vl);
  p1_memcpy(p1_rec_data(r), tmp, vlenb);
}

static void p_vse_fault(int id) {
  uint64_t pc, vl;
  win_sent();
  __asm__ volatile(
      "vsetivli zero, 4, e32, m1, ta, ma\n\t"
      "vid.v v16\n\t"
      "vadd.vx v16, v16, %[b]\n\t"
      "li a1, 0x111\n\t"
      "la %[pc], 1f\n\t"
      "1: vse32.v v16, (%[a])\n\t"
      "li a1, 0x222\n\t"
      "csrr %[vl], vl\n\t"
      : [pc] "=&r"(pc), [vl] "=&r"(vl)
      : [b] "r"(0xb0000000ul), [a] "r"(TOP - 8) : "a1", "memory");
  p1_rec_t *r = fin(id, WIN, pc, vl);
  win_save(p1_rec_data(r));
}

static void p_vlse_fault(int id, uint64_t vlenb) {
  uint64_t pc, vl;
  uint8_t tmp[256] __attribute__((aligned(64)));
  win_fill();
  __asm__ volatile(
      PRE_V8
      "la %[pc], 1f\n\t"
      "1: vlse32.v v8, (%[a]), %[st]\n\t"  // element 1 at TOP-4+4096
      "csrr %[vl], vl\n\t"
      "vs1r.v v8, (%[o])\n\t"
      : [pc] "=&r"(pc), [vl] "=&r"(vl)
      : [old] "r"((uint64_t)OLD32), [a] "r"(TOP - 4), [st] "r"(4096l), [o] "r"(tmp)
      : "t0", "memory");
  p1_rec_t *r = fin(id, V8_OUT(vlenb), pc, vl);
  p1_memcpy(p1_rec_data(r), tmp, vlenb);
}

// Indexed store, element 3 faults: offsets {0,4,8,0x100} from TOP-64.
static void p_vsxei_fault(int id, int ordered) {
  uint64_t pc, vl;
  win_sent();
  idx_buf[0] = 0; idx_buf[1] = 4; idx_buf[2] = 8; idx_buf[3] = 0x100;
  __asm__ volatile(
      "vsetivli zero, 4, e32, m1, ta, ma\n\t"
      "vle32.v v24, (%[ix])\n\t"
      "vid.v v16\n\t"
      "vadd.vx v16, v16, %[b]\n\t"
      : : [ix] "r"(idx_buf), [b] "r"(0xc0000000ul) : "memory");
  if (ordered)
    __asm__ volatile("la %[pc], 1f\n\t1: vsoxei32.v v16, (%[a]), v24\n\tcsrr %[vl], vl"
                     : [pc] "=&r"(pc), [vl] "=&r"(vl) : [a] "r"(TOP - WIN) : "memory");
  else
    __asm__ volatile("la %[pc], 1f\n\t1: vsuxei32.v v16, (%[a]), v24\n\tcsrr %[vl], vl"
                     : [pc] "=&r"(pc), [vl] "=&r"(vl) : [a] "r"(TOP - WIN) : "memory");
  p1_rec_t *r = fin(id, WIN, pc, vl);
  win_save(p1_rec_data(r));
}

// Masked-off element at TOP must not fault.
static void p_masked_off(int id, uint64_t vlenb) {
  uint64_t pc, vl;
  uint8_t tmp[256] __attribute__((aligned(64)));
  win_fill();
  __asm__ volatile(
      PRE_V8
      "vmv.v.i v0, 3\n\t"  // mask bits 0,1 set (e32 element 0 = 3 -> bits 0..1)
      "la %[pc], 1f\n\t"
      "1: vle32.v v8, (%[a]), v0.t\n\t"
      "csrr %[vl], vl\n\t"
      "vs1r.v v8, (%[o])\n\t"
      : [pc] "=&r"(pc), [vl] "=&r"(vl)
      : [old] "r"((uint64_t)OLD32), [a] "r"(TOP - 8), [o] "r"(tmp) : "t0", "memory");
  p1_rec_t *r = fin(id, V8_OUT(vlenb), pc, vl);
  p1_memcpy(p1_rec_data(r), tmp, vlenb);
}

static void p_vleff(int id, uint64_t vlenb, uint64_t addr) {
  uint64_t pc, vl;
  uint8_t tmp[256] __attribute__((aligned(64)));
  win_fill();
  __asm__ volatile(
      PRE_V8
      "la %[pc], 1f\n\t"
      "1: vle32ff.v v8, (%[a])\n\t"
      "csrr %[vl], vl\n\t"
      "vs1r.v v8, (%[o])\n\t"
      : [pc] "=&r"(pc), [vl] "=&r"(vl)
      : [old] "r"((uint64_t)OLD32), [a] "r"(addr), [o] "r"(tmp) : "t0", "memory");
  p1_rec_t *r = fin(id, V8_OUT(vlenb), pc, vl);
  p1_memcpy(p1_rec_data(r), tmp, vlenb);
}

static void p_misaligned_vle(int id, uint64_t vlenb) {
  uint64_t pc, vl;
  uint8_t tmp[256] __attribute__((aligned(64)));
  for (int i = 0; i < 256; i++) mis_buf[i] = (uint8_t)(i * 7 + 1);
  __asm__ volatile(
      PRE_V8
      "la %[pc], 1f\n\t"
      "1: vle32.v v8, (%[a])\n\t"
      "csrr %[vl], vl\n\t"
      "vs1r.v v8, (%[o])\n\t"
      : [pc] "=&r"(pc), [vl] "=&r"(vl)
      : [old] "r"((uint64_t)OLD32), [a] "r"(mis_buf + 1), [o] "r"(tmp) : "t0", "memory");
  p1_rec_t *r = fin(id, V8_OUT(vlenb) + 64, pc, vl);
  p1_memcpy(p1_rec_data(r), tmp, vlenb);
  ((uint64_t *)(p1_rec_data(r) + vlenb))[0] = (uint64_t)(uintptr_t)(mis_buf + 1);
}

// After every trap above: the unit still computes correctly.
static void p_liveness(int id, uint64_t vlenb) {
  uint32_t *o = (uint32_t *)p1_rec_data(fin(id, (uint32_t)vlenb, 0, 0));
  uint64_t vl;
  __asm__ volatile("vsetvli %0, zero, e32, m1, ta, ma\n\t"
                   "vid.v v8\n\tvadd.vi v8, v8, 1\n\tvse32.v v8, (%1)"
                   : "=&r"(vl) : "r"(o) : "memory");
  uint64_t bad = 0;
  for (uint64_t i = 0; i < vl; i++) bad += o[i] != i + 1;
  P1_CHECK(bad == 0 && vl == vlenb / 4, "post-trap vadd bad=%lu vl=%lu", bad, vl);
}

#define PROBE(id, call)                         \
  do {                                          \
    if (!((traps_skip >> (id)) & 1)) {          \
      p1_set_progress(id);                      \
      p1_trap_reset();                          \
      call;                                     \
    }                                           \
  } while (0)

int main(void) {
  p1_out_init(3);
  p1_trap_reset();
  __asm__ volatile("vsetivli zero, 1, e8, m1, ta, ma" ::: "memory");
  const uint64_t vlenb = p1_csrr(vlenb);
  p1_printf("[p1] traps VLEN=%d vlenb=%lu start skip=%lx\n", VLEN_BITS, vlenb, traps_skip);
  // illegal instruction
  PROBE(1, p_vill(1, 0x4));              // reserved vlmul -> vill, then vadd
  PROBE(2, p_vill(2, 0x20));             // e128 -> vill, then vadd
  PROBE(3, p_misaligned_group(3));
  PROBE(4, p_vs_off(4));
  PROBE(5, p_reduction_vstart(5));
  PROBE(6, p_fp_e8(6));
  PROBE(7, p_mew(7));
  // memory faults
  PROBE(8, p_vle_fault(8, vlenb));
  PROBE(9, p_vse_fault(9));
  PROBE(10, p_vlse_fault(10, vlenb));
  PROBE(11, p_vsxei_fault(11, 1));
  PROBE(12, p_vsxei_fault(12, 0));
  PROBE(13, p_masked_off(13, vlenb));
  PROBE(14, p_vleff(14, vlenb, TOP - 8));  // element 2 faults -> trim vl, no trap
  PROBE(15, p_vleff(15, vlenb, TOP));      // element 0 faults -> trap
  PROBE(16, p_misaligned_vle(16, vlenb));
  PROBE(17, p_liveness(17, vlenb));
  p1_trap_mode = P1_TRAP_FATAL;
  return p1_finish("traps");
}
