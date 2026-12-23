/*
 * cf_app.c - see cf_app.h.
 */
#include "cf_app.h"
#include "cf_registry_gen.h"
#include "u50_result_fmt.h"

#ifndef CF_RUN_PARAMS
#define CF_RUN_PARAMS 0
#endif
#ifndef CF_RESULT_EXPORT
#define CF_RESULT_EXPORT 0
#endif

#if CF_TARGET_RVV
#if CF_RUN_PARAMS
/* The block was written before START into memory no cache of this run has touched, and the guest only reads it. */
uint64_t cf_app_param(const char *name, uint64_t dflt) {
  const u50_pb_block_t *b = (const u50_pb_block_t *)(uintptr_t)U50_PB_GPA;
  uint32_t i;
  if (b->magic != U50_PB_MAGIC || b->version != U50_PB_VERSION || b->count > U50_PB_MAX_PARAMS) return dflt;
  for (i = 0; i < b->count; i++)
    if (b->param[i].name[U50_PB_NAME_BYTES - 1u] == 0 && cf_strcmp(b->param[i].name, name) == 0) return b->param[i].value;
  return dflt;
}
#else
uint64_t cf_app_param(const char *name, uint64_t dflt) {
  (void)name;
  return dflt;
}
#endif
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

/* ---- raw result export ----------------------------------------------------------------------- */
#if CF_TARGET_RVV && !CF_RESULT_EXPORT
void cf_app_export_begin(void) {}
void cf_app_export(const char *name, uint32_t kind, uint32_t elem_bytes, const void *p, size_t rows, size_t row_bytes,
                   size_t stride_bytes, const uint64_t dims[6]) {
  (void)name, (void)kind, (void)elem_bytes, (void)p, (void)rows, (void)row_bytes, (void)stride_bytes, (void)dims;
}
void cf_app_export_end(void) {}
#else
static uint8_t *g_rb;       /* result buffer, 0 when this run exports nothing */
static size_t g_rb_bytes;   /* its size */
static size_t g_rb_used;
static u50_rb_header_t g_rb_hdr;

void cf_app_export_begin(void) {
  size_t i;
#if CF_TARGET_RVV
  uint64_t gpa = cf_app_param(U50_PB_RESULT_ADDR, U50_RB_DEFAULT_GPA);
  g_rb_bytes = (size_t)cf_app_param(U50_PB_RESULT_SIZE, U50_RB_DEFAULT_BYTES);
  /* only the staging region may hold results: anything else is this program's or the monitor's memory */
  if (gpa % U50_RB_PAGE_BYTES || gpa < CF_MM_HOST_SHARED_BASE || g_rb_bytes < U50_RB_PAGE_BYTES ||
      g_rb_bytes > U50_PB_GPA - CF_MM_HOST_SHARED_BASE || gpa - CF_MM_HOST_SHARED_BASE > U50_PB_GPA - CF_MM_HOST_SHARED_BASE - g_rb_bytes) {
    cf_printf("CFRES {\"kind\":\"error\",\"what\":\"result buffer outside HOST_SHARED\",\"gpa\":\"0x%lx\",\"bytes\":%lu}\n",
              (unsigned long)gpa, (unsigned long)g_rb_bytes);
    cf_exit(4);
  }
  g_rb = (uint8_t *)(uintptr_t)gpa;
#else
  if (!getenv("CF_RESULT_FILE")) return;
  g_rb_bytes = (size_t)cf_app_param(U50_PB_RESULT_SIZE, U50_RB_DEFAULT_BYTES);
  g_rb = (uint8_t *)malloc(g_rb_bytes);
  if (!g_rb) return;
#endif
  for (i = 0; i < U50_RB_PAGE_BYTES; i++) g_rb[i] = 0;
  __builtin_memset(&g_rb_hdr, 0, sizeof(g_rb_hdr));
  g_rb_hdr.magic = U50_RB_MAGIC;
  g_rb_hdr.version = U50_RB_VERSION;
  g_rb_hdr.state = U50_RB_STATE_OPEN;
  g_rb_hdr.vlen_bits = cf_app_vlen_bits();
  g_rb_hdr.variant = CF_VARIANT_CF ? 1u : 0u;
  g_rb_hdr.seed = CF_SEED;
  g_rb_used = U50_RB_PAGE_BYTES;
  __builtin_memcpy(g_rb, &g_rb_hdr, sizeof(g_rb_hdr));
}

void cf_app_export(const char *name, uint32_t kind, uint32_t elem_bytes, const void *p, size_t rows, size_t row_bytes,
                   size_t stride_bytes, const uint64_t dims[6]) {
  u50_rb_section_t s;
  size_t r, i, bytes = rows * row_bytes, n = cf_strlen(name);
  if (!g_rb) return;
  if (g_rb_hdr.sections >= U50_RB_MAX_SECTIONS || n >= U50_RB_NAME_BYTES || bytes > g_rb_bytes - g_rb_used) {
    g_rb_hdr.dropped++;
    cf_printf("CFRES {\"kind\":\"export\",\"name\":\"%s\",\"bytes\":%lu,\"dropped\":1}\n", name, (unsigned long)bytes);
    return;
  }
  __builtin_memset(&s, 0, sizeof(s));
  __builtin_memcpy(s.name, name, n);
  s.kind = kind;
  s.elem_bytes = elem_bytes;
  s.offset = g_rb_used;
  s.bytes = bytes;
  for (i = 0; i < U50_RB_DIMS; i++) s.dims[i] = dims[i];
  for (r = 0; r < rows; r++) __builtin_memcpy(g_rb + g_rb_used + r * row_bytes, (const uint8_t *)p + r * stride_bytes, row_bytes);
  __builtin_memcpy(g_rb + sizeof(g_rb_hdr) + g_rb_hdr.sections * sizeof(s), &s, sizeof(s));
  g_rb_hdr.sections++;
  g_rb_used = CF_MIN(CF_ALIGN_UP(g_rb_used + bytes, U50_RB_ALIGN), g_rb_bytes);
}

void cf_app_export_end(void) {
  if (!g_rb) return;
  g_rb_hdr.total_bytes = g_rb_used;
  __builtin_memcpy(g_rb, &g_rb_hdr, sizeof(g_rb_hdr));
  __asm__ volatile("" ::: "memory");
#if CF_TARGET_RVV
  __asm__ volatile("fence rw, rw" ::: "memory");
#endif
  g_rb_hdr.state = U50_RB_STATE_COMPLETE; /* last: a run that stops early never looks complete */
  __builtin_memcpy(g_rb, &g_rb_hdr, sizeof(g_rb_hdr));
  cf_printf("CFRES {\"kind\":\"export\",\"sections\":%u,\"dropped_sections\":%u,\"total_bytes\":%lu}\n", g_rb_hdr.sections,
            g_rb_hdr.dropped, (unsigned long)g_rb_hdr.total_bytes);
#if !CF_TARGET_RVV
  {
    FILE *f = fopen(getenv("CF_RESULT_FILE"), "wb");
    if (f) {
      fwrite(g_rb, 1, g_rb_used, f);
      fclose(f);
    }
    free(g_rb);
  }
#endif
  g_rb = (uint8_t *)0;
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
