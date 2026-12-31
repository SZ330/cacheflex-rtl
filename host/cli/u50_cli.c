/*
 * u50_cli.c - non-interactive JSON CLI (HOST-001..004, HOST-009..011): u50-info, u50-load, u50-run,
 * u50-dump, u50-reset, u50-bench, u50-oracle.  One multi-call binary; the tool is chosen by argv[0] (or
 * "u50 <tool> ...").  Every invocation prints one RESULT_SCHEMA receipt (u50-bench / --repeat: a JSON
 * array of receipts; u50-oracle: its report) on stdout and exits 0 PASS, 1 FAIL, 2 BLOCKED / NOT_RUN /
 * UNSUPPORTED, 130 interrupted, 64 usage error.
 */
#include <errno.h>
#include <getopt.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "u50_mock_guest.h"
#include "u50_oracle.h"
#include "u50_receipt.h"
#include "u50_result_fmt.h"

#define EXIT_USAGE 64

typedef struct cli {
    const char *tool, *device, *receipt_path, *out_root, *test_id, *log_path, *program;
    const char *elf, *manifest, *image, *input, *expect_sha, *expect_file, *output, *console_out, *oracle_json;
    const char *dump_out, *reset_mode, *widths, *variants, *oracle;
    uint64_t image_gpa, entry, input_gpa, result_gpa, result_size, output_size, timeout_ms, stall_ms;
    uint64_t dump_gpa, dump_size, bench_size;
    int has_image_gpa, has_input_gpa, has_result, has_stall_ms, quiet, require_telemetry, halt_after_pid1, debug_no_watchdog, no_spm;
    int repeat, reps, dump_mailbox, dump_registers, dump_console, linux_hint;
    uint32_t oracle_vlen, handoff;
    u50_pb_param_t param[U50_PB_MAX_PARAMS];
    unsigned nparam;
    int argc;
    char **argv;
    FILE *log;
    int log_errno;
    u50_device_t *dev;
} cli_t;

static void on_signal(int sig) {
    (void)sig;
    u50_request_cancel();
}

static void usage(const char *tool) {
    fprintf(stderr,
            "usage: %s --device <mock[:k=v,...]|xrt[:index|BDF]> [options]\n"
            "  common: --receipt FILE --out-root DIR --test-id ID --log FILE|- --quiet --program XCLBIN|BIT\n"
            "          --require-telemetry\n"
            "  u50-load / u50-run: --elf ELF --manifest JSON | --linux-manifest JSON [--elf ELF]\n"
            "                      | --image RAW --image-gpa HEX [--entry HEX]\n"
            "  u50-run: --input FILE --input-gpa HEX --result-gpa HEX --result-size N --expect-sha256 HEX\n"
            "           --expect-file FILE --output FILE --output-size N --timeout-ms N\n"
            "           --heartbeat-stall-ms N       HEARTBEAT-stall abort window ms (alias --stall-ms, env " U50_ENV_HEARTBEAT_STALL_MS ", default 120000, 0=off)\n"
            "           --console-out FILE --halt-after-pid1 --repeat N --debug-no-watchdog\n"
            "           --oracle SECTION[,...]       recompute the raw CFRB result image and require these sections\n"
            "           --param NAME=VALUE           run parameter of the guest program (repeatable)\n"
            "           --handoff N                  LNX-T13: N rounds of data exchange with the running guest in HOST_SHARED\n"
            "           --no-spm                     the program uses no SPM: receipt variant CF-OFF on a CacheFlex card\n"
            "           --oracle-json FILE\n"
            "  u50-dump: --gpa HEX --size N [--out FILE] | --mailbox | --registers | --console\n"
            "  u50-reset: --mode halt|soft|clear|full\n"
            "  u50-bench: --widths 128,256,... --variants bl,cf --reps N --size BYTES --timeout-ms N\n"
            "  u50-oracle: --image FILE --oracle SECTION[,...] [--vlen BITS] [--variants bl|cf]\n",
            tool);
}

static int parse_num(const char *s, uint64_t *v, const char *what) {
    if (u50_parse_u64(s, v) != U50_OK) {
        fprintf(stderr, "invalid %s '%s'\n", what, s);
        return -1;
    }
    return 0;
}

static int resolve_stall_ms(cli_t *c) {
    if (c->has_stall_ms) return 0;
    const char *env = getenv(U50_ENV_HEARTBEAT_STALL_MS);
    if (env && *env) return parse_num(env, &c->stall_ms, U50_ENV_HEARTBEAT_STALL_MS);
    c->stall_ms = U50_DEFAULT_HEARTBEAT_STALL_MS;
    return 0;
}

/* --param NAME=VALUE; two names are left for the result buffer the tool itself describes to the guest */
static int add_param(cli_t *c, const char *arg) {
    const char *eq = strchr(arg, '=');
    const size_t n = eq ? (size_t)(eq - arg) : 0;
    uint64_t v;
    if (!n || n >= U50_PB_NAME_BYTES || c->nparam >= U50_PB_MAX_PARAMS - 2 || parse_num(eq + 1, &v, "--param value")) {
        fprintf(stderr, "invalid --param '%s' (NAME=VALUE, at most %u, names up to %u characters)\n", arg,
                U50_PB_MAX_PARAMS - 2, U50_PB_NAME_BYTES - 1);
        return -1;
    }
    memset(&c->param[c->nparam], 0, sizeof(c->param[0]));
    memcpy(c->param[c->nparam].name, arg, n);
    for (unsigned i = 0; i < c->nparam; i++)
        if (!strcmp(c->param[i].name, c->param[c->nparam].name)) {
            fprintf(stderr, "--param %s given twice\n", c->param[i].name);
            return -1;
        }
    if (!strcmp(c->param[c->nparam].name, U50_PB_RESULT_ADDR) || !strcmp(c->param[c->nparam].name, U50_PB_RESULT_SIZE)) {
        fprintf(stderr, "set the result buffer with --result-gpa / --result-size\n");
        return -1;
    }
    c->param[c->nparam++].value = v;
    return 0;
}

/* ---------------- receipt plumbing ---------------- */
static u50_json_t *new_receipt(cli_t *c, const char *default_test, const char *mode, const char *selector, int rep) {
    u50_receipt_in_t in = {c->tool, c->test_id ? c->test_id : default_test, selector, mode, c->argc, c->argv,
                           u50_wall_ns(), 0, c->timeout_ms ? (double)c->timeout_ms / 1000.0 : -1, rep};
    return u50_receipt_new(&in);
}

static void artifact_dir(cli_t *c, const u50_json_t *r, char *out, size_t len) {
    const char *ts = u50_jgetstr(r, "timestamp_utc"), *rid = u50_jgetstr(r, "run_id"), *prof = u50_jgetstr(r, "build_profile");
    out[0] = 0;
    if (!c->out_root) return;
    snprintf(out, len, "%s/%.10s/%s/%s", c->out_root, ts ? ts : "x", rid ? rid : "run", prof ? prof : "none");
    char tmp[4096];
    u50_strlcpy(tmp, out, sizeof(tmp));
    for (char *p = tmp + 1; *p; p++)
        if (*p == '/') {
            *p = 0;
            mkdir(tmp, 0777);
            *p = '/';
        }
    mkdir(tmp, 0777);
}

static int cli_check_log(cli_t *c, u50_device_t *d) {
    if (d) {
        int e = u50_log_error(d);
        if (e && !c->log_errno) c->log_errno = e;
    }
    if (c->log) {
        errno = 0;
        if (fflush(c->log) != 0 && !c->log_errno)
            c->log_errno = errno ? errno : EIO;
        if (ferror(c->log) && !c->log_errno)
            c->log_errno = EIO;
    }
    return c->log_errno;
}

static int write_text_file(const char *path, const char *s) {
    FILE *f = fopen(path, "wb");
    if (!f) {
        fprintf(stderr, "u50: cannot open %s: %s\n", path, strerror(errno));
        return -1;
    }
    int err = 0;
    errno = 0;
    if (fputs(s, f) == EOF || fputc('\n', f) == EOF)
        err = errno ? errno : EIO;
    errno = 0;
    if (fflush(f) != 0 && !err)
        err = errno ? errno : EIO;
    if (ferror(f) && !err)
        err = EIO;
    errno = 0;
    if (fclose(f) != 0 && !err)
        err = errno ? errno : EIO;
    if (err) {
        fprintf(stderr, "u50: write failed for %s: %s\n", path, strerror(err));
        return -1;
    }
    return 0;
}

static int emit(cli_t *c, u50_json_t *r, const u50_outcome_t *o, u50_json_t *collect) {
    u50_outcome_t out = *o;
    char log_err[256];
    int log_e = cli_check_log(c, c->dev);
    if (log_e && out.rc == U50_OK) {
        out.rc = U50_E_IO;
        snprintf(log_err, sizeof(log_err), "log file write failed: %s", strerror(log_e));
        out.error = log_err;
        if (out.verdict && strcmp(out.verdict, "PASS") == 0)
            out.verdict = "FAIL";
    }
    int code = u50_receipt_finalize(r, &out);
    char path[4096];
    if (c->out_root) {
        if (u50_receipt_write_out_root(r, c->out_root, path, sizeof(path)) == U50_OK) {
            u50_jsetpath(r, "host.receipt_path", u50_jstr(path));
        } else {
            fprintf(stderr, "u50: failed to write receipt under %s: %s\n",
                    c->out_root, strerror(errno ? errno : EIO));
            if (code == 0) code = 1;
        }
    }
    if (collect) {
        u50_jpush(collect, r);
        return code;
    }
    char *s = u50_json_dump(r, 2);
    if (c->receipt_path && write_text_file(c->receipt_path, s) != 0) {
        if (code == 0) code = 1;
    }
    if (!c->quiet) printf("%s\n", s);
    free(s);
    u50_json_free(r);
    return code;
}

static int emit_list(cli_t *c, u50_json_t *list, int code) {
    int log_e = cli_check_log(c, c->dev);
    if (log_e) {
        if (c->log != stderr)
            fprintf(stderr, "u50: log file write failed: %s\n", strerror(log_e));
        if (code == 0) code = 1;
    }
    char *s = u50_json_dump(list, 2);
    if (c->receipt_path && write_text_file(c->receipt_path, s) != 0) {
        if (code == 0) code = 1;
    }
    if (!c->quiet) printf("%s\n", s);
    free(s);
    u50_json_free(list);
    return code;
}

static int open_device(cli_t *c, const char *selector, u50_device_t **d, char *err, size_t len) {
    c->dev = NULL;
    int rc = u50_open_ex(selector, d, err, len);
    if (rc) return rc;
    c->dev = *d;
    if (c->log) u50_set_log_file(*d, c->log);
    if (c->program && (rc = u50_program(*d, c->program))) {
        u50_strlcpy(err, u50_last_error(*d), len);
        return rc;
    }
    return U50_OK;
}

static int load_guest(cli_t *c, u50_device_t *d) {
    if (c->manifest) return u50_load_guest(d, c->elf, c->manifest);
    if (c->image) {
        uint8_t *data;
        size_t len;
        int rc = u50_read_file(c->image, &data, &len);
        if (rc) return rc;
        rc = u50_load_raw(d, c->image_gpa, data, len, c->entry ? c->entry : c->image_gpa);
        free(data);
        return rc;
    }
    return U50_E_NO_GUEST;
}

static const char *mode_of(const cli_t *c, u50_device_t *d) {
    const u50_guest_info_t *g = d ? u50_guest(d) : NULL;
    if (g && g->loaded) return g->boot_mode != (int)CF_BOOT_MODE_BARE_METAL ? "linux_guest" : "bare_metal";
    return c->linux_hint ? "linux_guest" : "bare_metal";
}

/* ---------------- u50-info ---------------- */
static int cmd_info(cli_t *c) {
    u50_device_t *d = NULL;
    char err[256];
    u50_json_t *r = new_receipt(c, "HOST-T01", "none", c->device, -1);
    int rc = open_device(c, c->device, &d, err, sizeof(err));
    if (!rc) {
        cf_device_caps_t caps;
        u50_telemetry_t t;
        rc = u50_read_caps(d, &caps);
        if (!rc && caps.programmed) rc = u50_wait_hbm_ready(d, 2000);
        if (rc) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        int trc = u50_check_telemetry(d, &t);
        u50_receipt_set_telemetry(r, &t, trc);
        if (!rc && caps.programmed) {
            cf_counter_snapshot_t s;
            if (u50_get_counters(d, &s) == U50_OK) {
                u50_jsetpath(r, "host.counters.cycle", u50_jint((int64_t)s.cycle));
                u50_jsetpath(r, "host.counters.spm_reads", u50_jint((int64_t)s.spm_reads));
                u50_jsetpath(r, "host.counters.spm_writes", u50_jint((int64_t)s.spm_writes));
                u50_jsetpath(r, "host.counters.hbm_bytes", u50_jint((int64_t)s.hbm_bytes));
                u50_jsetpath(r, "host.counters.heartbeat", u50_jint(s.heartbeat));
                u50_jsetpath(r, "host.counters.consistent", u50_jbool(s.consistent));
            }
        }
        u50_receipt_set_device(r, d, c->device);
    }
    u50_outcome_t o = {rc, 0, 0, "NOT_RUN", rc ? err : NULL};
    int code = emit(c, r, &o, NULL);
    if (d) { cli_check_log(c, d); u50_close(d); c->dev = NULL; }
    return code;
}

/* ---------------- u50-load ---------------- */
static int cmd_load(cli_t *c) {
    u50_device_t *d = NULL;
    char err[256] = {0};
    u50_json_t *r = new_receipt(c, "HOST-T03", "none", c->device, -1);
    int rc = open_device(c, c->device, &d, err, sizeof(err));
    if (!rc) {
        u50_telemetry_t t;
        rc = load_guest(c, d);
        if (rc) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        int trc = u50_check_telemetry(d, &t);
        u50_receipt_set_telemetry(r, &t, trc);
        u50_jsetpath(r, "host.runtime_mode_requested", u50_jstr(mode_of(c, d)));
        u50_jset(r, "runtime_mode", u50_jstr("none"));
        u50_receipt_set_device(r, d, c->device);
    }
    u50_outcome_t o = {rc, 0, 0, "NOT_RUN", rc ? err : NULL};
    int code = emit(c, r, &o, NULL);
    if (d) { cli_check_log(c, d); u50_close(d); c->dev = NULL; }
    return code;
}

/* ---------------- u50-run ---------------- */
/* copy correctness / workload of an oracle report into the receipt; the verdict and hashes stay the tool's own */
static void merge_report(const u50_json_t *j, u50_json_t *r) {
    static const char *const objs[] = {"correctness", "workload"};
    char err[160];
    for (size_t k = 0; k < 2; k++) {
        u50_json_t *src = u50_jget(j, objs[k]), *dst = u50_jget(r, objs[k]);
        for (size_t i = 0; src && dst && src->type == U50_J_OBJ && i < src->n; i++) {
            const char *key = src->keys[i];
            if (!strcmp(key, "verdict") || !strcmp(key, "binary_sha256") || !strcmp(key, "output_sha256")) continue;
            char *s = u50_json_dump(src->items[i], 0);
            u50_json_t *copy = u50_json_parse(s, strlen(s), err, sizeof(err));
            free(s);
            u50_jset(dst, key, copy);
        }
    }
}

/* Describe the run to a bare-metal program: the configured result buffer and the --param values, in the CFPB
 * page (RUN_PARAMS, u50_result_fmt.h).  Written before every START, so a block of an earlier run
 * never applies.  Raw images and Linux bundles have no reader for it and get none. */
static int write_run_params(cli_t *c, u50_device_t *d, uint64_t result_gpa, uint64_t result_size, uint64_t inlen,
                            char *err, size_t errlen) {
    static uint8_t page[U50_PB_BYTES];
    const u50_guest_info_t *g = u50_guest(d);
    if (!g || !g->manifest_validated || g->boot_mode != (int)CF_BOOT_MODE_BARE_METAL) {
        if (!c->nparam && !c->oracle) return U50_OK;
        snprintf(err, errlen, "--param / --oracle need a bare-metal guest loaded with --manifest");
        return U50_E_INVAL;
    }
    if ((inlen && c->input_gpa < U50_PB_GPA + U50_PB_BYTES && U50_PB_GPA < c->input_gpa + inlen) ||
        (result_gpa < U50_PB_GPA + U50_PB_BYTES && U50_PB_GPA < result_gpa + result_size)) {
        snprintf(err, errlen, "the input or result buffer covers the reserved run-parameter page at 0x%llx",
                 (unsigned long long)U50_PB_GPA);
        return U50_E_OVERLAP;
    }
    u50_pb_block_t b;
    memset(&b, 0, sizeof(b));
    b.magic = U50_PB_MAGIC, b.version = U50_PB_VERSION, b.count = c->nparam + 2;
    memcpy(b.param, c->param, c->nparam * sizeof(b.param[0]));
    u50_strlcpy(b.param[c->nparam].name, U50_PB_RESULT_ADDR, U50_PB_NAME_BYTES);
    b.param[c->nparam].value = result_gpa;
    u50_strlcpy(b.param[c->nparam + 1].name, U50_PB_RESULT_SIZE, U50_PB_NAME_BYTES);
    b.param[c->nparam + 1].value = result_size;
    memset(page, 0, sizeof(page));
    memcpy(page, &b, sizeof(b));
    int rc = u50_upload(d, U50_PB_GPA, page, sizeof(page));
    if (!rc && c->oracle) { /* no header of an earlier run may be read as the result of this one */
        memset(page, 0, sizeof(page));
        rc = u50_upload(d, result_gpa, page, sizeof(page));
    }
    if (rc) u50_strlcpy(err, u50_last_error(d), errlen);
    return rc;
}

/* Download the CFRB image of the finished run and recompute every section (HOST-ORACLE-01). */
static int run_oracle(cli_t *c, u50_device_t *d, u50_json_t *r, int rep, const char **verdict) {
    const u50_run_info_t *ri = u50_last_run(d);
    const u50_guest_info_t *g = u50_guest(d);
    const u50_profile_t *p = u50_profile_by_id(g->hardware_profile_id);
    uint8_t *img = (uint8_t *)malloc(U50_RB_PAGE_BYTES);
    if (!img) return U50_E_NOMEM;
    int rc = u50_download(d, img, ri->result_gpa, U50_RB_PAGE_BYTES);
    u50_rb_header_t h;
    if (!rc) memcpy(&h, img, sizeof(h));
    size_t n = U50_RB_PAGE_BYTES;
    if (!rc && h.magic == U50_RB_MAGIC && h.total_bytes > n && h.total_bytes <= ri->result_size) {
        n = (size_t)h.total_bytes;
        uint8_t *more = (uint8_t *)realloc(img, n);
        if (!more) rc = U50_E_NOMEM;
        else img = more, rc = u50_download(d, img, ri->result_gpa, n);
    }
    if (!rc) {
        u50_oracle_in_t in = {img, n, g->vlen_bits, p ? p->cf : -1, c->oracle};
        u50_json_t *rep_j;
        char sha[65], err[160];
        const int pass = u50_oracle_check(&in, &rep_j);
        merge_report(rep_j, r);
        u50_sha256_hex(img, n, sha);
        u50_jsetpath(r, "workload.output_sha256", u50_jstr(sha));
        char *s = u50_json_dump(rep_j, 0);
        u50_jsetpath(r, "host.oracle", u50_json_parse(s, strlen(s), err, sizeof(err)));
        free(s);
        u50_json_free(rep_j);
        *verdict = pass ? "PASS" : "FAIL";
        if (c->output) {
            char path[4400];
            if (c->repeat > 1) snprintf(path, sizeof(path), "%s.%d", c->output, rep);
            else u50_strlcpy(path, c->output, sizeof(path));
            if (u50_write_file(path, img, n) == U50_OK)
                u50_receipt_add_artifact(r, path, "result", "downloaded CFRB result image");
        }
    }
    free(img);
    return rc;
}

static int merge_oracle(cli_t *c, u50_json_t *r, const char **verdict) {
    char err[160];
    u50_json_t *j = u50_json_parse_file(c->oracle_json, err, sizeof(err));
    if (!j) return U50_E_INVAL;
    merge_report(j, r);
    const char *ov = u50_jgetstr(u50_jget(j, "correctness"), "verdict");
    if (!ov || strcmp(ov, "PASS") != 0) *verdict = ov && !strcmp(ov, "FAIL") ? "FAIL" : "NOT_RUN";
    u50_jsetpath(r, "host.external_oracle", u50_jstr(c->oracle_json));
    u50_json_free(j);
    return U50_OK;
}

static int run_once(cli_t *c, u50_device_t *d, int rep, u50_json_t *collect, const uint8_t *in, size_t inlen,
                    const char *in_sha, int open_rc, const char *open_err) {
    char err[256] = {0}, dir[4096], console[4200] = {0};
    const char *verdict = "NOT_RUN";
    const char *mode = mode_of(c, d);
    u50_json_t *r = new_receipt(c, !strcmp(mode, "linux_guest") ? "HOST-LNX-01" : "HOST-T04", mode, c->device,
                                c->repeat > 1 ? rep : -1);
    int rc = open_rc, launched = 0;
    if (open_err) u50_strlcpy(err, open_err, sizeof(err));
    if (d) u50_receipt_set_device(r, d, c->device);
    if (c->no_spm) u50_receipt_set_spm_unused(r);
    if (!rc) {
        artifact_dir(c, r, dir, sizeof(dir));
        if (c->console_out) u50_strlcpy(console, c->console_out, sizeof(console));
        else if (dir[0]) snprintf(console, sizeof(console), "%s/console.log", dir);
        uint64_t rgpa = c->has_result ? c->result_gpa : CF_MM_HOST_SHARED_BASE;
        uint64_t rsize = c->has_result ? c->result_size : CF_MM_HOST_SHARED_SIZE;
        if (c->has_result || c->oracle) rc = u50_set_result_buffer(d, rgpa, rsize);
        if (rc) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        else rc = write_run_params(c, d, rgpa, rsize, in ? inlen : 0, err, sizeof(err));
        const int described = !rc;
        if (!rc && in) rc = u50_upload(d, c->input_gpa, in, inlen);
        if (!rc) {
            u50_run_opts_t o;
            u50_run_opts_init(&o);
            o.entry = c->entry;
            if (c->timeout_ms) o.timeout_ms = c->timeout_ms;
            o.stall_ms = c->stall_ms;
            o.debug_no_watchdog = c->debug_no_watchdog;
            o.input_gpa = c->input_gpa;
            o.input_size = in ? inlen : 0;
            o.require_telemetry = c->require_telemetry;
            o.halt_after_pid1 = c->halt_after_pid1;
            o.console_path = console[0] ? console : NULL;
            u50_handoff_t ho;
            if (c->handoff && (rc = u50_handoff_init(&ho, c->handoff, 0))) return EXIT_USAGE;
            o.handoff = c->handoff ? &ho : NULL;
            rc = u50_run_ex(d, &o);
            const u50_run_info_t *ri = u50_last_run(d);
            launched = ri->launched;
            u50_receipt_set_run(r, d, ri);
            if (o.handoff) { /* a failed exchange fails the run; a good one says nothing about the rest of the guest */
                u50_receipt_set_handoff(r, &ho);
                if (!u50_handoff_ok(&ho)) verdict = "FAIL";
                u50_handoff_free(&ho);
            }
            if (o.require_telemetry) {
                u50_telemetry_t t;
                int trc = u50_check_telemetry(d, &t);
                u50_receipt_set_telemetry(r, &t, trc);
            }
            if (console[0] && launched)
                u50_receipt_add_artifact(r, console, "boot_log", "guest console captured from the HBM log ring");
        }
        if (rc && described) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        if (in_sha) u50_jsetpath(r, "workload.input_sha256", u50_jstr(in_sha));
        /* Independent host oracle on the downloaded result (RESULT_CHECKSUM is diagnostic only). */
        if (!rc && c->oracle && (rc = run_oracle(c, d, r, rep, &verdict))) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        if (!rc && !c->oracle && (c->expect_sha || c->expect_file || c->output)) {
            uint8_t *exp = NULL;
            size_t elen = 0;
            char want[65] = {0}, got[65];
            if (c->expect_file && u50_read_file(c->expect_file, &exp, &elen) == U50_OK) u50_sha256_hex(exp, elen, want);
            else if (c->expect_sha) u50_strlcpy(want, c->expect_sha, sizeof(want));
            uint64_t n = exp ? elen : c->output_size ? c->output_size : in ? inlen : u50_last_run(d)->result_size;
            uint8_t *out = (uint8_t *)malloc(n ? (size_t)n : 1);
            int drc = out ? u50_download(d, out, u50_last_run(d)->result_gpa, (size_t)n) : U50_E_NOMEM;
            if (!drc) {
                u50_sha256_hex(out, (size_t)n, got);
                u50_jsetpath(r, "workload.output_sha256", u50_jstr(got));
                u50_jsetpath(r, "correctness.checksums.output_sha256", u50_jstr(got));
                u50_jsetpath(r, "correctness.checksums.output_bytes", u50_jint((int64_t)n));
                if (want[0]) {
                    u50_jsetpath(r, "correctness.oracle", u50_jstr("host SHA-256 comparison of the downloaded result"));
                    u50_jsetpath(r, "correctness.checksums.expected_sha256", u50_jstr(want));
                    verdict = strcmp(want, got) == 0 ? "PASS" : "FAIL";
                }
                if (c->output) {
                    char opath[4400];
                    if (c->repeat > 1) snprintf(opath, sizeof(opath), "%s.%d", c->output, rep);
                    else u50_strlcpy(opath, c->output, sizeof(opath));
                    if (u50_write_file(opath, out, (size_t)n) == U50_OK)
                        u50_receipt_add_artifact(r, opath, "result", "downloaded guest result buffer");
                }
            } else {
                rc = drc;
                u50_strlcpy(err, u50_last_error(d), sizeof(err));
            }
            free(out);
            free(exp);
        }
        if (!rc && c->oracle_json && merge_oracle(c, r, &verdict) != U50_OK) {
            rc = U50_E_INVAL;
            u50_strlcpy(err, "cannot parse --oracle-json", sizeof(err));
        }
        u50_receipt_set_device(r, d, c->device); /* refresh DMA log / transfer time, oracle download included */
        if (c->no_spm) u50_receipt_set_spm_unused(r);
    }
    u50_outcome_t o = {rc, launched, 1, verdict, rc ? err : NULL};
    return emit(c, r, &o, collect);
}

static int cmd_run(cli_t *c) {
    u50_device_t *d = NULL;
    char err[256] = {0}, in_sha[65];
    uint8_t *in = NULL;
    size_t inlen = 0;
    int rc = U50_OK;
    if (c->input) {
        if (!c->has_input_gpa) {
            fprintf(stderr, "--input needs --input-gpa\n");
            return EXIT_USAGE;
        }
        if (u50_read_file(c->input, &in, &inlen) != U50_OK) {
            fprintf(stderr, "cannot read %s\n", c->input);
            return EXIT_USAGE;
        }
        u50_sha256_hex(in, inlen, in_sha);
    }
    rc = open_device(c, c->device, &d, err, sizeof(err));
    if (!rc) {
        rc = load_guest(c, d);
        if (rc) u50_strlcpy(err, u50_last_error(d), sizeof(err));
    }
    int n = c->repeat > 1 ? c->repeat : 1, worst = 0;
    u50_json_t *list = c->repeat > 1 ? u50_jarr() : NULL;
    for (int i = 0; i < n; i++) {
        int code = run_once(c, d, i, list, in, inlen, c->input ? in_sha : NULL, rc, rc ? err : NULL);
        if (code > worst) worst = code;
        if (rc || u50_cancel_requested()) break;
        if (i + 1 < n) { /* repeated launch: reset between launches (HOST-T07) */
            int rrc = u50_reset(d, U50_RESET_SOFT);
            if (rrc) {
                rc = rrc;
                u50_strlcpy(err, u50_last_error(d), sizeof(err));
            }
        }
    }
    free(in);
    if (d) { cli_check_log(c, d); u50_close(d); c->dev = NULL; }
    return list ? emit_list(c, list, worst) : worst;
}

/* ---------------- u50-dump ---------------- */
static int cmd_dump(cli_t *c) {
    u50_device_t *d = NULL;
    char err[256] = {0};
    u50_json_t *r = new_receipt(c, "HOST-T03", "none", c->device, -1);
    int rc = open_device(c, c->device, &d, err, sizeof(err));
    if (!rc) {
        u50_json_t *dump = u50_jobj();
        if (c->dump_registers) {
            u50_json_t *regs = u50_jobj();
#define U50_DUMP_REG(name, off, access)                                \
            {                                                          \
                uint32_t v;                                            \
                char hx[16];                                           \
                if (!rc) rc = u50_reg_read(d, off, &v);                \
                snprintf(hx, sizeof(hx), "0x%08x", rc ? 0u : v);       \
                u50_jset(regs, name, u50_jstr(hx));                    \
            }
            U50_GEN_HOST_REGS(U50_DUMP_REG)
#undef U50_DUMP_REG
            u50_jset(dump, "registers", regs);
        }
        if (!rc && (c->dump_mailbox || c->dump_console || c->dump_size)) {
            uint64_t gpa = c->dump_mailbox ? CF_MM_MAILBOX_BASE : c->dump_console ? U50_LOG_RING_GPA : c->dump_gpa;
            uint64_t size = c->dump_mailbox ? U50_MB_HEADER_PAGE_BYTES : c->dump_console ? 0 : c->dump_size;
            static uint8_t hb[U50_MB_HEADER_PAGE_BYTES]; /* guest buffers are whole 4 KiB pages */
            if (c->dump_console && !(rc = u50_download(d, hb, CF_MM_MAILBOX_BASE, sizeof(hb)))) {
                uint64_t head = u50_rd64le(hb + CF_MB_LOG_HEAD_OFFSET);
                size = head > U50_LOG_RING_BYTES ? U50_LOG_RING_BYTES : head;
                if (!size) size = 4;
            }
            uint8_t *buf = rc ? NULL : (uint8_t *)malloc((size_t)size);
            if (!rc && !buf) rc = U50_E_NOMEM;
            if (!rc) rc = u50_download(d, buf, gpa, (size_t)size);
            if (!rc) {
                char sha[65], hx[24];
                u50_sha256_hex(buf, (size_t)size, sha);
                snprintf(hx, sizeof(hx), "0x%llx", (unsigned long long)gpa);
                u50_jset(dump, "gpa", u50_jstr(hx));
                u50_jset(dump, "size", u50_jint((int64_t)size));
                u50_jset(dump, "sha256", u50_jstr(sha));
                if (c->dump_mailbox) {
                    u50_jset(dump, "mailbox_magic_ok", u50_jbool(u50_rd32le(buf + CF_MB_MAGIC_OFFSET) == CF_MB_MAGIC_VALUE));
                    u50_jset(dump, "state", u50_jint(u50_rd32le(buf + CF_MB_STATE_OFFSET)));
                    u50_jset(dump, "exit_code", u50_jint(u50_rd32le(buf + CF_MB_EXIT_CODE_OFFSET)));
                    u50_jset(dump, "vlen_bits", u50_jint(u50_rd32le(buf + CF_MB_VLEN_BITS_OFFSET)));
                    u50_jset(dump, "vlenb", u50_jint(u50_rd32le(buf + CF_MB_VLENB_OFFSET)));
                    u50_jset(dump, "log_head", u50_jint((int64_t)u50_rd64le(buf + CF_MB_LOG_HEAD_OFFSET)));
                    const uint8_t *t = buf + U50_MB_TELEM_OFFSET, *l = buf + U50_MB_LNX_OFFSET;
                    u50_json_t *tel = u50_jnull(), *lnx = u50_jnull();
                    if (u50_rd32le(t + U50_MB_TELEM_MAGIC_OFF) == U50_MB_TELEM_MAGIC &&
                        u50_rd32le(t + U50_MB_TELEM_VERSION_OFF) == U50_MB_TELEM_VERSION) {
                        tel = u50_jobj();
                        u50_jset(tel, "spm_bridge_ops", u50_jint((int64_t)u50_rd64le(t + U50_MB_TELEM_SPM_BRIDGE_OPS)));
                        u50_jset(tel, "spm_lsq_ops", u50_jint((int64_t)u50_rd64le(t + U50_MB_TELEM_SPM_LSQ_OPS)));
                    }
                    if (u50_rd32le(l + U50_MB_LNX_MAGIC_OFF) == U50_MB_LNX_MAGIC &&
                        u50_rd32le(l + U50_MB_LNX_VERSION_OFF) == U50_MB_LNX_VERSION) {
                        static const struct { const char *k; unsigned off; } f[] = {
                            {"kernel_gpa", U50_MB_LNX_KERNEL_GPA}, {"dtb_gpa", U50_MB_LNX_DTB_GPA},
                            {"initramfs_gpa", U50_MB_LNX_INITRAMFS_GPA}};
                        lnx = u50_jobj();
                        for (size_t i = 0; i < sizeof(f) / sizeof(f[0]); i++) {
                            snprintf(hx, sizeof(hx), "0x%llx", (unsigned long long)u50_rd64le(l + f[i].off));
                            u50_jset(lnx, f[i].k, u50_jstr(hx));
                        }
                        u50_jset(lnx, "initramfs_size", u50_jint((int64_t)u50_rd64le(l + U50_MB_LNX_INITRAMFS_SIZE)));
                    }
                    u50_jset(dump, "guest_telemetry", tel);
                    u50_jset(dump, "linux_handoff", lnx);
                }
                if (c->dump_out && u50_write_file(c->dump_out, buf, (size_t)size) == U50_OK)
                    u50_receipt_add_artifact(r, c->dump_out, c->dump_console ? "boot_log" : "hbm_dump",
                                             "guest DRAM dump (from_device sync)");
            }
            free(buf);
        }
        if (rc) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        u50_jsetpath(r, "host.dump", dump);
        u50_receipt_set_device(r, d, c->device);
    }
    u50_outcome_t o = {rc, 0, 0, "NOT_RUN", rc ? err : NULL};
    int code = emit(c, r, &o, NULL);
    if (d) { cli_check_log(c, d); u50_close(d); c->dev = NULL; }
    return code;
}

/* ---------------- u50-reset ---------------- */
static int cmd_reset(cli_t *c) {
    u50_device_t *d = NULL;
    char err[256] = {0};
    unsigned mode = 0;
    const char *m = c->reset_mode ? c->reset_mode : "soft";
    if (!strcmp(m, "halt")) mode = U50_RESET_HALT;
    else if (!strcmp(m, "soft")) mode = U50_RESET_SOFT;
    else if (!strcmp(m, "clear")) mode = U50_RESET_CLEAR;
    else if (!strcmp(m, "full")) mode = U50_RESET_FULL;
    else {
        fprintf(stderr, "unknown --mode %s\n", m);
        return EXIT_USAGE;
    }
    u50_json_t *r = new_receipt(c, "HOST-T07", "none", c->device, -1);
    int rc = open_device(c, c->device, &d, err, sizeof(err));
    if (!rc) {
        uint32_t before = 0, after = 0;
        u50_reg_read(d, CF_HREG_STATUS, &before);
        rc = u50_reset(d, mode);
        if (rc) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        u50_reg_read(d, CF_HREG_STATUS, &after);
        char hx[16];
        u50_jsetpath(r, "host.reset.mode", u50_jstr(m));
        snprintf(hx, sizeof(hx), "0x%x", before);
        u50_jsetpath(r, "host.reset.status_before", u50_jstr(hx));
        snprintf(hx, sizeof(hx), "0x%x", after);
        u50_jsetpath(r, "host.reset.status_after", u50_jstr(hx));
        u50_jsetpath(r, "host.reset.quiesced", u50_jbool(!rc && !(after & CF_HREG_STATUS_BUSY)));
        u50_receipt_set_device(r, d, c->device);
    }
    u50_outcome_t o = {rc, 0, 0, "NOT_RUN", rc ? err : NULL};
    int code = emit(c, r, &o, NULL);
    if (d) { cli_check_log(c, d); u50_close(d); c->dev = NULL; }
    return code;
}

/* ---------------- u50-bench (HOST-T11 / HOST-T12) ---------------- */
static void bench_image(uint8_t *img, size_t len, const u50_profile_t *p, uint64_t in_gpa, uint64_t n, uint32_t key) {
    memset(img, 0, len);
    u50_wr32le(img, U50_MG_MAGIC);
    img[4] = (uint8_t)U50_MG_VERSION, img[6] = (uint8_t)U50_MG_OP_XOR_COPY;
    u50_wr32le(img + 8, p->cf ? U50_MG_F_USE_SPM : 0);
    u50_wr32le(img + 12, p->vlen_bits);
    u50_wr64le(img + 16, in_gpa);
    u50_wr64le(img + 24, n);
    u50_wr32le(img + 40, key);
    u50_wr32le(img + 44, p->code);
}

static int cmd_bench(cli_t *c) {
    size_t np;
    const u50_profile_t *ps = u50_profiles(&np);
    const u50_profile_t *cells[32];
    size_t nc = 0;
    int want_w[8] = {0}, nw = 0, bl = 0, cf = 0;
    char buf[256];
    u50_strlcpy(buf, c->widths ? c->widths : "128,256,512,1024,2048", sizeof(buf));
    for (char *t = strtok(buf, ","); t; t = strtok(NULL, ",")) {
        uint64_t w;
        if (u50_parse_u64(t, &w) || !u50_profile_for((uint32_t)w, 0) || nw == 8) {
            fprintf(stderr, "invalid width %s\n", t);
            return EXIT_USAGE;
        }
        want_w[nw++] = (int)w;
    }
    u50_strlcpy(buf, c->variants ? c->variants : "bl,cf", sizeof(buf));
    for (char *t = strtok(buf, ","); t; t = strtok(NULL, ",")) {
        if (!strcmp(t, "bl")) bl = 1;
        else if (!strcmp(t, "cf")) cf = 1;
        else {
            fprintf(stderr, "invalid variant %s\n", t);
            return EXIT_USAGE;
        }
    }
    /* Registry profile order is ascending VLEN 128 -> 2048 with BL before CF at each width. */
    for (uint32_t ord = 1; ord <= np; ord++)
        for (size_t i = 0; i < np; i++) {
            if (ps[i].order != ord || !((ps[i].cf && cf) || (!ps[i].cf && bl))) continue;
            for (int k = 0; k < nw; k++)
                if ((uint32_t)want_w[k] == ps[i].vlen_bits && nc < 32) cells[nc++] = &ps[i];
        }
    int mock = strncmp(c->device, "mock", 4) == 0;
    const char *margs = mock && c->device[4] == ':' ? c->device + 5 : "";
    uint64_t n = c->bench_size ? c->bench_size : 65536;
    int reps = c->reps > 0 ? c->reps : 3, worst = 0;
    u50_json_t *list = u50_jarr();
    for (size_t ci = 0; ci < nc && !u50_cancel_requested(); ci++) {
        const u50_profile_t *p = cells[ci];
        char sel[512], err[256] = {0}, kept[400] = {0};
        if (mock) { /* per-cell mock card; drop vlen / mode / state from the user's options */
            char tmp[400];
            u50_strlcpy(tmp, margs, sizeof(tmp));
            for (char *t = strtok(tmp, ","); t; t = strtok(NULL, ","))
                if (strncmp(t, "vlen=", 5) && strncmp(t, "mode=", 5) && strncmp(t, "state=", 6) && *t) {
                    if (kept[0]) strncat(kept, ",", sizeof(kept) - strlen(kept) - 1);
                    strncat(kept, t, sizeof(kept) - strlen(kept) - 1);
                }
            snprintf(sel, sizeof(sel), "mock:vlen=%u,mode=%s%s%s", p->vlen_bits, p->cf ? "cf" : "bl", kept[0] ? "," : "", kept);
        } else {
            u50_strlcpy(sel, c->device, sizeof(sel));
        }
        u50_device_t *d = NULL;
        u50_receipt_in_t in = {c->tool, c->test_id ? c->test_id : "HOST-T12", sel, "bare_metal", c->argc, c->argv,
                               u50_wall_ns(), 0, c->timeout_ms ? (double)c->timeout_ms / 1000.0 : -1, reps - 1};
        u50_json_t *r = u50_receipt_new(&in);
        u50_jset(r, "build_profile", u50_jstr(p->id));
        u50_jset(r, "variant", u50_jstr(p->cf ? "CF-ON" : "BL"));
        snprintf(buf, sizeof(buf), "%s/%s", p->id, p->cf ? "CF-ON" : "BL");
        u50_jset(r, "cell_id", u50_jstr(buf));
        u50_jset(r, "architecture", u50_jstr("riscv64"));
        u50_jset(r, "backend_id", u50_jstr(p->cf ? "riscv_rvv_cacheflex" : "riscv_rvv_baseline"));
        u50_jset(r, "classification", u50_jstr(mock || p->vlen_bits <= 256 ? "DIAGNOSTIC_BRINGUP" : "PROJECT_EXTENSION"));
        u50_jsetpath(r, "vector.VLEN_bits", u50_jint(p->vlen_bits));
        u50_jsetpath(r, "vector.vlenb", u50_jint(p->vlenb));
        const char *verdict = "NOT_RUN";
        int launched = 0;
        int rc = u50_open_ex(sel, &d, err, sizeof(err));
        c->dev = rc ? NULL : d;
        if (!rc && c->log) u50_set_log_file(d, c->log);
        if (!rc) {
            cf_device_caps_t caps;
            u50_read_caps(d, &caps);
            if (caps.hardware_profile_code != p->code) {
                rc = U50_E_BLOCKED;
                snprintf(err, sizeof(err), "card runs %s, not %s: load the u50-route-%u %s bitstream to measure this cell",
                         caps.hardware_profile_id[0] ? caps.hardware_profile_id : "no CacheFlex image", p->id,
                         p->vlen_bits, p->cf ? "CF" : "BL");
            }
        }
        u50_telemetry_t t;
        if (!rc) { /* HOST-008: airflow / power / thermal gate before every perf cell */
            rc = u50_check_telemetry(d, &t);
            u50_receipt_set_telemetry(r, &t, rc);
            if (rc) u50_strlcpy(err, u50_last_error(d), sizeof(err));
        }
        uint64_t img_gpa = CF_MM_LOAD_REGION_BASE, in_gpa = CF_MM_LOAD_REGION_BASE + 0x100000ull;
        uint64_t cycles = 0;
        double secs = 0;
        int ok_reps = 0;
        for (int rep = 0; !rc && rep < reps; rep++) {
            uint8_t img[U50_PAGE_BYTES], *src = (uint8_t *)malloc((size_t)n), *out = (uint8_t *)malloc((size_t)n);
            uint32_t key = 0x9E3779B9u * (uint32_t)(rep + 1) ^ p->code;
            uint64_t seed = 0x243F6A8885A308D3ull ^ ((uint64_t)p->code << 32) ^ (uint64_t)rep;
            if (!src || !out) rc = U50_E_NOMEM;
            for (uint64_t i = 0; !rc && i < n; i++) {
                seed = seed * 6364136223846793005ull + 1442695040888963407ull;
                src[i] = (uint8_t)(seed >> 56);
            }
            bench_image(img, sizeof(img), p, in_gpa, n, key);
            if (!rc) rc = u50_load_raw(d, img_gpa, img, sizeof(img), img_gpa);
            if (!rc) rc = u50_upload(d, in_gpa, src, (size_t)n);
            if (!rc) rc = u50_set_result_buffer(d, CF_MM_HOST_SHARED_BASE, n);
            if (!rc) {
                u50_run_opts_t o;
                u50_run_opts_init(&o);
                if (c->timeout_ms) o.timeout_ms = c->timeout_ms;
                o.stall_ms = c->stall_ms;
                o.input_gpa = in_gpa, o.input_size = n;
                o.require_telemetry = 1;
                rc = u50_run_ex(d, &o);
                const u50_run_info_t *ri = u50_last_run(d);
                launched |= ri->launched;
                u50_receipt_set_run(r, d, ri);
                cycles = ri->counters.cycle, secs += ri->duration_s;
            }
            if (!rc) rc = u50_download(d, out, CF_MM_HOST_SHARED_BASE, (size_t)n);
            if (!rc) { /* host oracle: recompute the XOR copy independently */
                uint8_t kb[4];
                u50_wr32le(kb, key);
                int good = 1;
                for (uint64_t i = 0; i < n && good; i++) good = out[i] == (uint8_t)(src[i] ^ kb[i & 3]);
                verdict = good && (ok_reps == rep) ? "PASS" : "FAIL";
                ok_reps += good;
                char sha[65];
                u50_sha256_hex(out, (size_t)n, sha);
                u50_jsetpath(r, "workload.output_sha256", u50_jstr(sha));
                u50_sha256_hex(src, (size_t)n, sha);
                u50_jsetpath(r, "workload.input_sha256", u50_jstr(sha));
            }
            if (rc && d) u50_strlcpy(err, u50_last_error(d), sizeof(err));
            free(src);
            free(out);
            if (!rc && rep + 1 < reps) rc = u50_reset(d, U50_RESET_SOFT);
        }
        if (d) {
            u50_receipt_set_device(r, d, sel);
            if (!rc) {
                int trc = u50_check_telemetry(d, &t);
                u50_receipt_set_telemetry(r, &t, trc);
            }
        }
        u50_jsetpath(r, "workload.seed", u50_jint(0x243F6A88));
        u50_jsetpath(r, "workload.shape", u50_jnull());
        u50_jsetpath(r, "correctness.oracle", u50_jstr("host recomputation of the XOR-copy workload"));
        u50_jsetpath(r, "host.bench.bytes", u50_jint((int64_t)n));
        u50_jsetpath(r, "host.bench.repetitions", u50_jint(reps));
        u50_jsetpath(r, "host.bench.passing_repetitions", u50_jint(ok_reps));
        u50_jsetpath(r, "host.bench.total_run_s", u50_jnum(secs));
        if (cycles) u50_jsetpath(r, "host.bench.last_cycles", u50_jint((int64_t)cycles));
        u50_outcome_t o = {rc, launched, 1, verdict, rc ? err : NULL};
        int code = emit(c, r, &o, list);
        if (code > worst) worst = code;
        if (d) { cli_check_log(c, d); u50_close(d); c->dev = NULL; }
    }
    return emit_list(c, list, u50_cancel_requested() ? 130 : worst);
}

/* ---------------- u50-oracle: the same check on a saved result image, without a device ---------------- */
static int cmd_oracle(cli_t *c) {
    uint8_t *img = NULL;
    size_t n = 0;
    int variant = -1;
    if (c->variants) {
        if (strcmp(c->variants, "bl") && strcmp(c->variants, "cf")) {
            fprintf(stderr, "u50-oracle checks one image: --variants bl or cf\n");
            return EXIT_USAGE;
        }
        variant = !strcmp(c->variants, "cf");
    }
    if (u50_read_file(c->image, &img, &n) != U50_OK) {
        fprintf(stderr, "cannot read %s\n", c->image);
        return EXIT_USAGE;
    }
    u50_oracle_in_t in = {img, n, c->oracle_vlen, variant, c->oracle};
    u50_json_t *rep;
    const int pass = u50_oracle_check(&in, &rep);
    free(img);
    return emit_list(c, rep, pass ? 0 : 1);
}

/* ---------------- main ---------------- */
int main(int argc, char **argv) {
    cli_t c;
    memset(&c, 0, sizeof(c));
    const char *base = strrchr(argv[0], '/');
    base = base ? base + 1 : argv[0];
    int first = 1;
    if (strcmp(base, "u50") == 0) {
        if (argc < 2) {
            usage("u50 <info|load|run|dump|reset|bench|oracle>");
            return EXIT_USAGE;
        }
        static char tool[32];
        snprintf(tool, sizeof(tool), "u50-%s", argv[1]);
        base = tool;
        first = 2;
    }
    c.tool = base;
    c.argc = argc;
    c.argv = argv;
    c.device = getenv("U50_DEVICE");
    if (!c.device || !*c.device) c.device = "xrt:0";
    enum {
        O_DEVICE = 256, O_RECEIPT, O_OUTROOT, O_TESTID, O_LOG, O_QUIET, O_PROGRAM, O_TEL, O_ELF, O_MANIFEST, O_LMANIFEST,
        O_IMAGE, O_IMAGE_GPA, O_ENTRY, O_INPUT, O_INPUT_GPA, O_RESULT_GPA, O_RESULT_SIZE, O_EXPECT_SHA, O_EXPECT_FILE,
        O_OUTPUT, O_OUTPUT_SIZE, O_TIMEOUT, O_STALL, O_CONSOLE, O_HALT_PID1, O_REPEAT, O_NOWD, O_ORACLE_JSON, O_ORACLE,
        O_PARAM, O_VLEN, O_NO_SPM, O_HANDOFF,
        O_GPA, O_SIZE, O_OUT, O_MAILBOX, O_REGS, O_CONSOLE_DUMP, O_MODE, O_WIDTHS, O_VARIANTS, O_REPS, O_HELP
    };
    static const struct option opts[] = {
        {"device", 1, 0, O_DEVICE}, {"receipt", 1, 0, O_RECEIPT}, {"out-root", 1, 0, O_OUTROOT},
        {"test-id", 1, 0, O_TESTID}, {"log", 1, 0, O_LOG}, {"quiet", 0, 0, O_QUIET}, {"program", 1, 0, O_PROGRAM},
        {"require-telemetry", 0, 0, O_TEL}, {"elf", 1, 0, O_ELF}, {"manifest", 1, 0, O_MANIFEST},
        {"linux-manifest", 1, 0, O_LMANIFEST}, {"image", 1, 0, O_IMAGE}, {"image-gpa", 1, 0, O_IMAGE_GPA},
        {"entry", 1, 0, O_ENTRY}, {"input", 1, 0, O_INPUT}, {"input-gpa", 1, 0, O_INPUT_GPA},
        {"result-gpa", 1, 0, O_RESULT_GPA}, {"result-size", 1, 0, O_RESULT_SIZE}, {"expect-sha256", 1, 0, O_EXPECT_SHA},
        {"expect-file", 1, 0, O_EXPECT_FILE}, {"output", 1, 0, O_OUTPUT}, {"output-size", 1, 0, O_OUTPUT_SIZE},
        {"timeout-ms", 1, 0, O_TIMEOUT}, {"heartbeat-stall-ms", 1, 0, O_STALL}, {"stall-ms", 1, 0, O_STALL}, {"console-out", 1, 0, O_CONSOLE},
        {"halt-after-pid1", 0, 0, O_HALT_PID1}, {"repeat", 1, 0, O_REPEAT},
        {"debug-no-watchdog", 0, 0, O_NOWD}, {"oracle-json", 1, 0, O_ORACLE_JSON}, {"gpa", 1, 0, O_GPA},
        {"size", 1, 0, O_SIZE}, {"out", 1, 0, O_OUT}, {"mailbox", 0, 0, O_MAILBOX}, {"registers", 0, 0, O_REGS},
        {"console", 0, 0, O_CONSOLE_DUMP}, {"mode", 1, 0, O_MODE}, {"widths", 1, 0, O_WIDTHS},
        {"variants", 1, 0, O_VARIANTS}, {"reps", 1, 0, O_REPS},
        {"oracle", 1, 0, O_ORACLE}, {"param", 1, 0, O_PARAM}, {"vlen", 1, 0, O_VLEN},
        {"no-spm", 0, 0, O_NO_SPM}, {"handoff", 1, 0, O_HANDOFF}, {"help", 0, 0, O_HELP}, {0, 0, 0, 0}};
    int ch;
    uint64_t v;
    optind = first;
    while ((ch = getopt_long(argc, argv, "", opts, NULL)) != -1) {
        switch (ch) {
        case O_DEVICE: c.device = optarg; break;
        case O_RECEIPT: c.receipt_path = optarg; break;
        case O_OUTROOT: c.out_root = optarg; break;
        case O_TESTID: c.test_id = optarg; break;
        case O_LOG: c.log_path = optarg; break;
        case O_QUIET: c.quiet = 1; break;
        case O_PROGRAM: c.program = optarg; break;
        case O_TEL: c.require_telemetry = 1; break;
        case O_ELF: c.elf = optarg; break;
        case O_LMANIFEST: c.linux_hint = 1; /* fall through */
        case O_MANIFEST: c.manifest = optarg; break;
        case O_IMAGE: c.image = optarg; break;
        case O_IMAGE_GPA: if (parse_num(optarg, &c.image_gpa, "--image-gpa")) return EXIT_USAGE; c.has_image_gpa = 1; break;
        case O_ENTRY: if (parse_num(optarg, &c.entry, "--entry")) return EXIT_USAGE; break;
        case O_INPUT: c.input = optarg; break;
        case O_INPUT_GPA: if (parse_num(optarg, &c.input_gpa, "--input-gpa")) return EXIT_USAGE; c.has_input_gpa = 1; break;
        case O_RESULT_GPA: if (parse_num(optarg, &c.result_gpa, "--result-gpa")) return EXIT_USAGE; c.has_result |= 1; break;
        case O_RESULT_SIZE: if (parse_num(optarg, &c.result_size, "--result-size")) return EXIT_USAGE; c.has_result |= 2; break;
        case O_EXPECT_SHA: c.expect_sha = optarg; break;
        case O_EXPECT_FILE: c.expect_file = optarg; break;
        case O_OUTPUT: c.output = optarg; break;
        case O_OUTPUT_SIZE: if (parse_num(optarg, &c.output_size, "--output-size")) return EXIT_USAGE; break;
        case O_TIMEOUT: if (parse_num(optarg, &c.timeout_ms, "--timeout-ms")) return EXIT_USAGE; break;
        case O_STALL: if (parse_num(optarg, &c.stall_ms, "--heartbeat-stall-ms")) return EXIT_USAGE; c.has_stall_ms = 1; break;
        case O_CONSOLE: c.console_out = optarg; break;
        case O_HALT_PID1: c.halt_after_pid1 = 1; break;
        case O_REPEAT: if (parse_num(optarg, &v, "--repeat") || v < 1 || v > 1000) return EXIT_USAGE; c.repeat = (int)v; break;
        case O_NOWD: c.debug_no_watchdog = 1; break;
        case O_ORACLE_JSON: c.oracle_json = optarg; break;
        case O_ORACLE: c.oracle = optarg; break;
        case O_NO_SPM: c.no_spm = 1; break;
        case O_HANDOFF:
            if (parse_num(optarg, &v, "--handoff") || v < 1 || v > U50_HO_ROUNDS_MAX) return EXIT_USAGE;
            c.handoff = (uint32_t)v;
            break;
        case O_PARAM: if (add_param(&c, optarg)) return EXIT_USAGE; break;
        case O_VLEN: if (parse_num(optarg, &v, "--vlen") || !u50_profile_for((uint32_t)v, 0)) return EXIT_USAGE; c.oracle_vlen = (uint32_t)v; break;
        case O_GPA: if (parse_num(optarg, &c.dump_gpa, "--gpa")) return EXIT_USAGE; break;
        case O_SIZE: if (parse_num(optarg, &v, "--size")) return EXIT_USAGE; c.dump_size = v, c.bench_size = v; break;
        case O_OUT: c.dump_out = optarg; break;
        case O_MAILBOX: c.dump_mailbox = 1; break;
        case O_REGS: c.dump_registers = 1; break;
        case O_CONSOLE_DUMP: c.dump_console = 1; break;
        case O_MODE: c.reset_mode = optarg; break;
        case O_WIDTHS: c.widths = optarg; break;
        case O_VARIANTS: c.variants = optarg; break;
        case O_REPS: if (parse_num(optarg, &v, "--reps") || v < 1 || v > 1000) return EXIT_USAGE; c.reps = (int)v; break;
        case O_HELP: usage(c.tool); return 0;
        default: usage(c.tool); return EXIT_USAGE;
        }
    }
    if (optind < argc) {
        fprintf(stderr, "unexpected argument '%s'\n", argv[optind]);
        return EXIT_USAGE;
    }
    if (resolve_stall_ms(&c)) return EXIT_USAGE;
    if (c.has_result && c.has_result != 3) {
        fprintf(stderr, "--result-gpa and --result-size go together\n");
        return EXIT_USAGE;
    }
    if (c.oracle && (!*c.oracle || c.oracle_json || c.expect_sha || c.expect_file || c.output_size)) {
        fprintf(stderr, "--oracle needs section names and replaces --oracle-json, --expect-* and --output-size\n");
        return EXIT_USAGE;
    }
    if (c.handoff && (c.oracle || c.oracle_json || c.expect_sha || c.expect_file || c.output || c.input || c.has_result)) {
        fprintf(stderr, "--handoff uses HOST_SHARED for itself: no --input, --result-*, --output, --expect-* or --oracle\n");
        return EXIT_USAGE;
    }
    if (c.oracle && c.has_result && c.result_size < U50_RB_PAGE_BYTES) {
        fprintf(stderr, "--oracle needs a result buffer of at least %u bytes\n", U50_RB_PAGE_BYTES);
        return EXIT_USAGE;
    }
    if (!strcmp(c.tool, "u50-oracle")) {
        if (!c.image || !c.oracle) {
            fprintf(stderr, "u50-oracle needs --image and --oracle\n");
            return EXIT_USAGE;
        }
        return cmd_oracle(&c);
    }
    if (c.image && !c.has_image_gpa) {
        fprintf(stderr, "--image needs --image-gpa\n");
        return EXIT_USAGE;
    }
    if (c.log_path) {
        c.log = strcmp(c.log_path, "-") == 0 ? stderr : fopen(c.log_path, "a");
        if (!c.log) {
            fprintf(stderr, "cannot open log %s\n", c.log_path);
            return EXIT_USAGE;
        }
    }
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    int code;
    if (!strcmp(c.tool, "u50-info")) code = cmd_info(&c);
    else if (!strcmp(c.tool, "u50-load")) {
        if (!c.manifest && !c.image) {
            fprintf(stderr, "u50-load needs --manifest/--linux-manifest or --image\n");
            return EXIT_USAGE;
        }
        code = cmd_load(&c);
    } else if (!strcmp(c.tool, "u50-run")) {
        if (!c.manifest && !c.image) {
            fprintf(stderr, "u50-run needs --manifest/--linux-manifest or --image\n");
            return EXIT_USAGE;
        }
        code = cmd_run(&c);
    } else if (!strcmp(c.tool, "u50-dump")) {
        if (!c.dump_registers && !c.dump_mailbox && !c.dump_console && !c.dump_size) {
            fprintf(stderr, "u50-dump needs --gpa/--size, --mailbox, --console or --registers\n");
            return EXIT_USAGE;
        }
        code = cmd_dump(&c);
    } else if (!strcmp(c.tool, "u50-reset")) code = cmd_reset(&c);
    else if (!strcmp(c.tool, "u50-bench")) code = cmd_bench(&c);
    else {
        usage("u50-<info|load|run|dump|reset|bench|oracle>");
        return EXIT_USAGE;
    }
    cli_check_log(&c, NULL);
    if (c.log && c.log != stderr) {
        errno = 0;
        if (fclose(c.log) != 0 && !c.log_errno)
            c.log_errno = errno ? errno : EIO;
        c.log = NULL;
    }
    if (c.log_errno) {
        if (c.log != stderr)
            fprintf(stderr, "u50: log file write/close failed: %s\n", strerror(c.log_errno));
        if (code == 0) code = 1;
    }
    return code;
}
