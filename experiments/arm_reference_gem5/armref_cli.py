#!/usr/bin/env python3
"""Launcher for the armref harness (run with python3 -I; stdlib only, Python >= 3.8)."""

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from armref.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
