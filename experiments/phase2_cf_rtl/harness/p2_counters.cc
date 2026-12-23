// Phase-2 CacheFlex harness: dump of the CacheFlex performance/activity counters.
//
// Every register named cnt_* in a CfUnit* or SpmEngine* module is public_flat_rd (p2_counters.vlt), so Verilator
// registers it in the scope/variable map of its instance (VTestHarness__Syms). At the end of the run every
// public cnt_* variable of every scope is read from that map and written as JSON {"<scope>.<name>": <value>, ...}
// to +cf_counters=<file> (and summarized on stderr). A design without CacheFlex (BL) has no such register.
// (Verilator's VPI module iteration does not enumerate these flattened scopes, hence the scope-map API.)
#include "verilated.h"
#include "verilated_syms.h"
#include <string>
#include <map>
#include <cstring>
#include <cstdio>
#include <cstdint>

void p2_dump_counters(int argc, char **argv) {
  std::string path;
  for (int i = 1; i < argc; i++)
    if (strncmp(argv[i], "+cf_counters=", 13) == 0) path = argv[i] + 13;
  std::map<std::string, unsigned long long> cnt;
  const VerilatedScopeNameMap *scopes = Verilated::threadContextp()->scopeNameMap();
  if (scopes) {
    for (const auto &s : *scopes) {
      const VerilatedVarNameMap *vars = s.second->varsp();
      if (!vars) continue;
      for (const auto &v : *vars) {
        if (strncmp(v.first, "cnt_", 4) != 0) continue;
        const VerilatedVar &var = v.second;
        unsigned long long val = 0;
        switch (var.vltype()) {
          case VLVT_UINT8: val = *static_cast<const uint8_t *>(var.datap()); break;
          case VLVT_UINT16: val = *static_cast<const uint16_t *>(var.datap()); break;
          case VLVT_UINT32: val = *static_cast<const uint32_t *>(var.datap()); break;
          case VLVT_UINT64: val = *static_cast<const uint64_t *>(var.datap()); break;
          default: fprintf(stderr, "[p2] counter %s.%s: unsupported type\n", s.first, v.first); continue;
        }
        cnt[std::string(s.second->name()) + "." + v.first] = val;
      }
    }
  }
  fprintf(stderr, "[p2] CacheFlex counters: %zu\n", cnt.size());
  FILE *f = path.empty() ? NULL : fopen(path.c_str(), "w");
  if (f) fprintf(f, "{");
  bool first = true;
  for (auto &kv : cnt) {
    fprintf(stderr, "[p2] counter %s = %llu\n", kv.first.c_str(), kv.second);
    if (f) { fprintf(f, "%s\n  \"%s\": %llu", first ? "" : ",", kv.first.c_str(), kv.second); first = false; }
  }
  if (f) { fprintf(f, "\n}\n"); fclose(f); }
}
