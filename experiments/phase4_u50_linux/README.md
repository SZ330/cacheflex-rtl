# Phase 4: guest Linux with RVV and CacheFlex for the U50

The guest itself is [linux/rvv](../../linux/rvv/build_rvv_guest.py), its place on the card is
[fpga/u50/board](../../fpga/u50/board/README.md).  Here are the tools that try it out before the card, and the results of the RTL
runs are in [results/phase4/u50-linux-rvv](../../results/phase4/u50-linux-rvv/README.md).

| Path | What it is |
|---|---|
| `vctx/` | the kernel's vector save and restore code alone, in S-mode under timer interrupts, on the RTL: minutes instead of a day |
| `rvvops/` | the guest program of LNX-T10 (eleven vector operations against a scalar model) without Linux, on the RTL |
| `scripts/run_rvv_boot.py` | boots the whole guest on the RTL |
| `scripts/spike_rvv.py`, `spike_cacheflex/` | boots it on Spike, with a functional model of the CacheFlex instructions.  Development aid only |
| `scripts/spike_mailbox.py` | the same with the card's firmware and device tree |
| `spike_hostshm/`, `scripts/spike_mailbox.py --handoff N` | LNX-T13 with `u50-run`'s own host code: a model of a write-back cache in front of `HOST_SHARED` which the host's accesses go past, and of the L2 controller's `Flush64` register.  `--skip 1` or `--skip 2` ignores the guest's cache operations before it reads or after it writes, and the exchange has to fail.  Development aid only |
| `scripts/mailbox_console.py` | console and exit status out of a dump of the mailbox |
| `scripts/make_receipts.py` | archives a finished RTL run with a receipt |

All builds go below `out/`, inside the repository.  The simulators are those of `experiments/phase2_cf_rtl/scripts/build_sim.sh`:
`SIMS/vlen_<N>/simulator-U50CacheFlexVLEN<N>Config`.

## The guest

```sh
source linux/env.sh
OCELOT_JOBS=8 python3 linux/rvv/build_rvv_guest.py --out $PWD/out/rvv --base $PWD/out/rvvbase \
    --hw-dts SIMS/vlen_128/generated-src/chipyard.TestHarness.U50CacheFlexVLEN128Config/chipyard.TestHarness.U50CacheFlexVLEN128Config.dts all
```

`out/rvv/bundle` is then what `fpga/u50/scripts/make_bundle.py --linux` takes.

## The context switch code on RTL

```sh
experiments/phase4_u50_linux/vctx/build.sh 128 out/vctx/v128        # default: the patch set of the LINUX_RVV kernel
python3 experiments/phase4_u50_linux/vctx/run.py --sim SIMS/vlen_128/simulator-U50CacheFlexVLEN128Config \
    --image out/vctx/v128 --out out/vctx/v128/run                   # 25 min at VLEN 128, 100 min at VLEN 512
```

The vector operations of LNX-T10 run the same way, on a shorter vector than in the guest (259 elements instead of 1027):

```sh
experiments/phase4_u50_linux/rvvops/build.sh 128 out/rvvops/v128
python3 experiments/phase4_u50_linux/vctx/run.py --name rvvops --sim SIMS/vlen_128/simulator-U50CacheFlexVLEN128Config \
    --image out/rvvops/v128 --out out/rvvops/v128/run               # a few minutes
```

## The guest on RTL

```sh
python3 experiments/phase4_u50_linux/scripts/run_rvv_boot.py --sims SIMS --vlen 128 --bundle out/rvv/bundle/rtl/linux_cf_enabled \
    --run-dir out/boot/v128 --max-cycles 600000000 --wall-timeout 345600
```

About 3 kHz at VLEN 128 and 2 kHz at VLEN 512: a boot with the CacheFlex tests takes a day or more, and one core.
`rtl/<mode>` has the HTIF console.  `mailbox/<mode>` has the firmware of the card, which writes to the mailbox and never exits: run it with

```sh
    --plusarg +stall=40000000 --plusarg +progress=8ff00070 --plusarg +dump=8ff00000:98304:mailbox.bin
```

so that the simulator stops when the log stands still, and `mailbox_console.py` reads the dump.
