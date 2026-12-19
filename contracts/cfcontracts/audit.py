"""Static ISA / CSR / exception-cause conflict audit against the pinned Chipyard sources.

The audit scans the pinned rocket-chip / BOOM / Chipyard Scala sources (read-only) for every
32-bit decode BitPat, the standard CSR and cause tables, BOOM/Rocket custom CSRs and the
RoCC / SCIE gating that decides whether custom-0/custom-1 patterns are live in a CacheFlex
configuration.  The result is frozen in contracts/conflict_audit.json together with the SHA-256
of every input, so it can be re-verified against the registry even when the submodule is not
checked out (the contracts check runs without submodules).
"""

import hashlib
import pathlib
import re
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from .isa import bitpat_to_match_mask, compute_match_mask, match_mask_to_bitpat, patterns_overlap
from .registry import REPO_ROOT, csr, instructions, to_int

AUDIT_VERSION = 1
GEN = "3rdparty/chipyard/generators"
SOURCES = OrderedDict([
    ("rocket_instructions", GEN + "/rocket-chip/src/main/scala/rocket/Instructions.scala"),
    ("rocket_instructions32", GEN + "/rocket-chip/src/main/scala/rocket/Instructions32.scala"),
    ("rocket_custom_instructions", GEN + "/rocket-chip/src/main/scala/rocket/CustomInstructions.scala"),
    ("rocket_scie", GEN + "/rocket-chip/src/main/scala/scie/SCIE.scala"),
    ("rocket_core", GEN + "/rocket-chip/src/main/scala/rocket/RocketCore.scala"),
    ("rocket_csr", GEN + "/rocket-chip/src/main/scala/rocket/CSR.scala"),
    ("rocket_custom_csrs", GEN + "/rocket-chip/src/main/scala/tile/CustomCSRs.scala"),
    ("rocket_lazy_rocc", GEN + "/rocket-chip/src/main/scala/tile/LazyRoCC.scala"),
    ("rocket_base_tile", GEN + "/rocket-chip/src/main/scala/tile/BaseTile.scala"),
    ("boom_decode", GEN + "/boom/src/main/scala/exu/decode.scala"),
    ("boom_parameters", GEN + "/boom/src/main/scala/common/parameters.scala"),
    ("boom_consts", GEN + "/boom/src/main/scala/common/consts.scala"),
    ("bobcat_configs", GEN + "/chipyard/src/main/scala/config/BobcatConfigs.scala"),
    ("abstract_config", GEN + "/chipyard/src/main/scala/config/AbstractConfig.scala"),
])
BITPAT_SOURCES = ("rocket_instructions", "rocket_instructions32", "rocket_custom_instructions",
                  "rocket_scie", "boom_decode")
CUSTOM_OPCODES = (0x0B, 0x2B)
CSR_BLOCK = (0x5C0, 0x5FF)
_BITPAT_RE = re.compile(r'(?:def|val)\s+(\w+)\s*=\s*BitPat\("b([01?_]+)"\)')
_VAL_HEX_RE = re.compile(r"^\s*val\s+(\w+)\s*=\s*(0x[0-9a-fA-F]+|\d+)\s*$")


class SourcesUnavailable(RuntimeError):
    pass


def sources_available(root: pathlib.Path = REPO_ROOT) -> bool:
    return all((root / p).is_file() for p in SOURCES.values())


def _read(root: pathlib.Path, key: str) -> List[str]:
    path = root / SOURCES[key]
    if not path.is_file():
        raise SourcesUnavailable(SOURCES[key])
    return path.read_text(encoding="utf-8", errors="replace").splitlines()


def _sha256(root: pathlib.Path, key: str) -> str:
    return hashlib.sha256((root / SOURCES[key]).read_bytes()).hexdigest()


def _find(lines: List[str], pattern: str, after: Optional[str] = None) -> Tuple[int, str]:
    """1-based line number and stripped text of the first line matching pattern."""
    rx = re.compile(pattern)
    start = 0
    if after is not None:
        start = _find(lines, after)[0]
    for i in range(start, len(lines)):
        if rx.search(lines[i]):
            return i + 1, lines[i].strip()
    raise ValueError("evidence pattern %r not found" % pattern)


def _evidence(root: pathlib.Path, key: str, pattern: str, after: Optional[str] = None) -> Dict[str, Any]:
    line, text = _find(_read(root, key), pattern, after)
    return OrderedDict([("file", SOURCES[key]), ("line", line), ("text", text)])


def _object_block(lines: List[str], name: str) -> List[Tuple[int, str]]:
    start = _find(lines, r"^object %s\b" % name)[0]
    out = []
    for i in range(start, len(lines)):
        if lines[i].startswith("}"):
            break
        out.append((i + 1, lines[i]))
    return out


def scan_bitpats(root: pathlib.Path) -> List[Dict[str, Any]]:
    pats = []
    for key in BITPAT_SOURCES:
        for n, line in enumerate(_read(root, key), 1):
            for m in _BITPAT_RE.finditer(line):
                bits = m.group(2).replace("_", "")
                if len(bits) != 32:
                    continue
                match, mask = bitpat_to_match_mask(bits)
                pats.append(OrderedDict([("name", m.group(1)), ("file", SOURCES[key]), ("line", n),
                                         ("bitpat", "b" + bits), ("match", "0x%08X" % match),
                                         ("mask", "0x%08X" % mask)]))
    return pats


def _touches_custom_space(match: int, mask: int) -> bool:
    return any(patterns_overlap(match, mask, op, 0x7F) for op in CUSTOM_OPCODES)


def _gates(root: pathlib.Path) -> Dict[str, Dict[str, Any]]:
    rocc = OrderedDict([
        ("condition", "usingRoCC == !p(BuildRoCC).isEmpty; CacheFlex configs require BuildRoCC == Nil"),
        ("evidence", [
            _evidence(root, "boom_decode", r"if \(usingRoCC\) decode_table \+\+= RoCCDecode\.table"),
            _evidence(root, "rocket_core", r"usingRoCC\.option\(new RoCCDecode"),
            _evidence(root, "rocket_base_tile", r"def usingRoCC: Boolean = !p\(BuildRoCC\)\.isEmpty"),
            _evidence(root, "rocket_lazy_rocc", r"case object BuildRoCC extends Field\[.*\]\(Nil\)"),
        ]),
    ])
    scie = OrderedDict([
        ("condition", "Rocket-core-only SCIE decoder (rocketParams.useSCIE); BOOM never instantiates it and "
                      "BoomCoreParams.useSCIE defaults to false"),
        ("evidence", [
            _evidence(root, "rocket_core", r"require\(!usingRoCC \|\| !rocketParams\.useSCIE\)"),
            _evidence(root, "boom_parameters", r"useSCIE: Boolean = false"),
        ]),
    ])
    return {"rocc": rocc, "scie": scie}


def _gate_for(pat: Dict[str, Any]) -> Optional[str]:
    if re.fullmatch(r"CUSTOM[0-3](_RS1|_RS1_RS2|_RD|_RD_RS1|_RD_RS1_RS2)?", pat["name"]):
        return "rocc"
    if pat["file"] == SOURCES["rocket_scie"]:
        return "scie"
    return None


def scan_config_rocc(root: pathlib.Path) -> Dict[str, Any]:
    """The supplied SmallBobcat* chain must not add a RoCC accelerator (BuildRoCC stays Nil)."""
    hits = []
    for key in ("bobcat_configs", "abstract_config"):
        for n, line in enumerate(_read(root, key), 1):
            if re.search(r"RoCC|Rocc|BuildRoCC|MultiRoCC", line):
                hits.append(OrderedDict([("file", SOURCES[key]), ("line", n), ("text", line.strip())]))
    classes = [m.group(1) for line in _read(root, "bobcat_configs")
               for m in [re.match(r"class (\w+) extends Config", line)] if m]
    return OrderedDict([("configs_scanned", classes), ("rocc_fragments_found", hits),
                        ("build_rocc_nil", not hits)])


def scan_csrs(root: pathlib.Path) -> Dict[str, Any]:
    std = OrderedDict()
    for n, line in _object_block(_read(root, "rocket_instructions"), "CSRs"):
        m = _VAL_HEX_RE.match(line)
        if m:
            std[m.group(1)] = int(m.group(2), 0)
    custom = OrderedDict()
    for n, line in enumerate(_read(root, "rocket_custom_csrs"), 1):
        m = re.search(r"def (\w+CSRId) = (0x[0-9a-fA-F]+)", line)
        if m:
            custom[m.group(1)] = int(m.group(2), 0)
    return OrderedDict([("standard", std), ("custom", custom)])


def scan_causes(root: pathlib.Path) -> Dict[str, Any]:
    causes = OrderedDict()
    for n, line in _object_block(_read(root, "rocket_instructions"), "Causes"):
        m = _VAL_HEX_RE.match(line)
        if m:
            causes[m.group(1)] = int(m.group(2), 0)
    boom_internal = OrderedDict()
    for n, line in enumerate(_read(root, "boom_consts"), 1):
        m = re.search(r"val (MINI_EXCEPTION_\w+)\s*=\s*(\d+)\.U", line)
        if m:
            boom_internal[m.group(1)] = int(m.group(2))
    return OrderedDict([("standard", causes), ("boom_internal", boom_internal)])


def _cf_csrs(reg: Dict[str, Any]) -> List[Tuple[str, int]]:
    return [(c["name"], to_int(c["address"])) for c in reg["csrs"]["registers"]]


def _delegable(root: pathlib.Path) -> Dict[str, Any]:
    lines = _read(root, "rocket_csr")
    start = _find(lines, r"val delegable_exceptions = Seq\(")[0]
    names = []
    for i in range(start, len(lines)):
        names += re.findall(r"Causes\.(\w+)", lines[i])
        if ".map(" in lines[i]:
            break
    return OrderedDict([("evidence", _evidence(root, "rocket_csr", r"val delegable_exceptions = Seq\(")),
                        ("causes", names)])


def build_audit(reg: Dict[str, Any], root: pathlib.Path = REPO_ROOT) -> Dict[str, Any]:
    if not sources_available(root):
        raise SourcesUnavailable("Chipyard sources not checked out under %s" % (root / GEN))
    pats = scan_bitpats(root)
    custom_space = [p for p in pats if _touches_custom_space(to_int(p["match"]), to_int(p["mask"]))]
    gates = _gates(root)
    for p in custom_space:
        p["gate"] = _gate_for(p)

    conflicts = []
    for ins in instructions(reg):
        cm, ck = compute_match_mask(ins)
        for p in pats:
            if patterns_overlap(cm, ck, to_int(p["match"]), to_int(p["mask"])):
                conflicts.append(OrderedDict([("cacheflex", ins["mnemonic"]), ("upstream", p["name"]),
                                              ("file", p["file"]), ("line", p["line"]),
                                              ("bitpat", p["bitpat"]), ("gate", _gate_for(p))]))
    gated = [c for c in conflicts if c["gate"] is not None]
    unresolved = [c for c in conflicts if c["gate"] is None]

    csrs = scan_csrs(root)
    taken = dict((v, k) for k, v in list(csrs["standard"].items()) + list(csrs["custom"].items()))
    csr_conf = [OrderedDict([("cacheflex", n), ("address", "0x%03X" % a), ("upstream", taken[a])])
                for n, a in _cf_csrs(reg) if a in taken]
    block_used = sorted("%s=0x%03X" % (taken[a], a) for a in taken if CSR_BLOCK[0] <= a <= CSR_BLOCK[1])

    causes = scan_causes(root)
    cause = reg["exceptions"]["spm_fault"]["cause"]
    used = set(causes["standard"].values()) | set(causes["boom_internal"].values())
    deleg = _delegable(root)

    inputs = OrderedDict((k, OrderedDict([("path", p), ("sha256", _sha256(root, k))])) for k, p in SOURCES.items())
    return OrderedDict([
        ("audit_version", AUDIT_VERSION),
        ("generator", "contracts/audit_isa_conflicts.py"),
        ("registry_version", reg["registry"]["registry_version"]),
        ("inputs", inputs),
        ("isa", OrderedDict([
            ("bitpats_scanned", len(pats)),
            ("custom_space_patterns", custom_space),
            ("gates", gates),
            ("gated_conflicts", gated),
            ("unresolved_conflicts", unresolved),
            ("verdict", "PASS" if not unresolved else "FAIL"),
        ])),
        ("configs", scan_config_rocc(root)),
        ("csr", OrderedDict([
            ("cacheflex", OrderedDict((n, "0x%03X" % a) for n, a in _cf_csrs(reg))),
            ("block", ["0x%03X" % CSR_BLOCK[0], "0x%03X" % CSR_BLOCK[1]]),
            ("block_rationale", "Privileged spec: 0x5C0-0x5FF is the custom supervisor read/write CSR range"),
            ("upstream_custom", OrderedDict((k, "0x%03X" % v) for k, v in csrs["custom"].items())),
            ("upstream_in_block", block_used),
            ("conflicts", csr_conf),
            ("verdict", "PASS" if not csr_conf and not block_used else "FAIL"),
        ])),
        ("cause", OrderedDict([
            ("cacheflex", cause),
            ("rationale", "Privileged spec designates causes 24-31 for custom use"),
            ("upstream_standard", OrderedDict((k, v) for k, v in causes["standard"].items())),
            ("upstream_boom_internal", causes["boom_internal"]),
            ("conflict", cause in used),
            ("verdict", "PASS" if cause not in used else "FAIL"),
        ])),
        ("rtl_changes_required", [
            OrderedDict([
                ("id", "AUDIT-RTL-01"),
                ("what", "Add cause %d (spm_fault) to rocket CSRFile delegable_exceptions so medeleg[%d] is writable"
                         % (cause, cause)),
                ("evidence", deleg["evidence"]),
                ("currently_delegable", deleg["causes"]),
                ("delegable_today", any(causes["standard"].get(c) == cause for c in deleg["causes"])),
            ]),
            OrderedDict([
                ("id", "AUDIT-RTL-02"),
                ("what", "CacheFlex BOOM configs assert BuildRoCC == Nil at elaboration (require(!usingRoCC)) so "
                         "the gated custom-0/custom-1 RoCC patterns can never be decoded alongside CacheFlex ops"),
                ("evidence", gates["rocc"]["evidence"][0]),
            ]),
        ]),
    ])


def recheck_against_frozen(reg: Dict[str, Any], audit: Dict[str, Any]) -> List[str]:
    """Offline re-verification of the registry against the frozen upstream evidence."""
    errors = []
    if audit.get("audit_version") != AUDIT_VERSION:
        errors.append("audit_version mismatch")
    if audit.get("registry_version") != reg["registry"]["registry_version"]:
        errors.append("audit registry_version %r != registry %r"
                      % (audit.get("registry_version"), reg["registry"]["registry_version"]))
    expected = []
    for ins in instructions(reg):
        cm, ck = compute_match_mask(ins)
        for p in audit["isa"]["custom_space_patterns"]:
            if patterns_overlap(cm, ck, to_int(p["match"]), to_int(p["mask"])):
                expected.append((ins["mnemonic"], p["name"], p["gate"]))
                if p["gate"] is None:
                    errors.append("unresolved conflict: %s vs %s" % (ins["mnemonic"], p["name"]))
    recorded = [(c["cacheflex"], c["upstream"], c["gate"])
                for c in audit["isa"]["gated_conflicts"] + audit["isa"]["unresolved_conflicts"]]
    if sorted(expected) != sorted(recorded):
        errors.append("recorded conflicts do not match registry encodings: %r vs %r"
                      % (sorted(recorded), sorted(expected)))
    for p in audit["isa"]["custom_space_patterns"]:
        if match_mask_to_bitpat(to_int(p["match"]), to_int(p["mask"])) != p["bitpat"]:
            errors.append("bitpat/match/mask inconsistent for %s" % p["name"])
    if audit["isa"]["unresolved_conflicts"] or audit["isa"]["verdict"] != "PASS":
        errors.append("ISA verdict is not PASS")
    if not audit["configs"]["build_rocc_nil"]:
        errors.append("supplied Bobcat config chain adds RoCC")
    cf_csrs = OrderedDict((n, "0x%03X" % a) for n, a in _cf_csrs(reg))
    if audit["csr"]["cacheflex"] != cf_csrs:
        errors.append("audited CSR addresses differ from registry")
    if audit["csr"]["verdict"] != "PASS":
        errors.append("CSR verdict is not PASS")
    cause = reg["exceptions"]["spm_fault"]["cause"]
    if audit["cause"]["cacheflex"] != cause:
        errors.append("audited cause differs from registry")
    used = set(audit["cause"]["upstream_standard"].values()) | set(audit["cause"]["upstream_boom_internal"].values())
    if cause in used or audit["cause"]["verdict"] != "PASS":
        errors.append("cause %d collides with an upstream cause" % cause)
    return errors


def inputs_match(audit: Dict[str, Any], root: pathlib.Path = REPO_ROOT) -> List[str]:
    """Compare frozen input hashes with the live checkout (only when sources are present)."""
    errs = []
    for key, rec in audit["inputs"].items():
        p = root / rec["path"]
        if not p.is_file():
            errs.append("missing input %s" % rec["path"])
        elif hashlib.sha256(p.read_bytes()).hexdigest() != rec["sha256"]:
            errs.append("input changed: %s" % rec["path"])
    return errs
