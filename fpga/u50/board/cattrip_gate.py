"""Pin J18 (HBM_CATTRIP_LS) before a load: the rules of U50_FPGA_HOST_SPEC.md section 1 (BOARD-007..010) for Flow A.

Two things must cover the SHA-256 of an .xclbin before board_session.py loads it:
  * the audit record of scripts/audit_link_cattrip.py about the design inside it (`covered`);
  * the U50-B03 attestation: a person compared that audit with the UG1371 master XDC installed on the board host (`attested`).

The audit script, make_bundle.py, the receipts and the board runner all use this file, so there is one set of rules.  The runner
judges the recorded facts again; it does not rely on a stored verdict.  Python 3.6, standard library only.
"""
import hashlib
import json
import re
from collections import OrderedDict
from pathlib import Path

PIN, BANK, SLR, IOSTANDARD, PORT = "J18", "68", "SLR1", "LVCMOS18", "HBM_CATTRIP_LS"
UNSET = ("", "NONE")
PULLS = UNSET + ("PULLDOWN",)            # everything else is rejected: PULLUP, KEEPER and any value not known here
AUDIT_SCHEMA, ATTEST_SCHEMA = "u50-link-cattrip/2", "u50-b03-attestation/1"
AUDIT_FILE = "evidence/link_cattrip.json"            # in the bundle
SHA = re.compile(r"[0-9a-f]{64}")
FILE_CHECKS = ("the_xclbin_is_the_one_that_was_linked", "no_link_input_constrains_the_pin")


def digest(path):
    h = hashlib.sha256()
    with open(str(path), "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# ---- the routed design of a link ------------------------------------------------------------------------------------------
def under(cell, tops):
    return any(cell == t or cell.startswith(t + "/") for t in tops)


def always_enabled(buf):
    """An output buffer that can never float.  OBUF has no enable; the T pin of an OBUFT must be tied to 'drive' (T = 0)."""
    ts = buf.get("tristate_pins")
    if buf.get("ref") == "OBUF":
        return ts == []
    if buf.get("ref") == "OBUFT":
        return bool(ts) and all(t.get("net_type") == ("POWER" if t.get("inverted") else "GROUND") for t in ts)
    return False


def judge(f):
    """The checks of the Flow A bullet on the facts that tcl/audit_link_cattrip.tcl read; a missing fact is a failed check."""
    kernel, dynamic = f.get("kernel_cell") or "", f.get("reconfigurable_cells") or []
    drv = [d.split(" ", 1) for d in f.get("pad_drivers") or []]
    bufs = f.get("pad_buffers") or []
    hbm = f.get("hbm_output_pins") or []
    pull = f.get("pulltype")
    return OrderedDict([
        ("one_output_port_on_j18", f.get("ports_on_pin") == 1 and f.get("package_pin") == PIN and f.get("direction") == "OUT"),
        ("lvcmos18_in_bank_68_of_slr1",
         f.get("iostandard") == IOSTANDARD and str(f.get("bank")) == BANK and f.get("slr") == SLR),
        ("pull_is_pulldown_or_unset", isinstance(pull, str) and pull.upper() in PULLS),
        ("one_output_buffer_always_drives_the_pad", len(bufs) == 1 and always_enabled(bufs[0])),
        ("one_register_of_the_static_shell_drives_it",
         len(drv) == 1 and drv[0][0].startswith("FD") and bool(dynamic) and under(kernel, dynamic)
         and not under(drv[0][-1], dynamic + [kernel])),
        ("the_register_samples_hbm_cattrip", bool(hbm) and all(p.rsplit("/", 1)[-1].startswith("CATTRIP") for p in hbm)),
        ("no_cell_of_the_kernel_on_the_way", bool(kernel) and bool(f.get("cells_traced")) and f.get("cells_in_kernel") == [])])


def covered(record):
    """{xclbin sha256: audit entry} of the links that pass, judged again from the recorded facts."""
    out = OrderedDict()
    if record.get("schema") != AUDIT_SCHEMA:
        return out
    links = record.get("links") or []
    seen = [e.get("xclbin_sha256") for e in links]
    for e in links:
        sha, checks = e.get("xclbin_sha256") or "", e.get("checks") or {}
        if (SHA.fullmatch(sha) and seen.count(sha) == 1 and e.get("pass") is True and all(judge(e.get("facts") or {}).values())
                and all(checks.get(c) is True for c in FILE_CHECKS) and all(checks.values())):
            out[sha] = e
    return out


# ---- the installed master XDC ---------------------------------------------------------------------------------------------
SET = re.compile(r"set_property\s+(?:-dict\s+(?:\{([^}]*)\}|\[\s*list\s+([^\]]*)\])|(\S+)\s+(\S+))\s+\[\s*get_ports\s+(.+)\]\s*;?\s*$")


def master_xdc(text):
    """(facts, problems) of J18 in a master XDC.  A line with the pin that cannot be read is a problem, not a line to skip."""
    ports, banks, bad = OrderedDict(), set(), []
    for raw in re.sub(r"\\\r?\n", " ", text).splitlines():
        line, _, comment = raw.partition("#")
        m = SET.search(line.strip().rstrip(";").strip())
        if not m:
            if re.search(r"\b%s\b" % PIN, line):
                bad.append("cannot read the line %r" % raw.strip()[:120])
            continue
        w = (m.group(1) or m.group(2) or "").split() or [m.group(3), m.group(4)]
        for port in re.sub(r'[{}"]', " ", m.group(5)).split():
            p = ports.setdefault(port, OrderedDict())
            for k, v in zip(w[::2], w[1::2]):
                p.setdefault(k.strip('"{}').upper(), []).append(v.strip('"{}').upper())
        if PIN in [v.strip('"{}').upper() for v in w]:
            banks.update(re.findall(r"\bBank\s+(\d+)", comment, re.I))
    on = [n for n, p in ports.items() if PIN in p.get("PACKAGE_PIN", [])]
    if len(on) != 1:
        return OrderedDict(), bad + ["%d ports on %s, expected one" % (len(on), PIN)]
    p = ports[on[0]]
    pulls = [k for k in ("PULLDOWN", "PULLUP", "KEEPER") if any(v in ("TRUE", "1", "YES") for v in p.get(k, []))]
    pulls += [v for v in p.get("PULLTYPE", []) if v not in UNSET and v not in pulls]
    facts = OrderedDict([("port", on[0]), ("package_pin", PIN), ("iostandard", "/".join(p.get("IOSTANDARD", []))),
                         ("bank", "/".join(sorted(banks))), ("pull", "/".join(pulls) or "NONE")])
    if "CATTRIP" not in on[0].upper():
        bad.append("the port on %s is %s, not %s" % (PIN, on[0], PORT))
    if p["PACKAGE_PIN"] != [PIN]:
        bad.append("%s has the pins %s" % (on[0], p["PACKAGE_PIN"]))
    if facts["iostandard"] != IOSTANDARD:
        bad.append("IOSTANDARD is %r, not %s" % (facts["iostandard"], IOSTANDARD))
    if banks - {BANK}:
        bad.append("its comment names bank %s, not %s" % (facts["bank"], BANK))
    if facts["pull"] not in PULLS:
        bad.append("its pull is %s" % facts["pull"])
    return facts, bad


# ---- the statement of a person --------------------------------------------------------------------------------------------
OBSERVED = (("package_pin", (PIN,)), ("bank", (BANK,)), ("iostandard", (IOSTANDARD,)), ("pulltype", ("NONE", "PULLDOWN")))
CONFIRMED = ("active_shell_only_drive", "agrees_with_master_xdc")


def template(record, audit_sha256, shas, host):
    """The form of U50-B03.  Only names and digests are filled in; every observation and confirmation is left to the person."""
    ok = covered(record)
    return OrderedDict([
        ("schema", ATTEST_SCHEMA), ("test_id", "U50-B03"),
        ("how", "A person fills in every empty field from the audit record and the installed AMD UG1371 master XDC. pulltype: "
                "PULLDOWN, or NONE when no pull is set. The two confirmations: true or false."),
        ("attested_by", ""), ("attested_utc", ""), ("host", host), ("audit", AUDIT_FILE), ("audit_sha256", audit_sha256),
        ("master_xdc", OrderedDict([("path", ""), ("sha256", "")])),
        ("xclbins", [OrderedDict([("profile", ok[s]["profile"]), ("sha256", s)] + [(k, "") for k, _ in OBSERVED]
                                 + [(k, None) for k in CONFIRMED]) for s in shas if s in ok])])


def attested(att, record, audit_sha256, host):
    """({sha256: profile} that audit and attestation both cover, problems).  One problem voids the whole statement."""
    if not isinstance(att, dict) or att.get("schema") != ATTEST_SCHEMA or att.get("test_id") != "U50-B03":
        return OrderedDict(), ["not a %s file for U50-B03" % ATTEST_SCHEMA]
    bad, ok, out = [], covered(record), OrderedDict()
    if not str(att.get("attested_by") or "").strip():
        bad.append("attested_by is empty")
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?Z", str(att.get("attested_utc") or "")):
        bad.append("attested_utc is not a UTC time like 2026-12-26T09:30:00Z")
    if str(att.get("host") or "").split(".")[0] != host.split(".")[0]:
        bad.append("made for host %r, this is %s" % (att.get("host"), host))
    if att.get("audit_sha256") != audit_sha256:
        bad.append("it is about another audit record")
    m = att.get("master_xdc") if isinstance(att.get("master_xdc"), dict) else {}
    xdc = Path(str(m.get("path") or ""))
    if not m.get("path") or not xdc.is_absolute() or not xdc.is_file():
        bad.append("master_xdc.path %r is not a file on this host" % str(m.get("path") or ""))
    elif digest(xdc) != m.get("sha256"):
        bad.append("master_xdc.sha256 is not the digest of %s" % xdc)
    else:
        bad += ["master XDC %s: %s" % (xdc, b) for b in master_xdc(xdc.read_text(errors="replace"))[1]]
    entries = att.get("xclbins") if isinstance(att.get("xclbins"), list) else []
    if not entries:
        bad.append("it names no .xclbin")
    for e in entries:
        e = e if isinstance(e, dict) else {}
        sha, what = str(e.get("sha256") or ""), "%s %s" % (e.get("profile"), str(e.get("sha256"))[:12])
        a = ok.get(sha)
        if a is None or a["profile"] != e.get("profile"):
            bad.append("%s: no passing audit of this digest and profile" % what)
            continue
        if sha in out:
            bad.append("%s: named twice" % what)
        for k, allowed in OBSERVED:
            v = str(e.get(k) if e.get(k) is not None else "").upper()
            seen = str(a["facts"].get(k) or "NONE").upper()
            if v not in allowed:
                bad.append("%s: %s is %r, allowed: %s" % (what, k, e.get(k), " or ".join(allowed)))
            elif v != seen:
                bad.append("%s: %s is %s, the audit of the routed design found %s" % (what, k, v, seen))
        bad += ["%s: %s is not confirmed" % (what, k) for k in CONFIRMED if e.get(k) is not True]
        out[sha] = e.get("profile")
    return (OrderedDict() if bad else out), bad


def load(path):
    return json.loads(Path(str(path)).read_text(), object_pairs_hook=OrderedDict)
