"""Repository paths, read-only git helpers for the pinned cacheflex-ae submodule, contracts import."""

import hashlib
import json
import pathlib
import subprocess
import sys
from typing import List, Optional

PKG_DIR = pathlib.Path(__file__).resolve().parent
EXP_DIR = PKG_DIR.parent                      # experiments/arm_reference_gem5
REPO_ROOT = EXP_DIR.parent.parent
AE_REL = "3rdparty/cacheflex-ae"
AE_DIR = REPO_ROOT / AE_REL
MANIFEST_PATH = EXP_DIR / "manifest" / "arm_reference_191.json"
RESULTS_DIR = REPO_ROOT / "results" / "arm_reference_gem5"
CONTRACTS_DIR = REPO_ROOT / "contracts"
SOURCE_LOCK_PATH = CONTRACTS_DIR / "source_lock.json"


class GitError(RuntimeError):
    pass


def git(args: List[str], cwd: pathlib.Path = REPO_ROOT, binary: bool = False, check: bool = True):
    """Run a read-only git command; returns stdout (str, or bytes when binary) or None if check=False fails."""
    try:
        p = subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        if check:
            raise GitError("git %s: %s" % (" ".join(args), e))
        return None
    if p.returncode != 0:
        if check:
            raise GitError("git %s (cwd %s): %s" % (" ".join(args), cwd, p.stderr.decode(errors="replace").strip()))
        return None
    return p.stdout if binary else p.stdout.decode(errors="replace").strip()


def ae_head(ae_dir: pathlib.Path = AE_DIR) -> Optional[str]:
    """HEAD of the checked-out submodule, or None when it is not initialised."""
    if not (ae_dir / ".git").exists():
        return None
    return git(["rev-parse", "HEAD"], cwd=ae_dir, check=False) or None


def ae_blob(path: str, rev: str, ae_dir: pathlib.Path = AE_DIR) -> bytes:
    """Content of <path> at the pinned commit <rev>, read from git objects (never the working tree)."""
    return git(["show", "%s:%s" % (rev, path)], cwd=ae_dir, binary=True)


def gitlink(path: str, container: pathlib.Path = REPO_ROOT) -> Optional[str]:
    """Gitlink SHA recorded for submodule <path> in <container>'s HEAD tree."""
    out = git(["ls-tree", "HEAD", "--", path], cwd=container, check=False)
    if not out:
        return None
    parts = out.split()
    return parts[2] if len(parts) >= 3 and parts[1] == "commit" else None


def source_lock_pin(path: str = AE_REL, lock_path: pathlib.Path = SOURCE_LOCK_PATH) -> Optional[str]:
    try:
        pins = json.loads(lock_path.read_text(encoding="utf-8"))["pins"]
    except (OSError, ValueError, KeyError):
        return None
    for p in pins:
        if p.get("path") == path:
            return p.get("sha")
    return None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(str(path), "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def import_contracts():
    """Import the authoritative RESULT_SCHEMA validator from contracts/ (read-only use)."""
    if str(CONTRACTS_DIR) not in sys.path:
        sys.path.insert(0, str(CONTRACTS_DIR))
    from cfcontracts import minischema  # noqa: E402
    from cfcontracts import receipt as receipt_mod  # noqa: E402
    from cfcontracts import registry as registry_mod  # noqa: E402
    return minischema, receipt_mod, registry_mod
