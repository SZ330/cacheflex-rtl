// Phase-2 CacheFlex smoke test (SIM-T04 bring-up): configure, allocate one way, spm_st -> spm_ld roundtrip,
// spm_cp / spm_wb through a regular line, deallocate.
#include "cf_rt.h"

static uint8_t src[256] __attribute__((aligned(256)));
static uint8_t dst[128] __attribute__((aligned(64)));

int main(void) {
  cf_rt_init(P1_TEST_ID);
  uint64_t vb = cf_vlenb();
  p1_printf("[cf] smoke VLEN=%d vlenb=%lu\n", VLEN_BITS, vb);

  cf_case("SIM-T04/config");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, 0);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, 8 * CF_WAY_BYTES);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, CF_SPM_CTL_ENABLE_MASK | (1ull << CF_SPM_CTL_OWNER_ID_SHIFT));
  uint64_t act = cf_spm_allocate(0x02);
  P1_CHECK(act == 0x02, "allocate rd=%lx", act);
  uint64_t ctl = cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);
  p1_printf("[cf] spm_ctl=%lx status=%lx\n", ctl, cf_csr_x0(CF_CSRRS, CF_CSR_SPM_STATUS));

  cf_case("SIM-T04/st_ld");
  cf_fill(src, sizeof src, 0x51);
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  CF_VLOAD(8, src);
  uint64_t off = CF_WAY_BYTES + 4 * CF_LINE;     // spm_off % vlenb == 0 up to vlenb = 256 (ISA_ABI_SPEC section 1)
  cf_st_v8(off, 0);
  cf_ld_v16(off, 0);
  CF_VSAVE(16, cf_vbuf[2]);
  P1_CHECK(p1_memcmp(cf_vbuf[2], src, vb) == 0, "roundtrip mismatch");

  cf_case("SIM-T04/bridge");
  cf_fill(dst, 64, 0x77);
  cf_fence();
  cf_poke_rec((uint64_t)(uintptr_t)dst, dst, 64);
  cf_spm_cp((uint64_t)(uintptr_t)dst, CF_WAY_BYTES + 5 * CF_LINE, 0);
  cf_spm_wb(CF_WAY_BYTES + 5 * CF_LINE, (uint64_t)(uintptr_t)(dst + 64), 1);
  P1_CHECK(p1_memcmp(dst, dst + 64, 64) == 0, "cp/wb mismatch");

  cf_case("SIM-T04/dealloc");
  act = cf_spm_deallocate(0x02);
  P1_CHECK(act == 0, "dealloc rd=%lx", act);
  cf_end();
  return p1_finish("cf_smoke");
}
