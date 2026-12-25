// U50 board layer of the Phase 2 directed CacheFlex programs (experiments/phase2_cf_rtl/tests).
//
// The programs report through the simulator: an HTIF console and a result buffer the harness dumps.  On the card there
// is only memory, so this file replaces the four functions that talk to the harness; the test sources and the Phase 1/2
// runtime are compiled unchanged.  board_weak.h makes their copies weak, and the image is linked with board.ld:
//   console        -> the mailbox log ring (sw/firmware/mailbox.h)
//   p1_outbuf      -> the host's default result buffer (HOST_SHARED); the shell flushes it to HBM before STATUS.DONE
//   exit           -> telemetry block, exit code and state DONE in the mailbox; drains the bridges first
// The host downloads the buffer and experiments/u50_rvv/replay.py replays every logged instruction on the
// architectural model.
#include "cacheflex_memmap.h"
#include "cacheflex_runtime.h"
#include "cf_rt.h"
#include "mb_telemetry.h"

extern const cf_abi_stamp_t cf_abi_stamp;
int cf_directed_main(void);   // main() of the test program

void p1_putc(char c) { cf_mb_log_putc(c); }

void p1_puts(const char *s) {
  while (*s) cf_mb_log_putc(*s++);
}

// Bridges in flight at the end write their lines before the shell flushes the L2 (HOST-FLUSH-01); bounded, so a bridge
// that never completes cannot hide the program's exit code.
static void drain_bridges(void) {
  uint64_t status;
  __asm__ volatile("fence rw, rw" ::: "memory");
  for (int i = 0; i < 1 << 20; i++) {
    __asm__ volatile("csrr %0, %1" : "=r"(status) : "i"(CF_CSR_SPM_STATUS));
    if (!(status & CF_SPM_STATUS_PENDING_BRIDGES_MASK)) return;
  }
}

void p1_exit(int code) {
  const uint64_t *h = (const uint64_t *)p1_outbuf;   // magic, bytes used, records (p1_rt.c)
  uint64_t bridges = 0, vector = 0, sum = 0xCBF29CE484222325ull;
  drain_bridges();
  if (h[0] == P1_OUT_MAGIC) {
    const uint8_t *p = p1_outbuf + 64;
    for (uint64_t i = 0; i < h[2]; i++) {   // the operations this program issued and logged
      const p1_rec_t *r = (const p1_rec_t *)p;
      unsigned kind = (r->meta[0] >> 40) & 0xFF;
      if (r->id == CF_REC_OP) bridges += kind == CF_K_CP || kind == CF_K_WB, vector += kind == CF_K_VEC;
      p += 64 + ((r->nbytes + 63u) & ~63u);
    }
    // FNV-1a over 64-bit words: replay.py compares it with the bytes the host downloaded
    for (uint64_t i = 0; i < h[1] / 8; i++) sum = (sum ^ h[i]) * 0x100000001B3ull;
    p1_printf("CFRES {\"kind\":\"summary\",\"prog\":\"directed\",\"checks\":%lu,\"failed\":%lu,\"pass\":%d}\n", p1_check_count,
              p1_fail_count, code == 0 && p1_fail_count == 0);
    p1_printf("[u50] result buffer: bytes=%lu records=%lu fnv64=%lx\n", h[1], h[2], sum);
  }
  cf_mb_publish_telemetry(bridges, vector);
  cf_mb_write32(CF_MB_EXIT_CODE_OFFSET, (uint32_t)code);
  cf_mb_set_state(CF_MB_STATE_DONE);
  for (;;) __asm__ volatile("wfi");
}

int main(void) {
  uint64_t vlenb = cf_vlenb();
  cf_mb_write64(CF_MB_LOG_HEAD_OFFSET, 0);
  cf_mb_write64(CF_MB_LOG_TAIL_OFFSET, 0);
  cf_mb_write32(CF_MB_MAGIC_OFFSET, CF_MB_MAGIC_VALUE);
  cf_mb_write32(CF_MB_VERSION_OFFSET, CF_MB_LAYOUT_VERSION);
  cf_mb_write32(CF_MB_EXIT_CODE_OFFSET, 0);
  cf_mb_write32(CF_MB_HARDWARE_PROFILE_CODE_OFFSET, cf_abi_stamp.hardware_profile_code);
  cf_mb_write32(CF_MB_SPM_ISA_VERSION_OFFSET, cf_abi_stamp.spm_isa_version);
  cf_mb_write32(CF_MB_PROJECT_ABI_VERSION_OFFSET, CF_PROJECT_ABI_VERSION);
  cf_mb_write32(CF_MB_BOOT_MODE_OFFSET, CF_BOOT_MODE_BARE_METAL);
  cf_mb_write32(CF_MB_VLEN_BITS_OFFSET, (uint32_t)vlenb * 8u);
  cf_mb_write32(CF_MB_VLENB_OFFSET, (uint32_t)vlenb);
  if (vlenb * 8u != cf_abi_stamp.vlen_bits) {
    cf_mb_set_state(CF_MB_STATE_MISMATCH);
    for (;;) __asm__ volatile("wfi");
  }
  cf_mb_set_state(CF_MB_STATE_RUNNING);
  return cf_directed_main();   // crt.S passes the result to p1_exit
}
