"""Shared fixtures for the CacheFlex contract / receipt test suites."""

import json
import pathlib
import re
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTRACTS = REPO_ROOT / "contracts"
GENERATED = CONTRACTS / "generated"
if str(CONTRACTS) not in sys.path:
    sys.path.insert(0, str(CONTRACTS))

from cfcontracts.registry import load_registry  # noqa: E402

_C_DEFINE = re.compile(r"^#define\s+(CF_\w+)\s+(.+?)\s*(?:/\*.*\*/)?$")
_C_INT = re.compile(r"^\(?\s*(0x[0-9A-Fa-f]+|\d+)(?:u|ull|ul)?\s*\)?$")
_SCALA_VAL = re.compile(r"^\s*val\s+(\w+)\s*:\s*(Int|Long|String|Boolean)\s*=\s*(.+?)\s*$")


def parse_c_defines(path: pathlib.Path) -> dict:
    """Integer and string object-like CF_* macros of a generated header."""
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _C_DEFINE.match(line)
        if not m or "(" in m.group(1):
            continue
        val = m.group(2).strip()
        im = _C_INT.match(val)
        if im:
            out[m.group(1)] = int(im.group(1), 0)
        elif val.startswith('"') and val.endswith('"'):
            out[m.group(1)] = val[1:-1]
        else:
            sm = re.fullmatch(r"\(1u << (\d+)\)", val)
            if sm:
                out[m.group(1)] = 1 << int(sm.group(1))
    return out


def parse_scala_objects(path: pathlib.Path) -> dict:
    """{object name: {val name: value}} for the generated CacheFlexContracts.scala."""
    out = {}
    stack = []
    for line in path.read_text(encoding="utf-8").splitlines():
        om = re.match(r"^\s*object\s+(\w+)\s*\{", line)
        if om:
            stack.append(om.group(1))
            out.setdefault(om.group(1), {})
            continue
        vm = _SCALA_VAL.match(line)
        if vm and stack:
            kind, raw = vm.group(2), vm.group(3)
            if kind in ("Int", "Long"):
                val = int(raw.rstrip("L"), 0)
            elif kind == "Boolean":
                val = raw == "true"
            else:
                val = raw.strip('"')
            out[stack[-1]][vm.group(1)] = val
        if re.match(r"^\s*\}\s*$", line) and stack:
            stack.pop()
    return out


@pytest.fixture(scope="session")
def reg():
    return load_registry()


@pytest.fixture(scope="session")
def asm_table():
    return json.loads((GENERATED / "cacheflex_asm_table.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def c_isa():
    return parse_c_defines(GENERATED / "cacheflex_isa.h")


@pytest.fixture(scope="session")
def scala():
    return parse_scala_objects(GENERATED / "CacheFlexContracts.scala")


@pytest.fixture(scope="session")
def receipt_schema():
    return json.loads((GENERATED / "result_receipt.schema.json").read_text(encoding="utf-8"))
