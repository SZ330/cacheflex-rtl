"""HOST-LNX-01..02 / CARD-LNX-01: versioned Linux boot manifests (OpenSBI + Image + DTB + initramfs)
staged at verified MEM-MAP-1 addresses, complete console capture from the HBM log ring through PID 1,
linux_bl / linux_cf_disabled / linux_cf_enabled distinguished, and clean panic / hang / timeout
handling with recovery.  On the mock the OpenSBI blob is a CFMG console script; there is no kernel."""

import json

import pytest

import u50_harness as h

CASES = [("linux_bl", "mock:vlen=512,mode=bl", "BL", False),
         ("linux_cf_disabled", "mock:vlen=512,mode=cf", "CF-OFF", False),
         ("linux_cf_enabled", "mock:vlen=512,mode=cf", "CF-ON", True)]


def run_linux(tmp_path, bundle, sel, *extra, expect):
    con = tmp_path / ("%s.console.log" % bundle.dir.name)
    res = h.run("run", "--device", sel, *bundle.args(), "--console-out", con, "--timeout-ms", "3000", *extra,
                tmp_path=tmp_path, expect=expect)
    return res.r, con


@pytest.mark.parametrize("mode,sel,variant,spm", CASES)
def test_lnx_boot_to_pid1(tmp_path, mode, sel, variant, spm):
    b = h.make_linux_bundle(tmp_path, boot_mode=mode)
    r, con = run_linux(tmp_path, b, sel, expect=2)
    run = r["host"]["run"]
    assert r["runtime_mode"] == "linux_guest" and r["test_id"] == "HOST-LNX-01"
    assert r["variant"] == variant and r["status"] == "BLOCKED" and r["host"]["outcome"] == "OK"
    assert run["console"]["kernel_banner_seen"] and run["console"]["pid1_seen"]
    assert not run["console"]["panic_seen"] and run["console"]["dropped"] == 0
    assert run["console"]["spm_enabled_seen"] is spm
    assert run["mailbox"]["boot_mode"] == h.C["CF_BOOT_MODE_%s" % mode.upper()]
    text = con.read_bytes()
    assert text == h.boot_console()  # complete console, byte for byte
    assert run["console"]["bytes"] == len(text)
    assert any(a["kind"] == "boot_log" and a["sha256"] == h.sha256(text) for a in r["artifacts"])
    lin = r["config"]["linux"]
    g = r["host"]["guest"]
    assert g["manifest_validated"] and g["boot_mode"] == mode
    for name, region in (("opensbi", "LINUX_OPENSBI_BASE"), ("kernel", "LINUX_KERNEL_BASE"),
                         ("initramfs", "LINUX_INITRAMFS_BASE"), ("dtb", "LINUX_DTB_BASE")):
        seg = next(s for s in b.manifest["segments"] if s["name"] == name)
        assert int(lin["%s_gpa" % name], 16) == h.MM[region] == int(seg["gpa"], 16)
        assert int(lin["%s_size" % name], 16) == int(seg["size"], 16)
    assert lin["boot_mode"] == mode and lin["pid1_ready_marker"] == h.PID1_MARKER
    assert lin["image_sha256"] == b.manifest["kernel_image_sha256"] == r["workload"]["binary_sha256"]
    assert lin["dtb_sha256"] == b.manifest["dtb_sha256"] and lin["opensbi_sha256"] == b.manifest["opensbi_sha256"]


def test_lnx_halt_after_pid1(tmp_path):
    b = h.make_linux_bundle(tmp_path, flags=h.MG_THEN_HANG)  # "init" keeps running after readiness
    r, _ = run_linux(tmp_path, b, "mock", "--halt-after-pid1", expect=2)
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "OK" and run["console"]["pid1_seen"] and run["recovery"] == "halt_quiesced"


def test_lnx_custom_pid1_marker(tmp_path):
    con = h.boot_console(marker="init: system ready")
    b = h.make_linux_bundle(tmp_path, console=con, manifest_kw={"pid1_ready_marker": "init: system ready"})
    r, _ = run_linux(tmp_path, b, "mock", expect=2)
    assert r["host"]["run"]["console"]["pid1_seen"] and r["config"]["linux"]["pid1_ready_marker"] == \
        "init: system ready"


def test_lnx_kernel_panic_recovers(tmp_path):
    b = h.make_linux_bundle(tmp_path, console=h.boot_console(panic=True), flags=h.MG_THEN_HANG)
    r, con = run_linux(tmp_path, b, "mock", expect=1)
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "PANIC" and r["status"] == "FAIL" and r["correctness"]["verdict"] == "FAIL"
    assert run["console"]["panic_seen"] and not run["console"]["pid1_seen"]
    assert run["recovery"] == "soft_reset_ok"
    assert b"Kernel panic" in con.read_bytes()


def test_lnx_hang_before_pid1_times_out(tmp_path):
    con = h.boot_console().split(h.PID1_MARKER.encode())[0]
    b = h.make_linux_bundle(tmp_path, console=con, flags=h.MG_THEN_HANG)
    r, _ = run_linux(tmp_path, b, "mock", "--timeout-ms", "150", expect=1)
    run = r["host"]["run"]
    assert r["host"]["outcome"] == "TIMEOUT" and run["timed_out"] == "device_watchdog"
    assert run["console"]["kernel_banner_seen"] and not run["console"]["pid1_seen"]
    assert run["recovery"] == "soft_reset_ok"


def test_lnx_exit_without_pid1_is_fail(tmp_path):
    con = h.boot_console().split(h.PID1_MARKER.encode())[0]
    b = h.make_linux_bundle(tmp_path, console=con)
    r, _ = run_linux(tmp_path, b, "mock", expect=1)
    assert r["host"]["outcome"] == "HANG" and "PID-1" in r["host"]["error"]


def test_lnx_cf_mode_must_match_spm_state(tmp_path):
    # linux_cf_disabled kernel that nevertheless turns SPM on
    b = h.make_linux_bundle(tmp_path, boot_mode="linux_cf_disabled", flags=h.MG_ENABLE_SPM)
    r, _ = run_linux(tmp_path, b, "mock", expect=1)
    assert r["host"]["outcome"] == "MODE_MISMATCH" and r["host"]["run"]["recovery"] == "soft_reset_ok"


def test_lnx_console_wraps_log_ring_without_loss(tmp_path):
    big = b"".join(b"[%12.6f] filler line %d\n" % (i / 1000, i) for i in range(40000)) + h.boot_console()
    assert len(big) > h.MM["MAILBOX_SIZE"]  # more text than the HBM log ring holds
    b = h.make_linux_bundle(tmp_path, console=big)
    r, con = run_linux(tmp_path, b, "mock", "--timeout-ms", "20000", expect=2)
    run = r["host"]["run"]
    assert run["console"]["pid1_seen"] and run["console"]["dropped"] == 0
    assert con.read_bytes() == big and run["console"]["bytes"] == len(big)


@pytest.mark.parametrize("mut,outcome", [
    ({"manifest_kw": {"boot_mode": "linux_bl"}}, "ABI_MISMATCH"),           # BL kernel on a CF profile manifest
    ({"tamper": "dtb"}, "HASH"),
    ({"tamper": "kernel"}, "HASH"),
    ({"manifest_kw": {"entry_pc": "0x80001000"}}, "MANIFEST"),
    ({"manifest_kw": {"opensbi_sha256": "0" * 64}}, "HASH"),
    ({"manifest_kw": {"dtb_sha256": "nothex"}}, "MANIFEST"),
    ({"manifest_kw": {"image_sha256": "a" * 64}}, "HASH"),
])
def test_lnx_bad_bundles_rejected(tmp_path, mut, outcome):
    b = h.make_linux_bundle(tmp_path, **mut)
    r, _ = run_linux(tmp_path, b, "mock", expect=1)
    assert r["host"]["outcome"] == outcome and r["host"].get("run") is None


def test_lnx_layout_violations(tmp_path):
    b = h.make_linux_bundle(tmp_path)
    m = json.loads(b.manifest_path.read_text())
    cases = []
    k = json.loads(json.dumps(m))
    k["segments"][1]["gpa"] = h.hx(h.MM["LINUX_KERNEL_BASE"] + 0x1000)  # Image must be 2 MiB aligned
    cases.append(k)
    k = json.loads(json.dumps(m))
    k["segments"] = [s for s in k["segments"] if s["name"] != "dtb"]  # missing DTB
    cases.append(k)
    k = json.loads(json.dumps(m))
    k["segments"][3]["gpa"] = h.hx(h.MM["LINUX_INITRAMFS_BASE"] + 0x100000)  # DTB outside LINUX_DTB
    cases.append(k)
    k = json.loads(json.dumps(m))
    del k["segments"][2]["file"]
    cases.append(k)
    for i, k in enumerate(cases):
        b.manifest_path.write_text(json.dumps(k))
        r, _ = run_linux(tmp_path, b, "mock", expect=1)
        assert r["host"]["outcome"] == "MANIFEST", (i, r["host"]["error"])


def test_lnx_load_only_publishes_addresses(tmp_path):
    b = h.make_linux_bundle(tmp_path)
    r = h.run("load", "--device", "mock", *b.args(), tmp_path=tmp_path, expect=2).r
    assert r["runtime_mode"] == "linux_guest" and r["host"]["guest"]["manifest_validated"]
    assert int(r["config"]["linux"]["dtb_gpa"], 16) == h.MM["LINUX_DTB_BASE"]
