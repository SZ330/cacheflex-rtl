/* u50_receipt.h - RESULT_SCHEMA receipts for the host CLI (VERIFICATION_SPEC.md section 6, HOST-009). */
#ifndef U50_RECEIPT_H
#define U50_RECEIPT_H

#include "u50_internal.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct u50_receipt_in {
    const char *tool;          /* "u50-run" ... */
    const char *test_id;
    const char *selector;
    const char *runtime_mode;  /* none | bare_metal | linux_guest */
    int argc;
    char **argv;
    uint64_t start_ns, end_ns; /* CLOCK_REALTIME */
    double timeout_s;          /* < 0: null */
    int repetition_index;      /* < 0: null */
} u50_receipt_in_t;

/* Outcome classification -> status (never PASS for mock, missing evidence or a non-PASS oracle). */
typedef struct u50_outcome {
    int rc;                 /* U50_OK or U50_E_* */
    int launched;
    int is_test;            /* the tool ran a guest workload checked by an independent host oracle */
    const char *verdict;    /* oracle verdict: PASS | FAIL | NOT_RUN | NOT_APPLICABLE */
    const char *error;      /* human-readable reason for a failure / blocker */
} u50_outcome_t;

/* Skeleton with every registry key (null where unknown) plus common values. */
u50_json_t *u50_receipt_new(const u50_receipt_in_t *in);
/* Environment / profile / vector / board / host fields from an open device (d may be NULL). */
void u50_receipt_set_device(u50_json_t *r, u50_device_t *d, const char *selector);
/* Run results: counters, mailbox, console, DMA log, durations, Linux bundle hashes. */
void u50_receipt_set_run(u50_json_t *r, u50_device_t *d, const u50_run_info_t *ri);
void u50_receipt_set_spm_unused(u50_json_t *r); /* CF-ON -> CF-OFF: the caller declares a run without SPM use */
void u50_receipt_set_telemetry(u50_json_t *r, const u50_telemetry_t *t, int rc);
void u50_receipt_set_handoff(u50_json_t *r, const u50_handoff_t *h); /* host.handoff (LNX-T13) */
void u50_receipt_add_blocker(u50_json_t *r, const char *reason, const char *prereq, const char *evidence,
                             const char *next_action);
int u50_receipt_add_artifact(u50_json_t *r, const char *path, const char *kind, const char *description);
/* Paths the registry requires for a PASS in this receipt's environment / runtime mode that are
 * missing or null; returns the count and writes a comma-separated list into missing. */
size_t u50_receipt_missing_evidence(const u50_json_t *r, char *missing, size_t len);
/* Decide status, verdict, blockers and execution.exit_code; returns the CLI exit code
 * (0 PASS, 1 FAIL, 2 BLOCKED / NOT_RUN / UNSUPPORTED, 130 interrupted). */
int u50_receipt_finalize(u50_json_t *r, const u50_outcome_t *o);
/* Write <out_root>/<date>/<run_id>/<profile>/manifest.json; path receives the file name. */
int u50_receipt_write_out_root(const u50_json_t *r, const char *out_root, char *path, size_t len);
const char *u50_repo_root(void);

#ifdef __cplusplus
}
#endif

#endif /* U50_RECEIPT_H */
