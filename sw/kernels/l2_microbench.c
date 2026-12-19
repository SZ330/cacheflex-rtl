/*
 * l2_microbench.c - standalone conventional-L2 vs CacheFlex L2/SPM microbenchmarks
 * (BENCHMARK_PERF_SPEC.md section 1, L2-REQ-007..020): C01-C08 (BL/0 and CF/2), S01-S06 (CF/2),
 * P01 (0/1/2/4-way partition sweep: capacity regression under the partition, contention/ordering
 * stress, and a fully timed config + alloc + stage + compute + wb + restore SPM lifecycle with its
 * amortization break-even against the normal cache).  Modes: BL-FULL (BL image, 0 SPM ways),
 * CF-OFF (CF image, 0 SPM ways), CF-SPM1/2/4.  Cell IDs: L2-{scenario}-{BL|CF}-{VLEN}-{ways}-{environment}.
 *
 * CF_L2_PLAN=1 prints the full normative 156-cell grid (3 VLEN x 2 environments x 26 cells) with
 * each cell's working set; otherwise the cells of this image's variant at the running VLEN and the
 * build environment are measured (cycles/instret around each kernel loop only).  C08 sizes its
 * working set strictly between the 2-way-partitioned normal L2 and the full L2 (CD-012); the hit
 * latency/bandwidth working sets fit the normal L2 left beside the largest partition they run with.
 * Guest-visible L2 hit/miss counters are not part of the registry (only host registers), so the
 * cells report cycles, instret and the issued SPM-op software counters.
 */
#include "cf_app.h"
#include "cf_kernels.h"
#include "perf_counters.h"

#ifndef CF_L2_SCALE
#define CF_L2_SCALE 1 /* iteration multiplier (RTL simulation default: minimal) */
#endif

#define KIB 1024u
#define WAYB ((size_t)CF_SPM_WAY_BYTES)
#define L2B ((size_t)CF_SPM_L2_BYTES)
#define NWAYS ((size_t)CF_SPM_L2_WAYS)
#define LINE ((size_t)CF_SPM_LINE_BYTES)

#define WS_HIT (256u * KIB)               /* > L1D, <= normal L2 beside 2 SPM ways (384 KiB) */
#define WS_MISS (4u * 1024u * KIB)        /* >> L2: HBM2 */
#define WS_C08 ((NWAYS - 1u) * WAYB)      /* 448 KiB: (N-2)*way < ws < N*way */
#define WS_CONFLICT_LINES (2u * NWAYS)    /* lines mapping to one set */

typedef enum { K_PAIRED, K_CF2, K_SWEEP } kind_t;
typedef struct {
  const char *id, *protocol, *checks;
  kind_t kind;
  size_t ws;
} scen_t;

static const scen_t g_sc[] = {
    {"C01", "dependent L2 hit latency", "L2-T05", K_PAIRED, WS_HIT},
    {"C02", "L2 miss / HBM2 latency", "L2-T06", K_PAIRED, WS_MISS},
    {"C03", "sequential normal-cache read BW", "L2-T07", K_PAIRED, WS_HIT},
    {"C04", "sequential normal-cache write BW", "L2-T07", K_PAIRED, WS_HIT},
    {"C05", "mixed R/W & contention", "L2-T07,L2-T19", K_PAIRED, WS_HIT},
    {"C06", "random / set-conflict / clean eviction", "L2-T08", K_PAIRED, WS_CONFLICT_LINES * WAYB},
    {"C07", "dirty eviction & writeback", "L2-T09", K_PAIRED, WS_CONFLICT_LINES * WAYB},
    {"C08", "cache-only non-ML regression under partition", "L2-T10,L2-T11", K_PAIRED, WS_C08},
    {"S01", "direct spm_ld latency & read BW", "L2-T12", K_CF2, 0},
    {"S02", "direct spm_st store BW", "L2-T13", K_CF2, 0},
    {"S03", "coherent spm_cp incl. dirty source", "L2-T14", K_CF2, 0},
    {"S04", "coherent spm_wb incl. host visibility", "L2-T15", K_CF2, 0},
    {"S05", "allocation & lazy clean/dirty conversion", "L2-T16", K_CF2, L2B},
    {"S06", "deallocation & normal-cache restoration", "L2-T17", K_CF2, WS_C08},
    {"P01", "way-partition sweep 0/1/2/4", "L2-T11,L2-T18,L2-T19,L2-T22", K_SWEEP, WS_C08},
};
#define NSC (sizeof(g_sc) / sizeof(g_sc[0]))
static const unsigned g_sweep[4] = {0, 1, 2, 4};
static const unsigned g_vlens[3] = {512, 1024, 2048};
static const char *const g_envs[2] = {"rtl_sim", "u50_board"};

static const char *mode_name(int cf, unsigned ways, char *buf) {
  if (!cf) return "BL-FULL";
  if (!ways) return "CF-OFF";
  cf_snprintf(buf, 16, "CF-SPM%u", ways);
  return buf;
}

/* enumerate the cells of one scenario: (variant, ways) pairs */
static unsigned cells_of(const scen_t *s, int *cf, unsigned *ways) {
  switch (s->kind) {
  case K_PAIRED: cf[0] = 0; ways[0] = 0; cf[1] = 1; ways[1] = 2; return 2;
  case K_CF2: cf[0] = 1; ways[0] = 2; return 1;
  default: {
    unsigned i;
    for (i = 0; i < 4; i++) {
      cf[i] = 1;
      ways[i] = g_sweep[i];
    }
    return 4;
  }
  }
}

static void print_plan(void) {
  size_t e, v, s;
  unsigned n = 0, i, nc;
  int cf[4];
  unsigned ways[4];
  char mb[16];
  for (e = 0; e < 2; e++)
    for (v = 0; v < 3; v++)
      for (s = 0; s < NSC; s++) {
        nc = cells_of(&g_sc[s], cf, ways);
        for (i = 0; i < nc; i++, n++)
          cf_printf("CFRES {\"kind\":\"l2plan\",\"cell\":\"L2-%s-%s-%u-%u-%s\",\"scenario\":\"%s\",\"variant\":\"%s\","
                    "\"ways\":%u,\"mode\":\"%s\",\"vlen\":%u,\"env\":\"%s\",\"ws_bytes\":%lu,\"normal_l2_bytes\":%lu,"
                    "\"l2_bytes\":%lu,\"way_bytes\":%lu,\"protocol\":\"%s\",\"checks\":\"%s\"}\n",
                    g_sc[s].id, cf[i] ? "CF" : "BL", g_vlens[v], ways[i], g_envs[e], g_sc[s].id, cf[i] ? "CF" : "BL",
                    ways[i], mode_name(cf[i], ways[i], mb), g_vlens[v], g_envs[e], (unsigned long)g_sc[s].ws,
                    (unsigned long)(L2B - ways[i] * WAYB), (unsigned long)L2B, (unsigned long)WAYB, g_sc[s].protocol,
                    g_sc[s].checks);
      }
  cf_printf("CFRES {\"kind\":\"l2plan_summary\",\"cells\":%u}\n", n);
}

/* ---------------------------------------- kernels ---------------------------------------------- */
static uint64_t g_sink;

/* random cyclic permutation of `lines` lines (Sattolo), one pointer per line at stride `stride` */
static void **build_chase(char *buf, size_t lines, size_t stride, uint64_t seed) {
  size_t i, *perm = (size_t *)cf_app_alloc(lines * sizeof(size_t));
  for (i = 0; i < lines; i++) perm[i] = i;
  for (i = lines - 1u; i > 0; i--) {
    size_t j = (size_t)(cf_mix64(seed + i) % i), t = perm[i];
    perm[i] = perm[j];
    perm[j] = t;
  }
  for (i = 0; i < lines; i++) *(void **)(buf + perm[i] * stride) = buf + perm[(i + 1u) % lines] * stride;
  return (void **)(buf + perm[0] * stride);
}

static void **chase(void **p, uint64_t n) {
  while (n--) p = (void **)*(void *volatile *)p;
  return p;
}

static void seq_read(const char *buf, size_t bytes) {
#if CF_TARGET_RVV
  __asm__ volatile("1:\n\t"
                   "vsetvli t0, %[n], e8, m8, ta, ma\n\t"
                   "vle8.v v8, (%[p])\n\t"
                   "add %[p], %[p], t0\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "bnez %[n], 1b"
                   : [p] "+r"(buf), [n] "+r"(bytes)
                   :
                   : "t0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype", "memory");
#else
  size_t i;
  uint64_t s = 0;
  for (i = 0; i < bytes; i += LINE) s += *(const volatile unsigned char *)(buf + i);
  g_sink += s;
#endif
}

static void seq_write(char *buf, size_t bytes, unsigned val) {
#if CF_TARGET_RVV
  __asm__ volatile("vsetvli t0, zero, e8, m8, ta, ma\n\t"
                   "vmv.v.x v8, %[v]\n"
                   "1:\n\t"
                   "vsetvli t0, %[n], e8, m8, ta, ma\n\t"
                   "vse8.v v8, (%[p])\n\t"
                   "add %[p], %[p], t0\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "bnez %[n], 1b"
                   : [p] "+r"(buf), [n] "+r"(bytes)
                   : [v] "r"(val)
                   : "t0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype", "memory");
#else
  __builtin_memset(buf, (int)val, bytes);
#endif
}

static void copy_rw(char *dst, const char *src, size_t bytes) {
#if CF_TARGET_RVV
  __asm__ volatile("1:\n\t"
                   "vsetvli t0, %[n], e8, m8, ta, ma\n\t"
                   "vle8.v v8, (%[s])\n\t"
                   "vse8.v v8, (%[d])\n\t"
                   "add %[s], %[s], t0\n\t"
                   "add %[d], %[d], t0\n\t"
                   "sub %[n], %[n], t0\n\t"
                   "bnez %[n], 1b"
                   : [s] "+r"(src), [d] "+r"(dst), [n] "+r"(bytes)
                   :
                   : "t0", "v8", "v9", "v10", "v11", "v12", "v13", "v14", "v15", "vl", "vtype", "memory");
#else
  __builtin_memcpy(dst, src, bytes);
#endif
}

/* ------------------------------------------ cells ---------------------------------------------- */
typedef struct { /* P01 at ways > 0: SPM lifecycle (L2-T22) and contention/ordering stress (L2-T19) */
  int valid;
  uint64_t passes, bytes;                          /* reuse passes R over a ways * way_bytes tile */
  uint64_t alloc, stage, compute, wb, restore;     /* cycles per phase of one timed lifecycle */
  uint64_t total;                                  /* the whole lifecycle in one measured region */
  double spm_pass, norm_pass, overhead;            /* per-pass SPM / normal-cache cycles; fixed cost */
  uint64_t iso_normal, iso_spm, interleaved;       /* contention: streams alone vs interleaved */
  uint64_t order_checks, order_bad;                /* cross-domain ordering stress */
} p01_t;

typedef struct {
  const scen_t *sc;
  int cf;
  unsigned ways;
  uint64_t cycles, instret, iters, bytes;
  double value, value2;
  const char *metric, *metric2;
  int pass;
  char note[96];
  p01_t lc;
} cell_t;

static uint64_t scale_iters(uint64_t base) {
  uint64_t s = cf_app_param("CF_L2_SCALE", CF_L2_SCALE);
  return s ? base * s : 1u;
}

#define MEASURE(c, body)                    \
  do {                                      \
    cf_perf_t pf_;                          \
    cf_perf_begin(&pf_);                    \
    body;                                   \
    cf_perf_end(&pf_);                      \
    (c)->cycles += pf_.cycles;              \
    (c)->instret += pf_.instret;            \
  } while (0)

static void run_chase(cell_t *c, size_t ws, size_t stride) {
  size_t mark = cf_heap_mark(), lines = ws / stride;
  char *buf = (char *)cf_app_alloc(ws);
  void **p = build_chase(buf, lines, stride, 0xC4A5Eull + ws);
  p = chase(p, lines); /* warm */
  c->iters = scale_iters(lines);
  MEASURE(c, p = chase(p, c->iters));
  g_sink += (uintptr_t)p;
  c->metric = "cycles_per_load";
  c->value = (double)c->cycles / (double)c->iters;
  c->pass = 1;
  cf_heap_release(mark);
}

static void run_bw(cell_t *c, int what) {
  size_t mark = cf_heap_mark(), ws = c->sc->ws;
  char *a = (char *)cf_app_alloc(WS_MISS), *b = (char *)cf_app_alloc(ws);
  uint64_t i, reps = scale_iters(2), cyc_hit, cyc_miss = 0;
  seq_write(a, ws, 1); /* warm the hit working set */
  if (what == 2) seq_write(b, ws, 2);
  for (i = 0; i < reps; i++) {
    if (what == 0) MEASURE(c, seq_read(a, ws));
    if (what == 1) MEASURE(c, seq_write(a, ws, (unsigned)i));
    if (what == 2) MEASURE(c, (copy_rw(b, a, ws / 2u), copy_rw(a + ws / 2u, b + ws / 2u, ws / 2u)));
  }
  cyc_hit = c->cycles;
  c->bytes = reps * ws;
  c->iters = reps;
  { /* the same stream over a working set far beyond the L2 (HBM2 misses) */
    cell_t m;
    __builtin_memset(&m, 0, sizeof(m));
    if (what == 0) MEASURE(&m, seq_read(a, WS_MISS));
    if (what == 1) MEASURE(&m, seq_write(a, WS_MISS, 3));
    if (what == 2) MEASURE(&m, copy_rw(a + WS_MISS / 2u, a, WS_MISS / 2u));
    cyc_miss = m.cycles;
  }
  c->metric = "bytes_per_cycle_l2_hit";
  c->value = cyc_hit ? (double)c->bytes / (double)cyc_hit : 0.0;
  c->metric2 = "bytes_per_cycle_hbm";
  c->value2 = cyc_miss ? (double)(what == 2 ? WS_MISS / 2u : WS_MISS) / (double)cyc_miss : 0.0;
  c->pass = 1;
  cf_heap_release(mark);
}

/* lines mapping to one L2 set (stride = sets * line = one way): conflict evictions, clean or dirty */
static void run_conflict(cell_t *c, int dirty) {
  size_t mark = cf_heap_mark(), i, n = WS_CONFLICT_LINES;
  char *buf = (char *)cf_app_alloc(n * WAYB + LINE);
  uint64_t r, reps = scale_iters(16);
  for (i = 0; i < n; i++) buf[i * WAYB] = (char)i;
  MEASURE(c, {
    for (r = 0; r < reps; r++)
      for (i = 0; i < n; i++) {
        volatile char *p = buf + ((i * 7u + r) % n) * WAYB;
        if (dirty)
          *p = (char)(*p + 1);
        else
          g_sink += *p;
      }
  });
  c->iters = reps * n;
  c->metric = "cycles_per_access";
  c->value = (double)c->cycles / (double)c->iters;
  c->pass = 1;
  cf_heap_release(mark);
}

#if CF_VARIANT_CF
static int spm_window(cf_spm_handle_t h, uint64_t *off, uint64_t *bytes) { return cf_spm_window(h, off, bytes) == CF_OK; }

static void spm_ld_stream(uint64_t off, uint64_t bytes) {
  static unsigned char tmp[256];
  size_t vb = cf_read_vlenb();
  uint64_t o;
  for (o = 0; o < bytes; o += vb) cf_spm_ld_bytes(tmp, off + o, vb);
  CF_SPM_COUNT(spm_ld, bytes / vb);
  g_sink += tmp[0];
}

static void spm_st_stream(uint64_t off, uint64_t bytes, const void *src) {
  size_t vb = cf_read_vlenb();
  uint64_t o;
  for (o = 0; o < bytes; o += vb) cf_spm_st_bytes(off + o, src, vb);
  CF_SPM_COUNT(spm_st, bytes / vb);
}

/* dependent spm_ld chain: each vlenb chunk's first 8 bytes hold the next absolute offset */
static uint64_t spm_chain(uint64_t off, uint64_t n) {
  uint64_t next[1];
  CF_SPM_COUNT(spm_ld, n);
  while (n--) {
    cf_spm_ld_bytes(next, off, 8u);
    off = next[0];
  }
  return off;
}

static void run_spm(cell_t *c, cf_spm_handle_t h) {
  uint64_t off = 0, bytes = 0, reps = scale_iters(2), i;
  size_t vb = cf_read_vlenb(), mark = cf_heap_mark();
  char *img;
  if (!spm_window(h, &off, &bytes)) {
    c->pass = 0;
    return;
  }
  img = (char *)cf_app_alloc(bytes);
  if (c->sc->id[2] == '1') { /* S01 */
    size_t chunks = bytes / vb, k;
    for (k = 0; k < chunks; k++) *(uint64_t *)(img + k * vb) = off + ((k * 7u + 1u) % chunks) * vb;
    (void)cf_spm_copy_in(h, 0, img, bytes);
    cf_fence_rw();
    c->iters = scale_iters(chunks);
    MEASURE(c, g_sink += spm_chain(off, c->iters));
    c->metric = "cycles_per_spm_ld_dependent";
    c->value = (double)c->cycles / (double)c->iters;
    {
      cell_t b;
      __builtin_memset(&b, 0, sizeof(b));
      MEASURE(&b, for (i = 0; i < reps; i++) spm_ld_stream(off, bytes));
      c->metric2 = "spm_read_bytes_per_cycle";
      c->value2 = b.cycles ? (double)(reps * bytes) / (double)b.cycles : 0.0;
    }
    c->pass = 1;
  } else if (c->sc->id[2] == '2') { /* S02 */
    __builtin_memset(img, 0x5A, vb);
    MEASURE(c, for (i = 0; i < reps; i++) spm_st_stream(off, bytes, img));
    c->bytes = reps * bytes;
    c->metric = "spm_store_bytes_per_cycle";
    c->value = c->cycles ? (double)c->bytes / (double)c->cycles : 0.0;
    c->pass = 1;
  } else if (c->sc->id[2] == '3') { /* S03: spm_cp from a clean and from a just-written (dirty) source */
    uint64_t n = bytes / CF_BRIDGE_BYTES;
    cell_t d;
    unsigned char chk[256];
    seq_write(img, bytes, 0x11);
    cf_fence_rw();
    seq_read(img, bytes); /* clean, cached */
    MEASURE(c, (cf_vec_bridge_in(img, bytes, off), cf_fence_rw()));
    __builtin_memset(&d, 0, sizeof(d));
    seq_write(img, bytes, 0x22); /* dirty in the normal cache */
    MEASURE(&d, (cf_vec_bridge_in(img, bytes, off), cf_fence_rw()));
    cf_spm_ld_bytes(chk, off + bytes - vb, vb); /* the dirty data must be what landed in SPM */
    c->metric = "cycles_per_slot_clean_src";
    c->value = (double)c->cycles / (double)n;
    c->metric2 = "cycles_per_slot_dirty_src";
    c->value2 = (double)d.cycles / (double)n;
    c->iters = n;
    c->pass = chk[0] == 0x22 && chk[vb - 1u] == 0x22;
    if (!c->pass) cf_snprintf(c->note, sizeof(c->note), "dirty-source data not observed in SPM");
  } else if (c->sc->id[2] == '4') { /* S04: spm_wb + fence, then regular loads must see the data */
    uint64_t n = bytes / CF_BRIDGE_BYTES, o, bad = 0;
    char *dst = (char *)cf_app_alloc(bytes);
    __builtin_memset(img, 0x3C, bytes);
    (void)cf_spm_copy_in(h, 0, img, bytes);
    seq_write(dst, bytes, 0); /* stale copy resident in the normal cache */
    MEASURE(c, {
      for (o = 0; o < bytes; o += CF_BRIDGE_BYTES) cf_spm_wb(off + o, dst + o);
      cf_fence_rw();
    });
    CF_SPM_COUNT(spm_wb, n);
    for (o = 0; o < bytes; o += LINE) bad += ((volatile char *)dst)[o] != 0x3C;
    c->metric = "cycles_per_slot";
    c->value = (double)c->cycles / (double)n;
    c->iters = n;
    c->pass = bad == 0;
    if (bad) cf_snprintf(c->note, sizeof(c->note), "%lu lines not visible after spm_wb+fence", (unsigned long)bad);
  }
  cf_heap_release(mark);
}

/* the normal-cache twin of spm_ld_stream: one vlenb-byte vector load per chunk into the same kind
 * of scratch buffer, so the per-pass comparison differs only in where the data lives */
static void norm_ld_stream(const char *buf, uint64_t bytes) {
  static unsigned char tmp[256];
  size_t vb = cf_read_vlenb();
  uint64_t o;
  for (o = 0; o < bytes; o += vb) {
#if CF_TARGET_RVV
    __asm__ volatile("vsetvli zero, %[n], e8, m1, tu, mu\n\t"
                     "vle8.v v8, (%[src])\n\t"
                     "vse8.v v8, (%[dst])"
                     :
                     : [n] "r"(vb), [src] "r"(buf + o), [dst] "r"(tmp)
                     : "v8", "vl", "vtype", "memory");
#else
    __builtin_memcpy(tmp, buf + o, vb);
#endif
  }
  g_sink += tmp[0];
}

/* P01 / L2-T19 with the partition held: a normal-cache stream and an spm_ld stream over the
 * window, alone and interleaved 4 KiB at a time, then cross-domain ordering stress per 4 KiB:
 * spm_st -> fence -> spm_wb -> fence -> load must see the SPM data, and store -> fence -> spm_cp
 * -> fence -> spm_ld must see the stored data. */
static void p01_contention(cell_t *c, uint64_t off, uint64_t bytes) {
  const uint64_t chunk = 4096u;
  size_t mark = cf_heap_mark(), vb = cf_read_vlenb(), chk_n = vb < CF_BRIDGE_BYTES ? vb : CF_BRIDGE_BYTES;
  char *nb = (char *)cf_app_alloc(bytes);
  uint64_t o, r, reps = scale_iters(2);
  unsigned char pat[256], chk[256];
  cell_t a, b, m;
  __builtin_memset(&a, 0, sizeof(a));
  __builtin_memset(&b, 0, sizeof(b));
  __builtin_memset(&m, 0, sizeof(m));
  seq_write(nb, bytes, 0x33);
  norm_ld_stream(nb, bytes);
  spm_ld_stream(off, bytes);
  MEASURE(&a, for (r = 0; r < reps; r++) norm_ld_stream(nb, bytes));
  MEASURE(&b, for (r = 0; r < reps; r++) spm_ld_stream(off, bytes));
  MEASURE(&m, for (r = 0; r < reps; r++) for (o = 0; o < bytes; o += chunk) {
    norm_ld_stream(nb + o, chunk);
    spm_ld_stream(off + o, chunk);
  });
  c->lc.iso_normal = a.cycles;
  c->lc.iso_spm = b.cycles;
  c->lc.interleaved = m.cycles;
  for (o = 0; o < bytes; o += chunk) {
    unsigned char v = (unsigned char)(0xA0u + ((o / chunk) & 0x1Fu));
    __builtin_memset(pat, v, vb);
    cf_spm_st_bytes(off + o, pat, vb);
    cf_fence_rw();
    cf_spm_wb(off + o, nb + o);
    cf_fence_rw();
    c->lc.order_bad += ((volatile unsigned char *)nb)[o] != v || ((volatile unsigned char *)nb)[o + chk_n - 1u] != v;
    ((volatile unsigned char *)nb)[o + CF_BRIDGE_BYTES] = (unsigned char)~v;
    cf_fence_rw();
    cf_spm_cp(nb + o + CF_BRIDGE_BYTES, off + o + CF_BRIDGE_BYTES);
    cf_fence_rw();
    cf_spm_ld_bytes(chk, off + o + CF_BRIDGE_BYTES, chk_n);
    c->lc.order_bad += chk[0] != (unsigned char)~v;
    c->lc.order_checks += 2u;
  }
  CF_SPM_COUNT(spm_st, bytes / chunk);
  CF_SPM_COUNT(spm_wb, bytes / chunk);
  CF_SPM_COUNT(spm_cp, bytes / chunk);
  CF_SPM_COUNT(spm_ld, bytes / chunk);
  cf_heap_release(mark);
}

/* P01 / L2-T22: one complete SPM lifecycle over ways * way_bytes, every phase inside one measured
 * region: config + alloc (cf_spm_alloc: owner window CSRs + spm_allocate in the monitor), stage
 * (spm_cp of the tile), compute (R passes of spm_ld), wb (spm_wb of the tile + fence) and restore
 * (cf_spm_release: spm_deallocate returns the ways to the normal cache).  The same R passes from
 * the normal cache with the full L2 give the per-pass saving; the break-even reuse count is
 * fixed overhead / (normal - SPM) cycles per pass, and "never" when SPM is not faster per pass. */
static int p01_lifecycle(cell_t *c) {
  p01_t *l = &c->lc;
  size_t mark = cf_heap_mark();
  uint64_t S = (uint64_t)c->ways * WAYB, off = 0, bytes = 0, o, r, t[6], bad = 0;
  char *src = (char *)cf_app_alloc(S), *dst = (char *)cf_app_alloc(S);
  cf_spm_handle_t h = CF_SPM_HANDLE_INVALID;
  cf_perf_t pf;
  cell_t n;
  int rc, ok = 0;
  l->passes = scale_iters(4);
  l->bytes = S;
  seq_write(src, S, 0x5A);
  seq_write(dst, S, 0);
  cf_fence_rw();
  cf_perf_begin(&pf);
  t[0] = cf_rdcycle();
  rc = cf_spm_alloc((size_t)S, 0, &h); /* config + alloc */
  t[1] = t[2] = t[3] = t[4] = cf_rdcycle();
  if (rc == CF_OK) {
    ok = spm_window(h, &off, &bytes) && bytes == S;
    if (ok) {
      cf_vec_bridge_in(src, (size_t)S, off); /* stage */
      cf_fence_rw();
      t[2] = cf_rdcycle();
      for (r = 0; r < l->passes; r++) spm_ld_stream(off, S); /* compute */
      t[3] = cf_rdcycle();
      for (o = 0; o < S; o += CF_BRIDGE_BYTES) cf_spm_wb(off + o, dst + o); /* wb */
      cf_fence_rw();
      t[4] = cf_rdcycle();
    }
    rc = cf_spm_release(h, 0); /* restore */
  }
  t[5] = cf_rdcycle();
  cf_perf_end(&pf);
  if (rc != CF_OK || !ok) {
    cf_snprintf(c->note, sizeof(c->note), "lifecycle over %u ways: %s", c->ways, rc != CF_OK ? cf_strerror(rc) : "window");
    cf_heap_release(mark);
    return 0;
  }
  CF_SPM_COUNT(spm_wb, S / CF_BRIDGE_BYTES);
  for (o = 0; o < S; o += LINE) bad += ((volatile char *)dst)[o] != 0x5A;
  l->alloc = t[1] - t[0];
  l->stage = t[2] - t[1];
  l->compute = t[3] - t[2];
  l->wb = t[4] - t[3];
  l->restore = t[5] - t[4];
  l->total = pf.cycles;
  /* the same passes from the normal cache, ways restored (warm first, like the staged SPM tile) */
  __builtin_memset(&n, 0, sizeof(n));
  norm_ld_stream(src, S);
  MEASURE(&n, for (r = 0; r < l->passes; r++) norm_ld_stream(src, S));
  l->spm_pass = (double)l->compute / (double)l->passes;
  l->norm_pass = (double)n.cycles / (double)l->passes;
  l->overhead = (double)(l->alloc + l->stage + l->wb + l->restore);
  l->valid = 1;
  if (bad) cf_snprintf(c->note, sizeof(c->note), "%lu lines not written back by the lifecycle", (unsigned long)bad);
  cf_heap_release(mark);
  return bad == 0;
}

/* P01 cell at `ways` (0 = CF-OFF): normal-cache capacity regression of the 448 KiB C08 chase with
 * the partition held (L2-T11/T18; the partition is the condition, not the measured operation),
 * contention/ordering stress against the held window (L2-T19), then the timed SPM lifecycle and
 * its break-even (L2-T22).  CF-OFF runs no SPM operation and has no lifecycle. */
static void run_p01(cell_t *c) {
  cf_spm_handle_t h = CF_SPM_HANDLE_INVALID;
  uint64_t off = 0, bytes = 0;
  int rc = CF_OK, ok = 1;
  if (c->ways) {
    rc = cf_spm_alloc((size_t)c->ways * WAYB, 0, &h);
    if (rc != CF_OK || !spm_window(h, &off, &bytes)) {
      cf_snprintf(c->note, sizeof(c->note), "spm_alloc(%u ways): %s", c->ways, cf_strerror(rc));
      if (rc == CF_OK) (void)cf_spm_release(h, 0);
      c->pass = 0;
      return;
    }
  }
  run_chase(c, c->sc->ws, LINE);
  if (c->ways) {
    p01_contention(c, off, bytes);
    ok &= c->lc.order_bad == 0;
    if (!ok) cf_snprintf(c->note, sizeof(c->note), "%lu ordering checks failed", (unsigned long)c->lc.order_bad);
    rc = cf_spm_release(h, 0);
    ok &= rc == CF_OK;
    ok &= p01_lifecycle(c);
    if (c->lc.valid && c->lc.norm_pass > c->lc.spm_pass) {
      c->metric2 = "break_even_passes";
      c->value2 = c->lc.overhead / (c->lc.norm_pass - c->lc.spm_pass);
    } else {
      c->metric2 = "break_even_passes_never";
    }
  }
  c->pass = c->pass && ok;
}

static void print_p01(const cell_t *c) {
  const p01_t *l = &c->lc;
  if (!l->valid) {
    cf_printf(",\"lifecycle\":null,\"contention\":null");
    return;
  }
  cf_printf(",\"lifecycle\":{\"timed\":\"config+alloc+stage+compute+wb+restore\",\"bytes\":%lu,\"passes\":%lu,"
            "\"alloc_cycles\":%lu,\"stage_cycles\":%lu,\"compute_cycles\":%lu,\"wb_cycles\":%lu,\"restore_cycles\":%lu,"
            "\"total_cycles\":%lu,\"fixed_overhead_cycles\":%.4f,\"spm_cycles_per_pass\":%.4f,"
            "\"normal_cycles_per_pass\":%.4f,",
            (unsigned long)l->bytes, (unsigned long)l->passes, (unsigned long)l->alloc, (unsigned long)l->stage,
            (unsigned long)l->compute, (unsigned long)l->wb, (unsigned long)l->restore, (unsigned long)l->total,
            l->overhead, l->spm_pass, l->norm_pass);
  if (l->norm_pass > l->spm_pass)
    cf_printf("\"break_even_passes\":%.4f}", l->overhead / (l->norm_pass - l->spm_pass));
  else
    cf_printf("\"break_even_passes\":null}");
  cf_printf(",\"contention\":{\"normal_alone_cycles\":%lu,\"spm_alone_cycles\":%lu,\"interleaved_cycles\":%lu,"
            "\"ordering_checks\":%lu,\"ordering_failures\":%lu}",
            (unsigned long)l->iso_normal, (unsigned long)l->iso_spm, (unsigned long)l->interleaved,
            (unsigned long)l->order_checks, (unsigned long)l->order_bad);
}
#endif

static void print_cell(const cell_t *c) {
  char mb[16];
  const cf_spm_sw_counters_t *k = &cf_spm_sw_counters;
  cf_printf("CFRES {\"kind\":\"l2cell\",\"cell\":\"L2-%s-%s-%u-%u-%s\",\"scenario\":\"%s\",\"mode\":\"%s\",\"ways\":%u,"
            "\"vlen\":%u,\"env\":\"%s\",\"ws_bytes\":%lu,\"iters\":%lu,\"bytes\":%lu,\"cycles\":%lu,\"instret\":%lu,"
            "\"metric\":\"%s\",\"value\":%.4f,\"metric2\":\"%s\",\"value2\":%.4f,"
            "\"sw_issued\":{\"spm_ld\":%lu,\"spm_st\":%lu,\"spm_cp\":%lu,\"spm_wb\":%lu},\"hpm\":\"%s\","
            "\"checks\":\"%s\",\"status\":\"%s\",\"note\":\"%s\",\"pass\":%d",
            c->sc->id, c->cf ? "CF" : "BL", cf_app_vlen_bits(), c->ways, cf_app_env(), c->sc->id,
            mode_name(c->cf, c->ways, mb), c->ways, cf_app_vlen_bits(), cf_app_env(), (unsigned long)c->sc->ws,
            (unsigned long)c->iters, (unsigned long)c->bytes, (unsigned long)c->cycles, (unsigned long)c->instret,
            c->metric ? c->metric : "", c->value, c->metric2 ? c->metric2 : "", c->value2, (unsigned long)k->spm_ld,
            (unsigned long)k->spm_st, (unsigned long)k->spm_cp, (unsigned long)k->spm_wb,
            cf_hpm_bound() ? "BOUND" : "NOT_BOUND", c->sc->checks,
            c->pass ? "MEASURED" : "FAILED", c->note, c->pass);
#if CF_VARIANT_CF
  if (c->sc->kind == K_SWEEP) print_p01(c);
#endif
  cf_printf("}\n");
}

static void run_generic(cell_t *c) {
  const char *id = c->sc->id;
  if (id[0] == 'C') {
    switch (id[2]) {
    case '1': run_chase(c, c->sc->ws, LINE); break;
    case '2': run_chase(c, c->sc->ws, LINE); break;
    case '3': run_bw(c, 0); break;
    case '4': run_bw(c, 1); break;
    case '5': run_bw(c, 2); break;
    case '6': run_conflict(c, 0); break;
    case '7': run_conflict(c, 1); break;
    default: run_chase(c, c->sc->ws, LINE); break; /* C08: 448 KiB random chase under the partition */
    }
  }
}

static int run_cell(const scen_t *s, int cf, unsigned ways) {
  cell_t c;
  __builtin_memset(&c, 0, sizeof(c));
  c.sc = s;
  c.cf = cf;
  c.ways = ways;
  cf_spm_sw_counters_reset();
#if CF_VARIANT_CF
  {
    cf_spm_handle_t h = CF_SPM_HANDLE_INVALID;
    int rc = CF_OK;
    if (s->id[0] == 'S' && (s->id[2] == '5' || s->id[2] == '6')) {
      size_t mark = cf_heap_mark();
      char *buf = (char *)cf_app_alloc(s->ws);
      unsigned char v[256];
      uint64_t off = 0, bytes = 0, o;
      size_t vb = cf_read_vlenb();
      cell_t t2;
      if (s->id[2] == '5') { /* S05: dirty the whole L2, allocate (timed), first vs second spm_st touch */
        seq_write(buf, s->ws, 0x77);
        MEASURE(&c, rc = cf_spm_alloc((size_t)ways * WAYB, 0, &h));
        if (rc == CF_OK && spm_window(h, &off, &bytes)) {
          __builtin_memset(v, 0x42, sizeof(v));
          __builtin_memset(&t2, 0, sizeof(t2));
          MEASURE(&t2, spm_st_stream(off, bytes, v)); /* first touch: lazy conversion */
          c.value = (double)t2.cycles / (double)(bytes / vb);
          __builtin_memset(&t2, 0, sizeof(t2));
          MEASURE(&t2, spm_st_stream(off, bytes, v)); /* converted */
          c.value2 = (double)t2.cycles / (double)(bytes / vb);
          c.metric = "cycles_per_spm_st_first_touch";
          c.metric2 = "cycles_per_spm_st_converted";
          c.iters = bytes / vb;
          c.pass = 1;
          (void)cf_spm_release(h, 0);
        }
      } else { /* S06: release (timed), then normal-cache recovery of a 448 KiB working set */
        void **p;
        rc = cf_spm_alloc((size_t)ways * WAYB, 0, &h);
        if (rc == CF_OK && spm_window(h, &off, &bytes)) {
          __builtin_memset(v, 0x42, sizeof(v));
          for (o = 0; o < bytes; o += vb) cf_spm_st_bytes(off + o, v, vb);
          p = build_chase(buf, s->ws / LINE, LINE, 0x5006ull);
          MEASURE(&c, rc = cf_spm_release(h, 0));
          __builtin_memset(&t2, 0, sizeof(t2));
          MEASURE(&t2, p = chase(p, s->ws / LINE)); /* first pass after restoration */
          c.value = (double)t2.cycles / (double)(s->ws / LINE);
          __builtin_memset(&t2, 0, sizeof(t2));
          MEASURE(&t2, p = chase(p, s->ws / LINE)); /* steady state with the full L2 */
          c.value2 = (double)t2.cycles / (double)(s->ws / LINE);
          g_sink += (uintptr_t)p;
          c.metric = "cycles_per_load_first_pass_after_release";
          c.metric2 = "cycles_per_load_steady";
          c.iters = s->ws / LINE;
          c.pass = rc == CF_OK;
        }
      }
      if (rc != CF_OK) cf_snprintf(c.note, sizeof(c.note), "spm alloc/release: %s", cf_strerror(rc));
      cf_heap_release(mark);
      print_cell(&c);
      return c.pass;
    }
    if (s->kind == K_SWEEP) {
      run_p01(&c);
      print_cell(&c);
      return c.pass;
    }
    if (ways) {
      rc = cf_spm_alloc((size_t)ways * WAYB, 0, &h); /* hold the partition for the whole cell */
      if (rc != CF_OK) {
        cf_snprintf(c.note, sizeof(c.note), "spm_alloc(%u ways): %s", ways, cf_strerror(rc));
        print_cell(&c);
        return 0;
      }
    }
    if (s->id[0] == 'S')
      run_spm(&c, h);
    else
      run_generic(&c);
    if (ways) {
      rc = cf_spm_release(h, 0);
      if (rc != CF_OK) c.pass = 0;
    }
  }
#else
  (void)cf;
  run_generic(&c);
#endif
  print_cell(&c);
  return c.pass;
}

int main(void) {
  size_t s;
  unsigned i, nc, n = 0;
  int cf[4], ok = 1;
  unsigned ways[4];
  cf_app_banner("l2_microbench");
  if (cf_app_param("CF_L2_PLAN", 0)) {
    print_plan();
    return 0;
  }
  for (s = 0; s < NSC; s++) {
    nc = cells_of(&g_sc[s], cf, ways);
    for (i = 0; i < nc; i++) {
      if (cf[i] != CF_VARIANT_CF) continue; /* the other variant's image measures that cell */
      ok &= run_cell(&g_sc[s], cf[i], ways[i]);
      n++;
    }
  }
  cf_printf("CFRES {\"kind\":\"summary\",\"prog\":\"l2_microbench\",\"cells\":%u,\"pass\":%d}\n", n, ok);
  cf_printf("%s\n", ok ? "PASS" : "FAIL");
  return ok ? 0 : 1;
}
