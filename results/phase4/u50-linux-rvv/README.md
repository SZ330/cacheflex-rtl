# LINUX_RVV guest on the RTL

Runs of the guest of `linux/rvv` (Linux 6.2 with vector context switching, `cacheflex.rvv=on`) and of its save and restore code on the
Verilator model of `U50CacheFlexVLEN{128,256,512}Config`, Ocelot `feb6947c`: the RTL revision of the six signed-off bitstreams.
These are `rtl_sim` results.  None of them is a result of U50-LNX-01..05, which need the card.

`rtl_sim/<run>/receipt.json` follows RESULT_SCHEMA; `tests/linux/test_rvv_results.py` checks every one against its files and against the
kernel patches of the tree.

## `vctx_*`: `cf_vsave` / `cf_vrestore` in S-mode

`experiments/phase4_u50_linux/vctx` compiles the functions `cf_vsave`, `cf_vrestore` and the lazy enabling out of the patched
`arch/riscv/kernel/cacheflex_vector.c` and runs them in S-mode under Sv39, two vector tasks and one scalar task, preempted by timer
interrupts at 20000, 6000 and 2500 cycles.  Every task compares all 32 registers and the vector CSRs with its own copy.

| Run | Code | What it shows |
|---|---|---|
| `vctx_shipped_*` | the patch set of the published guest | no stall and no lost state at any width; this build of the program did not compare `vstart` after a save |
| `vctx_shipped_jitter_vlen128` | same | same, with random DRAM latency |
| `vctx_vstart_vlen128` | same, `vstart` compared | FAIL, as expected: `cf_vsave` leaves the live `vstart` at 0 |
| `vctx_patched_*` | with `linux/rvv/patches/0005-riscv-cacheflex-vector-vstart.patch` | PASS |

This program does not reproduce the stall of the card.  It does not have OpenSBI, superpage mappings, SPM traffic at the same time, or the
latency of the HBM.

## `linux_shipped_kernel_vlen128`: the stall on the RTL

The published scalar kernel, booted with `cacheflex.rvv=on` on the same model: **FAIL**.  The test program `cf_vctx_test` runs its first
three phases (`fork_copies_state` fails because of the lost `vstart`, the defect that patch 0005 repairs) and the core stops committing
instructions at about cycle 68507000, in the phase in which three vector processes call `sched_yield` in turn.  The model reports this as
`Pipeline has hung` (`BoomCore`, 8192 cycles without a commit).  This is the stall of the card, reproduced.
