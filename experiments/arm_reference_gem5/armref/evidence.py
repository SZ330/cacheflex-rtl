"""Per-cell gem5 evidence: config.ini, stats.txt, CHECKSUM_LOGICAL* receipts and spmReads (fail closed).

The checks mirror the pinned artifact's own audit (experiments/vl_length/audit_results.py): a clean
"Exiting @ tick", no crash markers, an ROI statistics block, the expected SVE VL in config.ini,
spmReads > 0 for CacheFlex (SPM) cells and == 0 for cache-only cells, finite and unique
CHECKSUM_LOGICAL* lines, and 1.5% agreement of every checksum group (BL vs CF on the same logical
output).  Nothing here ever reads 3rdparty/cacheflex-ae/**/results/reference as rerun evidence.
"""

import collections
import math
import os
import pathlib
import re
from typing import Any, Dict, List, Optional

from . import paths

CHECKSUM_TOLERANCE = 0.015
CHECKSUM_RE = re.compile(r"(?m)^\s*(CHECKSUM_LOGICAL(?:_L1|_WEIGHTED_L1)?):\s*(\S+)\s*$")
CRASH_RE = re.compile(
    r"panic:|fatal:|segmentation fault|segfault|core dumped|simulated exit code not 0|validation failed|"
    r"SELF_CHECK (?:FAIL|SKIP)|assert(?:ion)?[^\n]{0,256}failed", re.I)
STATS_BEGIN = "Begin Simulation Statistics"
LOG_CANDIDATES = ("stdout.txt", "stdout.log")


def _read(path: pathlib.Path) -> str:
    with open(str(path), "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def stats_blocks(text: str) -> List[str]:
    parts = text.split(STATS_BEGIN)
    return parts[1:]


def stat_values(text: str, name: str) -> List[Optional[float]]:
    """Value of <name> in every statistics block (None where the block lacks it)."""
    rx = re.compile(r"(?m)^%s\s+(\S+)" % re.escape(name))
    out: List[Optional[float]] = []
    for block in stats_blocks(text):
        m = rx.search(block)
        if not m:
            out.append(None)
            continue
        try:
            out.append(float(m.group(1)))
        except ValueError:
            out.append(float("nan"))
    return out


def config_value(text: str, section: str, key: str) -> Optional[str]:
    m = re.search(r"(?ms)^\[%s\]\n(.*?)(?=^\[|\Z)" % re.escape(section), text)
    if not m:
        return None
    v = re.search(r"(?m)^%s=(.*)$" % re.escape(key), m.group(1))
    return v.group(1).strip() if v else None


def parse_checksums(text: str) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = collections.OrderedDict()
    for k, v in CHECKSUM_RE.findall(text):
        out.setdefault(k, []).append(v)
    return out


def checksum_values(text: str, keys: List[str]) -> (Dict[str, float], List[str]):
    """Unique finite value for each expected key plus the artifact's L1 / weighted-L1 invariants."""
    found = parse_checksums(text)
    vals: Dict[str, float] = collections.OrderedDict()
    problems: List[str] = []
    for k in keys:
        raw = found.get(k, [])
        if len(raw) != 1:
            problems.append("%s appears %d times (expected exactly once)" % (k, len(raw)))
            continue
        try:
            v = float(raw[0])
        except ValueError:
            problems.append("%s=%r is not a number" % (k, raw[0]))
            continue
        if not math.isfinite(v):
            problems.append("%s=%r is not finite" % (k, raw[0]))
            continue
        vals[k] = v
    l1, wl1 = vals.get("CHECKSUM_LOGICAL_L1"), vals.get("CHECKSUM_LOGICAL_WEIGHTED_L1")
    if l1 is not None and wl1 is not None:
        tol = 1.0e-6 * max(l1, wl1, 1.0)
        if l1 <= 0 or wl1 <= 0 or wl1 < l1 - tol or wl1 > 2.0 * l1 + tol:
            problems.append("CHECKSUM_LOGICAL_L1/WEIGHTED_L1 invariant violated (%r, %r)" % (l1, wl1))
    return vals, problems


def find_log(cell_dir: pathlib.Path) -> Optional[pathlib.Path]:
    """gem5 stdout of a cell: <dir>/stdout.txt (alternatives runner), <dir>/stdout.log, or sibling <dir>.log."""
    candidates = [cell_dir / n for n in LOG_CANDIDATES] + [cell_dir.parent / (cell_dir.name + ".log")]
    existing = [p for p in candidates if p.is_file()]
    for p in existing:
        if "Exiting @ tick" in _read(p):
            return p
    return existing[0] if existing else None


def is_shipped_reference(path) -> bool:
    return "/results/reference/" in str(path).replace(os.sep, "/") + "/"


def check_cell(cell: Dict[str, Any], cell_dir: pathlib.Path, allow_reference: bool = False) -> Dict[str, Any]:
    """Evidence record for one manifest cell; record["ok"] is True only when every check passes.

    allow_reference=True exists only so the parsers can be unit-tested on the shipped reference
    measurements; rerun receipts never set it (re-plotting shipped data does not satisfy G4)."""
    cell_dir = pathlib.Path(cell_dir)
    problems: List[str] = []
    rec: Dict[str, Any] = collections.OrderedDict([
        ("cell_id", cell["cell_id"]), ("dir", str(cell_dir)), ("config_ini", None), ("stats_txt", None),
        ("log", None), ("spm_reads", []), ("roi_blocks", 0), ("sim_seconds", None), ("num_cycles", None),
        ("sve_vl_se", None), ("checksums", collections.OrderedDict()), ("problems", problems), ("ok", False)])
    if is_shipped_reference(cell_dir) and not allow_reference:
        problems.append("evidence directory is the shipped reference, not a fresh rerun")
    config, stats, log = cell_dir / "config.ini", cell_dir / "stats.txt", find_log(cell_dir)
    for key, p in (("config_ini", config), ("stats_txt", stats), ("log", log)):
        if p is None or not p.is_file() or p.stat().st_size == 0:
            problems.append("missing or empty %s" % key)
        else:
            rec[key] = str(p)
    if problems:
        return rec
    ctext, stext, ltext = _read(config), _read(stats), _read(log)
    if "Exiting @ tick" not in ltext:
        problems.append("clean gem5 exit ('Exiting @ tick') missing")
    if CRASH_RE.search(ltext):
        problems.append("crash marker present in gem5 log")
    if "[DBG]" in ltext:
        problems.append("debug trace present in gem5 log")
    rec["roi_blocks"] = len(stats_blocks(stext))
    if rec["roi_blocks"] < 2:
        problems.append("ROI statistics block missing (%d stats blocks)" % rec["roi_blocks"])
    rec["sve_vl_se"] = config_value(ctext, "system.cpu.isa", "sve_vl_se")
    if rec["sve_vl_se"] != str(cell["sve_vl_quadwords"]):
        problems.append("config.ini sve_vl_se=%r, expected %d (%d-bit)"
                        % (rec["sve_vl_se"], cell["sve_vl_quadwords"], cell["vlen_bits"]))
    spm = stat_values(stext, "system.l2.spmReads")
    rec["spm_reads"] = [None if v is None else int(v) if math.isfinite(v) else None for v in spm]
    roi = spm[0] if spm else None
    if cell["uses_spm"]:
        if roi is None or not math.isfinite(roi) or roi <= 0:
            problems.append("CacheFlex cell requires ROI system.l2.spmReads > 0 (got %r)" % roi)
    elif any(v is not None and v != 0 for v in spm):
        problems.append("cache-only cell shows system.l2.spmReads %r (expected 0)" % rec["spm_reads"])
    secs, cyc = stat_values(stext, "simSeconds"), stat_values(stext, "system.cpu.numCycles")
    rec["sim_seconds"] = secs[0] if secs else None
    rec["num_cycles"] = int(cyc[0]) if cyc and cyc[0] is not None and math.isfinite(cyc[0]) else None
    if cell["checksum_keys"]:
        vals, cprob = checksum_values(ltext, cell["checksum_keys"])
        rec["checksums"] = vals
        problems.extend(cprob)
    rec["ok"] = not problems
    return rec


def audit_checksum_groups(cells: List[Dict[str, Any]], records: Dict[str, Dict[str, Any]]) -> List[str]:
    """1.5% agreement between every pair of cells in a checksum group (AE audit tolerance)."""
    groups: Dict[str, List[Dict[str, Any]]] = collections.OrderedDict()
    for c in cells:
        if c["checksum_group"]:
            groups.setdefault(c["checksum_group"], []).append(c)
    problems: List[str] = []
    for group, members in groups.items():
        if len(members) < 2:
            problems.append("%s: checksum group has %d member(s), expected >= 2" % (group, len(members)))
            continue
        for key in members[0]["checksum_keys"]:
            values = []
            for c in members:
                v = records.get(c["cell_id"], {}).get("checksums", {}).get(key)
                if v is None:
                    problems.append("%s: %s has no %s" % (group, c["cell_id"], key))
                else:
                    values.append((c["cell_id"], v))
            for i, (a_id, a) in enumerate(values):
                for b_id, b in values[i + 1:]:
                    if abs(a - b) > max(abs(a), abs(b)) * CHECKSUM_TOLERANCE + 1e-9:
                        problems.append("%s: %s mismatch beyond 1.5%%: %s=%r vs %s=%r"
                                        % (group, key, a_id, a, b_id, b))
    return problems


def relpath_under(path: str, root: pathlib.Path) -> str:
    return os.path.relpath(path, str(root)).replace(os.sep, "/")


def file_digest(path: str) -> str:
    return paths.sha256_file(path)
