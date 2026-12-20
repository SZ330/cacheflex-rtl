package chipyard

import org.chipsalliance.cde.config.{Config}
import freechips.rocketchip.subsystem.{InclusiveCacheKey, TilesLocated, InSubsystem}
import boom.common.{BoomTileAttachParams}

// ---------------------------------------------------------------------------------------------------------------------
// CacheFlex hardware profiles (hw/cacheflex overlay; contracts/interface_registry.json hardware_profiles).
//
// Every profile is '<id>Config'. BL profiles are the supplied SmallBobcat reference configs unchanged; CF profiles add
// CacheFlex to the same base:
//  * BOOM: SPM ISA decode, SPM CSRs 0x5C0-0x5C4, CfUnit (scalar SPM ops, bridge TLB, sideband master), SPM vector path
//  * L2 (InclusiveCache, 512 KiB, 8 ways, 1024 sets, 64 B lines): X state + owner per slot, lazy conversion, victim
//    exclusion of active SPM ways, non-allocating outer bypass and the full-line SPM sideband port. The full-line port
//    needs one 64 B line per BankedStore row, hence 8 sub-banks (portFactor 8) instead of the default 4.
// ---------------------------------------------------------------------------------------------------------------------

class WithCacheFlex extends Config((site, here, up) => {
  case InclusiveCacheKey => up(InclusiveCacheKey, site).copy(cacheflex = true, portFactor = 8)
  case TilesLocated(InSubsystem) => up(TilesLocated(InSubsystem), site) map {
    case tp: BoomTileAttachParams =>
      require(tp.tileParams.core.enableVector, "WithCacheFlex must be applied on top of a vector (Bobcat) config")
      tp.copy(tileParams = tp.tileParams.copy(core = tp.tileParams.core.copy(cacheflex = true)))
    case other => other
  }
})

// BL profiles (the Phase-1 qualified simulators are built from the untouched pinned tree with the supplied configs)
class OcelotReference128Config       extends Config(new SmallBobcatV128Config)
class OcelotReference256Config       extends Config(new SmallBobcatConfig)
class U50CacheBaselineVLEN512Config  extends Config(new SmallBobcatV512Config)
class U50CacheBaselineVLEN1024Config extends Config(new SmallBobcatV1024Config)
class U50CacheBaselineVLEN2048Config extends Config(new SmallBobcatV2048Config)

// CF profiles
class U50CacheFlexVLEN128Config  extends Config(new WithCacheFlex ++ new SmallBobcatV128Config)
class U50CacheFlexVLEN256Config  extends Config(new WithCacheFlex ++ new SmallBobcatConfig)
class U50CacheFlexVLEN512Config  extends Config(new WithCacheFlex ++ new SmallBobcatV512Config)
class U50CacheFlexVLEN1024Config extends Config(new WithCacheFlex ++ new SmallBobcatV1024Config)
class U50CacheFlexVLEN2048Config extends Config(new WithCacheFlex ++ new SmallBobcatV2048Config)
