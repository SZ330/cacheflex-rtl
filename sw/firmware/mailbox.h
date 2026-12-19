/*
 * mailbox.h - host-visible bare-metal mailbox (FW-001..008, SW-001..004).
 *
 * Layout, states and boot modes come from contracts/generated/cacheflex_memmap.h (MEM-MAP-1): a
 * 4 KiB mailbox at CF_MM_MAILBOX_BASE followed by the guest log ring.  The host reads it after
 * DONE/TRAPPED/MISMATCH; nothing here assumes a UART or disk (U50 board runs, SW-001..004).
 */
#ifndef CF_MAILBOX_H
#define CF_MAILBOX_H

#include <stdint.h>

#include "cacheflex_memmap.h"

/* Mailbox record version written at CF_MB_VERSION_OFFSET (this firmware's layout revision). */
#define CF_MB_LAYOUT_VERSION 1u
/* Guest log ring: bytes [CF_MB_LOG_RING_OFFSET, CF_MM_MAILBOX_SIZE) of the MAILBOX region;
 * log_head/log_tail are byte counters (monotonic), the ring index is counter % ring size. */
#define CF_MB_LOG_RING_OFFSET 0x1000u
#define CF_MB_LOG_RING_BYTES ((uint32_t)(CF_MM_MAILBOX_SIZE - CF_MB_LOG_RING_OFFSET))

#define CF_MB_PTR32(off) ((volatile uint32_t *)(uintptr_t)(CF_MM_MAILBOX_BASE + (off)))
#define CF_MB_PTR64(off) ((volatile uint64_t *)(uintptr_t)(CF_MM_MAILBOX_BASE + (off)))

static inline void cf_mb_write32(uint32_t off, uint32_t v) { *CF_MB_PTR32(off) = v; }
static inline void cf_mb_write64(uint32_t off, uint64_t v) { *CF_MB_PTR64(off) = v; }
static inline uint32_t cf_mb_read32(uint32_t off) { return *CF_MB_PTR32(off); }
static inline uint64_t cf_mb_read64(uint32_t off) { return *CF_MB_PTR64(off); }

static inline void cf_mb_set_state(uint32_t state) {
  __asm__ volatile("fence rw, rw" ::: "memory");
  cf_mb_write32(CF_MB_STATE_OFFSET, state);
  __asm__ volatile("fence rw, rw" ::: "memory");
}

static inline void cf_mb_log_putc(char ch) {
  uint64_t tail = cf_mb_read64(CF_MB_LOG_TAIL_OFFSET);
  volatile char *ring = (volatile char *)(uintptr_t)(CF_MM_MAILBOX_BASE + CF_MB_LOG_RING_OFFSET);
  ring[tail % CF_MB_LOG_RING_BYTES] = ch;
  tail++;
  if (tail - cf_mb_read64(CF_MB_LOG_HEAD_OFFSET) > CF_MB_LOG_RING_BYTES)
    cf_mb_write64(CF_MB_LOG_HEAD_OFFSET, tail - CF_MB_LOG_RING_BYTES); /* overwrite oldest */
  cf_mb_write64(CF_MB_LOG_TAIL_OFFSET, tail);
}

#endif /* CF_MAILBOX_H */
