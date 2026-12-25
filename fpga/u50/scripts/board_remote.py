#!/usr/bin/env python3
"""The build-host side of an on-card session: copy the deployment bundle to the board host, start it there, copy all results back.

  board_remote.py push    --bundle DIR                   rsync the bundle (never kernels/) and check every hash over there
  board_remote.py build   --bundle DIR                   compile the host tools there against the installed XRT
  board_remote.py run     --bundle DIR --session NAME --device BDF --mgmt BDF [-- further arguments of board_session.py run]
  board_remote.py collect --bundle DIR --session NAME    rsync the whole session back and write COLLECTED.json (SHA-256 index)

  common: [--host HOST] [--remote-root DIR] [--results DIR] [--execute --authorized-by "who, when"]

Without --execute it only prints the commands.  They open a remote shell on the board host, which the owner of that host has to
allow: --authorized-by records who did.  Where a session is not allowed to use remote shells (the project's command hook refuses
them), do not run this script there to get around that; start board_session.py on the board host itself.

What runs over there is board_session.py of the bundle, with its rules: the preflight U50-B01..B08 first, ascending VLEN, BL
before CF, volatile programming only, a stop at 75 W, at a temperature limit and when telemetry is lost.  Nothing is
synthesized, linked or simulated there.  Remote directory: <remote root>/<bundle id>, results in results/<session>.
`collect` puts receipts, console and host logs, telemetry and session.json into <results>/<bundle id>/<session>.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import subprocess
import sys
import time
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HOST = "user@u50-board-host.local"
XRT = "source /opt/xilinx/xrt/setup.sh > /dev/null"
BDF = re.compile(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]")


def bundle_id(bundle: Path) -> str:
    bid = json.loads((bundle / "INDEX.json").read_text())["bundle_id"]
    if not re.fullmatch(r"[A-Za-z0-9][\w.-]*", bid):      # it becomes a directory name in a remote shell
        raise SystemExit(f"board_remote: unusable bundle id {bid!r}")
    return bid


def commands(a, extra: list[str]) -> list[list[str]]:
    bid = bundle_id(a.bundle)
    there, session = f"{a.remote_root}/{bid}", a.session

    def remote(text: str) -> list[str]:
        return ["ssh", a.host, "bash -c " + shlex.quote(f"cd {there} && {text}")]     # whatever the login shell is
    if a.action == "push":
        return [["ssh", a.host, f"mkdir -p {there}"],
                ["rsync", "-a", "--checksum", "--exclude", "/kernels", f"{a.bundle.resolve()}/", f"{a.host}:{there}/"],
                remote("python3 board_session.py check")]
    if a.action == "build":
        return [remote(f"{XRT} && python3 board_session.py build")]
    if a.action == "run":
        out = f"results/{session}"
        words = ["python3", "board_session.py", "run", "--device", a.device, "--mgmt", a.mgmt, "--out", out, *extra]
        # output goes to a file over there, so a dropped connection cannot end the session through a broken pipe
        return [remote(f"mkdir -p results && mkdir {out} && {XRT} && "                # a session name is used once
                       f"{{ {' '.join(map(shlex.quote, words))} > {out}/console.log 2>&1; rc=$?; "
                       f"tail -n 40 {out}/console.log; exit $rc; }}")]
    src, dst = f"{a.host}:{there}/results/{session}/", str(a.results.resolve() / bid / session) + "/"
    return [["rsync", "-a", "--checksum", src, dst],
            ["rsync", "-a", "--checksum", "--dry-run", "--itemize-changes", src, dst]]    # prints what still differs: nothing


def index_results(dst: Path, a, bid: str) -> None:
    files = [OrderedDict([("path", str(p.relative_to(dst))), ("bytes", p.stat().st_size),
                          ("sha256", hashlib.sha256(p.read_bytes()).hexdigest())])
             for p in sorted(dst.rglob("*")) if p.is_file() and p.name != "COLLECTED.json"]
    (dst / "COLLECTED.json").write_text(json.dumps(OrderedDict([
        ("schema", "u50-collected-session/1"), ("bundle_id", bid), ("session", a.session), ("host", a.host),
        ("authorized_by", a.authorized_by), ("collected_utc", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        ("files", files)]), indent=1) + "\n")
    print(f"{len(files)} files -> {dst}")


def main(argv=None, call=subprocess.run) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=("push", "build", "run", "collect"))
    ap.add_argument("--bundle", type=Path, required=True)
    ap.add_argument("--host", default=HOST)
    ap.add_argument("--remote-root", default="cacheflex_u50_runs", help="relative to the home directory over there")
    ap.add_argument("--results", type=Path, default=ROOT / "results/phase4")
    ap.add_argument("--session", help="name of the results directory, for example 20261225T100000Z-vlen128")
    ap.add_argument("--device", help="run: PCIe address of the user function")
    ap.add_argument("--mgmt", help="run: PCIe address of the management function")
    ap.add_argument("--execute", action="store_true", help="run the commands instead of printing them")
    ap.add_argument("--authorized-by", help="who allowed remote shells on the board host for this session, and when")
    argv = list(sys.argv[1:] if argv is None else argv)
    cut = argv.index("--") if "--" in argv else len(argv)
    a, extra = ap.parse_args(argv[:cut]), argv[cut + 1:]
    if a.action in ("run", "collect") and not re.fullmatch(r"[A-Za-z0-9][\w.-]*", a.session or ""):
        ap.error("run and collect need --session NAME (letters, digits, . _ -)")
    if a.action == "run" and not (BDF.fullmatch(a.device or "") and BDF.fullmatch(a.mgmt or "")):
        ap.error("run needs --device and --mgmt as dddd:bb:dd.f")
    if extra and a.action != "run":
        ap.error("only run takes further arguments")
    if a.execute and not a.authorized_by:
        ap.error("--execute needs --authorized-by")
    if not re.fullmatch(r"[\w./-]+", a.remote_root) or not re.fullmatch(r"[\w.@-]+", a.host) or a.host.startswith("-"):
        ap.error("unusable --remote-root or --host")
    bid = bundle_id(a.bundle)
    for cmd in commands(a, extra):
        print("+ " + " ".join(map(shlex.quote, cmd)), flush=True)
        if not a.execute:
            continue
        if a.action == "collect":
            (a.results / bid / a.session).mkdir(parents=True, exist_ok=True)
        check = "--itemize-changes" in cmd
        r = call(cmd, **(dict(stdout=subprocess.PIPE, universal_newlines=True) if check else {}))
        if check and r.returncode == 0 and r.stdout.strip():
            print("still different after the copy:\n" + r.stdout)
            return 1
        if r.returncode:
            return r.returncode
    if a.execute and a.action == "collect":
        index_results(a.results / bid / a.session, a, bid)
    return 0


if __name__ == "__main__":
    sys.exit(main())
