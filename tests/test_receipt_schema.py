"""RESULT_SCHEMA fail-closed tests (VERIFICATION_SPEC.md section 6).

Every receipt is judged by both the registry-driven validator (cfcontracts.receipt) and the
generated JSON Schema (evaluated with cfcontracts.minischema, plus jsonschema when installed);
both must agree, except for the validator-only checks (artifact files on disk, expected
environment)."""

import copy
import hashlib
import json
import subprocess
import sys

import pytest

from conftest import CONTRACTS, GENERATED, REPO_ROOT
from cfcontracts import minischema
from cfcontracts.receipt import validate_receipt
from cfcontracts.registry import source_lock_pins

try:  # optional cross-check; not installed on the project server
    import jsonschema  # type: ignore
except ImportError:  # pragma: no cover
    jsonschema = None

SHA40 = "0123456789abcdef0123456789abcdef01234567"
SHA64 = "ab" * 32
AE_PIN = source_lock_pins()["3rdparty/cacheflex-ae"]  # VERIFICATION_SPEC section 6: pinned cacheflex-ae SHA


SLR_COUNTS = {"LUT": 120000, "FF": 150000, "DSP": 64, "BRAM": 96.5, "URAM": 16}


def gemm(m, n, k):
    """BLIS C[M,N] = A[M,K] x B[K,N] (BENCHMARK_PERF_SPEC section 2); SW-009 K = reduction length."""
    return {"op": "gemm", "dims": {"M": m, "N": n, "K": k}}


def _art(kind, path=None):
    return {"path": path or ("logs/%s.txt" % kind), "sha256": SHA64, "kind": kind, "description": kind}


def make(env="rtl_sim", variant="CF-ON", profile="U50CacheFlexVLEN512", mode=None, status="PASS"):
    vlen = {"U50CacheFlexVLEN512": 512, "U50CacheBaselineVLEN512": 512, "U50CacheFlexVLEN128": 128,
            "OcelotReference128": 128, "U50CacheFlexVLEN2048": 2048, "none": 0, "arm_reference": 0}[profile]
    r = {
        "schema_version": "1.0.0", "run_id": "20261218-000001", "test_id": "IT-001", "cell_id": "cell-1",
        "timestamp_utc": "2026-12-18T00:00:00Z", "environment": env, "runtime_mode": mode or "bare_metal",
        "status": status, "classification": "FUNCTIONAL_SUBSET", "architecture": "riscv64",
        "backend_id": "riscv_rvv_cacheflex" if variant.startswith("CF") else "riscv_rvv_baseline",
        "build_profile": profile, "variant": variant,
        "source_revisions": {"parent": SHA40, "chipyard": SHA40, "ocelot": SHA40, "patch_hash": SHA64},
        "spec_revisions": {"interface_registry_version": "1.0.0", "interface_registry_sha256": SHA64,
                           "specs_sha256": SHA64},
        "tools": {"compiler": "gcc 13.2.0", "simulator": "verilator 5.026", "vivado_xrt": "n/a", "host_os": "linux"},
        "vector": {"VLEN_bits": vlen, "vlenb": vlen // 8, "SEW": 16, "LMUL": 1, "vl": 32, "fp16": True,
                   "isa_flags": "rv64imafdv", "physical_lanes": 4, "bus_width_bits": 512},
        "config": {"l2_ways": 8, "spm_ways": 2, "clock_hz": 50000000, "memory_map": "v1", "tiling": "64x64"},
        "workload": {"shape": gemm(64, 64, 64), "layout": "row", "precision": "fp16", "seed": 1,
                     "input_sha256": SHA64, "output_sha256": SHA64, "binary_sha256": SHA64},
        "execution": {"argv": ["sim"], "cwd": "/w", "timeout_s": 60, "exit_code": 0,
                      "start_utc": "2026-12-18T00:00:00Z", "end_utc": "2026-12-18T00:01:00Z"},
        "correctness": {"oracle": "numpy", "tolerances": "fp32_widening_or_small_k", "atol": 1e-3, "rtol": 2e-3,
                        "norm_error": 1e-4, "nan_inf_count": 0, "failing_elements": 0, "checksums": {},
                        "verdict": "PASS"},
        "measurements": {"cycles": 1000, "duration_s": 1.0, "clock_hz": 50000000, "gflops": 0.1,
                         "bandwidth_gbps": 1.0, "repetition_index": 0, "roi": "kernel",
                         "counters": {"spm_reads": 10, "spm_writes": 5, "spm_bridge_ops": 2, "spm_lsq_ops": 15}},
        "artifacts": [_art("assertion_log"), _art("coverage_log")],
        "blockers": [],
    }
    if variant.startswith("BL") or variant == "CF-OFF":  # zero-SPM modes (BENCHMARK_PERF_SPEC section 1)
        r["config"]["spm_ways"] = 0
        r["measurements"]["counters"].update(spm_reads=0, spm_writes=0, spm_bridge_ops=0, spm_lsq_ops=0)
    elif variant.startswith("CF-SPM"):
        r["config"]["spm_ways"] = int(variant[len("CF-SPM"):])
    if vlen in (128, 256):
        r["classification"] = "DIAGNOSTIC_BRINGUP"
    if mode == "linux_guest":
        r["config"]["linux"] = {k: SHA64 for k in ("opensbi_sha256", "image_sha256", "dtb_sha256",
                                                   "initramfs_sha256", "elf_sha256")}
        r["config"]["linux"]["boot_mode"] = "linux_cf_enabled"
        r["artifacts"].append(_art("boot_log"))
        if variant.startswith("CF") and variant != "CF-OFF":
            r["artifacts"] += [_art("driver_log"), _art("uapi_receipt"), _art("preemption_receipt")]
    if env == "u50_board":
        r["config"]["board"] = {"sku": "A-U50-P00G-PQ-G", "serial": "50121119XXXX", "pcie_bdf": "0000:3b:00.1",
                                "shell_version": "xilinx_u50_gen3x16_xdma_5_202210_1", "xrt_version": "2.16",
                                "bitstream_sha256": SHA64, "guest_image_sha256": SHA64}
        r["measurements"].update(clock_hz_measured=50000000, host_transfer_s=0.01, hbm_telemetry={"pc0": 1},
                                 power_w=20.0, thermal_status="OK")
        r["artifacts"] = [a for a in r["artifacts"] if a["kind"] not in ("assertion_log", "coverage_log")] or \
            [_art("run_log")]
    if env in ("fpga_synthesis", "fpga_placed_routed"):
        r["runtime_mode"] = "none"
        r["correctness"]["verdict"] = "NOT_APPLICABLE"
        r["config"]["fpga"] = {"part": "xcu50-fsvh2104-2-e", "shell": "xilinx_u50_gen3x16_xdma_5_202210_1",
                               "xdc_sha256": SHA64, "netlist_sha256": SHA64}
        r["measurements"]["fpga"] = {"per_slr": {slr: dict(SLR_COUNTS) for slr in ("SLR0", "SLR1")},
                                     "cdc_clean": True}
        r["artifacts"] = [_art("synthesis_report")]
        if env == "fpga_placed_routed":
            r["measurements"]["fpga"].update(wns_ns=0.012, tns_ns=0.0)
            r["artifacts"] = [_art("timing_report")]
    if env == "arm_reference_gem5":
        r.update(runtime_mode="arm_reference", classification="REFERENCE_REPRODUCTION", architecture="aarch64",
                 backend_id="arm_sve_reference", build_profile="arm_reference", variant="ARM-REF")
        r["vector"].update(VLEN_bits=512, vlenb=64)
        r["source_revisions"]["cacheflex_ae"] = AE_PIN
        r["artifacts"] = [_art(k) for k in ("config_ini", "stats_txt", "checksum_logical", "comparator_log")]
    if env == "build_only":
        r["runtime_mode"] = "none"
        r["correctness"]["verdict"] = "NOT_APPLICABLE"
        r["artifacts"] = [_art("build_log")]
    if status in ("BLOCKED", "UNSUPPORTED"):
        r["blockers"] = [{"reason": "RTL not implemented", "prerequisite": "CPU-06", "evidence": "readiness_matrix",
                          "next_action": "Phase 1"}]
        r["artifacts"] = []
    return r


VALID = {
    "rtl_cf_bare": lambda: make(),
    "rtl_bl_bare": lambda: make(variant="BL", profile="U50CacheBaselineVLEN512"),
    "rtl_cf_off": lambda: make(variant="CF-OFF", profile="U50CacheFlexVLEN512"),
    "rtl_cf_v128_diag": lambda: make(profile="U50CacheFlexVLEN128"),
    "rtl_cf_v2048": lambda: make(profile="U50CacheFlexVLEN2048"),
    "rtl_linux_cf": lambda: make(mode="linux_guest"),
    "rtl_linux_bl": lambda: make(variant="BL", profile="U50CacheBaselineVLEN512", mode="linux_guest"),
    "u50_cf": lambda: make(env="u50_board"),
    "u50_linux_cf": lambda: make(env="u50_board", mode="linux_guest"),
    "fpga_synth": lambda: make(env="fpga_synthesis"),
    "fpga_routed": lambda: make(env="fpga_placed_routed"),
    "arm_reference": lambda: make(env="arm_reference_gem5"),
    "build_only": lambda: make(env="build_only"),
    "blocked_rtl": lambda: make(status="BLOCKED"),
    "unsupported_u50": lambda: make(env="u50_board", status="UNSUPPORTED"),
    "not_run": lambda: dict(make(status="NOT_RUN"), artifacts=[]),
    "fail_numeric_status_fail": lambda: dict(make(status="FAIL"), correctness=dict(make()["correctness"], verdict="FAIL")),
    "rtl_cf_large_k": lambda: dict(make(), workload=dict(make()["workload"], shape=gemm(64, 64, 256)),
                                   correctness=dict(make()["correctness"], tolerances="fp16_accum_large_k",
                                                    k=256, atol=0.02, rtol=0.01, norm_error=0.005)),
    "rtl_cf_small_k_reported": lambda: dict(make(), correctness=dict(make()["correctness"], k=64)),
    "rtl_cf_fp32_widening_large_k": lambda: dict(make(), workload=dict(make()["workload"], shape=gemm(128, 11008, 4096)),
                                                 correctness=dict(make()["correctness"], k=4096)),
    "rtl_attention_large_k": lambda: dict(
        make(), workload=dict(make()["workload"], shape={"op": "attention", "dims": {"tokens": 256, "head_dim": 64}}),
        correctness=dict(make()["correctness"], tolerances="fp16_accum_large_k", k=256, atol=0.02, rtol=0.01,
                         norm_error=0.005)),
    "rtl_elementwise": lambda: dict(make(), workload=dict(make()["workload"],
                                                          shape={"op": "elementwise", "dims": {"n": 4096}})),
    "rtl_cf_spm1": lambda: make(variant="CF-SPM1"),
    "rtl_cf_spm4": lambda: make(variant="CF-SPM4"),
    "rtl_cf_on_max_ways": lambda: _mut(lambda: make(), ("config.spm_ways", 7))(),
    "rtl_bl_full": lambda: make(variant="BL-FULL", profile="U50CacheBaselineVLEN512"),
    "rtl_bl_reduced": lambda: _mut(lambda: make(variant="BL-REDUCED", profile="U50CacheBaselineVLEN512"),
                                   ("config.l2_ways", 6))(),
    "u50_cf_off": lambda: make(env="u50_board", variant="CF-OFF"),
    "fpga_synth_bl": lambda: make(env="fpga_synthesis", variant="BL", profile="U50CacheBaselineVLEN512"),
    "rtl_exact_bitwise": lambda: dict(make(), correctness=dict(make()["correctness"], tolerances="exact_bitwise",
                                                               atol=0, rtol=0, norm_error=0.0)),
    "rtl_null_io_hashes": lambda: dict(make(), workload=dict(make()["workload"], input_sha256=None,
                                                             output_sha256=None)),
}


def _set(r, path, value):
    cur = r
    parts = path.split(".")
    for p in parts[:-1]:
        cur = cur[p]
    if value is _DEL:
        del cur[parts[-1]]
    else:
        cur[parts[-1]] = value


_DEL = object()


def _mut(base, *edits):
    def f():
        r = base()
        for path, value in edits:
            _set(r, path, value)
        return r
    return f


INVALID = {
    "missing_artifacts": _mut(VALID["rtl_cf_bare"], ("artifacts", [])),
    "missing_top_level_key": _mut(VALID["rtl_cf_bare"], ("measurements", _DEL)),
    "missing_assertion_log": _mut(VALID["rtl_cf_bare"], ("artifacts", [_art("coverage_log")])),
    "missing_lsq_counter": _mut(VALID["rtl_cf_bare"], ("measurements.counters.spm_lsq_ops", _DEL)),
    "missing_binary_sha": _mut(VALID["rtl_cf_bare"], ("workload.binary_sha256", "")),
    "arm_env_wrong_mode": _mut(VALID["arm_reference"], ("runtime_mode", "bare_metal")),
    "arm_backend_outside_arm_env": _mut(VALID["rtl_cf_bare"], ("backend_id", "arm_sve_reference")),
    "reference_class_outside_arm": _mut(VALID["rtl_cf_bare"], ("classification", "REFERENCE_REPRODUCTION")),
    "fpga_env_with_runtime": _mut(VALID["fpga_synth"], ("runtime_mode", "bare_metal")),
    "vlenb_mismatch": _mut(VALID["rtl_cf_bare"], ("vector.vlenb", 32)),
    "vlen_profile_mismatch": _mut(VALID["rtl_cf_bare"], ("vector.VLEN_bits", 1024), ("vector.vlenb", 128)),
    "vlen_zero_rtl": _mut(VALID["rtl_cf_bare"], ("build_profile", "none"), ("vector.VLEN_bits", 0),
                          ("vector.vlenb", 0)),
    "numeric_fail_marked_pass": _mut(VALID["rtl_cf_bare"], ("correctness.verdict", "FAIL")),
    "not_applicable_on_rtl": _mut(VALID["rtl_cf_bare"], ("correctness.verdict", "NOT_APPLICABLE")),
    "negative_wns": _mut(VALID["fpga_routed"], ("measurements.fpga.wns_ns", -0.05)),
    "negative_tns": _mut(VALID["fpga_routed"], ("measurements.fpga.tns_ns", -1.0)),
    "cdc_not_clean": _mut(VALID["fpga_routed"], ("measurements.fpga.cdc_clean", False)),
    "routed_missing_timing_report": _mut(VALID["fpga_routed"], ("artifacts", [_art("synthesis_report")])),
    "cf_zero_counters": _mut(VALID["rtl_cf_bare"], ("measurements.counters.spm_reads", 0),
                             ("measurements.counters.spm_writes", 0), ("measurements.counters.spm_bridge_ops", 0)),
    "bl_nonzero_counters": _mut(VALID["rtl_bl_bare"], ("measurements.counters.spm_writes", 1)),
    "bool_counter": _mut(VALID["rtl_cf_bare"], ("measurements.counters.spm_reads", True)),
    "linux_missing_dtb": _mut(VALID["rtl_linux_cf"], ("config.linux.dtb_sha256", _DEL)),
    "linux_null_boot_mode": _mut(VALID["rtl_linux_cf"], ("config.linux.boot_mode", None)),
    "linux_missing_boot_log": _mut(VALID["rtl_linux_bl"], ("artifacts", [_art("assertion_log"), _art("coverage_log")])),
    "linux_cf_missing_preemption": lambda: dict(VALID["rtl_linux_cf"](), artifacts=[
        a for a in VALID["rtl_linux_cf"]()["artifacts"] if a["kind"] != "preemption_receipt"]),
    "linux_on_fpga_synth": _mut(VALID["fpga_synth"], ("runtime_mode", "linux_guest")),
    "u50_missing_serial": _mut(VALID["u50_cf"], ("config.board.serial", _DEL)),
    "u50_empty_serial": _mut(VALID["u50_cf"], ("config.board.serial", "")),
    "u50_bad_sku": _mut(VALID["u50_cf"], ("config.board.sku", "A-U55C-P00G-PQ-G")),
    "u50_missing_power": _mut(VALID["u50_cf"], ("measurements.power_w", _DEL)),
    "u50_linux_missing_opensbi": _mut(VALID["u50_linux_cf"], ("config.linux.opensbi_sha256", _DEL)),
    "arm_missing_comparator": _mut(VALID["arm_reference"], ("artifacts", [_art("config_ini"), _art("stats_txt"),
                                                                          _art("checksum_logical")])),
    "arm_missing_ae_revision": _mut(VALID["arm_reference"], ("source_revisions.cacheflex_ae", _DEL)),
    "pass_with_blockers": _mut(VALID["rtl_cf_bare"], ("blockers", make(status="BLOCKED")["blockers"])),
    "blocked_without_blockers": _mut(VALID["blocked_rtl"], ("blockers", [])),
    "blocker_empty_reason": _mut(VALID["blocked_rtl"], ("blockers", [dict(make(status="BLOCKED")["blockers"][0],
                                                                          reason="")])),
    "bad_status_enum": _mut(VALID["rtl_cf_bare"], ("status", "SUCCESS")),
    "bad_environment_enum": _mut(VALID["rtl_cf_bare"], ("environment", "cloud")),
    "bad_schema_version": _mut(VALID["rtl_cf_bare"], ("schema_version", "0.9.0")),
    "registry_version_mismatch": _mut(VALID["rtl_cf_bare"], ("spec_revisions.interface_registry_version", "0.9.0")),
    "registry_version_never_issued": _mut(VALID["rtl_cf_bare"], ("spec_revisions.interface_registry_version", "1.0.1")),
    "registry_version_from_the_future": _mut(VALID["rtl_cf_bare"], ("spec_revisions.interface_registry_version", "1.1.0")),
    "registry_version_missing": _mut(VALID["rtl_cf_bare"], ("spec_revisions.interface_registry_version", None)),
    "short_parent_sha": _mut(VALID["rtl_cf_bare"], ("source_revisions.parent", "abc123")),
    "missing_patch_hash_key": _mut(VALID["rtl_cf_bare"], ("source_revisions.patch_hash", _DEL)),
    "v128_not_diagnostic": _mut(VALID["rtl_cf_v128_diag"], ("classification", "FUNCTIONAL_SUBSET")),
    "local_timestamp": _mut(VALID["rtl_cf_bare"], ("timestamp_utc", "2026-12-18 00:00:00")),
    "artifact_bad_sha": _mut(VALID["rtl_cf_bare"], ("artifacts", [dict(_art("assertion_log"), sha256="XYZ"),
                                                                 _art("coverage_log")])),
    "unknown_build_profile": _mut(VALID["rtl_cf_bare"], ("build_profile", "MyProfile")),
    "empty_variant": _mut(VALID["rtl_cf_bare"], ("variant", "")),
    "receipt_not_object": lambda: ["not", "an", "object"],
    # hash evidence must be well-formed, not merely present (VERIFICATION_SPEC.md section 6)
    "binary_sha_not_hex": _mut(VALID["rtl_cf_bare"], ("workload.binary_sha256", "x")),
    "binary_sha_uppercase": _mut(VALID["rtl_cf_bare"], ("workload.binary_sha256", SHA64.upper())),
    "input_sha_not_hex": _mut(VALID["rtl_cf_bare"], ("workload.input_sha256", "x")),
    "linux_dtb_sha_short": _mut(VALID["rtl_linux_cf"], ("config.linux.dtb_sha256", "ab" * 16)),
    "u50_bitstream_sha_not_hex": _mut(VALID["u50_cf"], ("config.board.bitstream_sha256", "bitstream.xclbin")),
    "fpga_netlist_sha_not_hex": _mut(VALID["fpga_synth"], ("config.fpga.netlist_sha256", "x")),
    "arm_ae_sha_short": _mut(VALID["arm_reference"], ("source_revisions.cacheflex_ae", "abc123")),
    # CHG-7 review: well-formed but unpinned cacheflex-ae, CF-OFF with SPM activity, U50 without binary hash
    "arm_ae_not_pinned": _mut(VALID["arm_reference"], ("source_revisions.cacheflex_ae", SHA40)),
    "cf_off_spm_activity": _mut(VALID["rtl_cf_off"], ("measurements.counters.spm_reads", 10),
                                ("measurements.counters.spm_writes", 5), ("measurements.counters.spm_bridge_ops", 2)),
    "cf_off_one_bridge_op": _mut(VALID["rtl_cf_off"], ("measurements.counters.spm_bridge_ops", 1)),
    "u50_cf_off_spm_activity": _mut(VALID["u50_cf"], ("variant", "CF-OFF")),
    "u50_null_binary_sha": _mut(VALID["u50_cf"], ("workload.binary_sha256", None)),
    "u50_linux_null_binary_sha": _mut(VALID["u50_linux_cf"], ("workload.binary_sha256", None)),
    "patch_hash_not_hex": _mut(VALID["rtl_cf_bare"], ("source_revisions.patch_hash", "dirty")),
    "missing_specs_sha": _mut(VALID["rtl_cf_bare"], ("spec_revisions.specs_sha256", None)),
    # per-SLR LUT/FF/DSP/BRAM/URAM for every U50 dynamic SLR
    "fpga_lut_only": _mut(VALID["fpga_synth"], ("measurements.fpga.per_slr", {"SLR0": {"LUT": 1}})),
    "fpga_missing_slr1": _mut(VALID["fpga_routed"], ("measurements.fpga.per_slr.SLR1", _DEL)),
    "fpga_missing_uram": _mut(VALID["fpga_routed"], ("measurements.fpga.per_slr.SLR0.URAM", _DEL)),
    "fpga_negative_dsp": _mut(VALID["fpga_synth"], ("measurements.fpga.per_slr.SLR1.DSP", -1)),
    "fpga_string_ff": _mut(VALID["fpga_synth"], ("measurements.fpga.per_slr.SLR0.FF", "150K")),
    "fpga_per_slr_list": _mut(VALID["fpga_synth"], ("measurements.fpga.per_slr", [{"LUT": 1}])),
    # SW-009 numeric gate: the named policy bounds the receipt's own numbers
    "norm_error_over_limit": _mut(VALID["rtl_cf_bare"], ("correctness.norm_error", 1.0)),
    "norm_error_just_over": _mut(VALID["rtl_cf_bare"], ("correctness.norm_error", 0.0021)),
    "norm_error_negative": _mut(VALID["rtl_cf_bare"], ("correctness.norm_error", -1e-6)),
    "norm_error_missing": _mut(VALID["rtl_cf_bare"], ("correctness.norm_error", None)),
    "rtol_looser_than_policy": _mut(VALID["rtl_cf_bare"], ("correctness.rtol", 0.05)),
    "atol_looser_than_policy": _mut(VALID["u50_cf"], ("correctness.atol", 0.5)),
    "unknown_tolerance_policy": _mut(VALID["rtl_cf_bare"], ("correctness.tolerances", "loose")),
    "nan_inf_nonzero": _mut(VALID["rtl_cf_bare"], ("correctness.nan_inf_count", 1)),
    "failing_elements_nonzero": _mut(VALID["rtl_cf_bare"], ("correctness.failing_elements", 3)),
    "failing_elements_missing": _mut(VALID["rtl_cf_bare"], ("correctness.failing_elements", _DEL)),
    "large_k_without_k": _mut(VALID["rtl_cf_large_k"], ("correctness.k", _DEL)),
    "large_k_with_small_k": _mut(VALID["rtl_cf_large_k"], ("correctness.k", 64)),
    "large_k_norm_over_limit": _mut(VALID["rtl_cf_large_k"], ("correctness.norm_error", 0.011)),
    "exact_bitwise_nonzero_norm": _mut(VALID["rtl_exact_bitwise"], ("correctness.norm_error", 1e-9)),
    # CHG-8 review: K comes from workload.shape (SW-009), and zero-SPM variants have 0 SPM ways
    "large_k_policy_on_64_cube": _mut(VALID["rtl_cf_large_k"], ("workload.shape", gemm(64, 64, 64))),
    "large_k_policy_on_k64_attention": _mut(VALID["rtl_attention_large_k"], ("workload.shape.dims.tokens", 64)),
    "large_k_policy_legacy_shape_list": _mut(VALID["rtl_cf_large_k"], ("workload.shape", [64, 64, 256])),
    "large_k_policy_m_n_large_k_small": _mut(VALID["rtl_cf_large_k"], ("workload.shape", gemm(256, 256, 64))),
    "shape_legacy_list": _mut(VALID["rtl_cf_bare"], ("workload.shape", [64, 64, 64])),
    "shape_missing": _mut(VALID["rtl_cf_bare"], ("workload.shape", None)),
    "shape_unknown_op": _mut(VALID["rtl_cf_bare"], ("workload.shape.op", "conv")),
    "shape_gemm_missing_k": _mut(VALID["rtl_cf_bare"], ("workload.shape.dims.K", _DEL)),
    "shape_zero_dim": _mut(VALID["rtl_cf_bare"], ("workload.shape.dims.M", 0)),
    "shape_fractional_dim": _mut(VALID["rtl_cf_bare"], ("workload.shape.dims.K", 64.5)),
    "shape_string_dim": _mut(VALID["rtl_elementwise"], ("workload.shape.dims.n", "4096")),
    "u50_shape_missing": _mut(VALID["u50_cf"], ("workload.shape", _DEL)),
    "cf_off_with_spm_ways": _mut(VALID["rtl_cf_off"], ("config.spm_ways", 2)),
    "cf_off_null_spm_ways": _mut(VALID["rtl_cf_off"], ("config.spm_ways", None)),
    "u50_cf_off_with_spm_ways": _mut(VALID["u50_cf_off"], ("config.spm_ways", 1)),
    "bl_with_spm_ways": _mut(VALID["rtl_bl_bare"], ("config.spm_ways", 1)),
    "bl_reduced_with_spm_ways": _mut(VALID["rtl_bl_reduced"], ("config.spm_ways", 2)),
    "fpga_bl_with_spm_ways": _mut(VALID["fpga_synth_bl"], ("config.spm_ways", 2)),
    "cf_spm2_wrong_ways": _mut(lambda: make(variant="CF-SPM2"), ("config.spm_ways", 4)),
    "cf_spm4_wrong_ways": _mut(VALID["rtl_cf_spm4"], ("config.spm_ways", 2)),
    "cf_on_zero_ways": _mut(VALID["rtl_cf_bare"], ("config.spm_ways", 0)),
    "cf_on_all_ways": _mut(VALID["rtl_cf_bare"], ("config.spm_ways", 8)),
    "cf_on_string_ways": _mut(VALID["rtl_cf_bare"], ("config.spm_ways", "2")),
}


def _schema_errors(schema, r):
    errs = minischema.errors(schema, r)
    if jsonschema is not None:
        js_ok = jsonschema.Draft202012Validator(schema).is_valid(r)
        assert js_ok == (not errs), "minischema and jsonschema disagree"
    return errs


def test_schema_keywords_supported(receipt_schema):
    minischema.check_schema_keywords(receipt_schema)
    manifest = json.loads((GENERATED / "image_manifest.schema.json").read_text(encoding="utf-8"))
    minischema.check_schema_keywords(manifest)
    assert receipt_schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_minischema_fails_closed_on_unknown_keyword():
    with pytest.raises(minischema.SchemaError):
        minischema.errors({"type": "object", "patternProperties": {}}, {})
    with pytest.raises(minischema.SchemaError):  # boolean schemas are unsupported
        minischema.errors({"type": "object", "additionalProperties": False}, {})
    assert minischema.errors({"additionalProperties": {"type": "integer"}, "properties": {"a": {}}},
                             {"a": "x", "b": 1}) == []
    assert minischema.errors({"additionalProperties": {"type": "integer"}}, {"b": "1"})
    assert not minischema.json_equal(True, 1) and minischema.json_equal(1, 1.0)


@pytest.mark.parametrize("name", sorted(VALID))
def test_valid_receipts_accepted(name, reg, receipt_schema):
    r = VALID[name]()
    assert validate_receipt(r, reg) == []
    assert _schema_errors(receipt_schema, r) == []


# DEC-215: both fields live under config, are optional, and may be null
OOC_XDC = {"path": "soc_timing.xdc", "sha256": SHA64, "clock": "ap_clk", "period_ns": 20.0}
DEC215 = [("ooc_clock_xdc", v) for v in (_DEL, None, OOC_XDC)] + \
         [("platform_blocker", v) for v in (_DEL, None, "Vitis has no scripts/xsd/k2f.xsl")]


@pytest.mark.parametrize("env", ["fpga_synthesis", "fpga_placed_routed"])
@pytest.mark.parametrize("field,value", DEC215, ids=lambda v: v if isinstance(v, str) else type(v).__name__)
def test_dec215_config_fields_accepted(env, field, value, reg, receipt_schema):
    """a PASS out of context may name what keeps the platform link from running"""
    r = _mut(lambda: make(env=env), ("config.ooc_clock_xdc", OOC_XDC), ("config.platform_blocker", "no platform"),
             ("config." + field, value))()
    assert r["status"] == "PASS" and (field in r["config"]) == (value is not _DEL)
    assert validate_receipt(r, reg) == [] and _schema_errors(receipt_schema, r) == []


@pytest.mark.parametrize("name", sorted(INVALID))
def test_invalid_receipts_rejected_by_validator_and_schema(name, reg, receipt_schema):
    r = INVALID[name]()
    assert validate_receipt(r, reg), "%s accepted by validator" % name
    if isinstance(r, dict):
        assert _schema_errors(receipt_schema, r), "%s accepted by JSON schema" % name


def test_value_formats_cover_every_hash_path(reg):
    """Every *_sha256 path the registry names (object keys or PASS rules) has a format rule."""
    rs = reg["result_schema"]
    vf = rs["pass_rules"]["value_formats"]
    named = {"%s.%s" % (obj, k) for obj, keys in rs["object_keys"].items() for k in keys if k.endswith("_sha256")}
    rules = list(rs["pass_rules"]["by_environment"].values()) + list(rs["pass_rules"]["by_runtime_mode"].values())
    named |= {p for rule in rules for p in rule["paths"] if p.endswith("_sha256")}
    assert named <= set(vf["sha256"]), sorted(named - set(vf["sha256"]))
    assert {"source_revisions.%s" % k for k in ("parent", "chipyard", "ocelot", "cacheflex_ae")} == set(vf["git_sha1"])
    numeric = rs["pass_rules"]["numeric"]
    assert set(numeric["environments"]) == {e for e, r in rs["pass_rules"]["by_environment"].items()
                                            if r["verdict"] == "PASS"} - {"arm_reference_gem5"}
    for env in ("fpga_synthesis", "fpga_placed_routed"):
        slr = rs["pass_rules"]["by_environment"][env]["per_slr"]
        assert slr["slrs"] == ["SLR0", "SLR1"] and slr["resources"] == ["LUT", "FF", "DSP", "BRAM", "URAM"]


def test_validator_only_numeric_checks(reg, receipt_schema):
    """correctness.k == shape reduction length, the K-scaled atol bound and finiteness are validator-only
    (the JSON Schema cannot compare two fields or take a square root)."""
    r = VALID["rtl_cf_large_k"]()
    assert validate_receipt(r, reg) == []  # atol 0.02 == 0.01 * sqrt(256 / 64)
    r["correctness"]["atol"] = 0.021
    assert any("correctness.atol" in e for e in validate_receipt(r, reg))
    # k must be the shape's K: a K=128 GEMM cannot claim k=256 to loosen atol to 0.02 (limit 0.01*sqrt(2))
    r = _mut(VALID["rtl_cf_large_k"], ("workload.shape", gemm(64, 64, 128)))()
    assert _schema_errors(receipt_schema, r) == []
    assert any("correctness.k == workload reduction length 128" in e for e in validate_receipt(r, reg))
    r["correctness"]["k"] = 128
    assert any("correctness.atol" in e for e in validate_receipt(r, reg))  # 0.02 > 0.01 * sqrt(2)
    r["correctness"]["atol"] = 0.014
    assert validate_receipt(r, reg) == []
    # a reported k must match under fixed-atol policies too
    r = _mut(VALID["rtl_cf_small_k_reported"], ("correctness.k", 256))()
    assert _schema_errors(receipt_schema, r) == []
    assert any("correctness.k" in e for e in validate_receipt(r, reg))
    for bad in (float("nan"), float("inf")):
        r = make()
        r["correctness"]["norm_error"] = bad
        assert any("correctness.norm_error" in e for e in validate_receipt(r, reg))


def test_reviewed_defects_rejected(reg, receipt_schema):
    """CHG-6 review: these three receipts used to be accepted by both the validator and the schema."""
    cases = [_mut(VALID["rtl_cf_bare"], ("workload.binary_sha256", "x"))(),
             _mut(VALID["fpga_synth"], ("measurements.fpga.per_slr", {"SLR0": {"LUT": 1}}))(),
             _mut(VALID["rtl_cf_bare"], ("correctness.norm_error", 1.0))()]
    needles = ["workload.binary_sha256", "per_slr", "correctness.norm_error"]
    for r, needle in zip(cases, needles):
        assert any(needle in e for e in validate_receipt(r, reg)), needle
        assert any(needle.split(".")[-1] in e for e in _schema_errors(receipt_schema, r)), needle


def test_chg8_reviewed_defects_rejected(reg, receipt_schema):
    """CHG-8 review: CF-OFF with spm_ways=2, and a 64x64x64 GEMM claiming k=256 / atol=0.02, were accepted."""
    cf_off = _mut(VALID["rtl_cf_off"], ("config.spm_ways", 2))()
    assert any("config.spm_ways" in e for e in validate_receipt(cf_off, reg))
    assert any("spm_ways" in e for e in _schema_errors(receipt_schema, cf_off))
    cube = _mut(VALID["rtl_cf_large_k"], ("workload.shape", gemm(64, 64, 64)))()
    assert cube["correctness"]["k"] == 256 and cube["correctness"]["atol"] == 0.02
    errs = validate_receipt(cube, reg)
    assert any("reduction length > 64" in e for e in errs) and any("correctness.k" in e for e in errs), errs
    assert _schema_errors(receipt_schema, cube)  # differs from the accepted rtl_cf_large_k only in dims.K
    # the same 64^3 GEMM passes only within the SW-009 K <= 64 limits
    small = _mut(VALID["rtl_cf_bare"], ("correctness.k", 64))()
    assert validate_receipt(small, reg) == [] and _schema_errors(receipt_schema, small) == []
    assert validate_receipt(_mut(lambda: small, ("correctness.atol", 0.0011))(), reg)


def test_spm_ways_rule_matches_benchmark_modes(reg):
    """BENCHMARK_PERF_SPEC section 1: BL-FULL/CF-OFF 0 SPM, CF-SPM1/2/4 1/2/4 ways, BL-REDUCED cache-only."""
    from cfcontracts.receipt import expected_spm_ways
    rule = reg["result_schema"]["pass_rules"]["spm_ways_rule"]
    expect = {"BL-FULL": (0, 0), "BL-REDUCED": (0, 0), "BL": (0, 0), "CF-OFF": (0, 0), "CF-SPM1": (1, 1),
              "CF-SPM2": (2, 2), "CF-SPM4": (4, 4), "CF-ON": (1, reg["spm"]["geometry"]["max_spm_ways"]),
              "ARM-REF": None}
    assert {v: expected_spm_ways(v, rule) for v in expect} == expect
    assert rule["cf_range"] == [1, reg["spm"]["geometry"]["max_spm_ways"]]


def _write_artifacts(tmp_path, r):
    for a in r["artifacts"]:
        p = tmp_path / a["path"]
        p.parent.mkdir(parents=True, exist_ok=True)
        data = ("log for %s\n" % a["kind"]).encode()
        p.write_bytes(data)
        a["sha256"] = hashlib.sha256(data).hexdigest()


def test_artifacts_hashed_on_disk(tmp_path, reg):
    r = make()
    _write_artifacts(tmp_path, r)
    assert validate_receipt(r, reg, base_dir=str(tmp_path)) == []
    (tmp_path / r["artifacts"][0]["path"]).write_bytes(b"tampered\n")
    errs = validate_receipt(r, reg, base_dir=str(tmp_path))
    assert any("hash mismatch" in e for e in errs)
    (tmp_path / r["artifacts"][1]["path"]).unlink()
    errs = validate_receipt(r, reg, base_dir=str(tmp_path))
    assert any("missing on disk" in e for e in errs)
    # the registry says what the validator does (contracts/decision_log.md R14 item 3)
    assert "a PASS is rejected when an artifact file is missing or its SHA-256 differs" in reg["result_schema"]["pass_rules"]["all"][0]


def test_wrong_environment_rejected(reg):
    r = make()
    assert validate_receipt(r, reg, expected_environment="rtl_sim") == []
    errs = validate_receipt(r, reg, expected_environment="u50_board")
    assert any("wrong environment" in e for e in errs)
    # an RTL receipt can never satisfy a U50 gate, even if relabelled
    relabelled = dict(r, environment="u50_board")
    assert validate_receipt(relabelled, reg, expected_environment="u50_board")


def test_validate_receipt_cli(tmp_path):
    good = make()
    _write_artifacts(tmp_path, good)
    (tmp_path / "good.json").write_text(json.dumps(good))
    bad = copy.deepcopy(good)
    bad["vector"]["vlenb"] = 16
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    cli = [sys.executable, str(CONTRACTS / "validate_receipt.py")]
    r = subprocess.run(cli + [str(tmp_path / "good.json")], cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode == 0 and "ACCEPTED" in r.stdout, r.stdout + r.stderr
    r = subprocess.run(cli + [str(tmp_path / "bad.json")], cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode == 1 and "REJECTED" in r.stdout and "vlenb" in r.stdout
    r = subprocess.run(cli + ["--expected-environment", "u50_board", str(tmp_path / "good.json")],
                       cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode == 1
    nan = json.dumps(good).replace('"norm_error": 0.0001', '"norm_error": NaN')
    assert "NaN" in nan
    (tmp_path / "nan.json").write_text(nan)
    r = subprocess.run(cli + [str(tmp_path / "nan.json")], cwd=str(REPO_ROOT), capture_output=True, text=True)
    assert r.returncode == 1 and "not strict JSON" in r.stdout, r.stdout + r.stderr


def _manifest():
    return {
        "magic": "CFIM", "manifest_version": 1, "isa_class": "RV64-LE", "isa_string": "rv64imafdv",
        "vlen_bits": 512, "spm_isa_version": "0x0100", "project_abi_version": "1.0.0",
        "hardware_profile_id": "U50CacheFlexVLEN512", "boot_mode": "bare_metal_cf", "entry_pc": "0x80000000",
        "segments": [{"name": ".text", "gpa": "0x80000000", "size": "0x1000", "perms": "RX", "sha256": SHA64}],
        "stack": {"base": "0x8DF00000", "size": "0x10000"}, "bss": {"base": "0x80100000", "size": "0x1000"},
        "trap_vector": "0x80000100", "mailbox": {"gpa": "0x8FF00000", "size": "0x1000"},
        "image_sha256": SHA64, "source_sha": SHA40, "build_id": "b1", "schema_version": "1.0.0",
    }


def test_image_manifest_schema(reg):
    schema = json.loads((GENERATED / "image_manifest.schema.json").read_text(encoding="utf-8"))
    m = _manifest()
    boot_modes = [b["name"] for b in reg["memory_map"]["boot_modes"]]
    if m["boot_mode"] not in boot_modes:
        m["boot_mode"] = next(b for b in boot_modes if not b.startswith("linux"))
    assert set(m) >= set(schema["required"]), sorted(set(schema["required"]) - set(m))
    assert minischema.errors(schema, m) == []
    for bad in ("rv64imafdv_zvfh", "rv64imafdcv_zfhmin", "rv64gc_zfh", "rv32imafdv"):
        assert minischema.errors(schema, dict(m, isa_string=bad)), bad
    linux = dict(m, boot_mode=next(b for b in boot_modes if b.startswith("linux")))
    assert minischema.errors(schema, linux)  # linux modes need the linux_* hashes
    linux.update({k: SHA64 for k in reg["image_manifest"]["linux_fields"]})
    assert minischema.errors(schema, linux) == []


_SPE704_IDS = (
    "U50-B01", "U50-B02", "U50-B03", "U50-B04", "U50-B05", "U50-B06",
    "U50-P07", "HOST-T01", "HOST-T02", "HOST-T05", "HOST-T10", "HOST-T11",
)


def _make_u50_none(test_id, start_utc="2026-12-30T12:00:00Z", telemetry_source=None):
    doc = make(env="u50_board", mode="none", status="PASS")
    doc["test_id"] = test_id
    doc["execution"]["start_utc"] = start_utc
    doc["correctness"].update({
        "verdict": "PASS", "oracle": "none", "tolerances": None, "atol": None,
        "rtol": None, "norm_error": None, "nan_inf_count": None,
        "failing_elements": None, "checksums": {},
    })
    for k in ("cycles", "duration_s", "gflops", "bandwidth_gbps"):
        doc["measurements"][k] = None
    doc["measurements"]["counters"] = {}
    for k in ("clock_hz_measured", "hbm_telemetry"):
        doc["measurements"].pop(k, None)
    for k in ("shape", "input_sha256", "output_sha256"):
        doc["workload"][k] = None

    need_power = test_id in ("U50-B01", "U50-B04", "U50-B06", "U50-P07", "HOST-T01", "HOST-T10", "HOST-T11")
    need_xfer = test_id in ("U50-B06", "U50-P07")
    need_bin = test_id in ("U50-B06", "U50-P07", "HOST-T02", "HOST-T05", "HOST-T10")

    if not need_power:
        doc["measurements"].pop("power_w", None)
        doc["measurements"].pop("thermal_status", None)
    if not need_xfer:
        doc["measurements"].pop("host_transfer_s", None)
    if need_bin:
        doc["workload"]["binary_sha256"] = SHA64
        doc["config"]["board"]["guest_image_sha256"] = SHA64
    else:
        doc["workload"]["binary_sha256"] = None
        doc["config"]["board"].pop("guest_image_sha256", None)

    if test_id in ("U50-B02", "U50-B05"):
        extra_kind = "board_tool_log"
    elif test_id == "U50-B03":
        extra_kind = "cattrip_attestation"
    else:
        extra_kind = "host_tool_receipt"

    doc["artifacts"] = [
        _art("board_session", "session/session.json"),
        _art(extra_kind, f"session/{test_id}/artifact.json"),
    ]
    if telemetry_source is not None:
        doc["config"]["board"]["telemetry_source"] = telemetry_source
    else:
        doc["config"]["board"].pop("telemetry_source", None)
    return doc


@pytest.mark.parametrize("test_id", _SPE704_IDS)
def test_spe704_u50_board_none_allowlist_passes(reg, test_id):
    import json

    schema = json.loads((GENERATED / "result_receipt.schema.json").read_text())
    doc = _make_u50_none(test_id)
    assert minischema.errors(schema, doc) == []
    assert validate_receipt(doc, reg) == []


@pytest.mark.parametrize("bad_id", ("U50-B07", "U50-P05", "HOST-T03", "U50-V09b"))
def test_spe704_u50_board_none_rejects_non_allowlisted_ids(reg, bad_id):
    import json

    schema = json.loads((GENERATED / "result_receipt.schema.json").read_text())
    doc = _make_u50_none("U50-B01")
    doc["test_id"] = bad_id
    assert minischema.errors(schema, doc), f"schema should reject {bad_id}"
    assert validate_receipt(doc, reg), f"validator should reject {bad_id}"


def test_spe704_u50_board_none_per_id_fields_and_artifacts(reg):
    # Missing board_session artifact fails
    d = _make_u50_none("U50-B01")
    d["artifacts"] = [a for a in d["artifacts"] if a["kind"] != "board_session"]
    assert validate_receipt(d, reg)

    # Missing per-ID concrete artifact kind fails
    for tid, req_kind in (("U50-B01", "host_tool_receipt"), ("U50-B02", "board_tool_log"), ("U50-B03", "cattrip_attestation")):
        d = _make_u50_none(tid)
        d["artifacts"] = [a for a in d["artifacts"] if a["kind"] != req_kind]
        assert validate_receipt(d, reg), f"{tid} should require {req_kind}"

    # U50-B01 requires power_w & thermal_status
    for field in ("power_w", "thermal_status"):
        d = _make_u50_none("U50-B01")
        d["measurements"].pop(field)
        assert validate_receipt(d, reg)

    # U50-B06 requires host_transfer_s, binary_sha256, guest_image_sha256
    d = _make_u50_none("U50-B06")
    d["measurements"].pop("host_transfer_s")
    assert validate_receipt(d, reg)

    for tid in ("U50-B06", "U50-P07", "HOST-T02", "HOST-T05", "HOST-T10"):
        d = _make_u50_none(tid)
        d["workload"].pop("binary_sha256")
        assert validate_receipt(d, reg)
        d = _make_u50_none(tid)
        d["config"]["board"].pop("guest_image_sha256")
        assert validate_receipt(d, reg)

    # HOST-T10 requires power_w
    d = _make_u50_none("HOST-T10")
    d["measurements"].pop("power_w")
    assert validate_receipt(d, reg)


def test_spe704_telemetry_source_cutoff_and_disk_checks(reg, tmp_path):
    import hashlib
    import json

    sess_dir = tmp_path / "session"
    src_dir = sess_dir / "U50-B04" / "02"
    src_dir.mkdir(parents=True)
    (sess_dir / "session.json").write_text("{}\n")

    def _write_src(overrides=None, path=None):
        src = _make_u50_none("U50-B04", start_utc="2026-12-30T11:55:00Z")
        if overrides:
            for k, v in overrides.items():
                if k == "serial":
                    src["config"]["board"]["serial"] = v
                elif k == "power_w":
                    src["measurements"]["power_w"] = v
                elif k == "thermal_status":
                    src["measurements"]["thermal_status"] = v
                elif k == "start_utc":
                    src["execution"]["start_utc"] = v
                elif k == "test_id":
                    src["test_id"] = v
        out = path or (src_dir / "receipt.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(src).encode("utf-8")
        out.write_bytes(raw)
        rel = out.relative_to(tmp_path).as_posix()
        return rel, hashlib.sha256(raw).hexdigest()

    rel, digest = _write_src()
    ts = {"test_id": "U50-B04", "path": rel, "sha256": digest}

    def _make_b06(tid="U50-B06", start_utc="2026-12-30T12:00:00Z", ts_obj=None, add_art=True):
        d = _make_u50_none(tid, start_utc=start_utc, telemetry_source=ts_obj)
        sess_raw = (sess_dir / "session.json").read_bytes()
        art_out = sess_dir / tid / "artifact.json"
        art_out.parent.mkdir(parents=True, exist_ok=True)
        art_out.write_bytes(b"{}\n")
        d["artifacts"] = [
            {"kind": "board_session", "path": "session/session.json", "sha256": hashlib.sha256(sess_raw).hexdigest(), "description": "board session"},
            {"kind": "host_tool_receipt", "path": f"session/{tid}/artifact.json", "sha256": hashlib.sha256(b"{}\n").hexdigest(), "description": "host tool receipt"},
        ]
        if add_art and ts_obj:
            d["artifacts"].append({"kind": "host_tool_receipt", "path": ts_obj["path"], "sha256": ts_obj["sha256"], "description": "u50-b04 telemetry receipt"})
        return d

    # Pre-cutoff U50-B06 and U50-P07 pass on disk
    assert validate_receipt(_make_b06("U50-B06", ts_obj=ts), reg, base_dir=tmp_path) == []
    assert validate_receipt(_make_b06("U50-P07", ts_obj=ts), reg, base_dir=tmp_path) == []

    # Post-cutoff (>= 2026-12-31T00:00:00Z) rejects telemetry_source
    assert validate_receipt(_make_b06("U50-B06", start_utc="2026-12-31T00:00:00Z", ts_obj=ts), reg, base_dir=tmp_path)

    # Missing or unparseable start_utc fails closed (no telemetry_source fallback allowed)
    assert validate_receipt(_make_b06("U50-B06", start_utc=None, ts_obj=ts), reg, base_dir=tmp_path)
    assert validate_receipt(_make_b06("U50-B06", start_utc="not-a-timestamp", ts_obj=ts), reg, base_dir=tmp_path)
    assert validate_receipt(_make_b06("U50-B06", start_utc="not-a-timestamp", ts_obj=None), reg, base_dir=tmp_path) == []

    # Non-fallback test_id (U50-B01) rejects telemetry_source
    assert validate_receipt(_make_b06("U50-B01", ts_obj=ts), reg, base_dir=tmp_path)

    # U50-B06 requires telemetry_source.test_id == "U50-B04"
    rel_b01, dig_b01 = _write_src({"test_id": "U50-B01"}, path=sess_dir / "U50-B01" / "02" / "receipt.json")
    assert validate_receipt(_make_b06("U50-B06", ts_obj={"test_id": "U50-B01", "path": rel_b01, "sha256": dig_b01}), reg, base_dir=tmp_path)

    # Missing matching artifact entry fails
    assert validate_receipt(_make_b06("U50-B06", ts_obj=ts, add_art=False), reg, base_dir=tmp_path)

    # On-disk mismatches all fail
    for overrides in (
        {"test_id": "U50-B01"},
        {"serial": "DIFF-SERIAL"},
        {"power_w": 99.9},
        {"thermal_status": "CRITICAL"},
        {"start_utc": "2026-12-31T00:00:00Z"},
    ):
        r2, d2 = _write_src(overrides, path=sess_dir / "U50-B04" / "bad" / "receipt.json")
        bad_ts = {"test_id": "U50-B04", "path": r2, "sha256": d2}
        assert validate_receipt(_make_b06("U50-B06", ts_obj=bad_ts), reg, base_dir=tmp_path), f"should reject {overrides}"

    # Cross-session telemetry_source rejected
    other_rel, other_dig = _write_src(path=tmp_path / "other_session" / "U50-B04" / "receipt.json")
    cross_ts = {"test_id": "U50-B04", "path": other_rel, "sha256": other_dig}
    assert validate_receipt(_make_b06("U50-B06", ts_obj=cross_ts), reg, base_dir=tmp_path)

