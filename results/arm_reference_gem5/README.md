# Gate G4 evidence — Arm SVE / gem5 reference reproduction (`arm_reference_gem5`)

`REFERENCE_REPRODUCTION` only. These results are never RVV/U50 measurements and must never be compared with
them as if they were (SPEC.md SYS-15). Produced by `experiments/arm_reference_gem5/run_reference.sh --publish`;
each subdirectory is one immutable run.

| Run | Status | Notes |
|---|---|---|
| [`20261219T074606Z-armref-56c523c4`](20261219T074606Z-armref-56c523c4/SUMMARY.md) | **BLOCKED** | AArch64 GCC 15.2, QEMU 7.2.0, Python 3.11 dev headers and the pinned Python requirements are absent on this host. Network access for bootstrapping was verified (PyPI, developer.arm.com and github.com reachable). No gem5 cell was built or simulated, nothing was re-plotted, and no PASS is claimed. |

## Run directory layout

| Path | Content |
|---|---|
| `manifest.json` | G4 gate receipt (RESULT_SCHEMA; `test_id G4`, `cell_id ARMREF-G4-191`) |
| `cells/<suite>/<cell_id>.json` | the 191 per-cell receipts (`test_id IT-115`) |
| `arm_reference_191.json` | copy of the frozen 191-cell manifest the receipts are bound to (by sha256) |
| `preflight.json`, `probe_logs/` | every host probe with its exact commands, exit codes and output |
| `logs/`, `evidence/`, `checksum_receipts.json` | (executed runs only) step logs, per-cell `config.ini` / `stats.txt` / gem5 log, CHECKSUM_LOGICAL* audit |
| `summary.json`, `SUMMARY.md` | human-readable summary (kept separate from the raw receipts, SYS-09) |
| `SHA256SUMS` | digest of every file in the run directory |

## Validate

```bash
python3 experiments/arm_reference_gem5/armref_cli.py validate results/arm_reference_gem5/<run_id>
python3 contracts/validate_receipt.py --expected-environment arm_reference_gem5 results/arm_reference_gem5/<run_id>/manifest.json
```
