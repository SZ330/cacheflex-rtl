#!/usr/bin/env python3
"""Boot a LINUX_RVV guest on a CacheFlex Verilator simulator: phase3_linux/scripts/run_boot.py with the CF SoCs.

    python3 experiments/phase4_u50_linux/scripts/run_rvv_boot.py --sims DIR --vlen N --bundle DIR/bundle/rtl/<mode>
                                                                 --run-dir DIR [run_boot.py options]

--sims is the phase2_cf_rtl output directory: DIR/vlen_N/simulator-U50CacheFlexVLENNConfig.
"""
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "experiments/phase3_linux/scripts"))
import run_boot  # noqa: E402

i = sys.argv.index("--sims")
os.environ["P1_OUT"] = str(pathlib.Path(sys.argv[i + 1]).resolve())
del sys.argv[i:i + 2]
run_boot.CONFIGS = {n: "U50CacheFlexVLEN%dConfig" % n for n in (128, 256, 512)}
run_boot.main()
