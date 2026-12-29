import asyncio
import base64
import hashlib
import hmac
import json
import time
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import discord
import pytest
from discord.ext import commands

from amc_peripheral.bot.aseancity_cog import (
    BOARD_FOOTER,
    BOARD_TITLE,
    AseanCityCog,
    utf16_truncate,
    verify_aseancity_signature,
)

TEST_SECRET = "aseancity-webhook-signing-secret"
TEST_API_TOKEN = "aseancity-admin-bearer-token"


class MockBot(commands.Bot):
    def __init__(self, http_session: aiohttp.ClientSession | None = None):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True
        super().__init__(command_prefix="/", intents=intents)
        self.http_session = http_session
        self.is_ready = MagicMock(return_value=True)
        self._connection = MagicMock()
        self._connection.user = MagicMock(id=999, bot=True)


def _sign(
    body: bytes, secret: str = TEST_SECRET, ts: int | None = None
) -> dict[str, str]:
    stamp = str(int(time.time()) if ts is None else ts)
    digest = hmac.new(
        secret.encode("utf-8"),
        stamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    return {
        "Content-Type": "application/json",
        "X-ASEAN-Timestamp": stamp,
        "X-ASEAN-Signature": f"sha256={digest}",
    }


def test_verify_aseancity_signature_checks_hmac_and_replay_window():
    raw = b'{"version":1,"id":"abc","type":"player.joined"}'
    now = 1_750_000_000
    headers = _sign(raw, ts=now)
    assert verify_aseancity_signature(
        raw,
        headers["X-ASEAN-Timestamp"],
        headers["X-ASEAN-Signature"],
        TEST_SECRET,
        now=now + 60,
    )
    # Tampered body rejected
    assert not verify_aseancity_signature(
        raw + b" ",
        headers["X-ASEAN-Timestamp"],
        headers["X-ASEAN-Signature"],
        TEST_SECRET,
        now=now,
    )
    # Stale timestamp (> 300s) rejected
    assert not verify_aseancity_signature(
        raw,
        headers["X-ASEAN-Timestamp"],
        headers["X-ASEAN-Signature"],
        TEST_SECRET,
        now=now + 301,
    )
    # Wrong secret rejected
    assert not verify_aseancity_signature(
        raw,
        headers["X-ASEAN-Timestamp"],
        headers["X-ASEAN-Signature"],
        "wrong-secret-value-123",
        now=now,
    )


def test_utf16_truncate_counts_surrogate_pairs():
    # Each scooter emoji 🛵 is 2 UTF-16 code units in JavaScript.
    scooters = "🛵" * 130  # 130 Python chars = 260 UTF-16 code units
    truncated = utf16_truncate(scooters, max_units=240)
    utf16_len = len(truncated.encode("utf-16-le")) // 2
    assert utf16_len <= 240
    assert truncated.endswith("…")


@pytest.mark.asyncio
async def test_status_board_builds_and_isolates_by_footer():
    bot = MockBot()
    cog = AseanCityCog(
        bot,
        status_channel_id=101,
        public_url="https://game.aseanmotorclub.com",
    )
    status_payload = {
        "name": "ASEAN City",
        "maxPlayers": 100,
        "players": 2,
        "accepting": True,
        "private": False,
        "traffic": "normal",
        "uptimeSeconds": 3725,
        "worlds": [
            {"id": "bangkok", "players": 1, "rigs": 1, "trafficBodies": 42},
            {"id": "bkk_kl_ah2", "players": 0, "rigs": 0, "trafficBodies": 0},
            {"id": "asean_highway", "players": 1, "rigs": 1, "trafficBodies": 18},
        ],
    }
    players_payload = [
        {
            "id": 1,
            "name": "Khun Somchai",
            "world": "bangkok",
            "joinedAt": "2026-12-25T10:00:00Z",
        },
        {
            "id": 4,
            "name": None,
            "world": "asean_highway",
            "joinedAt": "2026-12-25T10:05:00Z",
        },
    ]
    metrics_payload = {
        "rssBytes": 128 * 1024 * 1024,
        "replication": {"samples": 100, "p95Ms": 0.42, "p99Ms": 0.81},
    }

    embed = cog.build_status_embed(status_payload, players_payload, metrics_payload)
    assert embed.title == BOARD_TITLE
    assert embed.footer.text == BOARD_FOOTER
    fields = {f.name: f.value for f in embed.fields}
    assert fields["Player Count"] == "2/100"
    assert "Khun Somchai — *Bangkok*" in fields["Players"]
    assert "Player #4 — *ASEAN Highway*" in fields["Players"]
    assert "RSS: 128 MB" in fields["Host Telemetry"]

    # Ensure _upsert_status_message ignores Motor Town / Shuto embeds with different footers
    other_board = MagicMock()
    other_board.author = bot.user
    other_embed = discord.Embed(title=BOARD_TITLE)
    other_embed.set_footer(text="Shuto — Updated every 30 seconds")
    other_board.embeds = [other_embed]
    other_board.edit = AsyncMock()

    our_board = MagicMock()
    our_board.author = bot.user
    our_embed = discord.Embed(title=BOARD_TITLE)
    our_embed.set_footer(text=BOARD_FOOTER)
    our_board.embeds = [our_embed]
    our_board.edit = AsyncMock()

    async def fake_history(limit: int = 15):
        for m in [other_board, our_board][:limit]:
            yield m

    channel = MagicMock(spec=discord.TextChannel)
    channel.history = fake_history
    channel.send = AsyncMock()

    await cog._upsert_status_message(channel, embed)
    other_board.edit.assert_not_called()
    our_board.edit.assert_awaited_once_with(embed=embed)
    channel.send.assert_not_called()


@pytest.mark.asyncio
async def test_webhook_server_routes_chat_events_deliveries_and_deduplicates():
    chat_channel = MagicMock(spec=discord.TextChannel)
    chat_channel.send = AsyncMock()
    events_channel = MagicMock(spec=discord.TextChannel)
    events_channel.send = AsyncMock()
    deliveries_channel = MagicMock(spec=discord.TextChannel)
    deliveries_channel.send = AsyncMock()
    social_channel = MagicMock(spec=discord.TextChannel)
    social_channel.send = AsyncMock()

    channels = {
        201: chat_channel,
        202: events_channel,
        203: deliveries_channel,
        204: social_channel,
    }

    async with aiohttp.ClientSession() as session:
        bot = MockBot(http_session=session)
        bot.get_channel = MagicMock(side_effect=lambda cid: channels.get(cid))
        cog = AseanCityCog(
            bot,
            webhook_host="127.0.0.1",
            webhook_port=0,
            webhook_secret=TEST_SECRET,
            game_chat_channel_id=201,
            events_channel_id=202,
            deliveries_channel_id=203,
            social_channel_id=204,
        )
        # Bind on an ephemeral port via start_webhook_server
        cog.webhook_port = 0
        await cog.start_webhook_server()
        try:
            url = f"http://127.0.0.1:{cog.webhook_bound_port}/webhooks/aseancity"

            # 1. Invalid signature returns 401
            bad_resp = await session.post(
                url,
                data=b"{}",
                headers={
                    "X-ASEAN-Timestamp": str(int(time.time())),
                    "X-ASEAN-Signature": "sha256=" + "0" * 64,
                },
            )
            assert bad_resp.status == 401

            # 2. Valid chat.message posts to chat_channel & deduplicates retry
            chat_env = {
                "version": 1,
                "id": "11111111-1111-4111-8111-111111111111",
                "server": "ASEAN City",
                "createdAt": "2026-12-25T10:00:00.000Z",
                "type": "chat.message",
                "data": {
                    "id": 7,
                    "name": "Prae",
                    "world": "bangkok",
                    "joinedAt": "2026-12-25T09:55:00.000Z",
                    "text": "สวัสดี @everyone",
                },
            }
            raw_chat = json.dumps(chat_env).encode("utf-8")
            headers = {
                **_sign(raw_chat),
                "X-ASEAN-Id": chat_env["id"],
                "X-ASEAN-Event": chat_env["type"],
            }
            resp1 = await session.post(url, data=raw_chat, headers=headers)
            resp2 = await session.post(url, data=raw_chat, headers=headers)
            assert resp1.status == 204
            assert resp2.status == 204

            chat_channel.send.assert_awaited_once()
            sent_text = chat_channel.send.call_args.args[0]
            assert "**Prae [Bangkok]:**" in sent_text
            assert "@\u200beveryone" in sent_text  # escaped mention

            # 3. delivery.grob and delivery.taxi post rich embeds to deliveries_channel
            grob_env = {
                "version": 1,
                "id": "22222222-2222-4222-8222-222222222222",
                "server": "ASEAN City",
                "createdAt": "2026-12-25T10:02:00.000Z",
                "type": "delivery.grob",
                "data": {
                    "id": 7,
                    "name": "Prae",
                    "world": "bangkok",
                    "joinedAt": "2026-12-25T09:55:00.000Z",
                    "delivery": {
                        "service": "food",
                        "cargo": "noodles",
                        "contents": "Boat noodles",
                        "merchant": "Victory Boat Noodles",
                        "destination": "Soi Ari 7",
                        "customer": "K. Fern",
                        "distanceM": 1850,
                        "totalThb": 78,
                        "tipThb": 15,
                        "bonusThb": 10,
                        "stars": 5,
                        "condition": 100,
                        "onTime": True,
                    },
                },
            }
            raw_grob = json.dumps(grob_env).encode("utf-8")
            assert (
                await session.post(url, data=raw_grob, headers=_sign(raw_grob))
            ).status == 204

            taxi_env = {
                "version": 1,
                "id": "33333333-3333-4333-8333-333333333333",
                "server": "ASEAN City",
                "createdAt": "2026-12-25T10:03:00.000Z",
                "type": "delivery.taxi",
                "data": {
                    "id": 9,
                    "name": None,
                    "world": "bangkok",
                    "joinedAt": "2026-12-25T09:50:00.000Z",
                    "fare": {
                        "category": "airport_express",
                        "passenger": "Arriving Traveler",
                        "pickup": "Suvarnabhumi Terminal",
                        "dropoff": "Asok Montri",
                        "distanceM": 28400,
                        "elapsedSec": 940,
                        "totalFareThb": 385,
                        "tipThb": 45,
                        "tollThb": 50,
                        "airportSurchargeThb": 50,
                        "beatEta": True,
                    },
                },
            }
            raw_taxi = json.dumps(taxi_env).encode("utf-8")
            assert (
                await session.post(url, data=raw_taxi, headers=_sign(raw_taxi))
            ).status == 204

            assert deliveries_channel.send.await_count == 2
            grob_embed = deliveries_channel.send.call_args_list[0].kwargs["embed"]
            taxi_embed = deliveries_channel.send.call_args_list[1].kwargs["embed"]
            assert "Prae delivered Boat noodles" in grob_embed.title
            assert "฿78" in grob_embed.description
            assert "Player #9 completed a taxi fare" in taxi_embed.title
            assert "฿385" in taxi_embed.description
            assert "Suvarnabhumi Terminal" in taxi_embed.description

            # 4. social.posted attaches the decoded JPEG and embeds caption in social_channel
            # Build a ~60 KiB valid JPEG frame (>32 KiB old webhook limit) to verify 128 KiB limit too.
            fake_jpeg = b"\xff\xd8" + (b"\x00" * 45_000) + b"\xff\xd9"
            photo_b64 = base64.b64encode(fake_jpeg).decode("ascii")
            social_env = {
                "version": 1,
                "id": "44444444-4444-4444-8444-444444444444",
                "server": "ASEAN City",
                "createdAt": "2026-12-25T10:04:00.000Z",
                "type": "social.posted",
                "data": {
                    "id": 7,
                    "name": "Prae",
                    "world": "bangkok",
                    "joinedAt": "2026-12-25T09:55:00.000Z",
                    "post": {
                        "id": 12,
                        "author": "0123456789abcdef",
                        "caption": "Golden hour in Ari 🌇",
                        "photo": photo_b64,
                    },
                },
            }
            raw_social = json.dumps(social_env).encode("utf-8")
            assert len(raw_social) > 32 * 1024
            assert (
                await session.post(url, data=raw_social, headers=_sign(raw_social))
            ).status == 204

            social_channel.send.assert_awaited_once()
            social_kwargs = social_channel.send.call_args.kwargs
            social_embed = social_kwargs["embed"]
            social_file = social_kwargs["file"]
            assert social_embed.title == "📸 Prae posted on Soi Social"
            assert social_embed.description == "Golden hour in Ari 🌇"
            assert social_embed.image.url == "attachment://soi_social_12.jpg"
            assert social_file.filename == "soi_social_12.jpg"
            assert social_file.fp.read() == fake_jpeg
        finally:
            await cog.stop_webhook_server()


@pytest.mark.asyncio
async def test_discord_chat_uses_scoped_token_and_ignores_bots_commands_and_other_channels():
    received = []

    async def handle_chat(request):
        assert request.headers.get("Authorization") == "Bearer bridge-token"
        received.append(await request.json())
        return aiohttp.web.json_response({"recipients": 3})

    api_app = aiohttp.web.Application()
    api_app.router.add_post("/api/v1/discord/chat", handle_chat)
    runner = aiohttp.web.AppRunner(api_app)
    await runner.setup()
    site = aiohttp.web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        async with aiohttp.ClientSession() as session:
            bot = MockBot(http_session=session)
            cog = AseanCityCog(
                bot,
                api_url=f"http://127.0.0.1:{runner.addresses[0][1]}",
                api_token=TEST_API_TOKEN,
                bridge_token="bridge-token",
                game_chat_channel_id=555,
            )
            msg = MagicMock()
            msg.author.display_name = "Yuuka"
            for bot_flag, webhook, channel, content in [
                (True, None, 555, "bot"),
                (False, 123, 555, "webhook"),
                (False, None, 111, "another channel"),
                (False, None, 555, "/sync"),
                (False, None, 555, "Convoy leaving Ari now!"),
            ]:
                msg.author.bot = bot_flag
                msg.webhook_id = webhook
                msg.channel.id = channel
                msg.content = msg.clean_content = content
                await cog.on_message(msg)
            assert received == [{"name": "Yuuka", "text": "Convoy leaving Ari now!"}]
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_unavailable_and_failed_discord_delivery_remains_retryable():
    channel = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock(side_effect=[RuntimeError("Discord unavailable"), None])
    bot = MockBot()
    bot.get_channel = MagicMock(return_value=channel)
    cog = AseanCityCog(
        bot, webhook_port=0, webhook_secret=TEST_SECRET, events_channel_id=1
    )
    await cog.start_webhook_server()
    try:
        url = f"http://127.0.0.1:{cog.webhook_bound_port}/webhooks/aseancity"
        raw = json.dumps(
            {
                "id": "id1",
                "version": 1,
                "type": "server.announcement",
                "data": {"text": "Maintenance in 5 minutes"},
            }
        ).encode()
        async with aiohttp.ClientSession() as session:

            async def post():
                async with session.post(url, data=raw, headers=_sign(raw)) as response:
                    return response.status

            bot.is_ready.return_value = False
            assert await post() == 503
            channel.send.assert_not_called()
            bot.is_ready.return_value = True
            assert await post() == 503
            assert await asyncio.gather(post(), post()) == [204, 204]
            assert channel.send.await_count == 2
            assert "Maintenance in 5 minutes" in channel.send.call_args.args[0]
    finally:
        await cog.stop_webhook_server()


@pytest.mark.asyncio
async def test_no_private_shifts_or_social_and_delivery_fallback_into_chat():
    bot = MockBot()
    bot.get_channel = MagicMock()
    cog = AseanCityCog(
        bot, game_chat_channel_id=500, social_channel_id=0, deliveries_channel_id=0
    )
    for topic, data in [
        ("player.joined", {"world": "private_shift", "name": "Soi"}),
        ("social.posted", {"world": "bangkok", "post": {"caption": "hi"}}),
        ("delivery.grob", {"world": "bangkok"}),
    ]:
        await cog.dispatch_webhook_event({"type": topic, "data": data})
    bot.get_channel.assert_not_called()


@pytest.mark.asyncio
async def test_status_without_admin_token_and_unreachable_host():
    cog = AseanCityCog(MockBot(), api_token="", bridge_token="test")
    cog.fetch_status = AsyncMock(
        side_effect=[{"players": 1, "accepting": False}, TimeoutError()]
    )
    cog.fetch_players = AsyncMock(
        return_value=[{"id": 1, "name": "Nok", "world": "bangkok"}]
    )
    cog.fetch_metrics = AsyncMock()
    board = await cog.refresh_status_once()
    assert "Draining" in str(board.to_dict())
    assert "Nok" in str(board.to_dict())
    cog.fetch_metrics.assert_not_called()
    offline = await cog.refresh_status_once()
    assert "unreachable" in str(offline.to_dict())
    assert "Nok" not in str(offline.to_dict())


@pytest.mark.asyncio
async def test_real_aseancity_host_round_trip():
    """Opt-in integration test. Only Discord itself is mocked."""
    import os
    from pathlib import Path

    if not (checkout := os.environ.get("ASEANCITY_TEST_ROOT")):
        pytest.skip("Set ASEANCITY_TEST_ROOT to an ASEAN City checkout with Node 22+")
    assert (Path(checkout) / "server/play.mjs").is_file()
    channel = MagicMock(spec=discord.TextChannel)
    channel.send = AsyncMock()
    async with aiohttp.ClientSession() as session:
        bot = MockBot(http_session=session)
        bot.get_channel = MagicMock(return_value=channel)
        cog = AseanCityCog(
            bot,
            webhook_host="127.0.0.1",
            webhook_port=0,
            webhook_secret=TEST_SECRET,
            game_chat_channel_id=555,
            events_channel_id=555,
            bridge_token="scoped-test-chat-token",
            api_token="",
            public_url="",
        )
        await cog.start_webhook_server()
        game = None
        try:
            sub = {
                "id": "amc-discord",
                "secret": TEST_SECRET,
                "url": f"http://127.0.0.1:{cog.webhook_bound_port}/webhooks/aseancity",
                "events": [
                    "player.joined",
                    "chat.message",
                    "player.left",
                    "server.announcement",
                ],
            }
            game = await asyncio.create_subprocess_exec(
                "node",
                "--experimental-strip-types",
                "server/play.mjs",
                cwd=checkout,
                stdout=asyncio.subprocess.PIPE,
                env={
                    "PATH": os.environ["PATH"],
                    "PORT": "0",
                    "SERVE_GAME": "0",
                    "SOCIAL_DB": ":memory:",
                    "WEBHOOK_DB": ":memory:",
                    "WEBHOOKS": json.dumps([sub]),
                    "DISCORD_BRIDGE_TOKEN": cog.bridge_token,
                },
            )
            async with asyncio.timeout(20):
                line = (await game.stdout.readline()).decode()
                assert "http://127.0.0.1:" in line
                cog.api_url = line.split(" · ")[1]
                async with session.ws_connect(cog.api_url + "/multiplayer") as ws:

                    async def receive(kind):
                        while True:
                            frame = await ws.receive()
                            if frame.type == aiohttp.WSMsgType.TEXT:
                                body = frame.json()
                                if body["type"] == kind:
                                    return body
                            elif frame.type != aiohttp.WSMsgType.BINARY:
                                pytest.fail("Unexpected disconnect")

                    hello = await receive("welcome")
                    await ws.send_json(
                        {
                            "type": "join",
                            "snapshotVersion": hello["snapshotVersion"],
                            "localMods": hello["worldModLockfile"],
                            "name": "Mali",
                        }
                    )
                    assert (await receive("join_ok"))["discordChat"] is True
                    board = await cog.refresh_status_once()
                    assert "Mali — *Bangkok*" in str(board.to_dict())
                    await ws.send_json({"type": "chat", "text": "สวัสดี @everyone"})
                    msg = MagicMock()
                    msg.author.bot = False
                    msg.author.display_name = "Nok"
                    msg.webhook_id = None
                    msg.channel.id = 555
                    msg.clean_content = "Hello from Discord 🛵"
                    await cog.on_message(msg)
                    reply = await receive("discord_chat")
                    assert (reply["name"], reply["text"]) == ("Nok", msg.clean_content)
                while channel.send.await_count < 3:
                    await asyncio.sleep(0.01)
                lines = [call.args[0] for call in channel.send.call_args_list]
                assert len(lines) == 3
                assert "Login" in lines[0]
                assert "สวัสดี @\u200beveryone" in lines[1]
                assert "Logout" in lines[2]
        finally:
            if game and game.returncode is None:
                game.terminate()
                await asyncio.wait_for(game.wait(), timeout=5)
            await cog.stop_webhook_server()


@pytest.mark.asyncio
async def test_command_registration_and_admin_access_are_scoped():
    from amc_peripheral.settings import GAME_CHAT_CHANNEL_ID, GUILD_ID

    bot = MockBot()

    def names(cog):
        return {cmd.name for cmd in cog.aseancity.commands}

    assert names(AseanCityCog(bot, api_token="", bridge_token="")) == {"status"}
    bridge = AseanCityCog(bot, api_token="", bridge_token="chat")
    assert names(bridge) == {"status", "players"}
    admin = AseanCityCog(bot, api_token=TEST_API_TOKEN)
    assert names(admin) == {"status", "players", "announce", "kick", "admission"}
    assert names(bridge) == {"status", "players"}
    interaction = MagicMock(guild_id=GUILD_ID)
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.guild_permissions.administrator = False
    interaction.user.roles = []
    assert not admin._has_admin_permission(interaction)
    interaction.user.guild_permissions.administrator = True
    assert admin._has_admin_permission(interaction)
    interaction.guild_id = GUILD_ID + 1
    assert not admin._has_admin_permission(interaction)
    if GAME_CHAT_CHANNEL_ID:
        with pytest.raises(ValueError, match="Motor Town"):
            await AseanCityCog(
                bot, game_chat_channel_id=GAME_CHAT_CHANNEL_ID
            ).cog_load()
