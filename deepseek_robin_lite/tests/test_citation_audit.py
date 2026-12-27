"""Downstream citations must use this cycle's query-scoped identifiers."""

import json

from deepseek_robin_lite.citation_audit import audit_downstream
from deepseek_robin_lite.configuration import RobinLiteConfiguration


def test_scoped_groups_and_raw_identifiers(tmp_path):
    directory = tmp_path / "literature_strategy"
    directory.mkdir()
    rows = [
        {"label": "Q1:P1", "doi": "10.1136/bmj.n71", "pmid": "33782057",
         "evidence_text": "Updated reporting guidance. Unrelated passage."},
        {"label": "Q2:P2", "pmcid": "PMC12345"},
    ]
    (directory / "source_registry.json").write_text(json.dumps(rows))
    config = RobinLiteConfiguration(question_goal="Audit")
    original = (
        "Reporting guidance [Q1:P1, Q2:P2] [P1]\n"
        "https://doi.org/10.1136/BMJ.n71. PMID:33782057 PMC12345\n"
        "10.9999/unknown, PMID:45454 [Q3:P1] PMC98765\n"
    )
    checked = audit_downstream(original, tmp_path, config, "audit")
    assert "[Q1:P1][Q2:P2]" in checked
    assert "https://doi.org/10.1136/BMJ.n71. PMID:33782057 PMC12345" in checked
    for marker in ("[P1]", "10.9999/unknown", "45454", "Q3:P1", "98765"):
        assert marker not in checked
    audit = json.loads((directory / "citation_audit/audit.json").read_text())
    assert len(audit["removed"]) == 5
    assert len(audit["citations"]) == 4
    assert audit["claim_support"] == "not_assessed"
    assert audit["citations"][0]["candidate_passage"] == "Updated reporting guidance."
    assert "evidence_text" not in audit["rows"][0]
    data = {"text": "10.1136/bmj.n71\nmore text"}
    assert json.loads(audit_downstream(json.dumps(data), tmp_path, config, "json")) == data
