"""On-card U50 receipts without a card, and the readiness matrix (board_receipts.py): every required on-card test
has a valid BLOCKED receipt that carries no measurement, and the aggregate refuses gaps and invalid receipts."""

import json
import re
import sys

import pytest

import fpga_harness as h

from cfcontracts.registry import load_registry, profile_by_id

sys.path.insert(0, str(h.SCRIPTS))
import board_receipts as br  # noqa: E402

REG = load_registry()


def _run(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["board_receipts.py", *map(str, argv)])
    return br.main()


@pytest.fixture()
def blocked(tmp_path, monkeypatch):
    assert _run(monkeypatch, "blocked", "--run-id", "t", "--out-root", tmp_path / "out") == 0
    return sorted((tmp_path / "out").rglob("manifest.json"))


def test_every_on_card_test_has_a_blocked_receipt(blocked):
    got = {r["test_id"]: r for r in map(h.load, blocked)}
    want = {"U50-C%02d" % i for i in range(5)} | {"U50-V%02d" % i for i in (2, 3, 4, 5, 6, 9)} \
        | {"FPGA-HW-%02d" % i for i in range(1, 13)} | {"U50-S%02d" % i for i in range(1, 16)} \
        | {"U50-LNX-%02d" % i for i in range(1, 6)} | {"U50-W%02d" % i for i in range(1, 7)} \
        | {"U50-P%02d" % i for i in (5, 6, 7)} | {"HOST-T%02d" % i for i in range(1, 13)}
    assert set(got) == want
    for tid, r in got.items():
        assert (r["status"], r["environment"], r["correctness"]["verdict"]) == ("BLOCKED", "u50_board", "NOT_RUN")
        assert r["runtime_mode"] == "linux_guest" if "LNX" in tid else r["runtime_mode"] in ("bare_metal", "none")
        assert all(v is None for v in r["measurements"].values()), tid
        assert set(r["config"]["board"]) == {"probe", "profiles_not_run"}
        assert r["config"]["board"]["profiles_not_run"] and len(r["config"]["board"]["profiles_not_run"]) == 10


def test_matrix_is_complete_only_with_every_receipt(tmp_path, monkeypatch, blocked):
    root = tmp_path / "out"
    assert h.run_py([h.SCRIPTS / "run_u50_flow.py", "preflight", "--run-id", "p", "--out-root", root], timeout=600).returncode == 0
    out = tmp_path / "matrix.json"
    assert _run(monkeypatch, "matrix", root, "--out", out) == 1   # no build receipts yet
    assert len({x for x in json.loads(out.read_text())["missing"] if x.split()[0] in br.BUILD_TESTS}) == 3 * len(profile_by_id(REG))
    assert h.run_py([h.SCRIPTS / "run_u50_flow.py", "soc-blocked", "--all", "--run-id", "s", "--out-root", root],
                    timeout=600).returncode == 0
    assert _run(monkeypatch, "matrix", root, "--out", out) == 1   # U50-P04 also needs the shell receipts with the audit
    m = json.loads(out.read_text())
    assert {x.split()[0] for x in m["missing"]} == {"U50-P04"}
    assert _run(monkeypatch, "matrix", root, next(h.EVIDENCE.glob("*/*-u50-stub")), "--out", out) == 0
    m = json.loads(out.read_text())
    for prof, row in m["per_width_gates"].items():
        assert list(row) == list(br.PER_WIDTH)
        assert {t: e["status"] for t, e in row.items()} == dict.fromkeys(row, "BLOCKED") | {"U50-P04": "PASS"}, prof
    assert m["complete"] and list(m["builds"]) == sorted(m["builds"], key=lambda p: (
        profile_by_id(REG)[p]["vlen_bits"], profile_by_id(REG)[p]["mode"]))
    for e in list(m["board"].values()) + [x for row in m["builds"].values() for t, x in row.items() if t != "U50-P02"]:
        assert e["status"] == "BLOCKED" and re.fullmatch("[0-9a-f]{64}", e["sha256"])
        assert h.flow.sha256_file(tmp_path / e["receipt"]) == e["sha256"]
    r = h.load(blocked[0])
    r["status"] = "PASS"
    blocked[0].write_text(json.dumps(r))
    assert _run(monkeypatch, "matrix", root, "--out", out) == 1   # an invalid receipt is refused
