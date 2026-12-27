"""Allow-listed model routing for the local Qoder bridge."""

from __future__ import annotations

import json
import os
from pathlib import Path

BASE_URL = "http://127.0.0.1:8788/v1"
MODELS = {
    "deepseek": "dmodel",
    "kimi": "kmodel_latest",
    "glm": "gmodel",
    "minimax": "mmodel",
}


def normalize_model(name: str) -> str:
    name = name.strip().lower()
    model = MODELS.get(name, name)
    if model not in MODELS.values():
        raise ValueError(f"Unknown Qoder model. Choose one of: {', '.join(MODELS)}")
    return model


def read_model_key(name: str) -> str:
    """Re-read only at client creation; never persist credentials in run settings."""
    model = normalize_model(name)
    home = os.environ.get("QODER_HOME") or Path(__file__).resolve().parents[2] / "qoder_fandai"
    path = Path(home).expanduser() / ".runtime" / "model-keys.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RuntimeError(
            "Cannot read Qoder credentials. Set QODER_HOME to the proxy project and check npm run status."
        ) from None
    records = data.get("credentials") if isinstance(data, dict) else None
    if isinstance(records, list):
        matches = [r.get("apiKey") for r in records if isinstance(r, dict) and r.get("model") == model]
        if len(matches) == 1 and isinstance(matches[0], str) and matches[0].strip():
            return matches[0].strip()
    raise RuntimeError(f"Missing or ambiguous Qoder credential for {model}. Check the local proxy catalog.")
