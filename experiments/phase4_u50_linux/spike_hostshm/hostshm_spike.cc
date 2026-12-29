// Spike devices for LNX-T13 (spike_mailbox.py --handoff).  Development aid only: no receipt is made from it.
//
// cf_hostshm  HOST_SHARED as the guest sees it through a non-coherent cache: 512 KiB, 8 ways, 64-byte lines with a valid
//             and a dirty bit over a separate copy of the HBM.  The host's half of the exchange (host/src/u50_handoff.c,
//             the code u50-run uses) works on the HBM copy only, as DMA does.  So without the guest's discard the guest
//             reads old data, and without its clean the host does.
//             --device=cf_hostshm,rounds=N,json=FILE[,evict=K][,delay=T]
//             evict: a random line leaves the cache every K accesses; delay: the host looks every T device ticks
// cf_l2ctl    the control page of the L2; a store to Flush64 (0x200) writes the line back if dirty and drops it.
//
// HOST_SHARED must not be in Spike's -m list: a device behind RAM is never asked.
#include <riscv/abstract_device.h>
#include <riscv/sim.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <random>
#include <string>
#include <vector>

#include "cacheflex_memmap.h"
#include "u50_handoff_host.h"

// host/src/u50_host.c has the real one, for ^C
extern "C" int u50_cancel_requested(void) { return 0; }

namespace {

constexpr reg_t BASE = CF_MM_HOST_SHARED_BASE, SIZE = CF_MM_HOST_SHARED_SIZE, LINE = 64, SETS = 1024, WAYS = 8;

struct cache_t {
  struct line_t { bool valid = false, dirty = false; reg_t addr = 0; uint8_t data[LINE]; };
  std::vector<uint8_t> hbm = std::vector<uint8_t>(SIZE, 0xE5);
  std::vector<line_t> lines = std::vector<line_t>(SETS * WAYS);
  std::minstd_rand rng{1};
  unsigned long accesses = 0, fills = 0, writebacks = 0, evictions = 0, flushes = 0, evict = 0;

  void drop(line_t &l) {
    if (l.valid && l.dirty) memcpy(&hbm[l.addr], l.data, LINE), writebacks++;
    l.valid = l.dirty = false;
  }
  line_t *find(reg_t a) {
    for (reg_t w = 0; w < WAYS; w++) {
      line_t &l = lines[a / LINE % SETS * WAYS + w];
      if (l.valid && l.addr == a) return &l;
    }
    return nullptr;
  }
  line_t &get(reg_t a) {
    if (evict && ++accesses % evict == 0) drop(lines[rng() % lines.size()]), evictions++;
    if (line_t *l = find(a)) return *l;
    line_t *v = &lines[a / LINE % SETS * WAYS + rng() % WAYS];
    for (reg_t w = 0; w < WAYS; w++)
      if (!lines[a / LINE % SETS * WAYS + w].valid) v = &lines[a / LINE % SETS * WAYS + w];
    drop(*v);
    v->valid = true, v->addr = a, fills++;
    memcpy(v->data, &hbm[a], LINE);
    return *v;
  }
  void flush(reg_t a) {
    flushes++;
    if (line_t *l = find(a)) drop(*l);
  }
} cache;

int dma_read(void *, uint64_t gpa, void *dst, size_t n, const char *) {
  memcpy(dst, &cache.hbm.at(gpa - BASE), n);
  return 0;
}
int dma_write(void *, uint64_t gpa, const void *src, size_t n, const char *) {
  memcpy(&cache.hbm.at(gpa - BASE), src, n);
  return 0;
}

std::string arg(const std::vector<std::string> &args, const std::string &key, const std::string &dflt) {
  for (const auto &a : args)
    if (a.compare(0, key.size() + 1, key + "=") == 0) return a.substr(key.size() + 1);
  return dflt;
}

}  // namespace

class cf_hostshm_t : public abstract_device_t {
 public:
  explicit cf_hostshm_t(const std::vector<std::string> &args)
      : json(arg(args, "json", "")), delay(std::max(1ul, std::stoul(arg(args, "delay", "1")))) {
    cache.evict = std::stoul(arg(args, "evict", "0"));
    if (json.empty() || u50_handoff_init(&h, std::stoul(arg(args, "rounds", "4")), 0) || u50_handoff_prepare(&h, &io))
      fprintf(stderr, "cf_hostshm: bad arguments\n"), exit(64);
    report(false);
  }
  bool load(reg_t a, size_t n, uint8_t *b) override {
    if (a % LINE + n > LINE || a + n > SIZE) return false;
    memcpy(b, cache.get(a - a % LINE).data + a % LINE, n);
    return true;
  }
  bool store(reg_t a, size_t n, const uint8_t *b) override {
    if (a % LINE + n > LINE || a + n > SIZE) return false;
    cache_t::line_t &l = cache.get(a - a % LINE);
    memcpy(l.data + a % LINE, b, n);
    l.dirty = true;
    return true;
  }
  reg_t size() override { return SIZE; }
  void tick(reg_t) override {
    if (over || ++ticks % delay) return;
    u50_handoff_poll(&h, &io);
    if (h.bye || h.failed) {
      over = true;
      u50_handoff_finish(&h, &io);
    }
    if (over || h.done != reported) report(over);
  }

 private:
  void report(bool finished) {
    reported = h.done;
    FILE *f = fopen(json.c_str(), "w");
    if (!f) return;
    fprintf(f, "{\"finished\": %s, \"ok\": %s, \"detail\": \"%s\", \"rounds\": %u, \"done\": %u, \"bye\": %d, \"guards_intact\": %d,\n",
            finished ? "true" : "false", finished && u50_handoff_ok(&h) ? "true" : "false", h.detail, h.rounds, h.done, h.bye,
            h.guards_intact);
    fprintf(f, " \"cache\": {\"fills\": %lu, \"writebacks\": %lu, \"evictions\": %lu, \"flushes\": %lu},\n \"log\": [", cache.fills,
            cache.writebacks, cache.evictions, cache.flushes);
    for (uint32_t i = 0; i < h.nlog; i++) {
      const u50_ho_round_t &r = h.log[i];
      fprintf(f, "%s\n  {\"round\": %u, \"bytes\": %u, \"warm\": %d, \"stale\": %u, \"h2g\": \"%s\", \"guest_h2g\": \"%s\", "
              "\"g2h\": \"%s\", \"guest_g2h\": \"%s\", \"reply_matches\": %d}",
              i ? "," : "", r.round, r.bytes, r.warm, r.stale, r.h2g_sha, r.guest_h2g_sha, r.g2h_sha, r.guest_g2h_sha,
              r.reply_matches);
    }
    fprintf(f, "]}\n");
    fclose(f);
  }
  u50_handoff_t h;
  const u50_ho_io_t io = {nullptr, dma_read, dma_write};
  const std::string json;
  const unsigned long delay;
  unsigned long ticks = 0;
  uint32_t reported = 0;
  bool over = false;
};

class cf_l2ctl_t : public abstract_device_t {
 public:
  bool load(reg_t, size_t n, uint8_t *b) override { return memset(b, 0, n), true; }
  bool store(reg_t a, size_t n, const uint8_t *b) override {
    if (a != 0x200 || n != 8) return false;
    uint64_t pa;
    memcpy(&pa, b, 8);
    if (pa >= BASE && pa < BASE + SIZE) cache.flush((pa - BASE) / LINE * LINE);  // elsewhere Spike's memory is coherent
    return true;
  }
  reg_t size() override { return CF_MM_L2_CTRL_SIZE; }
};

static cf_hostshm_t *hostshm_parse(const void *, const sim_t *, reg_t *base, const std::vector<std::string> &args) {
  *base = BASE;
  return new cf_hostshm_t(args);
}
static cf_l2ctl_t *l2ctl_parse(const void *, const sim_t *, reg_t *base, const std::vector<std::string> &) {
  *base = CF_MM_L2_CTRL_BASE;
  return new cf_l2ctl_t;
}
static std::string no_dts(const sim_t *, const std::vector<std::string> &) { return ""; }

REGISTER_DEVICE(cf_hostshm, hostshm_parse, no_dts)
REGISTER_DEVICE(cf_l2ctl, l2ctl_parse, no_dts)
