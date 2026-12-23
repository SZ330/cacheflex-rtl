// Phase-2 CacheFlex vector SPM image (M-mode).
//   V-002 spm_st -> spm_ld at every SEW / LMUL<=1 / vl / mask, sub-slot byte preservation (SIM-T04),
//   V-004 multi-slot spans and way/set boundaries under concurrent normal traffic,
//   V-005 / V-006 first touch on clean / dirty L2 lines (SIM-T05 dirty conversion), V-007 normal traffic while
//   SPM ways are active, V-022 vstart != 0 (unmasked + masked) and vstart >= vl.
#include "cf_rt.h"

#define CTL_EN CF_SPM_CTL_ENABLE_MASK
#define OWNER(o) ((uint64_t)(o) << CF_SPM_CTL_OWNER_ID_SHIFT)
#define WAY_OFF(w, s) ((uint64_t)(w) * CF_WAY_BYTES + (uint64_t)(s) * CF_LINE)
#define NCONF 24

static uint8_t buf[4][256] __attribute__((aligned(64)));
static uint8_t conflict[NCONF * 65536 + 65536] __attribute__((section(".noinit"), aligned(65536)));
static uint8_t normal[65536] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t vb;

static void cfg(uint64_t ctl, uint64_t base, uint64_t bound) {
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, base);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, bound);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, ctl);
}

static void load_regs(uint64_t salt) {   // v8 = data, v16 = garbage, v0 = random mask
  cf_fill(buf[0], (uint32_t)vb, salt);
  cf_fill(buf[1], (uint32_t)vb, salt ^ 0xDEAD);
  cf_fill(buf[2], (uint32_t)vb, salt ^ 0xBEEF);
  CF_VLOAD(8, buf[0]);
  CF_VLOAD(16, buf[1]);
  CF_VLOAD(0, buf[2]);
}

static void roundtrip(uint64_t off, uint64_t vtype, uint64_t avl, uint64_t salt) {
  load_regs(salt);
  cf_vsetvl(avl, vtype);
  cf_st_v8(off, 0);
  cf_ld_v16(off, 0);
  load_regs(salt + 1);
  cf_vsetvl(avl, vtype);
  cf_st_v8_m(off, 0);     // masked store over the previous data
  cf_ld_v16_m(off, 0);    // masked load into garbage (inactive elements undisturbed)
  cf_ld_v24(off, 0);
}

static void v002(void) {
  static const struct { uint64_t sew, lmul; } cfgs[] = {
      {CF_E8, CF_M1},  {CF_E16, CF_M1},  {CF_E32, CF_M1},  {CF_E64, CF_M1},
      {CF_E8, CF_MF2}, {CF_E16, CF_MF2}, {CF_E32, CF_MF2}, {CF_E8, CF_MF4}};
  cfg(CTL_EN | OWNER(1), WAY_OFF(1, 0), WAY_OFF(3, 0));
  cf_spm_allocate(0x06);
  uint64_t off = WAY_OFF(1, 0), salt = 0x2000;
  for (unsigned i = 0; i < sizeof cfgs / sizeof cfgs[0]; i++) {
    uint64_t vt = CF_VTYPE(cfgs[i].sew, cfgs[i].lmul);
    uint64_t vlmax = cf_vsetvl(~0ull, vt);
    uint64_t avls[3] = {vlmax, vlmax > 1 ? vlmax - 1 : 1, 1};
    cf_case(i < 4 ? "V-002/sew_m1" : "V-002/sew_fractional");
    for (int k = 0; k < 3; k++) {
      roundtrip(off, vt, avls[k], salt++);
      off += vb;
    }
  }
  cf_case("SIM-T04/sub_slot_bytes");
  // vlenb < 64: several stores share one 64 B slot; each chunk keeps its own bytes
  off = WAY_OFF(2, 100);
  for (uint64_t c = 0; c < CF_LINE; c += vb) {
    load_regs(0x2100 + c);
    cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
    cf_st_v8(off + (c < vb * 4 ? c : 0), 0);
  }
  for (uint64_t c = 0; c < CF_LINE && c < 4 * vb; c += vb) cf_ld_v16(off + c, 0);
  cf_case("V-004/way_and_set_boundaries");
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  load_regs(0x2200);
  cf_st_v8(WAY_OFF(2, 0) - vb, 0);       // last chunk of way 1
  cf_st_v24(WAY_OFF(2, 0), 0);           // first chunk of way 2
  cf_ld_v16(WAY_OFF(2, 0) - vb, 0);
  cf_ld_v16(WAY_OFF(2, 0), 0);
  cf_case("V-004/under_normal_traffic");
  volatile uint64_t *n = (volatile uint64_t *)normal;
  for (int r = 0; r < 8; r++) {
    load_regs(0x2300 + r);
    cf_vsetvl(vb, CF_VTYPE(CF_E16, CF_M1));
    for (int i = 0; i < 32; i++) n[(r * 32 + i) * 8] = (uint64_t)r << 32 | (uint64_t)i;   // store stream
    cf_st_v8(WAY_OFF(1, 900 + r * 4), 0);
    for (int i = 0; i < 32; i++) n[(r * 32 + i) * 8 + 1] = n[(r * 32 + i) * 8] + 1;
    cf_ld_v16(WAY_OFF(1, 900 + r * 4), 0);
  }
  int bad = 0;
  for (int i = 0; i < 256; i++) bad += n[i * 8 + 1] != (((uint64_t)(i / 32) << 32) | (uint64_t)(i % 32)) + 1;
  P1_CHECK(bad == 0, "normal traffic corrupted: %d", bad);
  cf_spm_deallocate(0x06);
}

// Fill L2 set `set` with NCONF lines of `conflict` (stride 64 KiB); dirty = leave them dirty
static void fill_set(unsigned set, int dirty, uint64_t tag) {
  volatile uint64_t *b = (volatile uint64_t *)conflict;
  for (int i = 0; i < NCONF; i++) b[(i * 65536 + set * 64) / 8] = tag + i;
  if (!dirty) {
    for (int i = 0; i < NCONF; i++) cf_l2_flush_line((uint64_t)(uintptr_t)conflict + i * 65536 + set * 64);
    uint64_t s = 0;
    for (int i = 0; i < NCONF; i++) s += b[(i * 65536 + set * 64) / 8];   // clean copies in L1/L2
    (void)s;
  }
  cf_fence();
}
static int verify_set(unsigned set, uint64_t tag) {
  volatile uint64_t *b = (volatile uint64_t *)conflict;
  int bad = 0;
  for (int i = 0; i < NCONF; i++) bad += b[(i * 65536 + set * 64) / 8] != tag + i;
  return bad;
}

static void v005_v006(void) {
  cfg(CTL_EN | OWNER(2), 0, 8 * CF_WAY_BYTES);
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  cf_case("V-005/first_touch_clean");
  fill_set(37, 0, 0x5000);
  cf_spm_allocate(0x7F);
  load_regs(0x5100);
  for (int w = 0; w < 7; w++) cf_ld_v16(WAY_OFF(w, 37), 0);   // conversions read zeros
  P1_CHECK(verify_set(37, 0x5000) == 0, "clean victims lost");
  cf_spm_deallocate(0x7F);
  cf_case("V-006/first_touch_dirty");
  fill_set(41, 1, 0x6000);
  cf_spm_allocate(0x7F);
  load_regs(0x6100);
  for (int w = 0; w < 7; w++) cf_st_v8(WAY_OFF(w, 41), 0);    // conversions write dirty victims back once
  for (int w = 0; w < 7; w++) cf_ld_v16(WAY_OFF(w, 41), 0);
  P1_CHECK(verify_set(41, 0x6000) == 0, "dirty victims lost");
  cf_spm_deallocate(0x7F);
}

static void v007(void) {
  cf_case("V-007/normal_traffic_with_spm_ways");
  cfg(CTL_EN | OWNER(3), 0, 8 * CF_WAY_BYTES);
  cf_spm_allocate(0x3F);                 // 6 SPM ways, 2 normal ways
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  load_regs(0x7000);
  for (int w = 0; w < 6; w++) cf_st_v8(WAY_OFF(w, 3 * w + 1), 0);
  volatile uint64_t *n = (volatile uint64_t *)normal;
  for (int i = 0; i < 1024; i++) n[i * 8 + 2] = 0x7700000000ull ^ (uint64_t)i * 0x9E3779B97F4A7C15ull;
  for (int i = 0; i < NCONF; i++) ((volatile uint64_t *)conflict)[(i * 65536 + 5 * 64) / 8] = 0x7800 + i;
  int bad = 0;
  for (int i = 0; i < 1024; i++) bad += n[i * 8 + 2] != (0x7700000000ull ^ (uint64_t)i * 0x9E3779B97F4A7C15ull);
  bad += verify_set(5, 0x7800);
  P1_CHECK(bad == 0, "normal traffic with SPM ways: %d bad", bad);
  for (int w = 0; w < 6; w++) cf_ld_v16(WAY_OFF(w, 3 * w + 1), 0);   // SPM data intact
  cf_spm_deallocate(0x3F);
}

static void v022(void) {
  cfg(CTL_EN | OWNER(4), 0, 8 * CF_WAY_BYTES);
  cf_spm_allocate(0x10);
  static const uint64_t sews[] = {CF_E8, CF_E16, CF_E32, CF_E64};
  uint64_t off = WAY_OFF(4, 0);
  for (int si = 0; si < 4; si++) {
    uint64_t vt = CF_VTYPE(sews[si], CF_M1);
    uint64_t vl = cf_vsetvl(~0ull, vt), esz = 1ull << sews[si];
    uint64_t starts[4] = {1, vl / 2, vl - 1, 32 / esz};   // vstart*SEW >= 32 B where vl allows it
    cf_case("V-022/vstart_resume");
    for (int k = 0; k < 4; k++) {
      uint64_t vs = starts[k];
      if (vs >= vl) vs = vl - 1;
      load_regs(0x8000 + si * 16 + k);
      cf_vsetvl(vl, vt);
      cf_st_v8(off, 0);
      load_regs(0x8100 + si * 16 + k);
      cf_vsetvl(vl, vt);
      cf_st_v8(off, vs);                 // only elements >= vstart replaced
      cf_ld_v16(off, vs);                // elements < vstart undisturbed
      cf_st_v8_m(off, vs);
      cf_ld_v16_m(off, vs);
      cf_ld_v24(off, 0);
      off += vb;
    }
    cf_case("V-022/vstart_ge_vl");
    cf_vsetvl(vl / 2 ? vl / 2 : 1, vt);
    cf_st_v8(off, vl - 1);               // vstart >= vl: no element, vstart := 0
    cf_ld_v16(off, vl - 1);
    cf_st_v8_m(off, vl - 1);             // masked: no mask items either
    cf_ld_v16_m(off, vl - 1);
    cf_ld_v24(off, 0);                   // the slot is unchanged
    off += vb;
  }
  cf_spm_deallocate(0x10);
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  vb = cf_vlenb();
  p1_printf("[cf] cf_vec VLEN=%d vlenb=%lu\n", VLEN_BITS, vb);
  cf_trap_fatal = 0;
  v002();
  v005_v006();
  v007();
  v022();
  cf_trap_fatal = 1;
  cf_end();
  return p1_finish("cf_vec");
}
