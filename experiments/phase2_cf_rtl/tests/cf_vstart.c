// V-022 / HW-SAFE-01 item 3: regular RVV vector stores restarted at vstart != 0 (BL and CacheFlex simulators).
//
// The vector unit hands store data to the LSU in 64 B beats (VLEN-wide beats above 512 bits), so a beat holds
// 4 registers at VLEN 128 and 2 at VLEN 256.  This image restarts every regular store kind at every register of
// its group - in particular at registers that do not start a beat - and in the middle of registers, unmasked and
// masked, with vl ending in the first and in later beats, and also with vstart >= vl.  Each case is
//     csrw vstart, k ; <store> ; vse8.v (follow-on store of other data)
// so that data left over from the restarted store shows up in the follow-on store.  The "vm" cases take the restart
// from a real Sv39 store page fault: the store runs in S-mode across a page boundary, the M-mode handler maps the
// second page and returns to the same instruction with vstart as the trap left it (what Linux demand paging does).
//
// No CacheFlex instruction is used.  Every case logs its parameters and the raw target window; the verdict is
// scripts/vstart_rvv.py, which recomputes data, masks and element addresses on the host.  Cases are numbered in
// execution order; the harness pokes vst_first / vst_last to run a slice (sharding, continuing after a hang).
#include "cf_rt.h"

enum { OP_VSE = 0, OP_VSSE, OP_VSUXEI, OP_VSOXEI, OP_VSSEG, OP_VSSSEG, OP_VSR, OP_VSM };

typedef struct {
  int op, sewl, lmul, vm, nf, ieewl, idxkind;   // sewl/ieewl: log2(bytes); lmul: vtype code; vm = 1: unmasked
  uint64_t vstart, vl, vlmax;                   // in elements (whole-register / mask stores: EEW = 8 elements)
  int64_t stride;                               // bytes (strided kinds)
  int paged;                                    // 1: page-fault case, restart at the element that faults
  int64_t split;                                // paged: element whose address is the page boundary
} vcase_t;

#define REC_VST 0x5601
#define REC_VST_END 0x56FF
#define SEED_DATA 0x1111222233334444ull
#define SEED_FOLLOW 0x5555666677778888ull
#define SEED_MASK 0x99990000AAAABBBBull
#define GUARD 64

// in .data (crt clears .bss after the harness poke)
volatile uint64_t vst_first __attribute__((section(".data"))) = 0;
volatile uint64_t vst_last __attribute__((section(".data"))) = ~0ull;

static uint64_t vb;
static uint64_t n_cases;
static uint8_t srcbuf[2048] __attribute__((section(".noinit"), aligned(64)));
static uint8_t followbuf[512] __attribute__((section(".noinit"), aligned(64)));
static uint8_t idxbuf[2048] __attribute__((section(".noinit"), aligned(64)));
static uint64_t maskbuf[32] __attribute__((aligned(64)));

// ---- store stubs: a0 = base, a1 = stride, a2 = vstart, a3 = follow-on address, a4 = 1: read vstart in between ----
// Returns vstart as read directly after the store (a4 = 1) or after the follow-on store (a4 = 0: back to back).
typedef uint64_t (*stub_t)(uint64_t base, int64_t stride, uint64_t vstart, uint64_t follow, uint64_t rd);
#define STUB(NAME, INSN)                                                                                     \
  __asm__(".section .text\n.option push\n.option norvc\n.align 6\n.type " #NAME ", @function\n" #NAME ":\n" \
          "  csrw vstart, a2\n  " INSN "\n  beqz a4, 1f\n  csrr a0, vstart\n"                                \
          "  vsetvli t0, zero, e8, m2, ta, ma\n  vse8.v v16, (a3)\n  ret\n"                                  \
          "1:\n  vsetvli t0, zero, e8, m2, ta, ma\n  vse8.v v16, (a3)\n  csrr a0, vstart\n  ret\n"           \
          ".option pop\n");                                                                                  \
  extern uint64_t NAME(uint64_t, int64_t, uint64_t, uint64_t, uint64_t);
#define STUB2(NAME, INSN) STUB(NAME##_u, INSN) STUB(NAME##_m, INSN ", v0.t")
#define STUB_SEW(NAME, PRE, POST) \
  STUB2(NAME##0, PRE "8" POST) STUB2(NAME##1, PRE "16" POST) STUB2(NAME##2, PRE "32" POST) STUB2(NAME##3, PRE "64" POST)
#define ROW2(NAME) { NAME##_m, NAME##_u }
#define ROW_SEW(NAME) { ROW2(NAME##0), ROW2(NAME##1), ROW2(NAME##2), ROW2(NAME##3) }

STUB_SEW(s_vse, "vse", ".v v8, (a0)")
STUB_SEW(s_vsse, "vsse", ".v v8, (a0), a1")
STUB_SEW(s_vsux, "vsuxei", ".v v8, (a0), v24")
STUB_SEW(s_vsox, "vsoxei", ".v v8, (a0), v24")
STUB_SEW(s_seg2, "vsseg2e", ".v v8, (a0)")
STUB_SEW(s_seg3, "vsseg3e", ".v v8, (a0)")
STUB_SEW(s_seg4, "vsseg4e", ".v v8, (a0)")
STUB_SEW(s_seg8, "vsseg8e", ".v v8, (a0)")
STUB_SEW(s_sseg2, "vssseg2e", ".v v8, (a0), a1")
STUB_SEW(s_sseg3, "vssseg3e", ".v v8, (a0), a1")
STUB(s_vs1r, "vs1r.v v8, (a0)")
STUB(s_vs2r, "vs2r.v v8, (a0)")
STUB(s_vs4r, "vs4r.v v8, (a0)")
STUB(s_vs8r, "vs8r.v v8, (a0)")
STUB(s_vsm, "vsm.v v8, (a0)")

static const stub_t T_VSE[4][2] = ROW_SEW(s_vse), T_VSSE[4][2] = ROW_SEW(s_vsse), T_VSUX[4][2] = ROW_SEW(s_vsux),
    T_VSOX[4][2] = ROW_SEW(s_vsox), T_SEG2[4][2] = ROW_SEW(s_seg2), T_SEG3[4][2] = ROW_SEW(s_seg3),
    T_SEG4[4][2] = ROW_SEW(s_seg4), T_SEG8[4][2] = ROW_SEW(s_seg8), T_SSEG2[4][2] = ROW_SEW(s_sseg2),
    T_SSEG3[4][2] = ROW_SEW(s_sseg3);

static stub_t stub_of(const vcase_t *c) {
  switch (c->op) {
    case OP_VSE: return T_VSE[c->sewl][c->vm];
    case OP_VSSE: return T_VSSE[c->sewl][c->vm];
    case OP_VSUXEI: return T_VSUX[c->ieewl][c->vm];
    case OP_VSOXEI: return T_VSOX[c->ieewl][c->vm];
    case OP_VSSEG:
      return c->nf == 2 ? T_SEG2[c->sewl][c->vm] : c->nf == 3 ? T_SEG3[c->sewl][c->vm]
             : c->nf == 4 ? T_SEG4[c->sewl][c->vm] : T_SEG8[c->sewl][c->vm];
    case OP_VSSSEG: return c->nf == 2 ? T_SSEG2[c->sewl][c->vm] : T_SSEG3[c->sewl][c->vm];
    case OP_VSR: return c->nf == 1 ? s_vs1r : c->nf == 2 ? s_vs2r : c->nf == 4 ? s_vs4r : s_vs8r;
    default: return s_vsm;
  }
}

// ---- data (recomputed by scripts/vstart_rvv.py) --------------------------------------------------------------------
static uint64_t mix(uint64_t z) {      // splitmix64 output function
  z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
  z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
  return z ^ (z >> 31);
}
static uint64_t word_at(uint64_t seed, uint64_t i) { return mix(seed + (i + 1) * 0x9E3779B97F4A7C15ull); }
static void gen_bytes(uint8_t *p, uint64_t n, uint64_t seed) {   // 0xA5 is the background: never a data byte
  for (uint64_t i = 0; i < n; i++) {
    uint8_t v = (uint8_t)(word_at(seed, i / 8) >> (8 * (i & 7)));
    p[i] = v == 0xA5 ? 0x3C : v;
  }
}
static void fill_a5(uint8_t *p, uint64_t n) {
  for (uint64_t i = 0; i < n / 8; i++) ((uint64_t *)p)[i] = 0xA5A5A5A5A5A5A5A5ull;
}
static uint64_t below(uint64_t n) { return n >= 64 ? ~0ull : (1ull << n) - 1; }   // bits [0, n)
static uint64_t bits_below(uint64_t w, uint64_t n) { return n > w * 64 ? below(n - w * 64) : 0; }

// Mask kinds.  Every bit below vstart is set in all of them: an element below vstart that is not suppressed by
// vstart itself is then stored and seen.  0: random; 1: none of the next register's worth of elements, then all;
// 2: only element vl - 1; 3: no active element.
static void load_mask(const vcase_t *c, int kind, uint64_t epr, uint64_t idx) {
  uint64_t gap = c->vstart + epr + 1;
  for (uint64_t w = 0; w < vb / 8; w++) {
    uint64_t pre = bits_below(w, c->vstart), m = 0;
    if (kind == 0) m = word_at(SEED_MASK + idx, w);
    if (kind == 1) m = ~bits_below(w, gap);
    if (kind == 2 && c->vl && (c->vl - 1) / 64 == w) m = 1ull << ((c->vl - 1) & 63);
    maskbuf[w] = c->vm ? 0 : (m | pre);
  }
  __asm__ volatile("vl1re8.v v0, (%0)" ::"r"(maskbuf) : "memory");
}
static uint64_t idx_elem(const vcase_t *c, uint64_t i) {
  return (c->idxkind == 0 ? (i * 5 + 3) & (c->vlmax - 1) : i ^ 1) << c->sewl;
}
static void load_index(const vcase_t *c) {
  for (uint64_t i = 0; i < c->vlmax; i++) {
    uint64_t v = idx_elem(c, i);
    if (c->ieewl == 0) idxbuf[i] = (uint8_t)v;
    else if (c->ieewl == 1) ((uint16_t *)idxbuf)[i] = (uint16_t)v;
    else if (c->ieewl == 2) ((uint32_t *)idxbuf)[i] = (uint32_t)v;
    else ((uint64_t *)idxbuf)[i] = v;
  }
  __asm__ volatile("vl8re8.v v24, (%0)" ::"r"(idxbuf) : "memory");
}

// ---- demand paging (Sv39): root[1] -> l1t -> l0t; root[2] identity gigapage over the image ---------------------------
#define PG_VA 0x40000000ull
static uint64_t root[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l1t[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l0t[512] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t page0[4096] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t page_gap[4096] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t page1[4096] __attribute__((section(".noinit"), aligned(4096)));
#define PTE_VRWAD 0xC7ull
#define VA(p) ((uint64_t)(uintptr_t)(p))

struct { uint64_t count, vstart, tval, epc, pte_addr, pte_val; } vst_flt __attribute__((used, aligned(64)));
extern void vst_trap_entry(void);
// Store page fault: record vstart / mtval / mepc, map the page, retry the instruction with vstart untouched.
// Everything else goes to the common handler.
__asm__(".section .text\n.option push\n.option norvc\n.align 4\n.globl vst_trap_entry\nvst_trap_entry:\n"
        "  csrw mscratch, t0\n  csrr t0, mcause\n  addi t0, t0, -15\n  bnez t0, 1f\n"
        "  addi sp, sp, -32\n  sd t1, 0(sp)\n  sd t2, 8(sp)\n  la t0, vst_flt\n"
        "  ld t1, 0(t0)\n  addi t1, t1, 1\n  sd t1, 0(t0)\n  csrr t1, vstart\n  sd t1, 8(t0)\n"
        "  csrr t1, mtval\n  sd t1, 16(t0)\n  csrr t1, mepc\n  sd t1, 24(t0)\n"
        "  ld t1, 32(t0)\n  ld t2, 40(t0)\n  sd t2, 0(t1)\n  sfence.vma\n"
        "  ld t1, 0(sp)\n  ld t2, 8(sp)\n  addi sp, sp, 32\n  csrr t0, mscratch\n  mret\n"
        "1:\n  csrr t0, mscratch\n  j cf_trap_entry\n.option pop\n");

static void paging_init(void) {
  for (int i = 0; i < 512; i++) root[i] = l1t[i] = l0t[i] = 0;
  root[2] = (0x80000000ull >> 12) << 10 | PTE_VRWAD | 0x8 | 0x20;   // RWX, global
  root[1] = (VA(l1t) >> 12) << 10 | 1;
  l1t[0] = (VA(l0t) >> 12) << 10 | 1;
  l0t[0] = (VA(page0) >> 12) << 10 | PTE_VRWAD;
  vst_flt.pte_addr = VA(&l0t[1]);
  vst_flt.pte_val = (VA(page1) >> 12) << 10 | PTE_VRWAD;
  page_gap[0] = 0;
  cf_fence();
  p1_csrw(mtvec, VA(vst_trap_entry));
}

static stub_t sm_fn;
static uint64_t sm_a[5], sm_ret;
static void sm_body(void) { sm_ret = sm_fn(sm_a[0], (int64_t)sm_a[1], sm_a[2], sm_a[3], sm_a[4]); }

// ---- one case ----------------------------------------------------------------------------------------------------------
static int whole(const vcase_t *c) { return c->op == OP_VSR || c->op == OP_VSM; }

static void run_case(const vcase_t *c) {
  const uint64_t idx = n_cases++;
  if (idx < vst_first || idx >= vst_last) {
    if (!(idx & 63)) p1_set_progress(1ull << 40 | idx);   // skipping is progress too (harness stall watchdog)
    return;
  }
  p1_set_progress(idx + 1);
  const uint64_t eb = 1ull << c->sewl, h = idx * 0x9E3779B1ull;
  const int strided = c->op == OP_VSSE || c->op == OP_VSSSEG;
  const uint64_t as = (uint64_t)(c->stride < 0 ? -c->stride : c->stride);
  const uint64_t ebytes = eb * (uint64_t)c->nf * (c->op == OP_VSR ? 0 : 1) + (c->op == OP_VSR);   // bytes per element
  const uint64_t span = strided ? (c->vlmax - 1) * as + ebytes : c->vlmax * ebytes;
  const int kind = c->vm ? -1 : (int)((h >> 9) % 7 < 4 ? 0 : (h >> 9) % 7 - 3);
  const uint64_t w = (8 * vb + 128 + 63) & ~63ull;     // paged: bytes logged on each side of the page boundary
  uint64_t base, win, align = eb * ((h >> 16) & 7);
  if (c->paged) {
    align = 0;
    win = 2 * w;
    base = w - (uint64_t)c->split * (strided ? (uint64_t)c->stride : ebytes);
  } else {
    base = GUARD + align + (strided && c->stride < 0 ? (c->vlmax - 1) * as : 0);
    win = (GUARD + align + span + GUARD + 63) & ~63ull;
  }
  p1_rec_t *r = p1_out_rec(REC_VST, (uint32_t)(win + 2 * vb + GUARD));
  uint8_t *d = p1_rec_data(r);
  const uint64_t rd = (h >> 20) & 1;
  r->meta[0] = (uint64_t)c->op | (uint64_t)c->sewl << 4 | (uint64_t)c->lmul << 8 | (uint64_t)c->vm << 12 |
               (uint64_t)c->nf << 16 | (uint64_t)c->ieewl << 20 | (uint64_t)c->idxkind << 24 | (uint64_t)c->paged << 28 |
               rd << 29 | (uint64_t)(kind & 7) << 32 | idx << 40;
  r->meta[1] = c->vstart | c->vl << 16 | c->vlmax << 32;
  r->meta[2] = base | win << 32;
  r->meta[3] = (uint64_t)c->stride;
  fill_a5(d + win, 2 * vb + GUARD);
  if (c->paged) {
    fill_a5(page0 + 4096 - w, w);
    fill_a5(page1, w);
    l0t[1] = 0;
    vst_flt.count = 0;
    vst_flt.vstart = vst_flt.tval = vst_flt.epc = ~0ull;
  } else {
    fill_a5(d, win);
  }
  load_mask(c, kind, vb >> c->sewl, idx);
  if (c->op == OP_VSUXEI || c->op == OP_VSOXEI) load_index(c);
  // whole-register and mask stores have their own length: vsNr.v ignores vl (vl = 1 here), vsm.v stores ceil(vl / 8)
  uint64_t avl = c->op == OP_VSR ? 1 : c->op == OP_VSM ? c->vl * 8 : c->vl;
  uint64_t got = cf_vsetvl(avl, CF_VTYPE(whole(c) ? CF_E8 : c->sewl, c->lmul));
  cf_fence();
  uint64_t va, flt = 0;
  stub_t fn = stub_of(c);
  if (c->paged) {
    sm_fn = fn;
    sm_a[0] = PG_VA + 4096 - w + base;
    sm_a[1] = (uint64_t)c->stride;
    sm_a[2] = 0;
    sm_a[3] = VA(d + win);
    sm_a[4] = rd;
    p1_csrw(satp, (8ull << 60) | (VA(root) >> 12));
    __asm__ volatile("sfence.vma" ::: "memory");
    cf_run_in(CF_PRIV_S, sm_body);
    p1_csrw(satp, 0);
    __asm__ volatile("sfence.vma" ::: "memory");
    va = sm_ret;
    flt = vst_flt.count | vst_flt.vstart << 8;
    r->meta[6] = vst_flt.tval - sm_a[0];
    p1_memcpy(d, page0 + 4096 - w, w);
    p1_memcpy(d + w, page1, w);
  } else {
    va = fn(VA(d + base), c->stride, c->vstart, VA(d + win), rd);
    cf_fence();
  }
  r->meta[4] = va | got << 32;
  r->meta[5] = flt;
  cf_fence();
  r->id = REC_VST | 0x10000;      // completed (a record without the flag belongs to a case that never finished)
}

// ---- case enumeration ----------------------------------------------------------------------------------------------------
static uint64_t vlmax_of(int sewl, int lmul) { return lmul == CF_MF2 ? (vb >> sewl) >> 1 : (vb >> sewl) << lmul; }
static uint64_t min64(uint64_t a, uint64_t b) { return a < b ? a : b; }

// vl choices of a restart at k: 0 = the full group; others end inside the register of k, just after k, in the middle
// of the next register, or one element short of the group.
static uint64_t vl_choice(uint64_t k, uint64_t epr, uint64_t vlmax, unsigned sel) {
  switch (sel % 4) {
    case 0: return k + 1;
    case 1: return min64(vlmax, (k / epr + 1) * epr + (epr + 1) / 2);
    case 2: return min64(vlmax, (k / epr + 1) * epr);
    default: return vlmax - 1 > k ? vlmax - 1 : vlmax;
  }
}

static const int LMULS[4] = {CF_M1, CF_M2, 2, 3};

// restart points inside register r of a group with epr elements per register: its first element, its second, one past
// its middle (r = 0: also vstart = 0, the control)
static int restart(uint64_t r, uint64_t epr, int m, uint64_t *k) {
  uint64_t off = m == 0 ? 0 : m == 1 ? 1 : epr / 2 + 1;
  if (off >= epr || (m == 2 && off == 1)) return 0;
  *k = r * epr + off;
  return 1;
}

static void unit_cases(void) {
  unsigned sel = 0;
  for (int s = 0; s < 4; s++) {
    const uint64_t epr = vb >> s;
    for (int l = 0; l < 4; l++)
      for (uint64_t r = 0; r < (1ull << l); r++)
        for (int m = 0; m < 3; m++)
          for (int vm = 1; vm >= 0; vm--) {
            uint64_t k;
            if (!restart(r, epr, m, &k)) continue;
            vcase_t c = {.op = OP_VSE, .sewl = s, .lmul = LMULS[l], .vm = vm, .nf = 1, .vstart = k,
                         .vlmax = vlmax_of(s, LMULS[l])};
            c.vl = c.vlmax;
            run_case(&c);
            if (s == 0 || s == 3 || m == 0) {
              c.vl = vl_choice(k, epr, c.vlmax, sel++);
              run_case(&c);
            }
          }
    for (int vm = 1; vm >= 0; vm--) {      // fractional LMUL
      vcase_t c = {.op = OP_VSE, .sewl = s, .lmul = CF_MF2, .vm = vm, .nf = 1, .vstart = 1, .vlmax = vlmax_of(s, CF_MF2)};
      if (c.vlmax < 2 || s == 3) continue;
      c.vl = c.vlmax;
      run_case(&c);
    }
  }
}

static void strided_indexed_cases(void) {
  unsigned sel = 0;
  for (int s = 0; s < 4; s++) {
    const uint64_t epr = vb >> s;
    const int64_t eb = 1ll << s;
    for (int l = 1; l < 4; l += 2)
      for (uint64_t r = 0; r < (1ull << l); r++)
        for (int vm = 1; vm >= 0; vm--) {
          uint64_t k;
          unsigned n = sel++, g = n >> 1;                   // g: same for the unmasked and the masked store
          if (!restart(r, epr, n % 3, &k) && !restart(r, epr, 0, &k)) continue;
          vcase_t c = {.op = OP_VSSE, .sewl = s, .lmul = LMULS[l], .vm = vm, .nf = 1, .vstart = k,
                       .vlmax = vlmax_of(s, LMULS[l])};
          c.vl = min64(c.vlmax, k + 2 * epr + 1);
          c.vl = min64(c.vl, k + 200);
          c.stride = g % 4 == 0 ? 2 * eb : g % 4 == 1 ? -eb : g % 4 == 2 ? 64 + eb : eb;
          if ((uint64_t)(c.stride < 0 ? -c.stride : c.stride) * c.vlmax > 4096) c.stride = c.stride < 0 ? -eb : eb;
          run_case(&c);
          if (g % 4 == 0) {
            c.stride = -c.stride;
            run_case(&c);
          }
          if (s == 0 && l == 3) continue;                   // EMUL(index) <= 8
          c.op = n % 3 == 0 ? OP_VSOXEI : OP_VSUXEI;
          c.stride = 0;
          // An index EEW below SEW is used only while the indices fit one register: with more, Ocelot reads the wrong
          // index register for every indexed store, at vstart = 0 too (a separate upstream defect, not tested here).
          c.ieewl = s == 0 ? 1 : s == 3 && l == 1 && (g & 1) ? 1 : s;
          if (c.ieewl == 1 && c.vlmax * (uint64_t)eb > 65536) c.ieewl = s;
          run_case(&c);
        }
  }
}

static void segment_cases(void) {
  static const uint8_t shape[][2] = {{2, 0}, {3, 0}, {4, 0}, {8, 0}, {2, 1}, {3, 1}, {4, 1}, {2, 2}};
  unsigned sel = 0;
  for (unsigned i = 0; i < sizeof(shape) / sizeof(shape[0]); i++)
    for (int s = 0; s < 4; s++) {
      const uint64_t epr = vb >> s;
      const int l = shape[i][1];
      for (uint64_t r = 0; r < (1ull << l); r++)
        for (int m = 0; m < 2; m++)
          for (int vm = 1; vm >= 0; vm--) {
            uint64_t k;
            unsigned n = sel++;
            if (!restart(r, epr, m, &k) || (s & 1 && !((n >> 1) & 1))) continue;
            vcase_t c = {.op = OP_VSSEG, .sewl = s, .lmul = LMULS[l], .vm = vm, .nf = shape[i][0], .vstart = k,
                         .vlmax = vlmax_of(s, LMULS[l])};
            c.vl = min64(n % 3 ? c.vlmax : vl_choice(k, epr, c.vlmax, n / 3), k + 100);
            run_case(&c);
            if (c.nf <= 3 && m == 0) {
              c.op = OP_VSSSEG;
              c.stride = (int64_t)(c.nf + 1) << s;
              run_case(&c);
              if (c.nf == 2) {                              // adjacent segments, descending
                c.stride = -((int64_t)c.nf << s);
                run_case(&c);
              }
            }
          }
    }
}

static void whole_mask_cases(void) {
  for (int l = 0; l < 4; l++)                              // vs1r / vs2r / vs4r / vs8r (EEW = 8)
    for (uint64_t r = 0; r < (1ull << l); r++)
      for (int m = 0; m < 3; m++) {
        uint64_t k;
        if (!restart(r, vb, m, &k)) continue;
        vcase_t c = {.op = OP_VSR, .vm = 1, .nf = 1 << l, .lmul = CF_M1, .vstart = k, .vl = vb << l, .vlmax = vb << l};
        run_case(&c);
      }
  for (int l = 0; l < 4; l++)
    for (int m = 0; m < 3; m++) {
      const uint64_t evl = vb >> (3 - l);
      uint64_t k = m == 0 ? 0 : m == 1 ? 1 : evl / 2 + 1;
      if (k >= evl) continue;
      vcase_t c = {.op = OP_VSM, .vm = 1, .nf = 1, .lmul = LMULS[l], .vstart = k, .vl = evl, .vlmax = vb};
      run_case(&c);
    }
}

// vstart >= vl: no element is stored, whatever register vstart names
static void empty_cases(void) {
  for (int s = 0; s < 4; s += 3)
    for (int l = 0; l < 4; l++) {
      const uint64_t epr = vb >> s, vlmax = vlmax_of(s, LMULS[l]);
      for (int vm = 1; vm >= 0; vm--)
        for (int q = 0; q < 5; q++) {
          vcase_t c = {.op = OP_VSE, .sewl = s, .lmul = LMULS[l], .vm = vm, .nf = 1, .vlmax = vlmax};
          c.vl = q == 0 ? 1 : q == 1 ? vlmax / 2 : q == 2 ? min64(epr + 1, vlmax - 1) : q == 3 ? 0 : 1;
          c.vstart = q == 1 ? c.vl : q == 2 ? min64(c.vl + 1, vlmax - 1) : vlmax - 1;
          if (q == 4) {
            if (l == 3 && s == 0) continue;
            c.op = OP_VSSE;
            c.stride = 2ll << s;
          }
          run_case(&c);
          if (q == 0 && l < 2) {
            c.op = OP_VSSEG;
            c.nf = 2;
            run_case(&c);
          }
        }
    }
}

// Restart by a store page fault at element `split`
static void paged_cases(void) {
  unsigned sel = 0;
  for (int s = 0; s < 4; s++) {
    const uint64_t epr = vb >> s;
    for (int l = 0; l < 4; l++)
      for (uint64_t r = 0; r < (1ull << l); r++)
        for (int vm = 1; vm >= 0; vm--) {
          uint64_t k;
          unsigned n = sel++;
          if (!restart(r, epr, n % 5 == 4 ? 2 : n % 5 == 2, &k) && !restart(r, epr, 0, &k)) continue;
          if (k == 0) k = 1 % vlmax_of(s, LMULS[l]);
          vcase_t c = {.op = OP_VSE, .sewl = s, .lmul = LMULS[l], .vm = vm, .nf = 1, .vstart = 0,
                       .vlmax = vlmax_of(s, LMULS[l]), .paged = 1, .split = (int64_t)k};
          c.vl = c.vlmax;
          run_case(&c);
          if (l == 3 && r & 1) {                       // strided over the boundary (vl bounded by the logged window)
            c.op = OP_VSSE;
            c.lmul = CF_M2;
            c.vlmax = c.vl = vlmax_of(s, CF_M2);
            c.split = (int64_t)(epr + (r > 4 ? 1 % epr : 0));
            c.stride = 2ll << s;
            run_case(&c);
          }
          if (l == 1) {
            c.op = OP_VSSEG;
            c.nf = 2 + (int)(n % 3);
            run_case(&c);
            c.op = OP_VSUXEI;
            c.nf = 1;
            c.ieewl = s ? s : 1;
            c.idxkind = 1;
            run_case(&c);
          }
        }
  }
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  cf_log_on = 0;
  vb = cf_vlenb();
  gen_bytes(srcbuf, 8 * vb, SEED_DATA);
  gen_bytes(followbuf, 2 * vb, SEED_FOLLOW);
  paging_init();
  __asm__ volatile("vl8re8.v v8, (%0)\n\tvl2re8.v v16, (%1)" ::"r"(srcbuf), "r"(followbuf) : "memory");
  // the paged cases run first: they are the short ones and the ones Linux depends on
  paged_cases();
  unit_cases();
  empty_cases();
  whole_mask_cases();
  segment_cases();
  strided_indexed_cases();
  // the source registers must be intact after all of it
  __asm__ volatile("vs8r.v v8, (%0)" ::"r"(idxbuf) : "memory");
  cf_fence();
  P1_CHECK(p1_memcmp(idxbuf, srcbuf, 8 * vb) == 0, "source registers changed");
  p1_rec_t *r = p1_out_rec(REC_VST_END, 0);
  r->meta[0] = n_cases;
  r->meta[1] = vst_first;
  r->meta[2] = vst_last;
  return p1_finish("cf_vstart");
}
