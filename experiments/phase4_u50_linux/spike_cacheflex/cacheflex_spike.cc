/*
 * CacheFlex functional extension for the Spike ISA simulator: a port of the sequential reference model in
 * tests/oracle/cforacle/archmodel.py (seven instructions, five SPM CSRs, cause 24).
 *
 *     spike --extlib=./libcacheflex_spike.so --isa=rv64imafdcv_xcacheflex ...
 *
 * A development aid only: it lets the guest test programs run in seconds instead of the hours an RTL boot takes.
 * It is not the hardware (bridges complete at once, there is no L2 behind the ways, no bus errors) and nothing that
 * runs on it is evidence for any CacheFlex requirement.
 */
#include <cstring>
#include <map>
#include <riscv/extension.h>
#include <riscv/mmu.h>
#include <riscv/processor.h>
#include <riscv/trap.h>

namespace {

constexpr int WAYS = 8, MIN_NORMAL_WAYS = 1, LINE = 64;
constexpr reg_t WAY_BYTES = 65536;
constexpr reg_t PAGE = 4096;
enum { F_BOUNDS = 1, F_ALIGN, F_OWNER_DISABLED, F_ILLEGAL_BITMAP, F_BACKING_PMP_WRAP, F_BUS, F_CAPACITY_BUSY, F_XLATE };
enum { OP_CONFIG, OP_ALLOCATE, OP_DEALLOCATE, OP_LD, OP_ST, OP_CP, OP_WB };
enum { CTL = 0x5c0, BASE, BOUND, BACKING, STATUS };

struct slot { uint16_t owner; uint8_t data[LINE]; };

struct model {
  reg_t enable = 0, preserve_default = 0, owner = 0, faults = 0, base = 0, bound = 0, backing = 0, active = 0;
  std::map<reg_t, slot> x;	/* X_STATE slots by SPM line offset; absent = a normal cache line */
  /* the CSR instruction being executed: W1C and set/clear act on the explicit operand, not on the merged value */
  int csr_cmd = 1;
  reg_t csr_operand = 0;
};

class spm_fault : public insn_trap_t {
 public:
  explicit spm_fault(reg_t tval) : insn_trap_t(24, false, tval) {}
  std::string name() override { return "trap_spm_fault"; }
};

class cacheflex_t : public extension_t {
 public:
  model m;
  const char *name() const override { return "cacheflex"; }
  std::vector<insn_desc_t> get_instructions(const processor_t &) override;
  std::vector<disasm_insn_t *> get_disasms(const processor_t * = nullptr) override { return {}; }
  std::vector<csr_t_p> get_csrs(processor_t &p) const override;
  void reset(processor_t &) override { m = model(); }

  [[noreturn]] void fault(int sub, int op, reg_t operand)
  {
    m.faults |= 1u << (sub - 1);
    throw spm_fault((reg_t(sub) << 56) | (reg_t(op) << 52) | (operand & ((reg_t(1) << 48) - 1)));
  }

  /* ENABLE, bounds and owner checks of one access; never converts a slot */
  void check(int op, reg_t off, reg_t span, reg_t va)
  {
    if (!m.enable)
      fault(F_OWNER_DISABLED, op, off);
    if (off % span)
      fault(F_ALIGN, op, off);
    if (op >= OP_CP && va % LINE)
      fault(F_ALIGN, op, va);
    if (off < m.base || off + span > m.bound || off + span < off)
      fault(F_BOUNDS, op, off);
    for (reg_t a = off & ~reg_t(LINE - 1); a < off + span; a += LINE)
      if (a / WAY_BYTES >= WAYS || !((m.active >> (a / WAY_BYTES)) & 1))
        fault(F_BOUNDS, op, off);
    for (reg_t a = off & ~reg_t(LINE - 1); a < off + span; a += LINE) {
      auto it = m.x.find(a);
      if (it != m.x.end() && it->second.owner != m.owner)
        fault(F_OWNER_DISABLED, op, off);
    }
  }

  uint8_t *convert(reg_t off)	/* zeroed on the first touch */
  {
    reg_t line = off & ~reg_t(LINE - 1);
    auto r = m.x.emplace(line, slot{});
    if (r.second)
      r.first->second.owner = uint16_t(m.owner);
    return r.first->second.data + (off - line);
  }
};

class cf_csr_t : public csr_t {
 public:
  cf_csr_t(processor_t *p, reg_t addr, model *m) : csr_t(p, addr), m(m) {}
  void verify_permissions(insn_t insn, bool write) const override
  {
    csr_t::verify_permissions(insn, write);
    if (write && address == STATUS)
      throw trap_illegal_instruction(insn.bits());
    m->csr_cmd = insn.rm() & 3;
    m->csr_operand = (insn.rm() & 4) ? insn.rs1() : reg_t(state->XPR[insn.rs1()]);
  }
  reg_t read() const noexcept override
  {
    switch (address) {
    case CTL:
      return m->enable | (m->active << 1) | (m->preserve_default << 9) | (m->owner << 16) | (m->faults << 32);
    case BASE: return m->base;
    case BOUND: return m->bound;
    case BACKING: return m->backing;
    default:
      return proc->VU.vlenb | (reg_t(WAYS) << 16) | (m->active << 24) | (reg_t(0x0100) << 40) | (reg_t(10) << 56);
    }
  }

 protected:
  bool unlogged_write(const reg_t val) noexcept override
  {
    switch (address) {
    case CTL:
      m->enable = val & 1;
      m->preserve_default = (val >> 9) & 1;
      m->owner = (val >> 16) & 0xffff;
      if (m->csr_cmd != 2)	/* W1C on csrrw/csrrc operands; csrrs can neither set nor clear a fault */
        m->faults &= ~((m->csr_operand >> 32) & 0xff);
      break;
    case BASE: m->base = val & ~reg_t(63); break;
    case BOUND: m->bound = val & ~reg_t(63); break;
    case BACKING: m->backing = val; break;
    }
    return true;
  }

 private:
  model *m;
};

std::vector<csr_t_p> cacheflex_t::get_csrs(processor_t &p) const
{
  std::vector<csr_t_p> v;
  for (reg_t a = CTL; a <= STATUS; a++)
    v.push_back(std::make_shared<cf_csr_t>(&p, a, const_cast<model *>(&m)));
  return v;
}

cacheflex_t *ext(processor_t *p) { return static_cast<cacheflex_t *>(p->get_extension("cacheflex")); }

void illegal(insn_t insn) { throw trap_illegal_instruction(insn.bits()); }

void write_rd(processor_t *p, insn_t insn, reg_t v)
{
  p->get_state()->log_reg_write[insn.rd() << 4] = {v, 0};
  p->get_state()->XPR.write(insn.rd(), v);
}

/* custom-0: spm_ld, spm_st, spm_cp, spm_wb */
reg_t data_op(processor_t *p, insn_t insn, reg_t pc)
{
  cacheflex_t *e = ext(p);
  state_t *s = p->get_state();
  auto &V = p->VU;
  reg_t f3 = insn.rm(), a = s->XPR[insn.rs1()], b = s->XPR[insn.rs2()];

  if (f3 <= 1) {	/* vector register <-> SPM, vlenb bytes, EMUL = 1 */
    bool vm = (insn.bits() >> 25) & 1;
    if (((insn.bits() >> 26) & 0x3f) || insn.rs2() || !p->any_vector_extensions() ||
        !s->sstatus->enabled(SSTATUS_VS) || V.vill || V.vflmul > 1 || (f3 == 0 && !vm && insn.rd() == 0))
      illegal(insn);
    e->check(f3 ? OP_ST : OP_LD, a, V.vlenb, 0);
    reg_t esz = V.vsew / 8, vl = V.vl->read();
    bool any = false;
    for (reg_t i = V.vstart->read(); i < vl; i++) {
      if (!vm && !V.mask_elt(0, i))
        continue;
      any = true;
      for (reg_t k = i * esz; k < (i + 1) * esz; k++) {
        uint8_t *d = e->convert(a + k);
        if (f3)
          *d = V.elt<uint8_t>(insn.rd(), k);
        else
          V.elt<uint8_t>(insn.rd(), k, true) = *d;
      }
    }
    if (any && !f3)
      s->sstatus->dirty(SSTATUS_VS);
    V.vstart->write_raw(0);
    return pc + 4;
  }
  if (f3 > 3 || insn.rd() || (insn.bits() >> 25))
    illegal(insn);
  reg_t off = f3 == 2 ? b : a, va = f3 == 2 ? a : b;
  int op = f3 == 2 ? OP_CP : OP_WB;
  uint64_t buf[LINE / 8];
  e->check(op, off, LINE, va);
  try {			/* translation and protection faults of the regular-memory side are BRIDGE_XLATE */
    if (op == OP_CP) {
      for (int i = 0; i < LINE / 8; i++)
        buf[i] = p->get_mmu()->load<uint64_t>(va + 8 * i);
      memcpy(e->convert(off), buf, LINE);
    } else {
      auto it = e->m.x.find(off);
      if (it == e->m.x.end())
        memset(buf, 0, LINE);
      else
        memcpy(buf, it->second.data, LINE);
      for (int i = 0; i < LINE / 8; i++)
        p->get_mmu()->store<uint64_t>(va + 8 * i, buf[i]);
      e->convert(off);
    }
  } catch (mem_trap_t &) {
    e->fault(F_XLATE, op, va);
  }
  return pc + 4;
}

/* custom-1: spm_config, spm_allocate, spm_deallocate */
reg_t manage_op(processor_t *p, insn_t insn, reg_t pc)
{
  cacheflex_t *e = ext(p);
  model &m = e->m;
  state_t *s = p->get_state();
  reg_t f3 = insn.rm(), v = s->XPR[insn.rs1()], ways = v & 0xff;

  if (f3 > 2 || (insn.bits() >> 25) || (f3 == 0 ? insn.rd() : insn.rs2()) || s->prv == PRV_U)
    illegal(insn);
  if (f3 == 0) {
    static const int sel[] = {CTL, BASE, BOUND, BACKING};
    if (v > 3)
      e->fault(F_ILLEGAL_BITMAP, OP_CONFIG, v);
    m.csr_cmd = 1;
    m.csr_operand = s->XPR[insn.rs2()];
    s->csrmap[sel[v]]->write(m.csr_operand);
    return pc + 4;
  }
  if (f3 == 1) {
    if ((v >> 8) || !ways)
      e->fault(F_ILLEGAL_BITMAP, OP_ALLOCATE, v);
    if ((ways & m.active) || __builtin_popcountll(ways | m.active) > WAYS - MIN_NORMAL_WAYS)
      e->fault(F_CAPACITY_BUSY, OP_ALLOCATE, v);
    m.active |= ways;
    write_rd(p, insn, m.active);
    return pc + 4;
  }
  if ((v >> 9) || !ways || (ways & ~m.active))
    e->fault(F_ILLEGAL_BITMAP, OP_DEALLOCATE, v);
  if ((v >> 8) & 1) {	/* preserve: spill this owner's slots to the backing buffer (a physical address) */
    if (m.backing % PAGE)
      e->fault(F_BACKING_PMP_WRAP, OP_DEALLOCATE, m.backing);
    reg_t prv = s->prv;
    p->get_mmu()->flush_tlb();
    s->prv = PRV_M;	/* untranslated stores; mstatus.MPRV is 0 in S-mode kernels */
    for (int w = 0, k = 0; w < WAYS; w++) {
      if (!((ways >> w) & 1))
        continue;
      for (reg_t o = 0; o < WAY_BYTES; o += LINE) {
        auto it = m.x.find(w * WAY_BYTES + o);
        if (it != m.x.end() && it->second.owner == m.owner)
          for (int i = 0; i < LINE; i += 8) {
            uint64_t d;
            memcpy(&d, it->second.data + i, 8);
            p->get_mmu()->store<uint64_t>(m.backing + k * WAY_BYTES + o + i, d);
          }
      }
      k++;
    }
    s->prv = prv;
    p->get_mmu()->flush_tlb();
  }
  for (auto it = m.x.begin(); it != m.x.end();)
    it = ((ways >> (it->first / WAY_BYTES)) & 1) ? m.x.erase(it) : std::next(it);
  m.active &= ~ways;
  write_rd(p, insn, m.active);
  return pc + 4;
}

std::vector<insn_desc_t> cacheflex_t::get_instructions(const processor_t &)
{
  auto d = [](insn_bits_t match, insn_func_t f) {
    return insn_desc_t{match, 0x7f, f, f, f, f, f, f, f, f};
  };
  return {d(0x0b, data_op), d(0x2b, manage_op)};
}

}  // namespace

REGISTER_EXTENSION(cacheflex, []() { return new cacheflex_t; })
