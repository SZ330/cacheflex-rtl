"""Helper: run a Makefile entry-point script into a temp out-root and validate its BLOCKED receipt."""

import json
import os
import subprocess

from conftest import GENERATED, REPO_ROOT
from cfcontracts import minischema
from cfcontracts.receipt import validate_receipt


def run_blocked(tmp_path, script, *args, expected_environment):
    env = dict(os.environ, CF_OUT_ROOT=str(tmp_path / "out"))
    r = subprocess.run(["bash", str(REPO_ROOT / "scripts" / script)] + list(args), cwd=str(REPO_ROOT),
                       capture_output=True, text=True, env=env)
    assert r.returncode == 2, "expected BLOCKED (exit 2), got %d\n%s%s" % (r.returncode, r.stdout, r.stderr)
    manifests = sorted((tmp_path / "out").glob("*/*/*/manifest.json"))
    assert len(manifests) == 1, manifests
    receipt = json.loads(manifests[0].read_text())
    assert receipt["status"] == "BLOCKED" and receipt["blockers"]
    assert receipt["correctness"]["verdict"] == "NOT_RUN"
    assert validate_receipt(receipt, expected_environment=expected_environment) == []
    schema = json.loads((GENERATED / "result_receipt.schema.json").read_text())
    assert minischema.errors(schema, receipt) == []
    # a BLOCKED receipt can never be relabelled into a PASS
    assert validate_receipt(dict(receipt, status="PASS"))
    return receipt
