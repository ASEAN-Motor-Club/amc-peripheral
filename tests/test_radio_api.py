"""Tests for the radio internal bridge API and existing Discord Activity endpoints."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

from amc_peripheral.db import RadioDB
from amc_peripheral.radio import api as radio_api


def _make_cog(db: RadioDB) -> MagicMock:
    cog = MagicMock()
    cog.db = db
    cog.recent_song_queue = []
    cog.request_song = AsyncMock(return_value=("Initial D - Deja Vu", 210))
    cog._pick_trending_song = AsyncMock(return_value="Nightcall - Kavinsky")
    cog.lq = MagicMock()
    cog.lq.skip_current_track = AsyncMock(return_value=True)
    return cog


@pytest.fixture
def radio_db(tmp_path):
    return RadioDB(str(tmp_path / "radio.db"))


@pytest.fixture
async def api_client(radio_db, monkeypatch):
    monkeypatch.setattr(radio_api.settings, "RADIO_INTERNAL_TOKEN", "secret-bridge-token")
    cog = _make_cog(radio_db)
    async with aiohttp.ClientSession() as http_session:
        app = radio_api.create_api_app(cog, http_session)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            yield client, cog, radio_db
        finally:
            await client.close()


@pytest.mark.asyncio
async def test_internal_endpoints_fail_closed_when_token_unconfigured(
    api_client, monkeypatch
):
    client, _cog, _db = api_client
    monkeypatch.setattr(radio_api.settings, "RADIO_INTERNAL_TOKEN", "")

    for method, path in [
        ("GET", "/api/internal/status"),
        ("GET", "/api/internal/my-requests"),
        ("POST", "/api/internal/queue"),
        ("POST", "/api/internal/like"),
        ("POST", "/api/internal/dislike"),
        ("POST", "/api/internal/skip"),
        ("POST", "/api/internal/queue-trending"),
    ]:
        resp = await client.request(
            method,
            path,
            headers={"X-Internal-Token": ""},
            json={} if method == "POST" else None,
        )
        assert resp.status == 503
        body = await resp.json()
        assert body == {"error": "internal_auth_unconfigured"}


@pytest.mark.asyncio
async def test_internal_endpoints_reject_missing_or_wrong_token(api_client):
    client, _cog, _db = api_client

    for headers in [{}, {"X-Internal-Token": "wrong-token"}]:
        resp = await client.get("/api/internal/status", headers=headers)
        assert resp.status == 401
        assert await resp.json() == {"error": "unauthorized"}

        resp_q = await client.post(
            "/api/internal/queue",
            headers=headers,
            json={"query": "deja vu"},
        )
        assert resp_q.status == 401


@pytest.mark.asyncio
async def test_internal_status_happy_path_and_idle(api_client):
    client, _cog, db = api_client
    db.add_request("111", "Eurobeat Mix", "https://youtu.be/abc", "Alice")
    db.add_like("111", "Deja Vu")
    db.add_like("222", "Deja Vu")

    headers = {"X-Internal-Token": "secret-bridge-token"}
    with (
        patch.object(
            radio_api,
            "get_current_song_metadata",
            AsyncMock(
                return_value={
                    "filename": "/var/lib/radio/requests/Alice-Deja Vu.mp3"
                }
            ),
        ),
        patch.object(radio_api, "get_listener_count", AsyncMock(return_value=7)),
    ):
        resp = await client.get("/api/internal/status", headers=headers)
        assert resp.status == 200
        data = await resp.json()

    assert data["listeners"] == 7
    assert data["now_playing"] == {
        "playing": True,
        "song_title": "Deja Vu",
        "folder": "requests",
        "requester": "Alice",
        "like_count": 2,
    }
    assert len(data["recent_requests"]) == 1
    assert data["recent_requests"][0]["song_title"] == "Eurobeat Mix"
    assert data["recent_requests"][0]["requester_name"] == "Alice"
    assert len(data["top_liked"]) == 1
    assert data["top_liked"][0]["song_title"] == "Deja Vu"
    assert data["top_liked"][0]["like_count"] == 2

    # When nothing is playing
    with (
        patch.object(radio_api, "get_current_song_metadata", AsyncMock(return_value=None)),
        patch.object(radio_api, "get_listener_count", AsyncMock(return_value=0)),
    ):
        resp_idle = await client.get("/api/internal/status", headers=headers)
        assert resp_idle.status == 200
        idle_data = await resp_idle.json()

    assert idle_data["now_playing"] == {
        "playing": False,
        "song_title": None,
        "folder": None,
        "requester": None,
        "like_count": 0,
    }
    assert idle_data["listeners"] == 0


@pytest.mark.asyncio
async def test_internal_queue_happy_path_and_validation(api_client):
    client, cog, _db = api_client
    headers = {"X-Internal-Token": "secret-bridge-token"}

    resp = await client.post(
        "/api/internal/queue",
        headers=headers,
        json={
            "query": "initial d deja vu",
            "requester": "Takumi",
            "discord_id": "999888777",
            "bypass_throttling": True,
        },
    )
    assert resp.status == 200
    assert await resp.json() == {"ok": True, "title": "Initial D - Deja Vu"}
    cog.request_song.assert_awaited_once_with(
        "initial d deja vu",
        requester="Takumi",
        discord_id="999888777",
        bypass_throttling=True,
    )

    # Empty query -> 400
    bad_resp = await client.post(
        "/api/internal/queue",
        headers=headers,
        json={"query": "   ", "requester": "Takumi"},
    )
    assert bad_resp.status == 400

    # Upstream throttle/ban error -> 400 with error message
    cog.request_song = AsyncMock(side_effect=Exception("No, just no"))
    rej_resp = await client.post(
        "/api/internal/queue",
        headers=headers,
        json={"query": "never gonna give you up", "requester": "Takumi"},
    )
    assert rej_resp.status == 400
    assert await rej_resp.json() == {"error": "No, just no"}


@pytest.mark.asyncio
async def test_internal_like_dislike_skip_and_trending(api_client):
    client, cog, db = api_client
    headers = {"X-Internal-Token": "secret-bridge-token"}

    with patch.object(
        radio_api,
        "get_current_song_metadata",
        AsyncMock(return_value={"filename": "/var/lib/radio/requests/Bob-Nightcall.mp3"}),
    ):
        like_resp = await client.post(
            "/api/internal/like",
            headers=headers,
            json={"discord_id": "555"},
        )
        assert like_resp.status == 200
        like_data = await like_resp.json()
        assert like_data == {"ok": True, "song_title": "Nightcall", "like_count": 1}
        assert db.get_song_like_count("Nightcall") == 1

        dislike_resp = await client.post(
            "/api/internal/dislike",
            headers=headers,
            json={"discord_id": "555"},
        )
        assert dislike_resp.status == 200
        dislike_data = await dislike_resp.json()
        assert dislike_data == {"ok": True, "song_title": "Nightcall", "like_count": 0}
        assert db.get_song_like_count("Nightcall") == 0

    # Missing discord_id -> 400
    bad_vote = await client.post(
        "/api/internal/like",
        headers=headers,
        json={},
    )
    assert bad_vote.status == 400

    # Skip & queue-trending
    skip_resp = await client.post("/api/internal/skip", headers=headers)
    assert skip_resp.status == 200
    assert await skip_resp.json() == {"ok": True}
    cog.lq.skip_current_track.assert_awaited_once()

    trend_resp = await client.post("/api/internal/queue-trending", headers=headers)
    assert trend_resp.status == 200
    assert await trend_resp.json() == {"ok": True, "title": "Initial D - Deja Vu"}


@pytest.mark.asyncio
async def test_existing_discord_activity_routes_remain_untouched(api_client):
    client, _cog, _db = api_client
    resp = await client.get("/api/now-playing")
    assert resp.status == 401
    assert await resp.json() == {"error": "unauthorized"}


@pytest.mark.asyncio
async def test_internal_user_requests_matches_identity_and_rerequest_rules(api_client):
    client, cog, db = api_client
    headers = {"X-Internal-Token": "secret-bridge-token"}

    # Auth guard
    unauth = await client.get("/api/internal/my-requests")
    assert unauth.status == 401

    # Seed history:
    # 1. Matched by discord_id (Discord /song_request or web)
    db.add_request("111", "Deja Vu", "https://youtu.be/dejavu", "DiscordAlias")
    # 2. Matched by case-insensitive character name (in-game /song_request has discord_id=None)
    db.add_request(None, "Running in the 90s", "https://youtu.be/90s", "takumi")
    # 3. Older track eligible to re-request
    db.add_request("111", "Night of Fire", "https://youtu.be/fire", "Takumi")
    # 4. Different user's track (must NOT be returned)
    db.add_request("999", "Someone Else Track", "https://youtu.be/other", "Keisuke")

    # Deja Vu is currently playing, Running in the 90s was recently queued
    cog.recent_song_queue = ["Running in the 90s", "Deja Vu"]

    with patch.object(
        radio_api,
        "get_current_song_metadata",
        AsyncMock(return_value={"filename": "/var/lib/radio/requests/DiscordAlias-Deja Vu.webm"}),
    ):
        resp = await client.get(
            "/api/internal/my-requests",
            headers=headers,
            params=[("discord_id", "111"), ("requester_name", "Takumi")],
        )
        assert resp.status == 200
        body = await resp.json()

    assert body["recent_queue_size"] == 2
    by_title = {item["song_title"]: item for item in body["requests"]}
    assert set(by_title) == {"Deja Vu", "Running in the 90s", "Night of Fire"}

    assert by_title["Deja Vu"]["can_rerequest"] is False
    assert by_title["Deja Vu"]["blocked_reason"] == "now_playing"

    assert by_title["Running in the 90s"]["can_rerequest"] is False
    assert by_title["Running in the 90s"]["blocked_reason"] == "recently_queued"

    assert by_title["Night of Fire"]["can_rerequest"] is True
    assert by_title["Night of Fire"]["blocked_reason"] is None

    # No identity filters -> empty list
    empty_resp = await client.get("/api/internal/my-requests", headers=headers)
    assert empty_resp.status == 200
    assert await empty_resp.json() == {"requests": [], "recent_queue_size": 2}


@pytest.mark.asyncio
async def test_internal_status_includes_queued_songs_with_requester(api_client):
    client, cog, _db = api_client
    headers = {"X-Internal-Token": "secret-bridge-token"}
    cog.lq.get_queue_length = AsyncMock(return_value=2)
    cog.recent_queue_entries = [
        {"song_title": "Already Playing", "song_url": "https://youtu.be/0", "requester_name": "Alice"},
        {"song_title": "Gas Gas Gas", "song_url": "https://youtu.be/1", "requester_name": "Bob"},
        {"song_title": "Deja Vu", "song_url": "https://youtu.be/2", "requester_name": "Charlie"},
    ]

    with (
        patch.object(radio_api, "get_current_song_metadata", AsyncMock(return_value=None)),
        patch.object(radio_api, "get_listener_count", AsyncMock(return_value=5)),
    ):
        resp = await client.get("/api/internal/status", headers=headers)

    assert resp.status == 200
    body = await resp.json()
    assert body["queued_songs"] == [
        {
            "position": 1,
            "song_title": "Gas Gas Gas",
            "song_url": "https://youtu.be/1",
            "requester_name": "Bob",
        },
        {
            "position": 2,
            "song_title": "Deja Vu",
            "song_url": "https://youtu.be/2",
            "requester_name": "Charlie",
        },
    ]


@pytest.mark.asyncio
async def test_internal_status_queued_songs_falls_back_to_recent_requests(api_client):
    client, cog, db = api_client
    headers = {"X-Internal-Token": "secret-bridge-token"}
    cog.lq.get_queue_length = AsyncMock(return_value=2)
    cog.recent_queue_entries = []

    db.add_request(
        discord_id="1",
        song_title="First Queued",
        song_url="https://youtu.be/a",
        requester_name="Alice",
    )
    db.add_request(
        discord_id="2",
        song_title="Second Queued",
        song_url="https://youtu.be/b",
        requester_name="Bob",
    )

    with (
        patch.object(radio_api, "get_current_song_metadata", AsyncMock(return_value=None)),
        patch.object(radio_api, "get_listener_count", AsyncMock(return_value=2)),
    ):
        resp = await client.get("/api/internal/status", headers=headers)

    assert resp.status == 200
    body = await resp.json()
    assert body["queued_songs"] == [
        {
            "position": 1,
            "song_title": "First Queued",
            "song_url": "https://youtu.be/a",
            "requester_name": "Alice",
        },
        {
            "position": 2,
            "song_title": "Second Queued",
            "song_url": "https://youtu.be/b",
            "requester_name": "Bob",
        },
    ]


@pytest.mark.asyncio
async def test_internal_playlists_crud_reorder_and_play(api_client):
    client, cog, _db = api_client
    cog.PLAYLIST_PLAY_CAP = 10
    cog._play_user_playlist = AsyncMock()
    cog.bot = MagicMock()
    cog.bot.loop = None
    headers = {"X-Internal-Token": "secret-bridge-token"}

    # Create playlist for user 111
    create_resp = await client.post(
        "/api/internal/playlists",
        headers=headers,
        json={"discord_id": "111", "name": "Eurobeat Mix"},
    )
    assert create_resp.status == 201
    pl = (await create_resp.json())["playlist"]
    pl_id = pl["id"]
    assert pl["name"] == "eurobeat mix"

    # Add two songs
    s1 = await client.post(
        f"/api/internal/playlists/{pl_id}/songs",
        headers=headers,
        json={"discord_id": "111", "query": "Gas Gas Gas", "title": "Manuel - Gas Gas Gas"},
    )
    assert s1.status == 201
    s2 = await client.post(
        f"/api/internal/playlists/{pl_id}/songs",
        headers=headers,
        json={"discord_id": "111", "query": "Deja Vu"},
    )
    assert s2.status == 201
    songs = (await s2.json())["songs"]
    assert [s["song_title"] for s in songs] == ["Manuel - Gas Gas Gas", "Deja Vu"]

    # Reorder second song up
    re_resp = await client.post(
        f"/api/internal/playlists/{pl_id}/reorder",
        headers=headers,
        json={"discord_id": "111", "song_id": songs[1]["id"], "direction": "up"},
    )
    assert re_resp.status == 200
    re_songs = (await re_resp.json())["songs"]
    assert [s["song_title"] for s in re_songs] == ["Deja Vu", "Manuel - Gas Gas Gas"]

    # Non-owner cannot rename or delete, but can view and play
    forbid_resp = await client.patch(
        f"/api/internal/playlists/{pl_id}",
        headers=headers,
        json={"discord_id": "222", "name": "hijacked"},
    )
    assert forbid_resp.status == 403

    list_resp = await client.get("/api/internal/playlists/list?discord_id=222", headers=headers)
    assert list_resp.status == 200
    list_data = await list_resp.json()
    assert list_data["my_playlists"] == []
    assert len(list_data["community_playlists"]) == 1

    play_resp = await client.post(
        f"/api/internal/playlists/{pl_id}/play",
        headers=headers,
        json={"requester": "OtherDriver"},
    )
    assert play_resp.status == 200
    assert await play_resp.json() == {
        "ok": True,
        "playlist": "eurobeat mix",
        "total": 2,
        "queued": 2,
    }
    cog._play_user_playlist.assert_called_once()

    # Owner renames, removes one song, clears, and deletes
    rename_resp = await client.patch(
        f"/api/internal/playlists/{pl_id}",
        headers=headers,
        json={"discord_id": "111", "name": "Night Run"},
    )
    assert rename_resp.status == 200
    assert (await rename_resp.json())["playlist"]["name"] == "night run"

    rem_resp = await client.delete(
        f"/api/internal/playlists/{pl_id}/songs/{re_songs[0]['id']}",
        headers=headers,
        json={"discord_id": "111"},
    )
    assert rem_resp.status == 200
    assert len((await rem_resp.json())["songs"]) == 1

    clr_resp = await client.post(
        f"/api/internal/playlists/{pl_id}/clear",
        headers=headers,
        json={"discord_id": "111"},
    )
    assert clr_resp.status == 200
    assert (await clr_resp.json())["removed"] == 1

    del_resp = await client.delete(
        f"/api/internal/playlists/{pl_id}",
        headers=headers,
        json={"discord_id": "111"},
    )
    assert del_resp.status == 200
