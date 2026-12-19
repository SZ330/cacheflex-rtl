/*
 * u50_mailbox_ext.h - host <-> guest blocks in the reserved tail of the MEM-MAP-1 mailbox header page.
 *
 * The frozen Phase-0 mailbox_layout (contracts/generated/cacheflex_memmap.h, CF_MB_* at 0x00..0x77)
 * is never shifted.  Two optional, self-describing 64-byte blocks live in the reserved tail
 * [0xF80, 0x1000) of the 4 KiB mailbox header page that precedes the guest log ring (owner ruling on
 * U50_FPGA_HOST_SPEC.md section 4, spec clarification SPE-131):
 *
 *   0xF80  guest telemetry  guest -> host: finer SPM bridge / LSQ counters, published before DONE
 *   0xFC0  Linux handoff    host -> guest: verified Linux boot addresses, published before START
 *
 * Offsets inside a block are relative to the block.  Every field is little-endian.  A block whose
 * magic / version does not match is absent.  The host clears both blocks before every START so a
 * stale block from an earlier run is never read.
 */
#ifndef U50_MAILBOX_EXT_H
#define U50_MAILBOX_EXT_H

#define U50_MB_EXT_BASE 0xF80u        /* first byte of the extension area (mailbox-relative) */
#define U50_MB_EXT_BLOCK_BYTES 0x40u
#define U50_MB_HEADER_PAGE_BYTES 0x1000u

/* Guest telemetry (guest -> host). */
#define U50_MB_TELEM_OFFSET 0xF80u
#define U50_MB_TELEM_MAGIC 0x54474643u /* "CFGT" */
#define U50_MB_TELEM_VERSION 1u
#define U50_MB_TELEM_MAGIC_OFF 0x00u       /* u32 */
#define U50_MB_TELEM_VERSION_OFF 0x04u     /* u32 */
#define U50_MB_TELEM_SPM_BRIDGE_OPS 0x08u  /* u64: SPM <-> L2 bridge transfers */
#define U50_MB_TELEM_SPM_LSQ_OPS 0x10u     /* u64: SPM load / store queue operations */

/* Linux boot handoff (host -> guest, CARD-LNX-01: verified guest physical addresses / lengths). */
#define U50_MB_LNX_OFFSET 0xFC0u
#define U50_MB_LNX_MAGIC 0x484C4643u /* "CFLH" */
#define U50_MB_LNX_VERSION 1u
#define U50_MB_LNX_MAGIC_OFF 0x00u        /* u32 */
#define U50_MB_LNX_VERSION_OFF 0x04u      /* u32 */
#define U50_MB_LNX_KERNEL_GPA 0x08u       /* u64: Linux Image (2 MiB aligned) */
#define U50_MB_LNX_DTB_GPA 0x10u          /* u64 */
#define U50_MB_LNX_INITRAMFS_GPA 0x18u    /* u64 */
#define U50_MB_LNX_INITRAMFS_SIZE 0x20u   /* u64: exact byte length */

#endif /* U50_MAILBOX_EXT_H */
