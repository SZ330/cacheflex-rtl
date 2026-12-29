#!/usr/bin/env python3
"""Run a long qualification image as two programs that share its work, on the CacheFlex simulator of one width.

  split_image.py --vlen N --out DIR [--jobs J] cf_vm|cf_fuzz|cf_fuzz_bp ...

At VLEN = 2048 these images need more than two hours each.  The halves (<image>_a, <image>_b) differ from the image only in

  cf_vm       the passes of the loop of V-024/ptw_vector_lsu: 0..127 and 128..255; every other case is in both
  cf_fuzz*    the seed: the first and the second

and are built, run and judged like it (build_tests.sh, run_tests.py), in DIR instead of $P2_OUT.  They are no substitute in a
qualification: opv_regression.py --halves lists them beside the image, which stays "not run"."""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import p2catalog  # noqa: E402
import p2lib  # noqa: E402

LOOP = "for (int i = 0; i < 256; i++) {"
SEEDS, SEED = "#define CF_FUZZ_NSEEDS 2", "CF_FUZZ_SEED0 + (uint64_t)s * 0x1000"
ONE = (SEEDS, "#define CF_FUZZ_NSEEDS 1")
FUZZ = {"a": [ONE], "b": [ONE, (SEED, "CF_FUZZ_SEED0 + 0x1000 + (uint64_t)s * 0x1000")]}
EDITS = {"cf_vm": {"a": [(LOOP, LOOP.replace("256", "128"))], "b": [(LOOP, LOOP.replace("i = 0", "i = 128"))]},
         "cf_fuzz": FUZZ, "cf_fuzz_bp": FUZZ}


def source(image, half):
    """The program text of one half"""
    t = p2catalog.by_name([image])[0]
    with open(os.path.join(p2lib.P2_DIR, t["srcs"][0])) as f:
        text = f.read()
    for old, new in EDITS[image][half]:
        if text.count(old) != 1:
            raise ValueError("%s: %r is there %d times" % (t["srcs"][0], old, text.count(old)))
        text = text.replace(old, new)
    return text


def build(vlen, out, images):
    """The halves in DIR/vlen_N/tests, with the functions of build_tests.sh"""
    w = os.path.join(out, "vlen_%d" % vlen)
    tests = os.path.join(w, "tests")
    os.makedirs(tests, exist_ok=True)
    sim = p2lib.simulator(vlen, "CF")
    if not os.path.lexists(os.path.join(w, os.path.basename(sim))):
        os.symlink(sim, os.path.join(w, os.path.basename(sim)))
    halves, rows = [], []
    for i in images:
        t = p2catalog.by_name([i])[0]
        for h in EDITS[i]:
            src = os.path.join(tests, "%s_%s.c" % (i, h))
            with open(src, "w") as f:
                f.write(source(i, h))
            halves.append(dict(t, name="%s_%s" % (i, h)))
            rows.append(" ".join(["build", halves[-1]["name"], str(t["id"]), *t.get("defs", []), src]))
    with open(os.path.join(HERE, "build_tests.sh")) as f:
        head = f.read().split("mapfile -t ROWS")[0].replace(
            '"$(dirname "${BASH_SOURCE[0]}")/../env.sh"', '"%s"' % os.path.join(p2lib.P2_DIR, "env.sh"))
    script = os.path.join(tests, "build_halves.sh")
    with open(script, "w") as f:
        f.write(head + "\n".join(rows + ['echo "RV_GCC=$RV_GCC"', ""]))
    p = subprocess.run(["bash", script, str(vlen)], env=dict(os.environ, P2_OUT=out), check=True, capture_output=True, text=True)
    print(p.stdout, end="")
    gcc = p.stdout.rsplit("RV_GCC=", 1)[1].strip()
    p2catalog.TESTS[:] = halves
    p2catalog.main(["--manifest", tests, "--vlen", str(vlen), "--gcc", gcc, "--march", "rv64imafdv"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vlen", type=int, required=True, choices=p2lib.VLENS)
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("images", nargs="+", choices=sorted(EDITS))
    a = ap.parse_args(argv)
    out = os.path.abspath(a.out)
    build(a.vlen, out, a.images)
    if a.build_only:
        return 0
    os.environ["P2_OUT"] = out
    import run_tests
    return run_tests.main(["--vlen", str(a.vlen), "--variant", "CF", "--jobs", str(a.jobs), "--fresh",
                           *[t["name"] for t in p2catalog.TESTS]])


if __name__ == "__main__":
    sys.exit(main())
