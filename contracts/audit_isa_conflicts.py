#!/usr/bin/env python3
"""Freeze / verify the CacheFlex ISA, CSR and cause conflict audit (contracts/conflict_audit.json).

  --write   rescan the pinned Chipyard sources (read-only) and rewrite conflict_audit.json
  --check   verify conflict_audit.json against the registry; when the Chipyard sources are
            checked out, also rescan them and require a byte-identical result
"""

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from cfcontracts.audit import (SourcesUnavailable, build_audit, inputs_match,  # noqa: E402
                               recheck_against_frozen, sources_available)
from cfcontracts.registry import CONTRACTS_DIR, REPO_ROOT, load_registry  # noqa: E402

AUDIT_PATH = CONTRACTS_DIR / "conflict_audit.json"


def render(audit) -> str:
    return json.dumps(audit, indent=2) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    ap.add_argument("--require-sources", action="store_true",
                    help="fail instead of falling back to offline verification when sources are absent")
    args = ap.parse_args(argv)
    reg = load_registry()

    if args.write:
        try:
            audit = build_audit(reg, REPO_ROOT)
        except SourcesUnavailable as e:
            print("audit: cannot write, %s" % e, file=sys.stderr)
            return 2
        AUDIT_PATH.write_text(render(audit), encoding="utf-8")
        print("audit: wrote %s (isa=%s csr=%s cause=%s, %d gated conflicts)"
              % (AUDIT_PATH.relative_to(REPO_ROOT), audit["isa"]["verdict"], audit["csr"]["verdict"],
                 audit["cause"]["verdict"], len(audit["isa"]["gated_conflicts"])))
        return 0 if audit["isa"]["verdict"] == audit["csr"]["verdict"] == audit["cause"]["verdict"] == "PASS" else 1

    if not AUDIT_PATH.is_file():
        print("audit: %s missing" % AUDIT_PATH.relative_to(REPO_ROOT), file=sys.stderr)
        return 1
    frozen_text = AUDIT_PATH.read_text(encoding="utf-8")
    frozen = json.loads(frozen_text)
    errors = recheck_against_frozen(reg, frozen)
    live = sources_available(REPO_ROOT)
    if live:
        errors += inputs_match(frozen, REPO_ROOT)
        if render(build_audit(reg, REPO_ROOT)) != frozen_text:
            errors.append("live rescan differs from conflict_audit.json (rerun --write)")
    elif args.require_sources:
        errors.append("Chipyard sources not checked out and --require-sources given")
    for e in errors:
        print("audit: ERROR %s" % e, file=sys.stderr)
    if errors:
        return 1
    print("audit: conflict_audit.json consistent with registry v%s (%s)"
          % (reg["registry"]["registry_version"], "live rescan identical" if live else
             "offline: sources not checked out, verified against frozen upstream evidence"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
