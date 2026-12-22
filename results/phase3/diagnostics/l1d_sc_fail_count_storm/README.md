# RTL finding: Ocelot BOOM L1D "failed too many SCs in a row" assertion under Linux (Phase-1 BL RTL)

This is a diagnostic record, not a qualification receipt. It explains `linux/patches/linux/0004-riscv-ocelot-sc-fail-count-errata.patch`.

## Run

| | |
|---|---|
| bundle | `bundle_50f6756880fe`: patches 0001–0003, without 0004 (`bundle_manifest.json`) |
| simulator | VLEN=128 `SmallBobcatV128Config`, Phase-1 Verilator simulator, unmodified (sha256 `c723681c…`); `BoomNonBlockingDCache.sv` sha256 `28282c8b…` |
| log files | `console.log`, `harness.log`, `run.json` (copies of the raw run `g5l_vlen128_c`) |

This was the first RTL boot to reach user space, with 0 RTL messages until this point:
- **Kernel.** `Run /init as init process` at 0.222 s.
- **PID 1.** `@@CF PID1 pid=1` at 0.27 s, after 4 h 32 min of wall time.

`/init` then printed `/proc/cpuinfo`, and while it did:

```
[103157000] %Error: BoomNonBlockingDCache.sv:491: Assertion failed in TOP...dcache.assert__assert_4: 'assert' failed.
[p1] RTL_ASSERT count=1 cycle=51578388 ... (one per cycle)
[p1] RTL assertion storm at cycle 51578587; assertions off, dumping
[p1] RESULT verdict=RTL_ASSERT_STORM exit_code=-1 cycles=53578589 wall_s=17628.96 khz=3.039 rtl_errors=200
```

The 200 messages come from one condition that held for 200 consecutive cycles (51578388 to 51578587).

## Cause

**The check.** `generators/boom/src/main/scala/lsu/dcache.scala:658-704` (generated `BoomNonBlockingDCache.sv:491`):
```scala
when (s2_valid(0)) {
  when (s2_req(0).addr === debug_sc_fail_addr) {
    when (s2_sc_fail) { debug_sc_fail_cnt := debug_sc_fail_cnt + 1.U }
    .elsewhen (s2_sc) { debug_sc_fail_cnt := 0.U }
  } .otherwise {
    when (s2_sc_fail) { debug_sc_fail_addr := s2_req(0).addr; debug_sc_fail_cnt := 1.U }
  }
}
assert(debug_sc_fail_cnt < 100.U, "L1DCache failed too many SCs in a row")
```
Only two events reset the count: a successful SC to the counted address, or a failed SC to another address. A successful SC elsewhere does not.

**The guest pattern.** Linux 6.2's `restore_all` (`arch/riscv/kernel/entry.S:316`, `0xffffffff80001c24`) clears any dangling reservation on every trap return with `sc.d zero, a2, PT_EPC(sp)`, which has no LR before it.
- That SC fails by design.
- For every trap from user mode it targets the same address: the task's `pt_regs` at the top of its kernel stack.
- A process that takes 100 syscalls, page faults or interrupts with no failed SC to another address in between therefore reaches the limit. A new process does this almost immediately.

**Reproduction from the guest side.** `sc_fail_replay.py` applies the rule above to a Spike commit log of the same `Image` and `initramfs.cpio`:

| bundle | SCs | trap-return SCs (successful) | other failed SCs | max count | count reaches 100 |
|---|---|---|---|---|---|
| `50f6756880fe` (no 0004) | 26418 | 7185 (0) | 27 | **210** | yes, at a `pt_regs` slot right after the second `c_start` of `cat /proc/cpuinfo`. This is where the RTL run stopped |
| `15ca3f7341c1` (0004) | 33608 | 14368 (0) | 30 | **1** | never |

The L1D behaves correctly. A failed SC without a reservation is the required behaviour, and the RTL shows no livelock: the debug counter never resets on the pattern Linux uses. The defect is the assertion.

## Workaround in the guest kernel

`CONFIG_RISCV_ERRATA_OCELOT_SC_FAIL_COUNT=y` (patch 0004):
- `restore_all` issues a second reservation-clearing SC, `sc.d zero, a0, (t0)` with `t0 = sp + PT_STATUS`, storing the value just loaded from that slot. It fails as well, because the first SC invalidated any reservation, and every trap return now ends with the counter at 1.
- The kernel prints `cacheflex: errata ocelot_sc_fail_count: ...`, and the bundle manifest lists it under `kernel.errata`. LNX-T01 checks that the two lists match.

## Reproduce

```
spike --isa=rv64imafdc_zicntr_zihpm -m256 --log-commits --dtb=spike_no_v.dtb --kernel=<bundle>/Image fw_lowinitrd.elf \
  2>&1 >console.txt | grep -E '\(0x1[0-9a-f]{5}[2a]f\)|0xffffffff80001c22 ' > lrsc.txt
python3 sc_fail_replay.py lrsc.txt --restore-all ffffffff80001c20     # restore_all from System.map
```

The extracts are `spike_lrsc_bundle_*.txt.xz` and the results are in `replay_bundle_*.json`. The DT and firmware are those in `../spike_precheck`. The `50f6756880fe` extract also carries a few unused marker lines: `__switch_to`, `hvc_sbi_tty_put`, `c_start`.

## Next action for the RTL owner

Choose one:
- reset `debug_sc_fail_cnt` on any successful SC or any LR;
- count only SCs that follow an LR to the same line;
- drop this debug assertion.

Then drop `CONFIG_RISCV_ERRATA_OCELOT_SC_FAIL_COUNT` and rerun G5L-RTL.
