// Phase-2 CacheFlex bridge / ordering image (M-mode, bare addressing).
//   V-008 spm_cp from L1 hit / L2 hit / DRAM miss (non-destructive), V-009 spm_wb over cached copies,
//   V-011 faulting bridge PA (zero effect), V-012 squashed bridge (exception + mispredicted path),
//   V-021 spm_cp non-allocation / spm_wb write-around (DRAM-watch proof) + preserve-spill coherence, O-01..O-12 cross-domain ordering, SIM-T06 aliases.
#include "cf_rt.h"

#define CTL_EN CF_SPM_CTL_ENABLE_MASK
#define OWNER(o) ((uint64_t)(o) << CF_SPM_CTL_OWNER_ID_SHIFT)
#define PRESERVE CF_WAY_OPERAND_PRESERVE_MASK
#define WAY_OFF(w, s) ((uint64_t)(w) * CF_WAY_BYTES + (uint64_t)(s) * CF_LINE)
#define VA(p) ((uint64_t)(uintptr_t)(p))
#define DW_X 0x81900000ull     // cold DRAM lines outside the image (first 16 MiB), watched by the harness
#define DW_Y 0x81910040ull
#define CF_NOTE_DRAM_WATCH 0x2101

static uint8_t mem[64 * 64] __attribute__((aligned(4096)));            // regular lines A, B, ...
static uint8_t evict[65536] __attribute__((section(".noinit"), aligned(65536)));
static uint8_t backing[65536] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t tmp[256] __attribute__((aligned(64)));
static uint64_t vb;

static uint8_t *line(int i) { return mem + 64 * i; }
static void cfg(uint64_t ctl, uint64_t base, uint64_t bound) {
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, base);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, bound);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, ctl);
}
// write a line with regular stores and tell the model
static void wline(uint8_t *p, uint64_t salt) {
  cf_fill(tmp, 64, salt);
  volatile uint64_t *d = (volatile uint64_t *)p;
  for (int i = 0; i < 8; i++) d[i] = ((uint64_t *)tmp)[i];
  cf_poke_rec(VA(p), tmp, 64);
}
// evict a line from the L1 (8 lines of the same L1 set, 4 KiB stride) - it stays in L2.  The eviction lines
// sit at 32 KiB + i*4 KiB of a 64 KiB-aligned buffer: L2 sets 512 + i*64 + set(p), never set(p) itself.
static void l1_evict(uint8_t *p) {
  volatile uint64_t *e = (volatile uint64_t *)(evict + 32768 + (VA(p) & 0xFC0));
  uint64_t s = 0;
  for (int i = 0; i < 8; i++) s += e[i * 512];
  (void)s;
  cf_fence();
}
static void ldslot(uint64_t off) {          // read a 64 B slot region into the log (e8 loads of vlenb chunks)
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  for (uint64_t c = 0; c < CF_LINE; c += vb) cf_ld_v16(off + (c / vb) * vb, 0);
}
static void stslot(uint64_t off, uint64_t salt) {
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  for (uint64_t c = 0; c < CF_LINE; c += vb) {
    cf_fill(tmp, (uint32_t)vb, salt + c);
    CF_VLOAD(8, tmp);
    cf_st_v8(off + c, 0);
  }
}

// O-06: spm_wb(a -> A) whose very next instructions load all eight dwords of A. Bridges do not serialize the
// pipeline, so the loads issue while the bridge is in flight and first read the old line; the install replays
// them (LSU memory-ordering mini-exception), and the logged values - the record's destination line, compared with
// the model's coherent memory by the checker - must be the new line.
static void wb_then_load_now(uint64_t off, uint8_t *A) {
  static uint64_t got[8] __attribute__((aligned(64)));
  cf_op_t o = {0};
  o.word = CF_ENCODE_SPM_WB(CF_X_RS1, CF_X_RS2);
  o.kind = CF_K_WB;
  o.a0 = off;
  o.a1 = VA(A);
  o.a2_before = o.a2_after = CF_RD_SENTINEL;
  o.trap_count_before = cf_trap.count;
  register uint64_t a0 __asm__("a0") = off;
  register uint64_t a1 __asm__("a1") = VA(A);
  uint64_t d0, d1, d2, d3, d4, d5, d6, d7;
  __asm__ volatile(".word %[wb]\n\tld %0, 0(a1)\n\tld %1, 8(a1)\n\tld %2, 16(a1)\n\tld %3, 24(a1)\n\t"
                   "ld %4, 32(a1)\n\tld %5, 40(a1)\n\tld %6, 48(a1)\n\tld %7, 56(a1)"
                   : "=&r"(d0), "=&r"(d1), "=&r"(d2), "=&r"(d3), "=&r"(d4), "=&r"(d5), "=&r"(d6), "=&r"(d7),
                     "+r"(a0), "+r"(a1)
                   : [wb] "i"(CF_ENCODE_SPM_WB(CF_X_RS1, CF_X_RS2))
                   : "memory");
  got[0] = d0, got[1] = d1, got[2] = d2, got[3] = d3, got[4] = d4, got[5] = d5, got[6] = d6, got[7] = d7;
  o.line = (const uint8_t *)got;
  o.line_valid = 1;
  cf_log_op(&o);
}

// O-09: completion time (mcycle; csrr dispatches into an empty ROB, so each bracket waits for everything before
// it) of an spm_cp from a DRAM-cold line alone, of O9_N independent loads of unrelated L2-resident lines alone,
// and of the copy immediately followed by the same loads. A serializing bridge adds the two; here the loads run
// while the copy is in flight. The L1-miss / L2-hit load phase alone varies by about +-40 cycles from round to round
// (more than the whole bridge), so the overlap is judged on the totals of O9_ROUNDS interleaved rounds.
#define O9_ROUNDS 8
#define O9_N 8
#define O9_B(i) line(40 + (i))
#define O9_LOADS                                                                                         \
  "ld t0, 0(%[b])\n\tld t1, 64(%[b])\n\tld t2, 128(%[b])\n\tld t3, 192(%[b])\n\tld t4, 256(%[b])\n\t" \
  "ld t5, 320(%[b])\n\tld t6, 384(%[b])\n\tld a2, 448(%[b])\n\t"                                       \
  "add t0, t0, t1\n\tadd t2, t2, t3\n\tadd t4, t4, t5\n\tadd t6, t6, a2\n\tadd t0, t0, t2\n\t"         \
  "add t4, t4, t6\n\tadd %[s], t0, t4\n\t"
static void o9_prepare(uint8_t *A) {
  cf_l2_flush_line(VA(A));                            // the copy source is an outer Get
  for (int i = 0; i < O9_N; i++) l1_evict(O9_B(i));   // the loads are L1 misses / L2 hits
}
static void o9_log_cp(uint8_t *A, uint64_t off) {
  cf_op_t o = {0};
  o.word = CF_ENCODE_SPM_CP(CF_X_RS1, CF_X_RS2);
  o.kind = CF_K_CP;
  o.a0 = VA(A);
  o.a1 = off;
  o.a2_before = o.a2_after = CF_RD_SENTINEL;
  o.trap_count_before = cf_trap.count;
  cf_log_op(&o);
}
static uint64_t __attribute__((noinline)) o9_cp(uint8_t *A, uint64_t off) {
  o9_prepare(A);
  register uint64_t a0 __asm__("a0") = VA(A);
  register uint64_t a1 __asm__("a1") = off;
  uint64_t c0 = p1_rdcycle();
  __asm__ volatile(".word %[cp]" : "+r"(a0), "+r"(a1) : [cp] "i"(CF_ENCODE_SPM_CP(CF_X_RS1, CF_X_RS2)) : "memory");
  uint64_t c1 = p1_rdcycle();
  o9_log_cp(A, off);
  return c1 - c0;
}
static uint64_t __attribute__((noinline)) o9_loads(uint8_t *A, uint64_t *sum) {
  o9_prepare(A);
  uint64_t s;
  uint64_t c0 = p1_rdcycle();
  __asm__ volatile(O9_LOADS : [s] "=r"(s) : [b] "r"(O9_B(0)) : "t0", "t1", "t2", "t3", "t4", "t5", "t6", "a2",
                   "memory");
  uint64_t c1 = p1_rdcycle();
  *sum = s;
  return c1 - c0;
}
static uint64_t __attribute__((noinline)) o9_cp_loads(uint8_t *A, uint64_t off, uint64_t *sum) {
  o9_prepare(A);
  register uint64_t a0 __asm__("a0") = VA(A);
  register uint64_t a1 __asm__("a1") = off;
  uint64_t s;
  uint64_t c0 = p1_rdcycle();
  __asm__ volatile(".word %[cp]\n\t" O9_LOADS
                   : [s] "=r"(s), "+r"(a0), "+r"(a1)
                   : [cp] "i"(CF_ENCODE_SPM_CP(CF_X_RS1, CF_X_RS2)), [b] "r"(O9_B(0))
                   : "t0", "t1", "t2", "t3", "t4", "t5", "t6", "a2", "memory");
  uint64_t c1 = p1_rdcycle();
  o9_log_cp(A, off);
  *sum = s;
  return c1 - c0;
}

static void v008(void) {
  cf_case("V-008/cp_l1_hit");
  wline(line(0), 0x800);
  cf_spm_cp(VA(line(0)), WAY_OFF(1, 0), 0);
  ldslot(WAY_OFF(1, 0));
  cf_obs(VA(line(0)), 64);                            // source unchanged (non-destructive)
  cf_case("V-008/cp_l2_hit");
  wline(line(1), 0x801);
  l1_evict(line(1));
  cf_spm_cp(VA(line(1)), WAY_OFF(1, 1), 0);
  ldslot(WAY_OFF(1, 1));
  cf_obs(VA(line(1)), 64);
  cf_case("V-008/cp_dram_miss");
  wline(line(2), 0x802);
  cf_l2_flush_line(VA(line(2)));
  cf_spm_cp(VA(line(2)), WAY_OFF(1, 2), 0);
  ldslot(WAY_OFF(1, 2));
  cf_obs(VA(line(2)), 64);
}

static void v009(void) {
  cf_case("V-009/wb_over_l1_dirty");
  stslot(WAY_OFF(1, 10), 0x900);
  wline(line(3), 0x901);                              // dirty in L1
  cf_spm_wb(WAY_OFF(1, 10), VA(line(3)), 1);
  cf_case("V-009/wb_over_l2_copy");
  wline(line(4), 0x902);
  l1_evict(line(4));
  cf_spm_wb(WAY_OFF(1, 10), VA(line(4)), 1);
  cf_case("V-009/wb_uncached");
  wline(line(5), 0x903);
  cf_l2_flush_line(VA(line(5)));
  cf_spm_wb(WAY_OFF(1, 10), VA(line(5)), 1);
  cf_obs(VA(line(5)), 64);
}

static void v011(void) {
  cf_case("V-011/faulting_pa_zero_effect");
  stslot(WAY_OFF(1, 11), 0xB00);
  cf_spm_cp(0x10000000ull, WAY_OFF(1, 11), 0);       // not DRAM -> BACKING_PMP_WRAP(pa), slot unchanged
  cf_spm_cp(0x90000000ull, WAY_OFF(1, 11), 0);       // beyond the 256 MiB DRAM
  ldslot(WAY_OFF(1, 11));
  cf_spm_wb(WAY_OFF(1, 11), 0x2000000ull, 0);        // CLINT (not memory)
  cf_spm_wb(WAY_OFF(1, 11), 0x0ull, 0);
}

static void v012(void) {
  cf_case("V-012/exception_squash");
  stslot(WAY_OFF(1, 12), 0xC00);
  wline(line(6), 0xC01);
  // an older faulting load squashes the younger spm_wb / spm_cp: resume after them
  uint64_t bad = 0x90001000ull;                       // unmapped -> load access fault
  register uint64_t a0 __asm__("a0") = WAY_OFF(1, 12);
  register uint64_t a1 __asm__("a1") = VA(line(6));
  register uint64_t a2 __asm__("a2") = bad;
  uint64_t t0 = cf_trap.count;
  __asm__ volatile(
      "la t0, 1f\n\t"
      "sd t0, %[res]\n\t"
      "ld t1, 0(a2)\n\t"
      ".word %[wb]\n\t"
      ".word %[cp]\n\t"
      "1:\n\t"
      : "+r"(a0), "+r"(a1), "+r"(a2)
      : [res] "m"(cf_trap_resume), [wb] "i"(CF_ENCODE_SPM_WB(CF_X_RS1, CF_X_RS2)),
        [cp] "i"(CF_ENCODE_SPM_CP(CF_X_RS2, CF_X_RS1))
      : "t0", "t1", "memory");
  P1_CHECK(cf_trap.count == t0 + 1 && cf_trap.cause == 5, "squash load fault cause %lx", cf_trap.cause);
  cf_obs(VA(line(6)), 64);                            // destination untouched
  ldslot(WAY_OFF(1, 12));
  cf_case("V-012/mispredict_squash");
  // the branch is trained to execute the bridge (to scratch line 8); on the last iterations it falls through,
  // so the predicted (wrong) path holds an spm_wb to line 7, which must never become visible
  wline(line(7), 0xC02);
  static volatile uint64_t dst[24];
  static volatile int flag[24];
  for (int i = 0; i < 24; i++) {
    flag[i] = i < 20;
    dst[i] = i < 20 ? VA(line(8)) : VA(line(7));
  }
  for (int i = 0; i < 24; i++)
    if (flag[i]) cf_spm_wb(WAY_OFF(1, 12), dst[i], 0);
  cf_obs(VA(line(7)), 64);
  cf_obs(VA(line(8)), 64);
  ldslot(WAY_OFF(1, 12));
}

static void v021(void) {
  cf_case("V-021/cp_non_allocating");
  // Outer-memory proof (harness +cf_dram_watch on DW_X / DW_Y, scripts/p2catalog.py; cfcheck.py compares the
  // logged AXI transaction counts with the CF_NOTE_DRAM_WATCH expectations):
  //   DW_X: store (write-allocate miss: 1 read), L2 flush (1 write) -> cold line with known data; spm_cp reads it
  //         around the L2 (read 2); the normal read afterwards must miss the L2 again (read 3): the copy allocated
  //         no normal L2 way, hence evicted none.  An allocating copy would leave reads == 2.
  //   DW_Y: spm_wb of a cold line writes around the L2 (1 write); the normal read afterwards misses (1 read).
  wline((uint8_t *)(uintptr_t)DW_X, 0x2108);
  cf_l2_flush_line(DW_X);
  cf_spm_cp(DW_X, WAY_OFF(1, 9), 0);
  ldslot(WAY_OFF(1, 9));
  cf_obs(DW_X, 64);
  cf_note(CF_NOTE_DRAM_WATCH, DW_X, 3, 1);
  cf_case("V-021/wb_write_around");
  stslot(WAY_OFF(1, 10), 0x2109);
  cf_spm_wb(WAY_OFF(1, 10), DW_Y, 1);
  cf_obs(DW_Y, 64);
  cf_note(CF_NOTE_DRAM_WATCH, DW_Y, 1, 1);
  cf_case("V-021/preserve_spill_coherence");
  uint64_t ptr = VA(backing);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, ptr);
  cf_spm_allocate(0x04);
  stslot(WAY_OFF(2, 0), 0x2200);
  stslot(WAY_OFF(2, 5), 0x2201);
  volatile uint64_t *b = (volatile uint64_t *)backing;
  b[0] = 1;                                          // stale dirty copy in L1
  b[5 * 8] = 2;
  l1_evict(backing + 5 * 64);                        // stale dirty copy in L2
  cf_poke_rec(ptr, (const void *)backing, 64);
  cf_poke_rec(ptr + 5 * 64, (const void *)(backing + 5 * 64), 64);
  P1_CHECK(cf_spm_deallocate(0x04 | PRESERVE) == 0x02, "preserve dealloc");
  cf_obs(ptr, 64);                                   // normal reads see the spilled (newest) data
  cf_obs(ptr + 5 * 64, 64);
}

static void ordering(void) {
  cf_case("O-01/store_then_cp");
  wline(line(10), 0x101);
  ((volatile uint64_t *)line(10))[3] = 0x0101010101010101ull;   // youngest store right before the copy
  uint64_t o1 = 0x0101010101010101ull;
  cf_poke_rec(VA(line(10)) + 24, &o1, 8);
  cf_spm_cp(VA(line(10)), WAY_OFF(1, 20), 1);
  ldslot(WAY_OFF(1, 20));
  cf_case("O-02/cp_then_ld");
  wline(line(11), 0x102);
  cf_spm_cp(VA(line(11)), WAY_OFF(1, 21), 0);
  cf_ld_v16(WAY_OFF(1, 21), 0);
  cf_case("O-03/cp_then_st");
  wline(line(12), 0x103);
  cf_fill(tmp, (uint32_t)vb, 0x1031);
  CF_VLOAD(8, tmp);
  cf_spm_cp(VA(line(12)), WAY_OFF(1, 22), 0);
  cf_st_v8(WAY_OFF(1, 22), 0);
  ldslot(WAY_OFF(1, 22));
  cf_case("O-04/older_load_then_cp");
  wline(line(13), 0x104);
  stslot(WAY_OFF(1, 23), 0x1041);
  {
    register uint64_t a0 __asm__("a0") = VA(line(13));
    register uint64_t a1 __asm__("a1") = WAY_OFF(1, 23);
    register uint64_t a2 __asm__("a2") = 0x90001000ull;
    __asm__ volatile("la t0, 1f\n\tsd t0, %[res]\n\tld t1, 0(a2)\n\t.word %[cp]\n\t1:\n\t"
                     : "+r"(a0), "+r"(a1), "+r"(a2)
                     : [res] "m"(cf_trap_resume), [cp] "i"(CF_ENCODE_SPM_CP(CF_X_RS1, CF_X_RS2))
                     : "t0", "t1", "memory");
  }
  ldslot(WAY_OFF(1, 23));                            // the older faulting load gated the copy: unchanged
  volatile uint64_t *ol = (volatile uint64_t *)line(13);
  uint64_t before = ol[0];
  cf_spm_cp(VA(line(13)), WAY_OFF(1, 23), 0);
  P1_CHECK(ol[0] == before, "older load value");
  ldslot(WAY_OFF(1, 23));
  cf_case("O-05/st_then_wb");
  stslot(WAY_OFF(1, 24), 0x105);
  cf_spm_wb(WAY_OFF(1, 24), VA(line(14)), 1);
  cf_case("O-06/wb_then_load");
  stslot(WAY_OFF(1, 25), 0x106);
  wline(line(15), 0x1061);
  cf_spm_wb(WAY_OFF(1, 25), VA(line(15)), 0);
  cf_obs(VA(line(15)), 64);
  cf_case("O-06/wb_then_immediate_loads");
  stslot(WAY_OFF(1, 37), 0x1062);
  wline(line(29), 0x1063);                            // A dirty in L1: the loads hit the old line first
  wb_then_load_now(WAY_OFF(1, 37), line(29));
  cf_obs(VA(line(29)), 64);
  cf_case("O-07/wb_then_store");
  stslot(WAY_OFF(1, 26), 0x107);
  cf_spm_wb(WAY_OFF(1, 26), VA(line(16)), 0);
  ((volatile uint32_t *)line(16))[5] = 0x07070707u;
  uint32_t o7 = 0x07070707u;
  cf_poke_rec(VA(line(16)) + 20, &o7, 4);
  cf_obs(VA(line(16)), 64);
  cf_case("O-08/wb_then_spm_st");
  stslot(WAY_OFF(1, 27), 0x108);
  cf_fill(tmp, (uint32_t)vb, 0x1081);
  CF_VLOAD(8, tmp);
  cf_spm_wb(WAY_OFF(1, 27), VA(line(17)), 0);
  cf_st_v8(WAY_OFF(1, 27), 0);
  cf_obs(VA(line(17)), 64);                           // captured before the overwrite
  ldslot(WAY_OFF(1, 27));
  cf_case("O-09/unrelated_progress");
  stslot(WAY_OFF(1, 28), 0x109);
  wline(line(18), 0x1091);
  volatile uint64_t *u = (volatile uint64_t *)line(19);
  uint64_t c0 = p1_rdcycle();
  cf_spm_wb(WAY_OFF(1, 28), VA(line(18)), 0);
  for (int i = 0; i < 8; i++) u[i] = 0x900 + i;      // unrelated (b, B) traffic
  cf_spm_cp(VA(line(18)), WAY_OFF(1, 29), 0);
  uint64_t c1 = p1_rdcycle();
  int bad = 0;
  for (int i = 0; i < 8; i++) bad += u[i] != 0x900u + i;
  P1_CHECK(bad == 0, "unrelated traffic");
  cf_note(0x09, c1 - c0, 0, 0);
  ldslot(WAY_OFF(1, 29));
  cf_case("O-09/loads_overlap_bridge");
  wline(line(30), 0x1092);
  for (int i = 0; i < O9_N; i++) wline(O9_B(i), 0x1093 + i);
  uint64_t want = 0;
  for (int i = 0; i < O9_N; i++) want += *(volatile uint64_t *)O9_B(i);
  uint64_t tb = 0, tl = 0, tbl = 0, s1 = 0, s2 = 0, badv = 0;
  for (int it = 0; it <= O9_ROUNDS; it++) {           // round 0 warms the I$ / branch state and is not measured
    uint64_t b = o9_cp(line(30), WAY_OFF(1, 38));
    uint64_t l = o9_loads(line(30), &s1);
    uint64_t bl = o9_cp_loads(line(30), WAY_OFF(1, 38), &s2);
    badv += (s1 != want) + (s2 != want);
    if (it == 0) continue;
    cf_note(0x0109, b, l, bl);                        // one note per measured round
    tb += b;
    tl += l;
    tbl += bl;
  }
  P1_CHECK(badv == 0, "O-09 unrelated load values");
  P1_CHECK(tl >= 32 * O9_ROUNDS, "O-09 the unrelated loads are L1 misses (measurable)");
  const uint64_t shorter = tb < tl ? tb : tl;          // hidden = tb + tl - tbl must be >= half of the shorter
  P1_CHECK(tbl <= tb + tl && 2 * (tb + tl - tbl) >= shorter, "O-09 unrelated loads overlap the bridge");
  ldslot(WAY_OFF(1, 38));
  cf_case("O-10/bridge_then_fence_ecall");
  stslot(WAY_OFF(1, 30), 0x110);
  cf_spm_wb(WAY_OFF(1, 30), VA(line(20)), 0);
  __asm__ volatile("fence rw, rw\n\t.word 0x0000100f" ::: "memory");   // fence.i
  cf_obs(VA(line(20)), 64);
  cf_case("O-11/faulting_bridge_zero_effect");
  stslot(WAY_OFF(1, 31), 0x111);
  wline(line(21), 0x1111);
  cf_spm_cp(VA(line(21)) + 0x30000000ull, WAY_OFF(1, 31), 0);   // beyond DRAM: faults before any beat
  ldslot(WAY_OFF(1, 31));
  cf_spm_wb(WAY_OFF(1, 31), 0x30000000ull, 0);
  cf_obs(VA(line(21)), 64);
  cf_case("O-12/back_to_back_mixed_latency");
  wline(line(22), 0x1121);                            // L1 hit
  wline(line(23), 0x1122);
  cf_l2_flush_line(VA(line(23)));                     // DRAM
  wline(line(24), 0x1123);
  l1_evict(line(24));                                 // L2
  cf_spm_cp(VA(line(23)), WAY_OFF(1, 32), 0);
  cf_spm_cp(VA(line(22)), WAY_OFF(1, 33), 0);
  cf_spm_cp(VA(line(24)), WAY_OFF(1, 34), 0);
  cf_spm_wb(WAY_OFF(1, 32), VA(line(25)), 0);
  cf_spm_wb(WAY_OFF(1, 33), VA(line(26)), 0);
  cf_spm_wb(WAY_OFF(1, 34), VA(line(27)), 0);
  cf_obs(VA(line(25)), 3 * 64);
  cf_case("SIM-T06/alias_hazards");
  wline(line(28), 0x1131);
  cf_spm_cp(VA(line(28)), WAY_OFF(1, 35), 0);
  cf_spm_wb(WAY_OFF(1, 35), VA(line(28)), 0);         // same regular line as source and destination
  stslot(WAY_OFF(1, 35), 0x1132);
  cf_spm_wb(WAY_OFF(1, 35), VA(line(28)), 0);
  cf_spm_cp(VA(line(28)), WAY_OFF(1, 36), 0);
  ldslot(WAY_OFF(1, 36));
  cf_obs(VA(line(28)), 64);
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  vb = cf_vlenb();
  p1_printf("[cf] cf_bridge VLEN=%d vlenb=%lu\n", VLEN_BITS, vb);
  cf_trap_fatal = 0;
  cfg(CTL_EN | OWNER(1), 0, 8 * CF_WAY_BYTES);
  cf_spm_allocate(0x02);
  v008();
  v009();
  v011();
  v012();
  v021();
  ordering();
  cf_spm_deallocate(0x02);
  cf_trap_fatal = 1;
  cf_end();
  return p1_finish("cf_bridge");
}
