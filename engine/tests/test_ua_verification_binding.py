"""Deterministic tests: PDF/UA verification is bound to a pinned snapshot of the source bytes.

veraPDF is never executed here. `run_verapdf` is replaced by a fake that emits reports using
the real veraPDF `--format json` field names (report.batchSummary.totalJobs, jobs[].itemDetails,
validationResult[].profileName/statement/jobEndStatus/details.ruleSummaries, ...).
"""

from __future__ import annotations

import copy
from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any, Callable

import pytest

import workpaper_engine.accessible_export as accessible_export
from workpaper_engine.accessible_export import parse_verapdf_json, validate_accessible_file

ORIGINAL = b"%PDF-1.7\n% synthetic original bytes for binding tests\n%%EOF\n"
REPLACEMENT = b"%PDF-1.7\n% synthetic REPLACEMENT bytes, different content\n%%EOF\n"
ORIGINAL_SHA = sha256(ORIGINAL).hexdigest()


def genuine_report(name: str, size: int, *, compliant: bool = True) -> dict[str, Any]:
    """Report shaped like real `verapdf --flavour ua1 --format json` output for one file."""
    if compliant:
        details: dict[str, Any] = {
            "passedRules": 108,
            "failedRules": 0,
            "passedChecks": 532,
            "failedChecks": 0,
            "ruleSummaries": [],
        }
        statement = "PDF file is compliant with Validation Profile requirements."
    else:
        details = {
            "passedRules": 106,
            "failedRules": 2,
            "passedChecks": 500,
            "failedChecks": 4,
            "ruleSummaries": [
                {
                    "ruleStatus": "FAILED",
                    "specification": "ISO 14289-1:2014",
                    "clause": "7.1",
                    "testNumber": 3,
                    "status": "failed",
                    "passedChecks": 0,
                    "failedChecks": 3,
                    "description": "Untagged content",
                },
                {
                    "ruleStatus": "FAILED",
                    "specification": "ISO 14289-1:2014",
                    "clause": "7.21.4.1",
                    "testNumber": 1,
                    "status": "failed",
                    "passedChecks": 0,
                    "failedChecks": 1,
                    "description": "Font not embedded",
                },
            ],
        }
        statement = "PDF file is not compliant with Validation Profile requirements."
    return {
        "report": {
            "buildInformation": {"releaseDetails": [{"id": "core", "version": "1.26.2"}]},
            "jobs": [
                {
                    "itemDetails": {"name": name, "size": size},
                    "validationResult": [
                        {
                            "details": details,
                            "jobEndStatus": "normal",
                            "profileName": "PDF/UA-1 validation profile",
                            "statement": statement,
                            "compliant": compliant,
                        }
                    ],
                    "processingTime": {"start": 1, "finish": 2, "difference": 1},
                }
            ],
            "batchSummary": {
                "totalJobs": 1,
                "failedToParse": 0,
                "encrypted": 0,
                "outOfMemory": 0,
                "veraExceptions": 0,
                "validationReports": {
                    "compliant": 1 if compliant else 0,
                    "nonCompliant": 0 if compliant else 1,
                    "failedJobs": 0,
                },
            },
        }
    }


def parse(report: dict[str, Any], name: str = "file.pdf", size: int = 100) -> dict[str, Any]:
    return parse_verapdf_json(json.dumps(report), expected_item_name=name, expected_size=size)


# ---------------------------------------------------------------------------
# parse_verapdf_json: authentic reports are accepted
# ---------------------------------------------------------------------------


def test_authentic_compliant_report_is_accepted():
    parsed = parse(genuine_report("/data/in/file.pdf", 100))
    assert parsed["parsed"] is True
    assert parsed["compliant"] is True
    assert parsed["profileName"] == "PDF/UA-1 validation profile"
    assert parsed["failedRules"] == 0 and parsed["failedChecks"] == 0
    assert parsed["failedClauses"] == []


def test_authentic_object_form_validation_result_is_accepted():
    report = genuine_report("file.pdf", 100)
    job = report["report"]["jobs"][0]
    job["validationResult"] = job["validationResult"][0]
    assert parse(report)["compliant"] is True


def test_authentic_noncompliant_report_is_parsed_not_compliant():
    parsed = parse(genuine_report("file.pdf", 100, compliant=False))
    assert parsed["parsed"] is True
    assert parsed["compliant"] is False
    assert parsed["failedRules"] == 2 and parsed["failedChecks"] == 4
    assert {c["clause"] for c in parsed["failedClauses"]} == {"7.1", "7.21.4.1"}


def real_veraPDF_report(name: str = "/data/in/file.pdf", size: int = 100) -> dict[str, Any]:
    """Report shaped like the installed veraPDF's actual successful UA-1 output."""
    return {
        "report": {
            "jobs": [
                {
                    "itemDetails": {"name": name, "size": size},
                    "validationResult": [
                        {
                            "details": {
                                "passedRules": 106,
                                "failedRules": 0,
                                "passedChecks": 425,
                                "failedChecks": 0,
                                "ruleSummaries": [],
                            },
                            "jobEndStatus": "normal",
                            "profileName": "PDF/UA-1 validation profile",
                            "compliant": True,
                        }
                    ],
                }
            ],
            "batchSummary": {
                "totalJobs": 1,
                "failedEncryptedJobs": 0,
                "failedParsingJobs": 0,
                "outOfMemory": 0,
                "veraExceptions": 0,
                "multiJob": False,
                "validationSummary": {
                    "compliantPdfaCount": 1,
                    "nonCompliantPdfaCount": 0,
                    "successfulJobCount": 1,
                    "failedJobCount": 0,
                    "totalJobCount": 1,
                },
            },
        }
    }


def test_real_veraPDF_positive_report_is_accepted():
    parsed = parse(real_veraPDF_report())
    assert parsed["parsed"] is True and parsed["compliant"] is True
    assert parsed["passedRules"] == 106 and parsed["passedChecks"] == 425
    assert parsed["failedClauses"] == []


def test_both_counter_families_together_are_accepted():
    report = real_veraPDF_report()
    report["report"]["batchSummary"].update(failedToParse=0, encrypted=0)
    assert parse(report)["compliant"] is True


def _real_batch(report: dict[str, Any]) -> dict[str, Any]:
    return report["report"]["batchSummary"]


@pytest.mark.parametrize("key", ["failedEncryptedJobs", "failedParsingJobs", "outOfMemory", "veraExceptions"])
@pytest.mark.parametrize("bad", [1, "0", False, None, -1, 0.0])
def test_real_family_bad_batch_counters_fail_closed(key: str, bad: Any):
    report = real_veraPDF_report()
    _real_batch(report)[key] = bad
    parsed = parse(report)
    assert parsed["parsed"] is False and parsed["compliant"] is False


@pytest.mark.parametrize("key", ["failedEncryptedJobs", "failedParsingJobs"])
def test_real_family_counter_missing_fails_closed(key: str):
    report = real_veraPDF_report()
    del _real_batch(report)[key]
    assert parse(report)["parsed"] is False


def test_contradictory_counter_families_fail_closed():
    report = real_veraPDF_report()
    _real_batch(report).update(failedToParse=1)
    assert parse(report)["parsed"] is False
    report = real_veraPDF_report()
    _real_batch(report).update(encrypted="0")
    assert parse(report)["parsed"] is False


@pytest.mark.parametrize(
    "key,value",
    [
        ("compliantPdfaCount", 0),
        ("compliantPdfaCount", "1"),
        ("nonCompliantPdfaCount", 1),
        ("failedJobCount", 1),
        ("failedJobCount", "0"),
        ("successfulJobCount", 0),
        ("successfulJobCount", 2),
        ("successfulJobCount", True),
        ("totalJobCount", 2),
        ("totalJobCount", -1),
        ("totalJobCount", None),
    ],
)
def test_real_validation_summary_malformed_or_contradictory_fails_closed(key: str, value: Any):
    report = real_veraPDF_report()
    _real_batch(report)["validationSummary"][key] = value
    parsed = parse(report)
    assert parsed["parsed"] is False and parsed["compliant"] is False


def test_real_report_conflicting_verdict_and_total_jobs_fail_closed():
    report = real_veraPDF_report()
    _real_batch(report)["totalJobs"] = 2
    assert parse(report)["parsed"] is False
    report = real_veraPDF_report()
    report["report"]["jobs"][0]["validationResult"][0]["details"]["failedRules"] = 1
    assert parse(report)["parsed"] is False


def test_name_binding_accepts_windows_style_path_and_is_optional():
    report = genuine_report("C:\\Users\\x\\file.pdf", 100)
    assert parse(report)["compliant"] is True
    assert parse_verapdf_json(json.dumps(genuine_report("anything.pdf", 5)))["compliant"] is True


# ---------------------------------------------------------------------------
# parse_verapdf_json: fail closed
# ---------------------------------------------------------------------------


def _mutate(fn: Callable[[dict[str, Any]], None]) -> dict[str, Any]:
    report = genuine_report("file.pdf", 100)
    fn(report)
    return report


def _result(report: dict[str, Any]) -> dict[str, Any]:
    return report["report"]["jobs"][0]["validationResult"][0]


def _only_compliant_true(report: dict[str, Any]) -> None:
    report["report"]["jobs"][0]["validationResult"] = [{"compliant": True}]


def _wrong_profile(report: dict[str, Any]) -> None:
    _result(report)["profileName"] = "PDF/A-2B validation profile"


def _no_profile(report: dict[str, Any]) -> None:
    del _result(report)["profileName"]


def _failed_summary_zero_aggregates(report: dict[str, Any]) -> None:
    _result(report)["details"]["ruleSummaries"] = [
        {"ruleStatus": "FAILED", "clause": "7.1", "testNumber": 3, "status": "failed", "description": "x"}
    ]


def _failed_checks_in_summary_only(report: dict[str, Any]) -> None:
    _result(report)["details"]["ruleSummaries"] = [
        {"ruleStatus": "PASSED", "clause": "7.1", "testNumber": 3, "failedChecks": 2, "description": "x"}
    ]


def _compliant_with_failed_rules(report: dict[str, Any]) -> None:
    _result(report)["details"]["failedRules"] = 1


def _compliant_with_failed_checks(report: dict[str, Any]) -> None:
    _result(report)["details"]["failedChecks"] = 1


def _noncompliant_no_failures(report: dict[str, Any]) -> None:
    _result(report)["compliant"] = False


def _statement_conflict(report: dict[str, Any]) -> None:
    _result(report)["statement"] = "PDF file is not compliant with Validation Profile requirements."


def _compliant_string(report: dict[str, Any]) -> None:
    _result(report)["compliant"] = "true"


def _compliant_missing(report: dict[str, Any]) -> None:
    del _result(report)["compliant"]


def _end_status(report: dict[str, Any]) -> None:
    _result(report)["jobEndStatus"] = "timeout"


def _no_details(report: dict[str, Any]) -> None:
    del _result(report)["details"]


def _missing_counter(report: dict[str, Any]) -> None:
    del _result(report)["details"]["passedChecks"]


def _string_counter(report: dict[str, Any]) -> None:
    _result(report)["details"]["failedRules"] = "0"


def _bool_counter(report: dict[str, Any]) -> None:
    _result(report)["details"]["failedChecks"] = False


def _negative_counter(report: dict[str, Any]) -> None:
    _result(report)["details"]["passedRules"] = -1


def _float_counter(report: dict[str, Any]) -> None:
    _result(report)["details"]["passedChecks"] = 532.0


def _null_counter(report: dict[str, Any]) -> None:
    _result(report)["details"]["failedRules"] = None


def _zero_rules(report: dict[str, Any]) -> None:
    _result(report)["details"].update(passedRules=0, failedRules=0)


def _summaries_not_list(report: dict[str, Any]) -> None:
    _result(report)["details"]["ruleSummaries"] = {"ruleStatus": "FAILED"}


def _summary_not_object(report: dict[str, Any]) -> None:
    _result(report)["details"]["ruleSummaries"] = ["FAILED"]


def _summary_bad_counter(report: dict[str, Any]) -> None:
    _result(report)["details"]["ruleSummaries"] = [{"ruleStatus": "PASSED", "failedChecks": "many"}]


def _no_batch(report: dict[str, Any]) -> None:
    del report["report"]["batchSummary"]


def _batch_counter_missing(report: dict[str, Any]) -> None:
    del report["report"]["batchSummary"]["encrypted"]


@pytest.mark.parametrize("key", ["failedToParse", "encrypted", "outOfMemory", "veraExceptions"])
def test_batch_failure_counters_fail_closed(key: str):
    report = genuine_report("file.pdf", 100)
    report["report"]["batchSummary"][key] = 1
    assert parse(report)["compliant"] is False
    assert parse(report)["parsed"] is False


def _batch_counter_string(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["failedToParse"] = "0"


def _batch_counter_bool(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["veraExceptions"] = False


def _total_jobs_two(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["totalJobs"] = 2


def _total_jobs_zero(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["totalJobs"] = 0


def _total_jobs_bad(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["totalJobs"] = "1"


def _two_jobs(report: dict[str, Any]) -> None:
    jobs = report["report"]["jobs"]
    jobs.append(copy.deepcopy(jobs[0]))
    report["report"]["batchSummary"]["totalJobs"] = 2


def _two_jobs_batch_says_one(report: dict[str, Any]) -> None:
    jobs = report["report"]["jobs"]
    jobs.append(copy.deepcopy(jobs[0]))


def _no_jobs(report: dict[str, Any]) -> None:
    report["report"]["jobs"] = []


def _jobs_not_list(report: dict[str, Any]) -> None:
    report["report"]["jobs"] = {}


def _job_not_object(report: dict[str, Any]) -> None:
    report["report"]["jobs"] = ["file.pdf"]


def _no_validation_result(report: dict[str, Any]) -> None:
    del report["report"]["jobs"][0]["validationResult"]


def _two_results(report: dict[str, Any]) -> None:
    results = report["report"]["jobs"][0]["validationResult"]
    results.append(copy.deepcopy(results[0]))


def _conflicting_results(report: dict[str, Any]) -> None:
    results = report["report"]["jobs"][0]["validationResult"]
    other = copy.deepcopy(results[0])
    other["compliant"] = False
    results.append(other)


def _different_file(report: dict[str, Any]) -> None:
    report["report"]["jobs"][0]["itemDetails"]["name"] = "/elsewhere/other.pdf"


def _no_item_details(report: dict[str, Any]) -> None:
    del report["report"]["jobs"][0]["itemDetails"]


def _item_name_missing(report: dict[str, Any]) -> None:
    del report["report"]["jobs"][0]["itemDetails"]["name"]


def _size_mismatch(report: dict[str, Any]) -> None:
    report["report"]["jobs"][0]["itemDetails"]["size"] = 101


def _tally_noncompliant(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["validationReports"]["nonCompliant"] = 1


def _tally_failed_job(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["validationReports"]["failedJobs"] = 1


def _tally_bad_counter(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["validationReports"]["compliant"] = "1"


def _tally_zero_compliant(report: dict[str, Any]) -> None:
    report["report"]["batchSummary"]["validationReports"]["compliant"] = 0


def _no_report(report: dict[str, Any]) -> None:
    report.clear()
    report["jobs"] = []


MUTATIONS = [
    _only_compliant_true,
    _wrong_profile,
    _no_profile,
    _failed_summary_zero_aggregates,
    _failed_checks_in_summary_only,
    _compliant_with_failed_rules,
    _compliant_with_failed_checks,
    _noncompliant_no_failures,
    _statement_conflict,
    _compliant_string,
    _compliant_missing,
    _end_status,
    _no_details,
    _missing_counter,
    _string_counter,
    _bool_counter,
    _negative_counter,
    _float_counter,
    _null_counter,
    _zero_rules,
    _summaries_not_list,
    _summary_not_object,
    _summary_bad_counter,
    _no_batch,
    _batch_counter_missing,
    _batch_counter_string,
    _batch_counter_bool,
    _total_jobs_two,
    _total_jobs_zero,
    _total_jobs_bad,
    _two_jobs,
    _two_jobs_batch_says_one,
    _no_jobs,
    _jobs_not_list,
    _job_not_object,
    _no_validation_result,
    _two_results,
    _conflicting_results,
    _different_file,
    _no_item_details,
    _item_name_missing,
    _size_mismatch,
    _tally_noncompliant,
    _tally_failed_job,
    _tally_bad_counter,
    _tally_zero_compliant,
    _no_report,
]


@pytest.mark.parametrize("mutation", MUTATIONS, ids=[m.__name__.lstrip("_") for m in MUTATIONS])
def test_mutated_reports_never_verify(mutation: Callable[[dict[str, Any]], None]):
    parsed = parse(_mutate(mutation))
    assert parsed["compliant"] is False
    assert parsed["parsed"] is False
    assert isinstance(parsed["error"], str) and parsed["error"]


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "not json", "{", "[]", "null", "42", '{"report": []}', '{"report": {"jobs": [}}'],
)
def test_unparseable_or_wrong_shape_output_fails_closed(raw: str):
    parsed = parse_verapdf_json(raw, expected_item_name="file.pdf", expected_size=100)
    assert parsed["parsed"] is False
    assert parsed["compliant"] is False


def test_non_string_input_fails_closed():
    assert parse_verapdf_json(None)["compliant"] is False  # type: ignore[arg-type]
    assert parse_verapdf_json(b"{}")["compliant"] is False  # type: ignore[arg-type]


def test_deeply_nested_json_fails_closed():
    parsed = parse_verapdf_json("[" * 100000)
    assert parsed["parsed"] is False and parsed["compliant"] is False


# ---------------------------------------------------------------------------
# validate_accessible_file: pinned snapshot, SHA binding, cleanup, no private path leaks
# ---------------------------------------------------------------------------


class FakeVeraPDF:
    """Stands in for run_verapdf; emits an authentic report for whatever file it is handed."""

    def __init__(
        self,
        original: Path,
        *,
        compliant: bool = True,
        exit_code: int = 0,
        before: Callable[["FakeVeraPDF"], None] | None = None,
        during: Callable[[str], None] | None = None,
        after_run: Callable[[], None] | None = None,
        report_transform: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.original = original
        self.compliant = compliant
        self.exit_code = exit_code
        self.before = before
        self.during = during
        self.after_run = after_run
        self.report_transform = report_transform
        self.paths: list[str] = []
        self.flavours: list[str] = []
        self.seen_bytes: bytes | None = None
        self.file_mode: int | None = None
        self.dir_mode: int | None = None
        self.file_attrs: int | None = None

    def __call__(self, pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        self.paths.append(pdf_path)
        self.flavours.append(flavour)
        if self.before:
            self.before(self)
        if self.during:
            self.during(pdf_path)
        data = Path(pdf_path).read_bytes()
        self.seen_bytes = data
        self.file_mode = os.stat(pdf_path).st_mode & 0o777
        self.dir_mode = os.stat(os.path.dirname(pdf_path)).st_mode & 0o777
        self.file_attrs = getattr(os.stat(pdf_path), "st_file_attributes", None)
        report = genuine_report(pdf_path, len(data), compliant=self.compliant)
        if self.report_transform:
            self.report_transform(report)
        if self.after_run:
            self.after_run()
        return {
            "validator": "veraPDF",
            "flavour": flavour,
            "status": "RAN",
            "exitCode": self.exit_code,
            "passed": self.exit_code == 0,
            "reportRaw": json.dumps(report),
            "stderr": f"warning while reading {pdf_path}",
        }


@pytest.fixture()
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "recipient_copy.pdf"
    path.write_bytes(ORIGINAL)
    monkeypatch.setattr(
        accessible_export,
        "validate_pdfua_structural",
        lambda _raw: {"validator": "stub", "profile": "PDF/UA-1", "passed": True, "checks": []},
    )
    return path


def install(monkeypatch: pytest.MonkeyPatch, fake: FakeVeraPDF) -> FakeVeraPDF:
    monkeypatch.setattr(accessible_export, "run_verapdf", fake)
    return fake


def assert_no_private_leak(result: dict[str, Any], fake: FakeVeraPDF) -> None:
    blob = json.dumps(result)
    for snapshot in fake.paths:
        assert snapshot not in blob
        assert os.path.dirname(snapshot) not in blob
        assert os.path.realpath(os.path.dirname(snapshot)) not in blob
        assert json.dumps(snapshot)[1:-1] not in blob


def test_same_input_still_verifies_and_never_hands_veraPDF_the_caller_path(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source))
    result = validate_accessible_file({"path": str(source)})

    assert result["verifiedCompliant"] is True
    assert result["sourceChanged"] is False
    assert result["source_sha256"] == ORIGINAL_SHA
    assert fake.flavours == ["ua1"]
    assert len(fake.paths) == 1 and fake.paths[0] != str(source)
    assert fake.seen_bytes == ORIGINAL
    ind = result["independentValidator"]
    assert ind["status"] == "RAN" and ind["passed"] is True
    assert ind["validatedSha256"] == ORIGINAL_SHA
    assert ind["parsedReport"]["compliant"] is True
    assert source.read_bytes() == ORIGINAL
    assert_no_private_leak(result, fake)
    # scrubbed evidence is still valid JSON naming the original file
    assert json.loads(ind["reportRaw"])["report"]["jobs"][0]["itemDetails"]["name"] == source.name


def test_snapshot_is_private_readonly_and_removed_after_success(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source))
    validate_accessible_file({"path": str(source)})
    first = fake.paths[0]
    if os.name == "nt":
        # Windows: st_mode group/other bits do not reflect ACLs, so they are not asserted.
        # Assert the real readonly attribute seen during validation instead.
        import stat

        assert fake.file_attrs is not None
        assert fake.file_attrs & stat.FILE_ATTRIBUTE_READONLY
        # Directory isolation here rests on a private randomized per-invocation directory.
        validate_accessible_file({"path": str(source)})
        second = fake.paths[1]
        assert os.path.dirname(first) != os.path.dirname(second)
        assert not os.path.exists(second) and not os.path.exists(os.path.dirname(second))
    else:
        assert fake.file_mode is not None and fake.file_mode & 0o077 == 0
        assert fake.file_mode & 0o222 == 0
        assert fake.dir_mode is not None and fake.dir_mode & 0o077 == 0
    assert os.path.normcase(first) != os.path.normcase(str(source))
    assert os.path.normcase(os.path.dirname(first)) != os.path.normcase(str(source.parent))
    assert source.read_bytes() == ORIGINAL
    assert not os.path.exists(first)
    assert not os.path.exists(os.path.dirname(first))


def test_replacement_immediately_before_veraPDF_cannot_produce_success(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source, before=lambda f: f.original.write_bytes(REPLACEMENT)))
    result = validate_accessible_file({"path": str(source)})

    assert fake.seen_bytes == ORIGINAL  # the validator saw pinned original bytes, not the replacement
    assert result["verifiedCompliant"] is False
    assert result["sourceChanged"] is True
    assert result["source_sha256"] == ORIGINAL_SHA
    assert result["currentSourceSha256"] == sha256(REPLACEMENT).hexdigest()
    assert "changed" in result["sourceChangeDetail"].lower()
    assert result["independentValidator"]["passed"] is False
    assert result["independentValidator"]["snapshotPassed"] is True
    assert source.read_bytes() == REPLACEMENT  # caller's file is never touched or restored
    assert_no_private_leak(result, fake)
    assert not os.path.exists(os.path.dirname(fake.paths[0]))


def test_replacement_after_veraPDF_ran_is_reported_not_verified(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source, after_run=lambda: source.write_bytes(REPLACEMENT)))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["sourceChanged"] is True
    assert_no_private_leak(result, fake)


def test_source_deleted_during_validation_is_reported_changed(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source, after_run=lambda: source.unlink()))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["sourceChanged"] is True
    assert result["currentSourceSha256"] is None
    assert_no_private_leak(result, fake)


def test_replacement_by_rename_swap_is_detected(source: Path, monkeypatch, tmp_path: Path):
    other = tmp_path / "swap.pdf"
    other.write_bytes(REPLACEMENT)
    install(monkeypatch, FakeVeraPDF(source, before=lambda f: os.replace(other, f.original)))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["sourceChanged"] is True


def test_expected_sha256_mismatch_skips_veraPDF_and_reports_changed(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source))
    result = validate_accessible_file({"path": str(source), "expected_sha256": sha256(b"older").hexdigest()})
    assert fake.paths == []
    assert result["verifiedCompliant"] is False
    assert result["sourceChanged"] is True
    assert result["independentValidator"]["status"] == "NOT_RUN"
    assert result["independentValidator"]["passed"] is False
    assert result["source_sha256"] == ORIGINAL_SHA


def test_expected_sha256_match_is_accepted_case_insensitively(source: Path, monkeypatch):
    install(monkeypatch, FakeVeraPDF(source))
    result = validate_accessible_file({"path": str(source), "expected_sha256": ORIGINAL_SHA.upper()})
    assert result["verifiedCompliant"] is True


def test_non_string_expected_sha256_is_a_mismatch(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source))
    result = validate_accessible_file({"path": str(source), "expected_sha256": 123})
    assert fake.paths == [] and result["verifiedCompliant"] is False


def test_snapshot_tampered_during_run_is_not_verified(source: Path, monkeypatch):
    def tamper(snapshot: str) -> None:
        os.chmod(snapshot, 0o600)
        Path(snapshot).write_bytes(REPLACEMENT)

    fake = install(monkeypatch, FakeVeraPDF(source, during=tamper, report_transform=lambda r: None))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["independentValidator"]["passed"] is False
    assert_no_private_leak(result, fake)
    assert not os.path.exists(os.path.dirname(fake.paths[0]))


def test_same_length_snapshot_mutation_is_not_attributed_a_digest(source: Path, monkeypatch):
    same_length = ORIGINAL.replace(b"original", b"MUTATED!")
    assert len(same_length) == len(ORIGINAL) and same_length != ORIGINAL

    def tamper(snapshot: str) -> None:
        os.chmod(snapshot, 0o600)
        Path(snapshot).write_bytes(same_length)

    fake = install(monkeypatch, FakeVeraPDF(source, during=tamper))
    result = validate_accessible_file({"path": str(source)})
    ind = result["independentValidator"]
    assert ind["parsedReport"]["parsed"] is True
    assert ind["passed"] is False
    assert result["verifiedCompliant"] is False
    assert "validatedSha256" not in ind
    assert "modified" in ind["error"]
    assert_no_private_leak(result, fake)


def test_nonzero_exit_never_verifies_even_with_compliant_report(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source, exit_code=1))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["independentValidator"]["passed"] is False
    assert_no_private_leak(result, fake)


def test_boolean_exit_code_is_not_accepted_as_zero(source: Path, monkeypatch):
    fake = FakeVeraPDF(source)
    original_call = fake.__call__

    def false_exit(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        out = original_call(pdf_path, flavour)
        out["exitCode"] = False
        return out

    monkeypatch.setattr(accessible_export, "run_verapdf", false_exit)
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False


def test_missing_exit_code_never_verifies(source: Path, monkeypatch):
    fake = FakeVeraPDF(source)
    original_call = fake.__call__

    def no_exit(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        out = original_call(pdf_path, flavour)
        del out["exitCode"]
        return out

    monkeypatch.setattr(accessible_export, "run_verapdf", no_exit)
    assert validate_accessible_file({"path": str(source)})["verifiedCompliant"] is False


def test_noncompliant_authentic_report_reports_failure_without_leaks(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source, compliant=False, exit_code=1))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    parsed = result["independentValidator"]["parsedReport"]
    assert parsed["parsed"] is True and parsed["compliant"] is False
    assert {c["clause"] for c in parsed["failedClauses"]} == {"7.1", "7.21.4.1"}
    assert_no_private_leak(result, fake)


@pytest.mark.parametrize(
    "mutation",
    [_only_compliant_true, _wrong_profile, _failed_summary_zero_aggregates, _two_jobs, _different_file],
    ids=lambda m: m.__name__.lstrip("_"),
)
def test_mutated_report_through_full_flow_never_verifies(source: Path, monkeypatch, mutation):
    fake = install(monkeypatch, FakeVeraPDF(source, report_transform=mutation))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["independentValidator"]["passed"] is False
    assert result["independentValidator"]["parsedReport"]["parsed"] is False
    assert_no_private_leak(result, fake)


def test_report_naming_a_different_file_is_refused_without_echoing_names(source: Path, monkeypatch):
    def other_file(report: dict[str, Any]) -> None:
        report["report"]["jobs"][0]["itemDetails"]["name"] = "/private/secret/dir/other.pdf"

    fake = install(monkeypatch, FakeVeraPDF(source, report_transform=other_file))
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert "secret" not in result["independentValidator"]["parsedReport"]["error"]
    assert_no_private_leak(result, fake)


def test_truncated_report_fails_closed(source: Path, monkeypatch):
    fake = FakeVeraPDF(source)
    original_call = fake.__call__

    def truncated(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        out = original_call(pdf_path, flavour)
        out["reportRaw"] = out["reportRaw"][:200]
        return out

    monkeypatch.setattr(accessible_export, "run_verapdf", truncated)
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["independentValidator"]["parsedReport"]["parsed"] is False


def test_structural_failure_still_blocks_verification(source: Path, monkeypatch):
    install(monkeypatch, FakeVeraPDF(source))
    monkeypatch.setattr(
        accessible_export,
        "validate_pdfua_structural",
        lambda _raw: {"validator": "stub", "profile": "PDF/UA-1", "passed": False, "checks": []},
    )
    assert validate_accessible_file({"path": str(source)})["verifiedCompliant"] is False


def test_not_run_stays_unverified_and_cleans_up(source: Path, monkeypatch):
    seen: list[str] = []

    def not_run(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        seen.append(pdf_path)
        return {"validator": "veraPDF", "flavour": flavour, "status": "NOT_RUN", "reason": "absent", "passed": None}

    monkeypatch.setattr(accessible_export, "run_verapdf", not_run)
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["independentValidator"]["status"] == "NOT_RUN"
    assert result["sourceChanged"] is False
    assert not os.path.exists(os.path.dirname(seen[0]))


def test_veraPDF_error_status_is_scrubbed_and_unverified(source: Path, monkeypatch):
    def errored(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        return {
            "validator": "veraPDF",
            "flavour": flavour,
            "status": "ERROR",
            "reason": f"cannot open {pdf_path}",
            "passed": None,
        }

    monkeypatch.setattr(accessible_export, "run_verapdf", errored)
    seen: list[str] = []
    original = errored

    def spy(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        seen.append(pdf_path)
        return original(pdf_path, flavour)

    monkeypatch.setattr(accessible_export, "run_verapdf", spy)
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert seen[0] not in json.dumps(result)
    assert os.path.dirname(seen[0]) not in json.dumps(result)


def test_exception_from_veraPDF_is_contained_and_cleaned_up(source: Path, monkeypatch):
    seen: list[str] = []

    def boom(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        seen.append(pdf_path)
        raise RuntimeError(f"exploded on {pdf_path}")

    monkeypatch.setattr(accessible_export, "run_verapdf", boom)
    result = validate_accessible_file({"path": str(source)})
    assert result["verifiedCompliant"] is False
    assert result["independentValidator"]["status"] == "ERROR"
    assert seen[0] not in json.dumps(result)
    assert not os.path.exists(os.path.dirname(seen[0]))


def test_snapshot_creation_failure_is_unverified(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source))

    def fail(*_args: Any, **_kwargs: Any) -> str:
        raise OSError("no space left")

    monkeypatch.setattr("tempfile.mkdtemp", fail)
    result = validate_accessible_file({"path": str(source)})
    assert fake.paths == []
    assert result["verifiedCompliant"] is False
    assert result["independentValidator"]["status"] == "ERROR"


def _replaying_verapdf(captured: dict[str, Any], mutate: Callable[[dict[str, Any]], None] | None = None):
    """Validator that ignores its input and replays a previously captured raw report."""

    def replay(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        report = copy.deepcopy(captured)
        if mutate:
            mutate(report)
        return {
            "validator": "veraPDF",
            "flavour": flavour,
            "status": "RAN",
            "exitCode": 0,
            "passed": True,
            "reportRaw": json.dumps(report),
        }

    return replay


def test_snapshot_basename_is_unique_ascii_and_unrelated_to_source(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source))
    validate_accessible_file({"path": str(source)})
    validate_accessible_file({"path": str(source)})
    names = [os.path.basename(p) for p in fake.paths]
    assert len(set(names)) == 2
    for name in names:
        assert name.isascii() and name != source.name and source.stem not in name


def test_replayed_report_with_same_name_and_size_is_not_verified(source: Path, monkeypatch, tmp_path: Path):
    # Capture a genuine successful report from run one.
    captured: dict[str, Any] = {}

    def capture(pdf_path: str, flavour: str = "2b") -> dict[str, Any]:
        out = FakeVeraPDF(source)(pdf_path, flavour)
        captured.update(json.loads(out["reportRaw"]))
        return out

    monkeypatch.setattr(accessible_export, "run_verapdf", capture)
    assert validate_accessible_file({"path": str(source)})["verifiedCompliant"] is True

    # Another structurally valid file, same name and same byte length.
    other = tmp_path / "other" / source.name
    other.parent.mkdir()
    other_bytes = ORIGINAL.replace(b"original", b"OTHERXXX")
    assert len(other_bytes) == len(ORIGINAL) and other_bytes != ORIGINAL
    other.write_bytes(other_bytes)

    monkeypatch.setattr(accessible_export, "run_verapdf", _replaying_verapdf(captured))
    result = validate_accessible_file({"path": str(other)})
    ind = result["independentValidator"]
    assert result["verifiedCompliant"] is False
    assert ind["passed"] is False
    assert ind["parsedReport"]["parsed"] is False
    assert "validatedSha256" not in ind


def test_report_without_size_never_verifies_live(source: Path, monkeypatch):
    def drop_size(report: dict[str, Any]) -> None:
        del report["report"]["jobs"][0]["itemDetails"]["size"]

    fake = install(monkeypatch, FakeVeraPDF(source, report_transform=drop_size))
    result = validate_accessible_file({"path": str(source)})
    ind = result["independentValidator"]
    assert result["verifiedCompliant"] is False
    assert ind["parsedReport"]["parsed"] is False
    assert "validatedSha256" not in ind
    assert_no_private_leak(result, fake)


def test_live_report_with_matching_dynamic_name_and_size_verifies(source: Path, monkeypatch):
    fake = install(monkeypatch, FakeVeraPDF(source))
    result = validate_accessible_file({"path": str(source)})
    ind = result["independentValidator"]
    assert result["verifiedCompliant"] is True
    assert ind["validatedSha256"] == ORIGINAL_SHA
    assert json.loads(ind["reportRaw"])["report"]["jobs"][0]["itemDetails"]["size"] == len(ORIGINAL)
    assert_no_private_leak(result, fake)


def test_standalone_parser_without_size_is_still_accepted():
    report = genuine_report("file.pdf", 100)
    del report["report"]["jobs"][0]["itemDetails"]["size"]
    assert parse(report)["compliant"] is True
    assert parse_verapdf_json(
        json.dumps(report), expected_item_name="file.pdf", expected_size=100, require_size=True
    )["parsed"] is False


def test_invalid_path_arguments_still_raise(source: Path):
    with pytest.raises(ValueError):
        validate_accessible_file({})
    with pytest.raises(ValueError):
        validate_accessible_file({"path": ""})
    with pytest.raises(FileNotFoundError):
        validate_accessible_file({"path": str(source) + ".missing"})
