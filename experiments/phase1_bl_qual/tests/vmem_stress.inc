// Phase-1 BL qualification: vector memory backpressure kernels (V-014 style).
// Included by the generated vmem_gen.c (needs memsrc, vmem_pool, VMEM_* macros).
// Records (ids VMEM_STRESS_ID + 0..3): meta[0..2] results, meta[5] cycles,
// meta[6] traps taken. Expected values are recomputed by oracle.py.

static uint8_t vmem_dst[256 * 1024] __attribute__((section(".noinit"), aligned(4096)));

static void stress_copy(void) {
  p1_rec_t *r = p1_out_rec(VMEM_STRESS_ID + 0u, 0);
  uint64_t tc0 = p1_trap.count, t0 = p1_rdcycle();
  const uint8_t *s = memsrc;
  uint8_t *d = vmem_dst;
  uint64_t rem = VMEM_COPY_BYTES / 8;
  while (rem) {
    uint64_t vl;
    __asm__ volatile(
        "vsetvli %[vl], %[rem], e64, m8, ta, ma\n\t"
        "vle64.v v8, (%[s])\n\t"
        "vse64.v v8, (%[d])\n\t"
        : [vl] "=&r"(vl) : [rem] "r"(rem), [s] "r"(s), [d] "r"(d) : "memory");
    rem -= vl;
    s += vl * 8;
    d += vl * 8;
  }
  uint64_t t1 = p1_rdcycle();
  const uint64_t *sw = (const uint64_t *)memsrc;
  const uint64_t *dw = (const uint64_t *)vmem_dst;
  uint64_t mism = 0, csum = 0;
  for (uint64_t i = 0; i < VMEM_COPY_BYTES / 8; i++) {
    uint64_t w = dw[i];
    if (w != sw[i]) mism++;
    csum += w * (2 * i + 1);
  }
  r->meta[0] = mism;
  r->meta[1] = csum;
  r->meta[5] = t1 - t0;
  r->meta[6] = p1_trap.count - tc0;
}

static void stress_gather(void) {
  p1_rec_t *r = p1_out_rec(VMEM_STRESS_ID + 1u, 0);
  uint64_t tc0 = p1_trap.count, t0 = p1_rdcycle();
  const uint64_t *idx = (const uint64_t *)VMEM_GATHER_IDX;
  uint64_t rem = VMEM_GATHER_N, sum;
  __asm__ volatile("vsetvli zero, zero, e64, m8, ta, ma\n\t" ::: "memory");
  __asm__ volatile("vsetvli t0, zero, e64, m8, ta, ma\n\tvmv.v.i v24, 0" ::: "t0", "memory");
  while (rem) {
    uint64_t vl;
    __asm__ volatile(
        "vsetvli %[vl], %[rem], e64, m8, tu, ma\n\t"
        "vle64.v v16, (%[ix])\n\t"
        "vluxei64.v v8, (%[base]), v16\n\t"
        "vadd.vv v24, v24, v8\n\t"
        : [vl] "=&r"(vl) : [rem] "r"(rem), [ix] "r"(idx), [base] "r"(memsrc) : "memory");
    rem -= vl;
    idx += vl;
  }
  __asm__ volatile(
      "vsetvli t0, zero, e64, m8, ta, ma\n\t"
      "vmv.s.x v1, zero\n\t"
      "vredsum.vs v1, v24, v1\n\t"
      "vmv.x.s %[s], v1\n\t"
      : [s] "=r"(sum) :: "t0", "memory");
  r->meta[0] = sum;
  r->meta[5] = p1_rdcycle() - t0;
  r->meta[6] = p1_trap.count - tc0;
}

static void stress_strided(void) {
  p1_rec_t *r = p1_out_rec(VMEM_STRESS_ID + 2u, 0);
  uint64_t tc0 = p1_trap.count, t0 = p1_rdcycle();
  uint64_t n = (VMEM_MEMSRC_BYTES - 8) / VMEM_STRIDE + 1, rem = n, sum;
  const uint8_t *b = memsrc;
  __asm__ volatile("vsetvli t0, zero, e64, m8, ta, ma\n\tvmv.v.i v24, 0" ::: "t0", "memory");
  while (rem) {
    uint64_t vl;
    __asm__ volatile(
        "vsetvli %[vl], %[rem], e64, m8, tu, ma\n\t"
        "vlse64.v v8, (%[b]), %[st]\n\t"
        "vadd.vv v24, v24, v8\n\t"
        : [vl] "=&r"(vl) : [rem] "r"(rem), [b] "r"(b), [st] "r"((uint64_t)VMEM_STRIDE) : "memory");
    rem -= vl;
    b += vl * VMEM_STRIDE;
  }
  __asm__ volatile(
      "vsetvli t0, zero, e64, m8, ta, ma\n\t"
      "vmv.s.x v1, zero\n\t"
      "vredsum.vs v1, v24, v1\n\t"
      "vmv.x.s %[s], v1\n\t"
      : [s] "=r"(sum) :: "t0", "memory");
  r->meta[0] = sum;
  r->meta[1] = n;
  r->meta[5] = p1_rdcycle() - t0;
  r->meta[6] = p1_trap.count - tc0;
}

// Same-hart scalar<->vector ordering on one address (RVWMO program order).
static void stress_ordering(void) {
  p1_rec_t *r = p1_out_rec(VMEM_STRESS_ID + 3u, 0);
  uint64_t tc0 = p1_trap.count, t0 = p1_rdcycle();
  uint64_t *buf = (uint64_t *)(vmem_dst + 200 * 1024);
  uint64_t raw_s2v = 0, raw_v2s = 0, war = 0;
  for (uint64_t i = 0; i < 64; i++) {
    uint64_t v = 0x9e3779b97f4a7c15ull * (i + 1), got;
    uint64_t *p = buf + i * 8;
    __asm__ volatile(
        "sd %[v], 0(%[p])\n\t"
        "vsetivli zero, 1, e64, m1, ta, ma\n\t"
        "vle64.v v4, (%[p])\n\t"
        "vmv.x.s %[g], v4\n\t"
        : [g] "=&r"(got) : [v] "r"(v), [p] "r"(p) : "memory");
    if (got != v) raw_s2v++;
    __asm__ volatile(
        "vsetivli zero, 1, e64, m1, ta, ma\n\t"
        "vmv.s.x v5, %[w]\n\t"
        "vse64.v v5, (%[q])\n\t"
        "ld %[g], 0(%[q])\n\t"
        : [g] "=&r"(got) : [w] "r"(v ^ 0xffff), [q] "r"(p + 1) : "memory");
    if (got != (v ^ 0xffff)) raw_v2s++;
    __asm__ volatile(
        "vsetivli zero, 1, e64, m1, ta, ma\n\t"
        "vle64.v v6, (%[q])\n\t"
        "sd %[n], 0(%[q])\n\t"
        "vmv.x.s %[g], v6\n\t"
        : [g] "=&r"(got) : [q] "r"(p + 1), [n] "r"(v) : "memory");
    if (got != (v ^ 0xffff)) war++;
  }
  r->meta[0] = raw_s2v;
  r->meta[1] = raw_v2s;
  r->meta[2] = war;
  r->meta[5] = p1_rdcycle() - t0;
  r->meta[6] = p1_trap.count - tc0;
}

void vmem_stress(void) {
  p1_set_progress(0x10000 + 0); stress_copy();
  p1_set_progress(0x10000 + 1); stress_gather();
  p1_set_progress(0x10000 + 2); stress_strided();
  p1_set_progress(0x10000 + 3); stress_ordering();
}
