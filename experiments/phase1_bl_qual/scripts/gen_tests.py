#!/usr/bin/env python3
"""Phase-1 BL qualification: per-VLEN test generator.

Emits, for one VLEN, self-contained bare-metal test sources plus the case
lists the independent oracle (oracle.py) evaluates:

  arith_int  full-register RVV integer ops, SEW 8..64, LMUL mf2..m4, random
             vl/mask/vta/vma                                   (TT-03, CPU-02)
  arith_div  integer vdiv/vdivu/vrem/vremu (ext tier, own image) (CPU-02)
  arith_fp   FP16 (and FP32/FP64) arithmetic + FMA family, reductions,
             compares, policies                         (TT-03..05, SIM-T02)
  strip      stripmined loops over odd lengths, LMUL 1/2/4/mf2, vl == 0
                                                             (CPU-04, SIM-T03)
  vmem       unit/strided/indexed/segment/whole-register/mask loads+stores,
             masks/tails, plus streaming backpressure kernels (TT-05, V-014)
  vstart     diagnostic vstart != 0 probe matrix (HW-SAFE-01.3, V-022)

Usage: gen_tests.py --vlen N --outdir DIR [--seed S]
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from p1lib import (SplitMix64, F16, F32, F64, FMT_BY_SEW, LMUL_ASM, LMUL_VAL,  # noqa: E402
                   vlmax, nregs, pack)

# ---------------------------------------------------------------------------
# operand pools
# ---------------------------------------------------------------------------


class Pool:
    """Byte blob with named, 64 B aligned images (emitted with .incbin)."""

    def __init__(self, name):
        self.name = name
        self.blob = bytearray()

    def add(self, data):
        off = len(self.blob)
        self.blob += data
        pad = (-len(self.blob)) % 64
        self.blob += b"\0" * pad
        return off


def int_values(rng, sew, n, divisor=False):
    m = (1 << sew) - 1
    edge = [0, 1, m, 1 << (sew - 1), (1 << (sew - 1)) - 1, 2, m - 1, 3]
    out = []
    for _ in range(n):
        r = rng.below(100)
        if r < 15:
            out.append(rng.choice(edge))
        elif divisor and r < 25:
            out.append(rng.choice([0, m, 1]))
        elif r < 40:
            out.append(rng.below(256))
        else:
            out.append(rng.next() & m)
    return out


def fp_values(rng, fm, n):
    specials = [fm.zero(0), fm.zero(1), fm.inf(0), fm.inf(1), fm.qnan,
                (fm.expmask << fm.m) | 1,                        # sNaN
                (fm.expmask - 1) << fm.m | ((1 << fm.m) - 1),    # max normal
                1 << fm.m,                                       # min normal
                fm.bias << fm.m,                                 # 1.0
                (1 << (fm.width - 1)) | (fm.bias << fm.m),       # -1.0
                (fm.bias - 1) << fm.m]                           # 0.5
    span = min(fm.bias - 1, 5)
    out = []
    for _ in range(n):
        r = rng.below(100)
        s = rng.below(2)
        if r < 70:
            e = fm.bias - span + rng.below(2 * span + 1)
            out.append((s << (fm.width - 1)) | (e << fm.m) | (rng.next() & ((1 << fm.m) - 1)))
        elif r < 80:
            e = 1 + rng.below(fm.expmask - 1)
            out.append((s << (fm.width - 1)) | (e << fm.m) | (rng.next() & ((1 << fm.m) - 1)))
        elif r < 88:
            out.append((s << (fm.width - 1)) | (rng.next() & ((1 << fm.m) - 1)))
        else:
            out.append(rng.choice(specials))
    return out


def mask_image(rng, vlenb, kind):
    if kind == "all":
        return b"\xff" * vlenb
    if kind == "none":
        return b"\0" * vlenb
    if kind == "alt":
        return b"\x55" * vlenb
    if kind == "sparse":
        return bytes((1 << rng.below(8)) if rng.below(2) else 0 for _ in range(vlenb))
    return rng.bytes(vlenb)


# ---------------------------------------------------------------------------
# arithmetic op catalog: (mnemonic, form, sews, tier)
#   tier (owner rulings SPE-113..116): "core" gates the width's kernel-required
#   subset; "ext" is mandatory, executed and reported but non-gating: integer
#   vdiv*/vrem* (built as the separate bounded-timeout arith_div test) and SEW=8
#   permutes reaching element index >= 256 ("perm": resolved per case by
#   perm_tier()).
#   form: vv | vx | vi | vf | tvv (vd,vs1,vs2) | tvx | tvf | un | red | cmp |
#         cmpx | mlog | mscal | mvv | mvx | mvi | mvf | merge | slide | gather |
#         vid | iota
# ---------------------------------------------------------------------------
ALL_INT = (8, 16, 32, 64)
TWO_INT = (8, 64)
INT_OPS = [
    ("vadd.vv", "vv", ALL_INT, "core"), ("vsub.vv", "vv", ALL_INT, "core"),
    ("vand.vv", "vv", ALL_INT, "core"), ("vor.vv", "vv", TWO_INT, "core"),
    ("vxor.vv", "vv", TWO_INT, "core"), ("vsll.vv", "vv", ALL_INT, "core"),
    ("vsrl.vv", "vv", TWO_INT, "core"), ("vsra.vv", "vv", ALL_INT, "core"),
    ("vmul.vv", "vv", ALL_INT, "core"), ("vmulh.vv", "vv", ALL_INT, "core"),
    ("vmulhu.vv", "vv", TWO_INT, "core"), ("vmulhsu.vv", "vv", TWO_INT, "core"),
    ("vmin.vv", "vv", TWO_INT, "core"), ("vminu.vv", "vv", TWO_INT, "core"),
    ("vmax.vv", "vv", TWO_INT, "core"), ("vmaxu.vv", "vv", TWO_INT, "core"),
    ("vadd.vx", "vx", ALL_INT, "core"), ("vrsub.vx", "vx", TWO_INT, "core"),
    ("vmul.vx", "vx", TWO_INT, "core"), ("vsll.vx", "vx", TWO_INT, "core"),
    ("vadd.vi", "vi", ALL_INT, "core"), ("vsrl.vi", "vi", TWO_INT, "core"),
    ("vmacc.vv", "tvv", ALL_INT, "core"), ("vnmsac.vv", "tvv", TWO_INT, "core"),
    ("vmadd.vv", "tvv", TWO_INT, "core"), ("vmacc.vx", "tvx", TWO_INT, "core"),
    ("vmseq.vv", "cmp", ALL_INT, "core"), ("vmsne.vv", "cmp", TWO_INT, "core"),
    ("vmslt.vv", "cmp", TWO_INT, "core"), ("vmsltu.vv", "cmp", TWO_INT, "core"),
    ("vmsle.vv", "cmp", TWO_INT, "core"), ("vmsgt.vx", "cmpx", TWO_INT, "core"),
    ("vredsum.vs", "red", ALL_INT, "core"), ("vredmax.vs", "red", TWO_INT, "core"),
    ("vredminu.vs", "red", TWO_INT, "core"), ("vredxor.vs", "red", TWO_INT, "core"),
    ("vmerge.vvm", "merge", ALL_INT, "core"), ("vmv.v.v", "mvv", TWO_INT, "core"),
    ("vmv.v.x", "mvx", TWO_INT, "core"), ("vmv.v.i", "mvi", TWO_INT, "core"),
    ("vmand.mm", "mlog", (8,), "core"), ("vmor.mm", "mlog", (8,), "core"),
    ("vmxor.mm", "mlog", (8,), "core"), ("vmnand.mm", "mlog", (8,), "core"),
    ("vcpop.m", "mscal", (8, 32), "core"), ("vfirst.m", "mscal", (8, 32), "core"),
    ("vid.v", "vid", (8, 32), "core"),
    ("vdiv.vv", "vv", TWO_INT, "ext"), ("vdivu.vv", "vv", TWO_INT, "ext"),
    ("vrem.vv", "vv", TWO_INT, "ext"), ("vremu.vv", "vv", TWO_INT, "ext"),
    ("vslideup.vx", "slide", (8, 32), "perm"), ("vslidedown.vx", "slide", (8, 32), "perm"),
    ("vrgather.vv", "gather", (8, 32), "perm"), ("viota.m", "iota", (8, 32), "core"),
]
FP_ALL = (16, 32, 64)
FP16 = (16,)
FP_OPS = [
    ("vfadd.vv", "vv", FP_ALL, "core"), ("vfsub.vv", "vv", FP16, "core"),
    ("vfmul.vv", "vv", FP_ALL, "core"), ("vfmin.vv", "vv", FP_ALL, "core"),
    ("vfmax.vv", "vv", FP16, "core"), ("vfsgnj.vv", "vv", FP16, "core"),
    ("vfsgnjn.vv", "vv", FP16, "core"), ("vfsgnjx.vv", "vv", FP16, "core"),
    ("vfadd.vf", "vf", FP16, "core"), ("vfmul.vf", "vf", FP16, "core"),
    ("vfrsub.vf", "vf", FP16, "core"),
    ("vfmacc.vv", "tvv", FP_ALL, "core"), ("vfnmacc.vv", "tvv", FP16, "core"),
    ("vfmsac.vv", "tvv", FP16, "core"), ("vfnmsac.vv", "tvv", FP16, "core"),
    ("vfmadd.vv", "tvv", FP_ALL, "core"), ("vfnmadd.vv", "tvv", FP16, "core"),
    ("vfmsub.vv", "tvv", FP16, "core"), ("vfnmsub.vv", "tvv", FP16, "core"),
    ("vfmacc.vf", "tvf", FP16, "core"),
    ("vmfeq.vv", "cmp", FP16, "core"), ("vmflt.vv", "cmp", FP_ALL, "core"),
    ("vmfle.vv", "cmp", FP16, "core"), ("vmfne.vv", "cmp", FP16, "core"),
    ("vfredosum.vs", "red", FP_ALL, "core"), ("vfredmax.vs", "red", FP16, "core"),
    ("vfredmin.vs", "red", FP16, "core"),
    ("vfmv.v.f", "mvf", FP16, "core"),
    ("vfdiv.vv", "vv", FP16, "core"), ("vfsqrt.v", "un", FP16, "core"),
]


def perm_tier(sew, avl):
    """SEW=8 slide/gather whose active elements reach index 256: ext."""
    return "ext" if sew == 8 and avl > 256 else "core"


def is_div(op):
    return op.startswith(("vdiv", "vrem"))


def lmul_ok(sew, lmul):
    # ELEN = 64: fractional LMUL requires SEW <= LMUL * ELEN
    return LMUL_VAL[lmul] >= 1 or sew <= LMUL_VAL[lmul] * 64


def asm_body(op, form, masked, sc_reg="%[sc]"):
    mt = ", v0.t" if masked else ""
    if form == "vv":
        return f"{op} v8, v16, v24{mt}"
    if form == "un":
        return f"{op} v8, v16{mt}"
    if form in ("vx", "cmpx"):
        return f"{op} v8, v16, {sc_reg}{mt}"
    if form == "vi":
        return f"{op} v8, v16, %[imm]{mt}"
    if form == "vf":
        return f"{op} v8, v16, ft0{mt}"
    if form == "tvv":
        return f"{op} v8, v24, v16{mt}"
    if form == "tvx":
        return f"{op} v8, {sc_reg}, v16{mt}"
    if form == "tvf":
        return f"{op} v8, ft0, v16{mt}"
    if form in ("red", "cmp", "mlog", "gather"):
        return f"{op} v8, v16, v24{mt}"
    if form == "mscal":
        return f"{op} %[res], v16{mt}"
    if form == "mvv":
        return f"{op} v8, v24"
    if form == "mvx":
        return f"{op} v8, {sc_reg}"
    if form == "mvi":
        return f"{op} v8, %[imm]"
    if form == "mvf":
        return f"{op} v8, ft0"
    if form == "merge":
        return f"{op} v8, v16, v24, v0"
    if form == "slide":
        return f"{op} v8, v16, {sc_reg}{mt}"
    if form == "vid":
        return f"{op} v8{mt}"
    if form == "iota":
        return f"{op} v8, v16{mt}"
    raise ValueError(form)


def dest_regs(form, lmul):
    if form in ("red", "cmp", "cmpx", "mlog", "mscal"):
        return 1
    return nregs(lmul)


def emit_vec_case(c, pool_sym):
    """C function for one generated vector-arith case."""
    n_src = nregs(c["lmul"])
    n_dst = dest_regs(c["form"], c["lmul"])
    src_is_mask = c["form"] in ("mlog", "mscal", "iota")
    ns2 = 1 if src_is_mask else n_src
    ns1 = 1 if c["form"] in ("mlog",) else (1 if c["form"] == "red" else n_src)
    pol = ("ta" if c["vta"] else "tu") + ", " + ("ma" if c["vma"] else "mu")
    lines = [
        f"static void case_{c['id']}(void) {{",
        f"  p1_rec_t *r = p1_out_rec({c['id']}u, {n_dst}u * VLENB_EXP);",
        "  uint64_t vl_o = 0, ff_o = 0, res_o = 0, tc0 = p1_trap.count;",
        "  __asm__ volatile(",
        f'    "vl{n_dst if n_dst > 1 else 1}re8.v v8, (%[pvd])\\n\\t"',
        f'    "vl{ns2}re8.v v16, (%[pvs2])\\n\\t"',
        f'    "vl{ns1}re8.v v24, (%[pvs1])\\n\\t"',
        '    "vl1re8.v v0, (%[pm])\\n\\t"',
        '    "fmv.d.x ft0, %[fsc]\\n\\t"',
        '    "csrwi fflags, 0\\n\\t"',
        f'    "vsetvli t0, %[avl], e{c["sew"]}, {LMUL_ASM[c["lmul"]]}, {pol}\\n\\t"',
        f'    "{asm_body(c["op"], c["form"], c["masked"])}\\n\\t"',
        '    "csrr %[vl], vl\\n\\t"',
        '    "csrr %[ff], fflags\\n\\t"',
        f'    "vs{n_dst}r.v v8, (%[out])\\n\\t"',
        "    : [vl] \"=&r\"(vl_o), [ff] \"=&r\"(ff_o), [res] \"+&r\"(res_o)",
        f"    : [pvd] \"r\"({pool_sym} + {c['p_vd']}), [pvs2] \"r\"({pool_sym} + {c['p_vs2']}),",
        f"      [pvs1] \"r\"({pool_sym} + {c['p_vs1']}), [pm] \"r\"({pool_sym} + {c['p_m']}),",
        f"      [avl] \"r\"({c['avl']}ul), [sc] \"r\"({c['sc']}ul), [fsc] \"r\"({c['fsc']}ul),",
        f"      [imm] \"i\"({c['imm']}), [out] \"r\"(p1_rec_data(r))",
        "    : \"t0\", \"ft0\", \"memory\");",
        "  r->meta[0] = vl_o; r->meta[1] = ff_o; r->meta[2] = p1_trap.count - tc0;",
        "  r->meta[3] = res_o; r->meta[4] = p1_trap.mcause;",
        "}",
    ]
    return "\n".join(lines)


def gen_arith(kind, vlen, rng, outdir):
    vlenb = vlen // 8
    pool = Pool(f"arith_{kind}_pool")
    cases = []
    imgs = {}

    def img(tag, sew, maker):
        key = (tag, sew)
        if key not in imgs:
            imgs[key] = []
        if len(imgs[key]) < 6:
            imgs[key].append(pool.add(maker()))
            return imgs[key][-1]
        return rng.choice(imgs[key])

    ops = INT_OPS if kind == "int" else FP_OPS
    cid = 0
    for (op, form, sews, tier) in ops:
        for sew in sews:
            n_el = 4 * vlenb * 8 // sew
            if kind == "int":
                div = op.startswith(("vdiv", "vrem"))
                mk_v = lambda s=sew: pack(int_values(rng, s, 4 * vlenb * 8 // s), s)
                mk_d = lambda s=sew, d=div: pack(int_values(rng, s, 4 * vlenb * 8 // s, divisor=d), s)
            else:
                fm = FMT_BY_SEW[sew]
                mk_v = lambda s=sew, f=fm: pack(fp_values(rng, f, 4 * vlenb * 8 // s), s)
                mk_d = mk_v
            variants = [("1", "full"), ("4" if sew >= 16 else "2", "group"), (None, "policy")]
            if form in ("mlog", "mscal"):
                variants = [("1", "full"), (None, "policy")]
            for (lm, vk) in variants:
                if lm is None:
                    lm = rng.choice(["1", "2", "4", "f2"])
                    while not lmul_ok(sew, lm):
                        lm = rng.choice(["1", "2", "4"])
                vmax_ = vlmax(vlen, sew, lm)
                if vk == "policy":
                    avl = 1 + rng.below(vmax_)
                    masked = form not in ("mvv", "mvx", "mvi", "mvf", "merge", "mlog") and rng.below(4) != 0
                    vta, vma = rng.below(2), rng.below(2)
                else:
                    avl, masked, vta, vma = vmax_, form == "merge", 0, 0
                if form == "merge":
                    masked = True
                mkind = rng.choice(["rand", "alt", "sparse", "all"]) if masked else "rand"
                if form in ("mlog", "mscal", "iota"):
                    p_vs2 = img("mask", 0, lambda: mask_image(rng, vlenb, "rand"))
                    p_vs1 = img("mask", 0, lambda: mask_image(rng, vlenb, "rand"))
                else:
                    p_vs2 = img("v", sew, mk_v)
                    p_vs1 = img("d" if kind == "int" and op.startswith(("vdiv", "vrem")) else "v", sew, mk_d)
                if form == "gather":
                    idx = [rng.below(2 * vmax_) for _ in range(n_el)]
                    p_vs1 = pool.add(pack(idx, sew))
                p_vd = img("v", sew, mk_v)
                p_m = pool.add(mask_image(rng, vlenb, mkind))
                sc = 0
                fsc = 0
                imm = 0
                if form in ("vx", "tvx", "cmpx", "mvx"):
                    sc = int_values(rng, 64, 1)[0] if sew == 64 else int_values(rng, sew, 1)[0]
                    if rng.below(2) and sew < 64:  # also exercise sign-extended rs1
                        sc = (sc | ~((1 << sew) - 1)) & ((1 << 64) - 1) if sc >> (sew - 1) else sc
                if form == "slide":
                    sc = rng.below(vmax_ + 2)
                if form in ("vi", "mvi"):
                    imm = rng.below(32) if op == "vsrl.vi" else rng.below(32) - 16
                if form in ("vf", "tvf", "mvf"):
                    fm = FMT_BY_SEW[sew]
                    v = fp_values(rng, fm, 1)[0]
                    fsc = (((1 << 64) - 1) ^ ((1 << sew) - 1)) | v if sew < 64 else v
                cases.append(dict(id=cid, op=op, form=form, sew=sew, lmul=lm, avl=avl,
                                  vta=vta, vma=vma, masked=masked, mask_kind=mkind,
                                  p_vd=p_vd, p_vs2=p_vs2, p_vs1=p_vs1, p_m=p_m,
                                  sc=sc, fsc=fsc, imm=imm,
                                  tier=perm_tier(sew, avl) if tier == "perm" else tier, variant=vk))
                cid += 1
    # Integer vdiv*/vrem* go into their own image (arith_div, ext) so a divider
    # pipeline hang can never touch a core run; case ids and operand pool are
    # shared with arith_int (same RNG stream as before the split).
    groups = [(f"arith_{kind}", [c for c in cases if not is_div(c["op"])])]
    if kind == "int":
        groups.append(("arith_div", [c for c in cases if is_div(c["op"])]))
    out = []
    for name, cs in groups:
        write_test(outdir, name, pool, cs, [emit_vec_case(c, pool.name) for c in cs],
                   "\n".join(f"  if (gen_first <= {c['id']}) {{ p1_set_progress({c['id']} + 1); case_{c['id']}(); }}"
                             for c in cs))
        out.append((name, len(cs)))
    return out


# ---------------------------------------------------------------------------
# strip-mining / vl == 0 / LMUL coverage
# ---------------------------------------------------------------------------
STRIP_LENGTHS = [1, 3, 7, 17, 31, 33, 100, 257]
STRIP_KERNELS = [
    # (name, sew, lmul, asm per strip, tier)
    ("i32_vmacc_m1", 32, "1"), ("i32_vmacc_m2", 32, "2"), ("i8_vadd_m4", 8, "4"),
    ("i16_vadd_mf2", 16, "f2"), ("f16_vfmacc_m1", 16, "1"), ("f16_vfmacc_m4", 16, "4"),
    ("f16_vfmacc_mf2", 16, "f2"), ("f32_vfmacc_m2", 32, "2"),
]


def emit_strip_kernel(k, sew, lmul, n, a_off, b_off, c_off, out_id, pool_sym):
    eb = sew // 8
    fp = k.startswith("f")
    vop = ("vfmacc.vf v8, ft0, v16" if fp else
           ("vmacc.vx v8, %[k], v16" if "vmacc" in k else "vadd.vv v8, v16, v24"))
    nbytes = n * eb + 64  # +64 guard bytes (must keep the sentinel)
    return f"""static void strip_{out_id}(void) {{
  p1_rec_t *r = p1_out_rec({out_id}u, {nbytes}u);
  uint8_t *o = p1_rec_data(r);
  const uint8_t *a = {pool_sym} + {a_off}, *b = {pool_sym} + {b_off}, *c = {pool_sym} + {c_off};
  for (unsigned i = 0; i < {n * eb}u; i++) o[i] = c[i];
  for (unsigned i = {n * eb}u; i < {nbytes}u; i++) o[i] = 0xa5;
  uint64_t rem = {n}u, strips = 0, tc0 = p1_trap.count;
  uint8_t *po = o; const uint8_t *pa = a, *pb = b;
  while (rem) {{
    uint64_t vl;
    __asm__ volatile(
      "fmv.d.x ft0, %[fsc]\\n\\t"
      "vsetvli %[vl], %[rem], e{sew}, {LMUL_ASM[lmul]}, ta, ma\\n\\t"
      "vle{sew}.v v16, (%[pa])\\n\\t"
      "vle{sew}.v v24, (%[pb])\\n\\t"
      "vle{sew}.v v8, (%[po])\\n\\t"
      "{vop}\\n\\t"
      "vse{sew}.v v8, (%[po])\\n\\t"
      : [vl] "=&r"(vl)
      : [rem] "r"(rem), [pa] "r"(pa), [pb] "r"(pb), [po] "r"(po), [k] "r"(STRIP_K),
        [fsc] "r"(STRIP_FSC_{sew})
      : "ft0", "memory");
    rem -= vl; pa += vl * {eb}; pb += vl * {eb}; po += vl * {eb}; strips++;
  }}
  r->meta[0] = strips; r->meta[2] = p1_trap.count - tc0;
}}"""


def gen_strip(vlen, rng, outdir):
    pool = Pool("strip_pool")
    cases = []
    funcs = []
    calls = []
    cid = 0
    maxn = max(STRIP_LENGTHS)
    fsc16 = fp_values(rng, F16, 1)[0] | 0x3000  # a normal-range scale factor
    fsc16 = 0x3c00 | (rng.below(1024))           # in [1,2)
    fsc32 = 0x3f800000 | (rng.below(1 << 23))
    kconst = int_values(rng, 32, 1)[0]
    for (k, sew, lmul) in STRIP_KERNELS:
        fp = k.startswith("f")
        mk = (lambda s=sew: pack(fp_values(rng, FMT_BY_SEW[s], maxn), s)) if fp else \
             (lambda s=sew: pack(int_values(rng, s, maxn), s))
        a_off, b_off, c_off = pool.add(mk()), pool.add(mk()), pool.add(mk())
        for n in STRIP_LENGTHS:
            funcs.append(emit_strip_kernel(k, sew, lmul, n, a_off, b_off, c_off, cid, pool.name))
            calls.append(f"  if (gen_first <= {cid}) {{ p1_set_progress({cid} + 1); strip_{cid}(); }}")
            cases.append(dict(id=cid, kind="strip", kernel=k, sew=sew, lmul=lmul, n=n,
                              p_a=a_off, p_b=b_off, p_c=c_off, k=kconst,
                              fsc=fsc16 if sew == 16 else fsc32, tier="core"))
            cid += 1
    # vl == 0: ops must have no architectural effect and loads/stores must not
    # access memory (base address unmapped => no trap expected).
    vl0 = []
    for (op, sew) in [("vadd.vv", 32), ("vfmacc.vv", 16), ("vle32.v", 32), ("vse32.v", 32),
                      ("vle8.v", 8), ("vlse64.v", 64)]:
        vl0.append(dict(id=cid, kind="vl0", op=op, sew=sew, tier="core",
                        p_old=pool.add(rng.bytes(vlen // 8)),
                        p_s=pool.add(rng.bytes(vlen // 8))))
        cid += 1
    for c in vl0:
        if c["op"] in ("vle32.v", "vle8.v", "vlse64.v", "vse32.v"):
            body = {"vle32.v": "vle32.v v8, (%[bad])", "vle8.v": "vle8.v v8, (%[bad])",
                    "vlse64.v": "vlse64.v v8, (%[bad]), %[stride]",
                    "vse32.v": "vse32.v v16, (%[bad])"}[c["op"]]
        else:
            body = {"vadd.vv": "vadd.vv v8, v16, v24", "vfmacc.vv": "vfmacc.vv v8, v24, v16"}[c["op"]]
        funcs.append(f"""static void vl0_{c['id']}(void) {{
  p1_rec_t *r = p1_out_rec({c['id']}u, VLENB_EXP);
  uint64_t vl_o, tc0 = p1_trap.count;
  __asm__ volatile(
    "vl1re8.v v8, (%[old])\\n\\t"
    "vl1re8.v v16, (%[src])\\n\\t"
    "vl1re8.v v24, (%[src])\\n\\t"
    "vsetvli t0, zero, e{c['sew']}, m1, tu, mu\\n\\t"
    "vsetvli t0, %[zero], e{c['sew']}, m1, tu, mu\\n\\t"
    "{body}\\n\\t"
    "csrr %[vl], vl\\n\\t"
    "vs1r.v v8, (%[out])\\n\\t"
    : [vl] "=&r"(vl_o)
    : [old] "r"(strip_pool + {c['p_old']}), [src] "r"(strip_pool + {c['p_s']}),
      [zero] "r"(0ul), [bad] "r"(0x90000000ul), [stride] "r"(8ul), [out] "r"(p1_rec_data(r))
    : "t0", "memory");
  r->meta[0] = vl_o; r->meta[2] = p1_trap.count - tc0; r->meta[4] = p1_trap.mcause;
}}""")
        calls.append(f"  if (gen_first <= {c['id']}) {{ p1_set_progress({c['id']} + 1); vl0_{c['id']}(); }}")
    cases += vl0
    pre = (f"#define STRIP_FSC_16 {(((1 << 64) - 1) ^ 0xffff) | fsc16}ul\n"
           f"#define STRIP_FSC_32 {(((1 << 64) - 1) ^ 0xffffffff) | fsc32}ul\n"
           f"#define STRIP_FSC_8 0ul\n#define STRIP_K {kconst}ul\n")
    write_test(outdir, "strip", pool, cases, funcs, "\n".join(calls), prelude=pre)
    return "strip", len(cases)


# ---------------------------------------------------------------------------
# vector memory: loads/stores + streaming backpressure
# ---------------------------------------------------------------------------
MEMSRC_BYTES = 2 * 1024 * 1024


def vmem_tier(c):
    """Owner ruling (SPE-113): negative-stride strided accesses and LMUL=8 with
    vl > 256 are ext; every other memory form is core (unit-stride,
    whole-register, mask, stride >= 0, and indexed/segment/fault-only-first,
    which the ruling does not list and which stay core)."""
    if c["kind"] in ("vlse", "vsse") and c["stride"] < 0:
        return "ext"
    if c["lmul"] == "8" and min(c["avl"], c["vmax"]) > 256:
        return "ext"
    return "core"


def gen_vmem(vlen, rng, outdir, seed):
    vlenb = vlen // 8
    pool = Pool("vmem_pool")
    memsrc = SplitMix64(seed ^ 0x5EED_0F_5EC).bytes(MEMSRC_BYTES)
    cases = []
    funcs = []
    calls = []
    cid = 0

    def add_case(c, fn):
        nonlocal cid
        c["id"] = cid
        c["tier"] = vmem_tier(c)
        cases.append(c)
        funcs.append(fn(c))
        calls.append(f"  if (gen_first <= {cid}) {{ p1_set_progress({cid} + 1); vm_{cid}(); }}")
        cid += 1

    def pol(c):
        return ("ta" if c["vta"] else "tu") + ", " + ("ma" if c["vma"] else "mu")

    def load_fn(c):
        nd = c["nd"]
        mt = ", v0.t" if c["masked"] else ""
        if c["kind"] == "vle":
            ins = f"vle{c['eew']}.v v8, (%[base]){mt}"
        elif c["kind"] == "vlse":
            ins = f"vlse{c['eew']}.v v8, (%[base]), %[stride]{mt}"
        elif c["kind"] in ("vluxei", "vloxei"):
            ins = f"{c['kind']}{c['eew']}.v v8, (%[base]), v24{mt}"
        elif c["kind"] == "vlseg2":
            ins = f"vlseg2e{c['eew']}.v v8, (%[base]){mt}"
        elif c["kind"] == "vlre":
            ins = f"vl{c['nregs']}re{c['eew']}.v v8, (%[base])"
        elif c["kind"] == "vlm":
            ins = "vlm.v v8, (%[base])"
        else:
            raise ValueError(c["kind"])
        return f"""static void vm_{c['id']}(void) {{
  p1_rec_t *r = p1_out_rec({c['id']}u, {nd}u * VLENB_EXP);
  uint64_t vl_o, tc0 = p1_trap.count;
  __asm__ volatile(
    "vl{nd}re8.v v8, (%[old])\\n\\t"
    "vl{c['nidx']}re8.v v24, (%[idx])\\n\\t"
    "vl1re8.v v0, (%[m])\\n\\t"
    "vsetvli t0, %[avl], e{c['sew']}, {LMUL_ASM[c['lmul']]}, {pol(c)}\\n\\t"
    "{ins}\\n\\t"
    "csrr %[vl], vl\\n\\t"
    "vs{nd}r.v v8, (%[out])\\n\\t"
    : [vl] "=&r"(vl_o)
    : [old] "r"(vmem_pool + {c['p_old']}), [idx] "r"(vmem_pool + {c['p_idx']}),
      [m] "r"(vmem_pool + {c['p_m']}), [avl] "r"({c['avl']}ul),
      [base] "r"(memsrc + {c['base']}l), [stride] "r"({c['stride']}l), [out] "r"(p1_rec_data(r))
    : "t0", "memory");
  r->meta[0] = vl_o; r->meta[2] = p1_trap.count - tc0; r->meta[4] = p1_trap.mcause;
}}"""

    def store_fn(c):
        # Destination region lives in the record itself: sentinel-filled by
        # scalar code, written by the vector store, dumped as-is.
        mt = ", v0.t" if c["masked"] else ""
        span = c["span"]
        if c["kind"] == "vse":
            ins = f"vse{c['eew']}.v v16, (%[base]){mt}"
        elif c["kind"] == "vsse":
            ins = f"vsse{c['eew']}.v v16, (%[base]), %[stride]{mt}"
        elif c["kind"] in ("vsuxei", "vsoxei"):
            ins = f"{c['kind']}{c['eew']}.v v16, (%[base]), v24{mt}"
        elif c["kind"] == "vsseg2":
            ins = f"vsseg2e{c['eew']}.v v16, (%[base]){mt}"
        elif c["kind"] == "vsr":
            ins = f"vs{c['nregs']}r.v v16, (%[base])"
        elif c["kind"] == "vsm":
            ins = "vsm.v v16, (%[base])"
        else:
            raise ValueError(c["kind"])
        return f"""static void vm_{c['id']}(void) {{
  p1_rec_t *r = p1_out_rec({c['id']}u, {span}u);
  uint8_t *o = p1_rec_data(r);
  uint64_t vl_o, tc0 = p1_trap.count;
  for (unsigned i = 0; i < {span}u; i++) o[i] = 0xa5;
  __asm__ volatile(
    "vl{c['ns']}re8.v v16, (%[src])\\n\\t"
    "vl{c['nidx']}re8.v v24, (%[idx])\\n\\t"
    "vl1re8.v v0, (%[m])\\n\\t"
    "vsetvli t0, %[avl], e{c['sew']}, {LMUL_ASM[c['lmul']]}, {pol(c)}\\n\\t"
    "{ins}\\n\\t"
    "csrr %[vl], vl\\n\\t"
    : [vl] "=&r"(vl_o)
    : [src] "r"(vmem_pool + {c['p_src']}), [idx] "r"(vmem_pool + {c['p_idx']}),
      [m] "r"(vmem_pool + {c['p_m']}), [avl] "r"({c['avl']}ul),
      [base] "r"(o + {c['base']}l), [stride] "r"({c['stride']}l)
    : "t0", "memory");
  r->meta[0] = vl_o; r->meta[2] = p1_trap.count - tc0; r->meta[4] = p1_trap.mcause;
}}"""

    zero_img = pool.add(b"\0" * (8 * vlenb))
    full_mask = pool.add(b"\xff" * vlenb)

    def common(sew, lmul, policy):
        vmax_ = vlmax(vlen, sew, lmul)
        if policy:
            avl = 1 + rng.below(vmax_)
            masked = rng.below(3) != 0
            vta, vma = rng.below(2), rng.below(2)
        else:
            avl, masked, vta, vma = vmax_, False, 0, 0
        p_m = pool.add(mask_image(rng, vlenb, rng.choice(["rand", "alt", "sparse"]))) if masked else full_mask
        return dict(sew=sew, lmul=lmul, avl=avl, masked=masked, vta=vta, vma=vma, p_m=p_m,
                    vmax=vmax_)

    # unit-stride loads / stores
    for sew in (8, 16, 32, 64):
        for lmul, policy in (("1", False), ("8" if sew != 8 else "4", False), ("2", True), ("f2", True)):
            if not lmul_ok(sew, lmul):
                continue
            c = common(sew, lmul, policy)
            nd = nregs(lmul)
            base = rng.below(MEMSRC_BYTES // 2) & ~(sew // 8 - 1)
            c.update(kind="vle", eew=sew, nd=nd, base=base, stride=0, nidx=1, p_idx=zero_img,
                     p_old=pool.add(rng.bytes(nd * vlenb)))
            add_case(c, load_fn)
            c = common(sew, lmul, policy)
            ns = nregs(lmul)
            off = rng.below(8) * (sew // 8)
            c.update(kind="vse", eew=sew, ns=ns, base=off, stride=0, nidx=1, p_idx=zero_img,
                     span=ns * vlenb + off + 64, p_src=pool.add(rng.bytes(ns * vlenb)))
            add_case(c, store_fn)
    # strided loads (incl. negative and zero stride) and stores
    for sew in (8, 32, 64):
        eb = sew // 8
        for stride in (eb, 3 * eb, 64, 4096 + 64, -2 * eb, 0):
            c = common(sew, "1", stride == 3 * eb)
            nd = 1
            span = abs(stride) * (c["vmax"] - 1) + eb
            base = rng.below(MEMSRC_BYTES - span - 64) & ~(eb - 1)
            if stride < 0:
                base += span - eb
            c.update(kind="vlse", eew=sew, nd=nd, base=base, stride=stride, nidx=1, p_idx=zero_img,
                     p_old=pool.add(rng.bytes(vlenb)))
            add_case(c, load_fn)
        for stride in (eb, 3 * eb, 64, -2 * eb):
            c = common(sew, "1", stride == 3 * eb)
            span = abs(stride) * (c["vmax"] - 1) + eb
            base = 0 if stride > 0 else span - eb
            c.update(kind="vsse", eew=sew, ns=1, base=base, stride=stride, nidx=1, p_idx=zero_img,
                     span=span + 64, p_src=pool.add(rng.bytes(vlenb)))
            add_case(c, store_fn)
    # indexed gathers / scatters (index EEW == data SEW)
    for sew in (8, 16, 32, 64):
        eb = sew // 8
        for kind in ("vluxei", "vloxei"):
            c = common(sew, "1", kind == "vloxei")
            lim = min(1 << sew, MEMSRC_BYTES - 64) // eb
            idx = [rng.below(lim) * eb for _ in range(c["vmax"])]
            base = 0
            c.update(kind=kind, eew=sew, nd=1, base=base, stride=0, nidx=1,
                     p_idx=pool.add(pack(idx, sew).ljust(vlenb, b"\0")),
                     p_old=pool.add(rng.bytes(vlenb)))
            add_case(c, load_fn)
        for kind in ("vsuxei", "vsoxei"):
            c = common(sew, "1", kind == "vsoxei")
            nslots = min(2 * c["vmax"], (1 << sew) // eb)
            perm = list(range(nslots))
            for i in range(nslots - 1, 0, -1):
                j = rng.below(i + 1)
                perm[i], perm[j] = perm[j], perm[i]
            idx = [p * eb for p in perm[:c["vmax"]]]
            c.update(kind=kind, eew=sew, ns=1, base=0, stride=0, nidx=1,
                     p_idx=pool.add(pack(idx, sew).ljust(vlenb, b"\0")),
                     span=nslots * eb + 64, p_src=pool.add(rng.bytes(vlenb)))
            add_case(c, store_fn)
    # segment (nf = 2), whole-register, mask load/store
    for sew in (16, 32):
        c = common(sew, "1", True)
        base = rng.below(MEMSRC_BYTES // 2) & ~(sew // 8 - 1)
        c.update(kind="vlseg2", eew=sew, nd=2, base=base, stride=0, nidx=1, p_idx=zero_img,
                 p_old=pool.add(rng.bytes(2 * vlenb)))
        add_case(c, load_fn)
        c = common(sew, "1", True)
        c.update(kind="vsseg2", eew=sew, ns=2, base=0, stride=0, nidx=1, p_idx=zero_img,
                 span=2 * vlenb + 64, p_src=pool.add(rng.bytes(2 * vlenb)))
        add_case(c, store_fn)
    for nr, eew in ((1, 8), (2, 16), (4, 32), (8, 64)):
        c = common(8, "1", False)
        base = rng.below(MEMSRC_BYTES // 2) & ~7
        c.update(kind="vlre", eew=eew, nregs=nr, nd=nr, base=base, stride=0, nidx=1, p_idx=zero_img,
                 p_old=pool.add(rng.bytes(nr * vlenb)))
        add_case(c, load_fn)
        c = common(8, "1", False)
        c.update(kind="vsr", eew=8, nregs=nr, ns=nr, base=0, stride=0, nidx=1, p_idx=zero_img,
                 span=nr * vlenb + 64, p_src=pool.add(rng.bytes(nr * vlenb)))
        add_case(c, store_fn)
    c = common(8, "1", True)
    c.update(kind="vlm", eew=8, nd=1, base=rng.below(4096), stride=0, nidx=1, p_idx=zero_img,
             p_old=pool.add(rng.bytes(vlenb)))
    add_case(c, load_fn)
    c = common(8, "1", True)
    c.update(kind="vsm", eew=8, ns=1, base=0, stride=0, nidx=1, p_idx=zero_img,
             span=vlenb + 64, p_src=pool.add(rng.bytes(vlenb)))
    add_case(c, store_fn)

    # Streaming backpressure kernels (hand-written in vmem_stress.c): ids follow.
    stress = dict(first_id=cid, copy_bytes=256 * 1024, gather_n=4096,
                  gather_idx_off=pool.add(pack([rng.below(MEMSRC_BYTES // 8) * 8
                                                for _ in range(4096)], 64)),
                  stride_bytes=4096 + 64)
    pre = (f"extern const uint8_t memsrc[];\n#define VMEM_STRESS_ID {cid}u\n"
           f"#define VMEM_GATHER_IDX (vmem_pool + {stress['gather_idx_off']})\n"
           f"#define VMEM_MEMSRC_BYTES {MEMSRC_BYTES}ull\n"
           f"#define VMEM_COPY_BYTES {stress['copy_bytes']}ull\n"
           f"#define VMEM_GATHER_N {stress['gather_n']}ull\n"
           f"#define VMEM_STRIDE {stress['stride_bytes']}ull\n")
    funcs.append('#include "vmem_stress.inc"')
    write_test(outdir, "vmem", pool, cases, funcs, "\n".join(calls), prelude=pre,
               extra_blobs={"memsrc": memsrc}, stress=stress)
    return "vmem", len(cases)


# ---------------------------------------------------------------------------
# vstart != 0 diagnostic probe matrix
# ---------------------------------------------------------------------------
def gen_vstart(vlen, rng, outdir):
    """Each probe: vsetvli (vl = VLMAX), csrw vstart, one vector instruction.

    Probes are ordered; the runner re-launches the binary past any probe that
    hangs (harness +poke of `gen_first`), so every probe gets a verdict.
    """
    vlenb = vlen // 8
    pool = Pool("vstart_pool")
    probes = []
    seen = set()
    # Stores carry the suspected tt_store_buffer 32 B-group hang (HW-SAFE-01.3):
    # full SEW x LMUL x byte-offset matrix, unmasked and masked. Loads and
    # arithmetic get a reduced matrix as controls.
    plan = [("vse", (8, 16, 32, 64), ("1", "2", "4"), (None, 16, 32, 48, 64, -1)),
            ("vse_m", (8, 16, 32, 64), ("1", "2", "4"), (None, 16, 32, 48, 64, -1)),
            ("vle", (8, 64), ("1", "4"), (None, 32, 64, -1)),
            ("vadd", (8, 64), ("1", "4"), (None, 32, 64, -1))]
    for kind, sews, lmuls, offs_t in plan:
        for sew in sews:
            eb = sew // 8
            for lmul in lmuls:
                vmax_ = vlmax(vlen, sew, lmul)
                offs = sorted(set(eb if o is None else ((vmax_ - 1) * eb if o == -1 else o)
                                  for o in offs_t))
                for off in offs:
                    k = (off + eb - 1) // eb
                    if k < 1 or k >= vmax_:
                        continue
                    key = (kind, sew, lmul, k)
                    if key in seen:
                        continue
                    seen.add(key)
                    probes.append(dict(kind=kind, sew=sew, lmul=lmul, vstart=k, vmax=vmax_,
                                       byte_off=k * eb))
    # Keep the matrix bounded: always keep the 32 B threshold crossings.
    for i, p in enumerate(probes):
        p["id"] = i
    srcimg = pool.add(rng.bytes(4 * vlenb))
    oldimg = pool.add(rng.bytes(4 * vlenb))
    maskimg = pool.add(mask_image(rng, vlenb, "rand"))
    funcs = []
    for p in probes:
        nr = nregs(p["lmul"])
        mt = ", v0.t" if p["kind"].endswith("_m") else ""
        k = p["kind"].split("_")[0]
        assert k in ("vse", "vle", "vadd")
        span = nr * vlenb + 64
        if k in ("vse", "vsse"):
            ins = (f"vse{p['sew']}.v v16, (%[o]){mt}" if k == "vse"
                   else f"vsse{p['sew']}.v v16, (%[o]), %[st]{mt}")
            post = ""
        else:
            ins = (f"vle{p['sew']}.v v8, (%[s]){mt}" if k == "vle"
                   else f"vadd.vv v8, v16, v24{mt}")
            post = f'"vs{nr}r.v v8, (%[o])\\n\\t"'
        funcs.append(f"""static void probe_{p['id']}(void) {{
  p1_rec_t *r = p1_out_rec({p['id']}u, {span}u);
  uint8_t *o = p1_rec_data(r);
  uint64_t vs_after, vl_o, tc0 = p1_trap.count;
  for (unsigned i = 0; i < {span}u / 8; i++) ((uint64_t *)o)[i] = 0xa5a5a5a5a5a5a5a5ull;
  __asm__ volatile(
    "vl{nr}re8.v v8, (%[old])\\n\\t"
    "vl{nr}re8.v v16, (%[s])\\n\\t"
    "vl{nr}re8.v v24, (%[s])\\n\\t"
    "vl1re8.v v0, (%[m])\\n\\t"
    "vsetvli t0, zero, e{p['sew']}, {LMUL_ASM[p['lmul']]}, tu, mu\\n\\t"
    "csrw vstart, %[k]\\n\\t"
    "{ins}\\n\\t"
    "csrr %[va], vstart\\n\\t"
    "csrr %[vl], vl\\n\\t"
    {post}
    : [va] "=&r"(vs_after), [vl] "=&r"(vl_o)
    : [old] "r"(vstart_pool + {oldimg}), [s] "r"(vstart_pool + {srcimg}),
      [m] "r"(vstart_pool + {maskimg}), [k] "r"({p['vstart']}ul), [o] "r"(o),
      [st] "r"({p['sew'] // 8}l)
    : "t0", "memory");
  r->meta[0] = vl_o; r->meta[1] = vs_after; r->meta[2] = p1_trap.count - tc0;
  r->meta[4] = p1_trap.mcause;
}}""")
    calls = "\n".join(
        f"  if (gen_first <= {p['id']}) {{ p1_set_progress({p['id']} + 1); probe_{p['id']}(); }}"
        for p in probes)
    pre = ""
    for p in probes:
        p.update(p_src=srcimg, p_old=oldimg, p_m=maskimg, tier="diag")
    write_test(outdir, "vstart", pool, probes, funcs, calls, prelude=pre)
    return "vstart", len(probes)


# ---------------------------------------------------------------------------
# scalar operand table
# ---------------------------------------------------------------------------
def gen_scalar(rng, outdir):
    pool = Pool("scalar_pool")
    ints = int_values(rng, 64, 64, divisor=True)
    fps = fp_values(rng, F64, 64)
    meta = dict(n=64, p_int=pool.add(pack(ints, 64)), p_fp=pool.add(pack(fps, 64)),
                p_mem=pool.add(rng.bytes(64)))
    write_blob(outdir, pool)
    json.dump(dict(test="scalar", pool=f"{pool.name}.bin", meta=meta),
              open(os.path.join(outdir, "scalar_cases.json"), "w"), indent=1)
    return "scalar", 1


# ---------------------------------------------------------------------------
# emission helpers
# ---------------------------------------------------------------------------
def write_blob(outdir, pool, extra=None):
    with open(os.path.join(outdir, f"{pool.name}.bin"), "wb") as f:
        f.write(pool.blob)
    lines = ["  .section .data", "  .align 6", f"  .globl {pool.name}", f"{pool.name}:",
             f'  .incbin "{pool.name}.bin"']
    for name, blob in (extra or {}).items():
        with open(os.path.join(outdir, f"{name}.bin"), "wb") as f:
            f.write(blob)
        lines += ["  .align 12", f"  .globl {name}", f"{name}:", f'  .incbin "{name}.bin"']
    with open(os.path.join(outdir, f"{pool.name}.S"), "w") as f:
        f.write("\n".join(lines) + "\n")


def write_test(outdir, name, pool, cases, funcs, calls, prelude="", extra_blobs=None, stress=None):
    write_blob(outdir, pool, extra_blobs)
    # gen_first: the runner re-launches past a case that hung or tripped an RTL
    # assertion (+poke of this word), so every case gets a verdict.
    src = [f"// generated by gen_tests.py -- {name} (VLEN={VLEN_GLOBAL})",
           '#include "p1_rt.h"', f"extern const uint8_t {pool.name}[];",
           'volatile uint64_t gen_first __attribute__((section(".tohost"), aligned(64))) = 0;', prelude]
    src += funcs
    src.append(f"void {name}_run(void) {{\n{calls}\n}}")
    with open(os.path.join(outdir, f"{name}_gen.c"), "w") as f:
        f.write("\n\n".join(src) + "\n")
    doc = dict(test=name, vlen=VLEN_GLOBAL, pool=f"{pool.name}.bin", cases=cases)
    if extra_blobs:
        doc["blobs"] = {k: f"{k}.bin" for k in extra_blobs}
    if stress:
        doc["stress"] = stress
    with open(os.path.join(outdir, f"{name}_cases.json"), "w") as f:
        json.dump(doc, f, indent=0)


VLEN_GLOBAL = 0


def main():
    global VLEN_GLOBAL
    ap = argparse.ArgumentParser()
    ap.add_argument("--vlen", type=int, required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--seed", type=int, default=0xCAFEF1E5)
    a = ap.parse_args()
    VLEN_GLOBAL = a.vlen
    os.makedirs(a.outdir, exist_ok=True)
    rng = SplitMix64(a.seed ^ a.vlen)
    summary = {}
    for name, n in [gen_scalar(rng, a.outdir), *gen_arith("int", a.vlen, rng, a.outdir),
                    *gen_arith("fp", a.vlen, rng, a.outdir), gen_strip(a.vlen, rng, a.outdir),
                    gen_vmem(a.vlen, rng, a.outdir, a.seed), gen_vstart(a.vlen, rng, a.outdir)]:
        summary[name] = n
    json.dump(dict(vlen=a.vlen, seed=a.seed, cases=summary),
              open(os.path.join(a.outdir, "gen_summary.json"), "w"), indent=1)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
