"""Raw result path of numerical runs (HOST-ORACLE-01, SW-009): u50-oracle and u50-run --oracle.

A guest exports its output bytes as a "CFRB" image into the host-configured result buffer; the host
recomputes them.  Here every image is computed by this file with exact rational / integer arithmetic, so
the C oracle and these references check each other: right images pass, and every wrong, incomplete, stale
or sampled one is refused.
"""

import json
import re
import struct
import subprocess
from fractions import Fraction

import pytest
import u50_harness as h

SEED = 0x5EEDC0DE
MASK = (1 << 64) - 1
PAGE = 4096
GEMM, ATTN, FMA, SCALAR, COPY, VEC, VSTART, LAYER, BEAT = range(1, 10)
RANGES = h.REG["numerical_tolerances"]["input_ranges"]


def stream(i):
    z = (SEED + (i + 1) * 0x9E3779B97F4A7C15) & MASK
    z = ((z ^ z >> 30) * 0xBF58476D1CE4E5B9) & MASK
    z = ((z ^ z >> 27) * 0x94D049BB133111EB) & MASK
    return z ^ z >> 31


def f16_val(b):
    e, m = b >> 10 & 31, b & 0x3FF
    assert e != 31
    v = Fraction(m | 0x400, 1 << 25) * (1 << e) if e else Fraction(m, 1 << 24)
    return -v if b >> 15 else v


def f16_round(v, zero_sign=0):
    """Round an exact rational to FP16, ties to even."""
    s, a = (0x8000 if v < 0 else 0), abs(v)
    if a == 0:
        return zero_sign << 15
    e = 1
    while e < 31 and a >= Fraction(2) ** (e - 14):
        e += 1
    q = a / (Fraction(2) ** (e - 25))              # units of the last place of exponent field e
    n = q.numerator // q.denominator
    r = q - n
    n += r > Fraction(1, 2) or (r == Fraction(1, 2) and n & 1)
    bits = n if e == 1 else (e << 10) + n - 1024
    return s | min(bits, 0x7C00)


def operand(i, rng):
    lo, hi = rng
    x = lo + (hi - lo) * ((stream(i) >> 11) * 2.0 ** -53)
    return f16_round(Fraction(x))


def section(name, kind, elem, dims, data):
    return dict(name=name, kind=kind, elem=elem, dims=list(dims) + [0] * (6 - len(dims)), data=data)


def image(sections, vlen=512, variant=1, **over):
    hd = dict(magic=0x42524643, version=1, state=2, count=len(sections), dropped=0, vlen=vlen, variant=variant, seed=SEED)
    hd.update(over)
    off, table, body = PAGE, b"", b""
    for s in sections:
        table += struct.pack("<48sIIQQ6QQ", s["name"].encode(), s["kind"], s["elem"], off, len(s["data"]), *s["dims"], 0)
        pad = -len(s["data"]) % 64
        body += s["data"] + bytes(pad)
        off += len(s["data"]) + pad
    head = struct.pack("<8IQQ2Q", hd["magic"], hd["version"], hd["state"], hd["count"], hd["dropped"], hd["vlen"],
                       hd["variant"], 0, over.get("total", off), hd["seed"], 0, 0)
    return (head + table).ljust(PAGE, b"\0") + body


def u16s(v):
    return struct.pack("<%dH" % len(v), *v)


def gemm_section(M=5, N=7, K=9, name="gemm_E-t_RVV_CF_C"):
    lohi = RANGES["gemm"]
    A = [f16_val(operand(i, lohi)) for i in range(M * K)]
    B = [f16_val(operand(M * K + i, lohi)) for i in range(K * N)]
    C = [f16_round(sum(A[i * K + k] * B[k * N + j] for k in range(K))) for i in range(M) for j in range(N)]
    return section(name, GEMM, 2, (M, N, K, M, N, K), u16s(C))


def fma_section(n=400):
    out = []
    for op in range(4):
        for i in range(n):
            a, b, c = (stream(3 * i + k) & 0xFFFF for k in range(3))
            sp, sc = (a ^ b) >> 15 ^ (op in (1, 3)), c >> 15 ^ (op in (1, 2))
            mag = [x & 0x7FFF for x in (a, b, c)]
            inf = [m == 0x7C00 for m in mag]
            if max(mag) > 0x7C00 or (inf[0] and not mag[1]) or (inf[1] and not mag[0]):
                r = 0x7E00
            elif inf[0] or inf[1]:
                r = 0x7E00 if inf[2] and sc != sp else sp << 15 | 0x7C00
            elif inf[2]:
                r = sc << 15 | 0x7C00
            else:
                p, q = abs(f16_val(a) * f16_val(b)), abs(f16_val(c))
                r = f16_round((-p if sp else p) + (-q if sc else q), sp & sc)
            out.append(r)
    return section("fp16_fma", FMA, 2, (n, 4), u16s(out))


def scalar_section(n=64):
    out = []
    for i in range(n):
        x, y = stream(2 * i), stream(2 * i + 1)
        sx, sy = (((v & 0xFFFFFFFF) ^ 0x80000000) - 0x80000000 for v in (x, y))
        d = y >> 40
        out.append([(x + y) & MASK, (x - y) & MASK, x * y & MASK, x * y >> 64, x // d if d else MASK, x % d if d else x,
                    struct.unpack("<Q", struct.pack("<d", float(sx * sy + sx)))[0],
                    struct.unpack("<Q", struct.pack("<d", sx / (abs(sy) + 1)))[0]][i % 8])
    return section("scalar", SCALAR, 8, (n,), struct.pack("<%dQ" % n, *out))


def copy_section(n=100, base=100):
    return section("load_store_stream", COPY, 8, (n, base), struct.pack("<%dQ" % n, *(stream(base + i) for i in range(n))))


def vec_section(n=45, vlen=512):
    m, out = vlen // 32, []
    x = [stream(i) & 0xFFFFFFFF for i in range(n)]
    y = [stream(i) >> 32 for i in range(n)]
    add = [(a + b) & 0xFFFFFFFF for a, b in zip(x, y)]
    old = [a ^ 0xFFFFFFFF for a in x]
    out += add * 4
    out += [s if a < b else p for s, a, b, p in zip(add, x, y, old)]
    out += [add[i] if i % m < m // 2 + 1 else old[i] for i in range(n)]
    out += y + x[::-1] + y[::-1]
    out += [a if a < b else p for a, b, p in zip(x, y, old)]
    return section("vector_ops", VEC, 4, (n, 10), struct.pack("<%dI" % len(out), *out))


def vstart_section(vlen=512, groups=4):
    vlenb = vlen // 8
    g = 8 * vlenb                      # an LMUL 8 register group, in bytes
    s = b"".join(struct.pack("<Q", stream(i)) for i in range(groups * g // 8))
    out = bytearray()
    for e in range(4):
        for k in range(groups):
            src = s[k * g:(k + 1) * g]
            start = (max(64, vlenb) if k % 2 else 0) + (1 << e)
            for i, b in enumerate(src):
                el = i >> e
                on = i >= start and (k % 4 < 2 or src[el // 8] >> (el % 8) & 1)
                out.append(b if on else b ^ 0xFF)
    return section("vstart_store", VSTART, 1, (groups * g,), bytes(out))


def beat_cases(vlen):
    """(op, EEW bytes, LMUL, first element, vl, masked) of every case of vstart_in_beat, in order (u50_result_fmt.h)."""
    for op in ("vse", "vsse", "vsuxei"):
        for eew in (1, 2, 4, 8):
            for lmul in (2, 4, 8) if op == "vse" else (8,):
                m = vlen // 8 // eew
                for q in range(1, lmul):
                    for v in range(4) if op == "vse" else (q % 4,):
                        yield op, eew, lmul, q * m + v % 2, lmul * m - v % 2 * (m // 4), v >= 2


def beat_section(vlen=128):
    slot, out = vlen, bytearray()
    for c, (_, eew, _, first, vl, masked) in enumerate(beat_cases(vlen)):
        src = b"".join(struct.pack("<Q", stream((c * slot + i) // 8)) for i in range(0, slot, 8))
        for i, b in enumerate(src):
            k = i // eew
            on = first <= k < vl and (not masked or src[k // 8] >> k % 8 & 1)
            out.append(b if on else b ^ 0xFF)
    return section("vstart_in_beat", BEAT, 1, (len(out) // slot, slot), bytes(out))


def broken(s, byte=3, bit=2):
    d = bytearray(s["data"])
    d[byte] ^= 1 << bit
    return dict(s, data=bytes(d))


def check(tmp_path, img, require, *extra, code=0):
    f = h.write(tmp_path / "result.bin", img)
    p = subprocess.run([str(h.tool_path("oracle")), "--image", str(f), "--oracle", require,
                        "--vlen", "512", "--variants", "cf", *extra], capture_output=True, text=True, timeout=60)
    assert p.returncode == code, p.stderr + p.stdout
    return json.loads(p.stdout)


ALL = {"gemm": gemm_section, "fp16_fma": fma_section, "scalar": scalar_section, "load_store_stream": copy_section,
       "vector_ops": vec_section, "vstart_store": vstart_section}


# ---------------------------------------------------------------- the oracle itself
def test_right_results_pass(tmp_path):
    rep = check(tmp_path, image([f() for f in ALL.values()]), ",".join(ALL))
    assert rep["error"] is None and rep["correctness"]["verdict"] == "PASS"
    assert [s["verdict"] for s in rep["sections"]] == ["PASS"] * len(ALL)
    assert rep["correctness"]["failing_elements"] == 0 and rep["correctness"]["nan_inf_count"] == 0


@pytest.mark.parametrize("name", sorted(ALL))
def test_one_flipped_bit_fails(tmp_path, name):
    secs = {k: f() for k, f in ALL.items()}
    # FP16 GEMM is judged with the registry tolerance: flip an exponent bit there
    secs[name] = broken(secs[name], byte=3, bit=5 if name == "gemm" else 2)
    rep = check(tmp_path, image(list(secs.values())), ",".join(ALL), code=1)
    bad = [s for s in rep["sections"] if s["verdict"] == "FAIL"]
    assert len(bad) == 1 and bad[0]["name"].startswith(name) and bad[0]["failing_elements"] == 1
    assert rep["correctness"]["verdict"] == "FAIL"


@pytest.mark.parametrize("vlen", [128, 256])
def test_restarts_inside_a_store_beat(tmp_path, vlen):
    """U50-V09b: every byte is recomputed; the cases have what VERIFICATION_SPEC section 5 asks for."""
    cases = list(beat_cases(vlen))
    regs = 512 // vlen                 # registers in a 64-byte beat
    inside = {(op, eew, masked) for op, eew, _, first, vl, masked in cases
              if first * eew * 8 // vlen % regs and first < vl}
    assert {(op, eew, m) for op in ("vse", "vsse", "vsuxei") for eew in (1, 2, 4, 8) for m in (False, True)} == inside
    want = [c for c, x in enumerate(cases) if x[:4] == ("vse", 1, 8, 32)]
    assert [cases[c][5] for c in want] == [False, True] and all(cases[c][4] > 32 for c in want)

    s = beat_section(vlen)
    args = ("--vlen", str(vlen))
    rep = check(tmp_path, image([s], vlen=vlen), "vstart_in_beat", *args)
    assert rep["correctness"]["verdict"] == "PASS" and rep["sections"][0]["checked"] == len(cases) * vlen
    for c in (*want, 0, len(cases) - 1):
        _, eew, lmul, first, vl, _ = cases[c]
        # an element written below vstart, a byte lost at the end, one written past the group
        for i in (first * eew - 1, vl * eew - 1, vlen - 1):
            bad = bytearray(s["data"])
            bad[c * vlen + i] ^= 0xFF
            rep = check(tmp_path, image([dict(s, data=bytes(bad))], vlen=vlen), "vstart_in_beat", *args, code=1)
            assert (rep["sections"][0]["failing_elements"], rep["sections"][0]["first_failing_element"]) == (1, c * vlen + i)


def test_beat_sections_that_prove_nothing_are_refused(tmp_path):
    """No register follows the first of a beat from VLEN 512 on; a short list of cases or a wrong slot is no result."""
    s = beat_section(256)
    rep = check(tmp_path, image([dict(s, dims=[s["dims"][0], 256, 0, 0, 0, 0])]), "vstart_in_beat", code=1)
    assert "64-byte store beat" in json.dumps(rep) and rep["correctness"]["verdict"] == "FAIL"
    s = beat_section(128)
    rep = check(tmp_path, image([s], vlen=256), "vstart_in_beat", "--vlen", "256", code=1)
    assert "eight registers" in json.dumps(rep) and rep["correctness"]["verdict"] == "FAIL"
    one = dict(s, dims=[1, 128, 0, 0, 0, 0], data=s["data"][:128])
    rep = check(tmp_path, image([one], vlen=128), "vstart_in_beat", "--vlen", "128", code=1)
    assert rep["correctness"]["verdict"] == "FAIL"
    # the older section does not stand in for it
    rep = check(tmp_path, image([vstart_section(128, 4)], vlen=128), "vstart_in_beat", "--vlen", "128", code=1)
    assert rep["correctness"]["verdict"] == "FAIL"


def test_vstart_group_error_is_caught(tmp_path):
    """The unfixed store buffer drops registers of a group whose store starts at vstart != 0: those bytes stay old."""
    s = vstart_section()
    d = bytearray(s["data"])
    at = 512 + 64                      # VLEN 512: the second register of group 1
    d[at + 1:at + 64] = bytes(b ^ 0xFF for b in d[at + 1:at + 64])
    rep = check(tmp_path, image([dict(s, data=bytes(d))]), "vstart_store", code=1)
    assert rep["sections"][0]["failing_elements"] == 63


@pytest.mark.parametrize("over,why", [
    ({"state": 1}, "incomplete|complete|OPEN|state"),   # the guest stopped before it was done
    ({"magic": 0}, "."), ({"version": 2}, "."), ({"seed": 1}, "seed"), ({"vlen": 1024}, "VLEN|vlen"),
    ({"variant": 0}, "variant|BL|CF"), ({"dropped": 1}, "."), ({"count": 0}, "."), ({"count": 32}, "."),
    ({"total": 1 << 40}, "."), ({"total": PAGE}, "."),
])
def test_bad_headers_are_refused(tmp_path, over, why):
    rep = check(tmp_path, image([copy_section()], **over), "load_store_stream", code=1)
    assert rep["correctness"]["verdict"] == "FAIL" and re.search(why, rep["error"])


@pytest.mark.parametrize("mut,why", [
    (lambda s: s["dims"].__setitem__(3, 10), "sampled"),            # a sampled region is no complete result
    (lambda s: s["dims"].__setitem__(0, 6), "."),                   # shape and bytes disagree
    (lambda s: s["dims"].__setitem__(0, 1 << 40), "."), (lambda s: s.__setitem__("kind", 99), "."),
    (lambda s: s.__setitem__("elem", 4), "."), (lambda s: s["dims"].__setitem__(2, 0), "."),
])
def test_bad_sections_are_refused(tmp_path, mut, why):
    s = gemm_section()
    mut(s)
    rep = check(tmp_path, image([s]), "gemm", code=1)
    assert rep["sections"][0]["verdict"] == "FAIL" and re.search(why, rep["error"])


def test_offsets_never_leave_the_image(tmp_path):
    img = bytearray(image([copy_section()]))
    for off in (0, 64, PAGE + 1, len(img), 1 << 63, MASK - 63):
        struct.pack_into("<Q", img, 64 + 56, off)
        check(tmp_path, bytes(img), "load_store_stream", code=1)
    check(tmp_path, image([copy_section()])[:PAGE + 64], "load_store_stream", code=1)
    check(tmp_path, b"", "load_store_stream", code=1)
    check(tmp_path, bytes(PAGE), "load_store_stream", code=1)


def test_sections_must_be_there_once(tmp_path):
    ok = image([copy_section(), gemm_section()])
    check(tmp_path, ok, "load_store_stream,gemm_E-t")
    assert "missing" in check(tmp_path, ok, "load_store_stream,gemm_W1", code=1)["error"]
    assert "missing" in check(tmp_path, ok, "gemm_E", code=1)["error"]          # not a name prefix up to '_'
    assert "duplicate" in check(tmp_path, image([copy_section(), copy_section()]), "load_store_stream", code=1)["error"]


@pytest.mark.parametrize("args", [
    [], ["--image", "x"], ["--oracle", "scalar"], ["--image", "/nonexistent", "--oracle", "scalar"],
    ["--image", "/dev/null", "--oracle", ""], ["--image", "/dev/null", "--oracle", "a", "--vlen", "300"],
    ["--image", "/dev/null", "--oracle", "a", "--variants", "bl,cf"],
])
def test_usage(args):
    p = subprocess.run([str(h.tool_path("oracle")), *args], capture_output=True, text=True, timeout=30)
    assert p.returncode == 64 and not p.stdout


# ---------------------------------------------------------------- u50-run --oracle
def guest_run(tmp_path, img, require="load_store_stream", extra=(), expect=2, **kw):
    """The mock guest copies its input (a result image) to the result buffer, as a program exporting it would."""
    text = h.cfmg("XOR_COPY", flags=h.MG_USE_SPM, vlen=512, in_gpa=h.IN_GPA, in_size=len(img), arg=0,
                  profile_code=h.profile(512, True)["code_int"])
    g = h.make_guest(tmp_path, vlen=512, cf=True, text=text, **kw)
    h.write(tmp_path / "in.bin", img)
    return h.run("run", "--device", "mock:state=%s" % (tmp_path / "card.state"), *g.args(), "--input", tmp_path / "in.bin",
                 "--input-gpa", h.hx(h.IN_GPA), "--oracle", require, *extra, tmp_path=tmp_path, expect=expect)


def params(tmp_path):
    """Run-parameter page the host left in guest memory."""
    gpa = h.MM["RUN_PARAMS_BASE"]
    h.run("dump", "--device", "mock:state=%s" % (tmp_path / "card.state"), "--gpa", h.hx(gpa), "--size", str(PAGE), "--out",
          tmp_path / "params.bin", tmp_path=tmp_path)
    b = (tmp_path / "params.bin").read_bytes()
    magic, version, count, _ = struct.unpack_from("<4I", b)
    assert magic == 0x42504643 and version == 1
    rows = [struct.unpack_from("<24sQ", b, 16 + 32 * i) for i in range(count)]
    return {k.rstrip(b"\0").decode(): v for k, v in rows}


def test_run_checks_the_downloaded_bytes(tmp_path):
    img = image([copy_section(), gemm_section()])
    r = guest_run(tmp_path, img, "load_store_stream,gemm_E-t", ["--output", tmp_path / "out.bin"]).r
    assert r["correctness"]["verdict"] == "PASS"                    # status stays BLOCKED: this is the mock
    assert r["status"] == "BLOCKED"
    assert r["host"]["oracle"]["error"] is None and len(r["host"]["oracle"]["sections"]) == 2
    assert r["workload"]["output_sha256"] == h.sha256(img) and (tmp_path / "out.bin").read_bytes() == img
    assert r["workload"]["shape"] == {"op": "gemm", "dims": {"M": 5, "N": 7, "K": 9}}
    assert r["correctness"]["tolerances"] == "fp32_widening_or_small_k"


@pytest.mark.parametrize("img", [image([broken(copy_section())]), image([copy_section()], state=1), image([gemm_section()]),
                                 image([copy_section()], vlen=256), bytes(PAGE)], ids="wrong open missing width empty".split())
def test_run_with_wrong_or_missing_results_fails(tmp_path, img):
    r = guest_run(tmp_path, img, expect=1).r
    assert r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL"


def test_result_of_an_earlier_run_is_not_accepted(tmp_path):
    guest_run(tmp_path, image([copy_section()]))
    g = h.make_guest(tmp_path, vlen=512, cf=True, name="nop")       # writes no result at all
    r = h.run("run", "--device", "mock:state=%s" % (tmp_path / "card.state"), *g.args(), "--oracle", "load_store_stream",
              tmp_path=tmp_path, expect=1).r
    assert r["correctness"]["verdict"] == "FAIL"


def test_params_reach_the_guest_and_do_not_outlive_the_run(tmp_path):
    img = image([copy_section()])
    base, size = h.MM["HOST_SHARED_BASE"], h.MM["HOST_SHARED_SIZE"]
    guest_run(tmp_path, img, extra=["--param", "CF_GEMM_CASES=0x80", "--param", "CF_GEMM_FULL=1"])
    assert params(tmp_path) == {"CF_GEMM_CASES": 0x80, "CF_GEMM_FULL": 1, "RESULT_ADDR": base, "RESULT_SIZE": size}
    guest_run(tmp_path, img, extra=["--result-gpa", h.hx(base + 0x10000), "--result-size", "0x100000"])
    assert params(tmp_path) == {"RESULT_ADDR": base + 0x10000, "RESULT_SIZE": 0x100000}


@pytest.mark.parametrize("extra", [
    ["--result-gpa", "0x8f000000", "--result-size", "0xf00000"],    # HOST_SHARED and the page
    ["--result-gpa", "0x8feff000", "--result-size", "0x1000"],
    ["--input-gpa", "0x8feff000"],
])
def test_nothing_may_cover_the_parameter_page(tmp_path, extra):
    r = guest_run(tmp_path, image([copy_section()]), extra=extra, expect=1).r
    assert r["host"]["outcome"] == "OVERLAP" and "run-parameter page" in r["host"]["error"]
    assert r["host"].get("run") is None or r["host"]["run"]["launched"] is False


@pytest.mark.parametrize("extra", [
    ["--param", "X"], ["--param", "=1"], ["--param", "X=y"], ["--param", "A=1", "--param", "A=2"],
    ["--param", "RESULT_ADDR=1"], ["--param", "N" * 24 + "=1"], ["--expect-sha256", "0" * 64], ["--output-size", "64"],
    ["--result-gpa", "0x8f000000", "--result-size", "64"],
])
def test_run_usage(tmp_path, extra):
    guest_run(tmp_path, image([copy_section()]), extra=extra, expect=64)


def test_oracle_needs_a_validated_program(tmp_path):
    f = h.write(tmp_path / "raw.bin", h.cfmg("NOP"))
    r = h.run("run", "--device", "mock", "--image", f, "--image-gpa", h.hx(h.IMG_GPA), "--oracle", "scalar",
              tmp_path=tmp_path, expect=1).r
    assert r["status"] == "FAIL" and not r["host"].get("run") and "--manifest" in json.dumps(r["host"])
