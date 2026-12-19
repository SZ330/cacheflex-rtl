"""C struct layout and Linux ioctl number computation for registry structs."""

import re
from typing import Any, Dict, List, Tuple

_SCALAR = {"u32": (4, 4), "u64": (8, 8), "char": (1, 1)}
_IOC_DIR = {"W": 1, "R": 2, "RW": 3}


def parse_type(t: str) -> Tuple[str, int]:
    m = re.fullmatch(r"(u32|u64|char)(?:\[(\d+)\])?", t)
    if not m:
        raise ValueError("unsupported field type %r" % t)
    return m.group(1), int(m.group(2)) if m.group(2) else 1


def struct_layout(fields: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    """Natural-alignment layout (LP64). Returns ([{name,type,offset,size}], total_size)."""
    out = []
    off = 0
    max_align = 1
    for f in fields:
        base, count = parse_type(f["type"])
        size, align = _SCALAR[base]
        max_align = max(max_align, align)
        off = (off + align - 1) // align * align
        out.append({"name": f["name"], "type": f["type"], "base": base, "count": count,
                    "offset": off, "size": size * count})
        off += size * count
    total = (off + max_align - 1) // max_align * max_align
    return out, total


def struct_by_name(reg: Dict[str, Any], name: str) -> Dict[str, Any]:
    for s in reg["linux_uapi"]["structs"]:
        if s["name"] == name:
            return s
    raise KeyError(name)


def ioctl_number(reg: Dict[str, Any], cmd: Dict[str, Any]) -> int:
    _, size = struct_layout(struct_by_name(reg, cmd["struct"])["fields"])
    if size >= (1 << 14):
        raise ValueError("ioctl struct too large")
    typ = int(reg["linux_uapi"]["ioctl_type"], 0)
    return (_IOC_DIR[cmd["dir"]] << 30) | (size << 16) | (typ << 8) | cmd["nr"]
