"""HOST-T01 board/shell enumeration, HOST-T02 wrong card / image rejection, HOST-T11 power / thermal
telemetry, plus the fail-closed XRT backend and the volatile-only programming guard (HOST-001..008)."""

import fcntl
import json
import pathlib

import pytest

import u50_harness as h

SKUS = h.REG["result_schema"]["pass_rules"]["by_environment"]["u50_board"]["allowed_values"]["config.board.sku"]


# ---------------------------------------------------------------- HOST-T01
@pytest.mark.parametrize("pid", sorted(h.PROFILES, key=lambda p: h.PROFILES[p]["order"]))
def test_t01_enumerate_every_profile(tmp_path, pid):
    p = h.PROFILES[pid]
    sel = "mock:vlen=%d,mode=%s" % (p["vlen_bits"], "cf" if p["mode"] == "CF" else "bl")
    res = h.run("info", "--device", sel, tmp_path=tmp_path, expect=2, environment="build_only")
    r = res.r
    dev = r["host"]["device"]
    assert r["test_id"] == "HOST-T01" and r["status"] == "BLOCKED"
    assert r["build_profile"] == pid and dev["hardware_profile_id"] == pid
    assert r["vector"]["VLEN_bits"] == p["vlen_bits"] == dev["vlen_bits"]
    assert r["vector"]["vlenb"] == p["vlenb"] == dev["vlenb"]
    assert r["variant"] == ("CF-ON" if p["mode"] == "CF" else "BL")
    assert int(dev["device_id"], 16) == h.C["CF_HREG_DEVICE_ID_MAGIC"]
    assert int(dev["abi_version"], 16) == h.C["CF_HREG_ABI_VERSION_VALUE"]
    caps = int(dev["capabilities"], 16)
    assert bool(caps & h.C["CF_HREG_CAP_CACHEFLEX_SPM"]) == (p["mode"] == "CF")
    assert dev["sku"] in SKUS and dev["shell"] and dev["serial"] and dev["pcie_bdf"]
    assert dev["hbm_ready"] is True and r["host"]["counters"]["consistent"] is True
    assert [b["reason"] for b in r["blockers"]] == ["mock_device_only"]
    assert r["classification"] == "DIAGNOSTIC_BRINGUP" and r["runtime_mode"] == "none"
    # modelled telemetry stays out of measurements
    assert r["host"]["telemetry"]["source"] == "mock" and r["measurements"].get("power_w") is None


def test_t01_xrt_without_card_is_blocked(tmp_path):
    res = h.run("info", "--device", "xrt:0", tmp_path=tmp_path, expect=2, environment="u50_board")
    r = res.r
    assert r["status"] == "BLOCKED" and r["environment"] == "u50_board"
    assert r["host"]["backend"] == "xrt" and r["host"]["outcome"] in ("BLOCKED", "NODEV")
    assert r["blockers"][0]["reason"] == "mock_device_only"  # physical board requested, no hardware here
    assert "XRT" in h.blockers_text(r) or "U50" in h.blockers_text(r)
    assert r["correctness"]["verdict"] == "NOT_RUN"


def test_t01_default_device_is_hardware_not_mock(tmp_path):
    # without --device / U50_DEVICE the tools address the real card, never silently the mock
    r = h.run("info", tmp_path=tmp_path, expect=2).r
    assert r["host"]["selector"] == "xrt:0" and r["environment"] == "u50_board" and r["status"] == "BLOCKED"


def test_t01_receipt_written_to_out_root(tmp_path):
    out = tmp_path / "out"
    res = h.run("info", "--device", "mock", "--out-root", out, "--receipt", tmp_path / "r.json", tmp_path=tmp_path,
                expect=2)
    files = sorted(out.glob("*/*/*/manifest.json"))
    assert len(files) == 1
    disk = json.loads(files[0].read_text())
    assert files[0].parts[-3] == disk["run_id"] and files[0].parts[-2] == disk["build_profile"]
    assert disk["run_id"] == res.r["run_id"] and disk["status"] == "BLOCKED"
    assert json.loads((tmp_path / "r.json").read_text())["run_id"] == disk["run_id"]
    h.check_receipt(disk)


def test_t01_register_dump_follows_registry(tmp_path):
    r = h.run("dump", "--device", "mock", "--registers", tmp_path=tmp_path, expect=2).r
    regs = r["host"]["dump"]["registers"]
    assert list(regs) == [x["name"] for x in h.REG["host_registers"]["registers"]]
    assert int(regs["DEVICE_ID"], 16) == h.C["CF_HREG_DEVICE_ID_MAGIC"]
    assert int(regs["CONTROL"], 16) == 0 and int(regs["RESERVED"], 16) == 0  # W1P reads 0; RESERVED reads 0
    st = int(regs["STATUS"], 16)
    assert st & h.C["CF_HREG_STATUS_HALTED"] and not st & h.C["CF_HREG_STATUS_BUSY"]  # HREG-01: starts halted


def test_t01_flow_a_register_base(tmp_path):
    r = h.run("info", "--device", "mock:flow=hs", tmp_path=tmp_path, expect=2).r
    assert int(r["host"]["device"]["host_reg_base"], 16) == h.C["CF_HOST_REG_BASE_FLOW_A_AP_CTRL_HS"]


def test_t01_unprogrammed_card(tmp_path):
    r = h.run("info", "--device", "mock:unprogrammed", tmp_path=tmp_path, expect=2).r
    assert r["host"]["device"]["programmed"] is False and r["build_profile"] == "none"
    g = h.make_guest(tmp_path)
    r = h.run("run", "--device", "mock:unprogrammed", *g.args(), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "STATE" and r["status"] == "FAIL"


# ---------------------------------------------------------------- HOST-T02
@pytest.mark.parametrize("sel,outcome", [
    ("mock:sku=A-U280-P64G-PQ-G", "WRONG_DEVICE"),
    ("mock:device_id=0x12345678", "WRONG_DEVICE"),
    ("mock:caps=0x3", "WRONG_DEVICE"),
    ("mock:abi=0x00020000", "ABI_MISMATCH"),
    ("mock:abi=0x00010005", "ABI_MISMATCH"),
    ("mock:vlen=4096", "ABI_MISMATCH"),
])
def test_t02_wrong_card_rejected(tmp_path, sel, outcome):
    r = h.run("info", "--device", sel, tmp_path=tmp_path, expect=1).r
    assert r["status"] == "FAIL" and r["host"]["outcome"] == outcome and r["host"]["error"]


def test_t02_unknown_backend(tmp_path):
    r = h.run("info", "--device", "pcie:3", tmp_path=tmp_path, expect=2).r
    assert r["status"] == "BLOCKED" and r["host"]["outcome"] == "NODEV"


def test_t02_program_checks_shell_and_part(tmp_path):
    good = h.xclbin(tmp_path / "cacheflex.xclbin", "xilinx_u50_gen3x16_xdma_5_202210_1")
    r = h.run("info", "--device", "mock:unprogrammed", "--program", good, tmp_path=tmp_path, expect=2).r
    assert r["host"]["device"]["programmed"] is True
    assert r["host"]["device"]["image_sha256"] == h.sha256(pathlib.Path(good).read_bytes())
    cases = [
        (h.xclbin(tmp_path / "lv.xclbin", "xilinx_u50lv_gen3x4_xdma_2_202010_1"), "WRONG_SHELL"),
        (h.xclbin(tmp_path / "u280.xclbin", "xilinx_u280_gen3x16_xdma_1_202211_1"), "WRONG_SHELL"),
        (h.write(tmp_path / "junk.xclbin", b"not an xclbin" * 40), "WRONG_SHELL"),
        (h.bitfile(tmp_path / "lv.bit", "xcu50-fsvh2104-2lv-e"), "WRONG_SHELL"),
        (h.bitfile(tmp_path / "u280.bit", "xcu280-fsvh2892-2L-e"), "WRONG_SHELL"),
    ]
    for path, outcome in cases:
        r = h.run("info", "--device", "mock", "--program", path, tmp_path=tmp_path, expect=1).r
        assert r["host"]["outcome"] == outcome, (path, r["host"]["error"])
    r = h.run("info", "--device", "mock", "--program", h.bitfile(tmp_path / "ok.bit", "xcu50-fsvh2104-2-e"),
              tmp_path=tmp_path, expect=2).r
    assert r["host"]["outcome"] == "OK"


@pytest.mark.parametrize("name", ["golden.mcs", "update.prm", "flash.bin", "golden_recovery.xclbin",
                                  "qspi_image.bit"])
def test_t02_volatile_only_never_touches_flash(tmp_path, name):
    deep = tmp_path / ("d" * 120) / ("e" * 120)   # the reason must survive a path longer than the message buffer
    deep.mkdir(parents=True)
    path = h.xclbin(deep / name, "xilinx_u50_gen3x16_xdma_5_202210_1")
    r = h.run("info", "--device", "mock", "--program", path, tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "PERM" and "flash" in r["host"]["error"].lower()


def test_t02_wrong_image_rejected(tmp_path):
    g = h.make_guest(tmp_path)
    tampered = bytearray(g.elf)
    tampered[-200] ^= 0xFF
    h.write(g.elf_path, bytes(tampered))
    r = h.run("load", "--device", "mock", *g.args(), tmp_path=tmp_path, expect=1).r
    assert r["host"]["outcome"] == "HASH" and r["status"] == "FAIL"
    g2 = h.make_guest(tmp_path, manifest_kw={"magic": "CFIX"}, name="badmagic")
    assert h.run("load", "--device", "mock", *g2.args(), tmp_path=tmp_path, expect=1).r["host"]["outcome"] == "MANIFEST"
    g3 = h.make_guest(tmp_path, elf_kw={"machine": 62}, name="x86")  # EM_X86_64
    assert h.run("load", "--device", "mock", *g3.args(), tmp_path=tmp_path, expect=1).r["host"]["outcome"] == "ABI_MISMATCH"


def test_t02_device_lock(tmp_path):
    state = tmp_path / "card.state"
    lock = pathlib.Path(str(state) + ".lock")
    h.run("info", "--device", "mock:state=%s" % state, tmp_path=tmp_path, expect=2)
    with open(lock, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        r = h.run("info", "--device", "mock:state=%s" % state, tmp_path=tmp_path, expect=2).r
        assert r["host"]["outcome"] == "LOCKED" and r["status"] == "BLOCKED"
    assert h.run("info", "--device", "mock:state=%s" % state, tmp_path=tmp_path, expect=2).r["host"]["outcome"] == "OK"


def test_t02_usage_errors(tmp_path):
    for args in (["run", "--device", "mock"], ["load"], ["dump", "--device", "mock"], ["reset", "--mode", "warm"],
                 ["bench", "--widths", "384"], ["bench", "--variants", "xx"], ["run", "--image", "x"],
                 ["run", "--device", "mock", "--image", "x", "--image-gpa", "0x80000000", "--result-gpa", "0x8f000000"],
                 ["info", "--bogus"], ["info", "extra"]):
        res = h.run(args[0], *args[1:], tmp_path=tmp_path)
        assert res.code == 64 and not res.stdout.strip(), (args, res)


# ---------------------------------------------------------------- HOST-T11
def test_t11_telemetry_reported(tmp_path):
    r = h.run("info", "--device", "mock:temp=61,hbm_temp=52,power=33", tmp_path=tmp_path, expect=2).r
    t = r["host"]["telemetry"]
    assert t["valid"] and t["fpga_temp_c"] == 61 and t["hbm_temp_c"] == 52 and t["board_power_w"] == 33
    assert t["power_limit_w"] == 75 and t["temp_limit_c"] == 85 and t["rc"] == "OK"


@pytest.mark.parametrize("sel,outcome", [("mock:power=80", "THERMAL"), ("mock:power=75", "THERMAL"),
                                         ("mock:temp=97", "THERMAL"), ("mock:temp=85", "THERMAL"),
                                         ("mock:hbm_temp=86", "THERMAL"), ("mock:throttle=1", "THERMAL"),
                                         ("mock:airflow=0", "THERMAL"), ("mock:telemetry=none", "TELEMETRY"),
                                         ("mock:hbm_temp=none", "TELEMETRY")])
def test_t11_perf_runs_gated_on_telemetry(tmp_path, sel, outcome):
    g = h.make_guest(tmp_path)
    r = h.run("run", "--device", sel, *g.args(), "--require-telemetry", tmp_path=tmp_path, expect=2).r
    assert r["status"] == "BLOCKED" and r["host"]["outcome"] == outcome
    assert r["host"]["run"]["launched"] is False
    rs = h.run("bench", "--device", sel, "--widths", "512", "--size", "4096", "--reps", "1", tmp_path=tmp_path,
               expect=2).rs
    assert len(rs) == 2 and all(x["host"]["outcome"] == outcome and x["status"] == "BLOCKED" for x in rs)
    assert all("telemetry" in h.blockers_text(x) for x in rs)


def test_t11_temperature_limit_override(tmp_path):
    g = h.make_guest(tmp_path)
    env = {"U50_TEMP_LIMIT_C": "40"}
    r = h.run("run", "--device", "mock", *g.args(), "--require-telemetry", tmp_path=tmp_path, env=env, expect=2).r
    assert r["host"]["outcome"] == "THERMAL" and r["host"]["telemetry"]["temp_limit_c"] == 40
    # raising the limit is clamped to 90 C: an 89 C card is allowed, a 91 C card never is
    for temp, code, outcome in ((89, 2, "OK"), (91, 2, "THERMAL")):
        r = h.run("run", "--device", "mock:temp=%d" % temp, *g.args(), "--require-telemetry", tmp_path=tmp_path,
                  env={"U50_TEMP_LIMIT_C": "150"}, expect=code).r
        assert r["host"]["outcome"] == outcome and r["host"]["telemetry"]["temp_limit_c"] == 90


def test_t11_thermal_trip_during_run_halts_cleanly(tmp_path):
    g = h.make_guest(tmp_path, text=h.cfmg("HANG"))
    state = tmp_path / "card.state"
    sel = "mock:thermal_trip=3000000,state=%s" % state
    r = h.run("run", "--device", sel, *g.args(), "--require-telemetry", "--timeout-ms", "5000", tmp_path=tmp_path,
              expect=1).r
    assert r["host"]["outcome"] == "THERMAL" and r["host"]["run"]["launched"] is True
    assert r["host"]["run"]["recovery"] == "halt_quiesced" and r["correctness"]["verdict"] == "FAIL"
    st = int(h.run("info", "--device", sel, tmp_path=tmp_path, expect=2).r["host"]["device"]["status"], 16)
    assert not st & h.C["CF_HREG_STATUS_BUSY"]
