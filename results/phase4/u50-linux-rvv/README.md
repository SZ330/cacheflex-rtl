# LINUX_RVV guest on the RTL

Runs of the guest of `linux/rvv` (Linux 6.2 with vector context switching, `cacheflex.rvv=on`) and of its save and restore code on the
Verilator model of `U50CacheFlexVLEN{128,256,512}Config`, Ocelot `feb6947c`: the RTL revision of the six signed-off bitstreams.
These are `rtl_sim` results.  None of them is a result of U50-LNX-01..05, which need the card.

`rtl_sim/<run>/receipt.json` follows RESULT_SCHEMA; `tests/linux/test_rvv_results.py` checks every one against its files and against the
kernel patches of the tree.

## The stall and its cause

On the card the guest stopped in `cf_vrestore` / `cf_vsave`.  On the RTL it stops too, with the shipped kernel and with patch 0005 alone
(`linux_*` below).  The recorded signals of the run at VLEN 256, which stopped in `cf_vrestore`, show how:

1. The trap entry of the kernel does not clear `sstatus.VS`, and OpenSBI turns `mstatus.VS` on at reset.  Kernel and firmware code runs
   with the vector unit on.
2. A mispredicted return of the kernel fetches bytes that are not code.  `0xc70330d7` among them is a reserved OP-V encoding.  With VS on
   the core issues it to the vector unit, one cycle before it kills it.
3. The vector unit has given it an entry of its load queue by then.  A killed entry is released when its result arrives; for this encoding
   no unit produces one.  The entry stays.
4. The next `vsetvl` or vector CSR write waits for an empty load queue: for ever.  The core stops committing.

The model reports this as `BoomCore.sv:1642: Assertion failed`: the watchdog of BOOM for 8192 cycles without a commit
(`Pipeline has hung` in `core.scala`).

With VS off the decoder marks such a word as an exception and never issues it.  The fix turns the unit off in the kernel
(`linux/rvv/patches/0006-riscv-vector-unit-off-in-kernel.patch`) and in the firmware
(`linux/rvv/opensbi/0005-vector-unit-off-in-m-mode.patch`).  Only the save and restore code turns it on, and the trap return puts the
value of the interrupted context back a few instructions before `sret` / `mret`; neither piece of code has a branch in that window
(disassembly of the guest's Image and `fw_jump.elf`).

What is left is an erratum of the RTL in the signed-off bitstreams: a **user** program runs with VS on, so its own mispredicted branches
can still fetch such a word if one is within reach, and a program that executes one stops the core instead of getting SIGILL.  Only a
change of the vector unit repairs that.  That the stall seen on the card is this one is an inference; the card gives no trace.

## `vctx_*`: `cf_vsave` / `cf_vrestore` in S-mode

`experiments/phase4_u50_linux/vctx` compiles the functions `cf_vsave`, `cf_vrestore` and the lazy enabling out of the patched
`arch/riscv/kernel/cacheflex_vector.c`, takes the bits that the trap entry clears out of the patched `entry.S`, and runs them in S-mode
under Sv39: two vector tasks and one scalar task, preempted by timer interrupts at 20000, 6000 and 2500 cycles.  Every task compares all
32 registers and the vector CSRs with its own copy.  The phase `wrong` puts the reserved word on both sides of mispredicted branches.

| Run | Code | What it shows |
|---|---|---|
| `vctx_wrongpath_shipped_*` | the patch set of the published guest, phase `wrong` alone | **FAIL**: the core stops at the first restore, at each width |
| `vctx_patched_*` | with all patches of `linux/rvv/patches` | PASS, all phases, `wrong` first: 4904925 cycles at VLEN 128, 7554066 at 256, 12815067 at 512, no RTL assertion, no wrong register or CSR |
| `vctx_program_vs_on_vlen256` | with all patches | **FAIL**, a defect of an earlier test program: its own S-mode code ran with VS on, and a mispredicted return met the planted word.  Kept because it shows the exposure of code with branches |
| `vctx_shipped_*` | the patch set of the published guest | without the phase `wrong` there is no stall and no lost state at any width; this build of the program did not compare `vstart` after a save |
| `vctx_shipped_jitter_vlen128` | same | same, with random DRAM latency |
| `vctx_vstart_vlen128` | same, `vstart` compared | FAIL, as expected: `cf_vsave` leaves the live `vstart` at 0; patch 0005 repairs it |

## `rvvops_guest_program_*`: the vector operations of LNX-T10

`experiments/phase4_u50_linux/rvvops` builds the guest program `cf_rvvops_test` without Linux and with 259 elements (1027 in the guest):
`vlenb`, eleven operations on 32-bit elements (integer add at LMUL 1 to 8, FP32 multiply-add, strided, indexed, masked, short `vl`),
every element compared with a scalar model.  PASS with no RTL assertion in 534172 cycles at VLEN 128,
514641 at 256 and 504889 at 512.  This is a check of the program and of the vector unit, not the receipt of LNX-T10, which needs Linux.

## `linux_shipped_kernel_vlen128`, `linux_vstart_kernel_*`: the stall in Linux

All three are **FAIL** with the assertion named above, booted with `cacheflex.rvv=on`.  The program is
`cf_vctx_test`.

| Run | Kernel | The core stops at about cycle | Phase of the program |
|---|---|---|---|
| `linux_shipped_kernel_vlen128` | published | 68507000 | `yield_switch`; `fork_copies_state` failed before (the lost `vstart`) |
| `linux_vstart_kernel_vlen256` | with patch 0005, without 0006 | 74944000 | `forced_preemption` |
| `linux_vstart_kernel_mailbox_vlen128` | same, boot flow of the card (mailbox firmware) | 74397000 | `forced_preemption` |

## `linux_fixed_kernel_vlen128`, `linux_fixed_kernel_mailbox_vlen128`: the guest with all patches in Linux, stopped twice more

Both are **FAIL**, with the same assertion as above, at about cycle 115580000 and 144100000.  The second one uses the boot flow of the
card.  What the consoles say until then:

| Program | `linux_fixed_kernel_vlen128` | `linux_fixed_kernel_mailbox_vlen128` |
|---|---|---|
| `cf_vctx_test` (`U50-LNX-05/rvv`) | all 11 checks PASS.  `yield_switch`, where the published kernel stopped: 36 rounds, 105 involuntary switches, 0 bad.  `forced_preemption`: 9 rounds, 55 involuntary switches, 0 bad | rc=0; `forced_preemption`, where this boot flow stopped with patch 0005 alone, PASS |
| `kern_bl` (GEMM and attention, RVV baseline) | rc=0 | rc=0 |
| `cf_dev_test` (`U50-LNX-03/cf`) | PASS up to `other_process_refused`; the core stopped before `umode_privilege` was printed | rc=0 |
| `kern_cf` (GEMM and attention, CacheFlex) | not reached | GEMM equal to the baseline bit by bit; attention stopped after the `RVV_BL` passes, before any output of `RVV_CF` |

So the two places where the older kernels stopped pass now, and the guest is **not** free of the stall.  The cause of these two is not
known yet.

An earlier version of this page said that a resumed copy of the guest and four replays had passed the step where the first one stopped.
**That is withdrawn.**  Those copies of the simulator shared one simulated DRAM, so their results are not valid.  The boots archived here
were never copied, except `linux_vstart_kernel_vlen256`, whose copies had a DRAM of their own.

Two more boots of this guest (manifest `93b2e8d5135cef4b...`; VLEN 256 and 512) were still running on 2026-12-29 at 06:30 PST.  Their
logs come here with a receipt, whatever the verdict, when they end.  Until then:

| VLEN | Console |
|---|---|
| 256 | `cf_vctx_test` 11 of 11, `kern_bl` rc=0, `cf_dev_test` 13 of 13; the GEMM checks of `kern_cf` PASS, its attention was running |
| 512 | `cf_vctx_test` 11 of 11; `kern_bl` was running |

The guest of the deployment bundle (`linux-rvv-guest-20261229`, manifest `2c52c56f616b2d3b...`) has the same Image, firmware and driver as
the guest of these boots, by SHA-256.  Its test programs, initramfs and device trees are newer.

## The guest of the bundle on Spike

Spike is an instruction-set simulator: it has no Ocelot vector unit, so it cannot show the stall, and nothing here is an `rtl_sim` or
`u50_board` result.  It shows that the programs, their sizes and the order of the test lists are right before the card runs them.  Every
console was judged with the rules of the board session (`fpga/u50/board/linux_console.py`), without a problem:

| Test list | Boot modes | VLEN | Result |
|---|---|---|---|
| short list of the RTL boots | BL, CF disabled, CF enabled | 128, 256, 512 | all programs rc=0 |
| `kernels` (U50-LNX-04), W1 to W7 at the full size of BENCHMARK_PERF_SPEC | BL, CF enabled | 128, 256, 512 | every result within the tolerance of the oracle; nonzero SPM counts in every CF pass |
| `context` (U50-LNX-05), with the card's firmware and device trees | BL, CF disabled, CF enabled | 128, 256, 512 | all programs rc=0 |
| `scalar` and `panic`, with the card's firmware and device trees | BL, CF disabled | 128 | programs rc=0; the panic is recognised |
| `hang` | BL, CF disabled | 128 | recognised as a guest that does not end |

The CacheFlex instructions are a Spike extension of this task that models them in software.  These runs are not archived.
