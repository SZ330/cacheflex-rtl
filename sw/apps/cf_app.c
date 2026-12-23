/*
 * cf_app.c - see cf_app.h.
 */
#include "cf_app.h"
#include "cf_registry_gen.h"

#if CF_TARGET_RVV
uint64_t cf_app_param(const char *name, uint64_t dflt) {
  (void)name;
  return dflt;
}
void cf_app_dump(const char *name, const void *p, size_t bytes) {
  (void)name;
  (void)p;
  (void)bytes;
}
#else
#include <stdio.h>
#include <stdlib.h>
uint64_t cf_app_param(const char *name, uint64_t dflt) {
  const char *v = getenv(name);
  return v && *v ? (uint64_t)strtoull(v, (char **)0, 0) : dflt;
}
void cf_app_dump(const char *name, const void *p, size_t bytes) {
  const char *dir = getenv("CF_DUMP_DIR");
  char path[512];
  FILE *f;
  if (!dir || !*dir) return;
  snprintf(path, sizeof(path), "%s/%s.bin", dir, name);
  f = fopen(path, "wb");
  if (!f) return;
  fwrite(p, 1, bytes, f);
  fclose(f);
}
#endif

const char *cf_app_env(void) { return CF_ENV_NAME; }

unsigned cf_app_vlen_bits(void) { return (unsigned)cf_read_vlenb() * 8u; }

const char *cf_app_classification(int complete) {
  const cf_caps_t *c = cf_rt_caps();
  const char *dflt = "DIAGNOSTIC_BRINGUP"; /* unknown profile: never claim more than bring-up */
  int diag = 1;
  /* literal-only strcmp: folded at compile time (no libc in the guest) */
#define CF_APP_CLASS_ROW(code, id, cls)                                \
  if (c && c->hardware_profile_id == (code)) {                         \
    dflt = (cls);                                                      \
    diag = !__builtin_strcmp((cls), "DIAGNOSTIC_BRINGUP");             \
  }
  CF_PROFILE_CLASSIFICATIONS(CF_APP_CLASS_ROW)
#undef CF_APP_CLASS_ROW
  return complete || diag ? dflt : "PROJECT_EXTENSION"; /* CD-012: a sampled ROI is scoped extension credit */
}

void *cf_app_alloc(size_t bytes) {
  void *p = cf_heap_alloc(bytes ? bytes : 1u, 64u);
  if (!p) {
    cf_printf("CFRES {\"kind\":\"error\",\"what\":\"heap exhausted\",\"bytes\":%lu}\n", (unsigned long)bytes);
    cf_exit(3);
  }
  return p;
}

void cf_app_banner(const char *prog) {
  const cf_caps_t *c = cf_rt_caps();
  cf_printf("CFRES {\"kind\":\"banner\",\"prog\":\"%s\",\"variant\":\"%s\",\"env\":\"%s\",\"vlen\":%u,"
            "\"caps\":{\"ok\":%d,\"abi_version\":%u,\"spm_isa_version\":%u,\"hardware_profile_id\":%u,"
            "\"vlen_bits\":%u,\"max_l2_ways\":%u,\"active_spm_ways\":%u,\"spm_slot_bytes\":%u,\"flags\":%u}}\n",
            prog, CF_VARIANT_CF ? "CF" : "BL", cf_app_env(), cf_app_vlen_bits(), c != 0, c ? c->abi_version : 0u,
            c ? c->spm_isa_version : 0u, c ? c->hardware_profile_id : 0u, c ? c->vlen_bits : 0u,
            c ? c->max_l2_ways : 0u, c ? c->active_spm_ways : 0u, c ? c->spm_slot_bytes : 0u, c ? c->flags : 0u);
}
