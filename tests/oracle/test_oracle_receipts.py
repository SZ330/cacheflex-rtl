"""Tests of the independent RESULT_SCHEMA receipt / aggregate validator (cforacle.receipts).

VERIFICATION_SPEC.md section 6, ISA_ABI_SPEC IC-T10 ("receipt validator rejects missing evidence"),
SPEC.md SYS-08.  Every receipt decision is cross-checked against contracts/cfcontracts/receipt.py
(differential); the few cases where this oracle is deliberately stricter are listed in STRICTER."""

import copy
import hashlib
import json
import math
import os
import sys

import pytest

from cforacle import numerics, receipts
from cforacle.registry import REPO_ROOT, load_registry, source_lock

_CONTRACTS = str(REPO_ROOT / "contracts")
if _CONTRACTS not in sys.path:
    sys.path.insert(0, _CONTRACTS)
from cfcontracts.receipt import validate_receipt as cf_validate  # noqa: E402  (differential partner)

REG = load_registry()
RS = REG["result_schema"]
POL = {p["name"]: p for p in REG["numerical_tolerances"]["policies"]}
ROLES = numerics.policy_roles()
FIXED, SCALED, EXACT = ROLES["fixed"], ROLES["k_scaled"], ROLES["exact"]
PINS = {p["path"]: p["sha"] for p in source_lock()["pins"]}
AE_PIN = PINS["3rdparty/cacheflex-ae"]
PROFILE_VLEN = {p["id"]: p["vlen_bits"] for p in REG["hardware_profiles"]["profiles"]}
SHA40 = "0123456789abcdef0123456789abcdef01234567"
SHA64 = "ab" * 32
SLR = {"LUT": 120000, "FF": 150000, "DSP": 64, "BRAM": 96.5, "URAM": 16}
DEL = object()


def gemm(m, n, k):
    return numerics.gemm_shape(m, n, k)


def art(kind, path=None):
    return {"path": path or "logs/%s.txt" % kind, "sha256": SHA64, "kind": kind, "description": "%s output" % kind}


def blocker():
    return {"reason": "RTL not implemented", "prerequisite": "CPU-06", "evidence": "contracts/readiness_matrix.json",
            "next_action": "implement in Phase 1"}


def make(env="rtl_sim", variant="CF-ON", profile="U50CacheFlexVLEN512", mode="bare_metal", status="PASS"):
    """A receipt that is valid for the given environment / variant / runtime mode / status."""
    vlen = PROFILE_VLEN.get(profile, 0)
    spm_variant = variant.startswith("CF") and variant != "CF-OFF"
    r = {
        "schema_version": RS["version"], "run_id": "20261219-000001", "test_id": "IT-001", "cell_id": "gemm-w1",
        "timestamp_utc": "2026-12-19T08:00:00Z", "environment": env, "runtime_mode": mode, "status": status,
        "classification": "FUNCTIONAL_SUBSET", "architecture": "riscv64",
        "backend_id": "riscv_rvv_cacheflex" if variant.startswith("CF") else "riscv_rvv_baseline",
        "build_profile": profile, "variant": variant,
        "source_revisions": {"parent": SHA40, "chipyard": PINS["3rdparty/chipyard"], "ocelot": SHA40,
                             "patch_hash": SHA64},
        "spec_revisions": {"interface_registry_version": REG["registry"]["registry_version"],
                           "interface_registry_sha256": SHA64, "specs_sha256": SHA64},
        "tools": {"compiler": "gcc 13.2.0", "simulator": "verilator 5.026", "vivado_xrt": "n/a", "host_os": "linux"},
        "vector": {"VLEN_bits": vlen, "vlenb": vlen // 8, "SEW": 16, "LMUL": 1, "vl": max(vlen // 16, 1),
                   "fp16": True, "isa_flags": "rv64imafdv", "physical_lanes": 4, "bus_width_bits": 512},
        "config": {"l2_ways": 8, "spm_ways": 2 if spm_variant else 0, "clock_hz": 50000000, "memory_map": "v1",
                   "tiling": "64x64"},
        "workload": {"shape": gemm(64, 64, 64), "layout": "row-major", "precision": "fp16", "seed": 1,
                     "input_sha256": SHA64, "output_sha256": SHA64, "binary_sha256": SHA64},
        "execution": {"argv": ["sim", "+gemm"], "cwd": "/w", "timeout_s": 600, "exit_code": 0,
                      "start_utc": "2026-12-19T08:00:00Z", "end_utc": "2026-12-19T08:01:00Z"},
        "correctness": {"oracle": numerics.ORACLE_NAME, "tolerances": FIXED, "atol": POL[FIXED]["atol"],
                        "rtol": POL[FIXED]["rtol"], "norm_error": 1e-4, "nan_inf_count": 0, "failing_elements": 0,
                        "checksums": {"output_sha256": SHA64}, "verdict": "PASS"},
        "measurements": {"cycles": 1000, "duration_s": 1.0, "clock_hz": 50000000, "gflops": 0.1,
                         "bandwidth_gbps": 1.0, "repetition_index": 0, "roi": "kernel",
                         "counters": {"spm_reads": 10, "spm_writes": 5, "spm_bridge_ops": 2, "spm_lsq_ops": 15}},
        "artifacts": [art("assertion_log"), art("coverage_log")],
        "blockers": [],
    }
    if not spm_variant:
        r["measurements"]["counters"].update(spm_reads=0, spm_writes=0, spm_bridge_ops=0, spm_lsq_ops=0)
    if variant.startswith("CF-SPM"):
        r["config"]["spm_ways"] = int(variant[len("CF-SPM"):])
    if vlen in (128, 256):
        r["classification"] = "DIAGNOSTIC_BRINGUP"
    if mode == "linux_guest":
        r["config"]["linux"] = {k: SHA64 for k in ("opensbi_sha256", "image_sha256", "dtb_sha256",
                                                   "initramfs_sha256", "elf_sha256")}
        r["config"]["linux"]["boot_mode"] = "linux_cf_enabled" if spm_variant else "linux_baseline"
        r["artifacts"].append(art("boot_log"))
        if spm_variant:
            r["artifacts"] += [art("driver_log"), art("uapi_receipt"), art("preemption_receipt")]
    if env == "u50_board":
        r["config"]["board"] = {"sku": "A-U50-P00G-PQ-G", "serial": "50121119XXXX", "pcie_bdf": "0000:3b:00.1",
                                "shell_version": "xilinx_u50_gen3x16_xdma_5_202210_1", "xrt_version": "2.16",
                                "bitstream_sha256": SHA64, "guest_image_sha256": SHA64}
        r["measurements"].update(clock_hz_measured=49999000, host_transfer_s=0.01, hbm_telemetry={"pc0_gbps": 1.2},
                                 power_w=20.0, thermal_status="OK")
        r["artifacts"] = [a for a in r["artifacts"] if a["kind"] not in ("assertion_log", "coverage_log")]
        r["artifacts"].append(art("run_log"))
    if env in ("fpga_synthesis", "fpga_placed_routed"):
        r["runtime_mode"] = "none"
        r["correctness"]["verdict"] = "NOT_APPLICABLE"
        r["config"]["fpga"] = {"part": "xcu50-fsvh2104-2-e", "shell": "xilinx_u50_gen3x16_xdma_5_202210_1",
                               "xdc_sha256": SHA64, "netlist_sha256": SHA64}
        r["measurements"]["fpga"] = {"per_slr": {s: dict(SLR) for s in ("SLR0", "SLR1")}, "cdc_clean": True}
        r["artifacts"] = [art("synthesis_report")]
        if env == "fpga_placed_routed":
            r["measurements"]["fpga"].update(wns_ns=0.012, tns_ns=0.0)
            r["artifacts"].append(art("timing_report"))
    if env == "fpga_hardware_emulation":
        r["artifacts"] = [art("emulation_log")] + [a for a in r["artifacts"]
                                                     if a["kind"] not in ("assertion_log", "coverage_log")]
    if env == "arm_reference_gem5":
        r.update(runtime_mode="arm_reference", classification="REFERENCE_REPRODUCTION", architecture="aarch64",
                 backend_id="arm_sve_reference", build_profile="arm_reference", variant="ARM-REF")
        r["vector"].update(VLEN_bits=512, vlenb=64)
        r["source_revisions"]["cacheflex_ae"] = AE_PIN
        r["artifacts"] = [art(k) for k in ("config_ini", "stats_txt", "checksum_logical", "comparator_log")]
    if env == "build_only":
        r["runtime_mode"] = "none"
        r["correctness"]["verdict"] = "NOT_APPLICABLE"
        r["artifacts"] = [art("build_log")]
    if status in ("BLOCKED", "UNSUPPORTED"):
        r["blockers"] = [blocker()]
        r["artifacts"] = []
    if status == "FAIL":
        r["correctness"].update(verdict="FAIL", failing_elements=7, norm_error=0.5)
    if status == "NOT_RUN":
        r["artifacts"] = []
        r["correctness"]["verdict"] = "NOT_RUN"
        r["execution"].update(exit_code=None, start_utc=None, end_utc=None)
    return r


def _with(base, **parts):
    """Copy of base() with nested dict updates: _with(f, correctness={"k": 64}) merges into correctness."""
    r = base()
    for key, upd in parts.items():
        if isinstance(upd, dict) and isinstance(r.get(key), dict):
            r[key].update(upd)
        else:
            r[key] = upd
    return r


def _numerics_gemm_receipt():
    """PASS receipt whose correctness block comes from the oracle: 8x8x256 pure-FP16 accumulation."""
    M, N, K = 8, 8, 256
    A, B = numerics.gemm_inputs(2, M, N, K)
    ref = numerics.gemm_ref(A, B, M, N, K)
    out = [numerics.float_to_fp16(x) for x in numerics.gemm_ref_fp16_accum(A, B, M, N, K)]
    rep = numerics.compare(out, ref, numerics.select_policy(K, False), k=K, out_is_fp16_bits=True)
    r = make()
    r["workload"].update(shape=gemm(M, N, K), input_sha256=numerics.sha256_fp16(A + B),
                         output_sha256=rep["output_sha256"])
    r["correctness"] = numerics.to_receipt_correctness(rep)
    return r


def _numerics_attention_receipt():
    tokens, heads, d = 80, 1, 16
    Q, K, V = numerics.attention_inputs(5, tokens, heads, d)
    ref = numerics.attention_ref(Q, K, V, tokens, heads, d)
    out = [numerics.float_to_fp16(x) for x in ref]  # FP16 storage of the exact result
    shape = numerics.attention_shape(tokens, heads, d)
    k = numerics.reduction_length(shape)
    rep = numerics.compare(out, ref, numerics.select_policy(k, False), k=k, out_is_fp16_bits=True)
    r = make()
    r["workload"]["shape"] = shape
    r["correctness"] = numerics.to_receipt_correctness(rep)
    return r


_NUMERICS_CACHE = {}


def _cached(fn):
    def f():
        if fn not in _NUMERICS_CACHE:
            _NUMERICS_CACHE[fn] = fn()
        return copy.deepcopy(_NUMERICS_CACHE[fn])
    return f


BL512 = "U50CacheBaselineVLEN512"
VALID = {
    "rtl_cf": lambda: make(),
    "rtl_bl": lambda: make(variant="BL", profile=BL512),
    "rtl_cf_off": lambda: make(variant="CF-OFF"),
    "rtl_cf_spm1": lambda: make(variant="CF-SPM1"),
    "rtl_cf_spm4": lambda: make(variant="CF-SPM4"),
    "rtl_bl_full": lambda: make(variant="BL-FULL", profile=BL512),
    "rtl_bl_reduced": lambda: make(variant="BL-REDUCED", profile=BL512),
    "rtl_cf_v128_diag": lambda: make(profile="U50CacheFlexVLEN128"),
    "rtl_bl_v256_diag": lambda: make(variant="BL", profile="OcelotReference256"),
    "rtl_cf_v1024": lambda: make(profile="U50CacheFlexVLEN1024"),
    "rtl_cf_v2048": lambda: make(profile="U50CacheFlexVLEN2048"),
    "isa_cf": lambda: make(env="isa_model"),
    "isa_bl": lambda: make(env="isa_model", variant="BL", profile=BL512),
    "hwemu_cf": lambda: make(env="fpga_hardware_emulation"),
    "hwemu_linux_cf": lambda: make(env="fpga_hardware_emulation", mode="linux_guest"),
    "rtl_linux_cf": lambda: make(mode="linux_guest"),
    "rtl_linux_bl": lambda: make(variant="BL", profile=BL512, mode="linux_guest"),
    "rtl_linux_cf_off": lambda: make(variant="CF-OFF", mode="linux_guest"),
    "u50_cf": lambda: make(env="u50_board"),
    "u50_bl": lambda: make(env="u50_board", variant="BL", profile=BL512),
    "u50_cf_off": lambda: make(env="u50_board", variant="CF-OFF"),
    "u50_linux_cf": lambda: make(env="u50_board", mode="linux_guest"),
    "fpga_synth": lambda: make(env="fpga_synthesis"),
    "fpga_synth_bl": lambda: make(env="fpga_synthesis", variant="BL", profile=BL512),
    "fpga_routed": lambda: make(env="fpga_placed_routed"),
    "arm_reference": lambda: make(env="arm_reference_gem5"),
    "build_only": lambda: make(env="build_only"),
    "blocked_rtl": lambda: make(status="BLOCKED"),
    "unsupported_u50": lambda: make(env="u50_board", status="UNSUPPORTED"),
    "not_run": lambda: make(status="NOT_RUN"),
    "fail_rtl": lambda: make(status="FAIL"),
    "fail_timeout_no_artifacts": lambda: _with(lambda: make(status="FAIL"), artifacts=[],
                                               execution={"exit_code": 124}),
    "fail_routed_negative_wns": lambda: _with(lambda: make(env="fpga_placed_routed", status="FAIL"),
                                              measurements={"fpga": {"wns_ns": -0.4, "tns_ns": -12.0}}),
    "rtl_small_k_reported": lambda: _with(make, correctness={"k": 64}),
    "rtl_fp32_widening_large_k": lambda: _with(make, workload={"shape": gemm(128, 11008, 4096)},
                                               correctness={"k": 4096}),
    "rtl_exact_bitwise": lambda: _with(make, correctness={"tolerances": EXACT, "atol": 0, "rtol": 0,
                                                          "norm_error": 0.0}),
    "rtl_elementwise": lambda: _with(make, workload={"shape": {"op": "elementwise", "dims": {"n": 4096}}}),
    "rtl_data_movement": lambda: _with(make, workload={"shape": {"op": "data_movement", "dims": {}}},
                                       correctness={"tolerances": EXACT, "atol": 0, "rtol": 0, "norm_error": 0}),
    "rtl_null_io_hashes": lambda: _with(make, workload={"input_sha256": None, "output_sha256": None}),
    "rtl_numerics_gemm_large_k": _cached(_numerics_gemm_receipt),
    "rtl_numerics_attention_large_k": _cached(_numerics_attention_receipt),
}


def setp(r, path, value):
    cur = r
    parts = path.split(".")
    for p in parts[:-1]:
        cur = cur[p]
    if value is DEL:
        del cur[parts[-1]]
    else:
        cur[parts[-1]] = value


def mut(base, *edits, **kwargs):
    """Mutation of VALID[base]: edits are (dotted path, value|DEL) pairs or callables r -> None."""
    def build(tmp=None):
        r = VALID[base]()
        for e in edits:
            if callable(e):
                e(r)
            else:
                setp(r, e[0], e[1])
        return r, dict(kwargs)
    return build


def _drop_kind(kind):
    return lambda r: r.__setitem__("artifacts", [a for a in r["artifacts"] if a["kind"] != kind])


def _scaled_bound(k):
    p = POL[SCALED]
    return p["atol_coefficient"] * math.sqrt(k / p["atol_k_ref"])


MUTATIONS = {
    # missing evidence (IC-T10)
    "empty_artifacts": mut("rtl_cf", ("artifacts", [])),
    "missing_top_level_measurements": mut("rtl_cf", ("measurements", DEL)),
    "missing_vector_vlenb_key": mut("rtl_cf", ("vector.vlenb", DEL)),
    "missing_assertion_log": mut("rtl_cf", _drop_kind("assertion_log")),
    "isa_missing_coverage_log": mut("isa_cf", _drop_kind("coverage_log")),
    "missing_lsq_counter": mut("rtl_cf", ("measurements.counters.spm_lsq_ops", DEL)),
    "empty_binary_sha": mut("rtl_cf", ("workload.binary_sha256", "")),
    "hwemu_null_binary_sha": mut("hwemu_cf", ("workload.binary_sha256", None)),
    "missing_specs_sha": mut("rtl_cf", ("spec_revisions.specs_sha256", None)),
    "artifact_missing_description_key": mut("rtl_cf", lambda r: r["artifacts"][0].pop("description")),
    # wrong environment
    "wrong_environment_expected": mut("rtl_cf", expected_environment="u50_board"),
    "rtl_relabelled_as_u50": mut("rtl_cf", ("environment", "u50_board"), expected_environment="u50_board"),
    "arm_expected_as_rtl": mut("arm_reference", expected_environment="rtl_sim"),
    # failed numeric checks (SW-009)
    "norm_error_over_limit": mut("rtl_cf", ("correctness.norm_error", 1.0)),
    "norm_error_just_over": mut("rtl_cf", ("correctness.norm_error", POL[FIXED]["frobenius_rel_max"] * 1.05)),
    "norm_error_negative": mut("rtl_cf", ("correctness.norm_error", -1e-9)),
    "norm_error_nan": mut("rtl_cf", ("correctness.norm_error", float("nan"))),
    "failing_elements_nonzero": mut("rtl_cf", ("correctness.failing_elements", 1)),
    "failing_elements_missing": mut("rtl_cf", ("correctness.failing_elements", DEL)),
    "nan_inf_nonzero": mut("u50_cf", ("correctness.nan_inf_count", 2)),
    "rtol_looser_than_policy": mut("rtl_cf", ("correctness.rtol", POL[FIXED]["rtol"] * 2)),
    "atol_looser_than_fixed_policy": mut("hwemu_cf", ("correctness.atol", POL[FIXED]["atol"] * 10)),
    "atol_over_k_scaled_bound": mut("rtl_numerics_gemm_large_k", ("correctness.atol", _scaled_bound(256) * 1.01)),
    "k_mismatch_with_shape": mut("rtl_numerics_gemm_large_k", ("correctness.k", 512)),
    "k_missing_under_k_scaled": mut("rtl_numerics_gemm_large_k", ("correctness.k", DEL)),
    "k_scaled_policy_on_k64_shape": mut("rtl_numerics_gemm_large_k", ("workload.shape", gemm(8, 8, 64)),
                                        ("correctness.k", 64)),
    "k_scaled_attention_wrong_k": mut("rtl_numerics_attention_large_k", ("correctness.k", 16)),
    "fixed_policy_reported_k_mismatch": mut("rtl_small_k_reported", ("correctness.k", 256)),
    "unknown_tolerance_policy": mut("rtl_cf", ("correctness.tolerances", "loose")),
    "shape_missing": mut("rtl_cf", ("workload.shape", None)),
    "shape_legacy_list": mut("rtl_cf", ("workload.shape", [64, 64, 64])),
    "shape_zero_dim": mut("rtl_cf", ("workload.shape.dims.M", 0)),
    "shape_attention_missing_tokens": mut("rtl_numerics_attention_large_k", ("workload.shape.dims.tokens", DEL)),
    "exact_bitwise_nonzero_norm": mut("rtl_exact_bitwise", ("correctness.norm_error", 1e-9)),
    "verdict_fail_marked_pass": mut("rtl_cf", ("correctness.verdict", "FAIL")),
    "not_applicable_on_rtl": mut("rtl_cf", ("correctness.verdict", "NOT_APPLICABLE")),
    "numerics_injected_error_as_pass": mut("rtl_numerics_gemm_large_k", ("correctness.failing_elements", 1),
                                           ("correctness.verdict", "FAIL")),
    # per-environment evidence
    "u50_missing_serial": mut("u50_cf", ("config.board.serial", DEL)),
    "u50_bad_sku": mut("u50_cf", ("config.board.sku", "A-U55C-P00G-PQ-G")),
    "u50_missing_power": mut("u50_cf", ("measurements.power_w", DEL)),
    "u50_empty_hbm_telemetry": mut("u50_cf", ("measurements.hbm_telemetry", {})),
    "u50_bitstream_sha_not_hex": mut("u50_cf", ("config.board.bitstream_sha256", "design.xclbin")),
    "fpga_synth_missing_netlist_sha": mut("fpga_synth", ("config.fpga.netlist_sha256", DEL)),
    "fpga_synth_missing_report": mut("fpga_synth", ("artifacts", [art("timing_report")])),
    "fpga_missing_slr1": mut("fpga_routed", ("measurements.fpga.per_slr.SLR1", DEL)),
    "fpga_negative_dsp": mut("fpga_synth", ("measurements.fpga.per_slr.SLR0.DSP", -1)),
    "fpga_string_lut": mut("fpga_synth", ("measurements.fpga.per_slr.SLR1.LUT", "120K")),
    "routed_wns_negative": mut("fpga_routed", ("measurements.fpga.wns_ns", -0.001)),
    "routed_tns_negative": mut("fpga_routed", ("measurements.fpga.tns_ns", -3.5)),
    "routed_wns_missing": mut("fpga_routed", ("measurements.fpga.wns_ns", DEL)),
    "routed_cdc_not_clean": mut("fpga_routed", ("measurements.fpga.cdc_clean", False)),
    "routed_missing_timing_report": mut("fpga_routed", _drop_kind("timing_report")),
    "arm_wrong_pin": mut("arm_reference", ("source_revisions.cacheflex_ae", SHA40)),
    "arm_missing_ae_revision": mut("arm_reference", ("source_revisions.cacheflex_ae", DEL)),
    "arm_missing_comparator_log": mut("arm_reference", _drop_kind("comparator_log")),
    "arm_missing_checksum_logical": mut("arm_reference", _drop_kind("checksum_logical")),
    "arm_wrong_runtime_mode": mut("arm_reference", ("runtime_mode", "bare_metal")),
    "arm_backend_outside_arm": mut("rtl_cf", ("backend_id", "arm_sve_reference")),
    "reference_class_outside_arm": mut("rtl_cf", ("classification", "REFERENCE_REPRODUCTION")),
    "linux_missing_boot_log": mut("rtl_linux_bl", _drop_kind("boot_log")),
    "u50_linux_missing_boot_log": mut("u50_linux_cf", _drop_kind("boot_log")),
    "linux_cf_missing_preemption": mut("rtl_linux_cf", _drop_kind("preemption_receipt")),
    "linux_cf_missing_uapi": mut("hwemu_linux_cf", _drop_kind("uapi_receipt")),
    "linux_missing_dtb": mut("rtl_linux_cf", ("config.linux.dtb_sha256", DEL)),
    "linux_null_boot_mode": mut("rtl_linux_cf", ("config.linux.boot_mode", None)),
    "linux_on_isa_model": mut("isa_cf", ("runtime_mode", "linux_guest")),
    "fpga_synth_with_runtime": mut("fpga_synth", ("runtime_mode", "bare_metal")),
    "build_only_with_runtime": mut("build_only", ("runtime_mode", "bare_metal")),
    # VLEN rules
    "vlenb_mismatch": mut("rtl_cf", ("vector.vlenb", 32)),
    "vlen_profile_mismatch": mut("rtl_cf", ("vector.VLEN_bits", 1024), ("vector.vlenb", 128)),
    "vlen_zero_rtl": mut("rtl_cf", ("build_profile", "none"), ("vector.VLEN_bits", 0), ("vector.vlenb", 0)),
    "vlen_not_in_enum": mut("rtl_cf", ("vector.VLEN_bits", 384), ("vector.vlenb", 48)),
    "v128_not_diagnostic": mut("rtl_cf_v128_diag", ("classification", "FUNCTIONAL_SUBSET")),
    "v256_bl_not_diagnostic": mut("rtl_bl_v256_diag", ("classification", "FUNCTIONAL_SUBSET")),
    # SPM ways and counters
    "cf_zero_counters": mut("rtl_cf", ("measurements.counters.spm_reads", 0), ("measurements.counters.spm_writes", 0),
                            ("measurements.counters.spm_bridge_ops", 0)),
    "u50_cf_zero_counters": mut("u50_cf", ("measurements.counters.spm_reads", 0),
                                ("measurements.counters.spm_writes", 0), ("measurements.counters.spm_bridge_ops", 0)),
    "bl_nonzero_counters": mut("rtl_bl", ("measurements.counters.spm_writes", 1)),
    "cf_off_bridge_op": mut("rtl_cf_off", ("measurements.counters.spm_bridge_ops", 1)),
    "bool_counter": mut("rtl_cf", ("measurements.counters.spm_reads", True)),
    "float_counter": mut("isa_cf", ("measurements.counters.spm_reads", 10.0)),
    "u50_missing_bridge_counter": mut("u50_cf", ("measurements.counters.spm_bridge_ops", DEL)),
    "cf_off_with_spm_ways": mut("rtl_cf_off", ("config.spm_ways", 2)),
    "cf_spm4_wrong_ways": mut("rtl_cf_spm4", ("config.spm_ways", 2)),
    "cf_on_zero_ways": mut("rtl_cf", ("config.spm_ways", 0)),
    "cf_on_all_ways": mut("rtl_cf", ("config.spm_ways", REG["spm"]["geometry"]["l2_ways"])),
    "bl_with_spm_ways": mut("fpga_synth_bl", ("config.spm_ways", 1)),
    # status rules
    "pass_with_blockers": mut("rtl_cf", ("blockers", [blocker()])),
    "blocked_without_blockers": mut("blocked_rtl", ("blockers", [])),
    "unsupported_without_blockers": mut("unsupported_u50", ("blockers", [])),
    "blocker_empty_evidence": mut("blocked_rtl", ("blockers", [dict(blocker(), evidence="")])),
    "blocker_missing_next_action": mut("blocked_rtl", lambda r: r["blockers"][0].pop("next_action")),
    "blockers_not_array": mut("not_run", ("blockers", "none")),
    # enumerations, versions, formats
    "bad_status_enum": mut("rtl_cf", ("status", "SUCCESS")),
    "bad_environment_enum": mut("rtl_cf", ("environment", "cloud")),
    "bad_runtime_mode_enum": mut("not_run", ("runtime_mode", "docker")),
    "bad_classification_enum": mut("fail_rtl", ("classification", "BENCHMARK")),
    "bad_architecture_enum": mut("rtl_cf", ("architecture", "riscv32")),
    "bad_backend_enum": mut("rtl_cf", ("backend_id", "cuda")),
    "bad_verdict_enum": mut("fail_rtl", ("correctness.verdict", "MAYBE")),
    "bad_schema_version": mut("rtl_cf", ("schema_version", "0.9.0")),
    "wrong_registry_version": mut("rtl_cf", ("spec_revisions.interface_registry_version", "0.9.0")),
    "registry_version_never_issued": mut("rtl_cf", ("spec_revisions.interface_registry_version", "1.0.1")),
    "registry_version_from_the_future": mut("rtl_cf", ("spec_revisions.interface_registry_version", "1.1.0")),
    "local_timestamp": mut("rtl_cf", ("timestamp_utc", "2026-12-19 08:00:00")),
    "timestamp_without_z": mut("not_run", ("timestamp_utc", "2026-12-19T08:00:00")),
    "unknown_build_profile": mut("rtl_cf", ("build_profile", "MyProfile")),
    "short_parent_sha": mut("rtl_cf", ("source_revisions.parent", "abc123")),
    "missing_chipyard_sha": mut("rtl_cf", ("source_revisions.chipyard", None)),
    "uppercase_binary_sha": mut("rtl_cf", ("workload.binary_sha256", SHA64.upper())),
    "input_sha_not_hex": mut("rtl_cf", ("workload.input_sha256", "x")),
    "patch_hash_not_hex": mut("rtl_cf", ("source_revisions.patch_hash", "dirty")),
    "artifact_sha_not_hex": mut("rtl_cf", lambda r: r["artifacts"][0].__setitem__("sha256", "XYZ")),
    "artifact_kind_empty": mut("fail_rtl", lambda r: r["artifacts"][0].__setitem__("kind", "")),
    "empty_variant": mut("rtl_cf", ("variant", "")),
    "empty_run_id": mut("blocked_rtl", ("run_id", "")),
    "vector_not_object": mut("not_run", ("vector", [512])),
    "receipt_is_list": lambda tmp=None: (["not", "an", "object"], {}),
    "receipt_is_string": lambda tmp=None: ("PASS", {}),
}

# Cases where this oracle is deliberately stricter than contracts/cfcontracts/receipt.py (spec-faithful):
# cfcontracts ACCEPTS each of these receipts at the time of writing; see the report of this task.
STRICTER = {
    # "Non-finite numbers are rejected" (result_schema.pass_rules.numeric) and receipts are strict JSON:
    # cfcontracts only checks finiteness of the SW-009 fields, so NaN/Infinity elsewhere slips through.
    "nan_in_unchecked_measurement": mut("rtl_cf", ("measurements.gflops", float("nan"))),
    "infinite_wns_on_routed_pass": mut("fpga_routed", ("measurements.fpga.wns_ns", float("inf"))),
    # ISO-8601 UTC must be a real instant: cfcontracts only applies a digit-pattern regex.
    "impossible_calendar_timestamp": mut("rtl_cf", ("timestamp_utc", "2026-02-30T25:61:00Z")),
    # 64 lowercase hex: cfcontracts uses re.match(...$), which also accepts a trailing newline.
    "sha256_with_trailing_newline": mut("rtl_cf", ("workload.binary_sha256", SHA64 + "\n")),
    # SPE-158 / section 6 "timeout after launch = FAIL": a single-launch PASS must end within timeout_s
    # (start 08:00:00, end 08:01:00 = 60 s > 30 s); cfcontracts does not check the interval.
    "single_launch_pass_after_timeout": mut("rtl_cf", ("execution.timeout_s", 30)),
    # SPE-157 / section 3: TLM self-qualification must not borrow the RTL-reserved O-xx test_ids.
    "isa_model_o_rule_test_id": mut("isa_cf", ("test_id", "O-05"), ("cell_id", "tlm/vlen512")),
    # SPE-183 below; cfcontracts reads none of execution.timeout_scope / launches / the run interval.
    # a per-launch budget applies to every recorded launch: launch 1 took 45 s > 30 s.
    "per_launch_pass_after_timeout": mut("rtl_cf", ("execution.timeout_s", 30), ("execution.launches", [
        {"start_utc": "2026-12-19T08:00:00Z", "end_utc": "2026-12-19T08:00:10Z"},
        {"start_utc": "2026-12-19T08:00:15Z", "end_utc": "2026-12-19T08:01:00Z"}])),
    # run scope: 0 <= end_utc - start_utc, and the interval must be verifiable at all.
    "pass_end_before_start": mut("rtl_cf", ("execution.end_utc", "2026-12-19T07:59:59Z")),
    "pass_without_run_interval": mut("rtl_cf", ("execution.start_utc", None)),
    # per_launch with neither launches nor verified child receipts; per_launch with an empty launches array.
    "per_launch_without_launches_or_children": mut("rtl_cf", ("execution.timeout_scope", "per_launch")),
    "empty_launches_pass": mut("rtl_cf", ("execution.launches", [])),
    # a launch outside the run interval (ends 08:01:05 > end_utc 08:01:00).
    "launch_outside_run_interval": mut("rtl_cf", ("execution.launches", [
        {"start_utc": "2026-12-19T08:00:30Z", "end_utc": "2026-12-19T08:01:05Z"}])),
    # explicit run scope keeps the whole-span budget even when launches are recorded (60 s > 30 s).
    "run_scope_whole_span_with_launches": mut("rtl_cf", ("execution.timeout_s", 30), ("execution.timeout_scope", "run"),
                                              ("execution.launches", [{"start_utc": "2026-12-19T08:00:00Z",
                                                                       "end_utc": "2026-12-19T08:00:20Z"}])),
    "unknown_timeout_scope": mut("fail_rtl", ("execution.timeout_scope", "whole_test")),
    "timeout_s_not_a_number": mut("not_run", ("execution.timeout_s", "600")),
}


def _both(r, **kw):
    return receipts.validate_receipt(r, REG, **kw), cf_validate(r, REG, **kw)


def test_corpus_size():
    assert len(VALID) >= 30 and len(MUTATIONS) >= 40
    envs = {VALID[n]()["environment"] for n in VALID}
    assert envs == set(RS["enumerations"]["environment"])
    statuses = {VALID[n]()["status"] for n in VALID}
    assert statuses == set(RS["enumerations"]["status"])


@pytest.mark.parametrize("name", sorted(VALID))
def test_valid_receipt_accepted_by_both(name):
    r = VALID[name]()
    mine, theirs = _both(r)
    assert mine == [], mine
    assert theirs == [], theirs
    mine, theirs = _both(r, expected_environment=r["environment"])
    assert mine == [] and theirs == []


OOC_XDC = {"path": "soc_timing.xdc", "sha256": "ab" * 32, "clock": "ap_clk", "period_ns": 20.0}


@pytest.mark.parametrize("base", ["fpga_synth", "fpga_routed"])
@pytest.mark.parametrize("xdc", [DEL, None, OOC_XDC], ids=["omitted", "null", "object"])
@pytest.mark.parametrize("blocker", [DEL, None, "Vitis has no scripts/xsd/k2f.xsl"], ids=["omitted", "null", "string"])
def test_dec215_config_fields_accepted_by_both(base, xdc, blocker):
    r, kw = mut(base, ("config.ooc_clock_xdc", OOC_XDC), ("config.platform_blocker", "x"), ("config.ooc_clock_xdc", xdc),
                ("config.platform_blocker", blocker))()
    assert r["status"] == "PASS" and ("platform_blocker" in r["config"]) == (blocker is not DEL)
    assert _both(r, **kw) == ([], [])


@pytest.mark.parametrize("name", sorted(MUTATIONS))
def test_mutation_rejected_by_both(name):
    r, kw = MUTATIONS[name]()
    mine, theirs = _both(r, **kw)
    assert mine, "%s accepted by cforacle.receipts" % name
    assert theirs, "%s accepted by cfcontracts (differential disagreement)" % name


@pytest.mark.parametrize("name", sorted(STRICTER))
def test_stricter_than_cfcontracts(name):
    # Deliberate, documented disagreement: only this oracle's decision is asserted (see STRICTER comments).
    r, kw = STRICTER[name]()
    assert receipts.validate_receipt(r, REG, **kw)


def test_numerics_receipts_are_real_pass_receipts():
    r = VALID["rtl_numerics_gemm_large_k"]()
    assert r["correctness"]["tolerances"] == SCALED and r["correctness"]["k"] == 256
    assert r["correctness"]["atol"] == _scaled_bound(256)
    r = VALID["rtl_numerics_attention_large_k"]()
    assert r["correctness"]["k"] == 80 == numerics.reduction_length(r["workload"]["shape"])


def test_errors_name_the_rule():
    def errs(name):
        r, kw = MUTATIONS[name]()
        return " | ".join(receipts.validate_receipt(r, REG, **kw))
    assert "wrong environment" in errs("wrong_environment_expected")
    assert "correctness.atol" in errs("atol_over_k_scaled_bound")
    assert "correctness.k" in errs("k_mismatch_with_shape")
    assert "3rdparty/cacheflex-ae" in errs("arm_wrong_pin")
    assert "boot_log" in errs("linux_missing_boot_log")
    assert "wns_ns" in errs("routed_wns_negative")
    assert "vlenb" in errs("vlenb_mismatch")
    assert "blocker" in errs("blocked_without_blockers")


def test_lock_pins_override_and_source_lock_structure():
    r = VALID["arm_reference"]()
    assert receipts.lock_pins_from_source_lock()["3rdparty/cacheflex-ae"] == AE_PIN
    other = {"3rdparty/cacheflex-ae": SHA40}
    mine, theirs = _both(r, lock_pins=other)
    assert mine and theirs
    r["source_revisions"]["cacheflex_ae"] = SHA40
    mine, theirs = _both(r, lock_pins=other)
    assert mine == [] and theirs == []


# ------------------------------------------------------------------------------------------------
# Artifacts on disk
# ------------------------------------------------------------------------------------------------

def materialize(r, directory, prefix=""):
    """Write every artifact of r under directory (paths made unique with prefix) and record its hash."""
    for i, a in enumerate(r["artifacts"]):
        a["path"] = "%sart%d_%s.txt" % (prefix, i, a["kind"])
        data = ("%s evidence for %s/%s\n" % (a["kind"], r["test_id"], r["cell_id"])).encode()
        full = os.path.join(str(directory), a["path"])
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)
        a["sha256"] = hashlib.sha256(data).hexdigest()
    return r


PASS_NAMES = sorted(n for n in VALID if VALID[n]()["status"] == "PASS")


@pytest.mark.parametrize("name", PASS_NAMES)
def test_artifacts_on_disk_accepted(tmp_path, name):
    r = materialize(VALID[name](), tmp_path)
    mine, theirs = _both(r, base_dir=str(tmp_path))
    assert mine == [] and theirs == []


@pytest.mark.parametrize("damage", ["delete", "tamper", "directory", "unhashed_placeholder"])
def test_artifact_damage_rejected_by_both(tmp_path, damage):
    r = materialize(VALID["arm_reference"](), tmp_path)
    target = tmp_path / r["artifacts"][1]["path"]
    if damage == "delete":
        target.unlink()
    elif damage == "tamper":
        target.write_bytes(b"edited after the run\n")
    elif damage == "directory":
        target.unlink()
        target.mkdir()
    else:  # well-formed but fabricated hash (the factory's placeholder)
        r["artifacts"][1]["sha256"] = SHA64
    mine, theirs = _both(r, base_dir=str(tmp_path))
    assert mine and theirs
    assert any(("missing on disk" in e) or ("mismatch" in e) for e in mine)


# ---- timeout_s governs the interval it budgets (SPE-158 section 6) ---------------------------------------
def _timed(timeout_s, start="2026-12-19T08:00:00Z", end="2026-12-19T08:01:00Z", status="PASS", **exe):
    r = make(status=status)
    if status == "PASS":
        r["execution"].update(start_utc=start, end_utc=end)
    r["execution"]["timeout_s"] = timeout_s
    r["execution"].update(exe)
    return r


@pytest.mark.parametrize("timeout_s,ok", [(60, True), (59.5, False), (61, True), (None, True), (0, True)])
def test_single_launch_interval_bounded_by_timeout(timeout_s, ok):
    errs = receipts.validate_receipt(_timed(timeout_s), REG)
    assert (errs == []) is ok, errs
    if not ok:
        assert any("timeout" in e for e in errs)


def test_fractional_seconds_count():
    assert receipts.validate_receipt(_timed(1, "2026-12-19T08:00:00.25Z", "2026-12-19T08:00:01.25Z"), REG) == []
    assert receipts.validate_receipt(_timed(1, "2026-12-19T08:00:00.25Z", "2026-12-19T08:00:01.3Z"), REG)


def _launch(start, end, **kw):
    return dict({"start_utc": "2026-12-19T08:%sZ" % start, "end_utc": "2026-12-19T08:%sZ" % end}, **kw)


L25, L30 = _launch("00:00", "00:25"), _launch("00:30", "01:00")     # inside the 08:00:00..08:01:00 run


def _errs(r, **kw):
    return " | ".join(receipts.validate_receipt(r, REG, **kw))


def test_effective_timeout_scope_spe183():
    assert receipts.timeout_scope({}) == "run"
    assert receipts.timeout_scope({"timeout_scope": None, "launches": None}) == "run"
    assert receipts.timeout_scope({"launches": [L25]}) == "per_launch"
    assert receipts.timeout_scope({"launches": []}) == "per_launch"                   # present, even if empty
    assert receipts.timeout_scope({"timeout_scope": "run", "launches": [L25]}) == "run"
    assert receipts.timeout_scope({"timeout_scope": "per_launch"}) == "per_launch"


def test_multi_launch_budget_is_per_launch_not_whole_span():
    # 60 s whole-test span, 30 s per-launch budget, every launch within budget: never a false reject.
    for scope in (None, "per_launch"):
        r = _timed(30, launches=[L25, L30], timeout_scope=scope)
        assert receipts.validate_receipt(r, REG) == []
        assert cf_validate(r, REG) == []
    # launch.timeout_s ?? execution.timeout_s: a per-launch value overrides the receipt-level budget ...
    assert "launches[0]" in _errs(_timed(30, launches=[dict(L25, timeout_s=20), L30]))
    assert _errs(_timed(30, launches=[L25, _launch("00:15", "01:00", timeout_s=50)])) == ""
    # ... and null falls back to it (45 s > 30 s)
    assert "launches[1]" in _errs(_timed(30, launches=[L25, _launch("00:15", "01:00", timeout_s=None)]))
    # a launch budget of 0 / null with no receipt budget bounds nothing
    assert _errs(_timed(None, launches=[_launch("00:00", "01:00", timeout_s=0)])) == ""
    # every launch lies within [start_utc, end_utc] and is itself ordered
    assert "outside execution" in _errs(_timed(30, launches=[_launch("00:40", "01:05")]))
    assert "outside execution" in _errs(_timed(30, launches=[dict(L25, start_utc="2026-12-19T07:59:59Z")]))
    assert "precedes its start_utc" in _errs(_timed(30, launches=[_launch("00:20", "00:10")]))
    assert "placed within" in _errs(_timed(30, start=None, launches=[L25]))
    assert "ISO-8601" in _errs(_timed(30, launches=[dict(L25, end_utc=None)]))


def test_per_launch_requires_launches_or_child_receipts(tmp_path):
    r = materialize(_timed(30, timeout_scope="per_launch"), tmp_path)
    assert "found neither" in _errs(r, base_dir=str(tmp_path))
    assert "base_dir" in _errs(_timed(30, timeout_scope="per_launch"))
    assert "empty execution.launches" in _errs(_timed(30, launches=[]))
    assert "empty execution.launches" in _errs(_timed(30, launches=[], timeout_scope="per_launch"))
    # under the run scope the whole interval is judged and an empty launch record adds nothing
    assert _errs(_timed(60, launches=[], timeout_scope="run")) == ""


def test_run_scope_interval_rules():
    # explicit run scope keeps the whole-span budget even when every launch is within its own
    r = _timed(30, launches=[L25], timeout_scope="run")
    assert "PASS after a timeout: execution" in _errs(r)
    assert cf_validate(r, REG) == []
    assert _errs(_timed(60, launches=[L25, L30], timeout_scope="run")) == ""
    assert "launches[0]" in _errs(_timed(60, launches=[dict(L25, timeout_s=10)], timeout_scope="run"))
    # 0 <= end_utc - start_utc, and the interval must be verifiable even without a budget
    assert "precedes start_utc" in _errs(_timed(None, end="2026-12-19T07:59:00Z"))
    assert "needs execution.start_utc" in _errs(_timed(None, start=None))
    assert "needs execution.start_utc" in _errs(_timed(600, end="19 Dec 2026 08:01"))
    assert _errs(_timed(0, start="2026-12-19T08:00:00Z", end="2026-12-19T08:00:00Z")) == ""


@pytest.mark.parametrize("field,value", [("timeout_scope", "whole_test"), ("timeout_scope", 1), ("launches", "x"),
                                         ("launches", {"start_utc": "2026-12-19T08:00:00Z"}), ("launches", [3]),
                                         ("launches", [{"start_utc": "2026-12-19T08:00:00Z"}]),
                                         ("launches", [dict(L25, start_utc="08:00")]),
                                         ("launches", [dict(L25, timeout_s=-1)]),
                                         ("launches", [dict(L25, exit_code="0")]),
                                         ("launches", [dict(L25, exit_code=True)]),
                                         ("timeout_s", -1), ("timeout_s", "600"), ("timeout_s", True)])
def test_execution_timeout_fields_are_typed_on_every_status(field, value):
    for status in ("PASS", "FAIL"):
        r = _timed(600, status=status)
        r["execution"][field] = value
        assert any(("execution." + field) in e for e in receipts.validate_receipt(r, REG)), (status, field, value)
    ok = _timed(600, status="FAIL", timeout_scope=None, launches=[dict(L25, timeout_s=None, exit_code=None)])
    assert receipts.validate_receipt(ok, REG) == []


def test_timed_out_run_is_a_valid_fail_receipt():
    r = make(status="FAIL")
    r["execution"].update(start_utc="2026-12-19T08:00:00Z", end_utc="2026-12-19T08:10:00Z", timeout_s=60,
                          exit_code=124)
    assert receipts.validate_receipt(r, REG) == []
    r["execution"]["launches"] = [_launch("00:00", "10:00", exit_code=124)]      # per-launch timeout, FAIL
    assert receipts.validate_receipt(r, REG) == []


# ---- per_launch evidence by child receipts (SPE-183) -------------------------------------------------------
def _child(directory, name, start, end, timeout_s=30, status="PASS", kind="child_receipt", kids=(), **exe):
    """A child receipt file (its own artifacts materialized beside it, plus kids: artifacts relative to the
    child's directory) and the parent's artifact for it."""
    r = _timed(timeout_s, start="2026-12-19T08:%sZ" % start, end="2026-12-19T08:%sZ" % end, **exe)
    r["status"] = r["correctness"]["verdict"] = status
    sub = directory / name
    sub.mkdir(parents=True, exist_ok=True)
    materialize(r, sub)
    r["artifacts"] += list(kids)
    data = json.dumps(r).encode()
    (sub / "receipt.json").write_bytes(data)
    return {"path": "%s/receipt.json" % name, "sha256": hashlib.sha256(data).hexdigest(), "kind": kind,
            "description": "launch %s" % name}


def _parent(tmp_path, *children):
    r = materialize(_timed(30, timeout_scope="per_launch"), tmp_path)
    r["artifacts"] += list(children)
    return r


def test_per_launch_child_receipts(tmp_path):
    # two 25-30 s launches under a 30 s budget each; the parent's own 60 s span is never compared with it
    r = _parent(tmp_path, _child(tmp_path, "l0", "00:00", "00:25"), _child(tmp_path, "l1", "00:30", "01:00"))
    assert receipts.validate_receipt(r, REG, base_dir=str(tmp_path)) == []
    assert cf_validate(r, REG, base_dir=str(tmp_path)) == []
    assert receipts.validate_receipt_file(_write(tmp_path / "parent.json", r)) == []
    # a nested per_launch child with its own launch records is checked recursively
    nested = _child(tmp_path, "l2", "00:00", "01:00", launches=[L25, L30])
    assert receipts.validate_receipt(_parent(tmp_path, nested), REG, base_dir=str(tmp_path)) == []
    # without base_dir the children cannot be verified
    assert "base_dir" in _errs(r)


@pytest.mark.parametrize("kind", ["child_receipt", "preemption_receipt", "run_log", "evidence"])
def test_child_receipt_recognised_by_content_not_kind(tmp_path, kind):
    # SPE-183 owner ruling: artifact kind is an open string; a child is any hash-verified receipt JSON artifact
    ok = _parent(tmp_path, _child(tmp_path, "l0", "00:00", "00:25", kind=kind))
    assert receipts.validate_receipt(ok, REG, base_dir=str(tmp_path)) == []
    bad = _parent(tmp_path, _child(tmp_path, "l1", "00:00", "00:45", kind=kind))
    assert "child receipt artifacts[2] l1/receipt.json" in _errs(bad, base_dir=str(tmp_path))


def test_child_artifacts_resolve_against_the_child_directory(tmp_path):
    # a per_launch child proving its own launches by grandchildren stored relative to ITS directory
    grand = _child(tmp_path / "l0", "g", "00:00", "00:20")                 # tmp/l0/g/receipt.json
    assert grand["path"] == "g/receipt.json"
    child = _child(tmp_path, "l0", "00:00", "01:00", timeout_scope="per_launch", kids=[grand])
    assert receipts.validate_receipt(_parent(tmp_path, child), REG, base_dir=str(tmp_path)) == []
    slow = _child(tmp_path / "l1", "g", "00:00", "00:40")                  # 40 s > 30 s, two levels down
    child = _child(tmp_path, "l1", "00:00", "01:00", timeout_scope="per_launch", kids=[slow])
    errs = _errs(_parent(tmp_path, child), base_dir=str(tmp_path))
    assert "l1/receipt.json: child receipt artifacts[2] g/receipt.json: PASS after a timeout" in errs, errs
    # a valid receipt at tmp/g/receipt.json is beside the PARENT: the child's "g/receipt.json" does not reach it
    stray = _child(tmp_path, "g", "00:00", "00:20")
    child = _child(tmp_path, "l2", "00:00", "01:00", timeout_scope="per_launch", kids=[stray])
    assert "l2/receipt.json: timeout scope 'per_launch' requires" in _errs(_parent(tmp_path, child),
                                                                         base_dir=str(tmp_path))


@pytest.mark.parametrize("damage", ["child_over_budget", "child_timed_out_fail", "child_tampered", "no_children",
                                    "child_not_a_receipt", "child_end_before_start", "nested_child_over_budget"])
def test_per_launch_child_receipt_damage_rejected(tmp_path, damage):
    good = _child(tmp_path, "ok", "00:00", "00:20")
    if damage == "child_over_budget":
        kids = [good, _child(tmp_path, "bad", "00:00", "00:45")]
    elif damage == "child_timed_out_fail":
        kids = [_child(tmp_path, "bad", "00:00", "10:00", timeout_s=60, status="FAIL", exit_code=124)]
    elif damage == "child_tampered":
        kids = [dict(good, sha256=SHA64)]
    elif damage == "no_children":
        kids = []
    elif damage == "child_not_a_receipt":
        (tmp_path / "bad.json").write_text('{"status": "PASS"}')
        kids = [{"path": "bad.json", "sha256": receipts.sha256_file(str(tmp_path / "bad.json")), "kind": "child_receipt"}]
    elif damage == "child_end_before_start":
        kids = [_child(tmp_path, "bad", "00:30", "00:10")]
    else:
        kids = [_child(tmp_path, "bad", "00:00", "01:00", launches=[_launch("00:00", "00:45")])]
    errs = _errs(_parent(tmp_path, *kids), base_dir=str(tmp_path))
    assert errs
    if damage in ("child_over_budget", "child_timed_out_fail", "child_end_before_start", "nested_child_over_budget"):
        assert "child receipt" in errs, errs
    else:
        assert "found neither" in errs, errs


def _write(path, r):
    path.write_text(json.dumps(r))
    return str(path)


def test_validate_receipt_file_strict_json(tmp_path):
    r = materialize(VALID["rtl_cf"](), tmp_path)
    p = tmp_path / "receipt.json"
    p.write_text(json.dumps(r))
    assert receipts.validate_receipt_file(str(p)) == []                       # base_dir defaults to its dir
    assert receipts.validate_receipt_file(str(p), expected_environment="u50_board")
    (tmp_path / r["artifacts"][0]["path"]).write_bytes(b"x")
    assert any("mismatch" in e for e in receipts.validate_receipt_file(str(p)))
    nan = tmp_path / "nan.json"
    nan.write_text(json.dumps(VALID["rtl_cf"]()).replace('"norm_error": 0.0001', '"norm_error": NaN'))
    assert "NaN" in nan.read_text()
    assert any("strict JSON" in e for e in receipts.validate_receipt_file(str(nan)))
    dup = tmp_path / "dup.json"
    dup.write_text('{"status": "FAIL", "status": "PASS"}')
    assert any("duplicate" in e for e in receipts.validate_receipt_file(str(dup)))
    lst = tmp_path / "list.json"
    lst.write_text("[1, 2]")
    assert receipts.validate_receipt_file(str(lst))
    assert receipts.validate_receipt_file(str(tmp_path / "absent.json"))


# ------------------------------------------------------------------------------------------------
# Aggregates (VERIFICATION_SPEC section 6 last bullet, SYS-08)
# ------------------------------------------------------------------------------------------------

def write_receipt(directory, name, r):
    os.makedirs(str(directory), exist_ok=True)
    materialize(r, directory, prefix=name + "/")
    path = os.path.join(str(directory), name + ".json")
    with open(path, "w") as f:
        json.dump(r, f, indent=1)
    return path


def _cell(test_id, cell_id, status="PASS", **kw):
    r = make(status=status, **kw)
    r.update(test_id=test_id, cell_id=cell_id, run_id="run-" + cell_id)
    return r


SCOPE = [
    {"test_id": "IT-001", "cell_id": "w1", "environment": "rtl_sim", "vlen_bits": 512},
    {"test_id": "IT-002", "cell_id": "w2", "environment": "rtl_sim", "vlen_bits": 512},
    {"test_id": "IT-003", "cell_id": "attn", "environment": "rtl_sim"},
    {"test_id": "IT-004", "cell_id": "fuzz"},
]


@pytest.fixture()
def agg_tree(tmp_path):
    d = tmp_path / "results"
    paths = [write_receipt(d, "w1", _cell("IT-001", "w1")),
             write_receipt(d, "w2", _cell("IT-002", "w2", status="FAIL")),
             write_receipt(d, "attn", _cell("IT-003", "attn", status="BLOCKED"))]
    agg = receipts.build_aggregate(paths, SCOPE, str(d), description="phase-1 VLEN 512 smoke")
    return d, paths, agg


def test_complete_aggregate_accepted(agg_tree):
    d, paths, agg = agg_tree
    assert receipts.validate_aggregate(agg, str(d)) == []
    assert receipts.validate_aggregate(agg, str(d), required_scope=SCOPE) == []
    assert receipts.validate_aggregate(agg, str(d), required_scope=SCOPE[:2]) == []
    assert agg["aggregate_schema"] == receipts.AGGREGATE_SCHEMA and agg["kind"] == "qualification_summary"
    assert [e["status"] for e in agg["entries"]] == ["PASS", "FAIL", "BLOCKED", "NOT_RUN"]
    assert agg["totals"] == {"PASS": 1, "FAIL": 1, "BLOCKED": 1, "NOT_RUN": 1, "UNSUPPORTED": 0}
    assert {s["path"] for s in agg["source_receipts"]} == {"w1.json", "w2.json", "attn.json"}
    for s in agg["source_receipts"]:
        assert s["sha256"] == receipts.sha256_file(str(d / s["path"]))
    json.dumps(agg, allow_nan=False)
    (d / "summary.json").write_text(json.dumps(agg))
    assert receipts.validate_aggregate_file(str(d / "summary.json"), required_scope=SCOPE) == []


def test_not_run_entries_are_explicit(agg_tree):
    d, paths, agg = agg_tree
    nr = [e for e in agg["entries"] if e["status"] == "NOT_RUN"]
    assert nr == [{"test_id": "IT-004", "cell_id": "fuzz", "status": "NOT_RUN", "receipt": None}]
    bad = copy.deepcopy(agg)
    bad["entries"][3]["status"] = "PASS"   # a PASS claim without a receipt
    bad["totals"] = {"PASS": 2, "FAIL": 1, "BLOCKED": 1, "NOT_RUN": 0, "UNSUPPORTED": 0}
    assert any("without a source receipt" in e for e in receipts.validate_aggregate(bad, str(d)))


def _fix_totals(agg):
    agg["totals"] = {s: sum(1 for e in agg["entries"] if e.get("status") == s) for s in RS["enumerations"]["status"]}
    return agg


def test_dropping_a_failing_entry_rejected(agg_tree):
    d, paths, agg = agg_tree
    dropped = _fix_totals(dict(agg, entries=[e for e in agg["entries"] if e["status"] != "FAIL"]))
    assert any("silently omitted" in e for e in receipts.validate_aggregate(dropped, str(d)))
    # also shrinking the recorded scope leaves the failing receipt orphaned in source_receipts
    shrunk = copy.deepcopy(dropped)
    shrunk["scope"]["required"] = [s for s in SCOPE if s["cell_id"] != "w2"]
    assert any("not referenced by any entry" in e for e in receipts.validate_aggregate(shrunk, str(d)))
    # and removing every trace is caught against the caller's required scope
    shrunk["source_receipts"] = [s for s in shrunk["source_receipts"] if s["path"] != "w2.json"]
    assert receipts.validate_aggregate(shrunk, str(d)) == []
    assert any("not accounted for" in e for e in receipts.validate_aggregate(shrunk, str(d), required_scope=SCOPE))


def test_missing_scope_entry_rejected(agg_tree):
    d, paths, agg = agg_tree
    wider = SCOPE + [{"test_id": "IT-005", "cell_id": "w5"}]
    assert any("not accounted for" in e for e in receipts.validate_aggregate(agg, str(d), required_scope=wider))
    bad = copy.deepcopy(agg)
    bad["scope"]["required"].append({"test_id": "IT-005", "cell_id": "w5"})
    assert any("silently omitted" in e for e in receipts.validate_aggregate(bad, str(d)))


def test_receipt_deleted_rejected(agg_tree):
    d, paths, agg = agg_tree
    os.unlink(paths[1])
    errs = receipts.validate_aggregate(agg, str(d))
    assert any("missing" in e for e in errs)


def test_receipt_edited_after_aggregation_rejected(agg_tree):
    d, paths, agg = agg_tree
    with open(paths[1]) as f:
        r = json.load(f)
    r["status"] = "PASS"
    r["correctness"].update(verdict="PASS", failing_elements=0, norm_error=1e-4)
    with open(paths[1], "w") as f:
        json.dump(r, f)
    errs = receipts.validate_aggregate(agg, str(d))
    assert any("SHA-256 differs" in e for e in errs)


def test_status_disagreement_rejected(agg_tree):
    d, paths, agg = agg_tree
    bad = copy.deepcopy(agg)
    bad["entries"][1]["status"] = "PASS"   # the receipt says FAIL
    _fix_totals(bad)
    assert any("disagrees with receipt status" in e for e in receipts.validate_aggregate(bad, str(d)))
    bad = copy.deepcopy(agg)
    bad["totals"]["PASS"] = 4
    assert any("totals" in e for e in receipts.validate_aggregate(bad, str(d)))


def test_invalid_pass_receipt_inside_aggregate_rejected(tmp_path):
    d = tmp_path / "results"
    good = write_receipt(d, "w1", _cell("IT-001", "w1"))
    bad_r = _cell("IT-002", "w2")
    bad_r["vector"]["vlenb"] = 16         # PASS receipt violating vlenb == VLEN_bits / 8
    bad = write_receipt(d, "w2", bad_r)
    with pytest.raises(ValueError):
        receipts.build_aggregate([good, bad], SCOPE[:2], str(d))
    agg = receipts.build_aggregate([good, bad], SCOPE[:2], str(d), validate_receipts=False)
    errs = receipts.validate_aggregate(agg, str(d))
    assert any("fails validation" in e and "vlenb" in e for e in errs)
    # a PASS receipt whose artifact was edited after the run is equally rejected
    d2 = tmp_path / "results2"
    p = write_receipt(d2, "w1", _cell("IT-001", "w1"))
    agg = receipts.build_aggregate([p], SCOPE[:1], str(d2))
    assert receipts.validate_aggregate(agg, str(d2)) == []
    with open(p) as f:
        art0 = json.load(f)["artifacts"][0]["path"]
    (d2 / art0).write_bytes(b"tampered\n")
    assert any("fails validation" in e and "mismatch" in e for e in receipts.validate_aggregate(agg, str(d2)))


def test_aggregate_structure_rejections(agg_tree):
    d, paths, agg = agg_tree

    def rejected(a, needle, **kw):
        errs = receipts.validate_aggregate(a, str(d), **kw)
        assert any(needle in e for e in errs), (needle, errs)

    bad = copy.deepcopy(agg)
    bad["entries"].append(copy.deepcopy(bad["entries"][0]))
    rejected(_fix_totals(bad), "duplicates")
    bad = copy.deepcopy(agg)
    bad["entries"][2]["status"] = "SKIPPED"
    rejected(bad, "not one of")
    bad = copy.deepcopy(agg)
    bad["entries"].append({"test_id": "IT-009", "cell_id": "extra", "status": "NOT_RUN", "receipt": None})
    rejected(_fix_totals(bad), "outside the claimed scope")
    bad = copy.deepcopy(agg)
    bad["source_receipts"] = bad["source_receipts"][:-1]
    rejected(bad, "not recorded in source_receipts")
    bad = copy.deepcopy(agg)
    bad["source_receipts"][0]["sha256"] = "0" * 64
    rejected(bad, "SHA-256 differs")
    bad = copy.deepcopy(agg)
    bad["entries"][0]["receipt"]["path"] = "w2.json"
    bad["entries"][0]["receipt"]["sha256"] = receipts.sha256_file(paths[1])
    rejected(bad, "does not carry the entry identity")
    bad = copy.deepcopy(agg)
    bad["entries"][0]["environment"] = "u50_board"
    rejected(bad, "outside the claimed scope")
    bad = copy.deepcopy(agg)
    bad["scope"]["required"].append(dict(SCOPE[0]))
    rejected(bad, "duplicates scope.required")
    bad = copy.deepcopy(agg)
    bad["scope"]["required"][3]["enviroment"] = "rtl_sim"   # typo must not silently widen matching
    rejected(bad, "unknown keys")
    rejected(dict(agg, aggregate_schema="other/1"), "aggregate_schema")
    rejected(dict(agg, generated_utc="yesterday"), "generated_utc")
    rejected(dict(agg, scope={"description": "empty", "required": []}), "at least one")
    assert receipts.validate_aggregate(["not", "an", "object"], str(d))


def test_aggregate_scope_binds_runtime_mode(tmp_path):
    """A scope item with a runtime_mode takes only receipts of that mode; without one, any mode matches."""
    item = {"test_id": "IT-001", "cell_id": "w1", "environment": "rtl_sim", "runtime_mode": "bare_metal"}
    r = make()
    r.update(test_id="IT-001", cell_id="w1")
    (tmp_path / "r.json").write_text(json.dumps(r))
    agg = receipts.build_aggregate(["r.json"], [item], str(tmp_path), validate_receipts=False)
    assert agg["entries"][0]["status"] == "PASS" and agg["entries"][0]["runtime_mode"] == "bare_metal"
    assert agg["scope"]["required"] == [item]
    guest = dict(item, runtime_mode="linux_guest")
    with pytest.raises(ValueError, match="matches no item"):
        receipts.build_aggregate(["r.json"], [guest], str(tmp_path), validate_receipts=False)
    any_mode = {k: v for k, v in item.items() if k != "runtime_mode"}
    assert receipts.build_aggregate(["r.json"], [any_mode], str(tmp_path), validate_receipts=False)["totals"]["PASS"] == 1
    # both modes of one cell are distinct rows; an unbound row does not account for a bound one
    both = receipts.build_aggregate(["r.json"], [item, guest], str(tmp_path), validate_receipts=False)
    assert [e["status"] for e in both["entries"]] == ["PASS", "NOT_RUN"]
    unbound = receipts.build_aggregate([], [any_mode], str(tmp_path))
    assert any("not accounted for" in e
               for e in receipts.validate_aggregate(unbound, str(tmp_path), required_scope=[item]))
    # an entry relabelled to another mode no longer matches its receipt; unknown modes are rejected
    forged = receipts.build_aggregate(["r.json"], [item], str(tmp_path), validate_receipts=False)
    for obj in (forged["entries"][0], forged["scope"]["required"][0]):
        obj["runtime_mode"] = "linux_guest"
    assert receipts.validate_aggregate(forged, str(tmp_path))
    for bad in ("linux", "", None, 1):
        with pytest.raises(ValueError, match="runtime_mode"):
            receipts.build_aggregate([], [dict(item, runtime_mode=bad)], str(tmp_path))


def test_build_aggregate_fails_closed(tmp_path):
    d = tmp_path / "r"
    a = write_receipt(d, "a", _cell("IT-001", "w1"))
    b = write_receipt(d, "b", _cell("IT-001", "w1"))
    stray = write_receipt(d, "stray", _cell("IT-777", "x"))
    with pytest.raises(ValueError):                   # two receipts for one scope item
        receipts.build_aggregate([a, b], SCOPE[:1], str(d))
    with pytest.raises(ValueError):                   # receipt outside the claimed scope
        receipts.build_aggregate([a, stray], SCOPE[:1], str(d))
    with pytest.raises(ValueError):
        receipts.build_aggregate([a], SCOPE[:1] + SCOPE[:1], str(d))
    with pytest.raises(ValueError):
        receipts.build_aggregate([a], SCOPE[:1], str(d), kind="slides")
    nan = d / "nan.json"
    nan.write_text(open(a).read().replace('"norm_error": 0.0001', '"norm_error": NaN'))
    with pytest.raises(ValueError):
        receipts.build_aggregate([str(nan)], SCOPE[:1], str(d))


# ------------------------------------------------------------------------------------------------
# Rerun invalidation
# ------------------------------------------------------------------------------------------------

def _publish(path, agg):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(agg, f, indent=1)
    return path


def _scope_for(*cells):
    return [{"test_id": t, "cell_id": c} for t, c in cells]


@pytest.fixture()
def phase1(tmp_path):
    root = tmp_path / "results" / "phase1"
    v512, v1024 = root / "vlen_512", root / "vlen_1024"
    rec = {
        "512a": write_receipt(v512, "w1", _cell("IT-001", "w1-512")),
        "512b": write_receipt(v512, "w2", _cell("IT-002", "w2-512", status="FAIL")),
        "1024a": write_receipt(v1024, "w1", _cell("IT-001", "w1-1024", profile="U50CacheFlexVLEN1024")),
    }
    s512 = _scope_for(("IT-001", "w1-512"), ("IT-002", "w2-512"))
    s1024 = _scope_for(("IT-001", "w1-1024"))
    agg = {
        "512": _publish(str(v512 / "summary.json"),
                        receipts.build_aggregate([rec["512a"], rec["512b"]], s512, str(v512))),
        "1024": _publish(str(v1024 / "summary.json"),
                         receipts.build_aggregate([rec["1024a"]], s1024, str(v1024))),
        "parent": _publish(str(root / "summary.json"),
                           receipts.build_aggregate(list(rec.values()), s512 + s1024, str(root),
                                                    kind="readiness_matrix")),
        "cross": _publish(str(root / "cross" / "report.json"),
                          receipts.build_aggregate([rec["512a"]], s512[:1], str(root / "cross"),
                                                   kind="multi_test_report")),
        "unrelated": _publish(str(root / "unrelated" / "report.json"),
                              receipts.build_aggregate([rec["1024a"]], s1024, str(root / "unrelated"),
                                                       kind="multi_test_report")),
    }
    # an aggregate of aggregates that depends on the parent summary (transitively stale)
    meta = {"aggregate_schema": receipts.AGGREGATE_SCHEMA, "kind": "multi_test_report",
            "source_receipts": [{"path": "../summary.json", "sha256": receipts.sha256_file(agg["parent"])}]}
    agg["meta"] = _publish(str(root / "meta" / "index.json"), meta)
    other = {}
    (root / "notes.json").write_text(json.dumps({"comment": "not a receipt"}))
    other["notes"] = str(root / "notes.json")
    other["log"] = os.path.join(str(v512), "w1", "art0_assertion_log.txt")
    # immutable archives: one under the publication root, one at the repo-level out/
    for arch in (root / "out" / "2026-12-19" / "run1", tmp_path / "out" / "2026-12-19" / "run1"):
        a = write_receipt(arch / "vlen_512", "w1", _cell("IT-001", "w1-512"))
        other[str(arch)] = a
        other[str(arch) + "-agg"] = _publish(str(arch / "summary.json"), receipts.build_aggregate(
            [a], s512[:1], str(arch)))
    # a symlink out of the publication root must never be followed
    ext = tmp_path / "external"
    other["external"] = write_receipt(ext, "w1", _cell("IT-001", "w1-512"))
    os.symlink(str(ext), str(v512 / "ext"))
    return tmp_path, root, rec, agg, other


def test_invalidate_for_rerun(phase1):
    tmp, root, rec, agg, other = phase1
    before = {p: open(p, "rb").read() for p in other.values()}
    removed = receipts.invalidate_for_rerun(str(root), str(root / "vlen_512"))
    expected = {rec["512a"], rec["512b"], agg["512"], agg["parent"], agg["cross"], agg["meta"]}
    assert set(removed) == {os.path.realpath(p) for p in expected}
    for p in expected:
        assert not os.path.exists(p), p
    for p in (rec["1024a"], agg["1024"], agg["unrelated"]):
        assert os.path.exists(p), p
    for p, data in before.items():                     # archives, logs, external receipt, notes untouched
        assert open(p, "rb").read() == data, p
    assert os.path.islink(str(root / "vlen_512" / "ext"))
    # what survives is still a consistent, valid publication
    assert receipts.validate_aggregate_file(agg["1024"]) == []
    assert receipts.validate_aggregate_file(agg["unrelated"]) == []
    # idempotent
    assert receipts.invalidate_for_rerun(str(root), str(root / "vlen_512")) == []


def test_invalidate_for_rerun_whole_root_keeps_archives(phase1):
    tmp, root, rec, agg, other = phase1
    removed = receipts.invalidate_for_rerun(str(root), str(root))
    assert set(removed) == {os.path.realpath(p) for p in list(rec.values()) + list(agg.values())}
    for p in other.values():
        assert os.path.exists(p), p


def test_invalidate_for_rerun_rejects_bad_rerun_dir(phase1):
    tmp, root, rec, agg, other = phase1
    with pytest.raises(ValueError):
        receipts.invalidate_for_rerun(str(root), str(tmp / "out" / "2026-12-19" / "run1"))   # outside the root
    with pytest.raises(ValueError):
        receipts.invalidate_for_rerun(str(root / "vlen_512"), str(root / "vlen_1024"))      # sibling, not inside
    with pytest.raises(ValueError):
        receipts.invalidate_for_rerun(str(root), str(root / "vlen_512" / "ext"))             # symlink escaping root
    with pytest.raises(ValueError):
        receipts.invalidate_for_rerun(str(root), str(root / "out" / "2026-12-19" / "run1"))  # archive
    for p in list(rec.values()) + list(agg.values()) + list(other.values()):
        assert os.path.exists(p), p


def test_receipt_and_aggregate_recognition():
    assert receipts.is_receipt_json(make())
    assert not receipts.is_receipt_json({"schema_version": "1.0.0", "status": "PASS"})
    assert receipts.is_aggregate_json({"aggregate_schema": receipts.AGGREGATE_SCHEMA})
    assert receipts.is_aggregate_json({"source_receipts": []})
    assert not receipts.is_aggregate_json(make()) and not receipts.is_receipt_json([1])


_SPE704_IDS = (
    "U50-B01", "U50-B02", "U50-B03", "U50-B04", "U50-B05", "U50-B06",
    "U50-P07", "HOST-T01", "HOST-T02", "HOST-T05", "HOST-T10", "HOST-T11",
)


def _make_oracle_u50_none(test_id, start_utc="2026-12-30T12:00:00Z", telemetry_source=None):
    doc = make()
    doc["environment"] = "u50_board"
    doc["runtime_mode"] = "none"
    doc["status"] = "PASS"
    doc["test_id"] = test_id
    from datetime import datetime, timedelta
    doc["execution"]["start_utc"] = start_utc
    try:
        end_dt = datetime.fromisoformat(start_utc.replace("Z", "+00:00")) + timedelta(seconds=1)
        doc["execution"]["end_utc"] = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        doc["execution"]["end_utc"] = "2026-12-30T12:00:01Z"
    doc["correctness"].update({
        "verdict": "PASS", "oracle": "none",
        "atol": None, "rtol": None, "norm": None, "checksums": {},
    })
    doc["config"]["board"] = {
        "sku": "A-U50-P00G-PQ-G",
        "serial": "XFL123456789",
        "pcie_bdf": "0000:81:00.0",
        "shell_version": "xilinx_u50_gen3x16_xdma_5_202210_1",
        "xrt_version": "2.17.319",
        "bitstream_sha256": SHA64,
    }
    for k in list(doc["measurements"]):
        doc["measurements"][k] = {} if k == "counters" else None
    for k in ("shape", "input_sha256", "output_sha256", "binary_sha256"):
        if k in doc["workload"]:
            doc["workload"][k] = None

    if test_id in ("U50-B01", "U50-B04", "U50-B06", "U50-P07", "HOST-T01", "HOST-T10", "HOST-T11"):
        doc["measurements"]["power_w"] = 28.5
        doc["measurements"]["thermal_status"] = "OK"
    if test_id in ("U50-B06", "U50-P07"):
        doc["measurements"]["host_transfer_s"] = 0.012
    if test_id in ("U50-B06", "U50-P07", "HOST-T02", "HOST-T05", "HOST-T10"):
        doc["workload"]["binary_sha256"] = SHA64
        doc["config"]["board"]["guest_image_sha256"] = SHA64

    if test_id in ("U50-B02", "U50-B05"):
        extra_kind = "board_tool_log"
    elif test_id == "U50-B03":
        extra_kind = "cattrip_attestation"
    else:
        extra_kind = "host_tool_receipt"

    doc["artifacts"] = [
        {"kind": "board_session", "path": "session/session.json", "sha256": SHA64, "description": "board session"},
        {"kind": extra_kind, "path": f"session/{test_id}/artifact.json", "sha256": SHA64, "description": f"{test_id} artifact"},
    ]
    if telemetry_source is not None:
        doc["config"]["board"]["telemetry_source"] = telemetry_source
    return doc


@pytest.mark.parametrize("test_id", _SPE704_IDS)
def test_oracle_spe704_allowlist_parity(test_id):
    doc = _make_oracle_u50_none(test_id)
    assert receipts.validate_receipt(doc, REG) == []
    assert cf_validate(doc, REG) == []


@pytest.mark.parametrize("bad_id", ("U50-B07", "U50-P05", "HOST-T03", "U50-V09b"))
def test_oracle_spe704_rejects_non_allowlisted_parity(bad_id):
    doc = _make_oracle_u50_none("U50-B01")
    doc["test_id"] = bad_id
    e_or = receipts.validate_receipt(doc, REG)
    e_cf = cf_validate(doc, REG)
    assert e_or and e_cf


def test_oracle_spe704_telemetry_source_parity(tmp_path):
    sess = tmp_path / "session"
    (sess / "U50-B04" / "02").mkdir(parents=True)
    (sess / "U50-B06").mkdir(parents=True)
    sess_file = sess / "session.json"
    sess_file.write_bytes(b"{}\n")
    art_file = sess / "U50-B06" / "artifact.json"
    art_file.write_bytes(b"{}\n")

    def _write_src(overrides=None, out_path=None):
        src = _make_oracle_u50_none("U50-B04", start_utc="2026-12-30T11:55:00Z")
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
        out = out_path or (sess / "U50-B04" / "02" / "receipt.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(src).encode("utf-8")
        out.write_bytes(raw)
        return out.relative_to(tmp_path).as_posix(), hashlib.sha256(raw).hexdigest()

    rel, dig = _write_src()
    ts = {"test_id": "U50-B04", "path": rel, "sha256": dig}

    def _b06(start_utc="2026-12-30T12:00:00Z", ts_obj=ts):
        d = _make_oracle_u50_none("U50-B06", start_utc=start_utc, telemetry_source=ts_obj)
        d["artifacts"] = [
            {"kind": "board_session", "path": "session/session.json", "sha256": hashlib.sha256(sess_file.read_bytes()).hexdigest(), "description": "session"},
            {"kind": "host_tool_receipt", "path": "session/U50-B06/artifact.json", "sha256": hashlib.sha256(art_file.read_bytes()).hexdigest(), "description": "host tool receipt"},
        ]
        if ts_obj:
            d["artifacts"].append({"kind": "host_tool_receipt", "path": ts_obj["path"], "sha256": ts_obj["sha256"], "description": "u50-b04 telemetry receipt"})
        return d

    # Valid pre-cutoff
    ok_doc = _b06()
    assert receipts.validate_receipt(ok_doc, REG, base_dir=tmp_path) == []
    assert cf_validate(ok_doc, REG, base_dir=tmp_path) == []

    # Post-cutoff & unparseable start_utc
    for bad_start in ("2026-12-31T00:00:00Z", "bad-utc"):
        bad_doc = _b06(start_utc=bad_start)
        assert bool(receipts.validate_receipt(bad_doc, REG, base_dir=tmp_path))
        assert bool(cf_validate(bad_doc, REG, base_dir=tmp_path))

    # Cross-session and mismatched serial/power
    other_rel, other_dig = _write_src(out_path=tmp_path / "other" / "receipt.json")
    ser_rel, ser_dig = _write_src({"serial": "OTHER"}, out_path=sess / "U50-B04" / "bad_s" / "receipt.json")
    pwr_rel, pwr_dig = _write_src({"power_w": 55.0}, out_path=sess / "U50-B04" / "bad_p" / "receipt.json")
    for bad_ts in (
        {"test_id": "U50-B04", "path": other_rel, "sha256": other_dig},
        {"test_id": "U50-B04", "path": ser_rel, "sha256": ser_dig},
        {"test_id": "U50-B04", "path": pwr_rel, "sha256": pwr_dig},
    ):
        bad_doc = _b06(ts_obj=bad_ts)
        assert bool(receipts.validate_receipt(bad_doc, REG, base_dir=tmp_path))
        assert bool(cf_validate(bad_doc, REG, base_dir=tmp_path))

