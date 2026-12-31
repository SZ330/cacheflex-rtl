"""The archived on-card receipts name files of the board host.  Every one of those files is here by its SHA-256: in the archive, or at
the durable place that results/phase4/u50-*-oncard-artifacts.json records (locate_oncard_artifacts.py)."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS = REPO_ROOT / "results/phase4"
ARCHIVES = {"u50-g5-oncard-*": 300, "u50-r7-oncard": 90}       # directories, and how many receipts they have at least
MAPS = {"u50-g5-oncard-*": RESULTS / "u50-g5-oncard-artifacts.json", "u50-r7-oncard": RESULTS / "u50-r7-oncard-artifacts.json"}
sys.path.insert(0, str(REPO_ROOT / "fpga/u50/scripts"))
import locate_oncard_artifacts as locate  # noqa: E402


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.mark.parametrize("archive", ARCHIVES)
def test_every_artifact_of_an_archived_receipt_can_be_found(archive):
    archived = sorted(RESULTS.glob(archive + "/**/receipt.json"))
    assert len(archived) > ARCHIVES[archive]
    kept = {sha(p) for p in RESULTS.glob(archive + "/**/*") if p.is_file()} | set(json.loads(MAPS[archive].read_text())["files"])
    lost = [(p.parent.name, a["path"]) for p in archived for r in locate.receipts(p) for a in r["artifacts"] if a["sha256"] not in kept]
    assert not lost, lost[:5]


@pytest.mark.parametrize("archive", ARCHIVES)
def test_the_recorded_places_are_durable_and_hold_these_files(archive):
    m = json.loads(MAPS[archive].read_text())
    root = Path(m["root"])
    assert root.is_absolute() and not {"worktrees", "tmp", "scratch"} & set(root.parts)
    assert m["files"] and not any(Path(f["path"]).is_absolute() or ".." in Path(f["path"]).parts for f in m["files"].values())
    if not root.is_dir():
        pytest.skip(f"{root} is not on this host")
    assert {d for d, f in m["files"].items() if sha(root / f["path"]) != d} == set()


def test_a_file_that_is_nowhere_is_an_error(tmp_path):
    run = tmp_path / "archive/run/T"
    run.mkdir(parents=True)
    (run / "boot.log").write_text("log")
    art = [{"kind": "boot_log", "path": "/home/x/boot.log", "sha256": sha(run / "boot.log")},
           {"kind": "linux_image", "path": "/home/x/Image", "sha256": hashlib.sha256(b"image").hexdigest()}]
    (run / "receipt.json").write_text(json.dumps([{"artifacts": art[:1]}, {"artifacts": art[1:]}]))      # a repeated test: a list
    store, out = tmp_path / "store", tmp_path / "map.json"
    store.mkdir()
    (store / "Image").write_text("another image")
    argv = [str(tmp_path / "archive"), "--search", str(store), "--out", str(out)]
    with pytest.raises(SystemExit, match="/home/x/Image"):
        locate.main(argv)
    assert not out.exists()
    (store / "kept").mkdir()
    (store / "kept/Image").write_text("image")
    assert locate.main(argv) == 0
    m = json.loads(out.read_text())
    assert m["root"] == str(store) and m["files"] == {art[1]["sha256"]: {"kind": "linux_image", "path": "kept/Image"}}
