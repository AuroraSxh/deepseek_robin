"""Tests for DOI normalization and citation extraction."""

from __future__ import annotations

import io
import json
from contextlib import nullcontext
from urllib.error import HTTPError

import pytest

import deepseek_robin_lite.doi as doi_module
from deepseek_robin_lite.doi import (
    DOI_PATTERN,
    DOIRecord,
    DOIValidator,
    clean_doi,
    extract_dois,
    format_doi_markdown,
    format_reference,
)


def test_clean_doi_normalizes_common_forms():
    assert clean_doi("10.1000/abc.123") == "10.1000/abc.123"
    assert clean_doi("doi:10.1000/abc.123") == "10.1000/abc.123"
    assert clean_doi("https://doi.org/10.1000/abc.123") == "10.1000/abc.123"
    assert clean_doi("https://dx.doi.org/10.1000/abc.123.") == "10.1000/abc.123"
    assert clean_doi("not a doi") == ""


def test_extract_dois_deduplicates_and_strips_punctuation():
    text = "See doi:10.0001/a, 10.0002/b. Also 10.0001/a again."
    dois = extract_dois(text)
    assert dois == ["10.0001/a", "10.0002/b"]


def test_format_doi_markdown_separates_valid_and_invalid():
    records = [
        DOIRecord(doi="10.0001/a", valid=True, title="Good", journal="Nature", year="2024"),
        DOIRecord(doi="10.0002/b", valid=False, error="DOI not found in Crossref"),
    ]
    md = format_doi_markdown(records)
    assert "### Verified references" in md
    assert "10.0001/a" in md
    assert "### Rejected or unverified DOI candidates" in md
    assert "10.0002/b" in md


def test_format_reference_contains_doi_and_url():
    record = DOIRecord(
        doi="10.0001/a",
        valid=True,
        title="Title",
        journal="Nature",
        year="2024",
        authors="A. Smith",
        url="https://doi.org/10.0001/a",
    )
    text = format_reference(record)
    assert "DOI: 10.0001/a" in text
    assert "https://doi.org/10.0001/a" in text


def test_doi_links_keep_balanced_parentheses_and_normalize_case():
    text = "[10.1234/A(B)](https://doi.org/10.1234/a(b))。另见：10.9999/C，见正文。"
    assert [match.group(1) for match in DOI_PATTERN.finditer(text)] == [
        "10.1234/A(B)", "10.1234/a(b))", "10.9999/C"
    ]
    assert extract_dois(text) == ["10.1234/a(b)", "10.9999/c"]
    assert clean_doi("https://doi.org/10.1000/X(A(B))).") == "10.1000/x(a(b))"
    assert clean_doi("[paper](https://doi.org/10.1000/X(A))") == "10.1000/x(a)"
    assert clean_doi("doi: 10.0001/TEST；") == "10.0001/test"
    assert extract_dois("110.0001/a") == []
    assert extract_dois("10.1234/A,10.9999/B;10.1234/C") == [
        "10.1234/a", "10.9999/b", "10.1234/c"
    ]
    assert extract_dois("10.1234/A;2-X") == ["10.1234/a;2-x"]


def test_title_match_allows_formatting_not_changed_results():
    assert doi_module.titles_match("A &amp; B: <i>Study</i> 2.", "a & b - Study 2")
    assert not doi_module.titles_match("", "")
    assert not doi_module.titles_match("Trial 2: outcome", "Trial 3: outcome")
    assert not doi_module.titles_match("Study confirms the claim", "Study does not confirm the claim")


_GOOD = {"DOI": "10.1234/TEST", "title": ["A study"]}


def _responses(monkeypatch, *messages):
    pending = iter(messages)

    def open_response(request, timeout):
        message = next(pending)
        if isinstance(message, Exception):
            raise message
        return io.BytesIO(json.dumps({"status": "ok", "message": message}).encode())

    monkeypatch.setattr(doi_module, "urlopen", open_response)
    monkeypatch.setattr(doi_module, "rate_limited", lambda url: nullcontext(), raising=False)


@pytest.mark.parametrize("message", [
    None, [], {"title": ["A study"]}, {**_GOOD, "DOI": "10.1234/unknown"},
    {**_GOOD, "title": [" "]}, {**_GOOD, "title": [None]},
    {**_GOOD, "title": ["<i></i>"]},
    {**_GOOD, "title": ["RETRACTED: A study"]},
    {**_GOOD, "updated-by": [{"type": "retraction"}]},
    {**_GOOD, "update-to": [{"type": "withdrawal"}]},
    {**_GOOD, "updated-by": [{"type": "expression_of_concern"}]},
])
def test_crossref_status_ok_is_insufficient(monkeypatch, message):
    _responses(monkeypatch, message)
    result = DOIValidator().validate("10.1234/test")
    assert not result.valid
    assert result.doi == "10.1234/test"
    assert result.error
    if isinstance(message, dict) and ("updated-by" in message or "update-to" in message):
        assert result.error.startswith("Crossref integrity:")


def test_transient_failures_can_be_retried(monkeypatch, tmp_path):
    cache = tmp_path / "cache.json"
    _responses(monkeypatch, HTTPError("url", 429, "busy", None, None), TimeoutError(), _GOOD)
    validator = DOIValidator(cache)
    assert not validator.validate_many(["10.1234/test"])[0].valid
    assert not DOIValidator(cache).validate("10.1234/test").valid
    assert validator.validate("10.1234/test").valid


def test_cache_rejects_legacy_and_expired_records(monkeypatch, tmp_path):
    cache = tmp_path / "cache.json"
    cache.write_text(json.dumps({"10.1234/test": {"doi": "10.1234/test", "valid": True}}))
    _responses(monkeypatch, _GOOD, {**_GOOD, "updated-by": [{"type": "retraction"}]})
    clock = 1_000_000
    monkeypatch.setattr(doi_module.time, "time", lambda: clock)
    records = DOIValidator(cache).validate_many(["10.1234/test", "10.1234/TEST"])
    assert len(records) == 1
    assert records[0].title == "A study"
    assert DOIValidator(cache).validate("10.1234/test").valid
    clock += 86_401
    assert not DOIValidator(cache).validate("10.1234/test").valid


def test_corrupted_cache_entry_must_not_validate_a_different_doi(monkeypatch, tmp_path):
    cache = tmp_path / "cache.json"
    _responses(monkeypatch, _GOOD, {**_GOOD, "updated-by": [{"type": "withdrawal"}]})
    DOIValidator(cache).validate_many(["10.1234/test"])
    data = json.loads(cache.read_text())
    data["records"]["10.1234/test"]["record"]["doi"] = "10.1234/other"
    cache.write_text(json.dumps(data))
    refreshed = DOIValidator(cache).validate("10.1234/test")
    assert not refreshed.valid
    assert refreshed.error == "Crossref integrity: withdrawal"


def test_malformed_payload_does_not_persist(monkeypatch, tmp_path):
    cache = tmp_path / "cache.json"
    cache.write_text("{")
    _responses(monkeypatch, {"title": ["Study"]}, _GOOD)
    assert not DOIValidator(cache).validate_many(["10.1234/test"])[0].valid
    assert DOIValidator(cache).validate("10.1234/test").valid


def test_search_hits_do_not_bypass_independent_lookup(monkeypatch):
    _responses(monkeypatch, {"items": [
        {**_GOOD, "updated-by": [{"type": "correction"}]},
        {**_GOOD, "DOI": "10.1234/other", "updated-by": [{"type": "retraction"}]},
    ]}, {**_GOOD, "updated-by": [{"type": "retraction"}]})
    validator = DOIValidator()
    assert [record.doi for record in validator.search_works("study")] == ["10.1234/test"]
    assert not validator.validate("10.1234/test").valid
