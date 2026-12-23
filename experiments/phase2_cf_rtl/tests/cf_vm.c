// Phase-2 CacheFlex privilege / Sv39 image.
//   V-010 U-mode management ops and CSR access (illegal, zero state change), user SPM ops allowed,
//   V-019 Sv39 bridge remap / revoke / permission + sfence.vma and satp switch (no stale PTE reuse),
//   V-011 faulting bridge VA (BRIDGE_XLATE, zero effect), V-002 SPM ops bypass the regular TLB,
//   V-023 medeleg[24] delegation of spm_fault to S (scause/stval/sepc), V-016 preemption (timer IRQs) around
//   bridges + owner switch / isolation, V-024 page-table walks racing vector LSU traffic.
#include "cf_rt.h"

#define CTL_EN CF_SPM_CTL_ENABLE_MASK
#define OWNER(o) ((uint64_t)(o) << CF_SPM_CTL_OWNER_ID_SHIFT)
#define WAY_OFF(w, s) ((uint64_t)(w) * CF_WAY_BYTES + (uint64_t)(s) * CF_LINE)
#define VA(p) ((uint64_t)(uintptr_t)(p))
#define PTE_V 0x01
#define PTE_R 0x02
#define PTE_W 0x04
#define PTE_X 0x08
#define PTE_U 0x10
#define PTE_G 0x20
#define PTE_A 0x40
#define PTE_D 0x80
#define TVA(k) (0x40000000ull + (uint64_t)(k) * 4096)   // test pages (root[1] -> l1t[0] -> l0t[k])

static uint64_t root[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t root2[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l1t[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l0t[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l0t2[512] __attribute__((section(".noinit"), aligned(4096)));
static uint64_t l1t2[512] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t pages[8][4096] __attribute__((section(".noinit"), aligned(4096)));
static uint8_t tmp[256] __attribute__((aligned(64)));
static uint64_t vb;

static uint64_t leaf(void *pa, uint64_t fl) { return (VA(pa) >> 12) << 10 | fl | PTE_V; }
static uint64_t ptr_pte(void *pa) { return (VA(pa) >> 12) << 10 | PTE_V; }
static void set_pte(uint64_t *t, int i, uint64_t v) {
  ((volatile uint64_t *)t)[i] = v;
  cf_fence();
  cf_poke_rec(VA(&t[i]), &v, 8);
}
static void wline(uint64_t pa, uint64_t salt) {
  cf_fill(tmp, 64, salt);
  volatile uint64_t *d = (volatile uint64_t *)(uintptr_t)pa;
  for (int i = 0; i < 8; i++) d[i] = ((uint64_t *)tmp)[i];
  cf_poke_rec(pa, tmp, 64);
}
static void cfg(uint64_t ctl, uint64_t base, uint64_t bound) {
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BASE, base);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_BOUND, bound);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, ctl);
}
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

static void build_tables(void) {
  for (int i = 0; i < 512; i++) root[i] = root2[i] = l1t[i] = l0t[i] = l0t2[i] = l1t2[i] = 0;
  root[2] = root2[2] = (0x80000000ull >> 12) << 10 | PTE_V | PTE_R | PTE_W | PTE_X | PTE_A | PTE_D | PTE_G;
  root[1] = ptr_pte(l1t);
  root2[1] = ptr_pte(l1t2);
  l1t[0] = ptr_pte(l0t);
  l1t2[0] = ptr_pte(l0t2);
  l0t[0] = leaf(pages[0], PTE_R | PTE_W | PTE_A | PTE_D);          // P0 -> X
  l0t[1] = leaf(pages[2], PTE_R | PTE_A);                          // P1 read-only
  l0t[2] = leaf(pages[3], PTE_R | PTE_W | PTE_A | PTE_D | PTE_U);  // P2 user page
  l0t[3] = 0;                                                      // P3 invalid
  l0t[4] = leaf(pages[4], PTE_R | PTE_W | PTE_D);                  // P4 A = 0
  l0t[5] = leaf(pages[5], PTE_R | PTE_W | PTE_A);                  // P5 D = 0
  l0t2[0] = leaf(pages[6], PTE_R | PTE_W | PTE_A | PTE_D);         // second address space: P0 -> Z
  cf_fence();
  cf_poke_rec(VA(root), root, 4096);
  cf_poke_rec(VA(root2), root2, 4096);
  cf_poke_rec(VA(l1t), l1t, 4096);
  cf_poke_rec(VA(l1t2), l1t2, 4096);
  cf_poke_rec(VA(l0t), l0t, 4096);
  cf_poke_rec(VA(l0t2), l0t2, 4096);
}

// V-024: every step flushes the TLBs (sfence.vma), then an LMUL=8 vle8 group (P0, 4 KiB page) streams its D-cache
// requests while a younger scalar load misses the DTLB (identity gigapage): its address waits on a dependent mul
// chain whose length sweeps with the step, so the walker's D-cache request lands at every point of the vector
// group's request window. A D-cache port taken by a vector request must not lose the walker's request
// (hw/cacheflex/overlay/.../lsu/lsu.scala, hellacache port ownership).
static uint8_t vgrp[8 * 256] __attribute__((aligned(64)));
static volatile uint64_t gsum[64];
static void s_ptw_vec(void) {
  cf_case("V-024/ptw_vector_lsu");
  const uint64_t n = 8 * vb, span = 4096 - n + 64;   // LMUL=8 group bytes; offsets keep the group inside P0
  int bad = 0;
  uint64_t s = 0;
  for (int i = 0; i < 256; i++) {
    const uint64_t off = ((uint64_t)i * 192) % span & ~63ull;
    uint64_t d = (uint64_t)i | 1, idx;
    __asm__ volatile("sfence.vma" ::: "memory");
    cf_vsetvl(n, CF_VTYPE(CF_E8, 3));
    __asm__ volatile("vle8.v v8, (%0)" ::"r"(TVA(0) + off) : "memory");
    for (int k = 0; k < (i % 64); k++) __asm__ volatile("mul %0, %0, %0" : "+r"(d));
    __asm__ volatile("andi %0, %1, 0" : "=r"(idx) : "r"(d));
    s += gsum[(i & 63) + idx];                        // DTLB miss on the gigapage, address ready after the chain
    __asm__ volatile("vse8.v v8, (%0)" ::"r"(vgrp) : "memory");
    gsum[(i * 7) & 63] = s + (uint64_t)i;
    bad += p1_memcmp(vgrp, pages[0] + off, n) != 0;   // P0 -> X: the same bytes through the identity map
  }
  cf_vsetvl(vb, CF_VTYPE(CF_E8, CF_M1));
  P1_CHECK(bad == 0, "ptw_vector_lsu: %d vector groups differ from page X", bad);
  cf_note(0x24, s, 0, 0);
}

static void s_v019(void) {
  cf_case("V-019/sv39_cp_wb");
  cf_spm_cp(TVA(0), WAY_OFF(1, 0), 0);               // P0 -> X
  ldslot(WAY_OFF(1, 0));
  cf_spm_wb(WAY_OFF(1, 0), TVA(0) + 64, 1);
  cf_case("V-019/remap_sfence");
  set_pte(l0t, 0, leaf(pages[1], PTE_R | PTE_W | PTE_A | PTE_D));   // P0 -> Y
  cf_sfence_all();
  cf_spm_cp(TVA(0), WAY_OFF(1, 1), 0);               // observes Y (no stale PTE)
  ldslot(WAY_OFF(1, 1));
  stslot(WAY_OFF(1, 2), 0x1902);
  cf_spm_wb(WAY_OFF(1, 2), TVA(0) + 128, 1);
  cf_case("V-019/revoke_sfence");
  set_pte(l0t, 0, 0);
  cf_sfence_all();
  cf_spm_cp(TVA(0), WAY_OFF(1, 3), 0);               // BRIDGE_XLATE(va)
  cf_spm_wb(WAY_OFF(1, 2), TVA(0), 0);
  ldslot(WAY_OFF(1, 3));
  cf_case("V-019/permissions");
  cf_spm_cp(TVA(1), WAY_OFF(1, 4), 0);               // read-only page: copy ok
  cf_spm_wb(WAY_OFF(1, 4), TVA(1), 0);               // write -> BRIDGE_XLATE
  cf_spm_cp(TVA(2), WAY_OFF(1, 5), 0);               // U page from S, SUM = 0 -> BRIDGE_XLATE
  cf_spm_cp(TVA(3), WAY_OFF(1, 5), 0);               // invalid
  cf_spm_cp(TVA(4), WAY_OFF(1, 5), 0);               // A = 0 (Svade)
  cf_spm_cp(TVA(5), WAY_OFF(1, 5), 0);               // D = 0: read ok
  cf_spm_wb(WAY_OFF(1, 5), TVA(5), 0);               // write needs D -> BRIDGE_XLATE
  cf_case("V-011/faulting_va_zero_effect");
  stslot(WAY_OFF(1, 6), 0x1106);
  cf_spm_cp(0x8000000000000000ull, WAY_OFF(1, 6), 0);  // non-canonical
  cf_spm_cp(TVA(9), WAY_OFF(1, 6), 0);               // unmapped
  cf_spm_cp(0x0000004000000000ull - 64, WAY_OFF(1, 6), 0);   // top of the lower half, unmapped
  ldslot(WAY_OFF(1, 6));
  cf_case("V-002/spm_bypasses_regular_tlb");
  stslot(WAY_OFF(2, 7), 0x0207);                     // offsets are not VAs: no translation, no page fault
  ldslot(WAY_OFF(2, 7));
}

static void s_sum(void) {
  cf_case("V-019/sum_user_page");
  cf_spm_cp(TVA(2), WAY_OFF(1, 7), 0);               // SUM = 1: allowed
  ldslot(WAY_OFF(1, 7));
}
static void s_space2(void) {
  cf_case("V-019/satp_switch");
  cf_spm_cp(TVA(0), WAY_OFF(1, 8), 0);               // new root: P0 -> Z
  ldslot(WAY_OFF(1, 8));
}
static void s_deleg(void) {
  cf_case("V-023/medeleg24_to_s");
  cf_spm_allocate(0);                                // spm_fault delegated: scause 24, 64-bit stval
  cf_spm_cp(TVA(9), WAY_OFF(1, 9), 0);               // BRIDGE_XLATE delegated
  cf_ld_v16(WAY_OFF(1, 9) + 1, 0);                   // ALIGN delegated
  cf_raw(CF_ENCODE_SPM_ALLOCATE(CF_X_RD, CF_X_RS1) | (CF_X_RS2 << 20), 1, 0);   // illegal: not delegated
}
static void u_mode(void) {
  cf_case("V-010/user_management_ops");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, 0);       // illegal in U
  cf_spm_allocate(0x08);
  cf_spm_deallocate(0x02);
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);               // S-level CSRs: illegal in U
  cf_csr(CF_CSRRW, CF_CSR_SPM_BASE, 0);
  cf_case("V-010/user_spm_ops");
  stslot(WAY_OFF(1, 10), 0x1010);                    // user SPM data ops are legal
  ldslot(WAY_OFF(1, 10));
  cf_spm_wb(WAY_OFF(1, 10), VA(pages[7]), 1);
  cf_spm_cp(VA(pages[7]) + 64, WAY_OFF(1, 11), 0);
  ldslot(WAY_OFF(1, 11));
}
static void s_preempt(void) {
  for (int i = 0; i < 24; i++) {
    stslot(WAY_OFF(1, 40 + i), 0x1600 + i);
    cf_spm_wb(WAY_OFF(1, 40 + i), VA(pages[7]) + 64 * i, 1);
    cf_spm_cp(VA(pages[7]) + 64 * i, WAY_OFF(1, 80 + i), 0);
    ldslot(WAY_OFF(1, 80 + i));
  }
}
static void s_other_owner(void) {
  cf_case("V-016/new_owner_isolated");
  ldslot(WAY_OFF(1, 40));                            // owner 1's slots: OWNER_DISABLED
  cf_spm_wb(WAY_OFF(1, 80), VA(pages[7]), 0);
  stslot(WAY_OFF(1, 200), 0x1690);                   // fresh slot converts for owner 2
}

int main(void) {
  cf_rt_init(P1_TEST_ID);
  vb = cf_vlenb();
  p1_printf("[cf] cf_vm VLEN=%d vlenb=%lu\n", VLEN_BITS, vb);
  cf_trap_fatal = 0;
  cfg(CTL_EN | OWNER(1), 0, 8 * CF_WAY_BYTES);
  cf_spm_allocate(0x06);
  build_tables();
  wline(VA(pages[0]), 0x190);                        // X
  wline(VA(pages[1]), 0x191);                        // Y
  wline(VA(pages[2]), 0x192);
  wline(VA(pages[3]), 0x193);
  wline(VA(pages[5]), 0x195);
  wline(VA(pages[6]), 0x196);                        // Z
  wline(VA(pages[7]) + 64, 0x197);

  cf_run_in(CF_PRIV_U, u_mode);
  cf_case("V-010/no_state_change");
  cf_csr_x0(CF_CSRRS, CF_CSR_SPM_CTL);               // unchanged by the U-mode attempts

  p1_csrw(satp, (8ull << 60) | (VA(root) >> 12));
  __asm__ volatile("sfence.vma" ::: "memory");
  cf_sync_rec();
  cf_run_in(CF_PRIV_S, s_ptw_vec);
  cf_run_in(CF_PRIV_S, s_v019);
  p1_csrs(mstatus, 1ull << 18);                      // SUM
  cf_sync_rec();
  cf_run_in(CF_PRIV_S, s_sum);
  p1_csrc(mstatus, 1ull << 18);
  p1_csrw(satp, (8ull << 60) | (VA(root2) >> 12));   // satp switch flushes the bridge TLB
  cf_sync_rec();
  cf_run_in(CF_PRIV_S, s_space2);
  p1_csrw(satp, (8ull << 60) | (VA(root) >> 12));
  p1_csrw(medeleg, 1ull << CF_MEDELEG_SPM_FAULT_BIT);
  P1_CHECK(p1_csrr(medeleg) == 1ull << CF_MEDELEG_SPM_FAULT_BIT, "medeleg[24] writable: %lx", p1_csrr(medeleg));
  cf_sync_rec();
  cf_run_in(CF_PRIV_S, s_deleg);
  p1_csrw(medeleg, 0);
  cf_sync_rec();

  cf_case("V-016/preempted_bridges");
  cf_irq_start(400);
  cf_run_in(CF_PRIV_S, s_preempt);
  cf_irq_stop();
  cf_note(0x16, cf_irq_count, 0, 0);
  P1_CHECK(cf_irq_count > 0, "no timer interrupt was taken");
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, CTL_EN | OWNER(2));   // context switch to another owner
  cf_run_in(CF_PRIV_S, s_other_owner);
  cf_spm_config(CF_SPM_CONFIG_SEL_SPM_CTL, CTL_EN | OWNER(1));
  cf_case("V-016/old_owner_data_preserved");
  ldslot(WAY_OFF(1, 40));
  ldslot(WAY_OFF(1, 80 + 23));

  p1_csrw(satp, 0);
  __asm__ volatile("sfence.vma" ::: "memory");
  cf_sync_rec();
  cf_spm_deallocate(0x06);
  cf_trap_fatal = 1;
  cf_end();
  return p1_finish("cf_vm");
}
