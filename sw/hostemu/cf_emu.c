/*
 * cf_emu.c - host sequential model of the CacheFlex ISA (see cf_emu.h).  Constants come from the
 * generated contracts/generated/cacheflex_isa.h; semantics follow contracts/interface_registry.json
 * (spm.*, csrs.*, isa.instructions[].semantics).
 */
#include "cf_emu.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cacheflex_isa.h"

#define EMU_SLOTS CF_SPM_SLOTS_TOTAL
#define EMU_BYTES CF_SPM_L2_BYTES
#define EMU_SLOTS_PER_WAY (CF_SPM_WAY_BYTES / CF_SPM_SLOT_BYTES)
#define EMU_TRACE_MAX 200000u
#define EMU_TRACE_LEN 112u

static struct {
  unsigned vlenb;
  unsigned char spm[EMU_BYTES];
  unsigned char conv[EMU_SLOTS];
  uint16_t owner_tag[EMU_SLOTS];
  unsigned enable, preserve_default, owner, faults, active;
  uint64_t base, bound, backing;
  cf_emu_faults_t f;
  cf_emu_counters_t c;
  int trace_on;
  size_t ntrace;
  char (*trace)[EMU_TRACE_LEN];
} E;

void cf_emu_fatal(const char *msg) {
  fprintf(stderr, "cf_emu fatal: %s\n", msg);
  exit(70);
}

static void trace(const char *fmt, ...) {
  va_list ap;
  if (!E.trace_on) return;
  if (!E.trace) {
    E.trace = calloc(EMU_TRACE_MAX, EMU_TRACE_LEN);
    if (!E.trace) cf_emu_fatal("trace alloc");
  }
  if (E.ntrace >= EMU_TRACE_MAX) return;
  va_start(ap, fmt);
  vsnprintf(E.trace[E.ntrace++], EMU_TRACE_LEN, fmt, ap);
  va_end(ap);
}

void cf_emu_reset(unsigned vlenb) {
  void *t = E.trace;
  memset(&E, 0, sizeof(E));
  E.trace = t;
  if (vlenb != 16 && vlenb != 32 && vlenb != 64 && vlenb != 128 && vlenb != 256) cf_emu_fatal("bad vlenb");
  E.vlenb = vlenb;
}

unsigned long cf_emu_vlenb(void) { return E.vlenb ? E.vlenb : 64; }
const cf_emu_faults_t *cf_emu_faults(void) { return &E.f; }
void cf_emu_clear_faults(void) { memset(&E.f, 0, sizeof(E.f)); }
const cf_emu_counters_t *cf_emu_counters(void) { return &E.c; }
void cf_emu_trace_enable(int on) { E.trace_on = on; }
size_t cf_emu_trace_count(void) { return E.ntrace; }
const char *cf_emu_trace_line(size_t i) { return i < E.ntrace ? E.trace[i] : ""; }
void cf_emu_trace_clear(void) { E.ntrace = 0; }
const unsigned char *cf_emu_spm_bytes(void) { return E.spm; }
int cf_emu_slot_converted(uint64_t off) { return off < EMU_BYTES && E.conv[off / CF_SPM_SLOT_BYTES]; }
unsigned cf_emu_slot_owner(uint64_t off) { return off < EMU_BYTES ? E.owner_tag[off / CF_SPM_SLOT_BYTES] : 0; }

static void fault(unsigned subcode, unsigned op_id, uint64_t operand) {
  E.faults |= 1u << (subcode - 1u);
  E.f.count++;
  E.f.last_subcode = subcode;
  E.f.last_op_id = op_id;
  E.f.last_tval = CF_SPM_FAULT_TVAL(subcode, op_id, operand);
  trace("FAULT subcode=%u op=%u operand=0x%llx", subcode, op_id, (unsigned long long)operand);
}

/* Pre-checks over the full span; returns 0 when legal.  Zero side effects on fault. */
static int check_span(unsigned op_id, uint64_t off, uint64_t span, uint64_t align, uintptr_t reg_va) {
  uint64_t s;
  if (!E.enable) { fault(CF_SPM_FAULT_OWNER_DISABLED, op_id, off); return 1; }
  if (off % align) { fault(CF_SPM_FAULT_ALIGN, op_id, off); return 1; }
  if (reg_va % CF_BRIDGE_BYTES) { fault(CF_SPM_FAULT_ALIGN, op_id, reg_va); return 1; }
  if (off < E.base || off + span < off || off + span > E.bound || off + span > EMU_BYTES) {
    fault(CF_SPM_FAULT_BOUNDS, op_id, off);
    return 1;
  }
  for (s = off / CF_SPM_SLOT_BYTES; s <= (off + span - 1) / CF_SPM_SLOT_BYTES; s++) {
    if (!(E.active & (1u << (s / EMU_SLOTS_PER_WAY)))) { fault(CF_SPM_FAULT_BOUNDS, op_id, off); return 1; }
    if (E.conv[s] && E.owner_tag[s] != E.owner) { fault(CF_SPM_FAULT_OWNER_DISABLED, op_id, off); return 1; }
  }
  return 0;
}

static void convert(uint64_t slot) {
  if (E.conv[slot]) return;
  memset(&E.spm[slot * CF_SPM_SLOT_BYTES], 0, CF_SPM_SLOT_BYTES);  /* deterministic zeroing */
  E.conv[slot] = 1;
  E.owner_tag[slot] = (uint16_t)E.owner;
  E.c.conversions++;
}

void cf_emu_spm_cp(const void *reg_va, uint64_t off) {
  trace("spm_cp va=%p off=0x%llx", reg_va, (unsigned long long)off);
  E.c.spm_cp++;
  if (check_span(CF_OP_ID_SPM_CP, off, CF_BRIDGE_BYTES, CF_BRIDGE_BYTES, (uintptr_t)reg_va)) return;
  convert(off / CF_SPM_SLOT_BYTES);
  memcpy(&E.spm[off], reg_va, CF_BRIDGE_BYTES);
}

void cf_emu_spm_wb(uint64_t off, void *reg_va) {
  trace("spm_wb off=0x%llx va=%p", (unsigned long long)off, reg_va);
  E.c.spm_wb++;
  if (check_span(CF_OP_ID_SPM_WB, off, CF_BRIDGE_BYTES, CF_BRIDGE_BYTES, (uintptr_t)reg_va)) return;
  convert(off / CF_SPM_SLOT_BYTES);
  memcpy(reg_va, &E.spm[off], CF_BRIDGE_BYTES);
}

/* active elements (SEW = 8): [lo, hi) of the vlenb span */
static void ld_range(unsigned char *dst_base, uint64_t off, size_t lo, size_t hi) {
  size_t i;
  E.c.spm_ld++;
  if (hi > E.vlenb) hi = E.vlenb;
  if (check_span(CF_OP_ID_SPM_LD, off, E.vlenb, E.vlenb, 0)) return;
  for (i = lo; i < hi; i++) convert((off + i) / CF_SPM_SLOT_BYTES);
  for (i = lo; i < hi; i++) dst_base[i] = E.spm[off + i];
}

static void st_range(uint64_t off, const unsigned char *src_base, size_t lo, size_t hi) {
  size_t i;
  E.c.spm_st++;
  if (hi > E.vlenb) hi = E.vlenb;
  if (check_span(CF_OP_ID_SPM_ST, off, E.vlenb, E.vlenb, 0)) return;
  for (i = lo; i < hi; i++) convert((off + i) / CF_SPM_SLOT_BYTES);
  for (i = lo; i < hi; i++) E.spm[off + i] = src_base[i];
}

void cf_emu_spm_ld(void *dst, uint64_t off, size_t n) {
  trace("spm_ld off=0x%llx n=%zu", (unsigned long long)off, n);
  ld_range((unsigned char *)dst, off, 0, n);
}

void cf_emu_spm_st(uint64_t off, const void *src, size_t n) {
  trace("spm_st off=0x%llx n=%zu", (unsigned long long)off, n);
  st_range(off, (const unsigned char *)src, 0, n);
}

void cf_emu_spm_ld_range(uintptr_t mem_base, uint64_t off, size_t lo, size_t hi) {
  trace("spm_ld.m off=0x%llx [%zu,%zu)", (unsigned long long)off, lo, hi);
  ld_range((unsigned char *)mem_base, off, lo, hi);
}

void cf_emu_spm_st_range(uint64_t off, uintptr_t mem_base, size_t lo, size_t hi) {
  trace("spm_st.m off=0x%llx [%zu,%zu)", (unsigned long long)off, lo, hi);
  st_range(off, (const unsigned char *)mem_base, lo, hi);
}

void cf_emu_fence(void) {
  E.c.fences++;
  trace("fence");
}

static unsigned popcount8(unsigned v) {
  unsigned n = 0;
  for (v &= 0xFFu; v; v &= v - 1u) n++;
  return n;
}

uint64_t cf_emu_spm_allocate(uint64_t rs1) {
  unsigned ways = (unsigned)(rs1 & CF_WAY_OPERAND_WAYS_MASK);
  E.c.mgmt++;
  if ((rs1 & ~CF_WAY_OPERAND_WAYS_MASK) || !ways) {
    fault(CF_SPM_FAULT_ILLEGAL_BITMAP_SELECTOR, CF_OP_ID_SPM_ALLOCATE, rs1);
    return 0;
  }
  if ((E.active & ways) || popcount8(E.active | ways) > CF_SPM_L2_WAYS - CF_SPM_MIN_NORMAL_WAYS) {
    fault(CF_SPM_FAULT_CAPACITY_BUSY, CF_OP_ID_SPM_ALLOCATE, rs1);
    return 0;
  }
  E.active |= ways;
  trace("spm_allocate rs1=0x%llx rd=0x%x", (unsigned long long)rs1, E.active);
  return E.active;
}

uint64_t cf_emu_spm_deallocate(uint64_t rs1) {
  unsigned ways = (unsigned)(rs1 & CF_WAY_OPERAND_WAYS_MASK), w, k = 0, set;
  int preserve = (rs1 & CF_WAY_OPERAND_PRESERVE_MASK) != 0;
  E.c.mgmt++;
  if ((rs1 & CF_WAY_OPERAND_RESERVED_MASK) || !ways || (ways & ~E.active)) {
    fault(CF_SPM_FAULT_ILLEGAL_BITMAP_SELECTOR, CF_OP_ID_SPM_DEALLOCATE, rs1);
    return 0;
  }
  if (preserve) {
    uint64_t span = (uint64_t)popcount8(ways) * CF_SPM_WAY_BYTES;
    /* V-020: the spill range [backing, backing + span) may end exactly at 2^64; it wraps only when
     * backing + span > 2^64, i.e. span > 2^64 - backing (backing != 0) */
    if (E.backing % CF_SPM_BACKING_PTR_ALIGN_BYTES || (E.backing && span > (uint64_t)0 - E.backing)) {
      fault(CF_SPM_FAULT_BACKING_PMP_WRAP, CF_OP_ID_SPM_DEALLOCATE, E.backing);
      return 0;
    }
  }
  for (w = 0; w < CF_SPM_L2_WAYS; w++) {
    if (!(ways & (1u << w))) continue;
    for (set = 0; set < CF_SPM_SETS; set++) {
      uint64_t s = (uint64_t)w * EMU_SLOTS_PER_WAY + set;
      if (!E.conv[s]) continue;
      if (preserve && E.owner_tag[s] == E.owner) {
        memcpy((unsigned char *)(uintptr_t)(E.backing + (uint64_t)k * CF_SPM_WAY_BYTES + (uint64_t)set * 64u),
               &E.spm[s * CF_SPM_SLOT_BYTES], CF_SPM_SLOT_BYTES);
        E.c.spilled_lines++;
      }
      memset(&E.spm[s * CF_SPM_SLOT_BYTES], 0, CF_SPM_SLOT_BYTES);  /* wipe */
      E.conv[s] = 0;
      E.owner_tag[s] = 0;
    }
    k++;
  }
  E.active &= ~ways;
  trace("spm_deallocate rs1=0x%llx rd=0x%x", (unsigned long long)rs1, E.active);
  return E.active;
}

static uint64_t ctl_value(void) {
  return ((uint64_t)E.enable << CF_SPM_CTL_ENABLE_SHIFT) | ((uint64_t)E.active << CF_SPM_CTL_ACTIVE_WAYS_SHIFT) |
         ((uint64_t)E.preserve_default << CF_SPM_CTL_PRESERVE_DEFAULT_SHIFT) |
         ((uint64_t)E.owner << CF_SPM_CTL_OWNER_ID_SHIFT) | ((uint64_t)E.faults << CF_SPM_CTL_FAULTS_SHIFT);
}

uint64_t cf_emu_csr_read(unsigned csr) {
  switch (csr) {
  case CF_CSR_SPM_CTL: return ctl_value();
  case CF_CSR_SPM_BASE: return E.base;
  case CF_CSR_SPM_BOUND: return E.bound;
  case CF_CSR_SPM_BACKING_PTR: return E.backing;
  case CF_CSR_SPM_STATUS:
    return ((uint64_t)E.vlenb << CF_SPM_STATUS_VLENB_SHIFT) |
           ((uint64_t)CF_SPM_STATUS_MAX_WAYS_VALUE << CF_SPM_STATUS_MAX_WAYS_SHIFT) |
           ((uint64_t)E.active << CF_SPM_STATUS_ACTIVE_WAYS_SHIFT) |
           ((uint64_t)0 << CF_SPM_STATUS_PENDING_BRIDGES_SHIFT) |
           ((uint64_t)CF_SPM_STATUS_ISA_VER_VALUE << CF_SPM_STATUS_ISA_VER_SHIFT) |
           ((uint64_t)CF_SPM_STATUS_NUM_SETS_LOG2_VALUE << CF_SPM_STATUS_NUM_SETS_LOG2_SHIFT);
  default: cf_emu_fatal("csr read: not a CacheFlex CSR");
  }
  return 0;
}

#define RW_CTL_MASK (CF_SPM_CTL_ENABLE_MASK | CF_SPM_CTL_PRESERVE_DEFAULT_MASK | CF_SPM_CTL_OWNER_ID_MASK)

static void set_ctl_rw(uint64_t v) {
  E.enable = (unsigned)((v & CF_SPM_CTL_ENABLE_MASK) >> CF_SPM_CTL_ENABLE_SHIFT);
  E.preserve_default = (unsigned)((v & CF_SPM_CTL_PRESERVE_DEFAULT_MASK) >> CF_SPM_CTL_PRESERVE_DEFAULT_SHIFT);
  E.owner = (unsigned)((v & CF_SPM_CTL_OWNER_ID_MASK) >> CF_SPM_CTL_OWNER_ID_SHIFT);
}

static uint64_t csr_write(unsigned csr, int kind, uint64_t v) {
  uint64_t old = cf_emu_csr_read(csr);
  const char *kn = kind == 0 ? "csrrw" : kind == 1 ? "csrrs" : "csrrc";
  if (csr == CF_CSR_SPM_STATUS) {
    if (kind == 0 || v) { E.f.illegal_count++; trace("ILLEGAL %s spm_status", kn); }
    return old;
  }
  if (csr == CF_CSR_SPM_CTL) {
    uint64_t rw = old & RW_CTL_MASK;
    unsigned fmask = (unsigned)((v & CF_SPM_CTL_FAULTS_MASK) >> CF_SPM_CTL_FAULTS_SHIFT);
    if (kind == 0) { rw = v & RW_CTL_MASK; E.faults &= ~fmask; }
    else if (kind == 1) { rw |= v & RW_CTL_MASK; }
    else { rw &= ~(v & RW_CTL_MASK); E.faults &= ~fmask; }
    set_ctl_rw(rw);
  } else {
    uint64_t nv = kind == 0 ? v : kind == 1 ? (old | v) : (old & ~v);
    if (csr == CF_CSR_SPM_BASE) E.base = nv & ~(uint64_t)(CF_SPM_BASE_ALIGN_BYTES - 1u);
    else if (csr == CF_CSR_SPM_BOUND) E.bound = nv & ~(uint64_t)(CF_SPM_BOUND_ALIGN_BYTES - 1u);
    else E.backing = nv;
  }
  trace("%s csr=0x%x val=0x%llx new=0x%llx", kn, csr, (unsigned long long)v,
        (unsigned long long)cf_emu_csr_read(csr));
  return old;
}

uint64_t cf_emu_csr_rw(unsigned csr, uint64_t v) { return csr_write(csr, 0, v); }
uint64_t cf_emu_csr_rs(unsigned csr, uint64_t m) { return csr_write(csr, 1, m); }
uint64_t cf_emu_csr_rc(unsigned csr, uint64_t m) { return csr_write(csr, 2, m); }

void cf_emu_spm_config(uint64_t sel, uint64_t data) {
  E.c.mgmt++;
  if (sel >= 4) { fault(CF_SPM_FAULT_ILLEGAL_BITMAP_SELECTOR, CF_OP_ID_SPM_CONFIG, sel); return; }
  trace("spm_config sel=%llu", (unsigned long long)sel);
  csr_write(CF_CSR_SPM_CTL + (unsigned)sel, 0, data);
}
