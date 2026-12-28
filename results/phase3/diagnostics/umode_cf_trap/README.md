# SPM management instructions and CSRs on the bare normal-L2 RTL (diagnostic, not a qualification)

`LNX-T16` executes `spm_config`, `spm_allocate`, `spm_deallocate` and reads and writes of CSRs `0x5C0..0x5C4` as a Linux user process and expects SIGILL. No earlier program had put these words through the Phase-1 simulators. This bare-metal program did so first, in under a minute instead of hours into a boot.

Result on all five unmodified Phase-1 BL simulators: each of the 13 words raises `mcause = 2` at the word itself with rd unchanged, in U-mode and also in M-mode. `rtl_errors=0`. The console is identical at every width.

**What it does not show.** The words trap in M-mode too, because this RTL does not have them. So the SIGILL in `LNX-T16` shows that a user program cannot reach SPM management on this SoC. It is no evidence that a CacheFlex core denies the instructions to U-mode; that is `ABI-03` on the CacheFlex RTL, with the same guest test.

| file | content |
|---|---|
| `vlen_<N>.console.log` | `PROBE mode=<U or M> <word>:<mcause> ...` in the order of `sw/linux/include/cf_umode_probes.h` |
| `vlen_<N>.harness.log` | harness verdict |
| `inputs.sha256` | program image and simulator of each width |

Repeat with `experiments/phase3_linux/diag/run_umode_cf_trap.sh OUT_DIR`.
