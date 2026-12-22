"""CD-012 workload fidelity of rtl_sim GEMM / attention receipts (BENCHMARK_PERF_SPEC.md section 2).

An rtl_sim PASS receipt of test_id IT-113 (GEMM W1-W7 BL/CF) or IT-114 (attention BL/CF) either executed a whole
canonical workload or a declared subset of it.  A subset earns scoped credit only: classification PROJECT_EXTENSION
with its exact scope in ``measurements.roi``, and it never fills a canonical G3 row; canonical_scope() lists those
rows, and receipts.build_aggregate reports every row without a full-workload receipt as NOT_RUN.

``measurements.roi`` of these receipts is an object (section 6 names the key only; this layout is defined here)::

    GEMM       {"workload": "W3", "scope": "full" | "scaled", "M", "N", "K", "divisor"}
               computed shape; scaled: canonical shape / divisor (>= 2) exactly in every dimension, never clamped
    attention  {"workload": "A2048", "scope": "full" | "sampled", "algorithm": "FUSED_FLASH_ATTN" | "UNFUSED_ATTN",
                "br", "bc", "qblocks", "rows_computed" (per head), "kv_blocks" (per head), "pinned_blocks",
                "pinned_block_uses", "streamed_block_uses" (whole run), "spm_ways"}
               field names and meaning as in sw/kernels cf_attn_stats_t / the attn_bench result lines

Canonical rows have cell_id "<workload>/<BL|CF>/vlen<N>"; a subset receipt must use another cell_id.  The K/V pinning
rule is about FUSED_FLASH_ATTN, the algorithm that pins K/V blocks across query blocks; UNFUSED_ATTN stages each GEMM
operand block by block, so its runs are checked for scope but neither earn CD-012 credit nor fill a canonical row.
"""

import math
from typing import Any, Dict, List, Optional, Sequence

from .registry import VLENS, load_registry

GEMM_TEST, ATTENTION_TEST = "IT-113", "IT-114"
WORKLOADS = {"W1": (128, 4096, 11008), "W2": (256, 4096, 4096), "W3": (256, 2048, 2048), "W4": (512, 768, 768),
             "W5": (2048, 2048, 2048), "W6": (2048, 64, 2048), "W7": (784, 256, 1024)}   # (M, K, N) of the spec table
ATTENTION = {"A2048": (2048, 1, 64), "A4096": (4096, 1, 64), "A256H2": (256, 2, 128)}     # (tokens, heads, head_dim)
MODES = ("BL", "CF")
SAMPLED_MIN_TOKENS = 2048      # only canonical T >= 2048 attention may be sampled for credit
MIN_QUERY_BLOCKS = 2
UKR_MR = 8                     # CF_UKR_MR: rows of the output-stationary microkernel
FUSED, UNFUSED = ALGORITHMS = ("FUSED_FLASH_ATTN", "UNFUSED_ATTN")
FULL, SCALED, SAMPLED = "full", "scaled", "sampled"


def canonical_cell(workload: str, mode: str, vlen: int) -> str:
    return "%s/%s/vlen%d" % (workload, mode, vlen)


def canonical_scope(vlens: Sequence[int] = VLENS) -> List[Dict[str, Any]]:
    """Required canonical G3 RTL workload rows (unscaled W1-W7, full-T attention) as aggregate scope items."""
    return [{"test_id": test, "cell_id": canonical_cell(w, mode, vlen), "environment": "rtl_sim", "vlen_bits": vlen}
            for vlen in sorted(vlens) for test, table in ((GEMM_TEST, WORKLOADS), (ATTENTION_TEST, ATTENTION))
            for w in table for mode in MODES]


def applies(receipt: Dict[str, Any]) -> bool:
    return receipt.get("environment") == "rtl_sim" and receipt.get("status") == "PASS" and \
        receipt.get("test_id") in (GEMM_TEST, ATTENTION_TEST)


def _pos(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 1


def _mode(receipt: Dict[str, Any]) -> str:
    v = receipt.get("variant")
    return "CF" if isinstance(v, str) and v.startswith("CF") and v != "CF-OFF" else "BL"


def _get(receipt: Dict[str, Any], section: str, key: str) -> Any:
    v = receipt.get(section)
    return v.get(key) if isinstance(v, dict) else None


def receipt_errors(receipt: Dict[str, Any], reg: Optional[Dict[str, Any]] = None) -> List[str]:
    """CD-012 violations of a receipt that applies() accepts (else [])."""
    if not applies(receipt):
        return []
    gemm = receipt["test_id"] == GEMM_TEST
    table = WORKLOADS if gemm else ATTENTION  # type: Dict[str, Any]
    subset = SCALED if gemm else SAMPLED
    roi = _get(receipt, "measurements", "roi")
    if not isinstance(roi, dict):
        return ["CD-012: measurements.roi must be an object with the exact workload scope (got %r)" % (roi,)]
    wid, scope = roi.get("workload"), roi.get("scope")
    if not isinstance(wid, str) or wid not in table:
        return ["CD-012: measurements.roi.workload must be one of %s (got %r)" % (sorted(table), wid)]
    if scope not in (FULL, subset):
        return ["CD-012: measurements.roi.scope must be %r or %r (got %r)" % (FULL, subset, scope)]
    shape = _get(receipt, "workload", "shape")
    dims = shape.get("dims") if isinstance(shape, dict) else None
    dims = dims if isinstance(dims, dict) else {}
    errors = []  # type: List[str]
    vlen, mode = _get(receipt, "vector", "VLEN_bits"), _mode(receipt)
    own = canonical_cell(wid, mode, vlen) if _pos(vlen) else None
    reserved = {item["cell_id"] for item in canonical_scope()}
    if scope == FULL and roi.get("algorithm") != UNFUSED:
        if receipt.get("cell_id") != own:
            errors.append("CD-012: a full %s run is the canonical cell %r (got %r)" % (wid, own, receipt.get("cell_id")))
    elif receipt.get("cell_id") in reserved:
        errors.append("CD-012: %s cannot fill the canonical row %r, which stays NOT_RUN until the whole workload is "
                      "executed%s" % ("a %s subset" % scope if scope != FULL else UNFUSED, receipt.get("cell_id"),
                                      "" if scope != FULL else " with K/V blocks shared by its query blocks"))
    if scope != FULL:
        allowed = ["PROJECT_EXTENSION"] + (["DIAGNOSTIC_BRINGUP"] if vlen in (128, 256) else [])
        if receipt.get("classification") not in allowed:
            errors.append("CD-012: a %s subset at VLEN %s must be classified %s (got %r)"
                          % (scope, vlen, " or ".join(allowed), receipt.get("classification")))
    if gemm:
        return errors + _gemm(wid, scope, roi, dims)
    return errors + _attention(wid, scope, roi, dims, mode, _get(receipt, "config", "spm_ways"), reg)


def _gemm(wid: str, scope: str, roi: Dict[str, Any], dims: Dict[str, Any]) -> List[str]:
    want = dict(zip("MKN", WORKLOADS[wid]))
    got = {k: roi.get(k) for k in "MKN"}
    div = roi.get("divisor", 1 if scope == FULL else None)
    if not all(_pos(v) for v in got.values()) or not _pos(div):
        return ["CD-012: measurements.roi needs positive integers M, N, K%s" % ("" if scope == FULL else ", divisor")]
    errors = []
    if scope == FULL and div != 1 or scope == SCALED and div < 2:
        errors.append("CD-012: divisor %d contradicts scope %r" % (div, scope))
    if {k: v * div for k, v in got.items()} != want:
        errors.append("CD-012: %s is %r; a ROI of %r with divisor %d is not that shape scaled in every dimension "
                      "(clamped or collapsed panels)" % (wid, want, got, div))
    if {k: dims.get(k) for k in "MKN"} != got:
        errors.append("CD-012: workload.shape.dims %r differ from the computed ROI %r" % (dims, got))
    return errors


def _attention(wid: str, scope: str, roi: Dict[str, Any], dims: Dict[str, Any], mode: str, config_ways: Any,
               reg: Optional[Dict[str, Any]]) -> List[str]:
    tokens, heads, head_dim = ATTENTION[wid]
    errors = []
    want = {"tokens": tokens, "head_dim": head_dim}
    if {k: dims.get(k) for k in want} != want or dims.get("heads", heads) != heads:
        errors.append("CD-012: workload.shape.dims %r are not %s %r" % (dims, wid, dict(want, heads=heads)))
    if roi.get("algorithm") not in ALGORITHMS:
        errors.append("CD-012: measurements.roi.algorithm must be one of %s" % (list(ALGORITHMS),))
    counts = ("pinned_blocks", "pinned_block_uses", "streamed_block_uses", "spm_ways")
    sizes = ("br", "bc", "qblocks", "rows_computed", "kv_blocks")
    bad = [k for k in sizes if not _pos(roi.get(k))] + [k for k in counts if not (_pos(roi.get(k)) or roi.get(k) == 0)]
    if bad:
        return errors + ["CD-012: measurements.roi.%s must be a non-negative integer (sizes >= 1)" % k for k in bad]
    br, qblocks, kv = roi["br"], roi["qblocks"], roi["kv_blocks"]
    if br < UKR_MR or br % UKR_MR:
        errors.append("CD-012: query block br=%d must be a multiple of CF_UKR_MR=%d" % (br, UKR_MR))
    all_blocks = int(math.ceil(tokens / float(br)))
    if scope == FULL:
        if qblocks != all_blocks or roi["rows_computed"] != tokens:
            errors.append("CD-012: a full run computes all %d query blocks / %d rows (got %d / %d)"
                          % (all_blocks, tokens, qblocks, roi["rows_computed"]))
    else:
        if tokens < SAMPLED_MIN_TOKENS:
            errors.append("CD-012: only canonical T >= %d attention may be sampled (%s has T=%d)"
                          % (SAMPLED_MIN_TOKENS, wid, tokens))
        if not MIN_QUERY_BLOCKS <= qblocks < all_blocks:
            errors.append("CD-012: a sampled run needs >= %d and < %d query blocks (got %d)"
                          % (MIN_QUERY_BLOCKS, all_blocks, qblocks))
        if roi["rows_computed"] != qblocks * br:
            errors.append("CD-012: rows_computed %d != qblocks * br = %d" % (roi["rows_computed"], qblocks * br))
    if kv != int(math.ceil(tokens / float(roi["bc"]))):
        errors.append("CD-012: kv_blocks %d do not cover all %d tokens in blocks of bc=%d" % (kv, tokens, roi["bc"]))
    if roi["spm_ways"] != config_ways:
        errors.append("CD-012: roi.spm_ways %r != config.spm_ways %r" % (roi["spm_ways"], config_ways))
    if roi.get("algorithm") == FUSED:
        errors += _kv_reuse(roi, tokens, heads, head_dim, mode, reg)
    return errors


def _kv_reuse(roi: Dict[str, Any], tokens: int, heads: int, head_dim: int, mode: str,
              reg: Optional[Dict[str, Any]]) -> List[str]:
    """Every K/V block is used by every query block: BL streams all of them; CF re-reads its pinned ones from SPM
    and, at T >= 2048, pins a proper capacity-bounded subset while K/V exceed the remaining normal L2."""
    geo = (load_registry() if reg is None else reg)["spm"]["geometry"]
    ways, way_bytes = int(geo["l2_ways"]), int(geo["way_bytes"])
    q, kv, pinned, spm_ways = roi["qblocks"], roi["kv_blocks"], roi["pinned_blocks"], roi["spm_ways"]
    errors = []
    if mode == "BL" and (pinned or spm_ways):
        errors.append("CD-012: BL streams all K/V through normal L2 (pinned_blocks=%d, spm_ways=%d)" % (pinned, spm_ways))
    if mode == "CF" and not 1 <= spm_ways <= ways - 1:
        errors.append("CD-012: CF needs 1..%d SPM ways (got %d)" % (ways - 1, spm_ways))
    if roi["pinned_block_uses"] != q * pinned * heads or roi["streamed_block_uses"] != q * (kv - pinned) * heads:
        errors.append("CD-012: every K/V block must be processed for every query block: expected %d pinned + %d streamed "
                      "uses, got %d + %d" % (q * pinned * heads, q * (kv - pinned) * heads, roi["pinned_block_uses"],
                                             roi["streamed_block_uses"]))
    if tokens >= SAMPLED_MIN_TOKENS and mode == "CF":      # "remaining" L2 = the ways the SPM partition leaves
        if 4 * tokens * head_dim <= (ways - spm_ways) * way_bytes:
            errors.append("CD-012: K/V (%d B per head) fit the remaining normal L2 (%d B)"
                          % (4 * tokens * head_dim, (ways - spm_ways) * way_bytes))
        if not 0 < pinned < kv:
            errors.append("CD-012: CF must pin a capacity-bounded K/V subset and stream the rest (pinned %d of %d)"
                          % (pinned, kv))
        if pinned * 4 * roi["bc"] * head_dim > spm_ways * way_bytes:
            errors.append("CD-012: %d pinned K/V blocks exceed %d SPM ways" % (pinned, spm_ways))
    return errors


def credit(receipt: Dict[str, Any], reg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """"canonical" (fills a G3 row), "scoped" (subset, canonical row stays open) or None (no CD-012 credit)."""
    if not applies(receipt) or receipt_errors(receipt, reg):
        return None
    roi = receipt["measurements"]["roi"]
    if roi.get("algorithm") == UNFUSED:
        return None
    return "canonical" if roi["scope"] == FULL else "scoped"


def open_rows(aggregate: Dict[str, Any], vlens: Sequence[int] = VLENS) -> List[str]:
    """Canonical G3 rows an aggregate does not show as PASS; coverage is complete only when this is empty.  Only an
    rtl_sim entry of the row's own test_id counts: a model or board PASS of the same cell leaves the RTL row open."""
    def key(e: Dict[str, Any]) -> Any:
        return e.get("test_id"), e.get("cell_id"), e.get("environment")
    done = {key(e) for e in aggregate.get("entries", []) if e.get("status") == "PASS"}
    return [i["cell_id"] for i in canonical_scope(vlens) if key(i) not in done]
