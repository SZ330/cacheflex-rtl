"""The immutable 191-cell Arm SVE / gem5 reference grid (BENCHMARK_PERF_SPEC.md section 4, SPEC.md SYS-06).

The grid is derived only from the five pinned best.json files of 3rdparty/cacheflex-ae, read from the
pinned commit's git objects, and frozen into experiments/arm_reference_gem5/manifest/arm_reference_191.json.
validate_manifest() re-checks the frozen file against hard-coded spec invariants (21 + 42 + 12 + 108 + 8,
reference widths per suite, fixed labels); check_manifest() additionally re-derives it from the pinned
submodule and requires byte equality.  Every unknown cell name, count or width fails closed.
"""

import collections
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import ARCHITECTURE, BACKEND_ID, CLASSIFICATION, ENVIRONMENT, RUNTIME_MODE
from . import paths

MANIFEST_VERSION = 1
MANIFEST_ID = "ARMREF-191"
TOTAL_CELLS = 191

# (suite id, label, best.json path, expected cells, {VLEN bits: cells})
SUITES = (
    ("capacity", "Capacity", "experiments/capacity_motivation/best.json", 21, {512: 7, 1024: 7, 2048: 7}),
    ("gemm", "GEMM", "experiments/vl_length/best.json", 42, {512: 14, 1024: 14, 2048: 14}),
    ("alternatives", "Alternatives", "experiments/software_alternatives/best.json", 12, {2048: 12}),
    ("layer", "Layer", "experiments/end2end/best.json", 108, {512: 54, 2048: 54}),
    ("attention", "Attention", "experiments/end2end/table4_best.json", 8, {512: 4, 2048: 4}),
)
SUITE_IDS = tuple(s[0] for s in SUITES)

# Files whose pinned bytes the rerun depends on; they must be byte-identical in any staged copy.
UNMODIFIED_FILES = (
    "run_all.sh",
    "reproduce.sh",
    "setup_env.sh",
    "requirements.txt",
    "scripts/compare_results.py",
    "scripts/setup_tools.sh",
    "scripts/run_helpers.sh",
    "scripts/cell_manifest.py",
    "experiments/vl_length/audit_results.py",
) + tuple(s[2] for s in SUITES)

# gem5 sve_vl_se counts 128-bit quadwords: VL4/8/16 = 512/1024/2048-bit SVE.
QUADWORDS_TO_VLEN = {4: 512, 8: 1024, 16: 2048}
VLEN_TO_QUADWORDS = {v: q for q, v in QUADWORDS_TO_VLEN.items()}

# BENCHMARK_PERF_SPEC.md section 2 (M, K, N); the pinned AE passes "M K N ..." to its GEMM binaries.
GEMM_WORKLOADS = {
    "W1": (128, 4096, 11008),
    "W2": (256, 4096, 4096),
    "W3": (256, 2048, 2048),
    "W4": (512, 768, 768),
    "W5": (2048, 2048, 2048),
    "W6": (2048, 64, 2048),
    "W7": (784, 256, 1024),
}
GEMM_CHECKSUMS = ["CHECKSUM_LOGICAL", "CHECKSUM_LOGICAL_L1", "CHECKSUM_LOGICAL_WEIGHTED_L1"]
ALT_CHECKSUMS = ["CHECKSUM_LOGICAL_L1", "CHECKSUM_LOGICAL_WEIGHTED_L1"]

CAPACITY_L1D_KIB = (64, 256, 512)
CAPACITY_LOAD_PORTS = {2: 320, 4: 640}       # load ports x 64 B x 2.5 GHz = GB/s

ALT_MECHANISMS = {
    # name token: (variant, mechanism, uses SPM)
    "cacheopt": ("ARM-BL-HWPF", "hardware prefetch", False),
    "pfoff": ("ARM-BL-NOPF", "no prefetch", False),
    "pldl2keep": ("ARM-BL-SWL2PF", "software L2 prefetch", False),
    "nt": ("ARM-BL-PIN-NT", "ideal L2 pin + non-temporal", False),
    "shbw": ("ARM-CF-SHAREDBW", "CacheFlex shared bandwidth", True),
    "cacheflex": ("ARM-CF-DEDICATEDBW", "CacheFlex dedicated bandwidth", True),
}
ALT_WORKLOADS = {"w3": "W3", "g2048": "W5"}

LAYER_MODELS = {"llama": ("LLaMA-3.2-1B", 15), "bert": ("BERT-Base", 12)}
LAYER_TOKENS = (256, 4096)
ATTENTION_TOKENS = (1024, 2048)
HEAD_DIM = 64
# kernel token -> (binary basename, variant, mechanism, uses SPM)
LAYER_KERNELS = (
    (re.compile(r"cache_K(\d+)_N(\d+)_mc\d+_kc\d+"), "bench_kernel", "ARM-BL", "GEMM", False),
    (re.compile(r"spm_K(\d+)_N(\d+)_mc\d+_kc\d+"), "bench_kernel_spm", "ARM-CF", "GEMM", True),
    (re.compile(r"ffn_seq_mc\d+_kc\d+"), "bench_ffn_seq", "ARM-BL", "FFN sequence", False),
    (re.compile(r"ffn_seq_spm_mc\d+_kc\d+"), "bench_ffn_seq_spm", "ARM-CF", "FFN sequence", True),
    (re.compile(r"unfused"), "cache_unfused_attn", "ARM-BL", "unfused attention", False),
    (re.compile(r"spm_unfused"), "spm_unfused_attn", "ARM-CF", "unfused attention", True),
    (re.compile(r"cflash_br\d+_bc\d+"), "cache_flash_attn", "ARM-BL+FA", "FlashAttention", False),
    (re.compile(r"sflash_br\d+_bc\d+"), "spm_flash_attn", "ARM-CF+FA", "FlashAttention", True),
    (re.compile(r"(rmsnorm|residual|rope)"), "bench_kernel", "ARM-SHARED", "elementwise", False),
    (re.compile(r"layernorm"), "bench_layernorm", "ARM-SHARED", "elementwise", False),
)

CELL_KEYS = (
    "cell_id", "suite", "index", "name", "block", "vlen_bits", "sve_vl_quadwords", "variant", "mechanism",
    "uses_spm", "checksum_keys", "checksum_group", "workload", "binary", "args", "env", "gem5_extra", "runner",
    "result_dir", "reference_dir",
)


class ManifestError(ValueError):
    pass


def cell_id(suite: str, vlen: int, name: str) -> str:
    return "ARMREF-%s-%d-%s" % (suite.upper(), vlen, name)


def _sve_quadwords(gem5_extra: str, label: str) -> int:
    found = re.findall(r"sve_vl_se=(\d+)", gem5_extra or "")
    if len(found) != 1:
        raise ManifestError("%s: expected exactly one sve_vl_se in gem5_extra, found %r" % (label, found))
    q = int(found[0])
    if q not in QUADWORDS_TO_VLEN:
        raise ManifestError("%s: sve_vl_se=%d is not a reference width" % (label, q))
    return q


def _mkn(args: str, label: str) -> Tuple[int, int, int]:
    toks = (args or "").split()
    if len(toks) < 3 or not all(t.isdigit() for t in toks[:3]):
        raise ManifestError("%s: args %r do not start with M K N" % (label, args))
    return int(toks[0]), int(toks[1]), int(toks[2])


def _gemm_shape(m: int, k: int, n: int, **extra) -> Dict[str, Any]:
    dims = {"M": m, "N": n, "K": k}
    dims.update(extra)
    return {"op": "gemm", "dims": dims}


def _cell(suite, index, name, vlen, variant, mechanism, uses_spm, checksum_keys, group, workload, raw,
          result_dir, reference_dir, block=None, runner=None) -> Dict[str, Any]:
    c = collections.OrderedDict()
    c["cell_id"] = cell_id(suite, vlen, name)
    c["suite"] = suite
    c["index"] = index
    c["name"] = name
    c["block"] = block
    c["vlen_bits"] = vlen
    c["sve_vl_quadwords"] = VLEN_TO_QUADWORDS[vlen]
    c["variant"] = variant
    c["mechanism"] = mechanism
    c["uses_spm"] = uses_spm
    c["checksum_keys"] = list(checksum_keys)
    c["checksum_group"] = group
    c["workload"] = workload
    c["binary"] = raw.get("binary")
    c["args"] = raw.get("args")
    c["env"] = raw.get("env") or ""
    c["gem5_extra"] = raw.get("gem5_extra")
    c["runner"] = runner
    c["result_dir"] = result_dir
    c["reference_dir"] = reference_dir
    return c


def _capacity(raw: Dict[str, Any], index: int) -> Dict[str, Any]:
    name = raw.get("name", "")
    q = _sve_quadwords(raw.get("gem5_extra"), name)
    vlen = QUADWORDS_TO_VLEN[q]
    m, k, n = _mkn(raw.get("args"), name)
    if (m, k, n) != GEMM_WORKLOADS["W3"]:
        raise ManifestError("%s: capacity suite must run W3, got %r" % (name, (m, k, n)))
    bl = re.fullmatch(r"fused_vl(\d+)_l1(\d+)k4w_ld(\d+)st(\d+)_kc\d+_mc\d+", name)
    cf = re.fullmatch(r"v3fused_vl(\d+)_kc\d+_mc\d+", name)
    if bl:
        vq, kib, ld = int(bl.group(1)), int(bl.group(2)), int(bl.group(3))
        extra = raw.get("gem5_extra") or ""
        if (vq != q or kib not in CAPACITY_L1D_KIB or ld not in CAPACITY_LOAD_PORTS
                or "--l1d_size=%dkB" % kib not in extra or "cacheLoadPorts=%d" % ld not in extra
                or not raw.get("binary", "").endswith("/v1_fused")):
            raise ManifestError("%s: capacity BL name, binary and gem5_extra disagree" % name)
        variant = "ARM-BL-L1D%dK-%dGBps" % (kib, CAPACITY_LOAD_PORTS[ld])
        mechanism = "%d KiB L1D, %d GB/s" % (kib, CAPACITY_LOAD_PORTS[ld])
        uses_spm = False
    elif cf:
        if int(cf.group(1)) != q or not raw.get("binary", "").endswith("/v3_fused_vl%d" % q):
            raise ManifestError("%s: capacity CF name and binary disagree" % name)
        variant, mechanism, uses_spm = "ARM-CF", "CacheFlex (64 KiB L1D + 320 GB/s SPM)", True
    else:
        raise ManifestError("%s: unknown capacity cell" % name)
    return _cell("capacity", index, name, vlen, variant, mechanism, uses_spm, GEMM_CHECKSUMS,
                 "capacity/W3/vl%d" % q, dict(_gemm_shape(m, k, n), workload_id="W3"), raw,
                 "experiments/capacity_motivation/results/generated/best/" + name,
                 "experiments/capacity_motivation/results/reference/%s/%s" % (
                     "results_spm_fused_n2048_headh0" if cf else "results_fig2_n2048_headh0", name))


def _gemm(raw: Dict[str, Any], index: int) -> Dict[str, Any]:
    name = raw.get("name", "")
    mt = re.fullmatch(r"(W[1-7])_v([13])_vl(\d+)", name)
    if not mt:
        raise ManifestError("%s: unknown GEMM cell" % name)
    w, ver, vq = mt.group(1), mt.group(2), int(mt.group(3))
    q = _sve_quadwords(raw.get("gem5_extra"), name)
    m, k, n = _mkn(raw.get("args"), name)
    expected_bin = "/v1_fused" if ver == "1" else "/v3_fused_vl%d" % q
    if vq != q or (m, k, n) != GEMM_WORKLOADS[w] or not raw.get("binary", "").endswith(expected_bin):
        raise ManifestError("%s: GEMM name, shape, binary and gem5_extra disagree" % name)
    cf = ver == "3"
    return _cell("gemm", index, name, QUADWORDS_TO_VLEN[q], "ARM-CF" if cf else "ARM-BL",
                 "CacheFlex" if cf else "conventional cache", cf, GEMM_CHECKSUMS, "gemm/%s/vl%d" % (w, q),
                 dict(_gemm_shape(m, k, n), workload_id=w), raw,
                 "experiments/vl_length/results/generated/best/" + name,
                 "experiments/vl_length/results/reference/results_headh0/" + name)


def _alternatives(raw: Dict[str, Any], index: int, blob: Callable[[str], bytes]) -> Dict[str, Any]:
    name = raw.get("name", "")
    mt = re.fullmatch(r"(w3|g2048)_([a-z0-9]+)_kc\d+_mc\d+", name)
    if not mt or mt.group(2) not in ALT_MECHANISMS:
        raise ManifestError("%s: unknown alternatives cell" % name)
    variant, mechanism, uses_spm = ALT_MECHANISMS[mt.group(2)]
    w = ALT_WORKLOADS[mt.group(1)]
    m, k, n = _mkn(raw.get("args"), name)
    if (m, k, n) != GEMM_WORKLOADS[w] or raw.get("spm") != (1 if uses_spm else 0):
        raise ManifestError("%s: alternatives shape or spm flag disagree" % name)
    runner = raw.get("runner")
    if not isinstance(runner, str) or not runner.startswith("experiments/software_alternatives/"):
        raise ManifestError("%s: alternatives runner %r outside the experiment" % (name, runner))
    quadwords = re.findall(rb"sve_vl_se=(\d+)", blob(runner))
    if quadwords != [b"16"]:
        raise ManifestError("%s: runner %s must pin sve_vl_se=16 (2048-bit), found %r" % (name, runner, quadwords))
    return _cell("alternatives", index, name, 2048, variant, mechanism, uses_spm, ALT_CHECKSUMS,
                 "alternatives/%s" % w, dict(_gemm_shape(m, k, n), workload_id=w), raw,
                 "experiments/software_alternatives/results/generated/best/" + name,
                 "experiments/software_alternatives/results/reference/best/" + name, runner=runner)


def _block_vlen(raw: Dict[str, Any], name: str) -> int:
    mt = re.fullmatch(r"vl(\d+)", raw.get("block") or "")
    if not mt or int(mt.group(1)) not in QUADWORDS_TO_VLEN:
        raise ManifestError("%s: unknown block %r" % (name, raw.get("block")))
    return QUADWORDS_TO_VLEN[int(mt.group(1))]


def _layer(raw: Dict[str, Any], index: int) -> Dict[str, Any]:
    name = raw.get("name", "")
    if raw.get("figure") != "Figure 9":
        raise ManifestError("%s: layer cell must belong to Figure 9" % name)
    mt = re.fullmatch(r"(llama|bert)_T(\d+)_(.+)", name)
    if not mt or int(mt.group(2)) not in LAYER_TOKENS:
        raise ManifestError("%s: unknown layer cell" % name)
    model, tokens, kernel = mt.group(1), int(mt.group(2)), mt.group(3)
    vlen = _block_vlen(raw, name)
    basename = (raw.get("binary") or "").rsplit("/", 1)[-1]
    for rx, binary, variant, mechanism, uses_spm in LAYER_KERNELS:
        km = rx.fullmatch(kernel)
        if km:
            break
    else:
        raise ManifestError("%s: unknown layer kernel %r" % (name, kernel))
    if basename != binary:
        raise ManifestError("%s: kernel %s must run %s, not %s" % (name, kernel, binary, basename))
    if mechanism == "GEMM":
        shape = _gemm_shape(tokens, int(km.group(1)), int(km.group(2)))
    elif mechanism == "FFN sequence":
        shape = {"op": "ffn_sequence", "dims": {"tokens": tokens}}
    elif mechanism == "elementwise":
        shape = {"op": "elementwise", "dims": {"tokens": tokens}}
    else:
        shape = {"op": "attention", "dims": {"tokens": tokens, "head_dim": HEAD_DIM}}
    layernorm = kernel == "layernorm"
    if layernorm and model != "bert":
        raise ManifestError("%s: LayerNorm belongs to BERT-Base only" % name)
    workload = dict(shape, model=LAYER_MODELS[model][0], tokens=tokens, kernel=kernel)
    return _cell("layer", index, name, vlen, variant, mechanism, uses_spm,
                 ["CHECKSUM_LOGICAL"] if layernorm else [],
                 "layer/%s_T%d/layernorm" % (model, tokens) if layernorm else None, workload, raw,
                 "experiments/end2end/results/generated/simulation_results/%s/%s" % (raw["block"], name),
                 "experiments/end2end/results/reference/simulation_results/%s/%s" % (raw["block"], name),
                 block=raw["block"])


def _attention(raw: Dict[str, Any], index: int) -> Dict[str, Any]:
    name = raw.get("name", "")
    mt = re.fullmatch(r"llama_T(\d+)_(cflash|sflash)_br\d+_bc\d+", name)
    if not mt or int(mt.group(1)) not in ATTENTION_TOKENS or raw.get("figure") != "Table 4":
        raise ManifestError("%s: unknown attention cell" % name)
    vlen = _block_vlen(raw, name)
    if raw.get("pool") != "table4/%s" % raw.get("block"):
        raise ManifestError("%s: attention pool %r disagrees with block" % (name, raw.get("pool")))
    cf = mt.group(2) == "sflash"
    binary = "spm_flash_attn" if cf else "cache_flash_attn"
    if (raw.get("binary") or "").rsplit("/", 1)[-1] != binary:
        raise ManifestError("%s: attention cell must run %s" % (name, binary))
    tokens = int(mt.group(1))
    workload = {"op": "attention", "dims": {"tokens": tokens, "head_dim": HEAD_DIM},
                "model": "LLaMA-3.2-1B", "tokens": tokens, "kernel": mt.group(2)}
    return _cell("attention", index, name, vlen, "ARM-CF+FA" if cf else "ARM-BL+FA", "FlashAttention K/V",
                 cf, [], None, workload, raw,
                 "experiments/end2end/results/generated/table4/%s/%s" % (raw["block"], name),
                 "experiments/end2end/results/reference/table4/%s/%s" % (raw["block"], name),
                 block=raw["block"])


def derive_cells(best: Dict[str, Dict[str, Any]], blob: Callable[[str], bytes]) -> List[Dict[str, Any]]:
    """191 cell records from the parsed best.json payloads ({best.json path: payload})."""
    out: List[Dict[str, Any]] = []
    for suite, _label, path, _expected, _per_vlen in SUITES:
        payload = best.get(path)
        cells = payload.get("cells") if isinstance(payload, dict) else None
        if not isinstance(cells, list):
            raise ManifestError("%s: top-level cells must be a list" % path)
        for i, raw in enumerate(cells):
            if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
                raise ManifestError("%s: cell %d is malformed" % (path, i))
            if suite == "capacity":
                out.append(_capacity(raw, i))
            elif suite == "gemm":
                out.append(_gemm(raw, i))
            elif suite == "alternatives":
                out.append(_alternatives(raw, i, blob))
            elif suite == "layer":
                out.append(_layer(raw, i))
            else:
                out.append(_attention(raw, i))
    return out


def cells_digest(cells: List[Dict[str, Any]]) -> str:
    return paths.sha256_bytes(json.dumps(cells, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def build_manifest(ae_sha: str, blob: Optional[Callable[[str], bytes]] = None) -> Dict[str, Any]:
    """Derive the manifest from the pinned commit <ae_sha> (git objects only)."""
    if blob is None:
        def blob(p, _sha=ae_sha):
            return paths.ae_blob(p, _sha)
    best, sources = {}, []
    for suite, _label, path, _expected, _per_vlen in SUITES:
        data = blob(path)
        try:
            best[path] = json.loads(data.decode("utf-8"))
        except ValueError as e:
            raise ManifestError("%s: not JSON: %s" % (path, e))
        sources.append(collections.OrderedDict([("suite", suite), ("path", path),
                                                ("sha256", paths.sha256_bytes(data))]))
    cells = derive_cells(best, blob)
    m = collections.OrderedDict()
    m["manifest_version"] = MANIFEST_VERSION
    m["id"] = MANIFEST_ID
    m["spec"] = ("BENCHMARK_PERF_SPEC.md section 4; SPEC.md SYS-06/SYS-08/SYS-15; "
                 "VERIFICATION_SPEC.md SIM-004, SIM-T13, IT-115, RESULT_SCHEMA")
    m["environment"] = ENVIRONMENT
    m["runtime_mode"] = RUNTIME_MODE
    m["classification"] = CLASSIFICATION
    m["backend_id"] = BACKEND_ID
    m["architecture"] = ARCHITECTURE
    m["cacheflex_ae"] = collections.OrderedDict([("path", paths.AE_REL), ("sha", ae_sha)])
    m["rerun_command"] = ["bash", "run_all.sh", "-j", "8"]
    m["comparator"] = collections.OrderedDict([
        ("path", "scripts/compare_results.py"), ("limit_percent", 5.0),
        ("pass_line", "RESULT COMPARISON PASSED"),
        ("checksum_tolerance_percent", 1.5)])
    m["sources"] = sources
    m["unmodified_files"] = [collections.OrderedDict([("path", p), ("sha256", paths.sha256_bytes(blob(p)))])
                             for p in UNMODIFIED_FILES]
    m["suites"] = [collections.OrderedDict([("id", s), ("label", label), ("best_json", path),
                                            ("expected_cells", n),
                                            ("cells_per_vlen", {str(k): v for k, v in sorted(per.items())})])
                   for s, label, path, n, per in SUITES]
    m["total_cells"] = TOTAL_CELLS
    m["cells_sha256"] = cells_digest(cells)
    m["cells"] = cells
    return m


def validate_manifest(m: Any, expected_ae_sha: Optional[str] = None) -> List[str]:
    """Hard-coded spec invariants of a (frozen) manifest; [] means valid.  Fail closed."""
    errs: List[str] = []
    if not isinstance(m, dict):
        return ["manifest must be a JSON object"]
    fixed = {"manifest_version": MANIFEST_VERSION, "id": MANIFEST_ID, "environment": ENVIRONMENT,
             "runtime_mode": RUNTIME_MODE, "classification": CLASSIFICATION, "backend_id": BACKEND_ID,
             "architecture": ARCHITECTURE, "total_cells": TOTAL_CELLS,
             "rerun_command": ["bash", "run_all.sh", "-j", "8"]}
    for k, v in fixed.items():
        if m.get(k) != v:
            errs.append("%s must be %r (got %r)" % (k, v, m.get(k)))
    comp = m.get("comparator") if isinstance(m.get("comparator"), dict) else {}
    if comp.get("limit_percent") != 5.0 or comp.get("path") != "scripts/compare_results.py":
        errs.append("comparator must be the unmodified 5%% scripts/compare_results.py (got %r)" % (comp,))
    if comp.get("checksum_tolerance_percent") != 1.5:
        errs.append("checksum tolerance must be 1.5%")
    ae = m.get("cacheflex_ae") if isinstance(m.get("cacheflex_ae"), dict) else {}
    if ae.get("path") != paths.AE_REL or not (isinstance(ae.get("sha"), str) and re.fullmatch(r"[0-9a-f]{40}", ae["sha"])):
        errs.append("cacheflex_ae must name %s at a 40-hex SHA (got %r)" % (paths.AE_REL, ae))
    elif expected_ae_sha is not None and ae.get("sha") != expected_ae_sha:
        errs.append("cacheflex_ae.sha %s != pinned %s" % (ae.get("sha"), expected_ae_sha))
    suites = m.get("suites")
    want_suites = [(s, label, path, n, {str(k): v for k, v in sorted(per.items())}) for s, label, path, n, per in SUITES]
    got_suites = [(s.get("id"), s.get("label"), s.get("best_json"), s.get("expected_cells"), s.get("cells_per_vlen"))
                  for s in suites] if isinstance(suites, list) and all(isinstance(s, dict) for s in suites) else None
    if got_suites != want_suites:
        errs.append("suites must be exactly %r" % (want_suites,))
    cells = m.get("cells")
    if not isinstance(cells, list) or not all(isinstance(c, dict) for c in cells):
        return errs + ["cells must be a list of objects"]
    if len(cells) != TOTAL_CELLS:
        errs.append("expected %d cells, found %d" % (TOTAL_CELLS, len(cells)))
    if m.get("cells_sha256") != cells_digest(cells):
        errs.append("cells_sha256 does not match the cell list (manifest edited by hand?)")
    ids = collections.Counter(c.get("cell_id") for c in cells)
    for cid, n in ids.items():
        if n > 1:
            errs.append("duplicate cell_id %s" % cid)
    per_suite = collections.Counter(c.get("suite") for c in cells)
    per_vlen = collections.Counter((c.get("suite"), c.get("vlen_bits")) for c in cells)
    for s, _label, _path, n, per in SUITES:
        if per_suite.get(s, 0) != n:
            errs.append("suite %s: expected %d cells, found %d" % (s, n, per_suite.get(s, 0)))
        for vlen, k in per.items():
            if per_vlen.get((s, vlen), 0) != k:
                errs.append("suite %s: expected %d cells at %d-bit, found %d" % (s, k, vlen, per_vlen.get((s, vlen), 0)))
    allowed = {s: set(per) for s, _l, _p, _n, per in SUITES}
    for c in cells:
        label = c.get("cell_id")
        if set(c) != set(CELL_KEYS):
            errs.append("%s: cell keys %r != %r" % (label, sorted(c), sorted(CELL_KEYS)))
            continue
        if c["suite"] not in allowed:
            errs.append("%s: unknown suite %r" % (label, c["suite"]))
            continue
        if c["vlen_bits"] not in allowed[c["suite"]]:
            errs.append("%s: %r-bit is not a %s reference width (%s); it belongs under extensions/ as "
                        "PROJECT_EXTENSION" % (label, c["vlen_bits"], c["suite"], sorted(allowed[c["suite"]])))
            continue
        if c["sve_vl_quadwords"] != VLEN_TO_QUADWORDS[c["vlen_bits"]]:
            errs.append("%s: sve_vl_quadwords %r != %d" % (label, c["sve_vl_quadwords"], VLEN_TO_QUADWORDS[c["vlen_bits"]]))
        if label != cell_id(c["suite"], c["vlen_bits"], c["name"]):
            errs.append("%s: cell_id does not match suite/vlen/name" % label)
        if not isinstance(c["variant"], str) or not c["variant"].startswith("ARM-"):
            errs.append("%s: variant %r must carry the ARM- reference prefix" % (label, c["variant"]))
        elif c["uses_spm"] is not ("-CF" in c["variant"]):
            errs.append("%s: uses_spm %r disagrees with variant %s" % (label, c["uses_spm"], c["variant"]))
        for key in ("result_dir", "reference_dir"):
            if not (isinstance(c[key], str) and c[key].startswith("experiments/") and ".." not in c[key]):
                errs.append("%s: bad %s %r" % (label, key, c[key]))
        if isinstance(c["result_dir"], str) and "/results/reference/" in c["result_dir"]:
            errs.append("%s: result_dir must be a fresh results/generated/ path, never the shipped reference" % label)
        bad_keys = [k for k in c["checksum_keys"] if k not in GEMM_CHECKSUMS] if isinstance(c["checksum_keys"], list) else [None]
        if bad_keys or (bool(c["checksum_keys"]) != bool(c["checksum_group"])):
            errs.append("%s: checksum_keys %r / checksum_group %r inconsistent" % (label, c["checksum_keys"], c["checksum_group"]))
    spm_cells = sum(1 for c in cells if c.get("uses_spm") is True)
    if spm_cells == 0:
        errs.append("no CacheFlex (SPM) cell in the grid")
    return errs


def load_manifest(path=None) -> Dict[str, Any]:
    p = paths.MANIFEST_PATH if path is None else path
    with open(str(p), "r", encoding="utf-8") as f:
        return json.load(f, object_pairs_hook=collections.OrderedDict)


def dumps(m: Dict[str, Any]) -> str:
    return json.dumps(m, indent=1) + "\n"


def check_manifest(m: Dict[str, Any], ae_dir=None, regenerate: bool = True) -> List[str]:
    """Spec invariants + pin agreement (source_lock, parent gitlink, submodule HEAD) + re-derivation equality."""
    ae_dir = paths.AE_DIR if ae_dir is None else ae_dir
    pin = paths.source_lock_pin()
    errs = validate_manifest(m, expected_ae_sha=pin)
    link = paths.gitlink(paths.AE_REL)
    if pin is None:
        errs.append("contracts/source_lock.json has no %s pin" % paths.AE_REL)
    if link is not None and link != pin:
        errs.append("parent gitlink %s != source_lock pin %s" % (link, pin))
    if regenerate:
        head = paths.ae_head(ae_dir)
        if head is None:
            errs.append("%s is not initialised; cannot re-derive the manifest" % paths.AE_REL)
        else:
            if head != pin:
                errs.append("%s HEAD %s != pinned %s" % (paths.AE_REL, head, pin))
            try:
                fresh = build_manifest(pin, blob=lambda p: paths.ae_blob(p, pin, ae_dir))
            except (ManifestError, paths.GitError) as e:
                errs.append("re-derivation failed: %s" % e)
            else:
                if dumps(fresh) != dumps(m):
                    errs.append("frozen manifest differs from the re-derivation of the pinned best.json files")
    return errs


def cells_by_id(m: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return collections.OrderedDict((c["cell_id"], c) for c in m["cells"])
