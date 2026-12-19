"""Gate G4: isolated 191-cell Arm SVE / gem5 reference reproduction harness.

REFERENCE_REPRODUCTION only (environment arm_reference_gem5, runtime_mode arm_reference;
BENCHMARK_PERF_SPEC.md section 4, VERIFICATION_SPEC.md sections 1/4/6, SPEC.md SYS-06/08/15).
3rdparty/cacheflex-ae is read-only: every byte the harness consumes from it is read from the
pinned commit's git objects, and any build/run happens in an out-of-tree staged copy on /data2.

Modules (stdlib only):
  paths       repository paths, git helpers, contracts/ import
  grid        the immutable 191-cell manifest: derivation from the pinned best.json files + checks
  evidence    per-cell gem5 evidence parsers (config.ini, stats.txt, CHECKSUM_LOGICAL*, spmReads)
  comparator  fail-closed parser for the unmodified 5% comparator (scripts/compare_results.py)
  preflight   host prerequisite probes with full probe logs
  receipts    RESULT_SCHEMA receipt builders + the strict arm_reference_gem5 validator
  runner      arm-reference-rerun orchestration (BLOCKED / PASS / FAIL)
  cli         command-line entry point (armref_cli.py)
"""

ENVIRONMENT = "arm_reference_gem5"
RUNTIME_MODE = "arm_reference"
CLASSIFICATION = "REFERENCE_REPRODUCTION"
BACKEND_ID = "arm_sve_reference"
ARCHITECTURE = "aarch64"
