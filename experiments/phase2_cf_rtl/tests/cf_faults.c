// Phase-2 CacheFlex bus-fault image (V-020 TL denied/corrupt -> BUS_DENIED_CORRUPT).
// The harness injects DRAM AXI error responses (+cf_bus_fault, scripts/p2catalog.py); the image declares the same
// faults to the oracle (CF_REC_BUSFAULT) and cfcheck.py cross-checks them against the launch plusargs.
//   line A: denied on get+put     line B: corrupt on get+put
//   line C: denied on probe (first line of backing region 1)
//   line D: one transient denied put (set 2 of backing region 2): spill halts with a committed prefix
#include "cf_rt.h"

#define CTL_EN CF_SPM_CTL_ENABLE_MASK
#define OWNER(o) ((uint64_t)(o) << CF_SPM_CTL_OWNER_ID_SHIFT)
#define PRESERVE CF_WAY_OPERAND_PRESERVE_MASK
#define WAY_OFF(w, s) ((uint64_t)(w) * CF_WAY_BYTES + (uint64_t)(s) * CF_LINE)
#define BF_A 0x81800000ull
#define BF_B 0x81800040ull
#define BF_C 0x81810000ull
#define BK2 0x81820000ull
#define BF_D (BK2 + 2 * 64)

static uint8_t tmp[256] __attribute__((aligned(64)));
static uint64_t vb;

static void ldslot(uint64_t off) {
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  for (uint64_t c = 0; c < CF_LINE; c += vb) cf_ld_v16(off + c, 0);
}
static void stslot(uint64_t off, uint64_t salt) {
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  for (uint64_t c = 0; c < CF_LINE; c += vb) {
    cf_fill(tmp, (uint32_t)vb, salt + c);
    CF_VLOAD(8, tmp);
    cf_st_v8(off + c, 0);
  }
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  vb = cf_vlenb();
  p1_printf("[cf] cf_faults VLEN=%d vlenb=%lu\n", VLEN_BITS, vb);
  cf_busfault_rec(BF_A, 0, 1 | 2, -1);
  cf_busfault_rec(BF_B, 1, 1 | 2, -1);
  cf_busfault_rec(BF_C, 0, 4, -1);
  cf_busfault_rec(BF_D, 0, 2, 1);
  cf_trap_fatal = 0;
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, 0);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, 8 * CF_WAY_BYTES);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, CTL_EN | OWNER(1));
  cf_spm_allocate(0x02);

  cf_case("V-020/bus_denied_cp");
  stslot(WAY_OFF(1, 1), 0xA1);
  cf_spm_cp(BF_A, WAY_OFF(1, 1), 0);                 // denied GET -> BUS_DENIED_CORRUPT(pa), slot unchanged
  ldslot(WAY_OFF(1, 1));
  cf_case("V-020/bus_corrupt_cp");
  cf_spm_cp(BF_B, WAY_OFF(1, 1), 0);                 // corrupt GET
  ldslot(WAY_OFF(1, 1));
  cf_case("V-020/bus_denied_wb");
  cf_spm_wb(WAY_OFF(1, 1), BF_A, 0);                 // denied PUT
  cf_spm_wb(WAY_OFF(1, 1), BF_B, 0);                 // corrupt PUT
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);               // FAULTS bit 5 set
  cf_case("V-020/bus_ok_neighbour");
  cf_spm_wb(WAY_OFF(1, 1), BF_A + 128, 1);           // other lines unaffected
  cf_spm_cp(BF_A + 128, WAY_OFF(1, 2), 0);
  ldslot(WAY_OFF(1, 2));

  cf_case("V-020/spill_probe_denied");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, BF_C);
  cf_spm_deallocate(0x02 | PRESERVE);                // probe phase fails: zero effect
  ldslot(WAY_OFF(1, 1));
  cf_obs(BF_C + 64, 64);

  cf_case("V-020/spill_put_committed_prefix");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, BK2);
  stslot(WAY_OFF(1, 0), 0xD0);
  stslot(WAY_OFF(1, 3), 0xD3);                       // live slots: sets 0, 1, 2, 3
  cf_spm_deallocate(0x02 | PRESERVE);                // set 2 PUT fails once: sets 0, 1 committed
  cf_obs(BK2, 2 * 64);
  cf_obs(BK2 + 3 * 64, 64);
  ldslot(WAY_OFF(1, 2));                             // still allocated
  P1_CHECK(cf_spm_deallocate(0x02 | PRESERVE) == 0, "retry after the transient fault");
  cf_obs(BK2, 4 * 64);
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);

  cf_trap_fatal = 1;
  cf_end();
  return p1_finish("cf_faults");
}
