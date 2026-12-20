/*
 * CacheFlex (hw/cacheflex overlay): core <-> private-L2 SPM sideband.
 *
 * The BOOM CacheFlex unit (boom.cacheflex.CfUnit) issues one SPM request at a time to the SPM engine
 * inside the InclusiveCache bank scheduler (SpmEngine.scala) over this dedicated full-line (64 B)
 * sideband (HW-BW-01).  It is a micro-architectural, non-architectural protocol: the architectural
 * constants (geometry, CSR layout, fault codes) come from the registry-generated
 * cacheflex.contracts.CacheFlexContracts object (contracts/interface_registry.json).
 *
 * The two endpoints live in different clock-synchronous modules of one circuit (tile and subsystem
 * L2), and are connected with chisel3.util.experimental.BoringUtils under the names below.
 */
package sifive.blocks.inclusivecache

import chisel3._
import chisel3.util._
import cacheflex.contracts.CacheFlexContracts

object CacheFlexSpm {
  private val S = CacheFlexContracts.Spm
  val lineBytes = S.LineBytes
  val lineBits  = 8 * lineBytes
  val ways      = S.L2Ways
  val sets      = S.Sets
  val wayBits   = log2Ceil(ways)
  val setBits   = log2Ceil(sets)
  val ownerBits = CacheFlexContracts.Csr.SPM_CTL_OWNER_ID_WIDTH
  val slotOffBits = log2Ceil(S.WayBytes)            // way = spm_off >> 16, set = spm_off[15:6]
  val linesPerWay = S.WayBytes / lineBytes

  // Sideband operations (one outstanding request; the engine answers with exactly one response)
  val OP_CHECK   = 0.U(4.W) // read-only X/owner lookup of slot (way,set)                 -> isX, ownerOk
  val OP_VREAD   = 1.U(4.W) // full-line read of slot; converts first when cvt && !X       -> data
  val OP_VWRITE  = 2.U(4.W) // byte-masked line write of slot (converts when !X)
  val OP_CP      = 3.U(4.W) // coherent non-allocating read of pa -> install into slot    -> ok/pa
  val OP_WB      = 4.U(4.W) // slot -> coherent write-around of pa                         -> ok/pa
  val OP_SETWAYS = 5.U(4.W) // ACTIVE_WAYS := ways (victim exclusion), MSHR quiesce
  val OP_PROBE   = 6.U(4.W) // zero-mask PutPartial write probes, popcount(ways)*1024 lines -> ok/pa
  val OP_SPILL   = 7.U(4.W) // spill owner's X slots of ways to pa + k*64KiB + set*64      -> ok/pa
  val OP_WIPE    = 8.U(4.W) // clear X state of every slot of ways

  // MSHR control-request kinds (QueuedRequest.spm)
  val X_NONE     = 0.U(2.W) // MMIO flush (upstream behaviour)
  val X_FLUSHWAY = 1.U(2.W) // convert-evict the line held in (set, spmWay): probe toN + release
  val X_READ     = 2.U(2.W) // coherent read of tag/set: probe TRUNK client toB, hold set until done
  val X_WRITE    = 3.U(2.W) // coherent write of tag/set: probe clients toN, hold; invalidate on ok

  val ReqValid  = "cacheflex_spm_req_valid"
  val ReqBits   = "cacheflex_spm_req_bits"
  val ReqReady  = "cacheflex_spm_req_ready"
  val RespValid = "cacheflex_spm_resp_valid"
  val RespBits  = "cacheflex_spm_resp_bits"
}

class SpmSideReq extends Bundle {
  val op    = UInt(4.W)
  val way   = UInt(CacheFlexSpm.wayBits.W)
  val set   = UInt(CacheFlexSpm.setBits.W)
  val owner = UInt(CacheFlexSpm.ownerBits.W)
  val cvt   = Bool()
  val ways  = UInt(CacheFlexSpm.ways.W)
  val pa    = UInt(64.W)
  val data  = UInt(CacheFlexSpm.lineBits.W)
  val mask  = UInt(CacheFlexSpm.lineBytes.W)
}

class SpmSideResp extends Bundle {
  val ok      = Bool()   // false: TileLink denied/corrupt on pa
  val isX     = Bool()
  val ownerOk = Bool()
  val pa      = UInt(64.W)
  val data    = UInt(CacheFlexSpm.lineBits.W)
}
