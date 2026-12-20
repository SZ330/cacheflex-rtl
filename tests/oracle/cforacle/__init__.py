"""Independent CacheFlex verification oracles (VERIFICATION_SPEC.md sections 1, 2, 3 and 6).

Modules:
  registry    frozen constants read directly from contracts/interface_registry.json
  isa         independent encoder/decoder for the seven CacheFlex instructions and CSR ops
  archmodel   SIM-003 sequential architectural instruction reference model (the oracle)
  flatmodel   minimal flat-memory second implementation used as a differential partner
  numerics    FP32/FP64 numerical oracle for FP16 GEMM / attention (SW-009)
  scoreboard  SIM-006 cross-domain dual-LSQ memory-order scoreboard (O-01..O-12)
  lsqtlm      out-of-order dual-LSQ transaction-level model that feeds the scoreboard
  fuzz        V-025 seeded randomized differential fuzzer (cf_fuzz)
  receipts    RESULT_SCHEMA receipt / aggregate validator (IC-T10)

Everything is stdlib-only Python >= 3.8 and never imports contracts/cfcontracts (independence);
the tests cross-check against cfcontracts where both implement the same rule.
"""
