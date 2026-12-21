"""SSE client must not hot-loop on non-200 responses or a closed stream.

Regression for the Dec 2026 DisallowedHost flood: a 400 response was logged as
"SSE connected, status: 400", consumed as an ordinary body, then reconnected
immediately in a tight loop (~18/s) because the backoff only ran on raised
exceptions.
"""

import sys
from unittest.mock import AsyncMock, MagicMock

# Same google.cloud stub as tests/test_radio_cog.py (radio_cog -> tts imports it).
_mock_tts = MagicMock()
_mock_tts.TextToSpeechClient = MagicMock()
sys.modules.setdefault("google.cloud.texttospeech", _mock_tts)
sys.modules.setdefault("google.cloud", MagicMock())
sys.modules.setdefault("google", MagicMock())
# radio_cog imports yt_dlp at module scope; not exercised by the SSE loop.
sys.modules.setdefault("yt_dlp", MagicMock())

import aiohttp  # noqa: E402
import pytest  # noqa: E402

from amc_peripheral.bot import knowledge_cog as kc  # noqa: E402
from amc_peripheral.radio import radio_cog as rc  # noqa: E402


class _Content:
    def __init__(self, lines):
        self._lines = list(lines)

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for line in self._lines:
            yield line


class _Resp:
    def __init__(self, status=200, lines=()):
        self.status = status
        self.content = _Content(lines)


class _GetCM:
    def __init__(self, resp):
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, *a):
        return False


class _FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def get(self, *a, **k):
        resp = self._responses[min(self.calls, len(self._responses) - 1)]
        self.calls += 1
        return _GetCM(resp)


def _knowledge_cog():
    bot = MagicMock()
    bot.tree = MagicMock()
    bot.user.id = 12345
    bot.http_session = AsyncMock()
    return kc.KnowledgeCog(bot)


def _radio_cog(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.RADIO_DB_PATH", str(tmp_path / "radio.db")
    )
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.SONG_CACHE_PATH", str(tmp_path / "cache")
    )
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.REQUESTS_PATH", str(tmp_path / "requests")
    )
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.OPENAI_API_KEY_OPENROUTER", "test-key"
    )
    bot = MagicMock()
    bot.tree = MagicMock()
    bot.user.id = 12345
    bot.http_session = AsyncMock()
    bot.get_channel = MagicMock(return_value=None)
    bot.loop = MagicMock()
    bot.loop.create_task = MagicMock()
    return rc.RadioCog(bot)


class _Stop(BaseException):
    """Escapes the loop's ``except Exception`` so the test can inspect the sleep."""


def _stop_after_first_sleep(monkeypatch, module):
    sleeps = []

    async def fake_sleep(delay):
        sleeps.append(delay)
        raise _Stop()

    monkeypatch.setattr(module.asyncio, "sleep", fake_sleep)
    return sleeps


@pytest.mark.asyncio
async def test_knowledge_sse_4xx_parks_instead_of_hot_looping(monkeypatch):
    cog = _knowledge_cog()
    session = _FakeSession([_Resp(status=400)])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    sleeps = _stop_after_first_sleep(monkeypatch, kc)

    with pytest.raises(_Stop):
        await cog._listen_backend_events()

    assert session.calls == 1  # no immediate reconnect
    assert sleeps and 300 <= sleeps[0] <= 331  # 5 min + <=10% jitter


@pytest.mark.asyncio
async def test_knowledge_sse_stream_eof_backs_off(monkeypatch):
    cog = _knowledge_cog()
    session = _FakeSession([_Resp(status=200, lines=[b": keepalive\n"])])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    sleeps = _stop_after_first_sleep(monkeypatch, kc)

    with pytest.raises(_Stop):
        await cog._listen_backend_events()

    assert session.calls == 1
    assert sleeps and 5 <= sleeps[0] <= 5.6  # normal 5 s backoff


@pytest.mark.asyncio
async def test_radio_sse_4xx_parks_instead_of_hot_looping(tmp_path, monkeypatch):
    cog = _radio_cog(tmp_path, monkeypatch)
    session = _FakeSession([_Resp(status=400)])
    monkeypatch.setattr(aiohttp, "ClientSession", lambda *a, **k: session)
    sleeps = _stop_after_first_sleep(monkeypatch, rc)

    with pytest.raises(_Stop):
        await cog._listen_backend_events()

    assert session.calls == 1
    assert sleeps and 300 <= sleeps[0] <= 331
