"""Shared workshop test fixtures.

The fixtures themselves live in ``workshop_support`` so they can be reused by
tests that build an app directly; importing them here registers them with
pytest for the whole suite without duplicating the definitions.
"""

from __future__ import annotations

import os

# The bot cogs build AsyncOpenAI clients at import/init time and the OpenAI SDK
# rejects a client with no api_key. Set a dummy before test modules are imported
# so the suite stays self-contained in CI (no real secret needed).
os.environ.setdefault("OPENAI_API_KEY_OPENROUTER", "test-key")

from workshop_support import client, settings  # noqa: E402, F401

__all__ = ["client", "settings"]
