#!/usr/bin/env python3
"""Where the files are that archived on-card receipts name by a path of the board host.

  locate_oncard_artifacts.py ARCHIVE_DIR... --search DIR --out FILE

A receipt is archived as the board session wrote it, so its artifact paths are those of the board host.  The digests are what counts:
every artifact must be a file of the archive or a file below DIR with the recorded SHA-256.  FILE names the ones below DIR, relative to
it.  An artifact that is in neither is an error, and nothing is written.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_u50_flow as flow  # noqa: E402


def receipts(p: Path) -> list:
    """a repeated test writes one receipt per iteration, as a list"""
    r = json.loads(p.read_text())
    return r if isinstance(r, list) else [r]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("archives", nargs="+", type=Path)
    ap.add_argument("--search", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    root = a.search.resolve()
    if not root.is_dir():
        raise SystemExit(f"--search {root} is not a directory")
    here = [p for d in a.archives for p in sorted(d.rglob("*")) if p.is_file()]
    named = [x for p in here if p.name == "receipt.json" for r in receipts(p) for x in r["artifacts"]]
    archived = {flow.sha256_file(p) for p in here}
    outside = {x["sha256"]: x for x in named if x["sha256"] not in archived}
    names = {Path(x["path"]).name for x in outside.values()}
    kept = {}
    for d, _, files in sorted(os.walk(root)):
        for p in (Path(d) / n for n in sorted(files) if n in names or Path(n).suffix in (".elf", ".dtb")):
            if p.is_file():
                kept.setdefault(flow.sha256_file(p), p)
    lost = [x["path"] for d, x in outside.items() if d not in kept]
    if lost:
        raise SystemExit(f"{len(lost)} files are in no archive and not below {root}: {', '.join(lost[:5])}")
    m = OrderedDict([("title", "files that the archived on-card receipts name by a path of the board host, by SHA-256"),
                     ("made_by", "fpga/u50/scripts/locate_oncard_artifacts.py"), ("root", str(root)),
                     ("files", OrderedDict((d, OrderedDict([("kind", x["kind"]), ("path", str(kept[d].relative_to(root)))]))
                                           for d, x in sorted(outside.items(), key=lambda i: (i[1]["kind"], str(kept[i[0]])))))])
    a.out.write_text(json.dumps(m, indent=2) + "\n")
    print(f"{len(named)} artifacts named: {len({x['sha256'] for x in named}) - len(outside)} files are archived, {len(outside)} below {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
