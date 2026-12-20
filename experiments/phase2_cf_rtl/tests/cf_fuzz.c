// Phase-2 CacheFlex seeded randomized differential image (cf_fuzz).
//   V-025 random alloc/dealloc/cp/wb/ld/st streams (masks, tails, vstart, SEW, illegal operands) + cache hammer
//         + machine-timer IRQ preemption, replayed identically on the sequential oracle;
//   V-014 variable latency / backpressure (DRAM misses, L2 conflicts and IRQs interleaved with SPM traffic);
//   V-024 concurrent normal misses / tohost polling vs the SPM engine, and (odd seeds) Sv39 bridges through a
//         4 KiB-page mapping with BOOM PTW / vector-LSU traffic (bridge TLB misses + sfence.vma).
// Seeds: CF_FUZZ_SEEDS (from the catalog); every op is logged and compared by scripts/cfcheck.py.
#include "cf_rt.h"

#ifndef CF_FUZZ_OPS
#define CF_FUZZ_OPS 160
#endif
#ifndef CF_FUZZ_SEED0
#define CF_FUZZ_SEED0 0xC0FFEE01ull
#endif
#define CF_FUZZ_NSEEDS 2

#define CTL_EN CF_SPM_CTL_ENABLE_MASK
#define OWNER(o) ((uint64_t)(o) << CF_SPM_CTL_OWNER_ID_SHIFT)
#define PRESERVE CF_WAY_OPERAND_PRESERVE_MASK
#define VA(p) ((uint64_t)(uintptr_t)(p))
#define REG_BYTES (32 * 1024)          // bridge source/destination region (32 KiB = 8 pages)
#define HAM_BYTES (256 * 1024)         // cache hammer region (normal misses, L2 conflicts)

static uint8_t region[REG_BYTES] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t hammer[HAM_BYTES] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t shadow[1024];
static uint8_t backing[8 * 65536] __attribute__((section(".noinit"), aligned(4096)));   // spill of up to 8 ways
static uint64_t root[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l1t[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l0t[512] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t tmp[3][256] __attribute__((aligned(64)));
static uint64_t vb, active, va_base;
static int vm_on;

static uint64_t rnd(uint64_t n) { return cf_rand() % n; }

static void hammer_step(void) {   // 2 random normal accesses, checked against a shadow at the end
  volatile uint64_t *h = (volatile uint64_t *)hammer;
  for (int k = 0; k < 2; k++) {
    uint64_t i = rnd(1024), line = i * (HAM_BYTES / 1024 / 8);
    if (cf_rand() & 1) {
      uint64_t v = cf_rand();
      h[line] = v;
      shadow[i] = v;
    } else if (h[line] != shadow[i]) {
      P1_CHECK(0, "hammer line %lu corrupted", i);
    }
  }
}

static uint64_t rand_way_off(void) {   // an offset inside an active way (mostly), vlenb-aligned
  uint64_t w = rnd(8);
  if (active && (cf_rand() % 16)) {
    do w = rnd(8); while (!((active >> w) & 1));
  }
  uint64_t off = w * CF_WAY_BYTES + rnd(CF_WAY_BYTES / vb) * vb;
  if (cf_rand() % 32 == 0) off += 8;   // misaligned
  return off;
}

static void vec_op(int st) {
  static const uint64_t sews[4] = {CF_E8, CF_E16, CF_E32, CF_E64};
  uint64_t sew = sews[rnd(4)], lmul = (sew != CF_E64 && rnd(4) == 0) ? CF_MF2 : CF_M1;
  uint64_t vt = CF_VTYPE(sew, lmul) | ((cf_rand() & 1) ? 0 : 0);   // tu/mu: deterministic tails
  uint64_t vlmax = cf_vsetvl(~0ull, vt);
  uint64_t avl = rnd(4) ? vlmax : rnd(vlmax + 1);
  cf_fill(tmp[0], (uint32_t)vb, cf_rand());
  cf_fill(tmp[1], (uint32_t)vb, cf_rand());
  cf_fill(tmp[2], (uint32_t)vb, cf_rand());
  CF_VLOAD(8, tmp[0]);
  CF_VLOAD(16, tmp[1]);
  CF_VLOAD(0, tmp[2]);
  uint64_t vl = cf_vsetvl(avl, vt);
  uint64_t vs = (rnd(4) == 0 && vl) ? rnd(vl + 1) : 0;
  uint64_t off = rand_way_off();
  int m = rnd(3) == 0;
  if (st) {
    if (m) cf_st_v8_m(off, vs); else cf_st_v8(off, vs);
  } else {
    if (m) cf_ld_v16_m(off, vs); else cf_ld_v16(off, vs);
  }
}

static void bridge(int wb) {
  uint64_t lo = rnd(REG_BYTES / 64) * 64;
  uint64_t va = (vm_on ? va_base : VA(region)) + lo;
  if (cf_rand() % 32 == 0) va += 16;                 // misaligned
  uint64_t off = rand_way_off() & ~63ull;
  if (cf_rand() % 32 == 0) off += 64 * (cf_rand() & 1) + 32;
  if (wb) cf_spm_wb(off, va, (va & 63) == 0);
  else cf_spm_cp(va, off, 0);
}

static void region_store(void) {   // occasional regular store into the bridge region (told to the model)
  uint64_t lo = rnd(REG_BYTES / 8) * 8, v = cf_rand();
  ((volatile uint64_t *)region)[lo / 8] = v;
  cf_poke_rec(VA(region) + lo, &v, 8);
}

static void mgmt(void) {
  uint64_t r = rnd(10);
  if (r < 4) {                                      // allocate (mostly legal)
    uint64_t w = 1ull << rnd(8);
    if (rnd(8) == 0) w |= 1ull << rnd(8);
    uint64_t rd = cf_spm_allocate(rnd(16) ? w : (w | 0x100));
    if (rd != CF_RD_SENTINEL) active = rd;
  } else if (r < 7 && active) {                     // deallocate one active way (discard or preserve)
    uint64_t w;
    do w = 1ull << rnd(8); while (!(active & w));
    uint64_t rd = cf_spm_deallocate(w | (rnd(3) == 0 ? PRESERVE : 0));
    if (rd != CF_RD_SENTINEL) active = rd;
  } else if (r < 8) {                               // owner switch
    cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, CTL_EN | OWNER(1 + rnd(2)));
  } else if (r < 9) {                               // window change
    uint64_t base = rnd(4) * CF_WAY_BYTES;
    cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, rnd(4) ? 0 : base);
    cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, rnd(4) ? 8 * CF_WAY_BYTES : base + 4 * CF_WAY_BYTES);
  } else {
    cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);
    cf_csr_x0(CF_CSRRS, CF_CSR_SPM_STATUS);
  }
}

static void stream(void) {
  for (int i = 0; i < CF_FUZZ_OPS; i++) {
    uint64_t r = rnd(100);
    if (r < 14) mgmt();
    else if (r < 40) vec_op(1);
    else if (r < 62) vec_op(0);
    else if (r < 76) bridge(0);
    else if (r < 88) bridge(1);
    else if (r < 92 && !vm_on) region_store();
    else if (r < 94 && vm_on) cf_sfence_all();
    else cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);
    hammer_step();
    if ((i & 15) == 0) p1_set_progress(p1_progress + 1);   // tohost-adjacent traffic
  }
  // drain: every active way is released (preserve on the first, discard on the rest)
  if (active) {
    uint64_t rd = cf_spm_deallocate(active | PRESERVE);
    if (rd != CF_RD_SENTINEL) active = rd;
  }
}

static void s_stream(void) { stream(); }

static void build_vm(void) {
  for (int i = 0; i < 512; i++) root[i] = l1t[i] = l0t[i] = 0;
  root[2] = (0x80000000ull >> 12) << 10 | 0xEF;      // identity gigapage V R W X G A D
  root[1] = (VA(l1t) >> 12) << 10 | 1;
  l1t[0] = (VA(l0t) >> 12) << 10 | 1;
  for (int k = 0; k < REG_BYTES / 4096; k++)         // VA 0x40000000 + k*4K -> region page (reverse order)
    l0t[k] = ((VA(region) + (uint64_t)(REG_BYTES / 4096 - 1 - k) * 4096) >> 12) << 10 | 0xC7;
  cf_fence();
  cf_poke_rec(VA(root), root, 4096);
  cf_poke_rec(VA(l1t), l1t, 4096);
  cf_poke_rec(VA(l0t), l0t, 4096);
  va_base = 0x40000000ull;
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  vb = cf_vlenb();
  p1_printf("[cf] cf_fuzz VLEN=%d vlenb=%lu ops=%d seeds=%d\n", VLEN_BITS, vb, CF_FUZZ_OPS, CF_FUZZ_NSEEDS);
  cf_trap_fatal = 0;
  cf_srand(0x5EED0000ull ^ VLEN_BITS);
  cf_fill(region, REG_BYTES, 0xF00D ^ VLEN_BITS);
  cf_fence();
  cf_poke_rec(VA(region), region, REG_BYTES);
  for (int i = 0; i < 1024; i++) {
    shadow[i] = 0;
    ((volatile uint64_t *)hammer)[i * (HAM_BYTES / 1024 / 8)] = 0;
  }
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, VA(backing));
  for (int s = 0; s < CF_FUZZ_NSEEDS; s++) {
    uint64_t seed = CF_FUZZ_SEED0 + (uint64_t)s * 0x1000 + VLEN_BITS;
    cf_case(s & 1 ? "V-024/fuzz_sv39_seed" : "V-025/fuzz_seed");
    cf_note(0x25, seed, (uint64_t)s, 0);
    cf_srand(seed);
    cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, 0);
    cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, 8 * CF_WAY_BYTES);
    cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, CTL_EN | OWNER(1));
    active = 0;
    cf_irq_start(700 + 300 * s);
    if (s & 1) {
      build_vm();
      p1_csrw(satp, (8ull << 60) | (VA(root) >> 12));
      __asm__ volatile("sfence.vma" ::: "memory");
      cf_sync_rec();
      vm_on = 1;
      cf_run_in(CF_PRIV_S, s_stream);
      vm_on = 0;
      p1_csrw(satp, 0);
      __asm__ volatile("sfence.vma" ::: "memory");
      cf_sync_rec();
    } else {
      stream();
    }
    cf_irq_stop();
    cf_note(0x14, cf_irq_count, 0, 0);
    cf_case("V-025/fuzz_drain");
    if (active) cf_spm_deallocate(active);
    cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);
    cf_obs(VA(region), 4096);                        // bridge destinations as the oracle predicts
  }
  cf_case("V-014/hammer_final");
  int bad = 0;
  for (int i = 0; i < 1024; i++) bad += ((volatile uint64_t *)hammer)[i * (HAM_BYTES / 1024 / 8)] != shadow[i];
  P1_CHECK(bad == 0, "hammer region: %d lines corrupted", bad);
  P1_CHECK(cf_irq_count > 0, "no timer interrupts");
  cf_trap_fatal = 1;
  cf_end();
  return p1_finish("cf_fuzz");
}
