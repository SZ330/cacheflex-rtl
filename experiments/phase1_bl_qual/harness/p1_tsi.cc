// Phase-1 BL qualification harness: minimal fesvr-free TSI host.
//
// Implements the `serial_tick` DPI imported by testchipip SimSerial.v and
// speaks the testchipip SerialAdapter protocol (SerialAdapter.scala):
//   cmd(0=read,1=write), addr[31:0], addr[63:32], (nwords-1)[31:0], [63:32],
//   then nwords data words for a write; a read streams nwords words back.
// The adapter processes commands strictly in order, so a read issued after a
// write observes it. All accesses traverse the coherent system bus, so the
// host sees the newest value of lines held dirty in the core's L1/L2.
//
// Mailbox protocol on `tohost` (program side in tests/common/p1_rt.c):
//   bit0 = 1                 : exit, code = tohost >> 1
//   dev=1,cmd=1 (bits 63:48) : putchar(payload[7:0])
//   dev=2,cmd=0              : puts(NUL-terminated string at payload[47:0])
// After consuming a non-exit command the host writes tohost=0 and
// fromhost=(dev<<56|cmd<<48|1); the program spins until tohost reads 0.
#include <svdpi.h>
#include <vpi_user.h>
#include <deque>
#include <vector>
#include <string>
#include <functional>
#include <cstring>
#include <cstdlib>
#include <cstdio>
#include "p1_harness.h"

namespace {

struct Req {
  bool is_read;
  uint64_t addr;
  uint32_t nwords;
  std::vector<uint32_t> wdata;
  std::function<void(const std::vector<uint32_t> &)> done;
};

struct Dump {
  uint64_t addr;
  uint64_t bytes;
  std::string file;
};

std::deque<uint32_t> in_q;      // host -> target words
std::deque<uint32_t> out_q;     // target -> host words
std::deque<Req> reqs;           // pending requests
bool active = false;
Req cur;
size_t cur_in_mark = 0;         // words of cur still to be accepted (writes)

bool configured = false;
uint64_t tohost_addr = 0, fromhost_addr = 0, progress_addr = 0;
uint64_t poll_interval = 1000;
uint64_t next_poll = 0;
int fast_polls = 0;
std::vector<Dump> dumps;
std::vector<std::pair<uint64_t, uint64_t>> pokes;  // +poke=<hexaddr>:<hexval64>
uint64_t msip_addr = 0x2000000;                     // CLINT msip[0]
bool booted = false;
bool dumping = false;
bool timeout_mode = false;
std::string console;
uint64_t n_polls = 0, n_cmds = 0;
bool progress_valid = false;
uint64_t progress_value = 0;
uint64_t stall_limit = 0;        // +stall=<cycles>: hang if progress word frozen
uint64_t progress_changed_at = 0;
uint64_t hang_at = 0;
const uint64_t hang_dump_grace = 2000000;  // cycles allowed for the post-hang dump

void parse_args() {
  s_vpi_vlog_info info;
  if (!vpi_get_vlog_info(&info)) abort();
  for (int i = 1; i < info.argc; i++) {
    std::string a(info.argv[i]);
    auto val = [&](const char *k) -> const char * {
      size_t n = strlen(k);
      return a.compare(0, n, k) == 0 ? info.argv[i] + n : nullptr;
    };
    const char *p;
    if ((p = val("+tohost="))) tohost_addr = strtoull(p, NULL, 16);
    else if ((p = val("+fromhost="))) fromhost_addr = strtoull(p, NULL, 16);
    else if ((p = val("+progress="))) progress_addr = strtoull(p, NULL, 16);
    else if ((p = val("+poll="))) poll_interval = strtoull(p, NULL, 0);
    else if ((p = val("+msip="))) msip_addr = strtoull(p, NULL, 16);
    else if ((p = val("+stall="))) stall_limit = strtoull(p, NULL, 0);
    else if ((p = val("+poke="))) {
      std::string s(p);
      size_t c = s.find(':');
      if (c == std::string::npos) { fprintf(stderr, "[p1] bad +poke=%s\n", p); abort(); }
      pokes.push_back({strtoull(s.substr(0, c).c_str(), NULL, 16),
                       strtoull(s.substr(c + 1).c_str(), NULL, 16)});
    }
    else if ((p = val("+dump="))) {
      std::string s(p);
      size_t c1 = s.find(':'), c2 = s.find(':', c1 + 1);
      if (c1 == std::string::npos || c2 == std::string::npos) {
        fprintf(stderr, "[p1] bad +dump=%s\n", p);
        abort();
      }
      Dump d;
      d.addr = strtoull(s.substr(0, c1).c_str(), NULL, 16);
      d.bytes = strtoull(s.substr(c1 + 1, c2 - c1 - 1).c_str(), NULL, 0);
      d.file = s.substr(c2 + 1);
      dumps.push_back(d);
    }
  }
  if (!tohost_addr) {
    fprintf(stderr, "[p1] +tohost=<hex> is required\n");
    abort();
  }
  configured = true;
}

void push_word64(uint64_t v) {
  in_q.push_back((uint32_t)v);
  in_q.push_back((uint32_t)(v >> 32));
}

void start(Req &r) {
  cur = r;
  active = true;
  in_q.push_back(r.is_read ? 0 : 1);
  push_word64(r.addr);
  push_word64((uint64_t)r.nwords - 1);
  if (!r.is_read)
    for (uint32_t w : r.wdata) in_q.push_back(w);
}

void read(uint64_t addr, uint32_t nwords, std::function<void(const std::vector<uint32_t> &)> cb) {
  Req r;
  r.is_read = true; r.addr = addr; r.nwords = nwords; r.done = cb;
  reqs.push_back(r);
}

void write64(uint64_t addr, uint64_t v) {
  Req r;
  r.is_read = false; r.addr = addr; r.nwords = 2;
  r.wdata = {(uint32_t)v, (uint32_t)(v >> 32)};
  reqs.push_back(r);
}

void write32(uint64_t addr, uint32_t v) {
  Req r;
  r.is_read = false; r.addr = addr; r.nwords = 1;
  r.wdata = {v};
  reqs.push_back(r);
}

// Boot: apply +poke writes, read one back (orders them before the wake-up),
// then raise hart-0 MSIP so the boot ROM's wfi loop mret()s to 0x80000000.
void boot() {
  booted = true;
  for (auto &pk : pokes) write64(pk.first, pk.second);
  if (!pokes.empty()) read(pokes.back().first, 2, nullptr);
  write32(msip_addr, 1);
  next_poll = p1_cycle + poll_interval;
}

void emit(const std::string &s) {
  console += s;
  fputs(s.c_str(), stdout);
  fflush(stdout);
}

void ack(uint64_t cmd) {
  write64(tohost_addr, 0);
  if (fromhost_addr) write64(fromhost_addr, (cmd & 0xffff000000000000ULL) | 1);
}

void start_dumps();

void read_string(uint64_t addr, std::string acc, uint64_t cmd) {
  // Read 64 B at a time until NUL (bounded to 4 KiB).
  read(addr, 16, [addr, acc, cmd](const std::vector<uint32_t> &w) {
    std::string s = acc;
    bool end = false;
    for (uint32_t x : w) {
      for (int b = 0; b < 4 && !end; b++) {
        char c = (char)((x >> (8 * b)) & 0xff);
        if (c == 0) end = true; else s.push_back(c);
      }
      if (end) break;
    }
    if (end || s.size() >= 4096) {
      emit(s);
      ack(cmd);
    } else {
      read_string(addr + 64, s, cmd);
    }
  });
}

void handle_tohost(uint64_t v) {
  n_cmds++;
  if (v & 1) {
    p1_exit_seen = true;
    p1_exit_code = (int)(v >> 1);
    start_dumps();
    return;
  }
  uint32_t dev = (uint32_t)(v >> 56), cmd = (uint32_t)((v >> 48) & 0xff);
  uint64_t payload = v & 0xffffffffffffULL;
  if (dev == 1 && cmd == 1) {
    emit(std::string(1, (char)(payload & 0xff)));
    ack(v);
  } else if (dev == 2 && cmd == 0) {
    read_string(payload, "", v);
  } else {
    char buf[96];
    snprintf(buf, sizeof buf, "[p1] unknown tohost command 0x%016lx\n", v);
    emit(buf);
    ack(v);
  }
  fast_polls = 64;
}

void schedule_next_poll() {
  uint64_t iv = fast_polls > 0 ? 32 : poll_interval;
  if (fast_polls > 0) fast_polls--;
  next_poll = p1_cycle + iv;
}

void check_progress() {
  read(progress_addr, 2, [](const std::vector<uint32_t> &w) {
    uint64_t v = (uint64_t)w[0] | ((uint64_t)w[1] << 32);
    if (!progress_valid || v != progress_value) progress_changed_at = p1_cycle;
    progress_valid = true;
    progress_value = v;
    if (stall_limit && p1_cycle - progress_changed_at > stall_limit) {
      fprintf(stderr, "[p1] HANG: progress word 0x%016lx unchanged for %lu cycles\n", v,
              p1_cycle - progress_changed_at);
      p1_hang = true;
      // Best-effort coherent dump of the records completed before the hang
      // (bounded by hang_dump_grace in host_step if the bus is wedged too).
      hang_at = p1_cycle;
      start_dumps();
      return;
    }
    schedule_next_poll();
  });
}

void poll() {
  n_polls++;
  read(tohost_addr, 2, [](const std::vector<uint32_t> &w) {
    uint64_t v = (uint64_t)w[0] | ((uint64_t)w[1] << 32);
    if (v) handle_tohost(v);
    else if (progress_addr) check_progress();
    else schedule_next_poll();
  });
}

void dump_chunk(size_t idx, uint64_t off, FILE *f) {
  if (idx >= dumps.size()) {
    p1_finished = true;
    return;
  }
  Dump &d = dumps[idx];
  if (d.bytes == 0 && off == 0) {
    // Self-describing buffer: u64 magic, u64 used_bytes (incl. 64 B header).
    read(d.addr, 4, [idx, f](const std::vector<uint32_t> &w) {
      uint64_t used = (uint64_t)w[2] | ((uint64_t)w[3] << 32);
      if (used < 64 || used > (64ULL << 20)) used = 64;
      dumps[idx].bytes = used;
      dump_chunk(idx, 0, f);
    });
    return;
  }
  if (off >= d.bytes) {
    fclose(f);
    if (idx + 1 < dumps.size()) {
      FILE *nf = fopen(dumps[idx + 1].file.c_str(), "wb");
      if (!nf) { fprintf(stderr, "[p1] cannot open %s\n", dumps[idx + 1].file.c_str()); abort(); }
      dump_chunk(idx + 1, 0, nf);
    } else {
      p1_finished = true;
    }
    return;
  }
  uint64_t n = d.bytes - off;
  if (n > 256) n = 256;
  uint32_t nw = (uint32_t)((n + 3) / 4);
  read(d.addr + off, nw, [idx, off, f, n](const std::vector<uint32_t> &w) {
    fwrite(w.data(), 1, n, f);
    dump_chunk(idx, off + n, f);
  });
}

void start_dumps() {
  dumping = true;
  if (dumps.empty()) { p1_finished = true; return; }
  FILE *f = fopen(dumps[0].file.c_str(), "wb");
  if (!f) { fprintf(stderr, "[p1] cannot open %s\n", dumps[0].file.c_str()); abort(); }
  dump_chunk(0, 0, f);
}

void host_step() {
  if (p1_hang && p1_cycle - hang_at > hang_dump_grace) {
    fprintf(stderr, "[p1] post-hang dump did not complete within %lu cycles\n", hang_dump_grace);
    p1_finished = true;
    return;
  }
  // Complete the active request.
  if (active) {
    if (cur.is_read) {
      if (out_q.size() >= cur.nwords) {
        std::vector<uint32_t> w(out_q.begin(), out_q.begin() + cur.nwords);
        out_q.erase(out_q.begin(), out_q.begin() + cur.nwords);
        active = false;
        if (cur.done) cur.done(w);
      }
    } else if (in_q.empty()) {
      active = false;
      if (cur.done) cur.done({});
    }
  }
  // Start the next queued request.
  if (!active && !reqs.empty()) {
    Req r = reqs.front();
    reqs.pop_front();
    start(r);
    return;
  }
  if (!booted) { boot(); return; }
  // Schedule a poll when idle.
  if (!active && reqs.empty() && !dumping && !timeout_mode && p1_cycle >= next_poll) poll();
}

}  // namespace

void p1_host_on_timeout() {
  timeout_mode = true;
  if (progress_addr && !active && reqs.empty()) {
    read(progress_addr, 2, [](const std::vector<uint32_t> &w) {
      progress_valid = true;
      progress_value = (uint64_t)w[0] | ((uint64_t)w[1] << 32);
      fprintf(stderr, "[p1] progress word @0x%lx = 0x%016lx\n", progress_addr, progress_value);
    });
  }
}

// Attribute an RTL assertion failure to the program's current progress word
// (read coherently right after the failing cycle; probes set it on entry).
void p1_host_note_assert(int count) {
  if (!progress_addr || !configured || count > 4) return;
  uint64_t at = p1_cycle;
  read(progress_addr, 2, [count, at](const std::vector<uint32_t> &w) {
    uint64_t v = (uint64_t)w[0] | ((uint64_t)w[1] << 32);
    fprintf(stderr, "[p1] RTL_ASSERT_PROGRESS count=%d cycle=%lu progress=0x%016lx\n", count, at, v);
  });
}

// The core is wedged (assertion storm): same best-effort dump as a watchdog HANG.
void p1_host_hang_dump() {
  if (p1_hang || dumping) return;
  p1_hang = true;
  hang_at = p1_cycle;
  start_dumps();
}

void p1_host_report(FILE *f) {
  fprintf(f, "[p1] host polls=%lu cmds=%lu exit_seen=%d exit_code=%d", n_polls, n_cmds,
          (int)p1_exit_seen, p1_exit_code);
  if (progress_addr)
    fprintf(f, " progress=%s0x%016lx", progress_valid ? "" : "(unread)", progress_value);
  fprintf(f, "\n");
}

// SimSerial.v registers our outputs, so the values driven during this cycle
// are the ones returned by the previous call. DPI output arguments must not be
// read (Verilator passes uninitialised temporaries), so keep our own copies.
static bool drv_in_valid = false, drv_out_ready = false;

extern "C" int serial_tick(unsigned char out_valid, unsigned char *out_ready, int out_bits,
                           unsigned char *in_valid, unsigned char in_ready, int *in_bits) {
  if (!configured) parse_args();
  bool out_fire = drv_out_ready && out_valid;
  bool in_fire = drv_in_valid && in_ready;
  if (in_fire && !in_q.empty()) in_q.pop_front();
  if (out_fire) out_q.push_back((uint32_t)out_bits);
  host_step();
  drv_in_valid = !in_q.empty();
  drv_out_ready = true;
  *in_valid = drv_in_valid;
  *in_bits = drv_in_valid ? (int)in_q.front() : 0;
  *out_ready = drv_out_ready;
  return 0;
}
