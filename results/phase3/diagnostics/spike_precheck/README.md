# Spike functional pre-check of the G5L-RTL boot bundle (diagnostic, not a qualification)

Boots the exact kernel `Image` and `initramfs.cpio` of bundle `bundle_2cf26976d02a` (the bundle of the VLEN=128 G5L-RTL run) on the Spike ISA simulator. This takes about a minute instead of the days the RTL run takes. The real guest console is then fed through `make_receipts.py`. This is how three defects were found before the RTL run reached them: the `DIAG_SWMODEL` block parse, the swmodel kernel `spill` counter, and the l2bench resolution. These are not receipts. Spike is not the RTL.

| input | sha256 (`inputs.sha256`) |
|---|---|
| Spike 1.1.1-dev | `/opt/tools/riscv-tools/bin/spike` (read-only, outside the project) |
| firmware | stock OpenSBI 1.2 `fw_jump`, from the same pinned source with **no** project patch. Spike's HTIF has no Phase-1 string device, so overlay `0001` cannot run there |
| `Image`, `initramfs.cpio` | identical to `bundle_2cf26976d02a` |

Spike takes the hart ISA from `--dtb`. So two variants are needed to cover the RTL's "V in hardware, not advertised" configuration:

| log | DT | outcome |
|---|---|---|
| `console_spike_no_v.log` (`spike_no_v.dts`) | `rv64imafdc`, `sz330,boot-mode = "linux_bl"`, the bundle's `rng-seed` | T03 PASS, every T04 program exits 0, DIAG_SWMODEL PASS, all kernel counters in the LNX-T15 list are 0, poweroff. Fails only where V is required: T10_DIAG `kernel_hw_vlenb`, and T16 `query_caps`, whose profile id derives from vlenb |
| `console_spike_v_in_dt.log` (`spike_v_in_dt.dts`) | `v` advertised | The kernel's vlenb probe returns 16; `query_caps` reports profile `0x0107` and `vlen_bits=128`. The remaining failures exist because advertising V enables Linux RVV (`flags` carries `CF_CAP_RVV`, `user_rvv_off_sigill`), which the linux_bl DTB never does |

`make_receipts.py` on the no-V log (scratch results, not published) gives PASS for:
- LNX-T02 and LNX-T03;
- all 11 LNX-T04 cells, where the host oracle checks the RISC-V guest's GEMM output bit-exactly and attention against FP64;
- LNX-T15.

LNX-T01 fails there only on Spike facts: the DTB is at `0x82200000`, and stock OpenSBI has no medeleg[24] line. LNX-T16 fails as above.

## Instruction profile (Spike `-l`, whole run)

| bundle | total | kernel | of which blake2s |
|---|---|---|---|
| before `rng-seed` and `CRYPTO_MANAGER_DISABLE_TESTS` | 88.2M | 41.5M | 8.4M |
| `bundle_2cf26976d02a` | 77.6M | 30.4M | 0.18M |

The blake2s cost came from two sources:
- **Unseeded CRNG.** The CRNG never initialised, because the SoC has no entropy source. Every `get_random_*()` then re-ran `extract_entropy`.
- **Boot self-test.** With `CRYPTO` unset, the BLAKE2s library ran its self-test at every boot.

Spike counts instructions; it does not model RTL time. Time-bounded guest loops, such as the `cf_lnx_sys` preemption spins on vDSO `clock_gettime` (about 9.4M instructions in one vDSO window here), cost guest time on the RTL, not instructions.
