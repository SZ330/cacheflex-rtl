/*
 * monitor_svc.c - bare-metal monitor services behind the monitor-call ABI (monitor_abi.h).
 *
 * The monitor owns every privileged SPM operation for non-preemptive bring-up (OSK-001..003):
 * way allocation (never overcommitting, always leaving >= 1 normal way), the owner window CSRs,
 * spill backing buffers from the CF_SPILL_BACKING pool, cooperative context switches through the
 * OSK-012 helpers, the 32-byte capability record, and the release of every way on the halt path
 * (cf_mon_spm_teardown, SW-010..013).  CF builds compile this file with
 * CF_PRIVILEGED; baseline builds compile it without SPM support (every SPM call -> NOT_SUPPORTED).
 */
#include "monitor.h"

#include "cacheflex_memmap.h"
#include "cacheflex_rt.h"
#include "cf_util.h"

#if CF_VARIANT_CF && !defined(CF_PRIVILEGED)
#error "CF builds compile monitor_svc.c with CF_PRIVILEGED"
#endif

#define CF_MON_BACKING_BYTES ((uint64_t)CF_SPM_L2_BYTES) /* one full-L2 spill image per context */
CF_STATIC_ASSERT(CF_MON_MAX_CONTEXTS * CF_MON_BACKING_BYTES <= CF_MM_CF_SPILL_BACKING_SIZE,
                 "spill backing pool holds every monitor context");

/* Way bookkeeping.  A context has one [spm_base, spm_bound) window, and OSK-012 restore verifies
 * that the window lies inside the context's ways, so ways[s] is always one contiguous run: new
 * allocations extend the run, and a handle released from inside the run is wiped (or spilled) and
 * re-allocated as a parked way (held, no handle) until a release at the run's edge frees it.
 * Every allocation is a grant with a fresh id (the owner generation of OSK-004..008); a release
 * must name the current context's grant of exactly those ways, so a handle of another context
 * that happens to cover the same absolute ways can never release them (IC-004). */
typedef struct {
  unsigned cur;                         /* current context slot */
  uint8_t ways[CF_MON_MAX_CONTEXTS];    /* per-context way descriptor (OSK-004..008): one run */
  uint8_t parked[CF_MON_MAX_CONTEXTS];  /* ways of ways[s] without a live handle (interior) */
  uint8_t resident;                     /* ways currently allocated in hardware */
  uint64_t grant[CF_MON_MAX_CONTEXTS][CF_SPM_L2_WAYS]; /* grant id of each live way (0 = none) */
  uint64_t last_grant;                  /* grant ids are never reused */
#if CF_VARIANT_CF
  cf_spm_ctx_t ctx[CF_MON_MAX_CONTEXTS];
#endif
} mon_state_t;

static mon_state_t M;

static void mon_sink(void *ctx, const char *s, size_t n) {
  (void)ctx;
  cf_platform_write(s, n);
}

int cf_mon_printf(const char *fmt, ...) {
  va_list ap;
  int r;
  va_start(ap, fmt);
  r = cf_vformat(mon_sink, (void *)0, fmt, ap);
  va_end(ap);
  return r;
}

static unsigned popcount8(unsigned v) {
  unsigned n = 0;
  for (v &= 0xFFu; v; v &= v - 1u) n++;
  return n;
}


static long query_caps(uint64_t uptr) {
  const cf_mon_hwinfo_t *hw = cf_platform_hwinfo();
  cf_caps_t *c = (cf_caps_t *)(uintptr_t)uptr;
  if (!cf_platform_user_range_ok(uptr, sizeof(*c))) return CF_ERR_FAULT;
  if ((c->abi_version >> 16) != (CF_PROJECT_ABI_VERSION >> 16)) return CF_ERR_PROTO; /* fail closed */
  c->abi_version = CF_PROJECT_ABI_VERSION;
  c->spm_isa_version = hw->cf_present ? CF_SPM_ISA_VERSION : 0u;
  c->hardware_profile_id = hw->hw_profile_code;
  c->vlen_bits = hw->vlenb * 8u;
  c->max_l2_ways = hw->cf_present ? (uint32_t)((hw->spm_status & CF_SPM_STATUS_MAX_WAYS_MASK) >> CF_SPM_STATUS_MAX_WAYS_SHIFT) : 0u;
  c->active_spm_ways = popcount8(M.ways[M.cur]);
  c->spm_slot_bytes = CF_SPM_SLOT_BYTES;
  c->flags = CF_CAP_RVV | (hw->cf_present ? CF_CAP_SPM : 0u) | (hw->fp16_vector ? CF_CAP_FP16_VECTOR : 0u);
  /* CF_CAP_PRECISE_VECTOR_TRAPS is never claimed by firmware: it needs RTL evidence (ISA_ABI 3). */
  return CF_OK;
}

#if CF_VARIANT_CF
static uint64_t owner_of(unsigned slot) { return CF_MON_OWNER_BASE + slot; }
static uint64_t backing_of(unsigned slot) { return cf_platform_backing_base() + (uint64_t)slot * CF_MON_BACKING_BYTES; }

static void mon_fatal(const char *why) {
  cf_mon_printf("[cf-monitor] FATAL: %s (fail closed, OSK-012)\n", why);
  cf_platform_exit(0x300);
}

/* every way from the lowest to the highest set bit of v (0 when v is empty) */
static uint8_t hull8(unsigned v) {
  unsigned w, lo = CF_SPM_L2_WAYS, hi = 0, m = 0;
  for (w = 0; w < CF_SPM_L2_WAYS; w++)
    if (v & (1u << w)) {
      if (lo == CF_SPM_L2_WAYS) lo = w;
      hi = w + 1u;
    }
  for (w = lo; w < hi; w++) m |= 1u << w;
  return (uint8_t)m;
}

/* privileged way op under the trap guard; a fault here means hardware and monitor disagree */
static void ways_op(int allocate, uint8_t mask, const char *why) {
  cf_priv_fault_t f;
  cf_priv_guard_begin();
  if (allocate)
    (void)cf_spm_allocate(CF_WAY_OPERAND(mask, 0));
  else
    (void)cf_spm_deallocate(CF_WAY_OPERAND(mask, 0));
  if (cf_priv_guard_end(&f)) mon_fatal(why);
}

/* window CSRs cover the current context's run of ways (empty when it owns none) */
static void set_window(unsigned slot) {
  unsigned w, lo = CF_SPM_L2_WAYS, hi = 0;
  for (w = 0; w < CF_SPM_L2_WAYS; w++)
    if (M.ways[slot] & (1u << w)) {
      if (lo == CF_SPM_L2_WAYS) lo = w;
      hi = w + 1u;
    }
  if (lo == CF_SPM_L2_WAYS) lo = hi = 0;
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, (uint64_t)lo * CF_SPM_WAY_BYTES);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, (uint64_t)hi * CF_SPM_WAY_BYTES);
}

static long spm_alloc(uint64_t nways, uint64_t uptr) {
  cf_mon_spm_grant_t *g = (cf_mon_spm_grant_t *)(uintptr_t)uptr;
  unsigned top, w, mask = 0, maxspm = CF_SPM_L2_WAYS - CF_SPM_MIN_NORMAL_WAYS;
  uint8_t mine = M.ways[M.cur], parked = M.parked[M.cur], fresh;
  cf_priv_fault_t f;
  uint64_t rd;
  if (!cf_platform_hwinfo()->cf_present) return CF_ERR_NOTSUP;
  if (!cf_platform_user_range_ok(uptr, sizeof(*g))) return CF_ERR_FAULT;
  if (nways == 0 || nways > maxspm) return CF_ERR_INVAL;
  /* highest contiguous run of ways that are free (or parked here) and keep this context's ways
   * one run, so its window covers exactly its ways (way 0 stays a normal cache way longest) */
  for (top = CF_SPM_L2_WAYS; top >= nways && !mask; top--) {
    unsigned run = 0;
    for (w = top - (unsigned)nways; w < top; w++) run |= 1u << w;
    if ((run & M.resident & ~parked) || hull8(mine | run) != (uint8_t)(mine | run)) continue;
    if (popcount8(M.resident) + popcount8(run & ~parked) > maxspm) continue; /* never overcommit */
    mask = run;
  }
  if (!mask) return CF_ERR_NOSPC;
  fresh = (uint8_t)(mask & ~parked); /* parked ways are already allocated (and wiped) */
  /* owner tag + enable for the current context, backing buffer for its spills */
  (void)cf_csr_swap_spm_backing(backing_of(M.cur));
  (void)cf_csr_swap_spm_ctl(cf_spm_ctl_compose(1u, 0u, (unsigned)owner_of(M.cur)));
  if (fresh) {
    cf_priv_guard_begin();
    rd = cf_spm_allocate(CF_WAY_OPERAND(fresh, 0));
    if (cf_priv_guard_end(&f)) return CF_ERR_BUSY;
    if ((rd & fresh) != fresh) return CF_ERR_IO;
  }
  M.ways[M.cur] |= (uint8_t)mask;
  M.parked[M.cur] &= (uint8_t)~mask;
  M.resident |= (uint8_t)mask;
  set_window(M.cur);
  M.last_grant++;
  for (w = 0; w < CF_SPM_L2_WAYS; w++)
    if (mask & (1u << w)) M.grant[M.cur][w] = M.last_grant;
  for (w = 0; w < CF_SPM_L2_WAYS && !(mask & (1u << w)); w++) {
  }
  g->way_mask = mask;
  g->spm_off = (uint64_t)w * CF_SPM_WAY_BYTES;
  g->bytes = nways * CF_SPM_WAY_BYTES;
  g->owner_id = owner_of(M.cur);
  g->window_base = cf_csr_read_spm_base();
  g->window_bound = cf_csr_read_spm_bound();
  g->grant_id = M.last_grant;
  return CF_OK;
}

/* mask is exactly the ways of grant `id` of the current context */
static int is_grant(uint64_t mask, uint64_t id) {
  unsigned w;
  if (!id || id > M.last_grant) return 0;
  for (w = 0; w < CF_SPM_L2_WAYS; w++)
    if ((unsigned)((mask >> w) & 1u) != (unsigned)(M.grant[M.cur][w] == id)) return 0;
  return 1;
}

static long spm_release(uint64_t mask, uint64_t preserve, uint64_t id) {
  cf_priv_fault_t f;
  uint8_t live = (uint8_t)(M.ways[M.cur] & ~M.parked[M.cur]), left, keep, drop, repark;
  unsigned w;
  if (!cf_platform_hwinfo()->cf_present) return CF_ERR_NOTSUP;
  if (!mask || (mask >> CF_SPM_L2_WAYS) || preserve > 1u) return CF_ERR_INVAL;
  /* only the current context's own grant: another context's handle on the same absolute ways,
   * a stale grant id or a partial mask is refused before any state changes */
  if ((mask & ~(uint64_t)live) || !is_grant(mask, id)) return CF_ERR_PERM;
  if (preserve) {
    /* deterministic backing image: zero-fill the spill range, then spill the live slots */
    uint64_t *p = (uint64_t *)(uintptr_t)backing_of(M.cur);
    uint64_t i, n = (uint64_t)popcount8((unsigned)mask) * CF_SPM_WAY_BYTES / 8u;
    for (i = 0; i < n; i++) ((volatile uint64_t *)p)[i] = 0;
    (void)cf_csr_swap_spm_backing(backing_of(M.cur));
  }
  cf_fence_rw();
  cf_priv_guard_begin();
  (void)cf_spm_deallocate(CF_WAY_OPERAND(mask, preserve));
  if (cf_priv_guard_end(&f)) return CF_ERR_IO;
  /* the context keeps the run spanned by its remaining live ways: parked ways outside it return to
   * the normal cache; released ways inside it (wiped or spilled above) are re-allocated, parked */
  left = (uint8_t)(live & ~mask);
  keep = hull8(left);
  drop = (uint8_t)(M.parked[M.cur] & ~keep);
  repark = (uint8_t)(mask & keep);
  if (drop) ways_op(0, drop, "cannot free parked ways");
  if (repark) ways_op(1, repark, "cannot park released interior ways");
  M.resident = (uint8_t)((M.resident & ~M.ways[M.cur]) | keep);
  M.ways[M.cur] = keep;
  M.parked[M.cur] = (uint8_t)(keep & ~left);
  for (w = 0; w < CF_SPM_L2_WAYS; w++)
    if (mask & (1u << w)) M.grant[M.cur][w] = 0;
  set_window(M.cur);
  return CF_OK;
}

/* Undo a switch whose incoming restore failed after the outgoing save succeeded: give back the
 * ways the incoming context acquired (its backing image is untouched by the refill and stays
 * authoritative), then re-install the outgoing context, refilling it if it was spilled.  The
 * outgoing context stays current with every way it held live again, or the monitor stops. */
static long ctx_switch_undo(cf_spm_ctx_t *out, cf_spm_ctx_t *in, uint8_t in_was_spilled, long err) {
  cf_priv_fault_t f;
  if (in_was_spilled) {
    uint8_t got = (uint8_t)(CF_SPM_CTL_FIELD(cf_csr_read_spm_ctl(), ACTIVE_WAYS) & in->way_mask & ~M.resident);
    if (got) {
      (void)cf_spm_drain_bridges(1u << 20);
      cf_priv_guard_begin();
      (void)cf_spm_deallocate(CF_WAY_OPERAND(got, 0));
      if (cf_priv_guard_end(&f)) mon_fatal("cannot return the incoming context's ways");
    }
    in->spilled = 1;
  }
  if (cf_spm_ctx_restore(out) != CF_OK) mon_fatal("cannot re-install the outgoing context");
  M.resident |= out->way_mask;
  return err;
}

/* Cooperative switch between bare-metal contexts using the OSK-012 protocol.  Every check that
 * can refuse the switch runs before the outgoing context is touched: a refused switch leaves the
 * caller current with its ways live and its handles valid. */
static long ctx_switch(uint64_t next, uint64_t spill) {
  cf_spm_ctx_t *out, *in;
  uint8_t held, in_was_spilled;
  int rc;
  if (!cf_platform_hwinfo()->cf_present) return CF_ERR_NOTSUP;
  if (next >= CF_MON_MAX_CONTEXTS || spill > 1u) return CF_ERR_INVAL;
  if (next == M.cur) return CF_OK;
  out = &M.ctx[M.cur];
  in = &M.ctx[next];
  /* a spilled incoming context needs its absolute ways back; ways still held after this save
   * (other retained contexts, and the outgoing ones unless they are spilled) refuse the switch:
   * a way held by another context is first freed by spilling that context */
  held = (uint8_t)(M.resident & ~(spill ? M.ways[M.cur] : 0u));
  if (in->valid && in->spilled && (in->way_mask & held)) return CF_ERR_BUSY;
  out->way_mask = M.ways[M.cur];
  out->backing_kva = (void *)(uintptr_t)backing_of(M.cur);
  rc = cf_spm_ctx_save(out, (int)spill);
  if (rc != CF_OK) return rc; /* not spilled: ACTIVE_WAYS unchanged, the caller stays current */
  if (out->spilled) M.resident &= (uint8_t)~out->way_mask;
  if (in->valid) {
    in_was_spilled = in->spilled;
    rc = cf_spm_ctx_restore(in);
    if (rc != CF_OK) return ctx_switch_undo(out, in, in_was_spilled, rc);
    M.resident |= in->way_mask;
  } else {
    /* fresh context: empty window, its own backing buffer and owner tag, SPM disabled */
    (void)cf_csr_swap_spm_base(0);
    (void)cf_csr_swap_spm_bound(0);
    (void)cf_csr_swap_spm_backing(backing_of((unsigned)next));
    (void)cf_csr_swap_spm_ctl(cf_spm_ctl_compose(0u, 0u, (unsigned)owner_of((unsigned)next)));
  }
  M.cur = (unsigned)next;
  return CF_OK;
}
#endif /* CF_VARIANT_CF */

void cf_mon_reset(void) {
  unsigned i;
  M.cur = 0;
  M.resident = 0;
  for (i = 0; i < CF_MON_MAX_CONTEXTS; i++) {
    unsigned w;
    M.ways[i] = M.parked[i] = 0;
    for (w = 0; w < CF_SPM_L2_WAYS; w++) M.grant[i][w] = 0;
  }
#if CF_VARIANT_CF
  for (i = 0; i < CF_MON_MAX_CONTEXTS; i++) {
    M.ctx[i].valid = 0;
    M.ctx[i].latched_faults = 0;
  }
  if (cf_platform_hwinfo()->cf_present) {
    (void)cf_csr_swap_spm_base(0);
    (void)cf_csr_swap_spm_bound(0);
    (void)cf_csr_swap_spm_backing(backing_of(0));
    (void)cf_csr_swap_spm_ctl(cf_spm_ctl_compose(0u, 0u, (unsigned)owner_of(0)));
  }
#endif
}

/* SW-010..013 (and HREG-01..07: the guest cleans / fences before DONE): every halt path - normal exit,
 * fatal trap, monitor or boot failure - returns the SPM to the cache before the run reports DONE or
 * TRAPPED.  Bridges are drained, then every way still allocated in hardware (ACTIVE_WAYS: the current
 * context's live and parked ways and those of retained contexts alike) is deallocated with preserve = 0,
 * so its X-state slots are wiped and no SPM data outlives the run, and the monitor state is reset
 * (window closed, SPM disabled).  It runs once: a later call (cf_platform_exit after fatal_trap) returns
 * the first result, and a call re-entered from a trap taken inside the teardown fails. */
int cf_mon_spm_teardown(uint8_t *released) {
#if CF_VARIANT_CF
  static int state, result; /* state: 0 not run, 1 running, 2 done */
  static uint8_t freed;
  cf_priv_fault_t f;
  uint64_t ctl;
  if (state == 1) {
    *released = 0;
    return 1;
  }
  if (state == 0) {
    state = 1;
    if (cf_platform_hwinfo()->cf_present) {
      if (cf_spm_drain_bridges(1u << 20) != CF_OK) result |= 1;
      freed = (uint8_t)CF_SPM_CTL_FIELD(cf_csr_read_spm_ctl(), ACTIVE_WAYS);
      if (freed) {
        cf_priv_guard_begin();
        (void)cf_spm_deallocate(CF_WAY_OPERAND(freed, 0));
        if (cf_priv_guard_end(&f)) result |= 2;
      }
      cf_mon_reset();
      ctl = cf_csr_read_spm_ctl();
      if (CF_SPM_CTL_FIELD(ctl, ACTIVE_WAYS) || CF_SPM_CTL_FIELD(ctl, ENABLE)) result |= 4;
    }
    state = 2;
  }
  *released = freed;
  return result;
#else
  *released = 0;
  return 0;
#endif
}

const char *cf_mon_boot_mismatch(const cf_abi_stamp_t *st, const cf_mon_hwinfo_t *hw) {
  if (st->magic != CF_ABI_STAMP_MAGIC || (st->project_abi_version >> 16) != (CF_PROJECT_ABI_VERSION >> 16))
    return "ABI stamp magic/project_abi_version";
  if (st->vlen_bits != hw->vlenb * 8u) return "ABI stamp vlen_bits != hardware vlenb * 8";
#if CF_VARIANT_CF
  if (st->hardware_profile_code != hw->hw_profile_code) return "ABI stamp hardware profile != hardware";
#endif
  if (!hw->fp16_vector) return "FP16 vector probe (vfwcvt.f.f.v / vfwmacc.vv / vfncvt.f.f.w, e16) trapped or gave a wrong result";
  return (const char *)0;
}

long cf_mon_dispatch(long n, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t *val) {
  (void)a2;
  *val = 0;
  switch (n) {
  case CF_MCALL_GET_VERSION:
    *val = CF_MCALL_ABI_VERSION;
    return CF_OK;
  case CF_MCALL_EXIT:
    cf_platform_exit((long)a0);
  case CF_MCALL_WRITE:
    if (!cf_platform_user_range_ok(a0, (size_t)a1)) return CF_ERR_FAULT;
    cf_platform_write((const char *)(uintptr_t)a0, (size_t)a1);
    return CF_OK;
  case CF_MCALL_QUERY_CAPS:
    return query_caps(a0);
  case CF_MCALL_EXPECT_TRAP:
    return cf_platform_expect_trap(a0);
  case CF_MCALL_TRAP_RESULT:
    if (!cf_platform_user_range_ok(a0, sizeof(cf_mon_trap_record_t))) return CF_ERR_FAULT;
    return cf_platform_trap_result((cf_mon_trap_record_t *)(uintptr_t)a0);
#if CF_VARIANT_CF
  case CF_MCALL_SPM_ALLOC:
    return spm_alloc(a0, a1);
  case CF_MCALL_SPM_RELEASE:
    return spm_release(a0, a1, a2);
  case CF_MCALL_SPM_STATUS:
    if (!cf_platform_hwinfo()->cf_present) return CF_ERR_NOTSUP;
    *val = cf_csr_read_spm_status();
    return CF_OK;
  case CF_MCALL_SPM_CTL:
    if (!cf_platform_hwinfo()->cf_present) return CF_ERR_NOTSUP;
    *val = cf_csr_read_spm_ctl();
    return CF_OK;
  case CF_MCALL_SPM_DRAIN:
    if (!cf_platform_hwinfo()->cf_present) return CF_ERR_NOTSUP;
    return cf_spm_drain_bridges(1u << 20);
  case CF_MCALL_CTX_SWITCH: {
    long rc = ctx_switch(a0, a1);
    *val = owner_of(M.cur); /* the runtime scopes its handles to the context now current */
    return rc;
  }
#else
  case CF_MCALL_SPM_ALLOC:
  case CF_MCALL_SPM_RELEASE:
  case CF_MCALL_SPM_STATUS:
  case CF_MCALL_SPM_CTL:
  case CF_MCALL_SPM_DRAIN:
  case CF_MCALL_CTX_SWITCH:
    (void)a1;
    return CF_ERR_NOTSUP;
#endif
  default:
    return CF_ERR_INVAL;
  }
}
