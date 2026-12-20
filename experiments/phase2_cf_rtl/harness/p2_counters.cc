// Phase-2 CacheFlex harness: dump of the CacheFlex performance/activity counters.
//
// Every register named cnt_* in a CfUnit* or SpmEngine* module is public_flat_rd (p2_counters.vlt). At the end of
// the run they are read through VPI and written as JSON {"<full name>": <value>, ...} to +cf_counters=<file> (and
// summarized on stderr). A design without CacheFlex (BL) has no such register.
#include <vpi_user.h>
#include <string>
#include <map>
#include <cstring>
#include <cstdio>
#include <cstdlib>

static void p2_walk(vpiHandle mod, std::map<std::string, std::string> &out) {
  const char *def = vpi_get_str(vpiDefName, mod);
  const char *full = vpi_get_str(vpiFullName, mod);
  std::string d = def ? def : "", f = full ? full : "";
  bool cf = d.find("CfUnit") != std::string::npos || d.find("SpmEngine") != std::string::npos ||
            f.find("cfunit") != std::string::npos || f.find("engine") != std::string::npos;
  if (cf) {
    vpiHandle it = vpi_iterate(vpiReg, mod);
    if (it) {
      while (vpiHandle v = vpi_scan(it)) {
        const char *n = vpi_get_str(vpiName, v);
        if (!n || strncmp(n, "cnt_", 4) != 0) continue;
        s_vpi_value val;
        val.format = vpiHexStrVal;
        vpi_get_value(v, &val);
        const char *vf = vpi_get_str(vpiFullName, v);
        out[vf ? vf : n] = val.value.str ? val.value.str : "0";
      }
    }
  }
  vpiHandle ci = vpi_iterate(vpiModule, mod);
  if (ci) while (vpiHandle c = vpi_scan(ci)) p2_walk(c, out);
}

void p2_dump_counters(int argc, char **argv) {
  std::string path;
  for (int i = 1; i < argc; i++)
    if (strncmp(argv[i], "+cf_counters=", 13) == 0) path = argv[i] + 13;
  std::map<std::string, std::string> cnt;
  vpiHandle it = vpi_iterate(vpiModule, NULL);
  if (it) while (vpiHandle m = vpi_scan(it)) p2_walk(m, cnt);
  fprintf(stderr, "[p2] CacheFlex counters: %zu\n", cnt.size());
  FILE *f = path.empty() ? NULL : fopen(path.c_str(), "w");
  if (f) fprintf(f, "{");
  bool first = true;
  for (auto &kv : cnt) {
    unsigned long long v = strtoull(kv.second.c_str(), NULL, 16);
    fprintf(stderr, "[p2] counter %s = %llu\n", kv.first.c_str(), v);
    if (f) { fprintf(f, "%s\n  \"%s\": %llu", first ? "" : ",", kv.first.c_str(), v); first = false; }
  }
  if (f) { fprintf(f, "\n}\n"); fclose(f); }
}
