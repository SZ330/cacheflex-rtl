//******************************************************************************
// CacheFlex (hw/cacheflex overlay): BOOM-side CacheFlex unit.
//------------------------------------------------------------------------------
// * architectural SPM CSRs (spm_ctl/base/bound/backing_ptr/status, 0x5C0-0x5C4): live state, read data and write
//   semantics (ENABLE/PRESERVE_DEFAULT/OWNER_ID RW, ACTIVE_WAYS RO, FAULTS W1C + hardware-set on spm_fault,
//   base/bound [5:0] WARL 0, spm_status RO);
// * the scalar SPM ops (uopCFX: spm_config, spm_allocate, spm_deallocate, spm_cp, spm_wb). They are unique
//   (dispatched into an empty ROB with a drained STQ), so each is the oldest instruction while the CfUnit runs it,
//   every fault is precise and state changes only on success (spm_deallocate's spill keeps the committed prefix by
//   design). The management ops also hold younger dispatch until they commit; a bridge does not (O-09): younger
//   instructions execute meanwhile, younger vector/SPM memory ops wait behind it at the PNR (uopCFX is unsafe until
//   completion), and an spm_wb's install replays younger loads of its destination line that already executed
//   (wbInstall -> LSU). A bridge completes (installation done) before it retires, so no retired-but-pending bridge
//   record ever exists: fences / CSR accesses / context switches are unique and find PENDING_BRIDGES = 0;
// * a private Sv39 TLB (PTW port core.io.ptw_tlb) with PMP/PMA for the bridges and the 4 KiB spill page checks;
// * the single master of the core <-> L2 SPM sideband (sifive.blocks.inclusivecache.CacheFlexSpm), shared with the
//   SPM vector path of the OVI wrapper (spm_ld/spm_st).
// All architectural constants come from the registry-generated cacheflex.contracts.CacheFlexContracts.
//------------------------------------------------------------------------------
package boom.cacheflex

import chisel3._
import chisel3.util._
import chisel3.util.experimental.BoringUtils

import org.chipsalliance.cde.config.Parameters
import freechips.rocketchip.rocket._
import freechips.rocketchip.tilelink.TLEdgeOut
import freechips.rocketchip.util._

import sifive.blocks.inclusivecache.{CacheFlexSpm, SpmSideReq, SpmSideResp}
import _root_.cacheflex.contracts.CacheFlexContracts

import boom.common._
import boom.exu.{FuncUnitReq, ExeUnitResp}

object CF {
  val Csr   = CacheFlexContracts.Csr
  val Fault = CacheFlexContracts.SpmFault
  val Spm   = CacheFlexContracts.Spm
  val Insn  = CacheFlexContracts.Insn
  val WayOp = CacheFlexContracts.WayOperand
  val MemMap = CacheFlexContracts.MemMap

  /** spm_fault tval: SUBCODE[63:56] | OP_ID[55:52] | RESERVED[51:48] = 0 | OPERAND[47:0] */
  def tval(sub: UInt, op: UInt, operand: UInt): UInt =
    (sub.pad(64) << Fault.TVAL_SUBCODE_LSB)(63, 0) |
    (op.pad(64) << Fault.TVAL_OP_ID_LSB)(63, 0) |
    operand(Fault.TVAL_OPERAND_LSB + Fault.TVAL_OPERAND_WIDTH - 1, Fault.TVAL_OPERAND_LSB)

  def field(v: UInt, lsb: Int, width: Int): UInt = v(lsb + width - 1, lsb)
}

/** SPM configuration seen by the vector path (snapshot of the CSRs; they only change while no SPM op is in flight). */
class CfState extends Bundle {
  val enable     = Bool()
  val activeWays = UInt(CF.Spm.L2Ways.W)
  val owner      = UInt(CF.Csr.SPM_CTL_OWNER_ID_WIDTH.W)
  val base       = UInt(64.W)
  val bound      = UInt(64.W)
}

/** OVI-wrapper side of the SPM vector port (requests are full-line sideband operations; owner is filled in here). */
class SpmVecIO extends Bundle {
  val req   = Decoupled(new SpmSideReq)
  val resp  = Flipped(Valid(new SpmSideResp))
  val state = Input(new CfState)
  val busy  = Output(Bool())   // an spm_ld/spm_st is between issue and memop_sync_end
  val ldDone = Output(Bool())  // pulses: completed spm_ld/spm_st with >= 1 active element, spm_ld/st fault
  val stDone = Output(Bool())
  val fault  = Output(Bool())
}

class CfUnitIO(implicit p: Parameters) extends BoomBundle {
  val req       = Flipped(Valid(new FuncUnitReq(xLen)))   // uopCFX from the CSR issue port (operands read)
  val wb        = Decoupled(new ExeUnitResp(xLen))         // completion (+ rd) through the long-latency wb arbiter
  val xcpt      = Valid(new boom.exu.Exception)            // spm_fault (cause 24) of the uop in flight
  val xcpt_tval = Output(UInt(xLen.W))                     // its full 64-bit tval word
  val flush     = Input(Bool())

  val csr_addr  = Input(UInt(CSR.ADDRSZ.W))                 // CSR read/write port of the CSR unit writeback
  val csr_cmd   = Input(UInt(CSR.SZ.W))
  val csr_wdata = Input(UInt(xLen.W))
  val csr_hit   = Output(Bool())
  val csr_rdata = Output(UInt(xLen.W))
  val trap      = Flipped(Valid(UInt(xLen.W)))              // an spm_fault trap was taken (bits = tval): set FAULTS

  val status    = Input(new MStatus)
  val ptbr      = Input(new PTBR)
  val sfence    = Flipped(Valid(new SFenceReq))
  val ptw       = new TLBPTWIO

  val vec       = Flipped(new SpmVecIO)
  val busy      = Output(Bool())                           // CF op or SPM sideband transaction in flight

  val wbInstall = Valid(UInt(paddrBits.W))                 // an spm_wb's coherent line write completed (to the LSU)
  val ldReplay  = Input(Bool())                            // ... and the LSU replayed younger loads of that line
  val ldWb      = Input(Bool())                            // a load wrote back (counted while a bridge is in flight)
}

class CfUnit(implicit p: Parameters, edge: TLEdgeOut) extends BoomModule
  with freechips.rocketchip.rocket.constants.MemoryOpConstants
{
  val io = IO(new CfUnitIO)
  import CF._

  require(xLen == 64, "CacheFlex is RV64 only")
  val ways      = Spm.L2Ways
  val lineBytes = Spm.LineBytes
  val lgLine    = log2Ceil(lineBytes)
  val lgWay     = Spm.Log2WayBytes
  val lgPage    = log2Ceil(CF.Csr.SPM_BACKING_PTR_ALIGN_BYTES)
  val vlenb     = vLen / 8

  // ------------------------------------------------------------------ architectural CSR state
  val enable   = RegInit(false.B)
  val preserve = RegInit(false.B)
  val owner    = RegInit(0.U(Csr.SPM_CTL_OWNER_ID_WIDTH.W))
  val faults   = RegInit(0.U(Csr.SPM_CTL_FAULTS_WIDTH.W))
  val active   = RegInit(0.U(ways.W))
  val base     = RegInit(0.U(64.W))
  val bound    = RegInit(0.U(64.W))
  val backing  = RegInit(0.U(64.W))

  // bridges in flight (issued, not yet completed); bridges complete before they retire, so a CSR read (unique: it
  // dispatches into an empty ROB) always finds 0
  val pendingBridges = Wire(UInt(8.W))

  val ctlValue = (enable.asUInt << Csr.SPM_CTL_ENABLE_LSB) |
                 (active << Csr.SPM_CTL_ACTIVE_WAYS_LSB) |
                 (preserve.asUInt << Csr.SPM_CTL_PRESERVE_DEFAULT_LSB) |
                 (owner << Csr.SPM_CTL_OWNER_ID_LSB) |
                 (faults.pad(64) << Csr.SPM_CTL_FAULTS_LSB)
  val statusValue = (vlenb.U(64.W) << Csr.SPM_STATUS_VLENB_LSB) |
                    (Csr.SPM_STATUS_MAX_WAYS_VALUE.U(64.W) << Csr.SPM_STATUS_MAX_WAYS_LSB) |
                    (active.pad(64) << Csr.SPM_STATUS_ACTIVE_WAYS_LSB) |
                    (pendingBridges.pad(64) << Csr.SPM_STATUS_PENDING_BRIDGES_LSB) |
                    (Csr.SPM_STATUS_ISA_VER_VALUE.U(64.W) << Csr.SPM_STATUS_ISA_VER_LSB) |
                    (Csr.SPM_STATUS_NUM_SETS_LOG2_VALUE.U(64.W) << Csr.SPM_STATUS_NUM_SETS_LOG2_LSB)

  val csrSel = io.csr_addr - Csr.SPM_CTL.U
  io.csr_hit := io.csr_addr >= Csr.SPM_CTL.U && io.csr_addr <= Csr.SPM_STATUS.U
  io.csr_rdata := MuxLookup(csrSel, statusValue, Seq(
    0.U -> ctlValue(63, 0), 1.U -> base, 2.U -> bound, 3.U -> backing))

  def merge(old: UInt, cmd: UInt, opnd: UInt): UInt =
    MuxLookup(cmd, old, Seq(CSR.W -> opnd, CSR.S -> (old | opnd), CSR.C -> (old & ~opnd)))

  val faultsNext = WireDefault(faults)
  /** CSR write with the frozen field semantics (selector 0..3 = spm_ctl/base/bound/backing_ptr). */
  def csrWrite(sel: UInt, cmd: UInt, opnd: UInt): Unit = {
    switch (sel) {
      is (0.U) {
        enable   := merge(enable.asUInt, cmd, field(opnd, Csr.SPM_CTL_ENABLE_LSB, 1))(0)
        preserve := merge(preserve.asUInt, cmd, field(opnd, Csr.SPM_CTL_PRESERVE_DEFAULT_LSB, 1))(0)
        owner    := merge(owner, cmd, field(opnd, Csr.SPM_CTL_OWNER_ID_LSB, Csr.SPM_CTL_OWNER_ID_WIDTH))
        when (cmd === CSR.W || cmd === CSR.C) { // FAULTS is W1C; csrrs can never set a fault bit
          faultsNext := faults & ~field(opnd, Csr.SPM_CTL_FAULTS_LSB, Csr.SPM_CTL_FAULTS_WIDTH)
        }
      }
      is (1.U) { base    := merge(base, cmd, opnd) & ~((Csr.SPM_BASE_ALIGN_BYTES - 1).U(64.W)) }
      is (2.U) { bound   := merge(bound, cmd, opnd) & ~((Csr.SPM_BOUND_ALIGN_BYTES - 1).U(64.W)) }
      is (3.U) { backing := merge(backing, cmd, opnd) }
    }
  }
  val csrWen = io.csr_hit && io.csr_cmd.isOneOf(CSR.W, CSR.S, CSR.C) && csrSel < 4.U
  when (csrWen) { csrWrite(csrSel, io.csr_cmd, io.csr_wdata) }

  // ------------------------------------------------------------------ counters (read by the simulation harness)
  val cnt_spm_config   = RegInit(0.U(64.W))
  val cnt_spm_alloc    = RegInit(0.U(64.W))
  val cnt_spm_dealloc  = RegInit(0.U(64.W))
  val cnt_spm_cp       = RegInit(0.U(64.W))
  val cnt_spm_wb       = RegInit(0.U(64.W))
  val cnt_spm_ld       = RegInit(0.U(64.W))
  val cnt_spm_st       = RegInit(0.U(64.W))
  val cnt_spm_faults   = RegInit(0.U(64.W))
  val cnt_spm_lsq_ops  = RegInit(0.U(64.W))
  val cnt_tlb_flushes  = RegInit(0.U(64.W))
  val cnt_tlb_misses   = RegInit(0.U(64.W))
  val cnt_bridge_overlap_loads = RegInit(0.U(64.W)) // O-09: cycles a younger load wrote back while a bridge ran
  val cnt_bridge_ld_replays    = RegInit(0.U(64.W)) // O-06: spm_wb installs that replayed younger executed loads
  Seq(cnt_spm_config, cnt_spm_alloc, cnt_spm_dealloc, cnt_spm_cp, cnt_spm_wb, cnt_spm_ld, cnt_spm_st, cnt_spm_faults,
      cnt_spm_lsq_ops, cnt_tlb_flushes, cnt_tlb_misses, cnt_bridge_overlap_loads, cnt_bridge_ld_replays)
    .foreach(dontTouch(_))
  when (io.vec.ldDone) { cnt_spm_ld := cnt_spm_ld + 1.U }
  when (io.vec.stDone) { cnt_spm_st := cnt_spm_st + 1.U }
  when (io.trap.valid) { cnt_spm_faults := cnt_spm_faults + 1.U }

  // hardware-set sticky FAULTS bit for every spm_fault trap taken (bit k-1 for subcode k)
  when (io.trap.valid) {
    val sub = field(io.trap.bits, Fault.TVAL_SUBCODE_LSB, Fault.TVAL_SUBCODE_WIDTH)
    faultsNext := faults | (UIntToOH(sub - 1.U, 256)(Csr.SPM_CTL_FAULTS_WIDTH - 1, 0) & Fill(Csr.SPM_CTL_FAULTS_WIDTH, sub =/= 0.U))
  }
  faults := faultsNext

  // ------------------------------------------------------------------ sideband to the L2 SPM engine
  val sbReqValid  = WireDefault(false.B)
  val sbReqBits   = Wire(new SpmSideReq)
  val sbReqReady  = WireDefault(false.B)
  val sbRespValid = WireDefault(false.B)
  val sbRespRaw   = WireDefault(0.U((new SpmSideResp).getWidth.W))
  val sbReqRaw    = WireDefault(sbReqBits.asUInt)
  BoringUtils.addSource(sbReqValid, CacheFlexSpm.ReqValid)
  BoringUtils.addSource(sbReqRaw, CacheFlexSpm.ReqBits)
  BoringUtils.addSink(sbReqReady, CacheFlexSpm.ReqReady)
  BoringUtils.addSink(sbRespValid, CacheFlexSpm.RespValid)
  BoringUtils.addSink(sbRespRaw, CacheFlexSpm.RespBits)
  val sbResp = sbRespRaw.asTypeOf(new SpmSideResp)

  val sbBusy = RegInit(false.B) // one sideband request outstanding
  val sbVec  = Reg(Bool())      // ... issued by the vector path
  when (sbRespValid) { sbBusy := false.B }

  // ------------------------------------------------------------------ private TLB (bridges + spill page checks)
  val tlb = Module(new TLB(false, lgPage, TLBConfig(nSets = 1, nWays = 4, nSectors = 1, nSuperpageEntries = 1))(edge, p))
  tlb.io.ptw <> io.ptw
  tlb.io.kill := false.B
  // satp writes and sfence.vma invalidate every bridge translation (whole-TLB flush is always a legal sfence)
  val ptbrChanged = RegNext(io.ptbr.asUInt) =/= io.ptbr.asUInt
  tlb.io.sfence.valid := io.sfence.valid || ptbrChanged
  tlb.io.sfence.bits := DontCare
  tlb.io.sfence.bits.rs1 := false.B
  tlb.io.sfence.bits.rs2 := false.B
  tlb.io.sfence.bits.hv  := false.B
  tlb.io.sfence.bits.hg  := false.B
  when (tlb.io.sfence.valid) { cnt_tlb_flushes := cnt_tlb_flushes + 1.U }

  // ------------------------------------------------------------------ scalar op FSM
  object Sc extends ChiselEnum {
    val idle, exec, check, xlate, page, probe, spill, wipe, setways, eng, engWait, done, xcpt, waitFlush = Value
  }
  val st   = RegInit(Sc.idle)
  val uop  = Reg(new MicroOp)
  val rs1  = Reg(UInt(xLen.W))
  val rs2  = Reg(UInt(xLen.W))
  val rd   = Reg(UInt(xLen.W))

  val isMgmt = uop.inst(6, 0) === CacheFlexContracts.Opcodes.Custom1.U
  val funct3 = uop.inst(14, 12)
  val isConfig = isMgmt && funct3 === Insn.SPM_CONFIG_FUNCT3.U
  val isAlloc  = isMgmt && funct3 === Insn.SPM_ALLOCATE_FUNCT3.U
  val isCp     = !isMgmt && funct3 === Insn.SPM_CP_FUNCT3.U
  val opId = Mux(isConfig, Fault.OP_SPM_CONFIG.U, Mux(isAlloc, Fault.OP_SPM_ALLOCATE.U,
             Mux(isMgmt, Fault.OP_SPM_DEALLOCATE.U, Mux(isCp, Fault.OP_SPM_CP.U, Fault.OP_SPM_WB.U))))

  // bridge operands: spm_cp va = x[rs1], off = x[rs2]; spm_wb off = x[rs1], va = x[rs2]
  val bOff = Mux(isCp, rs2, rs1)
  val bVa  = Mux(isCp, rs1, rs2)
  val bWay = bOff(lgWay + log2Ceil(ways) - 1, lgWay)
  val bSet = bOff(lgWay - 1, lgLine)

  val fSub = Reg(UInt(Fault.TVAL_SUBCODE_WIDTH.W))
  val fOpnd = Reg(UInt(64.W))
  def fault(sub: Int, operand: UInt): Unit = { fSub := sub.U; fOpnd := operand; st := Sc.xcpt }

  // engine call sub-routine
  val ereq = Reg(new SpmSideReq)
  val eret = Reg(Sc())
  val eresp = Reg(new SpmSideResp)
  def callEng(op: UInt, way: UInt, set: UInt, ways: UInt, pa: UInt, ret: Sc.Type): Unit = {
    ereq := 0.U.asTypeOf(new SpmSideReq)
    ereq.op := op; ereq.way := way; ereq.set := set; ereq.ways := ways; ereq.pa := pa
    ereq.owner := owner
    eret := ret
    st := Sc.eng
  }

  // dealloc bookkeeping
  val dWays   = Reg(UInt(ways.W))
  val pageAddr = Reg(UInt(65.W))
  val pageEnd  = Reg(UInt(65.W))
  val bPa      = Reg(UInt(paddrBits.W))
  io.wbInstall.valid := false.B

  // translation request
  val tlbPassthrough = st === Sc.page
  val tlbWrite = Mux(st === Sc.page, true.B, !isCp)
  tlb.io.req.valid := st === Sc.xlate || st === Sc.page
  tlb.io.req.bits.vaddr := Mux(st === Sc.page, pageAddr, bVa)(vaddrBitsExtended - 1, 0)
  tlb.io.req.bits.passthrough := tlbPassthrough
  tlb.io.req.bits.size := Mux(st === Sc.page, lgPage.U, lgLine.U)
  tlb.io.req.bits.cmd := Mux(tlbWrite, M_XWR, M_XRD)
  tlb.io.req.bits.prv := Mux(st === Sc.page, PRV.S.U, io.status.prv)
  tlb.io.req.bits.v := false.B
  val tlbAe = Mux(tlbWrite, tlb.io.resp.ae.st, tlb.io.resp.ae.ld)
  val tlbPf = Mux(tlbWrite, tlb.io.resp.pf.st, tlb.io.resp.pf.ld)
  val tlbHit = tlb.io.req.fire && !tlb.io.resp.miss
  when (tlb.io.req.fire && tlb.io.resp.miss) { cnt_tlb_misses := cnt_tlb_misses + 1.U }
  // VM for a bridge: Sv39 satp at S/U privilege (MPRV does not apply to bridges)
  val vmOn = io.ptbr.mode(io.ptbr.mode.getWidth - 1) && io.status.prv <= PRV.S.U
  val vaCanonical = bVa(63, vaddrBits - 1).andR || !bVa(63, vaddrBits - 1).orR
  val paInRange = (bVa >> paddrBits) === 0.U
  // PMA: bridge lines and spill pages must be main memory, i.e. the region of the elaborated SoC that holds the
  // registry's DRAM_BASE (sized by the configuration: 256 MiB in rtl_sim). Other cacheable regions (the serial-TL
  // lbwif RAM) and unmapped space are not DRAM -> BACKING_PMP_WRAP.
  private val dramSets = edge.manager.managers.filter(_.address.exists(_.contains(BigInt(MemMap.DRAM_BASE))))
    .flatMap(_.address)
  require(dramSets.nonEmpty, "CfUnit: no TileLink manager covers DRAM_BASE")
  def inDram(pa: UInt): Bool = dramSets.map(_.contains(pa)).reduce(_ || _)

  // bounds check of a 64 B slot span (the way of every touched slot must exist and be active)
  def boundsOk(off: UInt, span: Int): Bool = {
    val end = off +& span.U
    val way = off >> lgWay
    off >= base && end <= bound && !end(64) && way < ways.U && (active >> way(log2Ceil(ways) - 1, 0))(0)
  }

  io.wb.valid := st === Sc.done
  io.busy := st =/= Sc.idle || sbBusy
  val bridgeInFlight = st =/= Sc.idle && !isMgmt
  pendingBridges := bridgeInFlight.asUInt
  when (bridgeInFlight && io.ldWb) { cnt_bridge_overlap_loads := cnt_bridge_overlap_loads + 1.U }
  when (io.ldReplay) { cnt_bridge_ld_replays := cnt_bridge_ld_replays + 1.U }
  // spm_cp/spm_wb count completed (committed, non-faulting) bridges; the SPM LSQ counter covers every
  // completed SPM load/store/bridge (the oracle's spm_lsq_ops)
  val bridgeDone = io.wb.fire && !isMgmt
  when (bridgeDone) { when (isCp) { cnt_spm_cp := cnt_spm_cp + 1.U } .otherwise { cnt_spm_wb := cnt_spm_wb + 1.U } }
  cnt_spm_lsq_ops := cnt_spm_lsq_ops + io.vec.ldDone.asUInt + io.vec.stDone.asUInt + bridgeDone.asUInt
  io.wb.bits := DontCare
  io.wb.bits.uop := uop
  io.wb.bits.data := rd
  io.wb.bits.predicated := false.B
  io.wb.bits.fflags.valid := false.B

  io.xcpt.valid := st === Sc.xcpt
  io.xcpt.bits := DontCare
  io.xcpt.bits.uop := uop
  io.xcpt.bits.cause := Fault.Cause.U
  io.xcpt.bits.badvaddr := 0.U
  io.xcpt_tval := tval(fSub, opId, fOpnd)

  val maxSpmWays = ways - Spm.MinNormalWays
  switch (st) {
    is (Sc.idle) {
      when (io.req.valid) {
        uop := io.req.bits.uop
        rs1 := io.req.bits.rs1_data
        rs2 := io.req.bits.rs2_data
        rd  := 0.U
        st  := Sc.exec
      }
    }
    is (Sc.exec) {
      when (isConfig) {
        cnt_spm_config := cnt_spm_config + 1.U
        when (rs1 >= 4.U) { fault(Fault.ILLEGAL_BITMAP_SELECTOR, rs1) }
        .otherwise { csrWrite(rs1(1, 0), CSR.W, rs2); st := Sc.done }
      } .elsewhen (isAlloc) {
        cnt_spm_alloc := cnt_spm_alloc + 1.U
        val w = rs1(CF.WayOp.WAYS_WIDTH - 1, 0)
        val nw = active | w
        when ((rs1 >> CF.WayOp.WAYS_WIDTH) =/= 0.U || w === 0.U) { fault(Fault.ILLEGAL_BITMAP_SELECTOR, rs1) }
        .elsewhen ((w & active) =/= 0.U || PopCount(nw) > maxSpmWays.U) { fault(Fault.CAPACITY_BUSY, rs1) }
        .otherwise { rd := nw; callEng(CacheFlexSpm.OP_SETWAYS, 0.U, 0.U, nw, 0.U, Sc.setways) }
      } .elsewhen (isMgmt) { // spm_deallocate
        cnt_spm_dealloc := cnt_spm_dealloc + 1.U
        val w = rs1(CF.WayOp.WAYS_WIDTH - 1, 0)
        val pres = rs1(CF.WayOp.PRESERVE_LSB)
        val ptr = backing
        val end = ptr +& (PopCount(w) << lgWay)
        dWays := w
        rd := active & ~w
        pageAddr := ptr
        pageEnd := end
        when ((rs1 >> (CF.WayOp.PRESERVE_LSB + 1)) =/= 0.U || w === 0.U || (w & ~active) =/= 0.U) {
          fault(Fault.ILLEGAL_BITMAP_SELECTOR, rs1)
        } .elsewhen (!pres) {
          callEng(CacheFlexSpm.OP_WIPE, 0.U, 0.U, w, 0.U, Sc.wipe)
        } .elsewhen (ptr(lgPage - 1, 0) =/= 0.U || end > (BigInt(1) << 64).U) {
          fault(Fault.BACKING_PMP_WRAP, ptr)
        } .otherwise {
          st := Sc.page
        }
      } .otherwise { // spm_cp / spm_wb: enable, align off, align va, bounds, owner, translate, PMA/PMP, bus
        when (!enable) { fault(Fault.OWNER_DISABLED, bOff) }
        .elsewhen (bOff(lgLine - 1, 0) =/= 0.U) { fault(Fault.ALIGN, bOff) }
        .elsewhen (bVa(lgLine - 1, 0) =/= 0.U) { fault(Fault.ALIGN, bVa) }
        .elsewhen (!boundsOk(bOff, lineBytes)) { fault(Fault.BOUNDS, bOff) }
        .otherwise { callEng(CacheFlexSpm.OP_CHECK, bWay, bSet, 0.U, 0.U, Sc.check) }
      }
    }
    is (Sc.check) {
      when (!eresp.ownerOk) { fault(Fault.OWNER_DISABLED, bOff) }
      .elsewhen (vmOn && !vaCanonical) { fault(Fault.BRIDGE_XLATE, bVa) }
      .elsewhen (!vmOn && !paInRange) { fault(Fault.BACKING_PMP_WRAP, bVa) }
      .otherwise { st := Sc.xlate }
    }
    is (Sc.xlate) {
      when (tlbHit) {
        when (tlbPf) { fault(Fault.BRIDGE_XLATE, bVa) }
        .elsewhen (tlbAe || !tlb.io.resp.cacheable || !inDram(tlb.io.resp.paddr)) {
          fault(Fault.BACKING_PMP_WRAP, tlb.io.resp.paddr)
        }
        .otherwise {
          bPa := tlb.io.resp.paddr
          callEng(Mux(isCp, CacheFlexSpm.OP_CP, CacheFlexSpm.OP_WB), bWay, bSet, 0.U, tlb.io.resp.paddr, Sc.done)
        }
      }
    }
    is (Sc.page) { // spill phase 0: every 4 KiB backing page must be cacheable DRAM, PMP-writable at S
      when ((pageAddr >> paddrBits) =/= 0.U || !inDram(pageAddr)) { fault(Fault.BACKING_PMP_WRAP, pageAddr) }
      .elsewhen (tlbHit) {
        when (tlb.io.resp.ae.st || !tlb.io.resp.cacheable) { fault(Fault.BACKING_PMP_WRAP, pageAddr) }
        .otherwise {
          val nxt = pageAddr + (1 << lgPage).U
          pageAddr := nxt
          when (nxt >= pageEnd) { callEng(CacheFlexSpm.OP_PROBE, 0.U, 0.U, dWays, backing, Sc.probe) }
        }
      }
    }
    is (Sc.probe) { // spill phase 1 result -> phase 2
      when (!eresp.ok) { fault(Fault.BUS_DENIED_CORRUPT, eresp.pa) }
      .otherwise { callEng(CacheFlexSpm.OP_SPILL, 0.U, 0.U, dWays, backing, Sc.spill) }
    }
    is (Sc.spill) {
      when (!eresp.ok) { fault(Fault.BUS_DENIED_CORRUPT, eresp.pa) }
      .otherwise { callEng(CacheFlexSpm.OP_WIPE, 0.U, 0.U, dWays, 0.U, Sc.wipe) }
    }
    is (Sc.wipe) { callEng(CacheFlexSpm.OP_SETWAYS, 0.U, 0.U, active & ~dWays, 0.U, Sc.setways) }
    is (Sc.setways) { active := rd(ways - 1, 0); st := Sc.done }
    is (Sc.eng) {
      // scalar requests win; the vector path never has one in flight here (scalar SPM ops run alone)
      sbReqValid := !sbBusy
      when (sbReqValid && sbReqReady) { st := Sc.engWait }
    }
    is (Sc.engWait) {
      when (sbRespValid && !sbVec) {
        eresp := sbResp
        st := eret
        // bridges: a denied/corrupt bus response faults (no conversion/installation happened)
        when (eret === Sc.done && !sbResp.ok) { fault(Fault.BUS_DENIED_CORRUPT, sbResp.pa) }
        io.wbInstall.valid := eret === Sc.done && sbResp.ok && !isMgmt && !isCp
      }
    }
    is (Sc.done) { when (io.wb.fire) { st := Sc.idle } }
    is (Sc.xcpt) { st := Sc.waitFlush }
    is (Sc.waitFlush) { }
  }
  when (io.flush && st =/= Sc.eng && st =/= Sc.engWait) { st := Sc.idle }
  when (io.flush && st === Sc.waitFlush) { st := Sc.idle }

  // ------------------------------------------------------------------ sideband arbitration (scalar FSM / vector path)
  io.wbInstall.bits := bPa

  val scalarReq = st === Sc.eng
  sbReqBits := Mux(scalarReq, ereq, io.vec.req.bits)
  when (!scalarReq) {
    sbReqBits.owner := owner
    sbReqValid := io.vec.req.valid && !sbBusy
  }
  io.vec.req.ready := !scalarReq && !sbBusy && sbReqReady
  when (sbReqValid && sbReqReady) { sbBusy := true.B; sbVec := !scalarReq }
  io.vec.resp.valid := sbRespValid && sbVec
  io.vec.resp.bits := sbResp

  io.vec.state.enable := enable
  io.vec.state.activeWays := active
  io.vec.state.owner := owner
  io.vec.state.base := base
  io.vec.state.bound := bound
}
