"""The unmodified 5% comparator: fail-closed log parsing and pinned-source format lock."""

import pytest

from armref_testlib import FAILED_LOG, PASSED_LOG, fake_stage, manifest, needs_ae  # noqa: F401 (pytest fixtures)
from armref import comparator, paths


def test_passed_log_with_exit_zero_is_passed():
    res = comparator.parse(PASSED_LOG, 0)
    assert res["verdict"] == comparator.PASSED, res["problems"]
    assert res["limit_percent"] == 5.0 and len(res["checks"]) == 5
    assert comparator.is_passed(PASSED_LOG, 0)


def test_failed_and_error_logs():
    assert comparator.parse(FAILED_LOG, 1)["verdict"] == comparator.FAILED
    assert comparator.parse("ERROR: fig2_data.json: missing\n", 2)["verdict"] == comparator.ERROR
    # a PASSED line never outweighs FAIL lines or a non-zero exit
    assert comparator.parse(PASSED_LOG + "FAIL: fig9_data.json/x: result direction changed\n", 0)["verdict"] == comparator.FAILED
    assert comparator.parse(PASSED_LOG, 1)["verdict"] == comparator.FAILED
    assert comparator.parse(PASSED_LOG, 2)["verdict"] == comparator.ERROR


@pytest.mark.parametrize("text, exit_code, needle", [
    (PASSED_LOG, None, "exit code unknown"),
    (PASSED_LOG, 3, "exit code 3"),
    ("", 0, "empty"),
    (None, 0, "empty"),
    (PASSED_LOG.replace("limit=5%", "limit=10%"), 0, "unmodified"),
    (PASSED_LOG + PASSED_LOG.splitlines()[-1] + "\n", 0, "exactly one"),
    ("\n".join(l for l in PASSED_LOG.splitlines() if "table4" not in l), 0, "[CHECK]"),
    (PASSED_LOG.replace("fig8_data.json: 12 values", "fig8_data.json: 0 values"), 0, "zero values"),
    (PASSED_LOG.replace("worst=0.500%", "worst=5.100%"), 0, "exceeds"),
    ("\n".join(l for l in PASSED_LOG.splitlines() if "RESULT" not in l), 0, "exactly one"),
    (PASSED_LOG.replace("structure and cell identities matched exactly", "structure matched"), 0, "exactly one"),
])
def test_anything_short_of_a_clean_pass_is_not_passed(text, exit_code, needle):
    res = comparator.parse(text, exit_code)
    assert res["verdict"] != comparator.PASSED
    assert any(needle in p for p in res["problems"]), res["problems"]


@needs_ae
def test_parser_is_locked_to_the_pinned_comparator_source(manifest):
    src = paths.ae_blob(comparator.COMPARATOR_PATH, manifest["cacheflex_ae"]["sha"])
    assert comparator.source_problems(src) == []
    assert comparator.source_problems(src.replace(b"LIMIT_PERCENT = 5.0", b"LIMIT_PERCENT = 50.0"))
    assert comparator.source_problems(src.replace(b'"table4_data.json",', b""))


@needs_ae
def test_staged_comparator_must_be_byte_identical(tmp_path, manifest):
    sha = manifest["cacheflex_ae"]["sha"]
    staged = tmp_path / "ae"
    fake_stage(sha, staged, tmp_path / "stage.log")
    assert comparator.unmodified_problems(staged, sha) == []
    p = staged / comparator.COMPARATOR_PATH
    p.write_bytes(p.read_bytes().replace(b"LIMIT_PERCENT = 5.0", b"LIMIT_PERCENT = 6.0"))
    assert any("differs" in e for e in comparator.unmodified_problems(staged, sha))
    p.unlink()
    assert any("missing" in e for e in comparator.unmodified_problems(staged, sha))
