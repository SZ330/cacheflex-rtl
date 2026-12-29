#!/usr/bin/env python3
"""Boot a LINUX_RVV guest on Spike: experiments/phase3_linux/scripts/spike_boot.py with cacheflex.rvv=on and a V hart.

    source linux/env.sh
    python3 experiments/phase4_u50_linux/scripts/spike_rvv.py --vlen 128 --bundle DIR --firmware fw_jump.elf --out DIR
        [--boot-mode MODE] [--bootargs ARGS] [--cacheflex libcacheflex_spike.so]

ARGS is what follows the common kernel arguments, "cacheflex.rvv=on" unless given; "" boots the scalar-only kernel.

Spike takes the hart ISA from the device tree, so V has to be in its riscv,isa here; the bundle's own DTB does not
advertise V.  Spike has no CacheFlex hardware.  --cacheflex loads the functional extension of spike_cacheflex/
(build.sh there) and adds the CacheFlex and L2 nodes, so the guest finds the hardware present.  Either way this is a
functional pre-check of guest software, never a qualification.
"""
import os
import pathlib
import re
import shlex
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "experiments/phase3_linux/scripts"))
import spike_boot  # noqa: E402

CACHEFLEX_NODES = """  cacheflex { compatible = "sz330,cacheflex"; };
  l2-cache {
    compatible = "sifive,inclusivecache0", "cache";
    cache-level = <2>;
    cache-unified;
    cache-block-size = <64>;
    cache-sets = <1024>;
    cache-size = <524288>;
  };
  htif {"""


def take(option):
    """Remove `option VALUE` from the command line and return VALUE."""
    if option not in sys.argv:
        return None
    i = sys.argv.index(option)
    value = sys.argv[i + 1]
    del sys.argv[i:i + 2]
    return value


def edit(text, pattern, new):
    text, n = re.subn(pattern, new, text)
    if n != 1:
        raise SystemExit("spike_rvv: unexpected device tree: %r matches %d times" % (pattern, n))
    return text


def main():
    vlen, extension, mode = int(take("--vlen")), take("--cacheflex"), take("--boot-mode") or "linux_bl"
    bootargs = take("--bootargs")
    out = pathlib.Path(sys.argv[sys.argv.index("--out") + 1])
    out.mkdir(parents=True, exist_ok=True)
    dts = (ROOT / "results/phase3/diagnostics/spike_precheck/spike_v_in_dt.dts").read_text()
    bootargs = "cacheflex.rvv=on" if bootargs is None else bootargs
    if "cacheflex.rvv=on" in bootargs.split():
        # the compute kernels use the vector FP16 conversions, which the Ocelot vector unit has
        dts = edit(dts, r"_zvl128b", "_zfhmin_zvfhmin_zvfh_zvl%db" % vlen)
    else:
        # V in the ISA string would switch user vector support on without the parameter; the trees of the SoC never have it
        dts = edit(dts, r"imafdcv_zvl128b", "imafdc")
    dts = edit(dts, r'(bootargs = "[^"]*)"', r'\1 %s"' % bootargs)
    # the timebase of the Chipyard configurations: 100 clock cycles per tick, as Spike counts 100 instructions per tick
    dts = edit(dts, r"timebase-frequency = <10000000>", "timebase-frequency = <1000000>")
    dts = edit(dts, r'boot-mode = "linux_bl"', 'boot-mode = "%s"' % mode)
    if extension:
        dts = edit(dts, r"  htif \{", CACHEFLEX_NODES)
        # named in the ISA string, not with --extension: that option registers it too late for its CSRs
        dts = edit(dts, r"_zicntr_zihpm", "_zicntr_zihpm_xcacheflex")
        spike = take("--spike") or shutil.which("spike") or "/opt/tools/riscv-tools/bin/spike"
        wrapper = out / "spike.sh"
        wrapper.write_text("#!/bin/sh\nexec %s --extlib=%s \"$@\"\n"
                           % (shlex.quote(spike), shlex.quote(str(pathlib.Path(extension).resolve()))))
        os.chmod(wrapper, 0o755)
        sys.argv += ["--spike", str(wrapper.resolve())]
    (out / "template.dts").write_text(dts)
    spike_boot.DTS = out / "template.dts"
    return spike_boot.main()


if __name__ == "__main__":
    raise SystemExit(main())
