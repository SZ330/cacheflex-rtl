# `/dev/cacheflex` ioctl error precedence (`ABI-LNX-04`): Spike check (diagnostic, not a qualification)

`ISA_ABI_SPEC.md` §5 fixed the order of the ioctl checks on 2026-12-25, after the G5L-RTL runs. The driver those runs loaded copied the whole request first, then checked the version, then the owner of the fd. The current driver checks in the order of the spec. Both drivers were booted on Spike with the same kernel `Image` (`d2fe17caca73`, the qualified one) and the same new guest test.

**No RTL simulation has run the new driver.** The published `LNX-T16` receipts cover the old one.

| check in `cf_uapi_test` | what it passes | expected | old driver | new driver |
|---|---|---|---|---|
| `order_inherited_fd_first` | forked child on the inherited fd: good, NULL, unmapped and major-2 requests, and an unknown command | `EPERM` | FAIL | PASS |
| `order_unreadable_version_efault` | all seven commands on NULL and on an unmapped page, no hardware | `EFAULT` | PASS | PASS |
| `order_bad_version_before_payload` | major 2 in the last word before an unmapped page | `EPROTO` | FAIL | PASS |
| `order_no_hw_before_payload` | version 1.0 in the last word before an unmapped page, no hardware | `EOPNOTSUPP`; `QUERY_CAPS` `EFAULT` | FAIL | PASS |
| `query_caps_copy_out_efault` | `QUERY_CAPS` on a read-only page | `EFAULT` | PASS | PASS |
| `order_payload_last` (`DIAG_SWMODEL`) | the same edge requests with a backend present | `EFAULT`, or `EPROTO` for major 2 | FAIL | PASS |
| `unprivileged_owner_alloc_release` (`DIAG_SWMODEL`) | uid 1000 allocates and releases on its own fd | 0 | PASS | PASS |

- The old driver also fails `counters`, because its error counts differ.
- No command needs a privilege, so step 4 of the rule rejects nobody.
- `tests/linux/cf_core_unit.c` checks the same order on the host, including that nothing is read before the owner check and that the version word is read only once.
- The 80 checks that existed before give the same results as in `../spike_precheck/console_spike_no_v.log`. The two that fail there, `kernel_hw_vlenb` and `query_caps`, need a hart with V. That is why `RESULT T16` reads FAIL in both logs.

| file | content |
|---|---|
| `console_new_driver.log`, `inputs_new_driver.json`, `bundle_manifest_new_driver.json` | bundle `0b4720582d07`: current driver and tests |
| `console_old_driver.log`, `inputs_old_driver.json` | the driver of the qualified bundle (`19713283438c`) with the new tests |

Repeat with `experiments/phase3_linux/scripts/spike_boot.py`.
