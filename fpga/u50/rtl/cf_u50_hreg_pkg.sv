// GENERATED FILE - DO NOT EDIT.
// Source: contracts/interface_registry.json v1.0.0
// Inputs SHA-256 (host_registers memory_map versions hardware_profiles): e4f70c8ed195571f29ef0f1cb8c40cb8d9c67c79ff1307431f934ef41da20550
// Regenerate: python3 fpga/u50/scripts/gen_hreg_pkg.py --generate ; verify: --check
//
// HREG-MAP-1 host-to-card registers (U50_FPGA_HOST_SPEC.md section 3), MEM-MAP-1 guest DRAM window and
// mailbox layout, ABI version words and hardware_profile_code rule for the U50 shell RTL.
/* verilator lint_off UNUSEDPARAM */
package cf_u50_hreg_pkg;

  localparam int unsigned HREG_APERTURE_BYTES = 128;
  localparam int unsigned HREG_ACCESS_WIDTH_BITS = 32;
  localparam logic [31:0] HREG_DEVICE_ID_MAGIC = 32'h43465535;
  localparam logic [31:0] HREG_ABI_VERSION_VALUE = 32'h00010000;

  // Register offsets relative to HOST_REG_BASE (little endian, 32-bit word access).
  localparam logic [6:0] HREG_DEVICE_ID = 7'h00; // RO: magic 0x43465535 ('CFU5')
  localparam logic [6:0] HREG_ABI_VERSION = 7'h04; // RO: [31:16] major, [15:0] minor (0x00010000)
  localparam logic [6:0] HREG_CAPABILITIES = 7'h08; // RO: capability bits
  localparam logic [6:0] HREG_VLEN_BITS = 7'h0C; // RO: architectural VLEN: 128, 256, 512, 1024 or 2048
  localparam logic [6:0] HREG_CONTROL = 7'h10; // W1P: write-one-pulse command register
  localparam logic [6:0] HREG_STATUS = 7'h14; // RO: status bits (DONE and FAULT sticky)
  localparam logic [6:0] HREG_ERROR_CODE = 7'h18; // RO: last error code
  localparam logic [6:0] HREG_IRQ_STATUS = 7'h1C; // RW1C: completion / fault interrupt status
  localparam logic [6:0] HREG_ENTRY_PC_LO = 7'h20; // RW: guest entry PC [31:0] (latched on accepted START)
  localparam logic [6:0] HREG_ENTRY_PC_HI = 7'h24; // RW: guest entry PC [63:32]
  localparam logic [6:0] HREG_IMAGE_ADDR_LO = 7'h28; // RW: guest physical image base [31:0]
  localparam logic [6:0] HREG_IMAGE_ADDR_HI = 7'h2C; // RW: guest physical image base [63:32]
  localparam logic [6:0] HREG_IMAGE_SIZE_LO = 7'h30; // RW: image byte length [31:0]
  localparam logic [6:0] HREG_IMAGE_SIZE_HI = 7'h34; // RW: image byte length [63:32]
  localparam logic [6:0] HREG_RESULT_ADDR_LO = 7'h38; // RW: guest physical result buffer [31:0]
  localparam logic [6:0] HREG_RESULT_ADDR_HI = 7'h3C; // RW: guest physical result buffer [63:32]
  localparam logic [6:0] HREG_RESULT_SIZE = 7'h40; // RW: result buffer byte limit (<= 0xFFFFFFFF)
  localparam logic [6:0] HREG_TIMEOUT_CYCLES = 7'h44; // RW: core-cycle watchdog (0 = disabled, debug only)
  localparam logic [6:0] HREG_CYCLE_LO = 7'h48; // RO: cycle counter [31:0] (reading _LO latches _HI)
  localparam logic [6:0] HREG_CYCLE_HI = 7'h4C; // RO: cycle counter [63:32] (latched)
  localparam logic [6:0] HREG_SPM_READS_LO = 7'h50; // RO: SPM read counter [31:0] (reading _LO latches _HI)
  localparam logic [6:0] HREG_SPM_READS_HI = 7'h54; // RO: SPM read counter [63:32] (latched)
  localparam logic [6:0] HREG_SPM_WRITES_LO = 7'h58; // RO: SPM write counter [31:0] (reading _LO latches _HI)
  localparam logic [6:0] HREG_SPM_WRITES_HI = 7'h5C; // RO: SPM write counter [63:32] (latched)
  localparam logic [6:0] HREG_HBM_BYTES_LO = 7'h60; // RO: HBM byte counter [31:0] (reading _LO latches _HI)
  localparam logic [6:0] HREG_HBM_BYTES_HI = 7'h64; // RO: HBM byte counter [63:32] (latched)
  localparam logic [6:0] HREG_HEARTBEAT = 7'h68; // RO: monotonic forward-progress counter / run state
  localparam logic [6:0] HREG_FAULT_PC_LO = 7'h6C; // RO: guest faulting PC [31:0]
  localparam logic [6:0] HREG_FAULT_PC_HI = 7'h70; // RO: guest faulting PC [63:32]
  localparam logic [6:0] HREG_RUN_ID = 7'h74; // RW: host run token echoed on completion
  localparam logic [6:0] HREG_RESULT_CHECKSUM = 7'h78; // RO: optional diagnostic CRC32 (never replaces the host oracle)
  localparam logic [6:0] HREG_RESERVED = 7'h7C; // RO: reads 0, writes ignored

  // HOST_REG_BASE per integration flow / XRT control protocol.
  localparam int unsigned HOST_REG_BASE_FLOW_B_CUSTOM_AXI4_LITE = 'h0;
  localparam int unsigned HOST_REG_BASE_FLOW_A_AP_CTRL_NONE = 'h0;
  localparam int unsigned HOST_REG_BASE_FLOW_A_AP_CTRL_HS = 'h100;
  localparam int unsigned HOST_REG_BASE_FLOW_A_AP_CTRL_CHAIN = 'h100;

  // capability_bits (bit positions)
  localparam int unsigned HREG_CAP_RVV = 0;
  localparam int unsigned HREG_CAP_CACHEFLEX_SPM = 1;
  localparam int unsigned HREG_CAP_HBM = 2;
  localparam int unsigned HREG_CAP_COUNTERS = 3;
  localparam int unsigned HREG_CAP_GUEST_RESET = 4;
  localparam int unsigned HREG_CAP_PRECISE_VECTOR_TRAPS = 5;

  // control_bits (bit positions)
  localparam int unsigned HREG_CONTROL_START = 0;
  localparam int unsigned HREG_CONTROL_HALT = 1;
  localparam int unsigned HREG_CONTROL_SOFT_RESET = 2;
  localparam int unsigned HREG_CONTROL_CLEAR_DONE_ERROR = 3;

  // status_bits (bit positions)
  localparam int unsigned HREG_STATUS_BUSY = 0;
  localparam int unsigned HREG_STATUS_HALTED = 1;
  localparam int unsigned HREG_STATUS_DONE = 2;
  localparam int unsigned HREG_STATUS_FAULT = 3;
  localparam int unsigned HREG_STATUS_HBM_READY = 4;
  localparam int unsigned HREG_STATUS_SPM_ENABLED = 5;

  // irq_bits (bit positions)
  localparam int unsigned HREG_IRQ_DONE_IRQ = 0;
  localparam int unsigned HREG_IRQ_FAULT_IRQ = 1;

  // ERROR_CODE values
  localparam logic [7:0] HREG_ERR_OK = 8'h00;
  localparam logic [7:0] HREG_ERR_ILLEGAL_CMD_STATE = 8'h01;
  localparam logic [7:0] HREG_ERR_BAD_IMAGE_BOUNDS = 8'h02;
  localparam logic [7:0] HREG_ERR_HBM_AXI_ERROR = 8'h03;
  localparam logic [7:0] HREG_ERR_GUEST_TRAP = 8'h04;
  localparam logic [7:0] HREG_ERR_TIMEOUT = 8'h05;
  localparam logic [7:0] HREG_ERR_SPM_OWNER_FAULT = 8'h06;
  localparam logic [7:0] HREG_ERR_OUTPUT_CHECK_FAIL = 8'h07;
  localparam logic [7:0] HREG_ERR_ABI_VLEN_MISMATCH = 8'h08;

  // MEM-MAP-1 guest physical windows
  localparam logic [63:0] MM_DRAM_BASE = 64'h0000000080000000;
  localparam logic [63:0] MM_DRAM_LIMIT = 64'h00000000FFFFFFFF;
  localparam logic [63:0] MM_DRAM_SIZE_FPGA_HARDWARE_EMULATION = 64'h0000000010000000;
  localparam logic [63:0] MM_DRAM_SIZE_RTL_SIM = 64'h0000000010000000;
  localparam logic [63:0] MM_DRAM_SIZE_U50_BOARD = 64'h0000000080000000;
  localparam logic [63:0] MM_BOOT_LOW_BASE = 64'h0000000000000000;
  localparam logic [63:0] MM_BOOT_LOW_LIMIT = 64'h00000000000FFFFF;
  localparam logic [63:0] MM_MMIO_BASE = 64'h0000000002000000;
  localparam logic [63:0] MM_MMIO_LIMIT = 64'h000000005FFFFFFF;
  localparam logic [63:0] MM_MAILBOX_BASE = 64'h000000008FF00000;

  // Mailbox layout (byte offsets from MM_MAILBOX_BASE)
  localparam int unsigned MB_MAGIC_OFFSET = 'h00; // u32
  localparam logic [31:0] MB_MAGIC_VALUE = 32'h424D4643;
  localparam int unsigned MB_VERSION_OFFSET = 'h04; // u32
  localparam int unsigned MB_STATE_OFFSET = 'h08; // u32
  localparam int unsigned MB_EXIT_CODE_OFFSET = 'h0C; // u32
  localparam int unsigned MB_VLEN_BITS_OFFSET = 'h10; // u32
  localparam int unsigned MB_VLENB_OFFSET = 'h14; // u32
  localparam int unsigned MB_HARDWARE_PROFILE_CODE_OFFSET = 'h18; // u32
  localparam int unsigned MB_SPM_ISA_VERSION_OFFSET = 'h1C; // u32
  localparam int unsigned MB_PROJECT_ABI_VERSION_OFFSET = 'h20; // u32
  localparam int unsigned MB_BOOT_MODE_OFFSET = 'h24; // u32
  localparam int unsigned MB_MCAUSE_OFFSET = 'h28; // u64
  localparam int unsigned MB_MEPC_OFFSET = 'h30; // u64
  localparam int unsigned MB_MTVAL_OFFSET = 'h38; // u64
  localparam int unsigned MB_VL_OFFSET = 'h40; // u64
  localparam int unsigned MB_VTYPE_OFFSET = 'h48; // u64
  localparam int unsigned MB_VSTART_OFFSET = 'h50; // u64
  localparam int unsigned MB_SPM_CTL_OFFSET = 'h58; // u64
  localparam int unsigned MB_PENDING_BRIDGES_OFFSET = 'h60; // u64
  localparam int unsigned MB_LOG_HEAD_OFFSET = 'h68; // u64
  localparam int unsigned MB_LOG_TAIL_OFFSET = 'h70; // u64
  localparam logic [31:0] MB_STATE_RESET = 32'd0;
  localparam logic [31:0] MB_STATE_RUNNING = 32'd1;
  localparam logic [31:0] MB_STATE_DONE = 32'd2;
  localparam logic [31:0] MB_STATE_TRAPPED = 32'd3;
  localparam logic [31:0] MB_STATE_MISMATCH = 32'd4;
  localparam logic [31:0] BOOT_MODE_BARE_METAL = 32'd0;
  localparam logic [31:0] BOOT_MODE_LINUX_BL = 32'd1;
  localparam logic [31:0] BOOT_MODE_LINUX_CF_DISABLED = 32'd2;
  localparam logic [31:0] BOOT_MODE_LINUX_CF_ENABLED = 32'd3;

  localparam logic [31:0] PROJECT_ABI_VERSION = 32'h00010000;
  localparam logic [31:0] SPM_ISA_VERSION = 32'h00000100;

  // hardware_profile_code = (mode << 8) | log2(vlen_bits) with mode BL = 1, CF = 2
  localparam int unsigned PROFILE_MODE_BL = 1;
  localparam int unsigned PROFILE_MODE_CF = 2;

  function automatic logic [31:0] profile_code(input int unsigned vlen_bits, input bit cf);
    return ((cf ? 32'(PROFILE_MODE_CF) : 32'(PROFILE_MODE_BL)) << 8) | 32'($clog2(vlen_bits));
  endfunction

  function automatic bit vlen_bits_legal(input int unsigned vlen_bits);
    return vlen_bits == 128 || vlen_bits == 256 || vlen_bits == 512 || vlen_bits == 1024 || vlen_bits == 2048;
  endfunction

endpackage
/* verilator lint_on UNUSEDPARAM */
