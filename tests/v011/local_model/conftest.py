"""Shared path setup for the v0.1.1 local-model tests.

These tests are intentionally independent of the backend test-suite conftest:
they do NOT touch PostgreSQL and do not drop any schema.  Run with:

    backend/.venv/Scripts/python.exe -m pytest tests/v011/local_model -q

The live E2E runner (``run_live_e2e.py``) is separate and does call the real
Ollama runtime and the running OpenSmith 0.1.1 stack.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for path in (
    ROOT / "examples" / "local_model",
    ROOT / "sdks" / "python",
    ROOT / "backend",
    ROOT / "tests" / "v011" / "local_model",
):
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)

# Pricing imports `app.config`; make sure a valid dev/test secret is present even
# if the caller's environment is empty.  No database connection is made here.
os.environ.setdefault("OPENSMITH_ENV", "test")
os.environ.setdefault(
    "OPENSMITH_SECRET_KEY", "opensmith-test-secret-key-0123456789abcdef0123456789abcdef"
)
