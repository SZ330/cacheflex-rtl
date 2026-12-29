"""Which OP-V words (opcode 0x57) are instructions of RVV 1.0 with Zvfh, written from the RVV 1.0 instruction listing.

static_name(word)          the mnemonic, or None for a word that is reserved whatever vtype says
illegal_reason(word, ...)  why the word raises illegal_instruction with the given vtype / vstart, or None

The independent references are the pinned binutils (objdump_names(): tests/rtl compares every funct6 / funct3 / vm / vs1
combination) and the RTL itself (scripts/opv_decode.py).  Nothing here is derived from the RTL's own tables.  Vector
crypto (Zvb*, Zvk*) and the BF16 extensions are not implemented by Ocelot: their OP-V words are reserved here."""
import os
import re
import subprocess
import tempfile

OPIVV, OPFVV, OPMVV, OPIVI, OPIVX, OPFVF, OPMVX, OPCFG = range(8)
ANY, V0, V1 = (0, 1), (0,), (1,)               # vm values a mnemonic may have

# funct6 -> stem, the operand forms (V = .vv/.vs, X = .vx, I = .vi) and vm values of the integer group (OPI)
OPI = {
    0x00: ("vadd", "VXI", ANY), 0x02: ("vsub", "VX", ANY), 0x03: ("vrsub", "XI", ANY), 0x04: ("vminu", "VX", ANY),
    0x05: ("vmin", "VX", ANY), 0x06: ("vmaxu", "VX", ANY), 0x07: ("vmax", "VX", ANY), 0x09: ("vand", "VXI", ANY),
    0x0A: ("vor", "VXI", ANY), 0x0B: ("vxor", "VXI", ANY), 0x0C: ("vrgather", "VXI", ANY),
    0x0E: ("vslideup", "XI", ANY), 0x0F: ("vslidedown", "XI", ANY), 0x10: ("vadc", "VXI", V0),
    0x11: ("vmadc", "VXI", ANY), 0x12: ("vsbc", "VX", V0), 0x13: ("vmsbc", "VX", ANY), 0x17: ("vmerge", "VXI", V0),
    0x18: ("vmseq", "VXI", ANY), 0x19: ("vmsne", "VXI", ANY), 0x1A: ("vmsltu", "VX", ANY), 0x1B: ("vmslt", "VX", ANY),
    0x1C: ("vmsleu", "VXI", ANY), 0x1D: ("vmsle", "VXI", ANY), 0x1E: ("vmsgtu", "XI", ANY), 0x1F: ("vmsgt", "XI", ANY),
    0x20: ("vsaddu", "VXI", ANY), 0x21: ("vsadd", "VXI", ANY), 0x22: ("vssubu", "VX", ANY), 0x23: ("vssub", "VX", ANY),
    0x25: ("vsll", "VXI", ANY), 0x27: ("vsmul", "VX", ANY), 0x28: ("vsrl", "VXI", ANY), 0x29: ("vsra", "VXI", ANY),
    0x2A: ("vssrl", "VXI", ANY), 0x2B: ("vssra", "VXI", ANY), 0x2C: ("vnsrl", "VXI", ANY), 0x2D: ("vnsra", "VXI", ANY),
    0x2E: ("vnclipu", "VXI", ANY), 0x2F: ("vnclip", "VXI", ANY), 0x30: ("vwredsumu", "V", ANY),
    0x31: ("vwredsum", "V", ANY)}
# integer multiply / reduction / mask group (OPM)
OPM = {
    0x00: ("vredsum", "V", ANY), 0x01: ("vredand", "V", ANY), 0x02: ("vredor", "V", ANY), 0x03: ("vredxor", "V", ANY),
    0x04: ("vredminu", "V", ANY), 0x05: ("vredmin", "V", ANY), 0x06: ("vredmaxu", "V", ANY), 0x07: ("vredmax", "V", ANY),
    0x08: ("vaaddu", "VX", ANY), 0x09: ("vaadd", "VX", ANY), 0x0A: ("vasubu", "VX", ANY), 0x0B: ("vasub", "VX", ANY),
    0x0E: ("vslide1up", "X", ANY), 0x0F: ("vslide1down", "X", ANY), 0x17: ("vcompress", "V", V1),
    0x18: ("vmandn", "V", V1), 0x19: ("vmand", "V", V1), 0x1A: ("vmor", "V", V1), 0x1B: ("vmxor", "V", V1),
    0x1C: ("vmorn", "V", V1), 0x1D: ("vmnand", "V", V1), 0x1E: ("vmnor", "V", V1), 0x1F: ("vmxnor", "V", V1),
    0x20: ("vdivu", "VX", ANY), 0x21: ("vdiv", "VX", ANY), 0x22: ("vremu", "VX", ANY), 0x23: ("vrem", "VX", ANY),
    0x24: ("vmulhu", "VX", ANY), 0x25: ("vmul", "VX", ANY), 0x26: ("vmulhsu", "VX", ANY), 0x27: ("vmulh", "VX", ANY),
    0x29: ("vmadd", "VX", ANY), 0x2B: ("vnmsub", "VX", ANY), 0x2D: ("vmacc", "VX", ANY), 0x2F: ("vnmsac", "VX", ANY),
    0x30: ("vwaddu", "VX", ANY), 0x31: ("vwadd", "VX", ANY), 0x32: ("vwsubu", "VX", ANY), 0x33: ("vwsub", "VX", ANY),
    0x34: ("vwaddu.w", "VX", ANY), 0x35: ("vwadd.w", "VX", ANY), 0x36: ("vwsubu.w", "VX", ANY),
    0x37: ("vwsub.w", "VX", ANY), 0x38: ("vwmulu", "VX", ANY), 0x3A: ("vwmulsu", "VX", ANY), 0x3B: ("vwmul", "VX", ANY),
    0x3C: ("vwmaccu", "VX", ANY), 0x3D: ("vwmacc", "VX", ANY), 0x3E: ("vwmaccus", "X", ANY),
    0x3F: ("vwmaccsu", "VX", ANY)}
# floating-point group (OPF; X = .vf)
OPF = {
    0x00: ("vfadd", "VX", ANY), 0x01: ("vfredusum", "V", ANY), 0x02: ("vfsub", "VX", ANY), 0x03: ("vfredosum", "V", ANY),
    0x04: ("vfmin", "VX", ANY), 0x05: ("vfredmin", "V", ANY), 0x06: ("vfmax", "VX", ANY), 0x07: ("vfredmax", "V", ANY),
    0x08: ("vfsgnj", "VX", ANY), 0x09: ("vfsgnjn", "VX", ANY), 0x0A: ("vfsgnjx", "VX", ANY),
    0x0E: ("vfslide1up", "X", ANY), 0x0F: ("vfslide1down", "X", ANY), 0x17: ("vfmerge", "X", V0),
    0x18: ("vmfeq", "VX", ANY), 0x19: ("vmfle", "VX", ANY), 0x1B: ("vmflt", "VX", ANY), 0x1C: ("vmfne", "VX", ANY),
    0x1D: ("vmfgt", "X", ANY), 0x1F: ("vmfge", "X", ANY), 0x20: ("vfdiv", "VX", ANY), 0x21: ("vfrdiv", "X", ANY),
    0x24: ("vfmul", "VX", ANY), 0x27: ("vfrsub", "X", ANY), 0x28: ("vfmadd", "VX", ANY), 0x29: ("vfnmadd", "VX", ANY),
    0x2A: ("vfmsub", "VX", ANY), 0x2B: ("vfnmsub", "VX", ANY), 0x2C: ("vfmacc", "VX", ANY), 0x2D: ("vfnmacc", "VX", ANY),
    0x2E: ("vfmsac", "VX", ANY), 0x2F: ("vfnmsac", "VX", ANY), 0x30: ("vfwadd", "VX", ANY),
    0x31: ("vfwredusum", "V", ANY), 0x32: ("vfwsub", "VX", ANY), 0x33: ("vfwredosum", "V", ANY),
    0x34: ("vfwadd.w", "VX", ANY), 0x36: ("vfwsub.w", "VX", ANY), 0x38: ("vfwmul", "VX", ANY),
    0x3C: ("vfwmacc", "VX", ANY), 0x3D: ("vfwnmacc", "VX", ANY), 0x3E: ("vfwmsac", "VX", ANY),
    0x3F: ("vfwnmsac", "VX", ANY)}
# unary groups: (funct3, funct6) -> {vs1: (mnemonic, vm values)}
UNARY = {
    (OPMVV, 0x10): {0: ("vmv.x.s", V1), 16: ("vcpop.m", ANY), 17: ("vfirst.m", ANY)},
    (OPMVV, 0x12): {2: ("vzext.vf8", ANY), 3: ("vsext.vf8", ANY), 4: ("vzext.vf4", ANY), 5: ("vsext.vf4", ANY),
                    6: ("vzext.vf2", ANY), 7: ("vsext.vf2", ANY)},
    (OPMVV, 0x14): {1: ("vmsbf.m", ANY), 2: ("vmsof.m", ANY), 3: ("vmsif.m", ANY), 16: ("viota.m", ANY),
                    17: ("vid.v", ANY)},
    (OPFVV, 0x10): {0: ("vfmv.f.s", V1)},
    (OPFVV, 0x12): {0: ("vfcvt.xu.f.v", ANY), 1: ("vfcvt.x.f.v", ANY), 2: ("vfcvt.f.xu.v", ANY),
                    3: ("vfcvt.f.x.v", ANY), 6: ("vfcvt.rtz.xu.f.v", ANY), 7: ("vfcvt.rtz.x.f.v", ANY),
                    8: ("vfwcvt.xu.f.v", ANY), 9: ("vfwcvt.x.f.v", ANY), 10: ("vfwcvt.f.xu.v", ANY),
                    11: ("vfwcvt.f.x.v", ANY), 12: ("vfwcvt.f.f.v", ANY), 14: ("vfwcvt.rtz.xu.f.v", ANY),
                    15: ("vfwcvt.rtz.x.f.v", ANY), 16: ("vfncvt.xu.f.w", ANY), 17: ("vfncvt.x.f.w", ANY),
                    18: ("vfncvt.f.xu.w", ANY), 19: ("vfncvt.f.x.w", ANY), 20: ("vfncvt.f.f.w", ANY),
                    21: ("vfncvt.rod.f.f.w", ANY), 22: ("vfncvt.rtz.xu.f.w", ANY), 23: ("vfncvt.rtz.x.f.w", ANY)},
    (OPFVV, 0x13): {0: ("vfsqrt.v", ANY), 4: ("vfrsqrt7.v", ANY), 5: ("vfrec7.v", ANY), 16: ("vfclass.v", ANY)}}
SUFFIX = {OPIVV: ".vv", OPIVX: ".vx", OPIVI: ".vi", OPMVV: ".vv", OPMVX: ".vx", OPFVV: ".vv", OPFVF: ".vf"}


def fields(w):
    return dict(f6=w >> 26 & 63, vm=w >> 25 & 1, vs2=w >> 20 & 31, vs1=w >> 15 & 31, f3=w >> 12 & 7, vd=w >> 7 & 31)


def encode(f6, f3, vm=1, vd=8, vs2=16, vs1=24):
    return f6 << 26 | vm << 25 | vs2 << 20 | vs1 << 15 | f3 << 12 | vd << 7 | 0x57


def static_name(w):
    """Mnemonic of an OP-V word, None if it is reserved for every vtype."""
    f = fields(w)
    f3, f6, vm, vs1, vs2 = f["f3"], f["f6"], f["vm"], f["vs1"], f["vs2"]
    if f3 == OPCFG:
        return "vsetvli" if not w >> 31 else "vsetivli" if w >> 30 == 3 else "vsetvl" if w >> 25 == 0x40 else None
    if (f3, f6) in UNARY:
        name, vms = UNARY[(f3, f6)].get(vs1, (None, ()))
        return name if vm in vms and (name != "vid.v" or vs2 == 0) else None
    if f6 == 0x10 and f3 in (OPMVX, OPFVF):                                        # VRXUNARY0 / VRFUNARY0
        return {OPMVX: "vmv.s.x", OPFVF: "vfmv.s.f"}[f3] if vs2 == 0 and vm == 1 else None
    if f3 == OPIVI and f6 == 0x27:
        return "vmv%dr.v" % (vs1 + 1) if vm == 1 and vs1 in (0, 1, 3, 7) else None
    if f3 == OPIVV and f6 == 0x0E:
        return "vrgatherei16.vv"
    if f6 == 0x17 and vm == 1 and f3 in (OPIVV, OPIVX, OPIVI, OPFVF):              # vmv.v.* / vfmv.v.f: vs2 = v0
        return {OPIVV: "vmv.v.v", OPIVX: "vmv.v.x", OPIVI: "vmv.v.i", OPFVF: "vfmv.v.f"}[f3] if vs2 == 0 else None
    table = OPI if f3 in (OPIVV, OPIVX, OPIVI) else OPM if f3 in (OPMVV, OPMVX) else OPF
    form = "V" if f3 in (OPIVV, OPMVV, OPFVV) else "I" if f3 == OPIVI else "X"
    stem, forms, vms = table.get(f6, (None, "", ()))
    return stem + SUFFIX[f3] if form in forms and vm in vms else None


# ---- with vtype ------------------------------------------------------------------------------------------------------
LMUL_LOG2 = {0: 0, 1: 1, 2: 2, 3: 3, 5: -3, 6: -2, 7: -1}
WIDEN2 = re.compile(r"vf?w(add|sub|mul|macc|nmacc|msac|nmsac)")
FP_FROM_8 = ("vfwcvt.f.xu.v", "vfwcvt.f.x.v")                       # int8 -> FP16
FP_TO_8 = ("vfncvt.xu.f.w", "vfncvt.x.f.w", "vfncvt.rtz.xu.f.w", "vfncvt.rtz.x.f.w")
NO_VSTART = ("vcpop.m", "vfirst.m", "vmsbf.m", "vmsof.m", "vmsif.m", "viota.m", "vcompress.vv")


def vtype_fields(vtype):
    """(SEW as log2 bytes, log2 LMUL) or None for a vtype that sets vill (ELEN = 64)."""
    sew, lm = vtype >> 3 & 7, LMUL_LOG2.get(vtype & 7)
    return None if sew > 3 or lm is None or lm < sew - 3 else (sew, lm)


def operands(w, name, sew, lm):
    """{operand: (first register, log2 EMUL, log2 EEW bytes; EEW None = mask)} of vd, vs2, vs1."""
    f = fields(w)
    f3 = f["f3"]
    vd, vs2, vs1 = (f["vd"], lm, sew), (f["vs2"], lm, sew), (f["vs1"], lm, sew)
    has_vs1 = f3 in (OPIVV, OPMVV, OPFVV)
    if name.startswith("vmv") and name.endswith("r.v"):
        n = {1: 0, 2: 1, 4: 2, 8: 3}[f["vs1"] + 1]
        return dict(vd=(f["vd"], n, sew), vs2=(f["vs2"], n, sew))
    if name in ("vmv.x.s", "vfmv.f.s"):
        return dict(vs2=(f["vs2"], 0, sew))
    if name in ("vmv.s.x", "vfmv.s.f"):
        return dict(vd=(f["vd"], 0, sew))
    if name in ("vcpop.m", "vfirst.m"):
        return dict(vs2=(f["vs2"], 0, None))
    if name in ("vmsbf.m", "vmsof.m", "vmsif.m"):
        return dict(vd=(f["vd"], 0, None), vs2=(f["vs2"], 0, None))
    if name == "viota.m":
        return dict(vd=vd, vs2=(f["vs2"], 0, None))
    if name == "vid.v":
        return dict(vd=vd)
    if f3 == OPMVV and 0x18 <= f["f6"] <= 0x1F:
        return {k: (f[k], 0, None) for k in ("vd", "vs2", "vs1")}
    if name.startswith(("vmv.v", "vfmv.v")):
        return dict(vd=vd, vs1=vs1) if has_vs1 else dict(vd=vd)
    if "red" in name:
        wide = name.startswith(("vwred", "vfwred"))
        return dict(vd=(f["vd"], 0, sew + wide), vs2=vs2, vs1=(f["vs1"], 0, sew + wide))
    if name.startswith(("vzext", "vsext")):
        k = {"2": 1, "4": 2, "8": 3}[name[-1]]
        return dict(vd=vd, vs2=(f["vs2"], lm - k, sew - k))
    if (f3, f["f6"]) in UNARY:                                                      # conversions, sqrt, class
        if name.startswith("vfw"):
            vd = (f["vd"], lm + 1, sew + 1)
        if name.startswith("vfn"):
            vs2 = (f["vs2"], lm + 1, sew + 1)
        return dict(vd=vd, vs2=vs2)
    if WIDEN2.match(name):
        vd = (f["vd"], lm + 1, sew + 1)
        if ".w." in name:
            vs2 = (f["vs2"], lm + 1, sew + 1)
    elif name.startswith(("vnsr", "vnclip")):
        vs2 = (f["vs2"], lm + 1, sew + 1)
    elif name.startswith(("vmadc", "vmsbc", "vms", "vmf")):
        vd = (f["vd"], 0, None)
    elif name.startswith("vrgatherei16"):
        vs1 = (f["vs1"], lm + 1 - sew, 1)
    elif name.startswith("vcompress"):
        vs1 = (f["vs1"], 0, None)
    return dict(vd=vd, vs2=vs2, vs1=vs1) if has_vs1 else dict(vd=vd, vs2=vs2)


def illegal_reason(w, vtype, vstart=0):
    """Why the word raises illegal_instruction (a string), or None.  Not covered: vstart above the largest index."""
    name = static_name(w)
    if name is None:
        return "reserved encoding"
    f = fields(w)
    if f["f3"] == OPCFG:
        return None
    vt = vtype_fields(vtype)
    if vt is None:
        return "vill"
    sew, lm = vt
    if vstart and (name in NO_VSTART or "red" in name):
        return "vstart != 0"
    if f["f3"] in (OPFVV, OPFVF) and sew == 0 and name not in FP_FROM_8 + FP_TO_8:
        return "no FP8"
    if name in FP_TO_8 + FP_FROM_8 and sew == 3:
        return "EEW = 128"
    ops = operands(w, name, sew, lm)
    size = lambda e: 1 << max(e, 0)                                                 # noqa: E731
    for k, (reg, emul, eew) in ops.items():
        if eew is not None and not 0 <= eew <= 3:
            return "EEW of %s" % k
        if not -3 <= emul <= 3:
            return "EMUL of %s" % k
        if reg % size(emul):
            return "%s not aligned to its group" % k
    if "vd" in ops:
        d, dm, de = ops["vd"]
        if f["vm"] == 0 and d == 0 and de is not None and "red" not in name and name not in ("vmv.s.x", "vfmv.s.f"):
            return "vd is the mask register"
        if name in ("vmsbf.m", "vmsof.m", "vmsif.m") and f["vm"] == 0 and d == 0:
            return "vd is the mask register"
        never = name.startswith(("vslideup", "vrgather", "vcompress", "viota", "vmsbf", "vmsof", "vmsif", "vslide1up",
                                 "vfslide1up"))
        for k in ("vs2", "vs1"):
            if k not in ops:
                continue
            s, sm, se = ops[k]
            if d >= s + size(sm) or s >= d + size(dm):
                continue
            if never:
                return "vd overlaps %s" % k
            if "red" in name or de == se or f["f3"] == OPMVV and 0x18 <= f["f6"] <= 0x1F:
                continue
            db, sb = (1 << de + 3 if de is not None else 1), (1 << se + 3 if se is not None else 1)
            if db < sb and d != s or db > sb and not (sm >= 0 and s + size(sm) == d + size(dm)):
                return "vd overlaps %s" % k
    return None


def dest_registers(w, vtype):
    """Bit mask of the vector registers a legal word may write."""
    sew, lm = vtype_fields(vtype)
    d = operands(w, static_name(w), sew, lm).get("vd")
    return 0 if d is None else ((1 << (1 << max(d[1], 0))) - 1) << d[0]


# ---- every encoding class ----------------------------------------------------------------------------------------------
def static_words():
    """One word per funct3 / funct6 / vm, and per vs1 or vs2 = 0 where the encoding depends on them."""
    out = []
    for f3 in range(7):
        for f6 in range(64):
            for vm in (1, 0):
                sub = (f3, f6) in UNARY or f3 == OPIVI and f6 == 0x27
                for vs1 in range(32) if sub else (24,):
                    out.append(encode(f6, f3, vm, vs1=vs1))
                    if f6 in (0x10, 0x17) or (f3, f6, vs1) == (OPMVV, 0x14, 17):
                        out.append(encode(f6, f3, vm, vs2=0, vs1=vs1))
    out += [encode(f7 >> 1, OPCFG, f7 & 1) for f7 in range(0x40, 0x60)]             # vsetvl and its reserved neighbours
    return out


def objdump_names(words, march, tools):
    """The pinned binutils' reading of the words: [mnemonic or None]."""
    with tempfile.TemporaryDirectory() as tmp:
        src, obj = os.path.join(tmp, "w.S"), os.path.join(tmp, "w.o")
        with open(src, "w") as fh:
            fh.writelines(".insn 4, 0x%08x\n" % w for w in words)
        subprocess.run([tools["gcc"], "-march=" + march, "-mabi=lp64d", "-c", src, "-o", obj], check=True)
        txt = subprocess.run([tools["objdump"], "-d", "-M", "no-aliases", obj], check=True, capture_output=True,
                             text=True).stdout
    got = re.findall(r"^\s*[0-9a-f]+:\s+([0-9a-f]{8})\s+(\S+)", txt, re.M)
    if [int(w, 16) for w, _ in got] != list(words):
        raise ValueError("objdump did not list every word")
    return [None if m.startswith(".") else m for _, m in got]
