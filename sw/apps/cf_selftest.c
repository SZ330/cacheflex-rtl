/*
 * cf_selftest.c - runtime / monitor self-test (SW-T01, SW-T02, SW-T05, SW-T06, SW-T07, CC-T05,
 * OSK-012 on bare metal).
 *
 *  - cf_query_caps vs the running hardware profile; BL images: every cf_spm_* is NOT_SUPPORTED;
 *  - CF images: argument validation, odd-offset/odd-size copy_in/copy_out without bleed into
 *    neighbouring SPM bytes, bridge-path round trip, vector load/store, stale handles, capacity
 *    exhaustion classification, an OSK-012 spill/refill context switch through the monitor, a
 *    refused switch (incoming ways held by a retained context) that must leave the caller intact,
 *    a handle released from the middle of a context's ways (window stays inside its ways), and
 *    monitor releases that do not name the current context's live grant (owner generation);
 *  - privileged CacheFlex ops and SPM CSR accesses from U-mode must trap (illegal instruction):
 *    their encodings are executed from a data buffer, so the image's executable sections never
 *    contain a privileged op (BE-04..06; the ELF verifier checks this);
 *  - repeat-run determinism of a small GEMM (SW-T07).
 */
#include "cf_app.h"
#include "cf_fp16.h"
#include "cf_kernels.h"
#include "cf_registry_gen.h"

static int g_fail, g_checks;

#define CHECK(cond, ...)                                                                     \
  do {                                                                                       \
    g_checks++;                                                                              \
    if (!(cond)) {                                                                           \
      g_fail++;                                                                              \
      cf_printf("CFRES {\"kind\":\"selftest_fail\",\"line\":%d,\"what\":\"%s\"}\n", __LINE__, #cond); \
    }                                                                                        \
  } while (0)

static void section(const char *name, int before_fail) {
  cf_printf("CFRES {\"kind\":\"selftest\",\"section\":\"%s\",\"pass\":%d}\n", name, g_fail == before_fail);
}

static void test_caps(void) {
  int f0 = g_fail;
  cf_caps_t c;
  __builtin_memset(&c, 0, sizeof(c));
  CHECK(cf_query_caps(&c) == CF_OK);
  CHECK(c.abi_version == CF_PROJECT_ABI_VERSION);
  CHECK(c.vlen_bits == cf_read_vlenb() * 8u);
  CHECK(c.spm_slot_bytes == CF_SPM_SLOT_BYTES);
  CHECK((c.flags & CF_CAP_RVV) != 0);
  CHECK((c.flags & CF_CAP_PRECISE_VECTOR_TRAPS) == 0); /* never claimed without RTL evidence */
  CHECK((c.hardware_profile_id & 0xFFu) == (uint32_t)__builtin_ctz(c.vlen_bits));
#if CF_VARIANT_CF
  CHECK((c.flags & CF_CAP_SPM) != 0);
  CHECK(c.spm_isa_version == CF_SPM_ISA_VERSION);
  CHECK(c.max_l2_ways == CF_SPM_L2_WAYS);
  CHECK((c.hardware_profile_id >> 8) == 2u);
#else
  CHECK((c.flags & CF_CAP_SPM) == 0);
  CHECK(c.spm_isa_version == 0u);
#endif
  CHECK(cf_query_caps((cf_caps_t *)0) == CF_ERR_INVAL);
  section("caps", f0);
}

#if !CF_VARIANT_CF
static void test_bl_notsup(void) {
  int f0 = g_fail;
  cf_spm_handle_t h = 123;
  unsigned char b[64];
  CHECK(cf_spm_alloc(4096, 0, &h) == CF_ERR_NOTSUP && h == CF_SPM_HANDLE_INVALID);
  CHECK(cf_spm_release(1, 0) == CF_ERR_NOTSUP);
  CHECK(cf_spm_copy_in(1, 0, b, 64) == CF_ERR_NOTSUP);
  CHECK(cf_spm_copy_out(b, 1, 0, 64) == CF_ERR_NOTSUP);
  CHECK(cf_spm_load_vector(1, 0, b, 16) == CF_ERR_NOTSUP);
  CHECK(cf_spm_store_vector(1, 0, b, 16) == CF_ERR_NOTSUP);
  CHECK(cf_spm_fence(1) == CF_ERR_NOTSUP);
  section("bl_not_supported", f0);
}
#else
static void fill(unsigned char *p, size_t n, unsigned seed) {
  size_t i;
  for (i = 0; i < n; i++) p[i] = (unsigned char)(cf_mix64(seed * 1000003u + i) >> 24);
}

static void test_cf_runtime(void) {
  int f0 = g_fail;
  cf_spm_handle_t h = 0, h2 = 0, h3 = 0;
  uint64_t off = 0, bytes = 0, off2 = 0, bytes2 = 0;
  size_t vb = cf_read_vlenb();
  unsigned char *a = (unsigned char *)cf_app_alloc(8192), *b = (unsigned char *)cf_app_alloc(8192);
  unsigned char *c = (unsigned char *)cf_app_alloc(8192);
  size_t i;
  int rc;
  CHECK(cf_spm_alloc(0, 0, &h) == CF_ERR_INVAL);
  CHECK(cf_spm_alloc(4096, 1, &h) == CF_ERR_INVAL);
  CHECK(cf_spm_alloc((size_t)(CF_SPM_MAX_SPM_WAYS + 1u) * CF_SPM_WAY_BYTES, 0, &h) == CF_ERR_NOSPC);
  CHECK(cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &h) == CF_OK);
  CHECK(cf_spm_window(h, &off, &bytes) == CF_OK && bytes == CF_SPM_WAY_BYTES && off % CF_SPM_WAY_BYTES == 0);
  /* bridge path round trip (64 B aligned) */
  fill(a, 4096, 1);
  CHECK(cf_spm_copy_in(h, 0, a, 4096) == CF_OK);
  CHECK(cf_spm_copy_out(b, h, 0, 4096) == CF_OK);
  CHECK(__builtin_memcmp(a, b, 4096) == 0);
  /* odd offset / odd size in the middle of known data: no bleed into neighbours */
  fill(a, 512, 2);
  CHECK(cf_spm_copy_in(h, 1024, a, 512) == CF_OK);
  fill(c, 37, 3);
  CHECK(cf_spm_copy_in(h, 1024 + 13, c + 0, 37) == CF_OK);
  CHECK(cf_spm_copy_out(b, h, 1024, 512) == CF_OK);
  {
    size_t bad = 0;
    for (i = 0; i < 512; i++) bad += b[i] != ((i >= 13 && i < 50) ? c[i - 13] : a[i]);
    CHECK(bad == 0);
  }
  /* misaligned regular-side buffer + window tail */
  fill(a + 3, 200, 4);
  CHECK(cf_spm_copy_in(h, (size_t)bytes - 200, a + 3, 200) == CF_OK);
  CHECK(cf_spm_copy_out(b + 5, h, (size_t)bytes - 200, 200) == CF_OK);
  CHECK(__builtin_memcmp(a + 3, b + 5, 200) == 0);
  CHECK(cf_spm_copy_in(h, (size_t)bytes - 199, a, 200) == CF_ERR_INVAL); /* crosses the window end */
  /* vector forms */
  fill(a, vb, 5);
  CHECK(cf_spm_store_vector(h, 3 * vb, a, vb - 5) == CF_OK);
  __builtin_memset(b, 0, vb);
  CHECK(cf_spm_load_vector(h, 3 * vb, b, vb - 5) == CF_OK);
  CHECK(__builtin_memcmp(a, b, vb - 5) == 0);
  CHECK(cf_spm_load_vector(h, 3 * vb + 2, b, 8) == CF_ERR_INVAL);
  CHECK(cf_spm_load_vector(h, (size_t)bytes, b, 8) == CF_ERR_INVAL);
  CHECK(cf_spm_load_vector(h, 0, b, vb + 1) == CF_ERR_INVAL);
  CHECK(cf_spm_fence(h) == CF_OK);
  /* second handle: disjoint window; exhaustion is classified (SW-T06) */
  CHECK(cf_spm_alloc(2u * CF_SPM_WAY_BYTES, 0, &h2) == CF_OK);
  CHECK(cf_spm_window(h2, &off2, &bytes2) == CF_OK && (off2 + bytes2 <= off || off + bytes <= off2));
  rc = cf_spm_alloc((size_t)CF_SPM_MAX_SPM_WAYS * CF_SPM_WAY_BYTES, 0, &h3);
  CHECK(rc == CF_ERR_NOSPC || rc == CF_ERR_BUSY);
  cf_printf("CFRES {\"kind\":\"selftest_alloc_failure\",\"requested_ways\":%u,\"held_ways\":3,\"rc\":\"%s\"}\n",
            (unsigned)CF_SPM_MAX_SPM_WAYS, cf_strerror(rc));
  CHECK(cf_spm_release(h2, 0) == CF_OK);
  CHECK(cf_spm_release(h2, 0) == CF_ERR_BADHANDLE);
  CHECK(cf_spm_release(h, 0) == CF_OK);
  CHECK(cf_spm_copy_in(h, 0, a, 64) == CF_ERR_BADHANDLE); /* stale handle */
  CHECK(cf_spm_fence(h) == CF_ERR_BADHANDLE);
  section("cf_runtime", f0);
}

/* OSK-012 through the monitor: spill context 0, run context 1 on the same ways, refill context 0 */
static void test_ctx_switch(void) {
  int f0 = g_fail;
  cf_spm_handle_t h0 = 0, h1 = 0;
  unsigned char *a = (unsigned char *)cf_app_alloc(4096), *b = (unsigned char *)cf_app_alloc(4096);
  unsigned char *z = (unsigned char *)cf_app_alloc(4096);
  uint64_t off0 = 0, off1 = 0, v = 0;
  CHECK(cf_spm_alloc(2u * CF_SPM_WAY_BYTES, 0, &h0) == CF_OK);
  CHECK(cf_spm_window(h0, &off0, (uint64_t *)0) == CF_OK);
  fill(a, 4096, 7);
  CHECK(cf_spm_copy_in(h0, 64, a, 4096) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 1, 1, 0, &v) == CF_OK); /* spill ctx 0 */
  CHECK(cf_spm_alloc(2u * CF_SPM_WAY_BYTES, 0, &h1) == CF_OK);
  CHECK(cf_spm_window(h1, &off1, (uint64_t *)0) == CF_OK);
  __builtin_memset(z, 0, 4096);
  CHECK(cf_spm_copy_out(b, h1, 64, 4096) == CF_OK); /* reused ways: lazily zeroed, no ctx 0 data */
  CHECK(__builtin_memcmp(b, z, 4096) == 0);
  fill(b, 4096, 8);
  CHECK(cf_spm_copy_in(h1, 64, b, 4096) == CF_OK);
  CHECK(cf_spm_release(h1, 0) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 0, 0, 0, &v) == CF_OK); /* back: ctx 0 refilled */
  __builtin_memset(b, 0, 4096);
  CHECK(cf_spm_copy_out(b, h0, 64, 4096) == CF_OK);
  CHECK(__builtin_memcmp(a, b, 4096) == 0);
  CHECK(cf_spm_release(h0, 0) == CF_OK);
  cf_printf("CFRES {\"kind\":\"selftest_ctx\",\"ctx0_off\":%lu,\"ctx1_off\":%lu}\n", (unsigned long)off0,
            (unsigned long)off1);
  section("osk012_ctx_switch", f0);
}

/* spm_ctl field of a value read through CF_MCALL_SPM_CTL (masks/shifts from cacheflex_isa.h) */
#define CTL_FIELD(v, F) ((unsigned)(((v) & CF_SPM_CTL_##F##_MASK) >> CF_SPM_CTL_##F##_SHIFT))

static int spm_matches(cf_spm_handle_t h, const unsigned char *want, unsigned char *tmp, size_t n) {
  __builtin_memset(tmp, 0, n);
  return cf_spm_copy_out(tmp, h, 0, n) == CF_OK && __builtin_memcmp(want, tmp, n) == 0;
}

/* A refused switch changes nothing: A (slot 0) spills its way, B (slot 1) takes the same way and
 * is retained, C (slot 2) runs on the next way down; C -> A must fail BUSY with or without spill,
 * leaving C current with its way live and its data intact.  Spilling B first then lets A back in.
 * Handles are thread-private (IC-004): while B holds A's absolute way, A's handle is refused with
 * EPERM for every use, release included, and B's way, handle and data are untouched. */
static void test_ctx_switch_busy(void) {
  int f0 = g_fail;
  cf_spm_handle_t ha = 0, hb = 0, hc = 0;
  unsigned char *da = (unsigned char *)cf_app_alloc(1024), *db = (unsigned char *)cf_app_alloc(1024);
  unsigned char *dc = (unsigned char *)cf_app_alloc(1024), *t = (unsigned char *)cf_app_alloc(1024);
  uint64_t offa = 1, offb = 2, offc = 3, v = 0, ctl = 0, tmp = 0;
  unsigned owner_c, way_a;
  long rc_spill, rc_keep, rc_foreign, rc_raw;
  fill(da, 1024, 21);
  fill(db, 1024, 22);
  fill(dc, 1024, 23);
  CHECK(cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &ha) == CF_OK && cf_spm_copy_in(ha, 0, da, 1024) == CF_OK);
  CHECK(cf_spm_window(ha, &offa, (uint64_t *)0) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 1, 1, 0, &v) == CF_OK); /* A spilled */
  CHECK(cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &hb) == CF_OK && cf_spm_copy_in(hb, 0, db, 1024) == CF_OK);
  CHECK(cf_spm_window(hb, &offb, (uint64_t *)0) == CF_OK && offb == offa); /* B holds A's way */
  way_a = (unsigned)(offa / CF_SPM_WAY_BYTES);
  rc_foreign = cf_spm_release(ha, 0);
  CHECK(rc_foreign == CF_ERR_PERM);
  CHECK(cf_spm_copy_out(t, ha, 0, 64) == CF_ERR_PERM && cf_spm_copy_in(ha, 0, da, 64) == CF_ERR_PERM);
  CHECK(cf_spm_load_vector(ha, 0, t, 16) == CF_ERR_PERM && cf_spm_store_vector(ha, 0, da, 16) == CF_ERR_PERM);
  CHECK(cf_spm_fence(ha) == CF_ERR_PERM && cf_spm_window(ha, &tmp, (uint64_t *)0) == CF_ERR_PERM);
  rc_raw = cf_mcall(CF_MCALL_SPM_RELEASE, 1u << way_a, 0, 0, &v); /* the monitor wants B's grant */
  CHECK(rc_raw == CF_ERR_PERM);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK && ((CTL_FIELD(ctl, ACTIVE_WAYS) >> way_a) & 1u));
  CHECK(spm_matches(hb, db, t, 1024)); /* B's way, handle and data survive */
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 2, 0, 0, &v) == CF_OK); /* B retained */
  CHECK(cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &hc) == CF_OK && cf_spm_copy_in(hc, 0, dc, 1024) == CF_OK);
  CHECK(cf_spm_window(hc, &offc, (uint64_t *)0) == CF_OK && offc != offa);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK);
  owner_c = CTL_FIELD(ctl, OWNER_ID);
  rc_spill = cf_mcall(CF_MCALL_CTX_SWITCH, 0, 1, 0, &v);
  rc_keep = cf_mcall(CF_MCALL_CTX_SWITCH, 0, 0, 0, &v);
  CHECK(rc_spill == CF_ERR_BUSY);
  CHECK(rc_keep == CF_ERR_BUSY);
  /* C is still current: same owner, its way still active, its handle and data still live */
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK);
  CHECK(CTL_FIELD(ctl, OWNER_ID) == owner_c);
  CHECK((CTL_FIELD(ctl, ACTIVE_WAYS) >> (offc / CF_SPM_WAY_BYTES)) & 1u);
  CHECK((CTL_FIELD(ctl, ACTIVE_WAYS) >> (offa / CF_SPM_WAY_BYTES)) & 1u);
  CHECK(spm_matches(hc, dc, t, 1024));
  CHECK(cf_spm_copy_in(hc, 512, dc, 64) == CF_OK && cf_spm_copy_out(t, hc, 512, 64) == CF_OK &&
        __builtin_memcmp(t, dc, 64) == 0);
  CHECK(cf_spm_copy_in(hc, 512, dc + 512, 64) == CF_OK);
  /* recovery: C -> B (C spilled, B retained), B -> A (B spilled, A refilled on its way) */
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 1, 1, 0, &v) == CF_OK);
  CHECK(spm_matches(hb, db, t, 1024));
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 0, 1, 0, &v) == CF_OK);
  CHECK(spm_matches(ha, da, t, 1024)); /* A's handle is live again in A */
  CHECK(cf_spm_release(hb, 0) == CF_ERR_PERM); /* and B's is foreign here */
  CHECK(cf_spm_release(ha, 0) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 1, 1, 0, &v) == CF_OK); /* B refilled */
  CHECK(spm_matches(hb, db, t, 1024));
  CHECK(cf_spm_release(hb, 0) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 2, 1, 0, &v) == CF_OK); /* C refilled */
  CHECK(spm_matches(hc, dc, t, 1024));
  CHECK(cf_spm_release(hc, 0) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 0, 0, 0, &v) == CF_OK);
  cf_printf("CFRES {\"kind\":\"selftest_ctx_busy\",\"a_off\":%lu,\"c_off\":%lu,\"rc_spill\":\"%s\",\"rc_retain\":\"%s\","
            "\"foreign_release\":\"%s\",\"ungranted_release\":\"%s\"}\n",
            (unsigned long)offa, (unsigned long)offc, cf_strerror((int)rc_spill), cf_strerror((int)rc_keep),
            cf_strerror((int)rc_foreign), cf_strerror((int)rc_raw));
  section("osk012_refused_switch", f0);
}

/* The window of a context always lies inside its ways (OSK-012 restore verifies it): three one-way
 * handles land on the top three ways as one run; releasing the middle one keeps that way parked
 * (wiped, no handle) so the run and the window stay valid across retained and spilled switches;
 * a new allocation reuses the parked way zeroed, and edge releases return every way. */
static void test_ctx_window_holes(void) {
  int f0 = g_fail;
  cf_spm_handle_t h[3] = {0, 0, 0}, hn = 0;
  uint64_t off[3] = {0, 0, 0}, offn = 0, v = 0, ctl = 0;
  unsigned char *d0 = (unsigned char *)cf_app_alloc(1024), *d2 = (unsigned char *)cf_app_alloc(1024);
  unsigned char *t = (unsigned char *)cf_app_alloc(1024), *z = (unsigned char *)cf_app_alloc(1024);
  unsigned i, top = CF_SPM_L2_WAYS - 1u, act_mid = 0, act_edge = 0;
  long rc_keep, rc_spill;
  fill(d0, 1024, 31);
  fill(d2, 1024, 32);
  __builtin_memset(z, 0, 1024);
  for (i = 0; i < 3; i++) {
    CHECK(cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &h[i]) == CF_OK);
    CHECK(cf_spm_window(h[i], &off[i], (uint64_t *)0) == CF_OK && off[i] == (uint64_t)(top - i) * CF_SPM_WAY_BYTES);
  }
  CHECK(cf_spm_copy_in(h[0], 0, d0, 1024) == CF_OK && cf_spm_copy_in(h[2], 0, d2, 1024) == CF_OK);
  CHECK(cf_spm_copy_in(h[1], 0, d0, 1024) == CF_OK); /* must not survive the release */
  CHECK(cf_spm_release(h[1], 0) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK);
  act_mid = CTL_FIELD(ctl, ACTIVE_WAYS);
  CHECK(act_mid == (7u << (top - 2u))); /* the middle way stays allocated: one run, one window */
  rc_keep = cf_mcall(CF_MCALL_CTX_SWITCH, 1, 0, 0, &v);
  CHECK(rc_keep == CF_OK);
  rc_keep = cf_mcall(CF_MCALL_CTX_SWITCH, 0, 0, 0, &v); /* retained restore verifies the window */
  CHECK(rc_keep == CF_OK);
  CHECK(spm_matches(h[0], d0, t, 1024) && spm_matches(h[2], d2, t, 1024));
  CHECK(cf_mcall(CF_MCALL_CTX_SWITCH, 1, 1, 0, &v) == CF_OK);
  rc_spill = cf_mcall(CF_MCALL_CTX_SWITCH, 0, 0, 0, &v); /* spilled restore refills and verifies */
  CHECK(rc_spill == CF_OK);
  CHECK(spm_matches(h[0], d0, t, 1024) && spm_matches(h[2], d2, t, 1024));
  CHECK(cf_spm_alloc(CF_SPM_WAY_BYTES, 0, &hn) == CF_OK); /* reuses the parked way, wiped */
  CHECK(cf_spm_window(hn, &offn, (uint64_t *)0) == CF_OK && offn == off[1]);
  CHECK(spm_matches(hn, z, t, 1024));
  CHECK(cf_spm_release(hn, 0) == CF_OK);
  CHECK(cf_spm_release(h[0], 0) == CF_OK); /* edge release: the top way and the parked way return */
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK);
  act_edge = CTL_FIELD(ctl, ACTIVE_WAYS);
  CHECK(act_edge == (1u << (top - 2u)));
  CHECK(spm_matches(h[2], d2, t, 1024));
  CHECK(cf_spm_release(h[2], 0) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK && CTL_FIELD(ctl, ACTIVE_WAYS) == 0u);
  cf_printf("CFRES {\"kind\":\"selftest_ctx_holes\",\"active_after_middle_release\":%u,\"active_after_edge_release\":%u,"
            "\"retained_restore\":\"%s\",\"spilled_restore\":\"%s\",\"reused_off\":%lu}\n",
            act_mid, act_edge, cf_strerror((int)rc_keep), cf_strerror((int)rc_spill), (unsigned long)offn);
  section("osk012_window_holes", f0);
}

/* OSK-004..008 owner generation, checked by the monitor on every release: ways are freed only for
 * the current context's live grant of exactly those ways.  A partial mask, a zero id, an id never
 * issued, a second release of the same grant and the id of an earlier grant of the same ways
 * (stale generation) are refused with EPERM before anything changes. */
static void test_grant_generation(void) {
  int f0 = g_fail;
  cf_mon_spm_grant_t g1, g2;
  uint64_t v = 0, ctl = 0, low;
  long rc_partial, rc_zero, rc_unissued, rc_double, rc_stale;
  __builtin_memset(&g1, 0, sizeof(g1));
  __builtin_memset(&g2, 0, sizeof(g2));
  CHECK(cf_mcall(CF_MCALL_SPM_ALLOC, 2, (uintptr_t)&g1, 0, &v) == CF_OK && g1.grant_id != 0);
  low = g1.way_mask & (~g1.way_mask + 1u);
  rc_partial = cf_mcall(CF_MCALL_SPM_RELEASE, low, 0, g1.grant_id, &v);
  rc_zero = cf_mcall(CF_MCALL_SPM_RELEASE, g1.way_mask, 0, 0, &v);
  rc_unissued = cf_mcall(CF_MCALL_SPM_RELEASE, g1.way_mask, 0, g1.grant_id + 1u, &v);
  CHECK(rc_partial == CF_ERR_PERM && rc_zero == CF_ERR_PERM && rc_unissued == CF_ERR_PERM);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK && CTL_FIELD(ctl, ACTIVE_WAYS) == g1.way_mask);
  CHECK(cf_mcall(CF_MCALL_SPM_RELEASE, g1.way_mask, 0, g1.grant_id, &v) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK && CTL_FIELD(ctl, ACTIVE_WAYS) == 0u);
  rc_double = cf_mcall(CF_MCALL_SPM_RELEASE, g1.way_mask, 0, g1.grant_id, &v);
  CHECK(rc_double == CF_ERR_PERM);
  CHECK(cf_mcall(CF_MCALL_SPM_ALLOC, 2, (uintptr_t)&g2, 0, &v) == CF_OK);
  CHECK(g2.way_mask == g1.way_mask && g2.grant_id > g1.grant_id); /* same ways, new generation */
  rc_stale = cf_mcall(CF_MCALL_SPM_RELEASE, g2.way_mask, 0, g1.grant_id, &v);
  CHECK(rc_stale == CF_ERR_PERM);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK && CTL_FIELD(ctl, ACTIVE_WAYS) == g2.way_mask);
  CHECK(cf_mcall(CF_MCALL_SPM_RELEASE, g2.way_mask, 0, g2.grant_id, &v) == CF_OK);
  CHECK(cf_mcall(CF_MCALL_SPM_CTL, 0, 0, 0, &ctl) == CF_OK && CTL_FIELD(ctl, ACTIVE_WAYS) == 0u);
  cf_printf("CFRES {\"kind\":\"selftest_grant\",\"partial\":\"%s\",\"zero\":\"%s\",\"unissued\":\"%s\","
            "\"double\":\"%s\",\"stale\":\"%s\"}\n",
            cf_strerror((int)rc_partial), cf_strerror((int)rc_zero), cf_strerror((int)rc_unissued),
            cf_strerror((int)rc_double), cf_strerror((int)rc_stale));
  section("osk004_grant_generation", f0);
}
#endif

#if CF_TARGET_RVV
/* Execute one instruction word from a data buffer (U-mode) and report whether it trapped. */
static uint32_t g_code[2] __attribute__((aligned(8)));
static int trap_probe(uint32_t insn, uint64_t cause, cf_mon_trap_record_t *rec) {
  typedef void (*fn_t)(void);
  fn_t fn = (fn_t)(uintptr_t)g_code;
  g_code[0] = insn;
  g_code[1] = 0x00008067u; /* ret */
  __asm__ volatile(".option push\n\t.option arch, +zifencei\n\tfence.i\n\t.option pop" ::: "memory");
  if (cf_mcall(CF_MCALL_EXPECT_TRAP, cause, 0, 0, (uint64_t *)0) != CF_OK) return -1;
  fn();
  if (cf_mcall(CF_MCALL_TRAP_RESULT, (uintptr_t)rec, 0, 0, (uint64_t *)0) != CF_OK) return -1;
  return rec->hit;
}

static void test_user_privilege(void) {
  int f0 = g_fail;
  cf_mon_trap_record_t r;
  const uint32_t csrr_a0 = 0x00002573u; /* csrrs a0, <csr>, x0 */
  CHECK(trap_probe(CF_ENCODE_SPM_CONFIG(10, 11), 2u, &r) == 1 && r.cause == 2u);
  CHECK(trap_probe(CF_ENCODE_SPM_ALLOCATE(10, 11), 2u, &r) == 1 && r.cause == 2u);
  CHECK(trap_probe(CF_ENCODE_SPM_DEALLOCATE(10, 11), 2u, &r) == 1 && r.cause == 2u);
  CHECK(trap_probe(csrr_a0 | (CF_CSR_SPM_CTL << 20), 2u, &r) == 1 && r.cause == 2u);
  CHECK(trap_probe(csrr_a0 | (CF_CSR_SPM_STATUS << 20), 2u, &r) == 1 && r.cause == 2u);
  section("user_privileged_ops_trap", f0);
}
#endif

static void test_determinism(void) {
  int f0 = g_fail;
  const size_t M = 24, N = 40, K = 300;
  uint16_t *A = (uint16_t *)cf_app_alloc(M * K * 2u), *B = (uint16_t *)cf_app_alloc(K * N * 2u);
  uint16_t *C = (uint16_t *)cf_app_alloc(M * N * 2u);
  char h1[65], h2[65];
  unsigned mode = CF_VARIANT_CF ? CF_ALGO_RVV_CF : CF_ALGO_RVV_BL;
  cf_gen_fill_f16(A, M, K, K, CF_SEED, 0, 0, 0, K, CF_INPUT_RANGE_GEMM_LO, CF_INPUT_RANGE_GEMM_HI);
  cf_gen_fill_f16(B, K, N, N, CF_SEED, (uint64_t)M * K, 0, 0, N, CF_INPUT_RANGE_GEMM_LO, CF_INPUT_RANGE_GEMM_HI);
  CHECK(cf_gemm_fp16(A, B, C, M, N, K, K, N, N, mode, (void *)0, 0) == CF_OK);
  cf_sha256_hex(C, M * N * 2u, h1);
  __builtin_memset(C, 0, M * N * 2u);
  CHECK(cf_gemm_fp16(A, B, C, M, N, K, K, N, N, mode, (void *)0, 0) == CF_OK);
  cf_sha256_hex(C, M * N * 2u, h2);
  CHECK(cf_strcmp(h1, h2) == 0);
  CHECK(cf_gemm_fp16(A, B, C, M, N, K, K - 1, N, N, mode, (void *)0, 0) == CF_ERR_INVAL);
  cf_printf("CFRES {\"kind\":\"selftest_determinism\",\"sha_run1\":\"%s\",\"sha_run2\":\"%s\"}\n", h1, h2);
  section("determinism", f0);
}

/* CD-001..011: VLEN-aware default tiles are legal; tiles beyond the SPM window / register blocking or
 * built for another VLEN are rejected (fail closed). */
static void test_tiles(void) {
  int f0 = g_fail;
  unsigned vb = (unsigned)cf_read_vlenb(), v;
  cf_gemm_tiles_t t, bad;
  for (v = 16u; v <= 256u; v *= 2u) {
    CHECK(cf_gemm_default_tiles(CF_ALGO_RVV_BL, v, 0, 2048, 2048, 2048, &t) == CF_OK && t.nr == v / 2u);
    CHECK(cf_gemm_default_tiles(CF_ALGO_RVV_CF, v, 2, 2048, 2048, 2048, &t) == CF_OK &&
          t.kc * t.nc * 2u <= 2u * CF_SPM_WAY_BYTES && t.nc % t.nr == 0);
  }
  CHECK(cf_gemm_default_tiles(CF_ALGO_RVV_CF, vb, 2, 256, 2048, 2048, &t) == CF_OK);
  bad = t;
  bad.nc = t.nc * 4u; /* exceeds the 2-way SPM window */
  CHECK(cf_gemm_check_tiles(CF_ALGO_RVV_CF, &bad) == CF_ERR_INVAL);
  bad = t;
  bad.spm_ways = CF_SPM_MAX_SPM_WAYS + 1u;
  CHECK(cf_gemm_check_tiles(CF_ALGO_RVV_CF, &bad) == CF_ERR_INVAL);
  bad = t;
  bad.mr = 16; /* register file: 16 x LMUL-2 accumulators do not fit */
  CHECK(cf_gemm_check_tiles(CF_ALGO_RVV_CF, &bad) == CF_ERR_INVAL);
  bad = t;
  bad.nc = t.nr + 1u;
  CHECK(cf_gemm_check_tiles(CF_ALGO_RVV_BL, &bad) == CF_ERR_INVAL);
  {
    const size_t n = 16;
    uint16_t A[16 * 16], B[16 * 16], C[16 * 16];
    cf_gemm_args_t ga;
    cf_gemm_tiles_t other;
    __builtin_memset(A, 0, sizeof(A));
    __builtin_memset(B, 0, sizeof(B));
    __builtin_memset(&ga, 0, sizeof(ga));
    CHECK(cf_gemm_default_tiles(CF_ALGO_RVV_BL, vb == 256u ? 128u : vb * 2u, 0, n, n, n, &other) == CF_OK);
    ga.A = A;
    ga.B = B;
    ga.C = C;
    ga.M = ga.N = ga.K = ga.lda = ga.ldb = ga.ldc = n;
    ga.mode = CF_ALGO_RVV_BL;
    ga.tiles = &other; /* tiles of another VLEN */
    CHECK(cf_gemm_run(&ga, (cf_gemm_stats_t *)0) == CF_ERR_INVAL);
#if !CF_VARIANT_CF
    ga.tiles = (const cf_gemm_tiles_t *)0;
    ga.mode = CF_ALGO_RVV_CF;
    CHECK(cf_gemm_run(&ga, (cf_gemm_stats_t *)0) == CF_ERR_NOTSUP); /* never a silent BL run */
#endif
  }
  section("tiles", f0);
}

int main(void) {
  cf_app_banner("cf_selftest");
  test_tiles();
  test_caps();
#if CF_VARIANT_CF
  test_cf_runtime();
  test_ctx_switch();
  test_ctx_switch_busy();
  test_ctx_window_holes();
  test_grant_generation();
#else
  test_bl_notsup();
#endif
#if CF_TARGET_RVV
  test_user_privilege();
#endif
  test_determinism();
  cf_printf("CFRES {\"kind\":\"summary\",\"prog\":\"cf_selftest\",\"checks\":%d,\"failed\":%d,\"pass\":%d}\n", g_checks,
            g_fail, g_fail == 0);
  cf_printf("%s\n", g_fail == 0 ? "PASS" : "FAIL");
  return g_fail == 0 ? 0 : 1;
}
