"""Independent CacheFlex verification oracles (VERIFICATION_SPEC.md sections 1, 2, 3 and 6).

Modules:
  registry    frozen constants read directly from contracts/interface_registry.json
  isa         independent encoder/decoder for the seven CacheFlex instructions and CSR ops
  archmodel   SIM-003 sequential architectural instruction reference model (the oracle)
  flatmodel   minimal flat-memory second implementation used as a differential partner
  numerics    FP32/FP64 numerical oracle for FP16 GEMM / attention (SW-009)
  scoreboard  SIM-006 cross-domain dual-LSQ memory-order scoreboard (O-01..O-12)
  ordering    O-09 / O-10 (ISA-10) evidence rules shared by the SIM-006 suite and the receipt validator
  lsqtlm      out-of-order dual-LSQ transaction-level model that feeds the scoreboard
  fuzz        V-025 seeded randomized differential fuzzer (cf_fuzz)
  cd012       CD-012 workload scope rules of rtl_sim GEMM / attention receipts, canonical G3 rows
  receipts    RESULT_SCHEMA receipt / aggregate validator (IC-T10)

Everything is stdlib-only Python >= 3.8 and never imports contracts/cfcontracts (independence);
the tests cross-check against cfcontracts where both implement the same rule.
"""
