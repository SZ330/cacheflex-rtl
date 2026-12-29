# RTL finding: Ocelot BOOM NBDTLB `sfence.vma` assertion (Phase-1 BL RTL, every VLEN)

This is a diagnostic record, not a qualification receipt. It explains `linux/patches/linux/0002-riscv-ocelot-sfence-addr-errata.patch`.

## Run

| | |
|---|---|
| bundle | Phase-3 boot bundle without the 0002 patch (manifest sha256 `d0b09ca2…`) |
| simulator | VLEN=128 `SmallBobcatV128Config`, Phase-1 Verilator simulator, unmodified (sha256 `c723681c…`) |
| log files | `console.log`, `harness.log`, `run.json`, `bundle_manifest.json` (copies of the raw run) |

OpenSBI handed off to Linux and the kernel brought up its early console. Immediately after `printk: bootconsole [sbi0] enabled`, the kernel's early fixmap page flushes began:

```
[22695000] %Error: NBDTLB.sv:691: Assertion failed in TOP...lsu.dtlb.assert__assert_1: 'assert' failed.
[22695000] %Error: NBDTLB.sv:692: Assertion failed in TOP...lsu.dtlb.assert__assert_2: 'assert' failed.
...
[p1] RTL assertion storm at cycle 11366892; assertions off, dumping
[p1] RESULT verdict=RTL_ASSERT_STORM exit_code=-1 cycles=11981377 wall_s=3942.35 khz=3.039 rtl_errors=200
```

The 200 failures are exactly 100 `assert__assert_1` plus 100 `assert__assert_2`. Port 0's `assert__assert` never fired. After 200 errors the Phase-1 harness turns assertions off and ends the run (`p1_main.cc`, `ec >= 200`).

## Cause

- **The check.** `generators/boom/src/main/scala/lsu/tlb.scala:337-345` (generated `NBDTLB.sv:583-586`, `:689-693`, sha256 `92fed0ff…`) runs on every `sfence` and every port `w`:
  ```scala
  assert(!io.sfence.bits.rs1 || (io.sfence.bits.addr >> pgIdxBits) === vpn(w))
  ```
- **The ports.** In `lsu/lsu.scala:1129-1158`, Ocelot's NBDTLB has `memWidth + 2` request ports:
  - port 0 is the LSU pipe, which carries the replicated `exe_req`, including the `sfence` address (`lsu.scala:768-773`);
  - port 1 is the decoupled store queue (`dsq_tlb_e`);
  - port 2 is the decoupled load queue (`dlq_tlb_e`).
- **The failure.** The last two ports never carry the `sfence` address. So every `sfence.vma rs1, rs2` with `rs1 != x0` fails `assert_1` and `assert_2`.
- **Functional effect.** The invalidation loop also invalidates the VPNs held by the queue ports (`e.invalidateVPN(vpn(w))` for each `w`). That is over-invalidation, which is safe. The defect is the assertion, not the TLB contents. Bare-metal Phase-1 tests never execute an address `sfence.vma`, so they never hit it.

## Workaround in the guest kernel

`CONFIG_RISCV_ERRATA_OCELOT_SFENCE_ADDR=y`, from patch 0002:

- `local_flush_tlb_page{,_asid}()` issue the full `sfence.vma` (`rs1 = x0`) instead. This is an architectural superset, the same approach as Linux's `ERRATA_SIFIVE_CIP_1200`.
- This uniprocessor kernel has no other address `sfence.vma`. In the patched `vmlinux`, all 50 `sfence.vma` instructions have no operands.
- At boot the kernel prints `cacheflex: errata ocelot_sfence_addr: ...`, and the bundle manifest lists `kernel.errata`.
- In the G5L-RTL receipts, LNX-T01 checks that the two lists match. Every run cell requires `rtl_errors=0`.

## Next action for the RTL owner

Fix the assertion in Ocelot's BOOM fork, either by checking only the pipe ports (`w < memWidth`) or by driving the `sfence` VPN onto the queue ports. Then drop `CONFIG_RISCV_ERRATA_OCELOT_SFENCE_ADDR` and rerun G5L-RTL.
