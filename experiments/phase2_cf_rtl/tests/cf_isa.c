// Phase-2 CacheFlex directed ISA / safety image (M-mode, bare addressing).
//   V-001 way bitmaps, V-003 bounds/last slot, V-013 alloc/dealloc reuse, V-017 preserve vs discard,
//   V-020 backing wrap/PMA/PMP (incl. intermediate page, partial dealloc), V-022 vl==0 fault parity,
//   V-023 strict decode / CSR RMW / FAULTS W1C / 64-bit mtval, SIM-T07 faulting zero-effect.
// Every CacheFlex/CSR instruction is logged and replayed on the architectural oracle (scripts/cfcheck.py).
#include "cf_rt.h"

#define CTL_EN CF_SPM_CTL_ENABLE_MASK
#define OWNER(o) ((uint64_t)(o) << CF_SPM_CTL_OWNER_ID_SHIFT)
#define PRESERVE CF_WAY_OPERAND_PRESERVE_MASK
#define WAY_OFF(w, s) ((uint64_t)(w) * CF_WAY_BYTES + (uint64_t)(s) * CF_LINE)

static uint8_t backing[2 * 65536] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t pat[256] __attribute__((aligned(64)));

static void cfg(uint64_t ctl, uint64_t base, uint64_t bound) {
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, base);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, bound);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, ctl);
}
static uint64_t vb;

static void put(uint64_t off, uint64_t salt) {   // spm_st of a full vlenb pattern at off (e8, vl = vlenb)
  cf_fill(pat, (uint32_t)vb, salt);
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  CF_VLOAD(8, pat);
  cf_st_v8(off, 0);
}
static void get(uint64_t off) {
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  cf_ld_v16(off, 0);
}

static void v001(void) {
  cf_case("V-001/legal_illegal_bitmaps");
  cfg(CTL_EN | OWNER(1), 0, 8 * CF_WAY_BYTES);
  P1_CHECK(cf_spm_allocate(0x01) == 0x01, "alloc 0x01");
  P1_CHECK(cf_spm_allocate(0x06) == 0x07, "alloc 0x06");
  cf_spm_allocate(0x02);          // overlap -> CAPACITY_BUSY
  cf_spm_allocate(0x00);          // empty -> ILLEGAL_BITMAP_SELECTOR
  cf_spm_allocate(0x100);         // reserved bit -> ILLEGAL_BITMAP_SELECTOR
  cf_spm_allocate(1ull << 40);
  P1_CHECK(cf_spm_allocate(0x78) == 0x7F, "alloc to 7 ways");
  cf_spm_allocate(0x80);          // 8th way: MIN_NORMAL_WAYS -> CAPACITY_BUSY
  cf_spm_deallocate(0x80);        // not active -> ILLEGAL_BITMAP_SELECTOR
  cf_spm_deallocate(0x00);
  cf_spm_deallocate(0x200 | 0x01);  // reserved bit 9
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_STATUS);
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);
  cf_case("V-001/only_selected_ways_change");
  put(WAY_OFF(1, 7), 0x101);
  put(WAY_OFF(2, 9), 0x102);
  P1_CHECK(cf_spm_deallocate(0x04) == 0x7B, "dealloc way 2");
  get(WAY_OFF(1, 7));             // way 1 untouched
  P1_CHECK(cf_spm_deallocate(0x7B) == 0, "dealloc rest");
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_STATUS);
}

static void v003(void) {
  cf_case("V-003/last_slot_and_crossing");
  uint64_t base = WAY_OFF(3, 0), bound = WAY_OFF(3, 0) + 32 * CF_LINE;
  cfg(CTL_EN | OWNER(1), base, bound);
  cf_spm_allocate(0x08);
  put(bound - vb, 0x301);          // last legal (vlenb-aligned) chunk
  get(bound - vb);
  put(bound, 0x302);               // at the bound -> BOUNDS
  if (vb > CF_LINE) put(bound - CF_LINE, 0x303);   // vlenb > 64: crosses the bound -> BOUNDS, no partial write
  put(base - vb, 0x304);           // below base -> BOUNDS
  get(bound - vb);                 // unchanged by the faulting stores
  cf_case("V-003/inactive_way_in_window");
  cfg(CTL_EN | OWNER(1), 0, 8 * CF_WAY_BYTES);
  put(WAY_OFF(4, 0), 0x305);       // way 4 not active -> BOUNDS
  cf_case("V-003/bridge_bounds");
  cf_spm_cp((uint64_t)(uintptr_t)pat, WAY_OFF(4, 0), 0);
  cf_spm_wb(WAY_OFF(4, 0), (uint64_t)(uintptr_t)pat, 0);
  cf_spm_deallocate(0x08);
}

static void align_owner(void) {
  cf_case("SIM-T07/align");
  cfg(CTL_EN | OWNER(1), 0, 8 * CF_WAY_BYTES);
  cf_spm_allocate(0x02);
  put(WAY_OFF(1, 0) + 8, 0x401);   // off % vlenb -> ALIGN
  cf_spm_cp((uint64_t)(uintptr_t)pat + 8, WAY_OFF(1, 0), 0);   // va % 64 -> ALIGN(va)
  cf_spm_cp((uint64_t)(uintptr_t)pat, WAY_OFF(1, 0) + 32, 0);  // off % 64 -> ALIGN(off)
  cf_spm_wb(WAY_OFF(1, 0) + 16, (uint64_t)(uintptr_t)pat, 0);
  cf_case("SIM-T07/disabled");
  cfg(OWNER(1), 0, 8 * CF_WAY_BYTES);   // ENABLE = 0
  get(WAY_OFF(1, 0));
  cf_spm_cp((uint64_t)(uintptr_t)pat, WAY_OFF(1, 0), 0);
  cf_case("SIM-T08/owner_isolation");
  cfg(CTL_EN | OWNER(1), 0, 8 * CF_WAY_BYTES);
  put(WAY_OFF(1, 5), 0x402);
  cfg(CTL_EN | OWNER(2), 0, 8 * CF_WAY_BYTES);
  get(WAY_OFF(1, 5));              // owner 1's slot -> OWNER_DISABLED
  put(WAY_OFF(1, 5), 0x403);
  cf_spm_wb(WAY_OFF(1, 5), (uint64_t)(uintptr_t)pat, 0);
  put(WAY_OFF(1, 6), 0x404);       // untouched slot: owner 2 converts it
  get(WAY_OFF(1, 6));
  cfg(CTL_EN | OWNER(1), 0, 8 * CF_WAY_BYTES);
  get(WAY_OFF(1, 5));              // owner 1 still sees its data
  get(WAY_OFF(1, 6));              // owner 2's slot -> OWNER_DISABLED
  cf_spm_deallocate(0x02);
}

static void v013_v017(void) {
  cf_case("V-013/reuse_discard");
  cfg(CTL_EN | OWNER(3), 0, 8 * CF_WAY_BYTES);
  for (int r = 0; r < 3; r++) {
    cf_spm_allocate(0x20);
    get(WAY_OFF(5, 11));           // fresh conversion -> zeros (no stale data)
    put(WAY_OFF(5, 11), 0x500 + r);
    get(WAY_OFF(5, 11));
    cf_spm_deallocate(0x20);       // discard: X state wiped
  }
  cf_case("V-013/cache_mode_after_dealloc");
  // normal traffic through the released way's sets sees no residual X state
  volatile uint64_t *b = (volatile uint64_t *)backing;
  for (int i = 0; i < 64; i++) b[i * 8 + 1] = 0xA5A50000ull + i;
  cf_fence();
  cf_poke_rec((uint64_t)(uintptr_t)backing, backing, 64 * 64);   // the model sees the same memory (V-017 reuses it)
  int bad = 0;
  for (int i = 0; i < 64; i++) bad += b[i * 8 + 1] != 0xA5A50000ull + i;
  P1_CHECK(bad == 0, "normal traffic after dealloc: %d bad", bad);

  cf_case("V-017/preserve_spill");
  uint64_t ptr = (uint64_t)(uintptr_t)backing;
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, ptr);
  cf_spm_allocate(0x06);
  put(WAY_OFF(1, 0), 0x601);
  put(WAY_OFF(1, 1023) + CF_LINE - vb, 0x602);
  put(WAY_OFF(2, 17), 0x603);
  // stale copies of the backing lines in the caches must not survive the spill
  volatile uint64_t *bk = (volatile uint64_t *)backing;
  uint64_t sink = bk[0] + bk[(65536 + 17 * 64) / 8] + bk[(1023 * 64) / 8];
  (void)sink;
  P1_CHECK(cf_spm_deallocate(0x06 | PRESERVE) == 0, "preserve dealloc");
  cf_obs(ptr, 64);                                  // k = 0 (way 1), set 0
  cf_obs(ptr + 1023 * 64, 64);                      // k = 0, set 1023
  cf_obs(ptr + 65536 + 17 * 64, 64);                // k = 1 (way 2), set 17
  cf_obs(ptr + 64, 64);                             // never-written slot: backing unchanged
  cf_case("V-017/discard_then_realloc");
  cf_spm_allocate(0x02);
  get(WAY_OFF(1, 0));                               // zeros, not the old data
  cf_spm_deallocate(0x02);
}

static void pmp_set(uint64_t page, int deny_w) {
  if (deny_w) {
    p1_csrw(pmpaddr0, (page >> 2) | 0x1FF);         // NAPOT 4 KiB
    p1_csrw(pmpaddr1, ~0ull);
    p1_csrw(pmpcfg0, 0x19 | (0x1Full << 8));        // entry0: R only; entry1: RWX everything
    uint64_t e[6] = {page, 4096, 1, 0, 0, 7};
    cf_pmp_rec(e, 2);
  } else {
    p1_csrw(pmpaddr0, ~0ull);
    p1_csrw(pmpcfg0, 0x1F);
    uint64_t e[3] = {0, 0, 7};
    cf_pmp_rec(e, 1);
  }
  __asm__ volatile("sfence.vma" ::: "memory");
}

static void v020(void) {
  uint64_t ptr = (uint64_t)(uintptr_t)backing;
  cfg(CTL_EN | OWNER(4), 0, 8 * CF_WAY_BYTES);
  cf_spm_allocate(0x06);
  put(WAY_OFF(1, 3), 0x701);
  put(WAY_OFF(2, 4), 0x702);
  cf_case("V-020/misaligned_ptr");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, ptr + 64);
  cf_spm_deallocate(0x02 | PRESERVE);
  cf_case("V-020/wrap");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, 0 - 32768ull);   // ptr + 64 KiB > 2^64
  cf_spm_deallocate(0x02 | PRESERVE);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, 0 - 65536ull);   // end == 2^64: passes wrap, fails PMA
  cf_spm_deallocate(0x02 | PRESERVE);
  cf_case("V-020/pma");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, 0x90000000ull - 32768);   // crosses the DRAM end
  cf_spm_deallocate(0x02 | PRESERVE);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, 0x10000000ull);
  cf_spm_deallocate(0x02 | PRESERVE);
  cf_case("V-020/intermediate_page_pmp");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BACKING_PTR, ptr);
  pmp_set(ptr + 8 * 4096, 1);                       // 9th page of way k=0 not writable at S
  cf_spm_deallocate(0x06 | PRESERVE);               // -> BACKING_PMP_WRAP(page), zero effect
  get(WAY_OFF(1, 3));                               // still allocated, data intact
  cf_case("V-020/partial_dealloc_pages");
  pmp_set(ptr + 65536 + 8 * 4096, 1);               // page only in the k=1 range
  P1_CHECK(cf_spm_deallocate(0x02 | PRESERVE) == 0x04, "partial dealloc checks only its own pages");
  cf_obs(ptr + 3 * 64, 64);
  pmp_set(0, 0);
  P1_CHECK(cf_spm_deallocate(0x04 | PRESERVE) == 0, "dealloc way 2");
  cf_obs(ptr + 4 * 64, 64);
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);
}

static void v022_vl0(void) {
  cf_case("V-022/vl0_fault_parity");
  cfg(CTL_EN | OWNER(1), 0, 2 * CF_WAY_BYTES);
  cf_spm_allocate(0x01);
  cf_vsetvl(0, CF_VTYPE(CF_E8, CF_M1));            // vl = 0
  cf_ld_v8(WAY_OFF(0, 1) + 8, 0);                   // ALIGN even at vl = 0
  cf_ld_v8(WAY_OFF(2, 0), 0);                       // BOUNDS even at vl = 0
  cf_st_v8(WAY_OFF(0, 2), 0);                       // legal, no effect
  cf_ld_v8(WAY_OFF(0, 2), 0);
  cf_case("V-022/lmul_gt1_illegal");
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M2));
  cf_ld_v8(WAY_OFF(0, 2), 0);                       // LMUL > 1 -> illegal instruction
  cf_case("V-022/vill_illegal");
  cf_vsetvl(vb, 1ull << 63);                        // vill
  cf_st_v8(WAY_OFF(0, 2), 0);
  cf_spm_deallocate(0x01);
}

static void v023(void) {
  cf_case("V-023/strict_decode");
  // reserved/unused fields: allocate/deallocate rs2 != 0, config rd != 0, funct7 != 0, spm_ld/st rs2 != 0,
  // high bits != 0, unused funct3 in both custom spaces
  cf_raw(CF_ENCODE_SPM_ALLOCATE(CF_X_RD, CF_X_RS1) | (CF_X_RS2 << 20), 1, 0);
  cf_raw(CF_ENCODE_SPM_DEALLOCATE(CF_X_RD, CF_X_RS1) | (CF_X_RS2 << 20), 1, 0);
  cf_raw(CF_ENCODE_SPM_CONFIG(CF_X_RS1, CF_X_RS2) | (CF_X_RD << 7), 0, 0);
  cf_raw(CF_ENCODE_SPM_CONFIG(CF_X_RS1, CF_X_RS2) | (1u << 25), 0, 0);
  cf_raw(CF_ENCODE_SPM_CP(CF_X_RS1, CF_X_RS2) | (1u << 31), 0, 0);
  cf_raw(CF_ENCODE_SPM_WB(CF_X_RS1, CF_X_RS2) | (CF_X_RD << 7), 0, 0);
  cf_raw(CF_ENCODE_SPM_LD(8, CF_X_RS1, 1) | (CF_X_RS2 << 20), 0, 0);
  cf_raw(CF_ENCODE_SPM_ST(8, CF_X_RS1, 1) | (1u << 28), 0, 0);
#define F3_PROBE(M, F3) cf_raw((M) | ((F3) << 12) | (CF_X_RS1 << 15), 0, 0)
  F3_PROBE(CF_MATCH_SPM_CONFIG, 3u); F3_PROBE(CF_MATCH_SPM_CONFIG, 4u); F3_PROBE(CF_MATCH_SPM_CONFIG, 5u);
  F3_PROBE(CF_MATCH_SPM_CONFIG, 6u); F3_PROBE(CF_MATCH_SPM_CONFIG, 7u);
  F3_PROBE(CF_MATCH_SPM_LD, 4u); F3_PROBE(CF_MATCH_SPM_LD, 5u); F3_PROBE(CF_MATCH_SPM_LD, 6u);
  F3_PROBE(CF_MATCH_SPM_LD, 7u);
  cf_case("V-023/masked_ld_vd0");
  cfg(CTL_EN | OWNER(1), 0, 2 * CF_WAY_BYTES);
  cf_spm_allocate(0x01);
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  cf_ld_v0_m(WAY_OFF(0, 0), 0);                     // masked spm_ld with vd = v0 -> illegal
  CF_VLOAD(0, pat);
  cf_st_v0_m(WAY_OFF(0, 0), 0);                     // spm_st vs3 = v0 masked: legal

  cf_case("V-023/csr_rmw");
  cf_csr(CF_CSRRW, CF_CSR_SPM_BASE, 0x12345);       // & ~63
  cf_csr(CF_CSRRS, CF_CSR_SPM_BASE, 0x40000);
  cf_csr(CF_CSRRC, CF_CSR_SPM_BASE, 0x10000);
  cf_csr(CF_CSRRWI, CF_CSR_SPM_BOUND, 31);
  cf_csr(CF_CSRRSI, CF_CSR_SPM_BOUND, 0);           // read only (uimm 0)
  cf_csr(CF_CSRRW, CF_CSR_SPM_BOUND, 2 * CF_WAY_BYTES);
  cf_csr(CF_CSRRW, CF_CSR_SPM_BACKING_PTR, 0xFEDCBA9876543210ull);
  cf_csr(CF_CSRRC, CF_CSR_SPM_BACKING_PTR, 0xF0);
  cf_csr(CF_CSRRW, CF_CSR_SPM_BASE, 0);
  cf_csr(CF_CSRRS, CF_CSR_SPM_CTL, OWNER(0x00F0));
  cf_csr(CF_CSRRC, CF_CSR_SPM_CTL, OWNER(0x0030));
  cf_csr(CF_CSRRS, CF_CSR_SPM_CTL, CF_SPM_CTL_ACTIVE_WAYS_MASK | CF_SPM_CTL_RESERVED1_MASK);  // RO fields
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_STATUS);
  cf_csr(CF_CSRRW, CF_CSR_SPM_STATUS, 0);           // read-only -> illegal
  cf_csr(CF_CSRRSI, CF_CSR_SPM_STATUS, 1);
  cf_csr_x0(CF_CSRRC, CF_CSR_SPM_STATUS);           // csrrc x0: no write, legal

  cf_case("V-023/faults_w1c");
  cf_csr(CF_CSRRW, CF_CSR_SPM_CTL, CTL_EN | OWNER(1) | CF_SPM_CTL_FAULTS_MASK);  // clear all
  cf_spm_allocate(0);                               // ILLEGAL_BITMAP_SELECTOR -> FAULTS bit 3
  cf_ld_v8(WAY_OFF(0, 0) + 1, 0);                   // ALIGN -> FAULTS bit 1
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);
  cf_csr(CF_CSRRS, CF_CSR_SPM_CTL, CF_SPM_CTL_FAULTS_MASK);   // set cannot forge
  cf_csr(CF_CSRRW, CF_CSR_SPM_CTL, CTL_EN | OWNER(1));         // writing 0s keeps faults
  cf_csr(CF_CSRRC, CF_CSR_SPM_CTL, CF_CTL_FAULT(CF_SPM_FAULT_ALIGN));
  cf_csr(CF_CSRRW, CF_CSR_SPM_CTL, CTL_EN | OWNER(1) | CF_CTL_FAULT(CF_SPM_FAULT_ILLEGAL_BITMAP_SELECTOR));
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);

  cf_case("V-023/mtval_64bit");
  cf_spm_allocate(0xFFFFFFFFFFFF0000ull);           // operand > 48 bits: tval keeps SUBCODE/OP_ID in 63:52
  cf_spm_config(7, 0);                              // bad selector
  cf_spm_config(0xFFFF800000000003ull, 0);
  cf_spm_cp(0xFFFFFFFFFFFFFFC0ull, WAY_OFF(0, 0), 0);  // bare: PA beyond the physical range
  cf_spm_deallocate(0x01);
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  vb = cf_vlenb();
  p1_printf("[cf] cf_isa VLEN=%d vlenb=%lu\n", VLEN_BITS, vb);
  cf_trap_fatal = 0;
  v001();
  v003();
  align_owner();
  v013_v017();
  v020();
  v022_vl0();
  v023();
  cf_trap_fatal = 1;
  cf_end();
  return p1_finish("cf_isa");
}
