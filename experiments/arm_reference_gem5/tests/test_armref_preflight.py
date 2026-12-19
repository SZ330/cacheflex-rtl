"""Host preflight probes: real-host shape, fake toolchains for accept/reject, fail-closed locations."""

import functools
import http.server
import os
import stat
import threading

import pytest

from armref_testlib import blocked_env, closed_url, manifest, needs_ae  # noqa: F401 (pytest fixtures)
from armref import paths, preflight


def _exe(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _ctx(tmp_path, **env):
    """Probe context isolated from any toolchain provisioned on the host (negative cases stay deterministic)."""
    base = {"PATH": "/usr/bin:/bin", "TMPDIR": os.environ.get("TMPDIR") or "/data2",
            "ARMREF_HOME": str(tmp_path / "armref-home"), "ARMREF_TOOLS_DIR": str(tmp_path / "no-tools")}
    base.update(env)
    return dict(preflight.defaults(base), env=base, jobs=8, ae_dir=paths.AE_DIR, ae_sha=paths.source_lock_pin())


def _fake_cross(root, version, compiles=True):
    _exe(root / "bin" / "aarch64-none-linux-gnu-g++",
         'case "$1" in -dumpfullversion) echo %s; exit 0;; esac\n'
         'out=""; while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done\n'
         '%s\n' % (version, 'touch "$out"; exit 0' if compiles else 'echo "error: sve unsupported" >&2; exit 1'))
    return root


@needs_ae
def test_real_host_preflight_is_well_formed(tmp_path):
    pre = preflight.run_preflight(tmp_path / "probe_logs", jobs=8)
    ids = [p["id"] for p in pre["probes"]]
    assert ids == [pid for pid, _ in preflight.PROBES]
    assert pre["ok"] is (not pre["blockers"]) is all(p["ok"] for p in pre["probes"])
    for p in pre["probes"]:
        log = tmp_path / p["log"]
        assert log.is_file() and log.stat().st_size > 0
        if not p["ok"]:
            assert all(p["blocker"][k] for k in ("reason", "prerequisite", "evidence", "next_action"))
    by_id = {p["id"]: p for p in pre["probes"]}
    assert by_id["ae_pin"]["ok"], by_id["ae_pin"]["detail"]
    assert by_id["parallelism"]["ok"]


@needs_ae
def test_blocked_env_is_blocked_on_any_host(tmp_path):
    pre = preflight.run_preflight(tmp_path / "logs", jobs=8, env=blocked_env(tmp_path))
    assert not pre["ok"]
    ids = {b["reason"].split(":", 1)[0] for b in pre["blockers"]}
    assert {"python", "aarch64_gcc", "qemu", "network"} <= ids


@needs_ae
def test_cross_compiler_accepts_only_15_2_that_builds_sve_fp16(tmp_path):
    tc = _fake_cross(tmp_path / "tc", "15.2.1")
    p = preflight.probe_cross_gcc(_ctx(tmp_path, ARMREF_CROSS_TC=str(tc)))
    assert p["ok"], p["detail"]
    assert "-march=armv8.2-a+sve+fp16" in p["_log"].text()
    old = _fake_cross(tmp_path / "old", "12.1.1")
    p = preflight.probe_cross_gcc(_ctx(tmp_path, ARMREF_CROSS_TC=str(old)))
    assert not p["ok"] and "15.2" in p["blocker"]["prerequisite"]
    assert "setup_tools.sh" in p["blocker"]["next_action"] and "CACHEFLEX_ROOT=" in p["blocker"]["next_action"]
    broken = _fake_cross(tmp_path / "broken", "15.2.0", compiles=False)
    p = preflight.probe_cross_gcc(_ctx(tmp_path, ARMREF_CROSS_TC=str(broken)))
    assert not p["ok"] and "cannot compile" in p["detail"]


@needs_ae
def test_tools_dir_layout_is_discovered(tmp_path):
    tools = tmp_path / "home" / "tools"
    _fake_cross(tools / preflight.ARM_TC_NAME, "15.2.1")
    _exe(tools / "usr" / "bin" / "qemu-aarch64-static", 'echo "qemu-aarch64 version 7.2.0"\n')
    ctx = _ctx(tmp_path, ARMREF_TOOLS_DIR=str(tools))
    assert preflight.probe_cross_gcc(ctx)["ok"]
    q = preflight.probe_qemu(ctx)
    assert q["ok"] and q["found"] and ctx["qemu"]["matches_artifact_pin"] is False


@needs_ae
@pytest.mark.parametrize("line, ok", [("qemu-aarch64 version 7.2.0", True),
                                      ("qemu-aarch64 version 7.2.0 (Debian 1:7.2+dfsg-7)", True),
                                      ("qemu-aarch64 version 6.2.0", False),
                                      ("qemu-aarch64 version 7.2.10", False),
                                      ("qemu-x86_64 version 7.2.0", False)])
def test_qemu_version_gate(tmp_path, line, ok):
    q = _exe(tmp_path / "qemu-aarch64-static", 'echo "%s"\n' % line)
    p = preflight.probe_qemu(_ctx(tmp_path, ARMREF_QEMU=str(q), ARMREF_TOOLS_DIR=str(tmp_path / "none")))
    assert p["ok"] is ok, p["detail"]


def test_python_probe_rejects_wrong_versions(tmp_path):
    fake = _exe(tmp_path / "python3", "echo '{\"version\": [3, 10, 13], \"executable\": \"x\", \"include\": \"/x\", "
                                      "\"libdir\": \"/x\", \"ldlibrary\": \"libpython3.10.so\", \"shared\": 1}'\n")
    ctx = _ctx(tmp_path, ARMREF_PYTHON=str(fake))
    p = preflight.probe_python(ctx)
    assert not p["ok"] and ctx["python"] is None and "3.11" in p["blocker"]["prerequisite"]
    dev = preflight.probe_python_dev(ctx)
    assert not dev["ok"]


def test_disk_jobs_and_tmpdir_guards(tmp_path):
    ctx = _ctx(tmp_path, ARMREF_WORK_ROOT="/tmp/armref-work")
    p = preflight.probe_disk(ctx)
    assert not p["ok"] and "/data2" in p["detail"]
    ctx = _ctx(tmp_path, ARMREF_WORK_ROOT=str(paths.REPO_ROOT / "out" / "armref-work"), TMPDIR="/tmp")
    p = preflight.probe_disk(ctx)
    assert not p["ok"] and "TMPDIR" in p["detail"]
    for jobs, ok in ((8, True), (1, True), (0, False), (16, False)):
        ctx = _ctx(tmp_path)
        ctx["jobs"] = jobs
        assert preflight.probe_jobs(ctx)["ok"] is ok


def test_build_deps_probe_reports_missing_commands(tmp_path):
    p = preflight.probe_build_tools(_ctx(tmp_path, PATH=str(tmp_path / "empty-bin")))
    assert not p["ok"] and "make" in p["detail"] and "m4" in p["detail"]


@needs_ae
def test_network_hosts_are_the_pinned_setup_tools_downloads(tmp_path):
    assert preflight._download_hosts(_ctx(tmp_path)) == ["https://developer.arm.com/", "https://github.com/"]


def test_network_probe_is_skipped_when_nothing_needs_bootstrapping(tmp_path):
    ctx = _ctx(tmp_path, ARMREF_NET_URLS=closed_url())
    ctx.update(venv_python="/x/venv/bin/python3", cross_tc={"gxx": "g++"}, qemu={"path": "q"})
    p = preflight.probe_network(ctx)
    assert p["ok"] and p["found"] == {} and "not needed" in p["detail"]


@pytest.fixture()
def local_http(tmp_path):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield "http://127.0.0.1:%d/" % srv.server_address[1]
    finally:
        srv.shutdown()
        srv.server_close()


def test_network_probe_accepts_any_http_answer(tmp_path, local_http):
    missing = local_http + "no-such-file"
    p = preflight.probe_network(_ctx(tmp_path, ARMREF_NET_URLS="%s,%s" % (local_http, missing)))
    assert p["ok"], p["detail"]
    assert p["found"] == {local_http: "HTTP 200", missing: "HTTP 404"}
    assert "HEAD %s -> HTTP 200" % local_http in p["_log"].text()


def test_network_probe_uses_the_probe_environment_proxies(tmp_path, local_http):
    dead_proxy = closed_url()
    p = preflight.probe_network(_ctx(tmp_path, ARMREF_NET_URLS=local_http, http_proxy=dead_proxy))
    assert not p["ok"], "a dead proxy from the probe environment must be used, not bypassed"
    p = preflight.probe_network(_ctx(tmp_path, ARMREF_NET_URLS=local_http, http_proxy=dead_proxy, no_proxy="127.0.0.1"))
    assert p["ok"], p["detail"]


def test_network_probe_fails_closed_when_bootstrap_hosts_are_unreachable(tmp_path):
    url = closed_url()
    ctx = _ctx(tmp_path, ARMREF_NET_URLS=url)
    ctx.update(venv_python=None, cross_tc=None, qemu=None)
    p = preflight.probe_network(ctx)
    assert not p["ok"] and p["found"][url].startswith("unreachable")
    assert "cannot reach " + url in p["blocker"]["reason"]
    assert "127.0.0.1" in p["blocker"]["next_action"] and "--find-links" in p["blocker"]["next_action"]


@needs_ae
def test_requirements_are_the_pinned_list(manifest):
    reqs = dict(preflight._requirements(manifest["cacheflex_ae"]["sha"], paths.AE_DIR))
    assert reqs["scons"] == "4.10.1" and reqs["numpy"] == "2.4.4" and reqs["matplotlib"] == "3.11.0"
