"""Tests for game_utils.announce_in_game — emoji stripping at the game-chat chokepoint."""

from urllib.parse import parse_qs, urlparse

import pytest

from amc_peripheral import settings
from amc_peripheral.utils.game_utils import (
    CHAT_SEGMENT_CHARS,
    MAX_CHAT_SEGMENTS,
    announce_in_game,
    game_api_request,
)


class _FakeResp:
    status = 200

    async def json(self):
        return {"succeeded": True, "message": "message sent"}


class _FakePostCtx:
    async def __aenter__(self):
        return _FakeResp()

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    def __init__(self):
        self.urls = []

    def post(self, url):
        self.urls.append(str(url))
        return _FakePostCtx()


def _posted_message(url: str) -> str:
    return parse_qs(urlparse(url).query, keep_blank_values=True)["message"][0]


@pytest.mark.asyncio
async def test_announce_strips_emoji():
    """Radio-cog style reply with emoji must reach game chat emoji-free."""
    session = FakeSession()
    await announce_in_game(session, "On it! 🎵 'Song' is downloading now 📻✨")
    msg = _posted_message(session.urls[0])
    assert "🎵" not in msg
    assert "📻" not in msg
    assert "✨" not in msg
    assert "On it!" in msg
    assert "'Song' is downloading now" in msg


@pytest.mark.asyncio
async def test_announce_keeps_ascii_emoticons():
    """ASCII emoticons are preserved (same rule as strip_emoji / PR #34)."""
    session = FakeSession()
    await announce_in_game(session, "Good luck out there! :)")
    assert _posted_message(session.urls[0]) == "Good luck out there! :)"


@pytest.mark.asyncio
async def test_announce_plain_text_untouched():
    session = FakeSession()
    await announce_in_game(session, "plain message, no emoji")
    assert _posted_message(session.urls[0]) == "plain message, no emoji"


@pytest.mark.asyncio
async def test_announce_none_message_no_crash():
    """An empty/None message is a no-op, not an empty chat post."""
    session = FakeSession()
    await announce_in_game(session, None)
    assert session.urls == []


@pytest.mark.asyncio
async def test_announce_preserves_type_and_color_params():
    session = FakeSession()
    await announce_in_game(session, "hello 🎤", type="jingle", color="FEE75C")
    query = parse_qs(urlparse(session.urls[0]).query)
    assert query["type"] == ["jingle"]
    assert query["color"] == ["FEE75C"]


@pytest.mark.asyncio
async def test_announce_does_not_truncate_long_message():
    """Replies go out in full — wrapped across chat lines, never cut (2026-09-13)."""
    long = "Hey Moo! Couldn't dig up the exact command in my notes, sorry. " * 5
    assert len(long) > 140
    session = FakeSession()
    await announce_in_game(session, long)
    posted = " ".join(_posted_message(u) for u in session.urls)
    assert posted == long.strip()
    assert all(len(_posted_message(u)) <= CHAT_SEGMENT_CHARS for u in session.urls)


@pytest.mark.asyncio
async def test_announce_splits_multiline_answer_into_chat_lines():
    """A numbered answer must not arrive as its first line only.

    Motor Town's chat window shows just the first line of a multi-line message,
    so a list sent as one string reads to the player as "she never answered".
    """
    answer = "Just the order, freeman:\n1. Jeju (start)\n2. Seongsan\n3. Ara"
    session = FakeSession()
    await announce_in_game(session, answer)
    posted = [_posted_message(u) for u in session.urls]
    assert posted == [
        "Just the order, freeman:",
        "1. Jeju (start)",
        "2. Seongsan",
        "3. Ara",
    ]
    assert all("\n" not in p for p in posted)


@pytest.mark.asyncio
async def test_announce_caps_chat_flood():
    """More than MAX_CHAT_SEGMENTS lines are capped, with no silent cut mid-line."""
    session = FakeSession()
    await announce_in_game(session, "\n".join(f"line {i}" for i in range(25)))
    assert len(session.urls) == MAX_CHAT_SEGMENTS
    assert _posted_message(session.urls[-1]) == f"line {MAX_CHAT_SEGMENTS - 1}"


@pytest.mark.asyncio
async def test_announce_sends_configured_api_password(monkeypatch):
    """Host Web API password from settings reaches the request (game 0.7.20+).

    While the password is empty the game rejects EVERY request with
    "Invalid password", so in-game replies were being generated and dropped.
    """
    monkeypatch.setattr(settings, "GAME_API_PASSWORD", "hackme")
    session = FakeSession()
    await announce_in_game(session, "hello")
    query = parse_qs(urlparse(session.urls[0]).query)
    assert query["password"] == ["hackme"]


@pytest.mark.asyncio
async def test_announce_password_is_blank_when_unset(monkeypatch):
    """No configured password still sends an explicit (empty) parameter."""
    monkeypatch.setattr(settings, "GAME_API_PASSWORD", "")
    session = FakeSession()
    await announce_in_game(session, "hello")
    query = parse_qs(urlparse(session.urls[0]).query, keep_blank_values=True)
    assert query["password"] == [""]


@pytest.mark.asyncio
async def test_explicit_password_overrides_settings(monkeypatch):
    monkeypatch.setattr(settings, "GAME_API_PASSWORD", "from-settings")
    session = FakeSession()
    await game_api_request(session, "/player/list", method="post", password="explicit")
    query = parse_qs(urlparse(session.urls[0]).query)
    assert query["password"] == ["explicit"]
