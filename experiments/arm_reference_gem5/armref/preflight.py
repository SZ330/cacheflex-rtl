"""Host preflight for the 191-cell Arm reference rerun (BENCHMARK_PERF_SPEC.md section 4, BUILD_REPRO_SPEC.md 4).

Every probe records its exact commands, exit codes and full output in probe_logs/<probe>.log and either
passes or yields a blocker {reason, prerequisite, evidence, next_action}.  Nothing is installed or
downloaded here, and 3rdparty/cacheflex-ae is only read.  Tool locations (all optional overrides):

  ARMREF_HOME        root for provisioned tools / venv / work dirs   (default /data2/$USER/armref)
  ARMREF_TOOLS_DIR   AE-style tools dir: arm-gnu-toolchain-15.2.rel1-.../ and usr/bin/qemu-aarch64-static
  ARMREF_CROSS_TC    Arm GNU toolchain root (contains bin/aarch64-none-linux-gnu-g++)
  ARMREF_QEMU        qemu-aarch64-static 7.2.0 binary
  ARMREF_PYTHON      Python 3.11/3.12 interpreter (with development headers) for gem5
  ARMREF_VENV        venv with the pinned requirements.txt installed
  ARMREF_HOST_GCC_DIR  bin dir holding gcc/g++ 10-14 (default: newest /opt/rh/gcc-toolset-1[0-4])
  ARMREF_WORK_ROOT   out-of-tree staging/build root (must be on /data2 or under the git-ignored out/)
  ARMREF_NET_URLS    comma-separated URLs the network probe checks instead of the bootstrap download hosts
"""

import collections
import datetime
import getpass
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from . import paths

MIN_FREE_GIB = 20
MAX_JOBS = 8
ARM_TC_NAME = "arm-gnu-toolchain-15.2.rel1-x86_64-aarch64-none-linux-gnu"
CROSS_PREFIX = "aarch64-none-linux-gnu-"
CROSS_FLAGS = ["-O3", "-march=armv8.2-a+sve+fp16"]
QEMU_VERSION_RE = re.compile(r"^qemu-aarch64 version 7\.2\.0\b")
HOST_COMMANDS = ("make", "m4", "pkg-config", "wget", "tar", "xz", "sha256sum", "git")
GCC_TOOLSETS = tuple("/opt/rh/gcc-toolset-%d/root/usr/bin" % v for v in (14, 13, 12, 11, 10))
SVE_FP16_PROBE = r"""#include <arm_sve.h>
int main() {
  svbool_t pg = svptrue_b16();
  svfloat16_t a = svdup_n_f16((float16_t)1.0f);
  svfloat16_t b = svmla_f16_x(pg, a, a, a);
  return svaddv_f16(pg, b) > (float16_t)0.0f ? 0 : 1;
}
"""
CXX17_PROBE = "#include <optional>\nint main() { std::optional<int> v = 0; return *v; }\n"
PYPI_URL = "https://pypi.org/simple/"
NET_TIMEOUT_S = 10


def defaults(env=None) -> Dict[str, str]:
    env = os.environ if env is None else env
    try:
        user = getpass.getuser()
    except Exception:  # pragma: no cover - no passwd entry
        user = "user"
    home = env.get("ARMREF_HOME") or "/data2/%s/armref" % user
    return collections.OrderedDict([
        ("home", home),
        ("tools_dir", env.get("ARMREF_TOOLS_DIR") or os.path.join(home, "tools")),
        ("venv", env.get("ARMREF_VENV") or os.path.join(home, "venv")),
        ("work_root", env.get("ARMREF_WORK_ROOT") or os.path.join(home, "work")),
    ])


class ProbeLog:
    def __init__(self, probe_id: str):
        self.probe_id = probe_id
        self.lines: List[str] = []

    def note(self, text: str) -> None:
        self.lines.append(text)

    def run(self, argv: List[str], timeout: int = 120, env=None, cwd=None) -> Tuple[Optional[int], str, str]:
        self.lines.append("$ " + " ".join(argv))
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.lines.append("[error] %s" % e)
            return None, "", str(e)
        self.lines.append("[exit %d]" % p.returncode)
        if p.stdout:
            self.lines.append("[stdout]\n" + p.stdout.rstrip("\n"))
        if p.stderr:
            self.lines.append("[stderr]\n" + p.stderr.rstrip("\n"))
        return p.returncode, p.stdout, p.stderr

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def _probe(pid: str, requirement: str, ok: bool, found: Any, detail: str, log: ProbeLog,
           next_action: str) -> Dict[str, Any]:
    p = collections.OrderedDict([("id", pid), ("requirement", requirement), ("ok", bool(ok)), ("found", found),
                                 ("detail", detail), ("log", "probe_logs/%s.log" % pid), ("blocker", None)])
    if not ok:
        p["blocker"] = collections.OrderedDict([
            ("reason", "%s: %s" % (pid, detail)), ("prerequisite", requirement),
            ("evidence", "probe_logs/%s.log; preflight.json" % pid), ("next_action", next_action)])
    p["_log"] = log
    return p


def _version(log: ProbeLog, exe: str) -> Optional[str]:
    rc, out, _ = log.run([exe, "-dumpfullversion", "-dumpversion"])
    return out.strip().splitlines()[0] if rc == 0 and out.strip() else None


def _scratch() -> str:
    base = os.environ.get("TMPDIR") or "/data2"
    return tempfile.mkdtemp(prefix="armref-probe-", dir=base if os.path.isdir(base) else None)


def probe_platform(ctx) -> Dict[str, Any]:
    log = ProbeLog("host_platform")
    log.run(["uname", "-a"])
    if os.path.isfile("/etc/os-release"):
        log.note("[/etc/os-release]\n" + pathlib.Path("/etc/os-release").read_text(errors="replace").strip())
    sysname, machine = platform.system(), platform.machine()
    ok = sysname == "Linux" and machine == "x86_64"
    return _probe("host_platform", "x86-64 Linux host", ok, "%s %s" % (sysname, machine),
                  "%s/%s" % (sysname, machine), log, "Run on an x86-64 Linux host.")


def probe_ae(ctx) -> Dict[str, Any]:
    log = ProbeLog("ae_pin")
    pin, link = paths.source_lock_pin(), paths.gitlink(paths.AE_REL)
    head = paths.ae_head(ctx["ae_dir"])
    log.note("source_lock pin: %s\nparent gitlink: %s\nsubmodule HEAD: %s" % (pin, link, head))
    problems = []
    if head is None:
        problems.append("%s is not initialised" % paths.AE_REL)
    else:
        rc, out, _ = log.run(["git", "-C", str(ctx["ae_dir"]), "status", "--porcelain", "--untracked-files=all"])
        if rc != 0 or out.strip():
            problems.append("read-only submodule working tree is not clean")
        log.run(["git", "-C", str(ctx["ae_dir"]), "status", "--porcelain", "--ignored"])
        if head != pin:
            problems.append("HEAD %s != source_lock pin %s" % (head, pin))
    if link != pin:
        problems.append("parent gitlink %s != source_lock pin %s" % (link, pin))
    return _probe("ae_pin", "3rdparty/cacheflex-ae checked out, clean and at the pinned SHA %s" % pin,
                  not problems, head, "; ".join(problems) or "pinned and clean", log,
                  "git submodule update --init 3rdparty/cacheflex-ae && git -C 3rdparty/cacheflex-ae checkout %s "
                  "(never edit the submodule; it is read-only)" % pin)


_PY_INFO = ("import json,sys,sysconfig;print(json.dumps({'version':list(sys.version_info[:3]),"
            "'executable':sys.executable,'include':sysconfig.get_paths().get('include'),"
            "'libdir':sysconfig.get_config_var('LIBDIR'),'ldlibrary':sysconfig.get_config_var('LDLIBRARY'),"
            "'shared':sysconfig.get_config_var('Py_ENABLE_SHARED')}))")


def _py_info(log: ProbeLog, exe: str) -> Optional[Dict[str, Any]]:
    rc, out, _ = log.run([exe, "-I", "-c", _PY_INFO])
    if rc != 0:
        return None
    try:
        return json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def probe_python(ctx) -> Dict[str, Any]:
    log = ProbeLog("python")
    env = ctx["env"]
    if env.get("ARMREF_PYTHON"):
        cands = [env["ARMREF_PYTHON"]]
    else:
        cands = []
        for n in ("python3.12", "python3.11", "python3"):
            w = shutil.which(n, path=env.get("PATH"))
            if w and w not in cands:
                cands.append(w)
        for p in ("/usr/bin/python3.12", "/usr/bin/python3.11"):
            if os.path.exists(p) and p not in cands:
                cands.append(p)
    chosen, seen = None, []
    for exe in cands:
        info = _py_info(log, exe)
        if not info:
            continue
        seen.append("%s=%s" % (exe, ".".join(map(str, info["version"]))))
        if chosen is None and tuple(info["version"][:2]) in ((3, 11), (3, 12)):
            chosen = dict(info, path=exe)
    ctx["python"] = chosen
    detail = ("selected %s (%s)" % (chosen["path"], ".".join(map(str, chosen["version"])))
              if chosen else "no Python 3.11/3.12 interpreter (found: %s)" % (", ".join(seen) or "none"))
    return _probe("python", "Python 3.11 or 3.12", chosen is not None, seen, detail, log,
                  "Install Python 3.11 or 3.12 (RHEL 8: sudo dnf install -y python3.11 python3.11-devel) or set "
                  "ARMREF_PYTHON to such an interpreter.")


def probe_python_dev(ctx) -> Dict[str, Any]:
    log = ProbeLog("python_dev")
    py = ctx.get("python")
    problems = []
    if not py:
        problems.append("no Python 3.11/3.12 selected")
    else:
        mm = "%d.%d" % tuple(py["version"][:2])
        header = os.path.join(py["include"] or "", "Python.h")
        lib = os.path.join(py["libdir"] or "", py["ldlibrary"] or "")
        cfg = shutil.which("python%s-config" % mm, path=os.path.dirname(py["path"]) + os.pathsep + ctx["env"].get("PATH", ""))
        log.note("Python.h: %s exists=%s\nlibpython: %s exists=%s\npython%s-config: %s"
                 % (header, os.path.isfile(header), lib, os.path.isfile(lib), mm, cfg))
        rc, _, _ = log.run([py["path"], "-I", "-c", "import venv, ensurepip"])
        if not os.path.isfile(header):
            problems.append("Python.h missing (%s)" % header)
        if not (py["ldlibrary"] and os.path.isfile(lib) and lib.endswith(".so")):
            problems.append("shared libpython development link missing (%s)" % lib)
        if not cfg:
            problems.append("python%s-config missing" % mm)
        if rc != 0:
            problems.append("venv/ensurepip not importable")
        ctx["python_config"] = cfg
    return _probe("python_dev", "Python 3.11/3.12 development headers, libpython and venv (gem5 embeds Python)",
                  not problems, py["path"] if py else None, "; ".join(problems) or "headers, libpython, config, venv ok",
                  log, "Install the development package of the selected interpreter (RHEL 8: sudo dnf install -y "
                  "python3.11-devel) or point ARMREF_PYTHON at a 3.11/3.12 build with Python.h and libpython.")


def _requirements(ae_sha: str, ae_dir) -> List[Tuple[str, str]]:
    text = paths.ae_blob("requirements.txt", ae_sha, ae_dir).decode("utf-8")
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            name, _, ver = line.partition("==")
            out.append((name.strip(), ver.strip()))
    return out


def probe_requirements(ctx) -> Dict[str, Any]:
    log = ProbeLog("python_requirements")
    venv_py = os.path.join(ctx["venv"], "bin", "python3")
    py = venv_py if os.path.isfile(venv_py) else (ctx["python"] or {}).get("path")
    reqs = _requirements(ctx["ae_sha"], ctx["ae_dir"])
    log.note("venv: %s (exists=%s)\ninterpreter: %s\npinned: %s" % (ctx["venv"], os.path.isfile(venv_py), py, reqs))
    problems, found = [], {}
    if not py:
        problems.append("no interpreter to inspect")
    else:
        info = _py_info(log, py)
        if not info or tuple(info["version"][:2]) not in ((3, 11), (3, 12)):
            problems.append("%s is not Python 3.11/3.12" % py)
        code = ("import json,sys,importlib.metadata as m\nout={}\nfor n in sys.argv[1:]:\n"
                " try: out[n]=m.version(n)\n except Exception: out[n]=None\nprint(json.dumps(out))")
        rc, out, _ = log.run([py, "-I", "-c", code] + [n for n, _ in reqs])
        try:
            found = json.loads(out.strip().splitlines()[-1]) if rc == 0 else {}
        except (ValueError, IndexError):
            found = {}
        bad = ["%s==%s (found %s)" % (n, v, found.get(n)) for n, v in reqs if found.get(n) != v]
        if bad:
            problems.append("pinned requirements not satisfied: " + ", ".join(bad))
    ctx["venv_python"] = py if not problems else None
    return _probe("python_requirements", "pinned 3rdparty/cacheflex-ae requirements.txt (scons 4.10.1, numpy, "
                  "matplotlib, ...) in a Python 3.11/3.12 environment", not problems, found,
                  "; ".join(problems) or "all pins satisfied by %s" % py, log,
                  "%s -m venv %s && %s/bin/python -m pip install -r 3rdparty/cacheflex-ae/requirements.txt "
                  "(needs PyPI or a wheelhouse), then rerun with ARMREF_VENV=%s"
                  % ((ctx.get("python") or {}).get("path", "python3.11"), ctx["venv"], ctx["venv"], ctx["venv"]))


def probe_host_gcc(ctx) -> Dict[str, Any]:
    log = ProbeLog("host_gcc")
    env = ctx["env"]
    dirs = [env["ARMREF_HOST_GCC_DIR"]] if env.get("ARMREF_HOST_GCC_DIR") else list(GCC_TOOLSETS)
    if not env.get("ARMREF_HOST_GCC_DIR"):
        g = shutil.which("gcc", path=env.get("PATH"))
        if g:
            dirs.append(os.path.dirname(g))
    chosen, seen = None, []
    for d in dirs:
        gcc, gxx = os.path.join(d, "gcc"), os.path.join(d, "g++")
        if not (os.path.isfile(gcc) and os.path.isfile(gxx)):
            continue
        ver = _version(log, gxx)
        seen.append("%s=%s" % (d, ver))
        try:
            major = int((ver or "0").split(".")[0])
        except ValueError:
            major = 0
        if 10 <= major <= 14:
            chosen = {"dir": d, "gcc": gcc, "gxx": gxx, "version": ver}
            break
    compiled = False
    if chosen:
        scratch = _scratch()
        try:
            src = os.path.join(scratch, "probe.cc")
            pathlib.Path(src).write_text(CXX17_PROBE)
            rc, _, _ = log.run([chosen["gxx"], "-std=c++17", "-O2", src, "-o", os.path.join(scratch, "probe")])
            compiled = rc == 0
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    ctx["host_gcc"] = chosen if compiled else None
    detail = ("gcc/g++ %s in %s" % (chosen["version"], chosen["dir"]) if chosen and compiled else
              "g++ %s failed a C++17 compile" % chosen["version"] if chosen else
              "no GCC 10-14 found (%s)" % (", ".join(seen) or "none"))
    return _probe("host_gcc", "host GCC/G++ 10-14 (gem5 build)", bool(chosen and compiled), seen, detail, log,
                  "module load gcc/gcc14 (or install gcc-toolset-14) or set ARMREF_HOST_GCC_DIR to a GCC 10-14 bin dir.")


def _setup_tools_cmd(ctx) -> Tuple[str, str]:
    """(command, tools dir it fills): the artifact's own hash-verified installer, redirected out of the
    read-only submodule (it writes $CACHEFLEX_ROOT/tools).  setup_tools.sh refuses any python3 other than
    3.11/3.12, so the provisioned venv goes first on PATH."""
    root = os.path.dirname(os.path.abspath(ctx["tools_dir"]))
    return ("mkdir -p %s && PATH=%s/bin:$PATH CACHEFLEX_ROOT=%s bash 3rdparty/cacheflex-ae/scripts/setup_tools.sh"
            % (root, ctx["venv"], root), os.path.join(root, "tools"))


def probe_cross_gcc(ctx) -> Dict[str, Any]:
    log = ProbeLog("aarch64_gcc")
    env = ctx["env"]
    roots = []
    if env.get("ARMREF_CROSS_TC"):
        roots.append(env["ARMREF_CROSS_TC"])
    roots.append(os.path.join(ctx["tools_dir"], ARM_TC_NAME))
    w = shutil.which(CROSS_PREFIX + "g++", path=env.get("PATH"))
    if w:
        roots.append(os.path.dirname(os.path.dirname(os.path.realpath(w))))
    chosen, seen = None, []
    for root in roots:
        gxx = os.path.join(root, "bin", CROSS_PREFIX + "g++")
        log.note("candidate %s exists=%s" % (gxx, os.path.isfile(gxx)))
        if not os.path.isfile(gxx):
            continue
        ver = _version(log, gxx)
        seen.append("%s=%s" % (gxx, ver))
        if ver and (ver == "15.2" or ver.startswith("15.2.")):
            chosen = {"root": root, "gxx": gxx, "version": ver}
            break
    for other in ("aarch64-linux-gnu-g++", "aarch64-linux-gnu-gcc"):
        o = shutil.which(other, path=env.get("PATH"))
        if o:
            ver = _version(log, o)
            seen.append("%s=%s (rejected: not the %s 15.2 toolchain)" % (o, ver, CROSS_PREFIX.rstrip("-")))
    compiled = False
    if chosen:
        scratch = _scratch()
        try:
            src = os.path.join(scratch, "sve_fp16.cc")
            pathlib.Path(src).write_text(SVE_FP16_PROBE)
            rc, _, _ = log.run([chosen["gxx"]] + CROSS_FLAGS + [src, "-o", os.path.join(scratch, "sve_fp16")])
            compiled = rc == 0
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    ctx["cross_tc"] = chosen if compiled else None
    detail = ("%s %s compiles+links SVE/FP16 with %s" % (chosen["gxx"], chosen["version"], " ".join(CROSS_FLAGS))
              if chosen and compiled else
              "%s %s cannot compile+link SVE/FP16 with %s" % (chosen["gxx"], chosen["version"], " ".join(CROSS_FLAGS))
              if chosen else "Arm GNU Toolchain 15.2.rel1 (%sg++ 15.2) not found; seen: %s"
              % (CROSS_PREFIX, "; ".join(seen) or "none"))
    cmd, filled = _setup_tools_cmd(ctx)
    return _probe("aarch64_gcc", "AArch64 GCC 15.2 (%s, %s) with -O3 -march=armv8.2-a+sve+fp16"
                  % (ARM_TC_NAME, CROSS_PREFIX + "g++"), bool(chosen and compiled), seen, detail, log,
                  "%s (hash-verified Arm GNU Toolchain 15.2.rel1 + QEMU 7.2.0 into %s; needs internet; the "
                  "read-only submodule is not written), then rerun with ARMREF_TOOLS_DIR=%s" % (cmd, filled, filled))


def _pinned_qemu_sha(ctx) -> Optional[str]:
    text = paths.ae_blob("scripts/setup_tools.sh", ctx["ae_sha"], ctx["ae_dir"]).decode("utf-8", "replace")
    m = re.search(r'^QEMU_SHA256="([0-9a-f]{64})"', text, re.M)
    return m.group(1) if m else None


def probe_qemu(ctx) -> Dict[str, Any]:
    log = ProbeLog("qemu")
    env = ctx["env"]
    cands = []
    if env.get("ARMREF_QEMU"):
        cands.append(env["ARMREF_QEMU"])
    cands.append(os.path.join(ctx["tools_dir"], "usr", "bin", "qemu-aarch64-static"))
    for n in ("qemu-aarch64-static", "qemu-aarch64"):
        w = shutil.which(n, path=env.get("PATH"))
        if w:
            cands.append(w)
    pinned = _pinned_qemu_sha(ctx)
    chosen, seen = None, []
    for q in cands:
        log.note("candidate %s exists=%s" % (q, os.path.isfile(q)))
        if not os.path.isfile(q):
            continue
        rc, out, _ = log.run([q, "--version"])
        first = out.strip().splitlines()[0] if rc == 0 and out.strip() else ""
        seen.append("%s: %s" % (q, first or "unusable"))
        if QEMU_VERSION_RE.match(first):
            sha = paths.sha256_file(q)
            log.note("sha256 %s (artifact pin %s, match=%s)" % (sha, pinned, sha == pinned))
            chosen = {"path": q, "version": first, "sha256": sha, "matches_artifact_pin": sha == pinned}
            break
    ctx["qemu"] = chosen
    detail = ("%s (%s; sha256 matches artifact pin: %s)" % (chosen["path"], chosen["version"], chosen["matches_artifact_pin"])
              if chosen else "qemu-aarch64(-static) 7.2.0 not found; seen: %s" % ("; ".join(seen) or "none"))
    cmd, filled = _setup_tools_cmd(ctx)
    return _probe("qemu", "QEMU 7.2.0 user-mode qemu-aarch64-static", chosen is not None, seen, detail, log,
                  "%s (installs the pinned qemu-aarch64-static v7.2.0-1, sha256 %s, into %s/usr/bin), then rerun "
                  "with ARMREF_TOOLS_DIR=%s" % (cmd, pinned, filled, filled))


def _download_hosts(ctx) -> List[str]:
    """Hosts the pinned setup_tools.sh downloads the Arm toolchain and QEMU from."""
    text = paths.ae_blob("scripts/setup_tools.sh", ctx["ae_sha"], ctx["ae_dir"]).decode("utf-8", "replace")
    return ["%s/" % m for m in re.findall(r'^(?:ARM_TC|QEMU)_URL="(https://[^/"$]+)/', text, re.M)]


def _reach(url: str, env) -> Tuple[bool, str]:
    """A server answering at all (any HTTP status) proves network access; no answer does not.  Proxies come
    from the probe environment (*_proxy / no_proxy, lowercase winning as in urllib), not this process's."""
    proxies = {k[:-6].lower(): v for k, v in sorted(env.items(), key=lambda kv: kv[0].islower())
               if v and k.lower().endswith("_proxy")}
    if urllib.request.proxy_bypass_environment(urllib.parse.urlsplit(url).hostname or "", proxies):
        proxies = {}
    proxies.pop("no", None)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies))
    try:
        with opener.open(urllib.request.Request(url, method="HEAD"), timeout=NET_TIMEOUT_S) as r:
            return True, "HTTP %d" % r.status
    except urllib.error.HTTPError as e:
        return True, "HTTP %d" % e.code
    except (urllib.error.URLError, OSError, ValueError) as e:
        return False, "unreachable: %s" % getattr(e, "reason", e)


def probe_network(ctx) -> Dict[str, Any]:
    """Network access, required only while bootstrapping (pip from PyPI, setup_tools.sh downloads)."""
    log = ProbeLog("network")
    urls: List[str] = []
    if not ctx.get("venv_python"):
        urls.append(PYPI_URL)
    if not (ctx.get("cross_tc") and ctx.get("qemu")):
        urls.extend(_download_hosts(ctx))
    override = [u.strip() for u in ctx["env"].get("ARMREF_NET_URLS", "").split(",") if u.strip()]
    if urls and override:
        log.note("ARMREF_NET_URLS overrides %s" % urls)
        urls = override
    found, down = collections.OrderedDict(), []
    for url in urls:
        ok, detail = _reach(url, ctx["env"])
        log.note("HEAD %s -> %s" % (url, detail))
        found[url] = detail
        if not ok:
            down.append(url)
    if not urls:
        log.note("pinned requirements, Arm GNU Toolchain 15.2 and QEMU 7.2.0 are provisioned; nothing to download")
    hosts = ", ".join(urllib.parse.urlsplit(u).netloc or u for u in down)
    detail = ("not needed (nothing to bootstrap)" if not urls else
              "cannot reach %s" % ", ".join(down) if down else "reachable: %s" % ", ".join(urls))
    return _probe("network", "network access for bootstrapping (pip install -r requirements.txt from PyPI; "
                  "setup_tools.sh downloads); not needed once everything is provisioned", not down, found, detail, log,
                  "Allow outbound HTTPS (or export https_proxy) to %s, or provision offline: copy a tools dir made by "
                  "setup_tools.sh on a networked host to ARMREF_TOOLS_DIR and pip install --no-index --find-links "
                  "<wheelhouse> -r 3rdparty/cacheflex-ae/requirements.txt into ARMREF_VENV." % (hosts or "the hosts above"))


def probe_build_tools(ctx) -> Dict[str, Any]:
    log = ProbeLog("gem5_build_deps")
    env = ctx["env"]
    missing = []
    for c in HOST_COMMANDS:
        w = shutil.which(c, path=env.get("PATH"))
        log.note("%s: %s" % (c, w))
        if not w:
            missing.append(c)
    zlib = os.path.isfile("/usr/include/zlib.h")
    if not zlib and shutil.which("pkg-config", path=env.get("PATH")):
        rc, _, _ = log.run(["pkg-config", "--exists", "zlib"])
        zlib = rc == 0
    log.note("zlib headers: %s" % zlib)
    if not zlib:
        missing.append("zlib development headers")
    return _probe("gem5_build_deps", "gem5 build/host deps per SETUP.md: %s, zlib headers (scons comes from the "
                  "pinned requirements)" % ", ".join(HOST_COMMANDS), not missing, missing,
                  "missing: " + ", ".join(missing) if missing else "all present", log,
                  "Install the missing host packages (RHEL 8: sudo dnf install -y make m4 pkgconf-pkg-config wget "
                  "tar xz coreutils git zlib-devel).")


def probe_disk(ctx) -> Dict[str, Any]:
    log = ProbeLog("disk")
    work = os.path.abspath(ctx["work_root"])
    tmp = ctx["env"].get("TMPDIR", "")
    out_dir = str(paths.REPO_ROOT / "out")
    allowed = work.startswith("/data2/") or work == out_dir or work.startswith(out_dir + os.sep)
    probe = work
    while not os.path.isdir(probe) and probe != os.path.dirname(probe):
        probe = os.path.dirname(probe)
    usage = shutil.disk_usage(probe)
    free = usage.free / float(1 << 30)
    log.note("work_root %s (existing ancestor %s)\nfree %.1f GiB / total %.1f GiB\nTMPDIR=%s"
             % (work, probe, free, usage.total / float(1 << 30), tmp))
    log.run(["df", "-h", probe])
    problems = []
    if not allowed:
        problems.append("work root %s is neither on /data2 nor under the git-ignored out/" % work)
    if free < MIN_FREE_GIB:
        problems.append("only %.1f GiB free (need >= %d GiB)" % (free, MIN_FREE_GIB))
    if not tmp or tmp == "/tmp" or tmp.startswith("/tmp/"):
        problems.append("TMPDIR %r must be on /data2, not /tmp" % tmp)
    return _probe("disk", ">= %d GiB free for the out-of-tree work root on /data2; TMPDIR on /data2" % MIN_FREE_GIB,
                  not problems, round(free, 1), "; ".join(problems) or "%.1f GiB free at %s" % (free, probe), log,
                  "Set ARMREF_WORK_ROOT to a /data2 directory with >= %d GiB free and export TMPDIR=/data2/$USER/tmp."
                  % MIN_FREE_GIB)


def probe_jobs(ctx) -> Dict[str, Any]:
    log = ProbeLog("parallelism")
    jobs = ctx["jobs"]
    log.note("requested jobs: %r (server-safety cap %d; run_all.sh -j 8)" % (jobs, MAX_JOBS))
    ok = isinstance(jobs, int) and 1 <= jobs <= MAX_JOBS
    return _probe("parallelism", "build and run_all.sh parallelism capped at -j%d" % MAX_JOBS, ok, jobs,
                  "jobs=%r" % jobs, log, "Pass --jobs 8 (never more).")


PROBES = (("host_platform", probe_platform), ("ae_pin", probe_ae), ("python", probe_python),
          ("python_dev", probe_python_dev), ("python_requirements", probe_requirements), ("host_gcc", probe_host_gcc),
          ("aarch64_gcc", probe_cross_gcc), ("qemu", probe_qemu), ("network", probe_network),
          ("gem5_build_deps", probe_build_tools),
          ("disk", probe_disk), ("parallelism", probe_jobs))


def run_preflight(probe_dir: pathlib.Path, jobs: int = MAX_JOBS, env=None, ae_dir=None) -> Dict[str, Any]:
    """Run every probe, write probe_dir/<id>.log, return the preflight record (ok iff no blockers)."""
    env = dict(os.environ if env is None else env)
    ctx: Dict[str, Any] = dict(defaults(env), env=env, jobs=jobs, ae_dir=paths.AE_DIR if ae_dir is None else ae_dir,
                               ae_sha=paths.source_lock_pin())
    probe_dir = pathlib.Path(probe_dir)
    probe_dir.mkdir(parents=True, exist_ok=True)
    probes = []
    for pid, fn in PROBES:
        try:
            p = fn(ctx)
        except Exception as e:  # a crashing probe is a blocker, never a pass
            log = ProbeLog(pid)
            log.note("[exception] %r" % e)
            p = _probe(pid, "probe %s completes" % pid, False, None, "probe raised %r" % e, log,
                       "Fix the probe failure shown in probe_logs/%s.log and rerun." % pid)
        (probe_dir / ("%s.log" % p["id"])).write_text(p.pop("_log").text(), encoding="utf-8")
        probes.append(p)
    blockers = [p["blocker"] for p in probes if p["blocker"]]
    selected = collections.OrderedDict([
        ("python", (ctx.get("python") or {}).get("path")), ("python_config", ctx.get("python_config")),
        ("venv_python", ctx.get("venv_python")), ("host_gcc", ctx.get("host_gcc")),
        ("cross_tc", ctx.get("cross_tc")), ("qemu", ctx.get("qemu"))])
    return collections.OrderedDict([
        ("schema", "armref-preflight/1"),
        ("timestamp_utc", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("host", " ".join(platform.uname())), ("jobs", jobs),
        ("locations", defaults(env)), ("ae_sha", ctx["ae_sha"]), ("ok", not blockers),
        ("probes", probes), ("blockers", blockers), ("selected", selected)])
