"""Fail-closed parser for the unmodified 5% comparator (3rdparty/cacheflex-ae scripts/compare_results.py).

VERIFICATION_SPEC.md SIM-004 / SIM-T13: the Arm reference oracle is the pinned comparator, unmodified.
A comparator log counts as PASSED only when it has exactly one
"RESULT COMPARISON PASSED: limit=5% (structure and cell identities matched exactly)" line, a [CHECK]
line with a non-zero value count and worst <= 5% for each of the five paper data files, no FAIL:/ERROR:
or "RESULT COMPARISON FAILED" line, and the comparator process exited 0.  Anything else (including an
unknown exit code, a different limit, or a missing data file) is not a PASS.
"""

import collections
import re
from typing import Any, Dict, List, Optional

from . import paths

COMPARATOR_PATH = "scripts/compare_results.py"
LIMIT_PERCENT = 5.0
DATA_FILES = ("fig2_data.json", "fig7_data.json", "fig8_data.json", "fig9_data.json", "table4_data.json")
PASS_RE = re.compile(r"^RESULT COMPARISON PASSED: limit=([0-9.]+)% \(structure and cell identities matched exactly\)$")
FAILED_RE = re.compile(r"^RESULT COMPARISON FAILED: (\d+) difference\(s\), limit=([0-9.]+)%$")
CHECK_RE = re.compile(r"^\[CHECK\] (\S+): (\d+) values, worst=([0-9.]+)%$")
# Format strings the parser depends on; tests require them verbatim in the pinned comparator source.
SOURCE_MARKERS = (
    "LIMIT_PERCENT = 5.0",
    '"RESULT COMPARISON PASSED: limit={LIMIT_PERCENT:g}% "',
    '"(structure and cell identities matched exactly)"',
    'f"RESULT COMPARISON FAILED: {len(problems)} difference(s), "',
    'print(f"[CHECK] {filename}: {count} values, worst={worst:.3f}%")',
)

PASSED, FAILED, ERROR, INVALID, MISSING = "PASSED", "FAILED", "ERROR", "INVALID", "MISSING"


def parse(text: Optional[str], exit_code: Optional[int]) -> Dict[str, Any]:
    """Verdict dict: verdict in PASSED/FAILED/ERROR/INVALID/MISSING plus the parsed evidence and problems."""
    res: Dict[str, Any] = collections.OrderedDict([
        ("verdict", MISSING), ("exit_code", exit_code), ("limit_percent", None), ("checks", []),
        ("pass_lines", 0), ("failed_lines", 0), ("fail_lines", 0), ("error_lines", 0), ("problems", [])])
    problems: List[str] = res["problems"]
    if not text or not text.strip():
        problems.append("comparator log is empty or missing")
        return res
    seen: Dict[str, int] = collections.Counter()
    for raw in text.splitlines():
        line = raw.rstrip("\r")
        m = PASS_RE.match(line)
        if m:
            res["pass_lines"] += 1
            res["limit_percent"] = float(m.group(1))
            continue
        m = FAILED_RE.match(line)
        if m:
            res["failed_lines"] += 1
            res["limit_percent"] = float(m.group(2))
            continue
        m = CHECK_RE.match(line)
        if m:
            seen[m.group(1)] += 1
            res["checks"].append(collections.OrderedDict([
                ("file", m.group(1)), ("values", int(m.group(2))), ("worst_percent", float(m.group(3)))]))
            continue
        if line.startswith("FAIL:"):
            res["fail_lines"] += 1
        elif line.startswith("ERROR:"):
            res["error_lines"] += 1
    if res["error_lines"] or exit_code == 2:
        res["verdict"] = ERROR
        problems.append("comparator reported a schema/IO error (exit %r)" % exit_code)
        return res
    if res["failed_lines"] or res["fail_lines"] or exit_code == 1:
        res["verdict"] = FAILED
        problems.append("comparator reported differences beyond the limit (exit %r)" % exit_code)
        return res
    if exit_code is None:
        problems.append("comparator exit code unknown")
    elif exit_code != 0:
        problems.append("comparator exit code %r" % exit_code)
    if res["pass_lines"] != 1:
        problems.append("expected exactly one RESULT COMPARISON PASSED line, found %d" % res["pass_lines"])
    if res["limit_percent"] is not None and res["limit_percent"] != LIMIT_PERCENT:
        problems.append("comparator limit %r%% is not the unmodified %g%%" % (res["limit_percent"], LIMIT_PERCENT))
    if set(seen) != set(DATA_FILES) or any(n != 1 for n in seen.values()):
        problems.append("[CHECK] lines must cover each of %s exactly once (got %s)" % (list(DATA_FILES), dict(seen)))
    for c in res["checks"]:
        if c["values"] <= 0:
            problems.append("%s compared zero values" % c["file"])
        if c["worst_percent"] > LIMIT_PERCENT + 1e-10:
            problems.append("%s worst %.3f%% exceeds %g%%" % (c["file"], c["worst_percent"], LIMIT_PERCENT))
    res["verdict"] = PASSED if not problems else INVALID
    return res


def is_passed(text: Optional[str], exit_code: Optional[int]) -> bool:
    return parse(text, exit_code)["verdict"] == PASSED


def source_problems(source: bytes) -> List[str]:
    text = source.decode("utf-8", errors="replace")
    probs = ["comparator source lacks %r" % mk for mk in SOURCE_MARKERS if mk not in text]
    files = re.search(r"DATA_FILES = \((.*?)\)", text, re.S)
    if not files or tuple(re.findall(r'"([^"]+)"', files.group(1))) != DATA_FILES:
        probs.append("comparator DATA_FILES differ from %s" % (DATA_FILES,))
    return probs


def unmodified_problems(staged_root, ae_sha: str, ae_dir=None) -> List[str]:
    """The staged comparator must be byte-identical to the pinned blob and carry the 5% limit."""
    ae_dir = paths.AE_DIR if ae_dir is None else ae_dir
    pinned = paths.ae_blob(COMPARATOR_PATH, ae_sha, ae_dir)
    probs = source_problems(pinned)
    staged = staged_root / COMPARATOR_PATH
    if not staged.is_file():
        return probs + ["staged comparator %s missing" % staged]
    if paths.sha256_file(staged) != paths.sha256_bytes(pinned):
        probs.append("staged comparator differs from the pinned %s blob" % COMPARATOR_PATH)
    return probs
