/*
 * GENERATED FILE - DO NOT EDIT.
 * Source: contracts/interface_registry.json v1.0.0
 * Registry SHA-256: daaf063526516c361f559e159577cf4d26a1a1cd6f299d41ad70dffd18d24772
 * Regenerate: python3 contracts/gen_contracts.py --generate ; verify: --check
 */
#ifndef CACHEFLEX_HOST_REGS_H
#define CACHEFLEX_HOST_REGS_H

#ifndef CF_STATIC_ASSERT
#if defined(__cplusplus)
#define CF_STATIC_ASSERT(c, m) static_assert(c, m)
#else
#define CF_STATIC_ASSERT(c, m) _Static_assert(c, m)
#endif
#endif

/* Host-to-card AXI4-Lite control registers (little-endian, 32-bit word access).
 * Distinct from guest CacheFlex CSRs. Absolute offset = HOST_REG_BASE + offset. */
#define CF_HREG_DEVICE_ID_MAGIC 0x43465535u
#define CF_HREG_ABI_VERSION_VALUE 0x00010000u
#define CF_HREG_APERTURE_BYTES 0x80u

#define CF_HOST_REG_BASE_FLOW_B_CUSTOM_AXI4_LITE 0x0000u
#define CF_HOST_REG_BASE_FLOW_A_AP_CTRL_NONE 0x0000u
#define CF_HOST_REG_BASE_FLOW_A_AP_CTRL_HS 0x0100u
#define CF_HOST_REG_BASE_FLOW_A_AP_CTRL_CHAIN 0x0100u
#define CF_HREG_ADDR(base, off) ((base) + (off))

#define CF_HREG_DEVICE_ID 0x0000u /* RO: magic 0x43465535 ('CFU5') */
#define CF_HREG_ABI_VERSION 0x0004u /* RO: [31:16] major, [15:0] minor (0x00010000) */
#define CF_HREG_CAPABILITIES 0x0008u /* RO: capability bits */
#define CF_HREG_VLEN_BITS 0x000Cu /* RO: architectural VLEN: 128, 256, 512, 1024 or 2048 */
#define CF_HREG_CONTROL 0x0010u /* W1P: write-one-pulse command register */
#define CF_HREG_STATUS 0x0014u /* RO: status bits (DONE and FAULT sticky) */
#define CF_HREG_ERROR_CODE 0x0018u /* RO: last error code */
#define CF_HREG_IRQ_STATUS 0x001Cu /* RW1C: completion / fault interrupt status */
#define CF_HREG_ENTRY_PC_LO 0x0020u /* RW: guest entry PC [31:0] (latched on accepted START) */
#define CF_HREG_ENTRY_PC_HI 0x0024u /* RW: guest entry PC [63:32] */
#define CF_HREG_IMAGE_ADDR_LO 0x0028u /* RW: guest physical image base [31:0] */
#define CF_HREG_IMAGE_ADDR_HI 0x002Cu /* RW: guest physical image base [63:32] */
#define CF_HREG_IMAGE_SIZE_LO 0x0030u /* RW: image byte length [31:0] */
#define CF_HREG_IMAGE_SIZE_HI 0x0034u /* RW: image byte length [63:32] */
#define CF_HREG_RESULT_ADDR_LO 0x0038u /* RW: guest physical result buffer [31:0] */
#define CF_HREG_RESULT_ADDR_HI 0x003Cu /* RW: guest physical result buffer [63:32] */
#define CF_HREG_RESULT_SIZE 0x0040u /* RW: result buffer byte limit (<= 0xFFFFFFFF) */
#define CF_HREG_TIMEOUT_CYCLES 0x0044u /* RW: core-cycle watchdog (0 = disabled, debug only) */
#define CF_HREG_CYCLE_LO 0x0048u /* RO: cycle counter [31:0] (reading _LO latches _HI) */
#define CF_HREG_CYCLE_HI 0x004Cu /* RO: cycle counter [63:32] (latched) */
#define CF_HREG_SPM_READS_LO 0x0050u /* RO: SPM read counter [31:0] (reading _LO latches _HI) */
#define CF_HREG_SPM_READS_HI 0x0054u /* RO: SPM read counter [63:32] (latched) */
#define CF_HREG_SPM_WRITES_LO 0x0058u /* RO: SPM write counter [31:0] (reading _LO latches _HI) */
#define CF_HREG_SPM_WRITES_HI 0x005Cu /* RO: SPM write counter [63:32] (latched) */
#define CF_HREG_HBM_BYTES_LO 0x0060u /* RO: HBM byte counter [31:0] (reading _LO latches _HI) */
#define CF_HREG_HBM_BYTES_HI 0x0064u /* RO: HBM byte counter [63:32] (latched) */
#define CF_HREG_HEARTBEAT 0x0068u /* RO: monotonic forward-progress counter / run state */
#define CF_HREG_FAULT_PC_LO 0x006Cu /* RO: guest faulting PC [31:0] */
#define CF_HREG_FAULT_PC_HI 0x0070u /* RO: guest faulting PC [63:32] */
#define CF_HREG_RUN_ID 0x0074u /* RW: host run token echoed on completion */
#define CF_HREG_RESULT_CHECKSUM 0x0078u /* RO: optional diagnostic CRC32 (never replaces the host oracle) */
#define CF_HREG_RESERVED 0x007Cu /* RO: reads 0, writes ignored */

#define CF_HREG_CAP_RVV (1u << 0)
#define CF_HREG_CAP_CACHEFLEX_SPM (1u << 1)
#define CF_HREG_CAP_HBM (1u << 2)
#define CF_HREG_CAP_COUNTERS (1u << 3)
#define CF_HREG_CAP_GUEST_RESET (1u << 4)
#define CF_HREG_CAP_PRECISE_VECTOR_TRAPS (1u << 5)

#define CF_HREG_CONTROL_START (1u << 0)
#define CF_HREG_CONTROL_HALT (1u << 1)
#define CF_HREG_CONTROL_SOFT_RESET (1u << 2)
#define CF_HREG_CONTROL_CLEAR_DONE_ERROR (1u << 3)

#define CF_HREG_STATUS_BUSY (1u << 0)
#define CF_HREG_STATUS_HALTED (1u << 1)
#define CF_HREG_STATUS_DONE (1u << 2)
#define CF_HREG_STATUS_FAULT (1u << 3)
#define CF_HREG_STATUS_HBM_READY (1u << 4)
#define CF_HREG_STATUS_SPM_ENABLED (1u << 5)

#define CF_HREG_IRQ_DONE_IRQ (1u << 0)
#define CF_HREG_IRQ_FAULT_IRQ (1u << 1)

#define CF_HREG_ERR_OK 0x00u
#define CF_HREG_ERR_ILLEGAL_CMD_STATE 0x01u
#define CF_HREG_ERR_BAD_IMAGE_BOUNDS 0x02u
#define CF_HREG_ERR_HBM_AXI_ERROR 0x03u
#define CF_HREG_ERR_GUEST_TRAP 0x04u
#define CF_HREG_ERR_TIMEOUT 0x05u
#define CF_HREG_ERR_SPM_OWNER_FAULT 0x06u
#define CF_HREG_ERR_OUTPUT_CHECK_FAIL 0x07u
#define CF_HREG_ERR_ABI_VLEN_MISMATCH 0x08u

#endif /* CACHEFLEX_HOST_REGS_H */
