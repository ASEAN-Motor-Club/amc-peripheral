"""Radio Web Interface — aiohttp REST API.

Thin HTTP API that exposes radio actions for the SvelteKit Discord Activity.
Runs alongside the Discord bot in the same event loop, sharing RadioCog.

Auth: Discord OAuth2 code exchange + access_token validation via Discord API.
"""
import asyncio
import hmac
import inspect
import logging
from functools import wraps
from typing import Any

import aiohttp
from aiohttp import web

from amc_peripheral import settings
from amc_peripheral.radio.radio_server import (
    get_current_song_metadata,
    get_listener_count,
    parse_song_info,
)
from amc_peripheral.settings import (
    DISCORD_CLIENT_ID,
    DISCORD_CLIENT_SECRET,
    DJ_ROLE_ID,
    GUILD_ID,
    RADIO_API_HOST,
)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------
DISCORD_API = "https://discord.com/api/v10"


async def _discord_user(session: aiohttp.ClientSession, access_token: str) -> dict | None:
    """Fetch the authenticated Discord user from an OAuth2 access_token."""
    async with session.get(
        f"{DISCORD_API}/users/@me",
        headers={"Authorization": f"Bearer {access_token}"},
    ) as resp:
        if resp.status != 200:
            return None
        return await resp.json()


async def _discord_guild_member(
    session: aiohttp.ClientSession, access_token: str, guild_id: int
) -> dict | None:
    """Fetch the user's guild member object (includes roles)."""
    async with session.get(
        f"{DISCORD_API}/users/@me/guilds/{guild_id}/member",
        headers={"Authorization": f"Bearer {access_token}"},
    ) as resp:
        if resp.status != 200:
            return None
        return await resp.json()


def require_auth(fn):
    """Decorator: validate Bearer token, attach user + member to request."""

    @wraps(fn)
    async def wrapper(request: web.Request) -> web.Response:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return web.json_response({"error": "unauthorized"}, status=401)
        access_token = auth_header[7:]

        http_session: aiohttp.ClientSession = request.app["http_session"]

        user = await _discord_user(http_session, access_token)
        if not user:
            return web.json_response({"error": "invalid_token"}, status=401)

        member = await _discord_guild_member(http_session, access_token, GUILD_ID)

        request["discord_user"] = user
        request["discord_member"] = member
        request["access_token"] = access_token
        return await fn(request)

    return wrapper


def require_loopback(fn):
    """Internal endpoints: loopback peers only (same-host bots, e.g. Annie).

    The API server binds to 127.0.0.1, so this is a belt-and-braces check.
    """

    @wraps(fn)
    async def wrapper(request: web.Request) -> web.Response:
        peer = request.remote or ""
        if peer not in ("127.0.0.1", "::1"):
            return web.json_response({"error": "forbidden"}, status=403)
        return await fn(request)

    return wrapper


def require_internal_auth(fn):
    """Verify X-Internal-Token via hmac.compare_digest; fail closed when unset."""

    @wraps(fn)
    async def wrapper(request: web.Request) -> web.Response:
        expected = (getattr(settings, "RADIO_INTERNAL_TOKEN", "") or "").strip()
        if not expected:
            return web.json_response(
                {"error": "internal_auth_unconfigured"}, status=503
            )
        provided = request.headers.get("X-Internal-Token", "")
        if not provided or not hmac.compare_digest(provided, expected):
            return web.json_response({"error": "unauthorized"}, status=401)
        return await fn(request)

    return wrapper


def _is_dj_or_admin(request: web.Request) -> bool:
    """Check if the authenticated user has DJ or admin role."""
    member = request.get("discord_member")
    if not member:
        return False
    roles = member.get("roles", [])
    return str(DJ_ROLE_ID) in roles


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

async def handle_token_exchange(request: web.Request) -> web.Response:
    """Exchange a Discord OAuth2 authorization code for an access_token."""
    body = await request.json()
    code = body.get("code")
    if not code:
        return web.json_response({"error": "missing code"}, status=400)

    # For Discord Activities, redirect_uri must be the discordsays proxy URL
    redirect_uri = f"https://{DISCORD_CLIENT_ID}.discordsays.com"

    http_session: aiohttp.ClientSession = request.app["http_session"]
    async with http_session.post(
        f"{DISCORD_API}/oauth2/token",
        data={
            "client_id": DISCORD_CLIENT_ID,
            "client_secret": DISCORD_CLIENT_SECRET,
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    ) as resp:
        data = await resp.json()
        if resp.status != 200:
            log.warning(f"Token exchange failed: {data}")
            return web.json_response({"error": "token_exchange_failed", "detail": data}, status=400)
        return web.json_response({"access_token": data["access_token"]})


@require_auth
async def handle_now_playing(request: web.Request) -> web.Response:
    """Get the currently playing song + like count."""
    http_session: aiohttp.ClientSession = request.app["http_session"]
    cog = request.app["radio_cog"]

    metadata = await get_current_song_metadata(http_session)
    if not metadata:
        return web.json_response({"playing": False})

    song_info = parse_song_info(metadata)
    if not song_info:
        return web.json_response({"playing": False})

    like_count = cog.db.get_song_like_count(song_info["song_title"])
    return web.json_response({
        "playing": True,
        "song_title": song_info["song_title"],
        "folder": song_info["folder"],
        "requester": song_info["requester"],
        "like_count": like_count,
    })


@require_auth
async def handle_queue_song(request: web.Request) -> web.Response:
    """Queue a song by search query or YouTube link."""
    body = await request.json()
    query = body.get("query", "").strip()
    if not query:
        return web.json_response({"error": "missing query"}, status=400)

    cog = request.app["radio_cog"]
    user = request["discord_user"]
    requester = user.get("global_name") or user.get("username", "Web User")
    discord_id = user.get("id")

    bypass = _is_dj_or_admin(request)

    try:
        title, _ = await cog.request_song(
            query,
            requester=requester,
            discord_id=discord_id,
            bypass_throttling=bypass,
        )
        return web.json_response({"ok": True, "title": title})
    except Exception as e:  # noqa: BLE001
        return web.json_response({"error": str(e)}, status=400)


@require_auth
async def handle_skip(request: web.Request) -> web.Response:
    """Skip the current track."""
    cog = request.app["radio_cog"]
    http_session: aiohttp.ClientSession = request.app["http_session"]
    await cog.lq.skip_current_track(http_session, "song_requests")
    return web.json_response({"ok": True})


@require_auth
async def handle_like(request: web.Request) -> web.Response:
    """Like the currently playing song."""
    cog = request.app["radio_cog"]
    http_session: aiohttp.ClientSession = request.app["http_session"]
    user = request["discord_user"]

    metadata = await get_current_song_metadata(http_session)
    if not metadata:
        return web.json_response({"error": "nothing playing"}, status=400)

    song_info = parse_song_info(metadata)
    if not song_info:
        return web.json_response({"error": "cannot identify song"}, status=400)

    cog.db.add_like(discord_id=user["id"], song_title=song_info["song_title"])
    return web.json_response({"ok": True, "song_title": song_info["song_title"]})


@require_auth
async def handle_dislike(request: web.Request) -> web.Response:
    """Dislike the currently playing song."""
    cog = request.app["radio_cog"]
    http_session: aiohttp.ClientSession = request.app["http_session"]
    user = request["discord_user"]

    metadata = await get_current_song_metadata(http_session)
    if not metadata:
        return web.json_response({"error": "nothing playing"}, status=400)

    song_info = parse_song_info(metadata)
    if not song_info:
        return web.json_response({"error": "cannot identify song"}, status=400)

    cog.db.add_dislike(discord_id=user["id"], song_title=song_info["song_title"])
    return web.json_response({"ok": True, "song_title": song_info["song_title"]})


@require_auth
async def handle_recent_requests(request: web.Request) -> web.Response:
    """Get recent song requests."""
    cog = request.app["radio_cog"]
    limit = int(request.query.get("limit", "20"))
    rows = cog.db.get_recent_requests(limit=limit)
    return web.json_response({"requests": rows})


@require_auth
async def handle_top_liked(request: web.Request) -> web.Response:
    """Get top liked songs."""
    cog = request.app["radio_cog"]
    limit = int(request.query.get("limit", "10"))
    top = cog.db.get_top_liked_songs(limit=limit)
    return web.json_response({"songs": top})


@require_auth
async def handle_queue_trending(request: web.Request) -> web.Response:
    """Queue a trending song from Last.fm."""
    cog = request.app["radio_cog"]
    try:
        song_query = await cog._pick_trending_song()
        title, _ = await cog.request_song(
            song_query,
            requester="DJ Annie",
            discord_id=None,
            bypass_throttling=True,
            reject_non_music=True,
        )
        cog.db.add_auto_queue(song_title=str(title))
        return web.json_response({"ok": True, "title": title})
    except Exception as e:  # noqa: BLE001
        return web.json_response({"error": str(e)}, status=400)


# ---------------------------------------------------------------------------
# Phase 2 stubs
# ---------------------------------------------------------------------------

async def _phase2_stub(_request: web.Request) -> web.Response:
    return web.json_response(
        {"error": "not_implemented", "message": "Coming in Phase 2"},
        status=501,
    )


# ---------------------------------------------------------------------------
# Internal endpoints — loopback-only (same-host bots, e.g. Annie's knowledge cog)
# ---------------------------------------------------------------------------


@require_loopback
async def handle_internal_playlists(request: web.Request) -> web.Response:
    """List all playlist names (any owner) for autocomplete/tool use."""
    names = request.app["radio_cog"].db.get_playlist_names()
    return web.json_response({"playlists": names})


@require_loopback
async def handle_internal_queue_playlist(request: web.Request) -> web.Response:
    """Queue a playlist by name (any owner) into the song request flow."""
    try:
        data = await request.json()
    except Exception:  # noqa: BLE001 - malformed body is just a 400
        return web.json_response({"error": "bad_json"}, status=400)
    name = str(data.get("name") or "").strip()
    requester = str(data.get("requester") or "DJ Annie").strip() or "DJ Annie"
    if not name:
        return web.json_response({"error": "missing_name"}, status=400)
    cog = request.app["radio_cog"]
    matches = cog.db.find_playlists_by_name(name)
    if not matches:
        return web.json_response({"error": "not_found", "name": name}, status=404)
    pl = matches[0]
    songs = cog.db.get_playlist_songs(pl["id"])
    if not songs:
        return web.json_response(
            {"error": "empty_playlist", "playlist": pl["name"]}, status=400
        )
    # _play_user_playlist caps internally at PLAYLIST_PLAY_CAP and notifies.
    async def _notify(msg: str):
        log.info(f"playlist queue (internal, owner={pl['discord_id']}): {msg}")

    cog.bot.loop.create_task(
        cog._play_user_playlist(songs, requester, _notify)
    )
    return web.json_response({
        "ok": True,
        "playlist": pl["name"],
        "total": len(songs),
        "queued": min(len(songs), cog.PLAYLIST_PLAY_CAP),
    })


# ---------------------------------------------------------------------------
# Internal service bridge — X-Internal-Token protected (cross-host backend)
# ---------------------------------------------------------------------------


async def _safe_queue_length(cog: Any, http_session: aiohttp.ClientSession) -> int:
    """Query Liquidsoap's pending song_requests queue length safely."""
    lq = getattr(cog, "lq", None)
    fn = getattr(lq, "get_queue_length", None)
    if fn is None:
        return 0
    try:
        res = fn(http_session, "song_requests")
        if inspect.isawaitable(res):
            res = await res
        return max(0, int(res or 0))
    except Exception:  # noqa: BLE001 - treat Liquidsoap probe failure as empty queue
        return 0


def _build_queued_songs(
    cog: Any,
    queue_len: int,
    recent_requests: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build ordered upcoming queued songs with requester attribution."""
    if queue_len <= 0:
        return []

    entries = list(getattr(cog, "recent_queue_entries", []) or [])
    selected: list[dict[str, Any]]
    if len(entries) >= queue_len:
        selected = entries[-queue_len:]
    elif recent_requests:
        # Fallback after bot restart: recent_requests is newest-first, so reversing the
        # latest `queue_len` rows restores FIFO playback order.
        selected = list(reversed(recent_requests[:queue_len]))
    else:
        titles = list(getattr(cog, "recent_song_queue", []) or [])[-queue_len:]
        selected = [
            {"song_title": str(title), "song_url": None, "requester_name": None}
            for title in titles
        ]

    return [
        {
            "position": idx + 1,
            "song_title": str(item.get("song_title") or ""),
            "song_url": item.get("song_url"),
            "requester_name": item.get("requester_name") or None,
        }
        for idx, item in enumerate(selected)
        if item.get("song_title")
    ]


@require_internal_auth
async def handle_internal_status(request: web.Request) -> web.Response:
    """Return live radio status, listener count, queued songs, recent requests, and top liked."""
    http_session: aiohttp.ClientSession = request.app["http_session"]
    cog = request.app["radio_cog"]

    metadata, listeners, queue_len = await asyncio.gather(
        get_current_song_metadata(http_session),
        get_listener_count(http_session),
        _safe_queue_length(cog, http_session),
    )
    song_info = parse_song_info(metadata) if metadata else None
    if song_info:
        like_count = cog.db.get_song_like_count(song_info["song_title"])
        now_playing = {
            "playing": True,
            "song_title": song_info["song_title"],
            "folder": song_info["folder"],
            "requester": song_info["requester"],
            "like_count": like_count,
        }
    else:
        now_playing = {
            "playing": False,
            "song_title": None,
            "folder": None,
            "requester": None,
            "like_count": 0,
        }

    recent_requests = cog.db.get_recent_requests(limit=20)
    top_liked = cog.db.get_top_liked_songs(limit=10)
    queued_songs = _build_queued_songs(cog, queue_len, recent_requests)
    return web.json_response({
        "now_playing": now_playing,
        "listeners": int(listeners or 0),
        "queued_songs": queued_songs,
        "recent_requests": recent_requests,
        "top_liked": top_liked,
    })


@require_internal_auth
async def handle_internal_user_requests(request: web.Request) -> web.Response:
    """Return a player's previous song requests and AMC Radio re-request eligibility."""
    http_session: aiohttp.ClientSession = request.app["http_session"]
    cog = request.app["radio_cog"]

    discord_id = (request.query.get("discord_id") or "").strip() or None
    requester_names = [
        name.strip()
        for name in request.query.getall("requester_name", [])
        if name and name.strip()
    ]
    try:
        limit = max(1, min(int(request.query.get("limit", "30")), 50))
    except (TypeError, ValueError):
        limit = 30

    rows = cog.db.get_requests_for_player(
        discord_id=discord_id,
        requester_names=requester_names,
        limit=limit,
    )

    metadata = await get_current_song_metadata(http_session)
    song_info = parse_song_info(metadata) if metadata else None
    now_playing_title = (
        str(song_info["song_title"]).lower().strip()
        if song_info and song_info.get("song_title")
        else None
    )
    recent_titles = {
        str(title).lower().strip()
        for title in getattr(cog, "recent_song_queue", [])
        if title
    }

    enriched: list[dict[str, Any]] = []
    for row in rows:
        norm_title = str(row.get("song_title") or "").lower().strip()
        if now_playing_title and norm_title == now_playing_title:
            can_rerequest = False
            blocked_reason = "now_playing"
        elif norm_title and norm_title in recent_titles:
            can_rerequest = False
            blocked_reason = "recently_queued"
        else:
            can_rerequest = True
            blocked_reason = None
        enriched.append({
            **row,
            "can_rerequest": can_rerequest,
            "blocked_reason": blocked_reason,
        })

    return web.json_response({
        "requests": enriched,
        "recent_queue_size": len(recent_titles),
    })


@require_internal_auth
async def handle_internal_queue(request: web.Request) -> web.Response:
    """Queue a song on behalf of an authenticated dashboard user."""
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return web.json_response({"error": "bad_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "bad_json"}, status=400)

    query = str(body.get("query") or "").strip()
    if not query:
        return web.json_response({"error": "missing query"}, status=400)

    requester = str(body.get("requester") or "").strip() or "Web User"
    raw_discord_id = body.get("discord_id")
    discord_id = str(raw_discord_id).strip() if raw_discord_id is not None else None
    if discord_id == "":
        discord_id = None
    bypass = bool(body.get("bypass_throttling", False))

    cog = request.app["radio_cog"]
    try:
        title, _ = await cog.request_song(
            query,
            requester=requester,
            discord_id=discord_id,
            bypass_throttling=bypass,
        )
        return web.json_response({"ok": True, "title": title})
    except Exception as e:  # noqa: BLE001
        return web.json_response({"error": str(e)}, status=400)


async def _handle_internal_vote(request: web.Request, is_like: bool) -> web.Response:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return web.json_response({"error": "bad_json"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "bad_json"}, status=400)

    discord_id = str(body.get("discord_id") or "").strip()
    if not discord_id:
        return web.json_response({"error": "missing discord_id"}, status=400)

    cog = request.app["radio_cog"]
    http_session: aiohttp.ClientSession = request.app["http_session"]
    metadata = await get_current_song_metadata(http_session)
    if not metadata:
        return web.json_response({"error": "nothing playing"}, status=400)

    song_info = parse_song_info(metadata)
    if not song_info:
        return web.json_response({"error": "cannot identify song"}, status=400)

    song_title = song_info["song_title"]
    if is_like:
        cog.db.add_like(discord_id=discord_id, song_title=song_title)
    else:
        cog.db.add_dislike(discord_id=discord_id, song_title=song_title)
    like_count = cog.db.get_song_like_count(song_title)
    return web.json_response({
        "ok": True,
        "song_title": song_title,
        "like_count": like_count,
    })


@require_internal_auth
async def handle_internal_like(request: web.Request) -> web.Response:
    """Like the currently playing song for a given discord_id."""
    return await _handle_internal_vote(request, is_like=True)


@require_internal_auth
async def handle_internal_dislike(request: web.Request) -> web.Response:
    """Dislike the currently playing song for a given discord_id."""
    return await _handle_internal_vote(request, is_like=False)


@require_internal_auth
async def handle_internal_skip(request: web.Request) -> web.Response:
    """Skip the current track (admin-gated by backend)."""
    cog = request.app["radio_cog"]
    http_session: aiohttp.ClientSession = request.app["http_session"]
    skipped = await cog.lq.skip_current_track(http_session, "song_requests")
    if skipped is False:
        return web.json_response({"error": "skip_failed"}, status=502)
    return web.json_response({"ok": True})


@require_internal_auth
async def handle_internal_queue_trending(request: web.Request) -> web.Response:
    """Queue a trending song from Last.fm (admin-gated by backend)."""
    cog = request.app["radio_cog"]
    try:
        song_query = await cog._pick_trending_song()
        title, _ = await cog.request_song(
            song_query,
            requester="DJ Annie",
            discord_id=None,
            bypass_throttling=True,
            reject_non_music=True,
        )
        cog.db.add_auto_queue(song_title=str(title))
        return web.json_response({"ok": True, "title": title})
    except Exception as e:  # noqa: BLE001
        return web.json_response({"error": str(e)}, status=400)


def _parse_int_id(raw: str) -> int | None:
    try:
        val = int(raw)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


async def _read_json_body(request: web.Request) -> dict[str, Any]:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


@require_internal_auth
async def handle_internal_playlists_list(request: web.Request) -> web.Response:
    """Return user's playlists and community playlists."""
    cog = request.app["radio_cog"]
    discord_id = (request.query.get("discord_id") or "").strip()
    all_rows = cog.db.get_all_playlists()
    my_playlists = [row for row in all_rows if discord_id and str(row["discord_id"]) == discord_id]
    community_playlists = [
        row for row in all_rows if not discord_id or str(row["discord_id"]) != discord_id
    ]
    cap = int(getattr(cog, "PLAYLIST_PLAY_CAP", 10))
    return web.json_response({
        "my_playlists": my_playlists,
        "community_playlists": community_playlists,
        "play_cap": cap,
    })


@require_internal_auth
async def handle_internal_playlist_detail(request: web.Request) -> web.Response:
    """Return a single playlist and its ordered songs."""
    playlist_id = _parse_int_id(request.match_info.get("playlist_id", ""))
    if playlist_id is None:
        return web.json_response({"error": "invalid_playlist_id"}, status=400)
    cog = request.app["radio_cog"]
    pl = cog.db.get_playlist_by_id(playlist_id)
    if not pl:
        return web.json_response({"error": "not_found"}, status=404)
    discord_id = (request.query.get("discord_id") or "").strip()
    songs = cog.db.get_playlist_songs(playlist_id)
    return web.json_response({
        "playlist": {**pl, "song_count": len(songs)},
        "songs": songs,
        "is_owner": bool(discord_id and str(pl["discord_id"]) == discord_id),
        "play_cap": int(getattr(cog, "PLAYLIST_PLAY_CAP", 10)),
    })


@require_internal_auth
async def handle_internal_playlist_create(request: web.Request) -> web.Response:
    """Create a new user playlist."""
    body = await _read_json_body(request)
    discord_id = str(body.get("discord_id") or "").strip()
    name = str(body.get("name") or "").strip()
    if not discord_id:
        return web.json_response({"error": "missing_discord_id"}, status=400)
    if not name or len(name) > 80:
        return web.json_response({"error": "invalid_name"}, status=400)
    cog = request.app["radio_cog"]
    try:
        pk = cog.db.create_playlist(discord_id=discord_id, name=name)
    except Exception as e:  # noqa: BLE001
        return web.json_response({"error": str(e)}, status=409)
    pl = cog.db.get_playlist_by_id(pk)
    return web.json_response({"ok": True, "playlist": {**(pl or {}), "song_count": 0}}, status=201)


def _require_owned_playlist(
    cog: Any,
    raw_playlist_id: str,
    discord_id: str,
) -> tuple[dict[str, Any] | None, web.Response | None]:
    playlist_id = _parse_int_id(raw_playlist_id)
    if playlist_id is None:
        return None, web.json_response({"error": "invalid_playlist_id"}, status=400)
    if not discord_id:
        return None, web.json_response({"error": "missing_discord_id"}, status=400)
    pl = cog.db.get_playlist_by_id(playlist_id)
    if not pl:
        return None, web.json_response({"error": "not_found"}, status=404)
    if str(pl["discord_id"]) != discord_id:
        return None, web.json_response({"error": "forbidden"}, status=403)
    return pl, None


@require_internal_auth
async def handle_internal_playlist_rename(request: web.Request) -> web.Response:
    """Rename an owned playlist."""
    body = await _read_json_body(request)
    discord_id = str(body.get("discord_id") or "").strip()
    name = str(body.get("name") or "").strip()
    if not name or len(name) > 80:
        return web.json_response({"error": "invalid_name"}, status=400)
    cog = request.app["radio_cog"]
    pl, err_resp = _require_owned_playlist(
        cog, request.match_info.get("playlist_id", ""), discord_id
    )
    if err_resp is not None:
        return err_resp
    assert pl is not None
    playlist_id = int(pl["id"])
    err = cog.db.rename_playlist_by_id(discord_id, playlist_id, name)
    if err:
        return web.json_response({"error": err}, status=409)
    updated = cog.db.get_playlist_by_id(playlist_id)
    songs = cog.db.get_playlist_songs(playlist_id)
    return web.json_response({"ok": True, "playlist": {**(updated or {}), "song_count": len(songs)}})


@require_internal_auth
async def handle_internal_playlist_delete(request: web.Request) -> web.Response:
    """Delete an owned playlist."""
    body = await _read_json_body(request)
    discord_id = str(body.get("discord_id") or request.query.get("discord_id") or "").strip()
    cog = request.app["radio_cog"]
    pl, err_resp = _require_owned_playlist(
        cog, request.match_info.get("playlist_id", ""), discord_id
    )
    if err_resp is not None:
        return err_resp
    assert pl is not None
    cog.db.delete_playlist_by_id(discord_id, int(pl["id"]))
    return web.json_response({"ok": True})


@require_internal_auth
async def handle_internal_playlist_add_song(request: web.Request) -> web.Response:
    """Add a song query/title to an owned playlist."""
    body = await _read_json_body(request)
    discord_id = str(body.get("discord_id") or "").strip()
    query = str(body.get("query") or "").strip()
    title = str(body.get("title") or query).strip()
    if not query or len(query) > 200:
        return web.json_response({"error": "invalid_query"}, status=400)
    cog = request.app["radio_cog"]
    pl, err_resp = _require_owned_playlist(
        cog, request.match_info.get("playlist_id", ""), discord_id
    )
    if err_resp is not None:
        return err_resp
    assert pl is not None
    playlist_id = int(pl["id"])
    song_pk = cog.db.add_song_to_playlist(playlist_id, song_query=query, song_title=title[:200])
    if song_pk is None:
        return web.json_response({"error": "insert_failed"}, status=500)
    songs = cog.db.get_playlist_songs(playlist_id)
    added = next((s for s in songs if s["id"] == song_pk), None)
    return web.json_response({"ok": True, "song": added, "songs": songs}, status=201)


@require_internal_auth
async def handle_internal_playlist_remove_song(request: web.Request) -> web.Response:
    """Remove a song by id from an owned playlist."""
    song_id = _parse_int_id(request.match_info.get("song_id", ""))
    if song_id is None:
        return web.json_response({"error": "invalid_song_id"}, status=400)
    body = await _read_json_body(request)
    discord_id = str(body.get("discord_id") or request.query.get("discord_id") or "").strip()
    cog = request.app["radio_cog"]
    pl, err_resp = _require_owned_playlist(
        cog, request.match_info.get("playlist_id", ""), discord_id
    )
    if err_resp is not None:
        return err_resp
    assert pl is not None
    playlist_id = int(pl["id"])
    removed = cog.db.remove_playlist_songs(playlist_id, [song_id])
    if not removed:
        return web.json_response({"error": "song_not_found"}, status=404)
    songs = cog.db.get_playlist_songs(playlist_id)
    return web.json_response({"ok": True, "songs": songs})


@require_internal_auth
async def handle_internal_playlist_reorder(request: web.Request) -> web.Response:
    """Move a song up or down in an owned playlist."""
    body = await _read_json_body(request)
    discord_id = str(body.get("discord_id") or "").strip()
    song_id = _parse_int_id(str(body.get("song_id") or ""))
    direction = str(body.get("direction") or "").strip().lower()
    if song_id is None or direction not in ("up", "down"):
        return web.json_response({"error": "invalid_reorder_params"}, status=400)
    cog = request.app["radio_cog"]
    pl, err_resp = _require_owned_playlist(
        cog, request.match_info.get("playlist_id", ""), discord_id
    )
    if err_resp is not None:
        return err_resp
    assert pl is not None
    playlist_id = int(pl["id"])
    moved = cog.db.reorder_playlist_song(playlist_id, song_id, direction)
    songs = cog.db.get_playlist_songs(playlist_id)
    return web.json_response({"ok": True, "moved": moved, "songs": songs})


@require_internal_auth
async def handle_internal_playlist_clear(request: web.Request) -> web.Response:
    """Clear all songs from an owned playlist."""
    body = await _read_json_body(request)
    discord_id = str(body.get("discord_id") or "").strip()
    cog = request.app["radio_cog"]
    pl, err_resp = _require_owned_playlist(
        cog, request.match_info.get("playlist_id", ""), discord_id
    )
    if err_resp is not None:
        return err_resp
    assert pl is not None
    removed = cog.db.clear_playlist_songs(int(pl["id"]))
    return web.json_response({"ok": True, "removed": removed, "songs": []})


@require_internal_auth
async def handle_internal_playlist_play(request: web.Request) -> web.Response:
    """Queue songs from a playlist (any owner) asynchronously."""
    playlist_id = _parse_int_id(request.match_info.get("playlist_id", ""))
    if playlist_id is None:
        return web.json_response({"error": "invalid_playlist_id"}, status=400)
    body = await _read_json_body(request)
    requester = str(body.get("requester") or "Dashboard Listener").strip() or "Dashboard Listener"
    cog = request.app["radio_cog"]
    pl = cog.db.get_playlist_by_id(playlist_id)
    if not pl:
        return web.json_response({"error": "not_found"}, status=404)
    songs = cog.db.get_playlist_songs(playlist_id)
    if not songs:
        return web.json_response({"error": "empty_playlist", "playlist": pl["name"]}, status=400)

    async def _notify(msg: str) -> None:
        log.info("playlist queue (dashboard, id=%s): %s", playlist_id, msg)

    coro = cog._play_user_playlist(songs, requester, _notify)
    bot_loop = getattr(getattr(cog, "bot", None), "loop", None)
    if isinstance(bot_loop, asyncio.AbstractEventLoop):
        bot_loop.create_task(coro)
    else:
        asyncio.create_task(coro)

    cap = int(getattr(cog, "PLAYLIST_PLAY_CAP", 10))
    return web.json_response({
        "ok": True,
        "playlist": pl["name"],
        "total": len(songs),
        "queued": min(len(songs), cap),
    })


# ---------------------------------------------------------------------------
# CORS middleware
# ---------------------------------------------------------------------------

@web.middleware
async def cors_middleware(request: web.Request, handler: Any) -> web.Response:
    if request.method == "OPTIONS":
        resp = web.Response(status=204)
    else:
        try:
            resp = await handler(request)
        except web.HTTPException as ex:
            resp = ex
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    return resp


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------

def create_api_app(
    radio_cog: Any,
    http_session: aiohttp.ClientSession,
) -> web.Application:
    """Create the aiohttp web application."""
    app = web.Application(middlewares=[cors_middleware])

    app["radio_cog"] = radio_cog
    app["http_session"] = http_session

    # Phase 1 — functional
    app.router.add_post("/api/token", handle_token_exchange)
    app.router.add_get("/api/now-playing", handle_now_playing)
    app.router.add_post("/api/queue", handle_queue_song)
    app.router.add_post("/api/skip", handle_skip)
    app.router.add_post("/api/like", handle_like)
    app.router.add_post("/api/dislike", handle_dislike)
    app.router.add_get("/api/recent-requests", handle_recent_requests)
    app.router.add_get("/api/top-liked", handle_top_liked)
    app.router.add_post("/api/queue-trending", handle_queue_trending)

    # Internal — loopback-only, no Discord OAuth (same-host bots)
    app.router.add_get("/internal/playlists", handle_internal_playlists)
    app.router.add_post("/internal/queue-playlist", handle_internal_queue_playlist)

    # Internal service bridge — X-Internal-Token protected (cross-host backend)
    app.router.add_get("/api/internal/status", handle_internal_status)
    app.router.add_get("/api/internal/my-requests", handle_internal_user_requests)
    app.router.add_post("/api/internal/queue", handle_internal_queue)
    app.router.add_post("/api/internal/like", handle_internal_like)
    app.router.add_post("/api/internal/dislike", handle_internal_dislike)
    app.router.add_post("/api/internal/skip", handle_internal_skip)
    app.router.add_post("/api/internal/queue-trending", handle_internal_queue_trending)
    app.router.add_get("/api/internal/playlists/list", handle_internal_playlists_list)
    app.router.add_get("/api/internal/playlists/{playlist_id}", handle_internal_playlist_detail)
    app.router.add_post("/api/internal/playlists", handle_internal_playlist_create)
    app.router.add_patch("/api/internal/playlists/{playlist_id}", handle_internal_playlist_rename)
    app.router.add_delete("/api/internal/playlists/{playlist_id}", handle_internal_playlist_delete)
    app.router.add_post("/api/internal/playlists/{playlist_id}/songs", handle_internal_playlist_add_song)
    app.router.add_delete(
        "/api/internal/playlists/{playlist_id}/songs/{song_id}",
        handle_internal_playlist_remove_song,
    )
    app.router.add_post("/api/internal/playlists/{playlist_id}/reorder", handle_internal_playlist_reorder)
    app.router.add_post("/api/internal/playlists/{playlist_id}/clear", handle_internal_playlist_clear)
    app.router.add_post("/api/internal/playlists/{playlist_id}/play", handle_internal_playlist_play)

    # Phase 2 — stubs
    for method, path in [
        ("GET", "/api/playlist"),
        ("POST", "/api/playlist/add"),
        ("POST", "/api/playlist/recompile"),
        ("GET", "/api/user-playlists"),
        ("POST", "/api/user-playlists"),
        ("POST", "/api/talkshow/generate"),
        ("POST", "/api/segment/generate"),
        ("POST", "/api/track/generate"),
        ("POST", "/api/voice-announce"),
        ("GET", "/api/news/recent"),
        ("GET", "/api/jingles/recent"),
        ("POST", "/api/news/regenerate"),
        ("POST", "/api/jingles/regenerate"),
        ("POST", "/api/mode/event"),
        ("POST", "/api/mode/race"),
    ]:
        if method == "GET":
            app.router.add_get(path, _phase2_stub)
        else:
            app.router.add_post(path, _phase2_stub)

    return app


async def start_api_server(
    radio_cog: Any,
    http_session: aiohttp.ClientSession,
    port: int = 7001,
    host: str = RADIO_API_HOST,
) -> web.AppRunner:
    """Start the API server. Call from the bot's event loop."""
    app = create_api_app(radio_cog, http_session)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    log.info(f"Radio API server listening on http://{host}:{port}")
    return runner
