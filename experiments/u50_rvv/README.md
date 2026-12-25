# Directed CacheFlex programs on the U50

Board images of two Phase 2 programs, for the on-card tests that need a hazard produced on purpose and every single
instruction checked: U50-S02, S03 (`cf_vec`: clean and dirty conversion) and U50-S06, S08, S09, S10 (`cf_bridge`:
`spm_wb`, squash, faulting bridge, O-01..O-12).

| File | What it does |
|---|---|
| `board_rt.c` | replaces the simulator interface of `experiments/phase1_bl_qual/tests/common/p1_rt.c`: the console goes to the mailbox log, the instruction log into the host's result buffer, the exit code and SPM telemetry into the mailbox |
| `board_weak.h` | makes the replaced functions weak, for the compiler and the linker |
| `board.ld` | layout of the image in the 256 MiB of guest DRAM; the result buffer (`0x8F000000`) is an address, not a section |
| `Makefile` | builds `<B>/elf/cf-<VLEN>/directed/{cf_vec,cf_bridge}.{elf,manifest.json}` with the ABI stamp, `verify-elf` and manifest checks of `sw/Makefile` |
| `replay.py` | verdict of one run, on the host: replays the downloaded log on `tests/oracle/cforacle/archmodel.py` |

The test sources are those of `experiments/phase2_cf_rtl/tests`, unchanged.

```sh
make -C sw ENV=u50_board B=$PWD/out/sw all                # benchmark and acceptance images
make -C experiments/u50_rvv B=$PWD/out/sw -j4             # these images, in the same tree
```

`fpga/u50/scripts/make_bundle.py` packages both sets with `replay.py` and the model, and `fpga/u50/board/board_plan.py`
holds the exact commands. `fpga/u50/scripts/soc_cosim.py --cases directed_cf_vec,directed_cf_bridge` runs the same images
and the same replay commands on the RTL of the bitstream.

## What PASS means

- The program ended with exit code 0 and no failed self-check.
- The bytes the host read from HBM are the bytes the guest wrote (FNV-1a in the mailbox log), so the completion flush
  covered them.
- Every logged instruction has the trap, register, bridged line and memory contents of the sequential ISA model.
- The case the on-card test asks for is in the log.

## What it does not show

- `cf_bridge` also has cases (V-021) whose proof is the number of DRAM transactions of a line. The card has no such
  counter: the data of these cases is checked, the count is listed under `not_observable`. No on-card test asks for it.
- The RTL counters that Phase 2 required to be non-zero (replayed loads, loads overlapping a bridge) do not exist on the
  card either. For O-09 the program itself measures the overlap in cycles and fails without it.
- `cf_vm.c` (Sv39 translation faults of a bridge) is not packaged: one of its cases executes an undefined CacheFlex word,
  and `verify-elf` never accepts an image that contains one. U50-S09 uses physical addresses outside the DRAM.
