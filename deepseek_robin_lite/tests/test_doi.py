"""Tests for DOI normalization and citation extraction."""

from __future__ import annotations

from deepseek_robin_lite.doi import (
    DOIRecord,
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
