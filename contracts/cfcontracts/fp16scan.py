"""guest_abi.fp16_isa_gating enforcement: find scalar half-precision instructions in objdump output.

BOOM implements no scalar FP16 (Zfh/Zfhmin) instructions, so guest objects must never contain
FLH/FSH, FCVT.*.H / FCVT.H.*, FMV.X.H / FMV.H.X or other scalar *.h FP ops.  Vector ops (v*) are
never matched.
"""

import re
from typing import List, Tuple

# objdump -d line: "   1c:\t02849457          \tvfadd.vv\tv8,v8,v9"
_LINE = re.compile(r"^\s*[0-9a-f]+:\s+[0-9a-f]+(?:\s+[0-9a-f]+)*\s+([a-z][a-z0-9.]*)\b", re.I)
_SCALAR_FP16 = re.compile(r"^(flh|fsh|f[a-z]+(\.[a-z]+)*\.h(\.[a-z]+)?)$")


def scalar_fp16_hits(objdump_text: str) -> List[Tuple[str, str]]:
    hits = []
    for line in objdump_text.splitlines():
        m = _LINE.match(line)
        if m and _SCALAR_FP16.match(m.group(1).lower()):
            hits.append((m.group(1), line.strip()))
    return hits
