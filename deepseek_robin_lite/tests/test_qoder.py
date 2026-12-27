"""Check the proxy's on-disk catalog without using real credentials."""

import json

import pytest

from deepseek_robin_lite.qoder import MODELS, read_model_key


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("QODER_HOME", str(tmp_path))
    runtime = tmp_path / ".runtime"
    runtime.mkdir()
    return runtime / "model-keys.json"


def test_key_selection_and_refresh(catalog):
    for revision in [1, 2]:
        rows = [{"model": model, "apiKey": f"example-{name}-{revision}"} for name, model in MODELS.items()]
        catalog.write_text(json.dumps({"credentials": rows[::-1]}))
        for name, model in MODELS.items():
            assert read_model_key(name.upper()) == read_model_key(model) == f"example-{name}-{revision}"
    with pytest.raises(ValueError, match="Unknown Qoder model"):
        read_model_key("unlisted")


@pytest.mark.parametrize("contents", [
    None, "{secret", "{}", "[]", '{"credentials": [{"model":"dmodel","apiKey":"  "}]}',
    '{"credentials": [{"model":"gmodel","apiKey":"secret"}]}',
    '{"credentials": [{"model":"dmodel","apiKey":"secret"},{"model":"dmodel","apiKey":"other"}]}',
])
def test_missing_malformed_or_ambiguous_catalog(catalog, contents):
    if contents is not None:
        catalog.write_text(contents)
    with pytest.raises(RuntimeError, match="Qoder") as error:
        read_model_key("deepseek")
    assert "secret" not in str(error.value)
