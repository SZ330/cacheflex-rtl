#!/usr/bin/env python3
"""Validate RESULT_SCHEMA receipts (fail closed).

Each receipt must satisfy both the generated JSON Schema
(contracts/generated/result_receipt.schema.json) and the registry-driven validator
(contracts/cfcontracts/receipt.py, which additionally hashes artifacts on disk).

exit 0: all receipts accepted; 1: at least one rejected; 2: usage / IO error.
"""

import argparse
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from cfcontracts import minischema  # noqa: E402
from cfcontracts.receipt import validate_receipt  # noqa: E402
from cfcontracts.registry import GENERATED_DIR, load_registry  # noqa: E402

SCHEMA_PATH = GENERATED_DIR / "result_receipt.schema.json"


class NonStandardConstant(ValueError):
    pass


def _reject_constant(name: str):
    raise NonStandardConstant(name)


def check_one(path: str, reg, schema, base_dir, expected_env):
    with open(path, "r", encoding="utf-8") as f:
        try:
            receipt = json.load(f, parse_constant=_reject_constant)
        except NonStandardConstant as e:
            return ["receipt is not strict JSON: %s is not a JSON number" % e]
    errs = ["schema: " + e for e in minischema.errors(schema, receipt)]
    root = base_dir if base_dir is not None else os.path.dirname(os.path.abspath(path))
    errs += validate_receipt(receipt, reg, base_dir=root, expected_environment=expected_env)
    return errs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("receipts", nargs="+", help="manifest.json receipt file(s)")
    ap.add_argument("--base-dir", help="directory artifact paths are relative to (default: receipt directory)")
    ap.add_argument("--expected-environment", help="reject receipts from any other environment")
    args = ap.parse_args(argv)
    reg = load_registry()
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    rc = 0
    for p in args.receipts:
        try:
            errs = check_one(p, reg, schema, args.base_dir, args.expected_environment)
        except (OSError, ValueError) as e:
            print("%s: ERROR %s" % (p, e), file=sys.stderr)
            return 2
        if errs:
            rc = 1
            print("%s: REJECTED" % p)
            for e in errs:
                print("  - %s" % e)
        else:
            print("%s: ACCEPTED" % p)
    return rc


if __name__ == "__main__":
    sys.exit(main())
