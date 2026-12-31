/*
 * u50_host.h - AMD Alveo U50 host control library (U50_FPGA_HOST_SPEC.md sections 3-4).
 *
 * Host x86 Linux controls the card through the HREG-MAP-1 AXI4-Lite register block at
 * HOST_REG_BASE + offset and moves guest data through non-coherent HBM buffer objects.  Every
 * register offset, bit, error code, capability, memory-map window and hardware profile comes from
 * the contracts/generated headers (contracts/interface_registry.json); this header only adds host-library
 * types and return codes.
 *
 * Backends (selected by the u50_open() selector):
 *   "mock[:key=value,...]"  register-accurate software model of HREG-MAP-1 plus guest DRAM
 *                           (receipts: environment build_only, runtime_mode none, classification
 *                           DIAGNOSTIC_BRINGUP; never PASS: blocker "mock_device_only");
 *   "xrt[:<index>|<BDF>]"   XRT/PCIe backend (receipts: u50_board, or fpga_hardware_emulation under
 *                           XCL_EMULATION_MODE=hw_emu).  Built only with U50_WITH_XRT=1; otherwise,
 *                           or without a card, it fails closed with U50_E_BLOCKED.
 *
 * cf_device_caps_t and cf_counter_snapshot_t are host API types defined here, kept separate from the
 * guest runtime header cacheflex_runtime.h.
 *
 * Guest physical buffer addresses (u50_upload / u50_download / u50_bo_write / u50_sync /
 * u50_set_result_buffer guest_pa, IMAGE_ADDR, RESULT_ADDR, manifest segment GPAs) must be 4 KiB
 * aligned (2 MiB for the Linux kernel Image); sizes are exact positive byte lengths inside the guest
 * DRAM window without 64-bit wraparound.
 */
#ifndef U50_HOST_H
#define U50_HOST_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define U50_HOST_LIB_VERSION "1.0.0"
#define U50_DEFAULT_HEARTBEAT_STALL_MS 120000ull
#define U50_ENV_HEARTBEAT_STALL_MS "CF_U50_HEARTBEAT_STALL_MS"

/* Return codes: 0 on success, a negative U50_E_* value on failure (u50_errname / u50_strerror). */
#define U50_OK 0
#define U50_E_INVAL (-1001)          /* bad argument / usage */
#define U50_E_UNSUPPORTED (-1002)    /* operation not implemented by this backend / map (HOST-004) */
#define U50_E_BLOCKED (-1003)        /* prerequisite missing: no XRT runtime, no card */
#define U50_E_NODEV (-1004)          /* selector names no device */
#define U50_E_WRONG_DEVICE (-1005)   /* DEVICE_ID / SKU / PCIe identity mismatch (HOST-T02) */
#define U50_E_WRONG_SHELL (-1006)    /* xclbin / bitstream does not match the installed shell / part */
#define U50_E_ABI_MISMATCH (-1007)   /* ABI version, VLEN / vlenb, profile or ISA mismatch (HOST-T05) */
#define U50_E_LOCKED (-1008)         /* device lock held by another process */
#define U50_E_RANGE (-1009)          /* address outside the permitted guest DRAM / register window */
#define U50_E_ALIGN (-1010)          /* misaligned address */
#define U50_E_OVERLAP (-1011)        /* overlapping in/out buffers or segments */
#define U50_E_OVERFLOW (-1012)       /* descriptor arithmetic overflow */
#define U50_E_DMA_UNSYNCED (-1013)   /* host writes not synced to device (non-coherent DMA rule) */
#define U50_E_HBM_NOT_READY (-1014)  /* HBM calibration did not complete */
#define U50_E_BUSY (-1015)           /* guest owns the memory / device busy */
#define U50_E_DEVICE_LOST (-1016)    /* PCIe removal / all-ones reads */
#define U50_E_AXI (-1017)            /* AXI / DMA transfer error */
#define U50_E_START_REJECTED (-1018) /* device rejected START (see device_error) */
#define U50_E_GUEST_TRAP (-1019)     /* guest trapped (ERROR_CODE GUEST_TRAP) */
#define U50_E_TIMEOUT (-1020)        /* device watchdog or host wall-clock timeout */
#define U50_E_INTERRUPTED (-1021)    /* host SIGINT / SIGTERM (u50_request_cancel) */
#define U50_E_THERMAL (-1022)        /* power / thermal / airflow gate tripped */
#define U50_E_TELEMETRY (-1023)      /* telemetry unavailable (perf runs refuse to start) */
#define U50_E_MANIFEST (-1024)       /* FW-MANIFEST-1 validation failure */
#define U50_E_ELF (-1025)            /* malformed guest ELF */
#define U50_E_HASH (-1026)           /* SHA-256 mismatch */
#define U50_E_PERM (-1027)           /* refused: non-volatile / golden-flash programming */
#define U50_E_IO (-1028)             /* host file I/O error */
#define U50_E_NOMEM (-1029)
#define U50_E_DEVICE_FAULT (-1030)   /* device FAULT other than trap / timeout / ABI */
#define U50_E_PANIC (-1031)          /* guest kernel panic seen on the console */
#define U50_E_HANG (-1032)           /* no forward progress (HEARTBEAT stalled) */
#define U50_E_NO_GUEST (-1033)       /* no guest image loaded */
#define U50_E_STATE (-1034)          /* operation illegal in the current device state */
#define U50_E_MODE_MISMATCH (-1035)  /* linux_bl / linux_cf_* mode not reflected by the device */

/* u50_reset() modes */
#define U50_RESET_HALT 1u  /* CONTROL.HALT: stop the guest, quiesce CPU/AXI/SPM */
#define U50_RESET_SOFT 2u  /* CONTROL.SOFT_RESET: guest + register state reset, HBM preserved */
#define U50_RESET_CLEAR 3u /* CONTROL.CLEAR_DONE_ERROR: clear sticky DONE / FAULT / ERROR_CODE */
#define U50_RESET_FULL 4u  /* card-level reset (mock: power-on; XRT: UNSUPPORTED, use xbutil) */

/* u50_sync() directions */
#define U50_SYNC_TO_DEVICE 1u
#define U50_SYNC_FROM_DEVICE 2u

/* Backend kinds */
#define U50_BACKEND_MOCK 1
#define U50_BACKEND_XRT 2

/* Device capabilities (HREG-MAP-1 identification block plus board identity). */
typedef struct cf_device_caps {
    uint32_t device_id;
    uint32_t abi_version;
    uint32_t capabilities;          /* CF_HREG_CAP_* bits */
    uint32_t vlen_bits;
    uint32_t vlenb;                 /* vlen_bits / 8 */
    uint32_t hardware_profile_code; /* (mode << 8) | log2(vlen_bits); 0 if unknown */
    char hardware_profile_id[40];
    uint32_t host_reg_base;         /* CF_HOST_REG_BASE_* */
    uint64_t dram_base;             /* guest DRAM window reachable by host DMA */
    uint64_t dram_size;
    int backend;                    /* U50_BACKEND_* */
    int programmed;                 /* a CacheFlex image answers at HOST_REG_BASE */
    char sku[32];
    char serial[40];
    char pcie_bdf[32];
    char shell[96];
    char xrt_version[40];
    char image_sha256[65];          /* last volatile image programmed through this library */
} cf_device_caps_t;

/* Safe counter snapshot (HOST-011): read-only, never writes CONTROL or touches guest SPM state. */
typedef struct cf_counter_snapshot {
    uint64_t cycle;
    uint64_t spm_reads;
    uint64_t spm_writes;
    uint64_t hbm_bytes;
    uint32_t heartbeat;
    uint32_t status;
    uint32_t error_code;
    uint32_t consistent;   /* 1 when two successive snapshots were monotonic */
    uint64_t host_time_ns; /* CLOCK_MONOTONIC at snapshot */
} cf_counter_snapshot_t;

/* Power / thermal / airflow telemetry (BOARD-007..010, HOST-008, HOST-T11). */
typedef struct u50_telemetry {
    int valid;            /* power, FPGA and HBM temperature all read */
    double fpga_temp_c;
    double hbm_temp_c;
    double board_power_w;
    double power_limit_w; /* 75 W card limit (U50_FPGA_HOST_SPEC.md section 1) */
    double temp_limit_c;  /* FPGA + HBM abort limit: 85 C, U50_TEMP_LIMIT_C override clamped to <= 90 C */
    int throttling;
    int airflow_ok;
    char source[48];
} u50_telemetry_t;

/* Extended run options (u50_run() uses the defaults from u50_run_opts_init()). */
typedef struct u50_run_opts {
    uint64_t entry;          /* 0: manifest / image entry */
    uint64_t timeout_ms;     /* host wall-clock timeout; also programs TIMEOUT_CYCLES */
    uint64_t stall_ms;       /* HEARTBEAT-stall hang detection (0 = off; default U50_DEFAULT_HEARTBEAT_STALL_MS) */
    int debug_no_watchdog;   /* TIMEOUT_CYCLES = 0 (debug only) */
    uint64_t input_gpa;      /* optional declared input buffer; HREG v1 forbids any overlap with the
                                result buffer (no in-place declaration exists in HREG-MAP-1) */
    uint64_t input_size;
    int require_telemetry;   /* gate on power / thermal before START and poll during the run */
    int halt_after_pid1;     /* Linux: HALT once the PID-1 readiness marker is seen (success) */
    struct u50_handoff *handoff; /* LNX-T13: data exchange with the running guest (u50_handoff_host.h), or NULL */
    uint32_t poll_us;        /* status poll interval (default 1000) */
    const char *console_path;/* optional file receiving the captured guest console */
} u50_run_opts_t;

/* Outcome of the last u50_run()/u50_run_ex(); preserved for error receipts (HREG-06). */
typedef struct u50_run_info {
    int rc;
    int launched;                 /* START accepted */
    int interrupted;              /* SIGINT / cancel */
    int timed_out;                /* 1 device watchdog, 2 host wall clock, 3 heartbeat stall */
    uint32_t status;              /* final STATUS */
    uint32_t device_error;        /* final ERROR_CODE (CF_HREG_ERR_*) */
    uint32_t irq_status;
    uint64_t fault_pc;
    uint32_t run_token;           /* RUN_ID written by the host */
    uint32_t run_token_echo;      /* RUN_ID read back on completion */
    uint32_t result_checksum;     /* RESULT_CHECKSUM (diagnostic CRC32 only) */
    uint64_t entry;
    uint64_t image_gpa, image_size, result_gpa, result_size;
    uint32_t timeout_cycles;
    uint32_t heartbeat_frozen;        /* CF_HREG_HEARTBEAT value captured on stall */
    uint32_t heartbeat_stall_status;  /* pre-reset STATUS captured on stall */
    uint64_t heartbeat_stall_elapsed_ms;
    uint64_t heartbeat_stall_window_ms;
    cf_counter_snapshot_t counters;
    double duration_s;
    double host_transfer_s;       /* cumulative DMA time of this device handle */
    uint64_t start_ns, end_ns;    /* CLOCK_REALTIME */
    /* mailbox (MEM-MAP-1 MAILBOX) */
    uint32_t mb_state, mb_exit_code, mb_vlen_bits, mb_vlenb, mb_profile_code, mb_boot_mode;
    uint64_t mb_mcause, mb_mepc, mb_mtval;
    /* guest telemetry block of the mailbox extension (u50_mailbox_ext.h), read after the run */
    int guest_telemetry;          /* 1 when the guest published the block */
    uint64_t spm_bridge_ops, spm_lsq_ops;
    int linux_handoff;            /* 1 when the Linux handoff block was published and read back */
    /* console (HBM log ring behind the mailbox; no UART assumed) */
    uint64_t console_bytes, console_dropped;
    int kernel_banner_seen, pid1_seen, panic_seen;
    int spm_enabled_seen;
    int console_file_errno;       /* first errno on console_path write/flush/close (0 = none) */
    char recovery[48];            /* post-failure recovery action and result */
    char detail[256];
} u50_run_info_t;

/* One DMA / sync event (HOST-005: guest PA, size, HBM PC, BO, sync direction, AXI status). */
typedef struct u50_dma_event {
    char dir[16];  /* "to_device" | "from_device" */
    uint64_t gpa;
    uint64_t size;
    uint32_t hbm_pc;
    uint32_t bo;
    uint64_t bo_offset;
    char axi[8];   /* "OKAY" | "SLVERR" | "DECERR" */
    char reason[24];
} u50_dma_event_t;

/* Loaded guest description (manifest-derived). */
typedef struct u50_guest_info {
    int loaded;
    int manifest_validated;
    int boot_mode;                 /* CF_BOOT_MODE_* */
    char boot_mode_name[24];
    char hardware_profile_id[40];
    uint32_t hardware_profile_code;
    uint32_t vlen_bits;
    uint64_t entry;
    uint64_t image_gpa, image_size;
    char binary_sha256[65];        /* ELF file (bare metal) */
    char image_sha256[65];         /* manifest image_sha256 */
    char source_sha[41];
    char build_id[64];
    /* linux_* boot bundle (CARD-LNX-01) */
    char opensbi_sha256[65], kernel_sha256[65], dtb_sha256[65], initramfs_sha256[65], elf_sha256[65];
    uint64_t opensbi_gpa, opensbi_size, kernel_gpa, kernel_size;
    uint64_t initramfs_gpa, initramfs_size, dtb_gpa, dtb_size;
    char pid1_marker[64];
    /* input files, recorded as SHA-256 artifacts in receipts */
    char manifest_path[1100], elf_path[1100];
    char opensbi_path[1100], kernel_path[1100], initramfs_path[1100], dtb_path[1100];
} u50_guest_info_t;

typedef struct u50_device u50_device_t;

/* --- HOST-001..004 core API (U50_FPGA_HOST_SPEC.md section 4) --- */
int u50_open(const char *selector, u50_device_t **device);
int u50_read_caps(u50_device_t *, cf_device_caps_t *caps);
int u50_program(u50_device_t *, const char *bitstream_or_xclbin);
int u50_load_guest(u50_device_t *, const char *elf_path, const char *manifest_path);
int u50_upload(u50_device_t *, uint64_t guest_pa, const void *, size_t);
int u50_run(u50_device_t *, uint64_t entry, uint64_t timeout_ms);
int u50_download(u50_device_t *, void *, uint64_t guest_pa, size_t);
int u50_reset(u50_device_t *, unsigned reset_mode);
int u50_get_counters(u50_device_t *, cf_counter_snapshot_t *);
int u50_close(u50_device_t *);

/* --- extensions --- */
/* u50_open() that also returns the reason for a failed open (no device handle exists then). */
int u50_open_ex(const char *selector, u50_device_t **device, char *err, size_t errlen);
void u50_run_opts_init(u50_run_opts_t *opts);
int u50_run_ex(u50_device_t *, const u50_run_opts_t *opts);
const u50_run_info_t *u50_last_run(const u50_device_t *);
const u50_guest_info_t *u50_guest(const u50_device_t *);

/* Linux boot bundle: FW-MANIFEST-1 with boot_mode linux_bl | linux_cf_disabled | linux_cf_enabled
 * and segments opensbi / kernel / initramfs / dtb whose "file" paths are relative to the manifest. */
int u50_load_linux(u50_device_t *, const char *manifest_path, const char *elf_path);

/* Raw image (diagnostic; never manifest-validated, so never sufficient for a hardware PASS). */
int u50_load_raw(u50_device_t *, uint64_t guest_pa, const void *image, size_t size, uint64_t entry);
int u50_set_result_buffer(u50_device_t *, uint64_t guest_pa, uint64_t size);

/* Explicit non-coherent DMA (HOST-006): host-side BO writes need u50_sync(TO_DEVICE) before START;
 * u50_upload() is u50_bo_write() + u50_sync(TO_DEVICE).  guest_pa must be 4 KiB aligned. */
int u50_bo_write(u50_device_t *, uint64_t guest_pa, const void *, size_t);
int u50_sync(u50_device_t *, uint64_t guest_pa, size_t, unsigned direction);

/* Raw register access, relative to HOST_REG_BASE; offsets are validated against the aperture. */
int u50_reg_read(u50_device_t *, uint32_t offset, uint32_t *value);
int u50_reg_write(u50_device_t *, uint32_t offset, uint32_t value);

/* Telemetry and the pre-perf / in-run gate (HOST-008, HOST-T11). */
int u50_read_telemetry(u50_device_t *, u50_telemetry_t *);
int u50_check_telemetry(u50_device_t *, u50_telemetry_t *out);

/* DMA log: most recent events (ring of U50_DMA_LOG_MAX). */
#define U50_DMA_LOG_MAX 256
size_t u50_dma_log(const u50_device_t *, const u50_dma_event_t **events, uint64_t *total);
void u50_set_log_file(u50_device_t *, void *file /* FILE* */);
int u50_log_error(const u50_device_t *);

/* Async-signal-safe cancellation used by SIGINT / SIGTERM handlers (HOST-T09). */
void u50_request_cancel(void);
void u50_clear_cancel(void);
int u50_cancel_requested(void);

/* Diagnostics. */
const char *u50_errname(int rc);
const char *u50_strerror(int rc);
const char *u50_last_error(const u50_device_t *);
int u50_backend_kind(const u50_device_t *);
const char *u50_selector(const u50_device_t *);

#ifdef __cplusplus
}
#endif

#endif /* U50_HOST_H */
