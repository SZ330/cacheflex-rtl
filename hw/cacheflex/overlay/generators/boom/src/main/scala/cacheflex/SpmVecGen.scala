//******************************************************************************
// CacheFlex (hw/cacheflex overlay): SPM vector load/store generator (the "SPM LSQ" of the OVI wrapper).
//------------------------------------------------------------------------------
// spm_ld/spm_st reach the VPU as unit-stride vle<SEW>/vse<SEW> (EMUL = 1) so that the VPU performs the register
// read/write, mask/vstart/tail handling and completion; their memory side is served here instead of LoadGen/StoreGen
// and the regular LSU:
//   1. consume the VPU mask items of a masked op with vstart < vl (ceil((vl - vstart) / 64) items, bit j of item k =
//      v0[vstart+64k+j]) and, for spm_st, the store-data beat the VPU store buffer sends (the whole register, element i
//      at byte i * EEW/8): one beat whenever vl != 0 and the register is not below the vstart register group --
//      including vstart >= vl (tt_store_buffer.sv: enq_past_vl only covers vl == 0, ignore_idx_replay the group);
//   2. ordered pre-checks: ENABLE -> OWNER_DISABLED(off), off % VLENB -> ALIGN(off), span [off, off + VLENB) inside
//      [spm_base, spm_bound) and in active SPM ways -> BOUNDS(off), read-only owner check of every slot of the span
//      -> OWNER_DISABLED(off); any fault is reported before any SPM state changes (precise, vstart untouched);
//   3. per 64 B slot of the span with >= 1 active element: full-line sideband VREAD (lazy conversion) / byte-masked
//      VWRITE (byte enables limited to active elements, conversion zero-fills the slot first);
//   4. load data returns to the VPU (one return per slot-sized element chunk, element count summing to vl; chunks
//      without active elements return fake data, which the VPU does not merge), then memop_sync_end. An op with no
//      element (vl == 0 or vstart >= vl) returns exactly one masked-off chunk of vl elements, like LoadGen's bypass
//      packet.
//------------------------------------------------------------------------------
package boom.cacheflex

import chisel3._
import chisel3.util._

import sifive.blocks.inclusivecache.{CacheFlexSpm, SpmSideReq}

class SpmVecCmd(vLen: Int) extends Bundle {
  val isLoad = Bool()
  val off    = UInt(64.W)
  val vm     = Bool()      // 1 = unmasked
  val vreg   = UInt(5.W)
  val sew    = UInt(2.W)   // vtype.vsew (EEW = SEW)
  val vl     = UInt(log2Ceil(vLen + 1).W)
  val vstart = UInt(log2Ceil(vLen + 1).W)
  val sbId   = UInt(5.W)
}

class SpmVecReturn(oviWidth: Int) extends Bundle {
  val seqId = UInt(34.W)
  val data  = UInt(oviWidth.W)
  val fake  = Bool()   // masked-off return (MemReturnMaskValid with an all-zero mask): the VPU writes no element
}

class SpmVecFault extends Bundle {
  val sbId   = UInt(5.W)
  val isLoad = Bool()
  val tval   = UInt(64.W)
}

class SpmVecGen(vLen: Int, oviWidth: Int) extends Module {
  val vlenb     = vLen / 8
  val lineBytes = CF.Spm.LineBytes
  val nLines    = math.max(1, vlenb / lineBytes)
  val spanBytes = math.min(vlenb, lineBytes)  // bytes of the register held by one slot
  val lgVlenb   = log2Ceil(vlenb)
  val lgLine    = log2Ceil(lineBytes)
  val lgWay     = CF.Spm.Log2WayBytes
  val ways      = CF.Spm.L2Ways
  val maxItems  = math.max(1, vlenb / 64)     // mask items of an EEW=8, EMUL=1 op
  require(oviWidth >= vLen && oviWidth >= 8 * lineBytes)

  val io = IO(new Bundle {
    val start   = Flipped(Decoupled(new SpmVecCmd(vLen)))
    val mask    = Flipped(Decoupled(UInt(66.W)))
    val vdbValid = Input(Bool())
    val vdbData = Input(UInt(oviWidth.W))
    val vdbPop  = Output(Bool())
    val ret     = Decoupled(new SpmVecReturn(oviWidth))
    val syncEnd = Decoupled(UInt(5.W))
    val fault   = Valid(new SpmVecFault)
    val spm     = new SpmVecIO
  })

  object S extends ChiselEnum {
    val idle, mask, vdb, pre, check, checkW, line, lineW, ret, sync = Value
  }
  val st  = RegInit(S.idle)
  val cmd = Reg(new SpmVecCmd(vLen))
  val st_data = Reg(UInt(vLen.W))
  val maskRel = Reg(Vec(maxItems, UInt(64.W)))
  val items   = Reg(UInt(log2Ceil(maxItems + 1).W))
  val nItems  = Reg(UInt(log2Ceil(maxItems + 1).W))
  val lineIdx = Reg(UInt(log2Ceil(nLines + 1).W))
  val faulted = Reg(Bool())
  val anyActive = Reg(Bool())
  val byteEn  = Reg(UInt(vlenb.W))
  val rdata   = Reg(UInt((8 * lineBytes).W))
  val state   = io.spm.state

  // ---------------------------------------------------------------- element / byte activity
  val n = vlenb // max elements (EEW = 8)
  val ones = ((BigInt(1) << n) - 1).U(n.W)
  val geStart = VecInit((0 until n).map(i => i.U >= cmd.vstart)).asUInt
  val ltVl    = VecInit((0 until n).map(i => i.U < cmd.vl)).asUInt
  // (vstart >= n leaves no active element, so the shift amount can be truncated to log2(n) bits)
  val maskAbs = (Cat(maskRel.reverse) << cmd.vstart(log2Ceil(n) - 1, 0))(n - 1, 0)
  val activeE = Mux(cmd.vm, ones, maskAbs) & geStart & ltVl
  val byteEnNext = VecInit((0 until 4).map { s =>
    Cat((0 until vlenb).reverse.map(b => activeE(b >> s)))
  })(cmd.sew)

  // ---------------------------------------------------------------- slot addressing
  val lineAddr = if (vlenb >= lineBytes) cmd.off + (lineIdx << lgLine) else Cat(cmd.off(63, lgLine), 0.U(lgLine.W))
  val lineWay  = lineAddr(lgWay + log2Ceil(ways) - 1, lgWay)
  val lineSet  = lineAddr(lgWay - 1, lgLine)
  val subOff   = if (vlenb >= lineBytes) 0.U(lgLine.W) else cmd.off(lgLine - 1, 0)
  val lineMask = if (vlenb >= lineBytes) (byteEn >> (lineIdx << lgLine))(lineBytes - 1, 0)
                 else (byteEn.pad(lineBytes) << subOff)(lineBytes - 1, 0)
  val lineData = if (vlenb >= lineBytes) (st_data >> (lineIdx << (lgLine + 3)))(8 * lineBytes - 1, 0)
                 else (st_data(8 * vlenb - 1, 0).pad(8 * lineBytes) << (subOff << 3))(8 * lineBytes - 1, 0)
  // load return chunk of this slot: elements [e0, e0 + count); no element at all -> one fake chunk of vl elements
  val noElem = cmd.vl === 0.U || cmd.vstart >= cmd.vl
  val epl    = (spanBytes.U >> cmd.sew)
  val e0     = lineIdx * epl
  val remain = cmd.vl - e0
  val count  = Mux(noElem, cmd.vl, Mux(remain < epl, remain, epl))
  val chunkValid = e0 < cmd.vl && !noElem

  // the VPU store buffer sends register 0 of an EMUL = 1 store iff vl != 0 and its vstart register group
  // (vstart >> log2(VLENB / EEW), 3 bits, tt_store_buffer.sv store_buffer_dec) is 0
  def vdbBeat(c: SpmVecCmd): Bool = !c.isLoad && c.vl =/= 0.U && (c.vstart >> (lgVlenb.U - c.sew))(2, 0) === 0.U

  // ---------------------------------------------------------------- pre-checks
  val end   = cmd.off +& vlenb.U
  val way   = cmd.off >> lgWay
  val inBounds = cmd.off >= state.base && end <= state.bound && !end(64) && way < ways.U &&
                 (state.activeWays >> way(log2Ceil(ways) - 1, 0))(0)
  val opId = Mux(cmd.isLoad, CF.Fault.OP_SPM_LD.U, CF.Fault.OP_SPM_ST.U)
  val fSub = Reg(UInt(8.W))
  io.fault.valid := false.B
  io.fault.bits.sbId := cmd.sbId
  io.fault.bits.isLoad := cmd.isLoad
  io.fault.bits.tval := CF.tval(fSub, opId, cmd.off)
  def fault(sub: Int): Unit = {
    fSub := sub.U
    faulted := true.B
    io.fault.valid := true.B
    io.fault.bits.tval := CF.tval(sub.U, opId, cmd.off)
    lineIdx := 0.U
    st := Mux(cmd.isLoad, S.ret, S.sync)
  }

  // ---------------------------------------------------------------- defaults
  io.start.ready := st === S.idle
  io.mask.ready := st === S.mask
  io.vdbPop := false.B
  io.ret.valid := false.B
  io.ret.bits.seqId := Cat(cmd.sbId, count(6, 0), 0.U(6.W), e0.pad(11)(10, 0), cmd.vreg)
  io.ret.bits.data := Mux(faulted || !lineMask.orR, 0.U, (rdata >> (subOff << 3)).pad(oviWidth))
  io.ret.bits.fake := noElem
  io.syncEnd.valid := st === S.sync
  io.syncEnd.bits := cmd.sbId
  io.spm.req.valid := false.B
  io.spm.req.bits := 0.U.asTypeOf(new SpmSideReq)
  io.spm.req.bits.way := lineWay
  io.spm.req.bits.set := lineSet
  io.spm.req.bits.data := lineData
  io.spm.req.bits.mask := lineMask
  io.spm.req.bits.cvt := true.B
  io.spm.busy := st =/= S.idle
  io.spm.ldDone := false.B
  io.spm.stDone := false.B
  io.spm.fault := false.B

  switch (st) {
    is (S.idle) {
      when (io.start.fire) {
        val c = io.start.bits
        cmd := c
        faulted := false.B
        lineIdx := 0.U
        maskRel := 0.U.asTypeOf(maskRel)
        items := 0.U
        val need = !c.vm && c.vl =/= 0.U && c.vstart < c.vl
        nItems := ((c.vl - c.vstart) +& 63.U) >> 6
        st := Mux(need, S.mask, Mux(vdbBeat(c), S.vdb, S.pre))
      }
    }
    is (S.mask) {
      when (io.mask.fire) {
        maskRel(items) := io.mask.bits(63, 0)
        items := items + 1.U
        when (items + 1.U === nItems) { st := Mux(vdbBeat(cmd), S.vdb, S.pre) }
      }
    }
    is (S.vdb) {
      when (io.vdbValid) { st_data := io.vdbData(vLen - 1, 0); io.vdbPop := true.B; st := S.pre }
    }
    is (S.pre) {
      byteEn := byteEnNext
      anyActive := activeE.orR
      when (!state.enable) { fault(CF.Fault.OWNER_DISABLED) }
      .elsewhen (cmd.off(lgVlenb - 1, 0) =/= 0.U) { fault(CF.Fault.ALIGN) }
      .elsewhen (!inBounds) { fault(CF.Fault.BOUNDS) }
      .otherwise { st := S.check }
    }
    is (S.check) { // read-only owner lookup of every slot of the span
      io.spm.req.valid := true.B
      io.spm.req.bits.op := CacheFlexSpm.OP_CHECK
      when (io.spm.req.fire) { st := S.checkW }
    }
    is (S.checkW) {
      when (io.spm.resp.valid) {
        when (!io.spm.resp.bits.ownerOk) { fault(CF.Fault.OWNER_DISABLED) }
        .elsewhen (lineIdx === (nLines - 1).U) { lineIdx := 0.U; st := S.line }
        .otherwise { lineIdx := lineIdx + 1.U; st := S.check }
      }
    }
    is (S.line) {
      when (lineMask.orR) {
        io.spm.req.valid := true.B
        io.spm.req.bits.op := Mux(cmd.isLoad, CacheFlexSpm.OP_VREAD, CacheFlexSpm.OP_VWRITE)
        when (io.spm.req.fire) { st := S.lineW }
      } .otherwise {
        rdata := 0.U
        st := Mux(cmd.isLoad, S.ret, S.sync)
        when (!cmd.isLoad && lineIdx =/= (nLines - 1).U) { lineIdx := lineIdx + 1.U; st := S.line }
      }
    }
    is (S.lineW) {
      when (io.spm.resp.valid) {
        rdata := io.spm.resp.bits.data
        st := Mux(cmd.isLoad, S.ret, S.sync)
        when (!cmd.isLoad && lineIdx =/= (nLines - 1).U) { lineIdx := lineIdx + 1.U; st := S.line }
      }
    }
    is (S.ret) { // load data (or fake) return of the current chunk; no element -> one fake chunk
      val emit = chunkValid || (noElem && lineIdx === 0.U)
      io.ret.valid := emit
      when (io.ret.fire || !emit) {
        val last = lineIdx === (nLines - 1).U
        lineIdx := lineIdx + 1.U
        st := Mux(last, S.sync, Mux(faulted, S.ret, S.line))
      }
    }
    is (S.sync) {
      when (io.syncEnd.fire) {
        io.spm.ldDone := cmd.isLoad && !faulted && anyActive
        io.spm.stDone := !cmd.isLoad && !faulted && anyActive
        io.spm.fault := faulted
        st := S.idle
      }
    }
  }
}
