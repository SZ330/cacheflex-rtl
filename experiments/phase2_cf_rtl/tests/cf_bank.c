// Phase-2 V-015: normal-cache vs SPM read bank contention.
//
// Port architecture (contracts/l2_topology_adr.md D1/D5, BankedStore.scala): the SPM port is a full-row (64 B, all
// sub-banks) BankedStore port at the LOWEST priority - it is granted only in a cycle where no normal port (sinkC,
// sourceC, sinkD, sourceD) uses any sub-bank, so normal traffic never waits for the SPM, and the SPM port is
// starvation-free because normal traffic is finite.  The image streams spm_ld (one vector register per op: LMUL > 1
// traps illegal_instruction, ISA_ABI §1; every slot of one SPM way) while the out-of-order core keeps L1-missing /
// L2-hitting normal loads of a 128 KiB working set in flight:
//   V-015/fill        one SPM way filled from a DRAM pattern with spm_cp (bridges ordered before the spm_ld, O-02)
//   V-015/spm_alone   the spm_ld stream without normal traffic (reference cycles)
//   V-015/contention  the same stream interleaved with two normal L2-hit loads per spm_ld (per 64 B read when
//                     vlenb > 64)
// Checks: every spm_ld returns the way's bytes, every normal load its value (no corruption either side), no deadlock
// (cycle / stall watchdogs), and the SPM port lost arbitration cycles to the normal ports (SpmEngine
// cnt_bank_stalls > 0: contention was exercised; catalog expect_counters, scripts/cfcheck.py).  The bulk operations
// are not logged per instruction (the image's self-checks are the oracle of this case); the SPM way's contents are
// re-checked with logged spm_ld for the architectural model at the end.
#include "cf_rt.h"

#define WAY CF_WAY_BYTES                      // SPM bytes streamed per pass (one way)
#define NB_BYTES (128u * 1024u)                // normal working set: > L1D, L2-resident (6 normal ways left)
#define CF_NOTE_BANK 0x2102                    // (cycles spm_alone, cycles contention, normal loads)

static uint8_t pat[WAY] __attribute__((aligned(64)));
static uint8_t res[WAY] __attribute__((aligned(64)));
static uint64_t nb[NB_BYTES / 8] __attribute__((aligned(64)));

static inline void raw_spm_cp(uint64_t va, uint64_t off) {
  register uint64_t a0 __asm__("a0") = va;
  register uint64_t a1 __asm__("a1") = off;
  __asm__ volatile(".word %2" : "+r"(a0), "+r"(a1) : "i"(CF_ENCODE_SPM_CP(10, 11)) : "memory");
}

// spm_ld v8 (LMUL=1, vl = vlenb bytes) from SPM offset off, then v8 to dst
static inline void raw_spm_ld(uint64_t off, uint8_t *dst) {
  register uint64_t a0 __asm__("a0") = off;
  __asm__ volatile(".word %1\n\tvs1r.v v8, (%2)" : "+r"(a0) : "i"(CF_ENCODE_SPM_LD(8, 10, 1)), "r"(dst) : "memory");
}

// normal loads interleaved per spm_ld: two per op, two per 64 B read once vlenb > 64
static uint64_t per_op(uint64_t vb) { return 2 * (vb > 64 ? vb / 64 : 1); }

// one pass over the SPM way; with `normal`, per_op(vb) L1-missing normal loads after every spm_ld
static uint64_t pass(uint64_t base, uint64_t vb, int normal, uint64_t *sum) {
  const uint64_t per = per_op(vb), words = NB_BYTES / 8;
  uint64_t s = 0, k = 0;
  uint64_t c0 = p1_rdcycle();
  for (uint64_t off = 0; off < WAY; off += vb) {
    raw_spm_ld(base + off, res + off);
    if (normal)
      for (uint64_t l = 0; l < per; l++, k++) s += nb[(k * 8 * 37) % words];   // 37 lines apart
  }
  __asm__ volatile("fence rw, rw" ::: "memory");
  uint64_t c1 = p1_rdcycle();
  *sum = s;
  return c1 - c0;
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  const uint64_t vb = cf_vlenb(), base = WAY;                 // way 1
  const uint64_t nloads = (WAY / vb) * per_op(vb);
  p1_printf("[cf] bank VLEN=%d vlenb=%lu: %lu spm_ld per pass, %lu normal loads per contention pass\n", VLEN_BITS, vb,
            WAY / vb, nloads);

  cf_case("V-015/fill");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, 0);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, 8 * CF_WAY_BYTES);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, CF_SPM_CTL_ENABLE_MASK | (3ull << CF_SPM_CTL_OWNER_ID_SHIFT));
  uint64_t act = cf_spm_allocate(0x06);
  P1_CHECK(act == 0x06, "allocate rd=%lx", act);
  cf_fill(pat, WAY, 0xB4E1);
  for (uint64_t i = 0; i < NB_BYTES / 8; i++) nb[i] = cf_rand();
  cf_fence();
  for (uint64_t off = 0; off < WAY; off += 64) raw_spm_cp((uint64_t)(uintptr_t)(pat + off), base + off);
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));

  cf_case("V-015/spm_alone");
  uint64_t s0 = 0, s1 = 0, s2 = 0;
  __builtin_memset(res, 0, WAY);
  uint64_t c_alone = pass(base, vb, 0, &s0);
  P1_CHECK(p1_memcmp(res, pat, WAY) == 0, "spm_alone: spm_ld data differs from the way's contents");

  cf_case("V-015/contention");
  pass(base, vb, 1, &s1);                                      // warm: working set into L2, out of L1
  __builtin_memset(res, 0, WAY);
  uint64_t c_cont = pass(base, vb, 1, &s2);
  P1_CHECK(p1_memcmp(res, pat, WAY) == 0, "contention: spm_ld data differs from the way's contents");
  uint64_t want = 0;
  for (uint64_t k = 0; k < nloads; k++) want += nb[(k * 8 * 37) % (NB_BYTES / 8)];
  P1_CHECK(s1 == want && s2 == want, "contention: normal loads %lx/%lx != %lx", s1, s2, want);
  cf_note(CF_NOTE_BANK, c_alone, c_cont, nloads);
  p1_printf("[cf] bank cycles spm_alone=%lu contention=%lu (normal loads %lu)\n", c_alone, c_cont, nloads);

  cf_case("V-015/model_check");
  // a logged spm_st -> spm_ld roundtrip in the streamed way (architectural model replay)
  CF_VLOAD(8, pat);
  cf_st_v8(base, 0);
  cf_ld_v16(base, 0);
  CF_VSAVE(16, cf_vbuf[2]);
  P1_CHECK(p1_memcmp(cf_vbuf[2], pat, vb) == 0, "model_check: spm_st/spm_ld roundtrip");
  act = cf_spm_deallocate(0x06);
  P1_CHECK(act == 0, "dealloc rd=%lx", act);
  cf_end();
  return p1_finish("cf_bank");
}
