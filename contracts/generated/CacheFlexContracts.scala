// GENERATED FILE - DO NOT EDIT.
// Source: contracts/interface_registry.json v1.0.0
// Registry SHA-256: a393be5a29a69f0bf2fa608fd69895d4b0a6a06c3f99f9bdbb29bab5f8723745
// Regenerate: python3 contracts/gen_contracts.py --generate ; verify: --check
package cacheflex.contracts

/** Frozen Phase-0 CacheFlex constants (pure Scala; wrap *Bitpat strings with chisel3.util.BitPat). */
object CacheFlexContracts {
  val RegistryVersion: String = "1.0.0"
  val RegistrySha256: String = "a393be5a29a69f0bf2fa608fd69895d4b0a6a06c3f99f9bdbb29bab5f8723745"
  val ProjectAbiVersion: Long = 0x00010000L
  val SpmIsaVersion: Int = 0x0100

  object Opcodes {
    val Custom0: Int = 0x0B
    val Custom1: Int = 0x2B
  }

  object Insn {
    // spm_config rs1, rs2 (custom-1, privilege S)
    val SPM_CONFIG_MATCH: Long = 0x0000002BL
    val SPM_CONFIG_MASK: Long = 0xFE007FFFL
    val SPM_CONFIG_FUNCT3: Int = 0x0
    val SPM_CONFIG_BITPAT: String = "b0000000??????????000000000101011"
    val SPM_CONFIG_PRIVILEGED: Boolean = true
    // spm_allocate rd, rs1 (custom-1, privilege S)
    val SPM_ALLOCATE_MATCH: Long = 0x0000102BL
    val SPM_ALLOCATE_MASK: Long = 0xFFF0707FL
    val SPM_ALLOCATE_FUNCT3: Int = 0x1
    val SPM_ALLOCATE_BITPAT: String = "b000000000000?????001?????0101011"
    val SPM_ALLOCATE_PRIVILEGED: Boolean = true
    // spm_deallocate rd, rs1 (custom-1, privilege S)
    val SPM_DEALLOCATE_MATCH: Long = 0x0000202BL
    val SPM_DEALLOCATE_MASK: Long = 0xFFF0707FL
    val SPM_DEALLOCATE_FUNCT3: Int = 0x2
    val SPM_DEALLOCATE_BITPAT: String = "b000000000000?????010?????0101011"
    val SPM_DEALLOCATE_PRIVILEGED: Boolean = true
    // spm_ld vd, (rs1)[, v0.t] (custom-0, privilege U)
    val SPM_LD_MATCH: Long = 0x0000000BL
    val SPM_LD_MASK: Long = 0xFDF0707FL
    val SPM_LD_FUNCT3: Int = 0x0
    val SPM_LD_BITPAT: String = "b000000?00000?????000?????0001011"
    val SPM_LD_PRIVILEGED: Boolean = false
    // spm_st vs3, (rs1)[, v0.t] (custom-0, privilege U)
    val SPM_ST_MATCH: Long = 0x0000100BL
    val SPM_ST_MASK: Long = 0xFDF0707FL
    val SPM_ST_FUNCT3: Int = 0x1
    val SPM_ST_BITPAT: String = "b000000?00000?????001?????0001011"
    val SPM_ST_PRIVILEGED: Boolean = false
    // spm_cp rs1, rs2 (custom-0, privilege U)
    val SPM_CP_MATCH: Long = 0x0000200BL
    val SPM_CP_MASK: Long = 0xFE007FFFL
    val SPM_CP_FUNCT3: Int = 0x2
    val SPM_CP_BITPAT: String = "b0000000??????????010000000001011"
    val SPM_CP_PRIVILEGED: Boolean = false
    // spm_wb rs1, rs2 (custom-0, privilege U)
    val SPM_WB_MATCH: Long = 0x0000300BL
    val SPM_WB_MASK: Long = 0xFE007FFFL
    val SPM_WB_FUNCT3: Int = 0x3
    val SPM_WB_BITPAT: String = "b0000000??????????011000000001011"
    val SPM_WB_PRIVILEGED: Boolean = false
    val All: Seq[(String, Long, Long)] = Seq(
      ("spm_config", SPM_CONFIG_MATCH, SPM_CONFIG_MASK),
      ("spm_allocate", SPM_ALLOCATE_MATCH, SPM_ALLOCATE_MASK),
      ("spm_deallocate", SPM_DEALLOCATE_MATCH, SPM_DEALLOCATE_MASK),
      ("spm_ld", SPM_LD_MATCH, SPM_LD_MASK),
      ("spm_st", SPM_ST_MATCH, SPM_ST_MASK),
      ("spm_cp", SPM_CP_MATCH, SPM_CP_MASK),
      ("spm_wb", SPM_WB_MATCH, SPM_WB_MASK)
    )
  }

  object Csr {
    val SPM_CTL: Int = 0x5C0
    val SPM_BASE: Int = 0x5C1
    val SPM_BOUND: Int = 0x5C2
    val SPM_BACKING_PTR: Int = 0x5C3
    val SPM_STATUS: Int = 0x5C4
    val SPM_CTL_ENABLE_LSB: Int = 0
    val SPM_CTL_ENABLE_WIDTH: Int = 1
    val SPM_CTL_ACTIVE_WAYS_LSB: Int = 1
    val SPM_CTL_ACTIVE_WAYS_WIDTH: Int = 8
    val SPM_CTL_PRESERVE_DEFAULT_LSB: Int = 9
    val SPM_CTL_PRESERVE_DEFAULT_WIDTH: Int = 1
    val SPM_CTL_RESERVED0_LSB: Int = 10
    val SPM_CTL_RESERVED0_WIDTH: Int = 6
    val SPM_CTL_OWNER_ID_LSB: Int = 16
    val SPM_CTL_OWNER_ID_WIDTH: Int = 16
    val SPM_CTL_FAULTS_LSB: Int = 32
    val SPM_CTL_FAULTS_WIDTH: Int = 8
    val SPM_CTL_RESERVED1_LSB: Int = 40
    val SPM_CTL_RESERVED1_WIDTH: Int = 24
    val SPM_BASE_BASE_LSB: Int = 0
    val SPM_BASE_BASE_WIDTH: Int = 64
    val SPM_BASE_ALIGN_BYTES: Int = 64
    val SPM_BOUND_BOUND_LSB: Int = 0
    val SPM_BOUND_BOUND_WIDTH: Int = 64
    val SPM_BOUND_ALIGN_BYTES: Int = 64
    val SPM_BACKING_PTR_PTR_LSB: Int = 0
    val SPM_BACKING_PTR_PTR_WIDTH: Int = 64
    val SPM_BACKING_PTR_ALIGN_BYTES: Int = 4096
    val SPM_STATUS_VLENB_LSB: Int = 0
    val SPM_STATUS_VLENB_WIDTH: Int = 16
    val SPM_STATUS_MAX_WAYS_LSB: Int = 16
    val SPM_STATUS_MAX_WAYS_WIDTH: Int = 8
    val SPM_STATUS_ACTIVE_WAYS_LSB: Int = 24
    val SPM_STATUS_ACTIVE_WAYS_WIDTH: Int = 8
    val SPM_STATUS_PENDING_BRIDGES_LSB: Int = 32
    val SPM_STATUS_PENDING_BRIDGES_WIDTH: Int = 8
    val SPM_STATUS_ISA_VER_LSB: Int = 40
    val SPM_STATUS_ISA_VER_WIDTH: Int = 16
    val SPM_STATUS_NUM_SETS_LOG2_LSB: Int = 56
    val SPM_STATUS_NUM_SETS_LOG2_WIDTH: Int = 8
    val SPM_STATUS_MAX_WAYS_VALUE: Int = 8
    val SPM_STATUS_ISA_VER_VALUE: Int = 0x0100
    val SPM_STATUS_NUM_SETS_LOG2_VALUE: Int = 10
  }

  object SpmFault {
    val Cause: Int = 24
    val BOUNDS: Int = 0x01
    val ALIGN: Int = 0x02
    val OWNER_DISABLED: Int = 0x03
    val ILLEGAL_BITMAP_SELECTOR: Int = 0x04
    val BACKING_PMP_WRAP: Int = 0x05
    val BUS_DENIED_CORRUPT: Int = 0x06
    val CAPACITY_BUSY: Int = 0x07
    val BRIDGE_XLATE: Int = 0x08
    val OP_SPM_CONFIG: Int = 0
    val OP_SPM_ALLOCATE: Int = 1
    val OP_SPM_DEALLOCATE: Int = 2
    val OP_SPM_LD: Int = 3
    val OP_SPM_ST: Int = 4
    val OP_SPM_CP: Int = 5
    val OP_SPM_WB: Int = 6
    val TVAL_SUBCODE_LSB: Int = 56
    val TVAL_SUBCODE_WIDTH: Int = 8
    val TVAL_OP_ID_LSB: Int = 52
    val TVAL_OP_ID_WIDTH: Int = 4
    val TVAL_RESERVED_LSB: Int = 48
    val TVAL_RESERVED_WIDTH: Int = 4
    val TVAL_OPERAND_LSB: Int = 0
    val TVAL_OPERAND_WIDTH: Int = 48
  }

  object WayOperand {
    val WAYS_LSB: Int = 0
    val WAYS_WIDTH: Int = 8
    val PRESERVE_LSB: Int = 8
    val PRESERVE_WIDTH: Int = 1
    val RESERVED_LSB: Int = 9
    val RESERVED_WIDTH: Int = 55
  }

  object Spm {
    val L2Bytes: Int = 524288
    val L2Ways: Int = 8
    val LineBytes: Int = 64
    val Sets: Int = 1024
    val WayBytes: Int = 65536
    val Log2WayBytes: Int = 16
    val SlotBytes: Int = 64
    val SlotsTotal: Int = 8192
    val MinNormalWays: Int = 1
    val MaxSpmWays: Int = 7
    val BridgeBytes: Int = 64
  }

  final case class HwProfile(order: Int, id: String, mode: String, vlenBits: Int, vlenb: Int, code: Int,
                             category: String, suppliedReferenceConfig: String)

  object Profiles {
    val All: Seq[HwProfile] = Seq(
      HwProfile(1, "OcelotReference128", "BL", 128, 16, 0x0107, "diagnostic_bringup", "SmallBobcatV128Config"),
      HwProfile(2, "U50CacheFlexVLEN128", "CF", 128, 16, 0x0207, "diagnostic_bringup", "SmallBobcatV128Config"),
      HwProfile(3, "OcelotReference256", "BL", 256, 32, 0x0108, "diagnostic_bringup", "SmallBobcatConfig"),
      HwProfile(4, "U50CacheFlexVLEN256", "CF", 256, 32, 0x0208, "diagnostic_bringup", "SmallBobcatConfig"),
      HwProfile(5, "U50CacheBaselineVLEN512", "BL", 512, 64, 0x0109, "research_target", "SmallBobcatV512Config"),
      HwProfile(6, "U50CacheFlexVLEN512", "CF", 512, 64, 0x0209, "research_target", "SmallBobcatV512Config"),
      HwProfile(7, "U50CacheBaselineVLEN1024", "BL", 1024, 128, 0x010A, "research_target", "SmallBobcatV1024Config"),
      HwProfile(8, "U50CacheFlexVLEN1024", "CF", 1024, 128, 0x020A, "research_target", "SmallBobcatV1024Config"),
      HwProfile(9, "U50CacheBaselineVLEN2048", "BL", 2048, 256, 0x010B, "research_target", "SmallBobcatV2048Config"),
      HwProfile(10, "U50CacheFlexVLEN2048", "CF", 2048, 256, 0x020B, "research_target", "SmallBobcatV2048Config")
    )
    def byId(id: String): HwProfile = All.find(_.id == id).get
  }

  object HostRegs {
    val DeviceId: Long = 0x43465535L
    val AbiVersion: Long = 0x00010000L
    val DEVICE_ID: Int = 0x0000
    val ABI_VERSION: Int = 0x0004
    val CAPABILITIES: Int = 0x0008
    val VLEN_BITS: Int = 0x000C
    val CONTROL: Int = 0x0010
    val STATUS: Int = 0x0014
    val ERROR_CODE: Int = 0x0018
    val IRQ_STATUS: Int = 0x001C
    val ENTRY_PC_LO: Int = 0x0020
    val ENTRY_PC_HI: Int = 0x0024
    val IMAGE_ADDR_LO: Int = 0x0028
    val IMAGE_ADDR_HI: Int = 0x002C
    val IMAGE_SIZE_LO: Int = 0x0030
    val IMAGE_SIZE_HI: Int = 0x0034
    val RESULT_ADDR_LO: Int = 0x0038
    val RESULT_ADDR_HI: Int = 0x003C
    val RESULT_SIZE: Int = 0x0040
    val TIMEOUT_CYCLES: Int = 0x0044
    val CYCLE_LO: Int = 0x0048
    val CYCLE_HI: Int = 0x004C
    val SPM_READS_LO: Int = 0x0050
    val SPM_READS_HI: Int = 0x0054
    val SPM_WRITES_LO: Int = 0x0058
    val SPM_WRITES_HI: Int = 0x005C
    val HBM_BYTES_LO: Int = 0x0060
    val HBM_BYTES_HI: Int = 0x0064
    val HEARTBEAT: Int = 0x0068
    val FAULT_PC_LO: Int = 0x006C
    val FAULT_PC_HI: Int = 0x0070
    val RUN_ID: Int = 0x0074
    val RESULT_CHECKSUM: Int = 0x0078
    val RESERVED: Int = 0x007C
    val BASE_FLOW_B_CUSTOM_AXI4_LITE: Int = 0x0000
    val BASE_FLOW_A_AP_CTRL_NONE: Int = 0x0000
    val BASE_FLOW_A_AP_CTRL_HS: Int = 0x0100
    val BASE_FLOW_A_AP_CTRL_CHAIN: Int = 0x0100
    val CAP_RVV_BIT: Int = 0
    val CAP_CACHEFLEX_SPM_BIT: Int = 1
    val CAP_HBM_BIT: Int = 2
    val CAP_COUNTERS_BIT: Int = 3
    val CAP_GUEST_RESET_BIT: Int = 4
    val CAP_PRECISE_VECTOR_TRAPS_BIT: Int = 5
    val CONTROL_START_BIT: Int = 0
    val CONTROL_HALT_BIT: Int = 1
    val CONTROL_SOFT_RESET_BIT: Int = 2
    val CONTROL_CLEAR_DONE_ERROR_BIT: Int = 3
    val STATUS_BUSY_BIT: Int = 0
    val STATUS_HALTED_BIT: Int = 1
    val STATUS_DONE_BIT: Int = 2
    val STATUS_FAULT_BIT: Int = 3
    val STATUS_HBM_READY_BIT: Int = 4
    val STATUS_SPM_ENABLED_BIT: Int = 5
    val IRQ_DONE_IRQ_BIT: Int = 0
    val IRQ_FAULT_IRQ_BIT: Int = 1
    val ERR_OK: Int = 0x00
    val ERR_ILLEGAL_CMD_STATE: Int = 0x01
    val ERR_BAD_IMAGE_BOUNDS: Int = 0x02
    val ERR_HBM_AXI_ERROR: Int = 0x03
    val ERR_GUEST_TRAP: Int = 0x04
    val ERR_TIMEOUT: Int = 0x05
    val ERR_SPM_OWNER_FAULT: Int = 0x06
    val ERR_OUTPUT_CHECK_FAIL: Int = 0x07
    val ERR_ABI_VLEN_MISMATCH: Int = 0x08
  }

  object MemMap {
    val DEBUG_BASE: Long = 0x00000000L
    val DEBUG_SIZE: Long = 0x00001000L
    val ERROR_DEVICE_BASE: Long = 0x00003000L
    val ERROR_DEVICE_SIZE: Long = 0x00001000L
    val BOOT_ADDR_REG_BASE: Long = 0x00004000L
    val BOOT_ADDR_REG_SIZE: Long = 0x00001000L
    val BOOTROM_BASE: Long = 0x00010000L
    val BOOTROM_SIZE: Long = 0x00010000L
    val SERIAL_TL_ROM_BASE: Long = 0x00020000L
    val SERIAL_TL_ROM_SIZE: Long = 0x00010000L
    val CLINT_BASE: Long = 0x02000000L
    val CLINT_SIZE: Long = 0x00010000L
    val L2_CTRL_BASE: Long = 0x02010000L
    val L2_CTRL_SIZE: Long = 0x00001000L
    val PLIC_BASE: Long = 0x0C000000L
    val PLIC_SIZE: Long = 0x04000000L
    val UART0_BASE: Long = 0x54000000L
    val UART0_SIZE: Long = 0x00001000L
    val DRAM_BASE: Long = 0x80000000L
    val DRAM_SIZE: Long = 0x80000000L
    val LOAD_REGION_BASE: Long = 0x80000000L
    val LOAD_REGION_SIZE: Long = 0x0E000000L
    val LINUX_OPENSBI_BASE: Long = 0x80000000L
    val LINUX_OPENSBI_SIZE: Long = 0x00200000L
    val LINUX_KERNEL_BASE: Long = 0x80200000L
    val LINUX_KERNEL_SIZE: Long = 0x03E00000L
    val LINUX_INITRAMFS_BASE: Long = 0x84000000L
    val LINUX_INITRAMFS_SIZE: Long = 0x04000000L
    val LINUX_DTB_BASE: Long = 0x88000000L
    val LINUX_DTB_SIZE: Long = 0x00010000L
    val CF_SPILL_BACKING_BASE: Long = 0x8E000000L
    val CF_SPILL_BACKING_SIZE: Long = 0x01000000L
    val HOST_SHARED_BASE: Long = 0x8F000000L
    val HOST_SHARED_SIZE: Long = 0x00EFF000L
    val RUN_PARAMS_BASE: Long = 0x8FEFF000L
    val RUN_PARAMS_SIZE: Long = 0x00001000L
    val MAILBOX_BASE: Long = 0x8FF00000L
    val MAILBOX_SIZE: Long = 0x00100000L
    val EXTENDED_RAM_BASE: Long = 0x90000000L
    val EXTENDED_RAM_SIZE: Long = 0x70000000L
  }
}
