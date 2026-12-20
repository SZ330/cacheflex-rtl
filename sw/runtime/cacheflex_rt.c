/*
 * cacheflex_rt.c - CacheFlex guest runtime.  Compiled twice:
 *   - user object (no CF_PRIVILEGED): the frozen cf_* API on top of monitor calls and the user
 *     SPM instructions (spm_ld/spm_st/spm_cp/spm_wb only);
 *   - privileged object (CF_PRIVILEGED): the OSK-012 context-switch helpers used by the monitor.
 */
#include "cacheflex_rt.h"

#include "cf_util.h"
#include "perf_counters.h"

#if !defined(CF_PRIVILEGED)
/* =============================== user-level runtime ======================================= */

typedef struct {
  uint32_t gen;
  uint8_t live;
  uint64_t way_mask, off, bytes;
  uint64_t owner, grant; /* monitor context (OWNER_ID) and grant id the handle belongs to */
} rt_slot_t;

#if CF_VARIANT_CF
static rt_slot_t g_slot[CF_RT_MAX_HANDLES];
/* OWNER_ID of the monitor context now current, from every grant and context switch: handles are
 * thread-private (IC-004), so a live handle of another context is refused with CF_ERR_PERM */
static uint64_t g_owner;
#endif
static cf_caps_t g_caps;
static int g_caps_state; /* 0 = unknown, 1 = valid, -1 = query failed */

long cf_mcall(long n, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t *val) {
  uint64_t v = 0;
  long rc;
#if CF_TARGET_RVV
  register uint64_t r_a0 __asm__("a0") = a0;
  register uint64_t r_a1 __asm__("a1") = a1;
  register uint64_t r_a2 __asm__("a2") = a2;
  register long r_a7 __asm__("a7") = n;
  __asm__ volatile("ecall" : "+r"(r_a0), "+r"(r_a1) : "r"(r_a2), "r"(r_a7) : "memory");
  v = r_a1;
  rc = (long)r_a0;
#else
  extern long cf_mon_dispatch(long n, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t *val);
  rc = cf_mon_dispatch(n, a0, a1, a2, &v);
#endif
  CF_SPM_COUNT(mcalls, 1);
#if CF_VARIANT_CF
  if (n == CF_MCALL_CTX_SWITCH) g_owner = v; /* the monitor reports the context now current */
#endif
  if (val) *val = v;
  return rc;
}

void cf_console_write(const char *s, size_t n) { (void)cf_mcall(CF_MCALL_WRITE, (uintptr_t)s, n, 0, 0); }

void cf_exit(int code) {
  (void)cf_mcall(CF_MCALL_EXIT, (uint64_t)(int64_t)code, 0, 0, 0);
  for (;;) {
  }
}

const char *cf_strerror(int err) {
  switch (err) {
  case CF_OK: return "OK";
  case CF_ERR_PERM: return "EPERM";
  case CF_ERR_IO: return "EIO";
  case CF_ERR_BADHANDLE: return "EBADF";
  case CF_ERR_NOMEM: return "ENOMEM";
  case CF_ERR_FAULT: return "EFAULT";
  case CF_ERR_BUSY: return "EBUSY";
  case CF_ERR_INVAL: return "EINVAL";
  case CF_ERR_NOSPC: return "ENOSPC";
  case CF_ERR_PROTO: return "EPROTO";
  case CF_ERR_NOTSUP: return "NOT_SUPPORTED";
  case CF_ERR_TIMEDOUT: return "ETIMEDOUT";
  default: return "E?";
  }
}

int cf_query_caps(cf_caps_t *caps) {
  long rc;
  if (!caps) return CF_ERR_INVAL;
  caps->abi_version = CF_PROJECT_ABI_VERSION; /* caller's version: monitor fails closed on major mismatch */
  rc = cf_mcall(CF_MCALL_QUERY_CAPS, (uintptr_t)caps, 0, 0, 0);
  if (rc == CF_OK) {
    g_caps = *caps;
    g_caps_state = 1;
  }
  return (int)rc;
}

const cf_caps_t *cf_rt_caps(void) {
  cf_caps_t c;
  if (g_caps_state == 0) g_caps_state = cf_query_caps(&c) == CF_OK ? 1 : -1;
  return g_caps_state > 0 ? &g_caps : (const cf_caps_t *)0;
}

#if CF_VARIANT_CF
/* A live handle of the current context: unknown or stale -> CF_ERR_BADHANDLE; a live handle of
 * another monitor context (possibly on the same absolute ways) -> CF_ERR_PERM. */
static int lookup(cf_spm_handle_t h, rt_slot_t **out) {
  uint64_t idx = (h & 0xFFFFFFFFull);
  rt_slot_t *s;
  *out = (rt_slot_t *)0;
  if (idx == 0 || idx > CF_RT_MAX_HANDLES) return CF_ERR_BADHANDLE;
  s = &g_slot[idx - 1u];
  if (!s->live || s->gen != (uint32_t)(h >> 32)) return CF_ERR_BADHANDLE;
  if (s->owner != g_owner) return CF_ERR_PERM;
  *out = s;
  return CF_OK;
}

static int spm_supported(void) {
  const cf_caps_t *c = cf_rt_caps();
  return c && (c->flags & CF_CAP_SPM) && c->spm_isa_version == CF_SPM_ISA_VERSION;
}

/* [off, off + bytes) inside the window, overflow-safe */
static int in_window(const rt_slot_t *s, size_t off, size_t bytes) {
  return off <= s->bytes && bytes <= s->bytes - off;
}

int cf_spm_alloc(size_t bytes, unsigned flags, cf_spm_handle_t *out) {
  cf_mon_spm_grant_t g;
  uint64_t nways;
  unsigned i;
  long rc;
  if (!out) return CF_ERR_INVAL;
  *out = CF_SPM_HANDLE_INVALID;
  if (flags != 0 || bytes == 0) return CF_ERR_INVAL; /* runtime_api.alloc_flags_rule */
  if (!spm_supported()) return CF_ERR_NOTSUP;
  nways = CF_DIV_UP((uint64_t)bytes, (uint64_t)CF_SPM_WAY_BYTES);
  if (nways > CF_SPM_MAX_SPM_WAYS) return CF_ERR_NOSPC;
  for (i = 0; i < CF_RT_MAX_HANDLES && g_slot[i].live; i++) {
  }
  if (i == CF_RT_MAX_HANDLES) return CF_ERR_NOSPC;
  rc = cf_mcall(CF_MCALL_SPM_ALLOC, nways, (uintptr_t)&g, 0, 0);
  if (rc != CF_OK) return (int)rc;
  g_owner = g.owner_id;
  g_slot[i].live = 1;
  g_slot[i].way_mask = g.way_mask;
  g_slot[i].off = g.spm_off;
  g_slot[i].bytes = g.bytes;
  g_slot[i].owner = g.owner_id;
  g_slot[i].grant = g.grant_id;
  *out = ((uint64_t)g_slot[i].gen << 32) | (uint64_t)(i + 1u);
  return CF_OK;
}

int cf_spm_release(cf_spm_handle_t h, unsigned preserve) {
  rt_slot_t *s;
  long rc = lookup(h, &s);
  if (rc != CF_OK) return (int)rc;
  cf_fence_rw(); /* drain this thread's bridges before revoking (spm_deallocate drains as well) */
  rc = cf_mcall(CF_MCALL_SPM_RELEASE, s->way_mask, preserve ? 1u : 0u, s->grant, 0);
  if (rc != CF_OK) return (int)rc;
  s->live = 0;
  s->gen++; /* stale handles now fail with CF_ERR_BADHANDLE */
  return CF_OK;
}

int cf_spm_window(cf_spm_handle_t h, uint64_t *abs_off, uint64_t *bytes) {
  rt_slot_t *s;
  int rc = lookup(h, &s);
  if (rc != CF_OK) return rc;
  if (abs_off) *abs_off = s->off;
  if (bytes) *bytes = s->bytes;
  return CF_OK;
}

/* vlenb-chunked masked transfers for unaligned/odd-sized ranges: only bytes of the range are
 * active (v0.t), so neighbouring SPM bytes and regular memory outside the range are untouched. */
static void copy_in_masked(uint64_t abs, const unsigned char *src, size_t n) {
  size_t vb = (size_t)cf_read_vlenb();
  while (n) {
    uint64_t chunk = abs & ~(uint64_t)(vb - 1u);
    size_t lo = (size_t)(abs - chunk), hi = CF_MIN(vb, lo + n), adv = hi - lo;
    cf_spm_st_range_masked(chunk, (uintptr_t)src - lo, lo, hi);
    CF_SPM_COUNT(spm_st, 1);
    abs += adv;
    src += adv;
    n -= adv;
  }
}

static void copy_out_masked(unsigned char *dst, uint64_t abs, size_t n) {
  size_t vb = (size_t)cf_read_vlenb();
  while (n) {
    uint64_t chunk = abs & ~(uint64_t)(vb - 1u);
    size_t lo = (size_t)(abs - chunk), hi = CF_MIN(vb, lo + n), adv = hi - lo;
    cf_spm_ld_range_masked((uintptr_t)dst - lo, chunk, lo, hi);
    CF_SPM_COUNT(spm_ld, 1);
    abs += adv;
    dst += adv;
    n -= adv;
  }
}

int cf_spm_copy_in(cf_spm_handle_t h, size_t spm_off, const void *regular_src, size_t bytes) {
  rt_slot_t *s;
  uint64_t abs;
  const unsigned char *src = (const unsigned char *)regular_src;
  int rc = lookup(h, &s);
  if (rc != CF_OK) return rc;
  if (!in_window(s, spm_off, bytes)) return CF_ERR_INVAL;
  if (bytes == 0) return CF_OK;
  if (!src) return CF_ERR_FAULT;
  abs = s->off + spm_off;
  /* 64 B-aligned whole slots: coherent non-allocating bridges (spm_cp) */
  while (bytes >= CF_BRIDGE_BYTES && (abs % CF_BRIDGE_BYTES) == 0 && ((uintptr_t)src % CF_BRIDGE_BYTES) == 0) {
    cf_spm_cp(src, abs);
    CF_SPM_COUNT(spm_cp, 1);
    abs += CF_BRIDGE_BYTES;
    src += CF_BRIDGE_BYTES;
    bytes -= CF_BRIDGE_BYTES;
  }
  if (bytes) copy_in_masked(abs, src, bytes);
  return CF_OK;
}

int cf_spm_copy_out(void *regular_dst, cf_spm_handle_t h, size_t spm_off, size_t bytes) {
  rt_slot_t *s;
  uint64_t abs;
  unsigned char *dst = (unsigned char *)regular_dst;
  int rc = lookup(h, &s);
  if (rc != CF_OK) return rc;
  if (!in_window(s, spm_off, bytes)) return CF_ERR_INVAL;
  if (bytes == 0) return CF_OK;
  if (!dst) return CF_ERR_FAULT;
  abs = s->off + spm_off;
  while (bytes >= CF_BRIDGE_BYTES && (abs % CF_BRIDGE_BYTES) == 0 && ((uintptr_t)dst % CF_BRIDGE_BYTES) == 0) {
    cf_spm_wb(abs, dst);
    CF_SPM_COUNT(spm_wb, 1);
    abs += CF_BRIDGE_BYTES;
    dst += CF_BRIDGE_BYTES;
    bytes -= CF_BRIDGE_BYTES;
  }
  if (bytes) copy_out_masked(dst, abs, bytes);
  return CF_OK;
}

/* Single-register forms: spm_off % vlenb == 0 and the whole vlenb span inside the window (the
 * hardware bounds check covers [spm_off, spm_off + vlenb) independent of vl). */
static int vector_args(cf_spm_handle_t h, rt_slot_t **s, size_t spm_off, const void *p, size_t active_bytes) {
  size_t vb = (size_t)cf_read_vlenb();
  int rc = lookup(h, s);
  if (rc != CF_OK) return rc;
  if (active_bytes > vb || (spm_off % vb) != 0 || !in_window(*s, spm_off, vb)) return CF_ERR_INVAL;
  if (!p && active_bytes) return CF_ERR_FAULT;
  return CF_OK;
}

int cf_spm_load_vector(cf_spm_handle_t h, size_t spm_off, void *vector_result, size_t active_bytes) {
  rt_slot_t *s;
  int rc = vector_args(h, &s, spm_off, vector_result, active_bytes);
  if (rc != CF_OK) return rc;
  cf_spm_ld_bytes(vector_result, s->off + spm_off, active_bytes);
  CF_SPM_COUNT(spm_ld, 1);
  return CF_OK;
}

int cf_spm_store_vector(cf_spm_handle_t h, size_t spm_off, const void *vector_src, size_t active_bytes) {
  rt_slot_t *s;
  int rc = vector_args(h, &s, spm_off, vector_src, active_bytes);
  if (rc != CF_OK) return rc;
  cf_spm_st_bytes(s->off + spm_off, vector_src, active_bytes);
  CF_SPM_COUNT(spm_st, 1);
  return CF_OK;
}

/* fence rw,rw orders this hart's SPM and bridge traffic and waits for retained post-retirement
 * bridge records (ISA-10): every earlier spm_wb is visible to later regular loads. */
int cf_spm_fence(cf_spm_handle_t h) {
  rt_slot_t *s;
  int rc = lookup(h, &s);
  if (rc != CF_OK) return rc;
  cf_fence_rw();
  return CF_OK;
}

#else /* baseline build: zero SPM instructions, clean NOT_SUPPORTED (BE-07, SW-001..004) */

int cf_spm_alloc(size_t bytes, unsigned flags, cf_spm_handle_t *out) {
  (void)bytes; (void)flags;
  if (out) *out = CF_SPM_HANDLE_INVALID;
  return CF_ERR_NOTSUP;
}
int cf_spm_release(cf_spm_handle_t h, unsigned preserve) { (void)h; (void)preserve; return CF_ERR_NOTSUP; }
int cf_spm_window(cf_spm_handle_t h, uint64_t *abs_off, uint64_t *bytes) {
  (void)h; (void)abs_off; (void)bytes;
  return CF_ERR_NOTSUP;
}
int cf_spm_copy_in(cf_spm_handle_t h, size_t o, const void *s, size_t n) { (void)h; (void)o; (void)s; (void)n; return CF_ERR_NOTSUP; }
int cf_spm_copy_out(void *d, cf_spm_handle_t h, size_t o, size_t n) { (void)d; (void)h; (void)o; (void)n; return CF_ERR_NOTSUP; }
int cf_spm_load_vector(cf_spm_handle_t h, size_t o, void *r, size_t n) { (void)h; (void)o; (void)r; (void)n; return CF_ERR_NOTSUP; }
int cf_spm_store_vector(cf_spm_handle_t h, size_t o, const void *s, size_t n) { (void)h; (void)o; (void)s; (void)n; return CF_ERR_NOTSUP; }
int cf_spm_fence(cf_spm_handle_t h) { (void)h; return CF_ERR_NOTSUP; }

#endif /* CF_VARIANT_CF */

#else /* CF_PRIVILEGED */
/* ============================ OSK-012 context-switch helpers ================================ */

#define WAY_SLOTS (CF_SPM_WAY_BYTES / CF_SPM_SLOT_BYTES)

int cf_spm_drain_bridges(uint64_t max_polls) {
  uint64_t i;
  cf_fence_rw();
  for (i = 0; i < max_polls; i++)
    if (CF_SPM_STATUS_FIELD(cf_csr_read_spm_status(), PENDING_BRIDGES) == 0) return CF_OK;
  return CF_ERR_TIMEDOUT;
}

/* in-window test for the 64 B slot at absolute spm_off */
static int slot_in_window(uint64_t off, uint64_t base, uint64_t bound) {
  return base <= off && off + CF_SPM_SLOT_BYTES <= bound && off + CF_SPM_SLOT_BYTES > off;
}

int cf_spm_ctx_verify(const cf_spm_ctx_t *ctx) {
  uint64_t ctl = cf_csr_read_spm_ctl(), base = cf_csr_read_spm_base(), bound = cf_csr_read_spm_bound();
  unsigned active = CF_SPM_CTL_FIELD(ctl, ACTIVE_WAYS);
  if (CF_SPM_CTL_FIELD(ctl, OWNER_ID) != ctx->owner_id) return CF_ERR_PERM;
  if (ctx->way_mask & ~active) return CF_ERR_PROTO;
  if (base < bound) {
    uint64_t w;
    for (w = base / CF_SPM_WAY_BYTES; w <= (bound - 1u) / CF_SPM_WAY_BYTES; w++)
      if (w >= CF_SPM_L2_WAYS || !(ctx->way_mask & (1u << w))) return CF_ERR_PERM;
  }
  return CF_OK;
}

int cf_spm_ctx_save(cf_spm_ctx_t *ctx, int spill) {
  uint64_t ctl, base, bound;
  unsigned w, k, set;
  int rc;
  cf_priv_fault_t f;
  /* 1-2: drained boundary (older SPM accesses, both LSQ domains, retained bridge records) */
  rc = cf_spm_drain_bridges(1u << 20);
  if (rc != CF_OK) return rc;
  /* 3: save the RW fields of spm_ctl (never the raw word) and the window/backing CSRs */
  ctl = cf_csr_read_spm_ctl();
  base = cf_csr_read_spm_base();
  bound = cf_csr_read_spm_bound();
  ctx->enable = (uint8_t)CF_SPM_CTL_FIELD(ctl, ENABLE);
  ctx->preserve_default = (uint8_t)CF_SPM_CTL_FIELD(ctl, PRESERVE_DEFAULT);
  ctx->owner_id = CF_SPM_CTL_FIELD(ctl, OWNER_ID);
  ctx->base = base;
  ctx->bound = bound;
  ctx->backing = cf_csr_read_spm_backing();
  if (!ctx->backing_kva) ctx->backing_kva = (void *)(uintptr_t)ctx->backing;
  /* ctx->way_mask comes from the thread descriptor; it must be a subset of ACTIVE_WAYS */
  if (ctx->way_mask & ~CF_SPM_CTL_FIELD(ctl, ACTIVE_WAYS)) return CF_ERR_PROTO;
  /* latch and W1C-clear the hardware fault history (csrrc touches only FAULTS) */
  ctx->latched_faults |= (uint8_t)CF_SPM_CTL_FIELD(ctl, FAULTS);
  (void)cf_csr_clear_spm_ctl(CF_SPM_CTL_FAULTS_MASK);
  ctx->spilled = 0;
  ctx->valid = 1;
  if (!spill || !ctx->way_mask) return CF_OK; /* 4a: retain owner-tagged ways */
  /* 4b: spill.  Zero-fill the in-window backing lines first so lines the spill does not write
   * (unconverted slots) hold deterministic zeros, then fence, then deallocate with PRESERVE. */
  if (ctx->backing % CF_SPM_BACKING_PTR_ALIGN_BYTES) return CF_ERR_INVAL;
  for (w = 0, k = 0; w < CF_SPM_L2_WAYS; w++) {
    if (!(ctx->way_mask & (1u << w))) continue;
    for (set = 0; set < WAY_SLOTS; set++) {
      uint64_t off = (uint64_t)w * CF_SPM_WAY_BYTES + (uint64_t)set * CF_SPM_SLOT_BYTES;
      if (slot_in_window(off, base, bound)) {
        uint64_t *line = (uint64_t *)((char *)ctx->backing_kva + (size_t)k * CF_SPM_WAY_BYTES +
                                      (size_t)set * CF_SPM_SLOT_BYTES);
        unsigned q;
        for (q = 0; q < CF_SPM_SLOT_BYTES / 8u; q++) ((volatile uint64_t *)line)[q] = 0;
      }
    }
    k++;
  }
  cf_fence_rw();
  cf_priv_guard_begin();
  (void)cf_spm_deallocate(CF_WAY_OPERAND(ctx->way_mask, 1));
  if (cf_priv_guard_end(&f)) {
    /* BUS_DENIED_CORRUPT keeps a committed prefix; never refill it - the caller retries */
    return (f.tval >> CF_SPM_FAULT_TVAL_SUBCODE_SHIFT) == CF_SPM_FAULT_BUS_DENIED_CORRUPT ? CF_ERR_IO : CF_ERR_INVAL;
  }
  ctx->spilled = 1; /* recorded only after spm_deallocate succeeded */
  return CF_OK;
}

int cf_spm_ctx_restore(cf_spm_ctx_t *ctx) {
  cf_priv_fault_t f;
  int rc;
  if (!ctx->valid) return CF_ERR_INVAL;
  /* window and backing first (both paths) */
  (void)cf_csr_swap_spm_base(ctx->base);
  (void)cf_csr_swap_spm_bound(ctx->bound);
  (void)cf_csr_swap_spm_backing(ctx->backing);
  if (ctx->spilled) {
    unsigned w, k, set;
    /* same absolute ways */
    cf_priv_guard_begin();
    (void)cf_spm_allocate(CF_WAY_OPERAND(ctx->way_mask, 0));
    if (cf_priv_guard_end(&f)) return CF_ERR_BUSY;
    /* incoming OWNER_ID + ENABLE = 1 (FAULTS field 0 = preserve) strictly before any spm_cp */
    (void)cf_csr_swap_spm_ctl(cf_spm_ctl_compose(1u, ctx->preserve_default, ctx->owner_id));
    /* refill only the spilled slots inside the saved window from the compacted backing image */
#if CF_VARIANT_CF
    for (w = 0, k = 0; w < CF_SPM_L2_WAYS; w++) {
      if (!(ctx->way_mask & (1u << w))) continue;
      for (set = 0; set < WAY_SLOTS; set++) {
        uint64_t off = (uint64_t)w * CF_SPM_WAY_BYTES + (uint64_t)set * CF_SPM_SLOT_BYTES;
        if (slot_in_window(off, ctx->base, ctx->bound))
          cf_spm_cp((const char *)ctx->backing_kva + (size_t)k * CF_SPM_WAY_BYTES + (size_t)set * CF_SPM_SLOT_BYTES, off);
      }
      k++;
    }
#endif
    /* every refill bridge installed before the thread (or a later save) can observe the slots */
    rc = cf_spm_drain_bridges(1u << 20);
    if (rc != CF_OK) return rc;
    if (!ctx->enable) (void)cf_csr_clear_spm_ctl(CF_SPM_CTL_ENABLE_MASK);
    ctx->spilled = 0;
  } else {
    (void)cf_csr_swap_spm_ctl(cf_spm_ctl_compose(ctx->enable, ctx->preserve_default, ctx->owner_id));
  }
  return cf_spm_ctx_verify(ctx);
}

#endif /* CF_PRIVILEGED */
