/*
 * CacheFlex (hw/cacheflex overlay): SPM engine of the private InclusiveCache bank.
 *
 * Repurposes whole L2 ways as scratchpad (HW-006..008, MEM-001..011):
 *  - cc_dir_x: the X-state/owner extension of the Directory (one {x, owner_id} entry per (set, way)).
 *    An X slot's cc_dir entry is INVALID, so the normal tag match never hits it, and every way in
 *    ACTIVE_WAYS is excluded from victim selection (Directory.spmWays), so the normal cache never
 *    allocates into SPM ways while lines that were resident before spm_allocate stay usable until
 *    their slot is lazily converted.
 *  - lazy conversion: the first SPM touch of a slot runs an X_FLUSHWAY control request through a
 *    normal MSHR (same-set serialisation against concurrent misses, inner probe toN, dirty
 *    write-back, directory INVALID), then zero-fills the line and marks it X with the owner.
 *  - full-line (64 B) data path through the lowest-priority BankedStore SPM port.
 *  - spm_cp / spm_wb / preserve spills use X_READ / X_WRITE control requests that hold the target
 *    set in an MSHR (coherent: inner probes, newest data) while the engine moves the line over the
 *    non-allocating outer bypass (its own outer source id): a cp L2 hit is read from the BankedStore,
 *    a miss is an outer Get; a write is an outer PutFull and the normal-L2 hit is invalidated only
 *    after a !denied && !corrupt AccessAck (ISA-SPILL-01, ISA-BUS-01).
 * The engine is strictly serial: one sideband request, at most one control request and one outer
 * bypass transaction in flight.
 */
package sifive.blocks.inclusivecache

import chisel3._
import chisel3.util._
import chisel3.util.experimental.BoringUtils
import freechips.rocketchip.tilelink._
import CacheFlexSpm._

class SpmXRequest(params: InclusiveCacheParameters) extends InclusiveCacheBundle(params)
{
  val kind = UInt(2.W)
  val set  = UInt(params.setBits.W)
  val tag  = UInt(params.tagBits.W)
  val way  = UInt(params.wayBits.W)
}

class SpmBSRequest(params: InclusiveCacheParameters) extends InclusiveCacheBundle(params)
{
  val write = Bool()
  val way   = UInt(params.wayBits.W)
  val set   = UInt(params.setBits.W)
}

class SpmEngine(params: InclusiveCacheParameters) extends Module
{
  val io = IO(new Bundle {
    val activeWays = Output(UInt(params.cache.ways.W))
    // control requests into the scheduler (X priority) and their completion
    val x     = Decoupled(new SpmXRequest(params))
    val xresp = Flipped(Valid(new SourceXRequest(params)))
    val done  = Valid(Bool()) // releases the MSHR holding an X_READ/X_WRITE set; bits = transfer ok
    // BankedStore SPM port (read data returns two cycles after the request fires)
    val bs      = Decoupled(new SpmBSRequest(params))
    val bsWdata = Output(UInt(lineBits.W))
    val bsRdata = Input(UInt(lineBits.W))
    // non-allocating outer bypass
    val a     = Decoupled(new TLBundleA(params.outer.bundle))
    val aBusy = Output(Bool()) // mid multi-beat burst: the outer A channel is locked to the engine
    val d     = Flipped(Decoupled(new TLBundleD(params.outer.bundle)))
    // MSHR activity, for the spm_allocate/deallocate victim-exclusion quiesce
    val mshrValid = Input(UInt(params.mshrs.W))
    val mshrDone  = Input(UInt(params.mshrs.W))
  })

  require (params.cache.ways == ways && params.cache.sets == sets && params.cache.blockBytes == lineBytes,
    s"CacheFlex SPM needs the ratified ${ways}-way ${sets}-set ${lineBytes} B-line L2")

  val bypassSource = InclusiveCacheParameters.out_mshrs(params.cache, params.micro)
  val beatBytes = params.outer.manager.beatBytes
  val beats = lineBytes / beatBytes
  val beatBits = log2Ceil(beats).max(1)

  // ---------------------------------------------------------------- sideband (core <-> L2)
  val sbReqValid  = WireDefault(false.B)
  val sbReqBits   = WireDefault(0.U((new SpmSideReq).getWidth.W))
  val sbReqReady  = WireDefault(false.B)
  val sbRespValid = WireDefault(false.B)
  val sbRespBits  = WireDefault(0.U((new SpmSideResp).getWidth.W))
  BoringUtils.addSink(sbReqValid, ReqValid)
  BoringUtils.addSink(sbReqBits, ReqBits)
  BoringUtils.addSource(sbReqReady, ReqReady)
  BoringUtils.addSource(sbRespValid, RespValid)
  BoringUtils.addSource(sbRespBits, RespBits)

  // ---------------------------------------------------------------- X-state/owner directory extension
  val xEntryBits = 1 + ownerBits
  val cc_dir_x = SyncReadMem(sets, Vec(ways, UInt(xEntryBits.W)))
  def xEnt(x: Bool, owner: UInt) = Cat(x, owner(ownerBits - 1, 0))
  def xIs(e: UInt) = e(xEntryBits - 1)
  def xOwner(e: UInt) = e(ownerBits - 1, 0)

  // ---------------------------------------------------------------- state
  object S extends ChiselEnum {
    val reset, idle, xrd, xgot,
        bsRd, bsRd1, bsRd2, bsWr,
        xReq, xWait,
        getA, getD, putA, putD, prbA, prbD,
        cvtWr, cvtX,
        cpX, cpHit, cpData, cpDone, cpDst, cpInstall,
        wbData, wbX, wbPut, wbDone, wbCvt,
        quiesce0, quiesce1,
        prbNext,
        spWay, spRd, spGot, spData, spX, spPut, spDone, spNext,
        wipe,
        merge, respond = Value
  }
  val st = RegInit(S.reset)
  val r = Reg(new SpmSideReq)
  val buf = Reg(Vec(beats, UInt((8 * beatBytes).W)))
  def bufLine = Cat(buf.reverse)
  def setBuf(line: UInt) = { buf := line.asTypeOf(buf) }
  val xrow = Reg(Vec(ways, UInt(xEntryBits.W)))
  val isX = Reg(Bool())
  val ownerOk = Reg(Bool())
  val busFail = Reg(Bool())
  val respOk = Reg(Bool())
  val respPa = Reg(UInt(64.W))
  val xHit = Reg(Bool())
  val xWay = Reg(UInt(params.wayBits.W))
  val xDirty = Reg(Bool())
  val beat = Reg(UInt(beatBits.W))
  val setCnt = RegInit(0.U((setBits + 1).W))
  val lineCnt = Reg(UInt(32.W))
  val wayIdx = Reg(UInt(wayBits.W))
  val wayRank = Reg(UInt(wayBits.W))
  val pending = Reg(UInt(params.mshrs.W))
  val qCnt = Reg(UInt(3.W))
  val active = RegInit(0.U(ways.W))
  io.activeWays := active

  // sub-routine return points and operands
  val bsRet = Reg(S())
  val bsWay = Reg(UInt(wayBits.W))
  val bsSet = Reg(UInt(setBits.W))
  val xRet = Reg(S())
  val xKind = Reg(UInt(2.W))
  val xSet = Reg(UInt(setBits.W))
  val xTag = Reg(UInt(params.tagBits.W))
  val xWayR = Reg(UInt(wayBits.W))
  val outRet = Reg(S())
  val outPa = Reg(UInt(64.W))
  val cvtRet = Reg(S())

  // ---------------------------------------------------------------- counters (read by the harness via VPI)
  val cnt_conversions      = RegInit(0.U(64.W))
  val cnt_conv_dirty_wb    = RegInit(0.U(64.W))
  val cnt_line_reads       = RegInit(0.U(64.W))
  val cnt_line_writes      = RegInit(0.U(64.W))
  val cnt_bypass_gets      = RegInit(0.U(64.W))
  val cnt_bypass_puts      = RegInit(0.U(64.W))
  val cnt_l2_hit_reads     = RegInit(0.U(64.W))
  val cnt_l2_hit_invals    = RegInit(0.U(64.W))
  val cnt_spill_probes     = RegInit(0.U(64.W))
  val cnt_spill_lines      = RegInit(0.U(64.W))
  val cnt_bus_faults       = RegInit(0.U(64.W))
  val cnt_sideband_ops     = RegInit(0.U(64.W))
  // cycles the SPM BankedStore port waited behind a higher-priority (normal) port: the SPM port is the lowest
  // priority full-row port (BankedStore.scala), so these are the arbitration losses of V-015
  val cnt_bank_stalls      = RegInit(0.U(64.W))
  Seq(cnt_conversions, cnt_conv_dirty_wb, cnt_line_reads, cnt_line_writes, cnt_bypass_gets, cnt_bypass_puts,
      cnt_l2_hit_reads, cnt_l2_hit_invals, cnt_spill_probes, cnt_spill_lines, cnt_bus_faults,
      cnt_sideband_ops, cnt_bank_stalls).foreach(dontTouch(_))

  // ---------------------------------------------------------------- defaults
  sbReqReady := st === S.idle
  val respV = RegInit(false.B)
  respV := false.B
  val respData = Reg(UInt(lineBits.W))
  val resp = Wire(new SpmSideResp)
  resp.ok := respOk
  resp.isX := isX
  resp.ownerOk := ownerOk
  resp.pa := respPa
  resp.data := respData
  sbRespValid := respV
  sbRespBits := resp.asUInt

  io.x.valid := false.B
  io.x.bits.kind := xKind
  io.x.bits.set := xSet
  io.x.bits.tag := xTag
  io.x.bits.way := xWayR
  io.done.valid := false.B
  io.done.bits := !busFail
  io.bs.valid := false.B
  io.bs.bits.write := false.B
  io.bs.bits.way := bsWay
  io.bs.bits.set := bsSet
  io.bsWdata := bufLine
  when (io.bs.valid && !io.bs.ready) { cnt_bank_stalls := cnt_bank_stalls + 1.U }
  io.a.valid := false.B
  io.a.bits := DontCare
  io.aBusy := st === S.putA && beat =/= 0.U
  io.d.ready := false.B

  val xrdEn = WireDefault(false.B)
  val xrdSet = WireDefault(r.set)
  val xrdData = cc_dir_x.read(xrdSet, xrdEn)
  // single (masked) write port
  val xwEn = WireDefault(false.B)
  val xwSet = WireDefault(r.set)
  val xwX = WireDefault(false.B)
  val xwMask = WireDefault(0.U(ways.W))
  when (xwEn) { cc_dir_x.write(xwSet, VecInit(Seq.fill(ways)(xEnt(xwX, r.owner))), xwMask.asBools) }

  def outAddr(pa: UInt) = {
    val (tag, set, offset) = params.parseAddress(pa)
    params.expandAddress(tag, set, offset)
  }
  def paTagSet(pa: UInt) = { val (tag, set, _) = params.parseAddress(pa); (tag, set) }
  def callBs(write: Bool, way: UInt, set: UInt, ret: S.Type) = {
    bsWay := way; bsSet := set; bsRet := ret
    st := Mux(write, S.bsWr, S.bsRd)
  }
  def callX(kind: UInt, set: UInt, tag: UInt, way: UInt, ret: S.Type) = {
    xKind := kind; xSet := set; xTag := tag; xWayR := way; xRet := ret
    st := S.xReq
  }
  def respond(ok: Bool, pa: UInt) = { respOk := ok; respPa := pa; st := S.respond }
  // convert slot (r.way, r.set) (current buf becomes its content) and continue at ret
  def convert(ret: S.Type) = {
    cvtRet := ret
    callX(X_FLUSHWAY, r.set, 0.U, r.way, S.cvtWr)
  }

  // ---------------------------------------------------------------- FSM
  switch (st) {
    is (S.reset) { // wipe cc_dir_x (no slot is X out of reset)
      xwEn := true.B; xwSet := setCnt(setBits - 1, 0); xwMask := ~0.U(ways.W)
      setCnt := setCnt + 1.U
      when (setCnt === (sets - 1).U) { st := S.idle }
    }
    is (S.idle) {
      when (sbReqValid) {
        val q = sbReqBits.asTypeOf(new SpmSideReq)
        r := q
        busFail := false.B
        respOk := true.B
        respPa := q.pa
        isX := false.B
        ownerOk := true.B
        respData := 0.U
        cnt_sideband_ops := cnt_sideband_ops + 1.U
        switch (q.op) {
          is (OP_CHECK)   { st := S.xrd }
          is (OP_VREAD)   { st := S.xrd }
          is (OP_VWRITE)  { st := S.xrd }
          is (OP_CP)      { st := S.cpX }
          is (OP_WB)      { st := S.xrd }
          is (OP_SETWAYS) { active := q.ways; pending := 0.U; qCnt := 0.U; st := S.quiesce0 }
          is (OP_PROBE)   { lineCnt := 0.U; st := S.prbNext }
          is (OP_SPILL)   { wayIdx := 0.U; wayRank := 0.U; st := S.spWay }
          is (OP_WIPE)    { setCnt := 0.U; st := S.wipe }
        }
      }
    }
    is (S.xrd) { xrdEn := true.B; xrdSet := r.set; st := S.xgot }
    is (S.xgot) {
      val e = xrdData(r.way)
      val x = xIs(e)
      xrow := xrdData
      isX := x
      ownerOk := !x || xOwner(e) === r.owner
      switch (r.op) {
        is (OP_CHECK) { st := S.respond }
        is (OP_VREAD) {
          when (x) { callBs(false.B, r.way, r.set, S.respond) }
          .elsewhen (r.cvt) { setBuf(0.U); convert(S.respond) }
          .otherwise { st := S.respond }
        }
        is (OP_VWRITE) {
          when (x) { callBs(false.B, r.way, r.set, S.merge) }
          .otherwise { setBuf(0.U); st := S.merge }
        }
        is (OP_WB) {
          when (x) { callBs(false.B, r.way, r.set, S.wbX) }
          .otherwise { setBuf(0.U); st := S.wbX }
        }
      }
    }

    // ---- BankedStore access sub-routine (buf <-> line (bsWay, bsSet))
    is (S.bsRd) {
      io.bs.valid := true.B
      when (io.bs.fire) { st := S.bsRd1; cnt_line_reads := cnt_line_reads + 1.U }
    }
    is (S.bsRd1) { st := S.bsRd2 }
    is (S.bsRd2) {
      setBuf(io.bsRdata)
      when (r.op === OP_VREAD) { respData := io.bsRdata }
      st := bsRet
    }
    is (S.bsWr) {
      io.bs.valid := true.B
      io.bs.bits.write := true.B
      when (io.bs.fire) { st := bsRet; cnt_line_writes := cnt_line_writes + 1.U }
    }

    // ---- control request sub-routine
    is (S.xReq) {
      io.x.valid := true.B
      when (io.x.fire) { st := S.xWait }
    }
    is (S.xWait) {
      when (io.xresp.valid) {
        xHit := io.xresp.bits.hit
        xWay := io.xresp.bits.way
        xDirty := io.xresp.bits.dirty
        st := xRet
      }
    }

    // ---- lazy conversion tail: line content = buf, then X + owner
    is (S.cvtWr) {
      cnt_conversions := cnt_conversions + 1.U
      when (xHit && xDirty) { cnt_conv_dirty_wb := cnt_conv_dirty_wb + 1.U }
      callBs(true.B, r.way, r.set, S.cvtX)
    }
    is (S.cvtX) {
      xwEn := true.B; xwSet := r.set; xwX := true.B; xwMask := UIntToOH(r.way, ways)
      isX := true.B
      st := cvtRet
    }

    // ---- spm_st line: byte-masked merge into the (possibly zero-filled) line
    is (S.merge) {
      val old = bufLine
      val merged = Cat((0 until lineBytes).reverse.map { i =>
        Mux(r.mask(i), r.data(8 * i + 7, 8 * i), old(8 * i + 7, 8 * i)) })
      setBuf(merged)
      when (isX) { callBs(true.B, r.way, r.set, S.respond) }
      .otherwise { convert(S.respond) }
    }

    // ---- outer bypass: Get into buf / PutFull from buf / zero-mask PutPartial probe
    is (S.getA) {
      io.a.valid := true.B
      io.a.bits := params.outer.Get(bypassSource.U, outAddr(outPa), log2Ceil(lineBytes).U)._2
      when (io.a.fire) { st := S.getD; beat := 0.U; cnt_bypass_gets := cnt_bypass_gets + 1.U }
    }
    is (S.getD) {
      io.d.ready := true.B
      when (io.d.fire) {
        buf(beat) := io.d.bits.data
        when (io.d.bits.denied || io.d.bits.corrupt) { busFail := true.B }
        beat := beat + 1.U
        when (beat === (beats - 1).U) { st := outRet }
      }
    }
    is (S.putA) {
      io.a.valid := true.B
      io.a.bits := params.outer.Put(bypassSource.U, outAddr(outPa), log2Ceil(lineBytes).U, buf(beat))._2
      when (io.a.fire) {
        beat := beat + 1.U
        when (beat === (beats - 1).U) { st := S.putD; cnt_bypass_puts := cnt_bypass_puts + 1.U }
      }
    }
    is (S.putD) {
      io.d.ready := true.B
      when (io.d.fire) {
        when (io.d.bits.denied || io.d.bits.corrupt) { busFail := true.B }
        st := outRet
      }
    }
    is (S.prbA) {
      io.a.valid := true.B
      io.a.bits := params.outer.Put(bypassSource.U, outAddr(outPa), log2Ceil(beatBytes).U, 0.U, 0.U)._2
      when (io.a.fire) { st := S.prbD; cnt_spill_probes := cnt_spill_probes + 1.U }
    }
    is (S.prbD) {
      io.d.ready := true.B
      when (io.d.fire) {
        when (io.d.bits.denied || io.d.bits.corrupt) { busFail := true.B }
        st := outRet
      }
    }

    // ---- spm_cp: coherent non-allocating read of r.pa, then install into slot (r.way, r.set)
    is (S.cpX) {
      val (tag, set) = paTagSet(r.pa)
      callX(X_READ, set, tag, 0.U, S.cpHit)
    }
    is (S.cpHit) {
      val (_, set) = paTagSet(r.pa)
      when (xHit) { cnt_l2_hit_reads := cnt_l2_hit_reads + 1.U; callBs(false.B, xWay, set, S.cpDone) }
      .otherwise { outPa := r.pa & ~(lineBytes - 1).U(64.W); outRet := S.cpDone; st := S.getA }
    }
    is (S.cpDone) {
      io.done.valid := true.B // release the held source set before touching the destination
      when (busFail) { cnt_bus_faults := cnt_bus_faults + 1.U; respond(false.B, r.pa) }
      .otherwise { st := S.cpDst }
    }
    is (S.cpDst) { xrdEn := true.B; xrdSet := r.set; st := S.cpInstall }
    is (S.cpInstall) {
      val x = xIs(xrdData(r.way))
      isX := x
      when (x) { callBs(true.B, r.way, r.set, S.respond) }
      .otherwise { convert(S.respond) }
    }

    // ---- spm_wb: buf = slot (zeros if unconverted); coherent write-around of r.pa
    is (S.wbX) {
      val (tag, set) = paTagSet(r.pa)
      callX(X_WRITE, set, tag, 0.U, S.wbPut)
    }
    is (S.wbPut) { outPa := r.pa & ~(lineBytes - 1).U(64.W); outRet := S.wbDone; beat := 0.U; st := S.putA }
    is (S.wbDone) {
      io.done.valid := true.B
      when (busFail) { cnt_bus_faults := cnt_bus_faults + 1.U; respond(false.B, r.pa) }
      .otherwise {
        when (xHit) { cnt_l2_hit_invals := cnt_l2_hit_invals + 1.U }
        // an unconverted source slot converts (deterministic zeros) once the write succeeded
        when (!isX) { setBuf(0.U); convert(S.respond) } .otherwise { st := S.respond }
      }
    }

    // ---- ACTIVE_WAYS change: wait until every MSHR that may hold a victim decision made under
    //      the old mask has completed
    is (S.quiesce0) {
      pending := pending | io.mshrValid
      qCnt := qCnt + 1.U
      when (qCnt === 3.U) { st := S.quiesce1 }
    }
    is (S.quiesce1) {
      val p = pending & ~io.mshrDone & io.mshrValid
      pending := p
      when (p === 0.U) { st := S.respond }
    }

    // ---- preserve spill phase 1: zero-mask PutPartial probe of every backing line (ascending)
    is (S.prbNext) {
      when (busFail) {
        cnt_bus_faults := cnt_bus_faults + 1.U
        respond(false.B, outPa)
      } .elsewhen (lineCnt === PopCount(r.ways) * linesPerWay.U) {
        st := S.respond
      } .otherwise {
        outPa := r.pa + (lineCnt << log2Ceil(lineBytes))
        lineCnt := lineCnt + 1.U
        outRet := S.prbNext
        st := S.prbA
      }
    }

    // ---- preserve spill phase 2: owner's X slots, ascending (rank k of way, set)
    is (S.spWay) {
      when (wayIdx === (ways - 1).U && !r.ways(wayIdx)) { st := S.respond }
      .elsewhen (!r.ways(wayIdx)) { wayIdx := wayIdx + 1.U }
      .otherwise { setCnt := 0.U; st := S.spRd }
    }
    is (S.spRd) { xrdEn := true.B; xrdSet := setCnt(setBits - 1, 0); st := S.spGot }
    is (S.spGot) {
      val e = xrdData(wayIdx)
      when (xIs(e) && xOwner(e) === r.owner) {
        callBs(false.B, wayIdx, setCnt(setBits - 1, 0), S.spX)
      } .otherwise { st := S.spNext }
    }
    is (S.spX) {
      val pa = r.pa + (wayRank << slotOffBits) + (setCnt(setBits - 1, 0) << log2Ceil(lineBytes))
      outPa := pa
      val (tag, set) = paTagSet(pa)
      callX(X_WRITE, set, tag, 0.U, S.spPut)
    }
    is (S.spPut) { outRet := S.spDone; beat := 0.U; st := S.putA }
    is (S.spDone) {
      io.done.valid := true.B
      when (busFail) {
        // transient mid-spill failure: halt; X slots, ACTIVE_WAYS and rd stay untouched
        cnt_bus_faults := cnt_bus_faults + 1.U
        respond(false.B, outPa)
      } .otherwise {
        cnt_spill_lines := cnt_spill_lines + 1.U
        when (xHit) { cnt_l2_hit_invals := cnt_l2_hit_invals + 1.U }
        st := S.spNext
      }
    }
    is (S.spNext) {
      when (setCnt === (sets - 1).U) {
        wayRank := wayRank + 1.U
        when (wayIdx === (ways - 1).U) { st := S.respond }
        .otherwise { wayIdx := wayIdx + 1.U; st := S.spWay }
      } .otherwise { setCnt := setCnt + 1.U; st := S.spRd }
    }

    // ---- dealloc wipe: X slots of the released ways return to (invalid) cache lines
    is (S.wipe) {
      xwEn := true.B; xwSet := setCnt(setBits - 1, 0); xwMask := r.ways
      setCnt := setCnt + 1.U
      when (setCnt === (sets - 1).U) { st := S.respond }
    }

    is (S.respond) {
      when (r.op === OP_VREAD && !isX) { respData := 0.U }
      respV := true.B
      st := S.idle
    }
  }
}
