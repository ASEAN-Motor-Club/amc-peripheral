"""ASEAN City dedicated server integration for AMC Discord bot.

Provides:
- Edit-in-place live status board (compatible with sharing ``#🟢-status`` alongside
  Motor Town and Shuto boards via its unique footer).
- Loopback HMAC-SHA256 webhook receiver for ``X-ASEAN-Signature`` events from the
  ASEAN City dedicated server (``server/webhooks.ts``).
- Bidirectional game-chat bridge (``chat.message`` → Discord and Discord messages
  → ``POST /api/v1/discord/chat`` without admin permissions).
- Player join/leave/world-change and server lifecycle event notifications.
- Rich delivery & fare embeds for Grob food/parcel deliveries and Bangkok DLT
  Taxi-Meter completed fares, plus Soi Social in-game photo posts.
- ``/aseancity`` slash commands (status, players, announce, kick, admission).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import io
import json
import logging
import re
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

import aiohttp
import discord
from aiohttp import web
from discord import app_commands
from discord.ext import commands, tasks

from amc_peripheral.settings import (
    ADMIN_ROLE_ID,
    ASEANCITY_API_TOKEN,
    ASEANCITY_API_URL,
    ASEANCITY_BRIDGE_TOKEN,
    ASEANCITY_DELIVERIES_CHANNEL_ID,
    ASEANCITY_EVENTS_CHANNEL_ID,
    ASEANCITY_GAME_CHAT_CHANNEL_ID,
    ASEANCITY_PUBLIC_URL,
    ASEANCITY_SOCIAL_CHANNEL_ID,
    ASEANCITY_STATUS_CHANNEL_ID,
    ASEANCITY_WEBHOOK_HOST,
    ASEANCITY_WEBHOOK_PORT,
    ASEANCITY_WEBHOOK_SECRET,
    GAME_CHAT_CHANNEL_ID,
    GUILD_ID,
)

log = logging.getLogger(__name__)

BOARD_TITLE = "Active Players"
BOARD_FOOTER = "ASEAN City — Updated every 30 seconds"

CHAT_MAX_UTF16_UNITS = 240
SOCIAL_PHOTO_MAX_CHARS = 80 * 1024
WEBHOOK_MAX_BODY_BYTES = 128 * 1024
WEBHOOK_MAX_AGE_SECONDS = 300
WEBHOOK_DEDUP_CAPACITY = 2048
API_TIMEOUT_SECONDS = 5.0
API_ERRORS = (aiohttp.ClientError, TimeoutError, RuntimeError, TypeError, ValueError)

WORLD_LABELS: dict[str, str] = {
    "bangkok": "Bangkok",
    "bkk_kl_ah2": "Bangkok–KL AH2",
    "asean_highway": "ASEAN Highway",
    "private_shift": "Private Shift",
    "longtail_pair": "Longtail Pair",
}

TAXI_CATEGORY_LABELS: dict[str, str] = {
    "bts_soi": "BTS & Soi Run",
    "soi_lat_rush": "Soi Lat Rush",
    "nightlife_food": "Nightlife & Street Food",
    "airport_express": "Airport Express",
}

_CONTROL_CHARS_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]+"
)
_HEX64_RE = re.compile(r"^sha256=([0-9a-f]{64})$")


def format_world(world: str | None) -> str:
    """Format an ASEAN City world identifier into a human-readable label."""
    if not world:
        return "Loading / Away"
    return WORLD_LABELS.get(world, world)


def format_player_label(player_data: dict[str, Any]) -> str:
    """Return a player's display name or fallback ``Player #<id>``."""
    raw_name = player_data.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        return raw_name.strip()
    player_id = player_data.get("id", "?")
    return f"Player #{player_id}"


def format_uptime(seconds: float | None) -> str:
    """Format uptime in seconds into a compact human-readable duration."""
    if seconds is None or seconds < 0:
        return "-"
    total = int(seconds)
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def format_trip_duration(seconds: float) -> str:
    """Format trip elapsed seconds into ``Xm YYs`` or ``Ys``."""
    total = max(0, round(seconds))
    minutes, secs = divmod(total, 60)
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def utf16_truncate(text: str, max_units: int = CHAT_MAX_UTF16_UNITS) -> str:
    """Sanitize and truncate ``text`` to at most ``max_units`` UTF-16 code units.

    ASEAN City's dedicated server checks ``value.length <= 240`` in JavaScript
    (UTF-16 code units) and strips control/bidi characters. Non-BMP characters
    such as emojis occupy 2 UTF-16 code units, so slicing by Python ``len()``
    could exceed 240 UTF-16 units and trigger ``400 invalid_announcement``.
    """
    cleaned = _CONTROL_CHARS_RE.sub(" ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    units = 0
    out_chars: list[str] = []
    for ch in cleaned:
        cost = 2 if ord(ch) > 0xFFFF else 1
        if units + cost > max_units:
            if max_units >= 1 and out_chars:
                # Replace trailing character(s) with ellipsis if needed
                while out_chars and units + 1 > max_units:
                    removed = out_chars.pop()
                    units -= 2 if ord(removed) > 0xFFFF else 1
                out_chars.append("…")
            break
        out_chars.append(ch)
        units += cost
    return "".join(out_chars).strip()


def parse_iso_timestamp(value: str | None) -> datetime:
    """Parse an ISO-8601 timestamp from a webhook envelope, defaulting to UTC now."""
    if isinstance(value, str) and value:
        try:
            normalized = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(normalized)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=UTC)
            return dt
        except ValueError:
            pass
    return discord.utils.utcnow()


def verify_aseancity_signature(
    raw_body: bytes,
    timestamp_header: str | None,
    signature_header: str | None,
    secret: str,
    *,
    now: float | None = None,
    tolerance_sec: int = WEBHOOK_MAX_AGE_SECONDS,
) -> bool:
    """Verify ``X-ASEAN-Timestamp`` and ``X-ASEAN-Signature`` over ``raw_body``."""
    if not secret or not timestamp_header or not signature_header:
        return False
    if not re.fullmatch(r"[0-9]{1,12}", timestamp_header):
        return False
    current = time.time() if now is None else now
    if abs(current - int(timestamp_header)) > tolerance_sec:
        return False
    match = _HEX64_RE.match(signature_header)
    if not match:
        return False
    mac = hmac.new(secret.encode("utf-8"), digestmod=hashlib.sha256)
    mac.update(timestamp_header.encode("ascii") + b".")
    mac.update(raw_body)
    return hmac.compare_digest(mac.hexdigest(), match.group(1))


class AseanCityAPIError(RuntimeError):
    """Raised when an ASEAN City dedicated server HTTP API call fails."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"ASEAN City API HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


class AseanCityCog(commands.Cog):
    """Discord status board, chat bridge, webhook receiver, and admin tools for ASEAN City."""

    aseancity = app_commands.Group(
        name="aseancity",
        description="ASEAN City multiplayer server status and management",
    )

    def __init__(
        self,
        bot: commands.Bot,
        *,
        api_url: str = ASEANCITY_API_URL,
        api_token: str = ASEANCITY_API_TOKEN,
        bridge_token: str = ASEANCITY_BRIDGE_TOKEN,
        public_url: str = ASEANCITY_PUBLIC_URL,
        webhook_host: str = ASEANCITY_WEBHOOK_HOST,
        webhook_port: int = ASEANCITY_WEBHOOK_PORT,
        webhook_secret: str = ASEANCITY_WEBHOOK_SECRET,
        status_channel_id: int = ASEANCITY_STATUS_CHANNEL_ID,
        game_chat_channel_id: int = ASEANCITY_GAME_CHAT_CHANNEL_ID,
        events_channel_id: int = ASEANCITY_EVENTS_CHANNEL_ID,
        deliveries_channel_id: int = ASEANCITY_DELIVERIES_CHANNEL_ID,
        social_channel_id: int = ASEANCITY_SOCIAL_CHANNEL_ID,
    ):
        self.bot = bot
        self.api_url = api_url.rstrip("/")
        self.api_token = api_token
        self.bridge_token = bridge_token
        self.public_url = public_url
        self.webhook_host = webhook_host
        self.webhook_port = webhook_port
        self.webhook_secret = webhook_secret
        self.status_channel_id = status_channel_id
        self.game_chat_channel_id = game_chat_channel_id
        self.events_channel_id = events_channel_id
        self.deliveries_channel_id = deliveries_channel_id
        self.social_channel_id = social_channel_id

        self.last_status_message: discord.Message | None = None
        self._webhook_runner: web.AppRunner | None = None
        self._webhook_bound_port: int = 0
        self._seen_event_ids: OrderedDict[str, None] = OrderedDict()
        self._delivery_lock = asyncio.Lock()
        if not api_token:
            for name in ("announce", "kick", "admission"):
                self.aseancity.remove_command(name)
        if not (api_token or bridge_token):
            self.aseancity.remove_command("players")

    @property
    def configured(self) -> bool:
        return bool(
            self.status_channel_id
            or self.webhook_secret
            or self.bridge_token
            or self.api_token
            or self.public_url
        )

    @property
    def http_session(self) -> aiohttp.ClientSession | None:
        return getattr(self.bot, "http_session", None)

    @property
    def webhook_bound_port(self) -> int:
        return self._webhook_bound_port

    async def cog_load(self) -> None:
        if (
            self.game_chat_channel_id
            and self.game_chat_channel_id == GAME_CHAT_CHANNEL_ID
        ):
            raise ValueError("Use a separate ASEAN City chat channel from Motor Town")
        if self.webhook_port > 0 and self.webhook_secret:
            await self.start_webhook_server()
        elif self.webhook_port > 0 and not self.webhook_secret:
            log.info(
                "ASEANCITY_WEBHOOK_SECRET not set; skipping ASEAN City webhook listener"
            )

        if self.status_channel_id:
            self.update_status_board.start()

    async def cog_unload(self) -> None:
        if self.update_status_board.is_running():
            self.update_status_board.cancel()
        await self.stop_webhook_server()

    # ------------------------------------------------------------------
    # HTTP API client helpers
    # ------------------------------------------------------------------

    async def _api_request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        session = self.http_session
        if session is None:
            raise RuntimeError("Bot HTTP session is not initialized")
        headers = {"Accept": "application/json"}
        if token is not None:
            if not token:
                raise RuntimeError("ASEAN City API credential is not configured")
            headers["Authorization"] = f"Bearer {token}"
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        timeout = aiohttp.ClientTimeout(total=API_TIMEOUT_SECONDS)
        url = f"{self.api_url}{path}"
        async with session.request(
            method,
            url,
            headers=headers,
            json=json_body,
            timeout=timeout,
            allow_redirects=False,
        ) as resp:
            if resp.status == 204:
                return None
            text = await resp.text()
            data: Any = None
            if text:
                try:
                    data = json.loads(text)
                except json.JSONDecodeError:
                    data = None
            if not 200 <= resp.status < 300:
                detail = (
                    data.get("error", text)
                    if isinstance(data, dict)
                    else (text or resp.reason or "request_failed")
                )
                raise AseanCityAPIError(resp.status, str(detail))
            return data

    async def fetch_status(self) -> dict[str, Any]:
        data = await self._api_request("GET", "/api/v1/status")
        if not isinstance(data, dict):
            raise TypeError("Unexpected /api/v1/status payload")
        return data

    async def fetch_players(self) -> list[dict[str, Any]]:
        if self.bridge_token:
            data = await self._api_request(
                "GET", "/api/v1/discord/players", token=self.bridge_token
            )
        else:
            data = await self._api_request(
                "GET", "/api/v1/players", token=self.api_token
            )
        if not isinstance(data, dict) or not isinstance(data.get("players"), list):
            raise TypeError("Unexpected /api/v1/players payload")
        return [p for p in data["players"] if p.get("world") != "private_shift"]

    async def fetch_metrics(self) -> dict[str, Any]:
        data = await self._api_request("GET", "/api/v1/metrics", token=self.api_token)
        if not isinstance(data, dict):
            raise TypeError("Unexpected /api/v1/metrics payload")
        return data

    async def send_announcement(self, text: str, world: str | None = None) -> int:
        payload: dict[str, Any] = {"text": text}
        if world is not None:
            payload["world"] = world
        data = await self._api_request(
            "POST", "/api/v1/announcements", token=self.api_token, json_body=payload
        )
        return int(data.get("recipients", 0)) if isinstance(data, dict) else 0

    async def kick_player(self, player_id: int) -> None:
        await self._api_request(
            "DELETE", f"/api/v1/players/{player_id}", token=self.api_token
        )

    async def set_admission(self, accepting: bool) -> bool:
        data = await self._api_request(
            "PUT",
            "/api/v1/admission",
            token=self.api_token,
            json_body={"accepting": accepting},
        )
        return (
            bool(data.get("accepting", accepting))
            if isinstance(data, dict)
            else accepting
        )

    # ------------------------------------------------------------------
    # Discord channel resolution & safe sending
    # ------------------------------------------------------------------

    def _get_messageable(self, channel_id: int) -> discord.abc.Messageable | None:
        if not channel_id:
            return None
        channel = self.bot.get_channel(channel_id)
        if isinstance(channel, discord.abc.Messageable):
            return channel
        return None

    def _events_target_channel(self) -> discord.abc.Messageable | None:
        target_id = self.events_channel_id or self.game_chat_channel_id
        return self._get_messageable(target_id)

    async def _send_safe_text(
        self, channel: discord.abc.Messageable | None, content: str
    ) -> None:
        if channel is None:
            raise RuntimeError("ASEAN City Discord channel unavailable")
        await channel.send(
            discord.utils.escape_mentions(content),
            allowed_mentions=discord.AllowedMentions.none(),
            suppress_embeds=True,
        )

    async def _send_safe_embed(
        self,
        channel: discord.abc.Messageable | None,
        embed: discord.Embed,
        *,
        file: discord.File | None = None,
    ) -> None:
        if channel is None:
            raise RuntimeError("ASEAN City Discord channel unavailable")
        if file is not None:
            await channel.send(
                embed=embed, file=file, allowed_mentions=discord.AllowedMentions.none()
            )
        else:
            await channel.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )

    # ------------------------------------------------------------------
    # Edit-in-place Live Status Board
    # ------------------------------------------------------------------

    def build_status_embed(
        self,
        status_data: dict[str, Any] | None,
        players_data: list[dict[str, Any]] | None = None,
        metrics_data: dict[str, Any] | None = None,
        *,
        offline: bool = False,
    ) -> discord.Embed:
        if offline or not status_data:
            embed = discord.Embed(
                title=BOARD_TITLE,
                color=discord.Color.red(),
                timestamp=discord.utils.utcnow(),
            )
            embed.add_field(
                name="Status",
                value="🔴 ASEAN City server unreachable",
                inline=False,
            )
            if self.public_url:
                embed.add_field(
                    name="Play in Browser",
                    value=f"[{self.public_url}]({self.public_url})",
                    inline=False,
                )
            embed.set_footer(text=BOARD_FOOTER)
            return embed

        accepting = bool(status_data.get("accepting", True))
        server_name = str(status_data.get("name") or "ASEAN City")
        players_count = int(status_data.get("players", 0))
        max_players = int(status_data.get("maxPlayers", 100))
        is_private = bool(status_data.get("private", False))
        traffic = str(status_data.get("traffic", "off"))
        uptime = format_uptime(status_data.get("uptimeSeconds"))

        color = discord.Color.green() if accepting else discord.Color.orange()
        embed = discord.Embed(
            title=BOARD_TITLE,
            description=(
                f"**{discord.utils.escape_markdown(server_name)}**"
                + (" 🔒" if is_private else "")
                + (
                    f" — [Play in Browser]({self.public_url})"
                    if self.public_url
                    else ""
                )
            ),
            color=color,
            timestamp=discord.utils.utcnow(),
        )

        private_shift = status_data.get("privateShift")
        reserved = (
            int(private_shift.get("reserved", 0))
            if isinstance(private_shift, dict)
            else 0
        )
        count_label = f"{players_count}/{max_players}"
        if reserved > 0:
            count_label += f" (+{reserved} held)"

        embed.add_field(name="Player Count", value=count_label, inline=True)
        embed.add_field(
            name="Admission",
            value="🟢 Open" if accepting else "🟠 Draining",
            inline=True,
        )
        embed.add_field(name="Uptime", value=uptime, inline=True)

        worlds = status_data.get("worlds")
        if isinstance(worlds, list) and worlds:
            world_lines: list[str] = []
            for w in worlds:
                if not isinstance(w, dict):
                    continue
                wid = str(w.get("id", ""))
                w_players = int(w.get("players", 0))
                w_rigs = int(w.get("rigs", 0))
                w_traffic = int(w.get("trafficBodies", 0))
                extra = f" · {w_rigs} rigs" if w_rigs else ""
                if w_traffic:
                    extra += f" · {w_traffic} traffic"
                world_lines.append(f"**{format_world(wid)}**: {w_players}{extra}")
            if isinstance(private_shift, dict):
                ps_players = int(private_shift.get("players", 0))
                if ps_players or reserved:
                    world_lines.append(
                        f"**Private Shift**: {ps_players}"
                        + (f" ({reserved} held)" if reserved else "")
                    )
            if world_lines:
                embed.add_field(
                    name="Worlds",
                    value="\n".join(world_lines),
                    inline=False,
                )

        if players_data is not None:
            if players_data:
                roster_lines: list[str] = []
                for p in players_data:
                    label = discord.utils.escape_markdown(format_player_label(p))
                    w_label = format_world(p.get("world"))
                    roster_lines.append(f"{label} — *{w_label}*")
                visible = []
                size = 0
                for line in roster_lines:
                    size += len(line.encode("utf-16-le")) // 2 + 1
                    if size > 960:
                        visible.append(
                            f"… and {len(roster_lines) - len(visible)} more · /aseancity players"
                        )
                        break
                    visible.append(line)
                roster_str = "\n".join(visible)
            else:
                roster_str = "No players online"
            embed.add_field(name="Players", value=roster_str, inline=False)

        health_parts: list[str] = []
        if traffic != "off":
            health_parts.append(f"Shared traffic: {traffic}")
        if isinstance(metrics_data, dict):
            rss_bytes = metrics_data.get("rssBytes")
            if isinstance(rss_bytes, (int, float)) and rss_bytes > 0:
                health_parts.append(f"RSS: {rss_bytes / (1024 * 1024):.0f} MB")
            repl = metrics_data.get("replication")
            if isinstance(repl, dict) and isinstance(repl.get("p95Ms"), (int, float)):
                health_parts.append(f"Tick p95: {repl['p95Ms']:.2f} ms")
        if health_parts:
            embed.add_field(
                name="Host Telemetry",
                value=" · ".join(health_parts),
                inline=False,
            )

        embed.set_footer(text=BOARD_FOOTER)
        return embed

    async def _upsert_status_message(
        self, channel: discord.abc.Messageable, embed: discord.Embed
    ) -> None:
        if self.last_status_message is None and hasattr(channel, "history"):
            # pyrefly: ignore [missing-attribute]
            async for message in channel.history(limit=15):
                if message.author == self.bot.user and any(
                    e.title == BOARD_TITLE and (e.footer.text or "") == BOARD_FOOTER
                    for e in message.embeds
                ):
                    self.last_status_message = message
                    break

        if self.last_status_message is not None:
            try:
                await self.last_status_message.edit(embed=embed)
                return
            except discord.NotFound:
                self.last_status_message = None
            except discord.Forbidden:
                log.warning("Forbidden to edit ASEAN City status board")
                return
            except discord.HTTPException:
                log.exception("Failed to edit ASEAN City status board message")
                return

        self.last_status_message = await channel.send(embed=embed)

    async def refresh_status_once(self) -> discord.Embed:
        """Fetch live status (+ players & metrics if token configured) and build embed."""
        try:
            status_data = await self.fetch_status()
        except Exception:
            log.debug("ASEAN City status fetch failed", exc_info=True)
            return self.build_status_embed(None, offline=True)

        players_data: list[dict[str, Any]] | None = None
        metrics_data: dict[str, Any] | None = None
        if self.api_token or self.bridge_token:
            try:
                players_data = await self.fetch_players()
            except Exception:
                log.debug("ASEAN City players fetch failed", exc_info=True)
        if self.api_token:
            try:
                metrics_data = await self.fetch_metrics()
            except Exception:
                log.debug("ASEAN City metrics fetch failed", exc_info=True)

        return self.build_status_embed(status_data, players_data, metrics_data)

    @tasks.loop(seconds=30)
    async def update_status_board(self) -> None:
        channel = self._get_messageable(self.status_channel_id)
        if channel is None:
            return
        try:
            embed = await self.refresh_status_once()
            await self._upsert_status_message(channel, embed)
        except Exception:
            log.exception("ASEAN City status update failed; retrying next poll")

    @update_status_board.before_loop
    async def before_update_status_board(self) -> None:
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------
    # Discord → Game chat bridge
    # ------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if (
            not self.game_chat_channel_id
            or not self.bridge_token
            or message.author.bot
            or message.webhook_id
            or message.channel.id != self.game_chat_channel_id
        ):
            return
        raw_content = (message.clean_content or message.content or "").strip()
        if not raw_content or raw_content.startswith("/"):
            return

        display_name = (
            message.author.display_name or message.author.name or "Discord"
        ).strip()
        text = utf16_truncate(raw_content)
        if not text:
            return
        try:
            await self._api_request(
                "POST",
                "/api/v1/discord/chat",
                token=self.bridge_token,
                json_body={
                    "name": utf16_truncate(display_name, 64) or "Discord",
                    "text": text,
                },
            )
        except Exception:
            log.warning("Failed to bridge Discord message to ASEAN City", exc_info=True)

    # ------------------------------------------------------------------
    # Outbound Webhook Receiver (ASEAN City → Discord)
    # ------------------------------------------------------------------

    def create_webhook_app(self) -> web.Application:
        app = web.Application(client_max_size=WEBHOOK_MAX_BODY_BYTES)
        app.router.add_post("/webhooks/aseancity", self._handle_webhook_request)
        app.router.add_get("/healthz", self._handle_webhook_health)
        return app

    async def start_webhook_server(self) -> None:
        if self._webhook_runner is not None:
            return
        app = self.create_webhook_app()
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, self.webhook_host, self.webhook_port)
        try:
            await site.start()
        except OSError:
            await runner.cleanup()
            raise
        self._webhook_runner = runner
        self._webhook_bound_port = runner.addresses[0][1]
        log.info(
            "ASEAN City webhook listener ready on http://%s:%s/webhooks/aseancity",
            self.webhook_host,
            self._webhook_bound_port,
        )

    async def stop_webhook_server(self) -> None:
        if self._webhook_runner is not None:
            await self._webhook_runner.cleanup()
            self._webhook_runner = None
            self._webhook_bound_port = 0

    async def _handle_webhook_health(self, _request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    async def _handle_webhook_request(self, request: web.Request) -> web.Response:
        if not self.webhook_secret:
            return web.json_response({"error": "webhook_disabled"}, status=503)

        raw_body = await request.read()
        ts_header = request.headers.get("X-ASEAN-Timestamp")
        sig_header = request.headers.get("X-ASEAN-Signature")
        if not verify_aseancity_signature(
            raw_body, ts_header, sig_header, self.webhook_secret
        ):
            return web.json_response({"error": "invalid_signature"}, status=401)

        try:
            envelope = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return web.json_response({"error": "invalid_json"}, status=400)

        if (
            not isinstance(envelope, dict)
            or envelope.get("version") != 1
            or not isinstance(envelope.get("data"), dict)
        ):
            return web.json_response({"error": "invalid_envelope"}, status=400)

        event_id = envelope.get("id")
        event_type = envelope.get("type")
        if (
            not isinstance(event_id, str)
            or not event_id
            or not isinstance(event_type, str)
        ):
            return web.json_response({"error": "missing_fields"}, status=400)

        header_id = request.headers.get("X-ASEAN-Id")
        header_event = request.headers.get("X-ASEAN-Event")
        if (header_id and header_id != event_id) or (
            header_event and header_event != event_type
        ):
            return web.json_response({"error": "header_mismatch"}, status=400)

        # One ordered sender per subscription. A timeout may cause a retry
        # while Discord is still processing the first request.
        async with self._delivery_lock:
            if event_id in self._seen_event_ids:
                return web.Response(status=204)
            if not self.bot.is_ready():
                return web.Response(status=503)
            try:
                await self.dispatch_webhook_event(envelope)
            except Exception:
                log.exception("ASEAN City Discord delivery failed for %s", event_id)
                return web.Response(status=503)
            self._seen_event_ids[event_id] = None
            if len(self._seen_event_ids) > WEBHOOK_DEDUP_CAPACITY:
                self._seen_event_ids.popitem(last=False)
            return web.Response(status=204)

    # ------------------------------------------------------------------
    # Webhook event formatting & routing
    # ------------------------------------------------------------------

    def build_grob_delivery_embed(
        self,
        data: dict[str, Any],
        *,
        server_name: str = "ASEAN City",
        created_at: str | None = None,
    ) -> discord.Embed:
        player_label = discord.utils.escape_markdown(format_player_label(data))
        delivery = (
            data.get("delivery") if isinstance(data.get("delivery"), dict) else {}
        )
        service = str(delivery.get("service", "food"))
        contents = discord.utils.escape_markdown(str(delivery.get("contents", "Order")))
        merchant = discord.utils.escape_markdown(str(delivery.get("merchant", "?")))
        destination = discord.utils.escape_markdown(
            str(delivery.get("destination", "?"))
        )
        customer = discord.utils.escape_markdown(str(delivery.get("customer", "?")))
        distance_m = int(delivery.get("distanceM", 0))
        total_thb = int(delivery.get("totalThb", 0))
        tip_thb = int(delivery.get("tipThb", 0))
        bonus_thb = int(delivery.get("bonusThb", 0))
        stars = max(1, min(5, int(delivery.get("stars", 5))))
        condition = max(0, min(100, int(delivery.get("condition", 100))))
        on_time = bool(delivery.get("onTime", True))

        icon = "🍜" if service == "food" else "📦"
        base_pay = max(0, total_thb - tip_thb - bonus_thb)
        extras: list[str] = []
        if bonus_thb > 0:
            extras.append(f"Care +฿{bonus_thb:,}")
        if tip_thb > 0:
            extras.append(f"Tip +฿{tip_thb:,}")
        pay_line = f"฿{total_thb:,}"
        if extras:
            pay_line += f" (฿{base_pay:,} + {', '.join(extras)})"

        lines = [
            f"**Payment**: {pay_line}",
            f"**From**: {merchant}",
            f"**To**: {destination} ({customer})",
            f"**Distance**: {distance_m / 1000:.2f} km · **Condition**: {condition}% · {'On time' if on_time else 'Late'}",
            f"**Rating**: {'⭐' * stars}",
        ]
        color = (
            discord.Color.gold()
            if (stars == 5 and on_time and condition == 100)
            else discord.Color.green()
        )
        embed = discord.Embed(
            title=f"{icon} {player_label} delivered {contents}",
            description="\n".join(lines),
            color=color,
            timestamp=parse_iso_timestamp(created_at),
        )
        embed.set_footer(text=f"{server_name} · Grob {service.capitalize()}")
        return embed

    def build_taxi_fare_embed(
        self,
        data: dict[str, Any],
        *,
        server_name: str = "ASEAN City",
        created_at: str | None = None,
    ) -> discord.Embed:
        player_label = discord.utils.escape_markdown(format_player_label(data))
        fare = data.get("fare") if isinstance(data.get("fare"), dict) else {}
        category = str(fare.get("category", "bts_soi"))
        passenger = discord.utils.escape_markdown(
            str(fare.get("passenger", "Passenger"))
        )
        pickup = discord.utils.escape_markdown(str(fare.get("pickup", "?")))
        dropoff = discord.utils.escape_markdown(str(fare.get("dropoff", "?")))
        distance_m = int(fare.get("distanceM", 0))
        elapsed_sec = int(fare.get("elapsedSec", 0))
        total_thb = int(fare.get("totalFareThb", 0))
        tip_thb = int(fare.get("tipThb", 0))
        toll_thb = int(fare.get("tollThb", 0))
        airport_thb = int(fare.get("airportSurchargeThb", 0))
        beat_eta = bool(fare.get("beatEta", False))

        extras: list[str] = []
        if tip_thb > 0:
            extras.append(f"Soi Lat tip +฿{tip_thb:,}")
        if airport_thb > 0:
            extras.append(f"Airport +฿{airport_thb:,}")
        if toll_thb > 0:
            extras.append(f"EXAT toll +฿{toll_thb:,}")
        fare_line = f"฿{total_thb:,}"
        if extras:
            fare_line += f" ({', '.join(extras)})"

        trip_line = f"{distance_m / 1000:.2f} km in {format_trip_duration(elapsed_sec)}"
        if beat_eta:
            trip_line += " · ⚡ Beat target ETA"

        lines = [
            f"**Fare**: {fare_line}",
            f"**Passenger**: {passenger}",
            f"**From**: {pickup}",
            f"**To**: {dropoff}",
            f"**Trip**: {trip_line}",
        ]
        embed = discord.Embed(
            title=f"🚕 {player_label} completed a taxi fare",
            description="\n".join(lines),
            color=discord.Color.gold() if beat_eta else discord.Color.green(),
            timestamp=parse_iso_timestamp(created_at),
        )
        cat_label = TAXI_CATEGORY_LABELS.get(category, category)
        embed.set_footer(text=f"{server_name} · Bangkok Taxi · {cat_label}")
        return embed

    @staticmethod
    def decode_social_jpeg(photo_b64: Any) -> bytes | None:
        """Decode and sanity-check a base64 JPEG from a ``social.posted`` webhook."""
        if (
            not isinstance(photo_b64, str)
            or not photo_b64
            or len(photo_b64) > SOCIAL_PHOTO_MAX_CHARS
        ):
            return None
        try:
            raw = base64.b64decode(photo_b64, validate=True)
        except (binascii.Error, ValueError):
            return None
        if (
            len(raw) < 32
            or not raw.startswith(b"\xff\xd8")
            or not raw.endswith(b"\xff\xd9")
        ):
            return None
        return raw

    def build_social_post_embed(
        self,
        data: dict[str, Any],
        *,
        server_name: str = "ASEAN City",
        created_at: str | None = None,
    ) -> tuple[discord.Embed, discord.File | None]:
        player_label = discord.utils.escape_markdown(format_player_label(data))
        world = data.get("world")
        post = data.get("post") if isinstance(data.get("post"), dict) else {}
        post_id = post.get("id", 0)
        caption = discord.utils.escape_mentions(
            discord.utils.escape_markdown(str(post.get("caption", "")).strip())
        )
        author_hash = str(post.get("author", ""))[:8]

        embed = discord.Embed(
            title=f"📸 {player_label} posted on Soi Social",
            description=caption or None,
            color=discord.Color.from_rgb(255, 206, 85),
            timestamp=parse_iso_timestamp(created_at),
        )

        photo_file: discord.File | None = None
        jpeg_bytes = self.decode_social_jpeg(post.get("photo"))
        if jpeg_bytes is not None:
            filename = f"soi_social_{post_id}.jpg"
            photo_file = discord.File(io.BytesIO(jpeg_bytes), filename=filename)
            embed.set_image(url=f"attachment://{filename}")

        footer_parts = [server_name, "Soi Social", format_world(world)]
        if post_id:
            footer_parts.append(f"#{post_id}")
        elif author_hash:
            footer_parts.append(author_hash)
        embed.set_footer(text=" · ".join(footer_parts))
        return embed, photo_file

    async def dispatch_webhook_event(self, envelope: dict[str, Any]) -> None:
        event_type = str(envelope.get("type", ""))
        server_name = str(envelope.get("server") or "ASEAN City")
        created_at = (
            envelope.get("createdAt")
            if isinstance(envelope.get("createdAt"), str)
            else None
        )
        raw_data = envelope.get("data")
        data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}

        if data.get("world") == "private_shift":
            return
        if event_type == "social.posted" and not self.social_channel_id:
            return
        if (
            event_type in ("delivery.grob", "delivery.taxi")
            and not self.deliveries_channel_id
        ):
            return

        match event_type:
            case "chat.message":
                text = str(data.get("text", "")).strip()
                if not text:
                    return
                player_label = discord.utils.escape_markdown(format_player_label(data))
                world = data.get("world")
                world_tag = f" [{format_world(world)}]" if world else ""
                await self._send_safe_text(
                    self._get_messageable(self.game_chat_channel_id),
                    f"**{player_label}{world_tag}:** {discord.utils.escape_markdown(text)}",
                )

            case "player.joined":
                player_label = discord.utils.escape_markdown(format_player_label(data))
                world = data.get("world")
                suffix = f" *({format_world(world)})*" if world else ""
                await self._send_safe_text(
                    self._events_target_channel(),
                    f"**🟢 Player Login:** {player_label}{suffix}",
                )

            case "player.left":
                player_label = discord.utils.escape_markdown(format_player_label(data))
                reason = str(data.get("reason") or "disconnected")
                suffix = f" *({reason})*" if reason != "disconnected" else ""
                await self._send_safe_text(
                    self._events_target_channel(),
                    f"**🔴 Player Logout:** {player_label}{suffix}",
                )

            case "player.world_changed":
                world = data.get("world")
                prev_world = data.get("previousWorld")
                if world is None and prev_world is None:
                    return
                player_label = discord.utils.escape_markdown(format_player_label(data))
                await self._send_safe_text(
                    self._events_target_channel(),
                    f"**🗺️ World Changed:** {player_label} → **{format_world(world)}**",
                )

            case "server.announcement":
                text = str(data.get("text", "")).strip()
                if not text:
                    return
                world = data.get("world")
                scope = f" *({format_world(world)})*" if world else ""
                await self._send_safe_text(
                    self._events_target_channel(),
                    f"📢 {text}{scope}",
                )

            case "server.started":
                max_players = data.get("maxPlayers", 100)
                await self._send_safe_text(
                    self._events_target_channel(),
                    f"🟢 **{discord.utils.escape_markdown(server_name)}** started (capacity {max_players}).",
                )

            case "server.stopping":
                await self._send_safe_text(
                    self._events_target_channel(),
                    f"🔴 **{discord.utils.escape_markdown(server_name)}** is stopping.",
                )

            case "server.admission":
                accepting = bool(data.get("accepting", True))
                state_msg = (
                    "🟢 **Admission reopened** — players may join."
                    if accepting
                    else "🟠 **Admission closed (draining)** — existing sessions stay connected."
                )
                await self._send_safe_text(self._events_target_channel(), state_msg)

            case "social.posted":
                embed, photo_file = self.build_social_post_embed(
                    data, server_name=server_name, created_at=created_at
                )
                await self._send_safe_embed(
                    self._get_messageable(self.social_channel_id),
                    embed,
                    file=photo_file,
                )

            case "delivery.grob":
                embed = self.build_grob_delivery_embed(
                    data, server_name=server_name, created_at=created_at
                )
                await self._send_safe_embed(
                    self._get_messageable(self.deliveries_channel_id), embed
                )

            case "delivery.taxi":
                embed = self.build_taxi_fare_embed(
                    data, server_name=server_name, created_at=created_at
                )
                await self._send_safe_embed(
                    self._get_messageable(self.deliveries_channel_id), embed
                )

            case "webhook.test":
                target = discord.utils.escape_markdown(
                    str(data.get("target", "default"))
                )
                await self._send_safe_text(
                    self._events_target_channel(),
                    f"✅ ASEAN City webhook test received for `{target}`.",
                )

            case _:
                log.debug("Ignoring unknown ASEAN City webhook event: %s", event_type)

    # ------------------------------------------------------------------
    # Slash Commands (/aseancity ...)
    # ------------------------------------------------------------------

    @staticmethod
    def _has_admin_permission(interaction: discord.Interaction) -> bool:
        if interaction.guild_id != GUILD_ID:
            return False
        user = interaction.user
        if isinstance(user, discord.Member):
            if user.guild_permissions.administrator:
                return True
            if ADMIN_ROLE_ID and any(r.id == ADMIN_ROLE_ID for r in user.roles):
                return True
        return False

    @aseancity.command(name="status", description="Show live ASEAN City server status")
    async def cmd_status(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=False)
        embed = await self.refresh_status_once()
        await interaction.followup.send(embed=embed)

    @aseancity.command(
        name="players", description="List players currently connected to ASEAN City"
    )
    @app_commands.describe(page="Roster page, with 15 players per page")
    async def cmd_players(
        self, interaction: discord.Interaction, page: app_commands.Range[int, 1] = 1
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        try:
            players = await self.fetch_players()
        except API_ERRORS:
            log.exception("ASEAN City roster query failed")
            await interaction.followup.send(
                "The ASEAN City player list is unavailable.", ephemeral=True
            )
            return

        if not players:
            await interaction.followup.send(
                "No players currently online.", ephemeral=True
            )
            return

        pages = (len(players) + 14) // 15
        page = min(page, pages)
        lines = [f"**ASEAN City · {len(players)} players · {page}/{pages}**"]
        for p in players[(page - 1) * 15 : page * 15]:
            pid = p.get("id", "?")
            label = discord.utils.escape_markdown(format_player_label(p))
            world = format_world(p.get("world"))
            lines.append(f"`#{pid}` **{label}** — {world}")

        body = "\n".join(lines)
        await interaction.followup.send(
            body, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @aseancity.command(
        name="announce",
        description="Broadcast a server announcement to ASEAN City players (Admin)",
    )
    @app_commands.describe(
        text="Announcement message (max 240 characters)",
        world="Optional target world (omit for all active rooms)",
    )
    @app_commands.choices(
        world=[
            app_commands.Choice(name="Bangkok", value="bangkok"),
            app_commands.Choice(name="Bangkok–KL AH2", value="bkk_kl_ah2"),
            app_commands.Choice(name="ASEAN Highway", value="asean_highway"),
        ]
    )
    async def cmd_announce(
        self,
        interaction: discord.Interaction,
        text: str,
        world: app_commands.Choice[str] | None = None,
    ) -> None:
        if not self._has_admin_permission(interaction):
            await interaction.response.send_message(
                "❌ Administrator permission required.", ephemeral=True
            )
            return
        cleaned = utf16_truncate(text)
        if not cleaned:
            await interaction.response.send_message(
                "❌ Announcement text cannot be empty.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        target_world = world.value if world else None
        try:
            recipients = await self.send_announcement(cleaned, world=target_world)
        except API_ERRORS as exc:
            await interaction.followup.send(
                f"❌ Failed to send announcement: `{exc}`", ephemeral=True
            )
            return
        scope = format_world(target_world) if target_world else "all worlds"
        await interaction.followup.send(
            f"✅ Sent announcement to **{recipients}** recipient(s) in **{scope}**.",
            ephemeral=True,
        )

    @aseancity.command(
        name="kick", description="Disconnect an ASEAN City player session by ID (Admin)"
    )
    @app_commands.describe(player_id="Numeric session ID from /aseancity players")
    async def cmd_kick(
        self,
        interaction: discord.Interaction,
        player_id: app_commands.Range[int, 1, 8191],
    ) -> None:
        if not self._has_admin_permission(interaction):
            await interaction.response.send_message(
                "❌ Administrator permission required.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await self.kick_player(player_id)
        except AseanCityAPIError as exc:
            if exc.status == 404:
                await interaction.followup.send(
                    f"⚠️ Player `#{player_id}` is not connected.", ephemeral=True
                )
            else:
                await interaction.followup.send(
                    f"❌ Kick failed: `{exc}`", ephemeral=True
                )
            return
        except API_ERRORS as exc:
            await interaction.followup.send(f"❌ Kick failed: `{exc}`", ephemeral=True)
            return
        await interaction.followup.send(
            f"✅ Disconnected player session `#{player_id}`.", ephemeral=True
        )

    @aseancity.command(
        name="admission",
        description="Open or close (drain) new player joins on ASEAN City (Admin)",
    )
    @app_commands.describe(accepting="True to allow joins, False to drain server")
    async def cmd_admission(
        self, interaction: discord.Interaction, accepting: bool
    ) -> None:
        if not self._has_admin_permission(interaction):
            await interaction.response.send_message(
                "❌ Administrator permission required.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)
        try:
            current = await self.set_admission(accepting)
        except API_ERRORS as exc:
            await interaction.followup.send(
                f"❌ Failed to update admission: `{exc}`", ephemeral=True
            )
            return
        label = "🟢 Open" if current else "🟠 Closed (draining)"
        await interaction.followup.send(
            f"Admission policy updated: **{label}**.", ephemeral=True
        )
