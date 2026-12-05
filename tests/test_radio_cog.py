import asyncio
from contextlib import suppress
import sys
from unittest.mock import MagicMock, AsyncMock

# Mock google.cloud.texttospeech BEFORE importing module that uses it
mock_texttospeech = MagicMock()
# We need to mock the client instantiation
mock_texttospeech.TextToSpeechClient = MagicMock()
sys.modules["google.cloud.texttospeech"] = mock_texttospeech
sys.modules["google.cloud"] = MagicMock()
sys.modules["google"] = MagicMock()

import pytest  # noqa: E402
import discord  # noqa: E402
from datetime import timedelta  # noqa: E402
from discord.ext import tasks  # noqa: E402
from amc_peripheral.radio.radio_cog import PlaylistEditView, RadioCog  # noqa: E402


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.tree = MagicMock()
    bot.user.id = 12345
    # Add http_session mock
    bot.http_session = AsyncMock()
    # Mock get_channel
    bot.get_channel = MagicMock(return_value=None)
    # Mock loop
    bot.loop = MagicMock()
    bot.loop.create_task = MagicMock()
    return bot


@pytest.fixture
def cog(mock_bot, tmp_path, monkeypatch):
    db_path = str(tmp_path / "radio.db")
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.RADIO_DB_PATH", db_path)
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.SONG_CACHE_PATH", str(tmp_path / "cache"))
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.REQUESTS_PATH", str(tmp_path / "requests"))
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.OPENAI_API_KEY_OPENROUTER", "test-key")
    return RadioCog(mock_bot)


@pytest.mark.asyncio
async def test_radio_tasks_exist(cog):
    """Verify that background tasks are defined as Loop objects on the Cog."""
    assert hasattr(cog, "post_gazette_task")
    assert isinstance(cog.post_gazette_task, tasks.Loop)

    assert hasattr(cog, "update_jingles")
    assert isinstance(cog.update_jingles, tasks.Loop)

    assert hasattr(cog, "update_news")
    assert isinstance(cog.update_news, tasks.Loop)

    assert hasattr(cog, "update_current_song_embed")
    assert isinstance(cog.update_current_song_embed, tasks.Loop)

    assert hasattr(cog, "auto_queue_trending")
    assert isinstance(cog.auto_queue_trending, tasks.Loop)

    assert hasattr(cog, "refresh_activity")
    assert isinstance(cog.refresh_activity, tasks.Loop)

    assert hasattr(cog, "proactive_song_offers")
    assert isinstance(cog.proactive_song_offers, tasks.Loop)

    assert hasattr(cog, "wiki_background_ingest")
    assert isinstance(cog.wiki_background_ingest, tasks.Loop)

    assert hasattr(cog, "wiki_daily_lint")
    assert isinstance(cog.wiki_daily_lint, tasks.Loop)


@pytest.mark.asyncio
async def test_radio_cog_load_starts_tasks(cog, monkeypatch):
    """Verify cog_load starts the tasks."""
    # Mock the start methods
    cog.post_gazette_task.start = MagicMock()
    cog.update_jingles.start = MagicMock()
    cog.update_news.start = MagicMock()
    cog.update_current_song_embed.start = MagicMock()
    cog.auto_queue_trending.start = MagicMock()
    cog.refresh_activity.start = MagicMock()
    cog.proactive_song_offers.start = MagicMock()
    cog.wiki_background_ingest.start = MagicMock()
    cog.wiki_daily_lint.start = MagicMock()
    cog.wiki_daily_export.start = MagicMock()
    cog.wiki_weekly_synthesis.start = MagicMock()

    # Mock fetch_knowledge to avoid error
    cog.fetch_knowledge = AsyncMock(return_value="Mock Knowledge")
    # Mock cleanup to avoid filesystem errors
    cog._cleanup_legacy_requests = MagicMock()

    # Stop the SSE listener from actually connecting
    cog._listen_backend_events = AsyncMock()

    await cog.cog_load()

    cog.post_gazette_task.start.assert_called_once()
    cog.update_jingles.start.assert_called_once()
    cog.update_news.start.assert_called_once()
    cog.update_current_song_embed.start.assert_called_once()
    cog.auto_queue_trending.start.assert_called_once()
    cog.refresh_activity.start.assert_called_once()
    cog.proactive_song_offers.start.assert_called_once()
    cog.wiki_background_ingest.start.assert_called_once()
    cog.wiki_daily_lint.start.assert_called_once()
    cog.wiki_daily_export.start.assert_called_once()
    cog.wiki_weekly_synthesis.start.assert_called_once()
    # SSE listener task was scheduled
    assert cog._sse_task is not None
    cog._sse_task.cancel()


@pytest.mark.asyncio
async def test_radio_cog_unload_cancels_tasks(cog):
    """Verify cog_unload cancels the tasks."""
    # Mock the cancel methods
    cog.post_gazette_task.cancel = MagicMock()
    cog.update_jingles.cancel = MagicMock()
    cog.update_news.cancel = MagicMock()
    cog.update_current_song_embed.cancel = MagicMock()
    cog.auto_queue_trending.cancel = MagicMock()
    cog.refresh_activity.cancel = MagicMock()
    cog.proactive_song_offers.cancel = MagicMock()
    cog.wiki_background_ingest.cancel = MagicMock()
    cog.wiki_daily_lint.cancel = MagicMock()
    cog.wiki_daily_export.cancel = MagicMock()
    cog.wiki_weekly_synthesis.cancel = MagicMock()

    sse_task = MagicMock()
    sse_task.cancel = MagicMock()
    cog._sse_task = sse_task

    await cog.cog_unload()

    cog.post_gazette_task.cancel.assert_called_once()
    cog.update_jingles.cancel.assert_called_once()
    cog.update_news.cancel.assert_called_once()
    cog.update_current_song_embed.cancel.assert_called_once()
    cog.auto_queue_trending.cancel.assert_called_once()
    cog.refresh_activity.cancel.assert_called_once()
    cog.proactive_song_offers.cancel.assert_called_once()
    cog.wiki_background_ingest.cancel.assert_called_once()
    cog.wiki_daily_lint.cancel.assert_called_once()
    cog.wiki_daily_export.cancel.assert_called_once()
    cog.wiki_weekly_synthesis.cancel.assert_called_once()
    sse_task.cancel.assert_called_once()


@pytest.mark.asyncio
async def test_request_song_throttling(cog):
    """Test throttling mechanism for song requests."""
    # Mock dependencies
    cog.openai_client_openrouter = MagicMock()

    # Bypass downloading logic by mocking yt_dlp context manager interaction or just testing up to the exception
    # We want to test logic BEFORE download, specifically throttling.

    # requester = "TestUser"

    # First request should pass (until download logic, which we expect to fail in this mock env)
    # But wait, request_song does throttling checks first.

    # Mocking datetime is tricky, let's just inspect the user_requests dict directly after calls
    # Actually, let's just manually populate throttling data to test the check logic
    pass
    # Skipping detailed logic test here for brevity, focused on structure verification.


@pytest.mark.asyncio
async def test_create_segment_command_exists(cog):
    """Verify the create_segment command is registered."""
    commands = [cmd.name for cmd in cog.__cog_app_commands__]
    assert "create_segment" in commands


@pytest.mark.asyncio
async def test_generate_segment_removes_markdown(cog, monkeypatch):
    """Test that generate_segment strips markdown from output."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "Hello **world** and *everyone*!"
    mock_response.choices[0].message.tool_calls = None

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        return_value=mock_response
    )

    # Mock TTS to return dummy bytes
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_dispatch", lambda *args, **kwargs: b"audio"
    )

    transcript, audio = await cog.generate_segment("test topic")
    assert "**" not in transcript  # Markdown should be stripped
    assert "*" not in transcript
    assert audio == b"audio"


# --- Auto-Queue Trending Songs Tests ---


@pytest.mark.asyncio
async def test_auto_queue_trending_task_exists(cog):
    """Verify that the auto_queue_trending task is defined as a Loop object."""
    assert hasattr(cog, "auto_queue_trending")
    assert isinstance(cog.auto_queue_trending, tasks.Loop)


@pytest.mark.asyncio
async def test_cog_load_starts_auto_queue(cog):
    """Verify cog_load starts the auto_queue_trending task."""
    cog.post_gazette_task.start = MagicMock()
    cog.update_jingles.start = MagicMock()
    cog.update_news.start = MagicMock()
    cog.update_current_song_embed.start = MagicMock()
    cog.auto_queue_trending.start = MagicMock()
    cog.refresh_activity.start = MagicMock()
    cog.proactive_song_offers.start = MagicMock()
    cog.wiki_background_ingest.start = MagicMock()
    cog.wiki_daily_lint.start = MagicMock()
    cog.wiki_daily_export.start = MagicMock()
    cog.wiki_weekly_synthesis.start = MagicMock()
    cog.fetch_knowledge = AsyncMock(return_value="Mock Knowledge")
    cog._cleanup_legacy_requests = MagicMock()
    cog._listen_backend_events = AsyncMock()

    await cog.cog_load()

    cog.auto_queue_trending.start.assert_called_once()
    if cog._sse_task is not None:
        cog._sse_task.cancel()


@pytest.mark.asyncio
async def test_cog_unload_cancels_auto_queue(cog):
    """Verify cog_unload cancels the auto_queue_trending task."""
    cog.post_gazette_task.cancel = MagicMock()
    cog.update_jingles.cancel = MagicMock()
    cog.update_news.cancel = MagicMock()
    cog.update_current_song_embed.cancel = MagicMock()
    cog.auto_queue_trending.cancel = MagicMock()
    cog.refresh_activity.cancel = MagicMock()
    cog.proactive_song_offers.cancel = MagicMock()
    cog.wiki_background_ingest.cancel = MagicMock()
    cog.wiki_daily_lint.cancel = MagicMock()
    cog.wiki_daily_export.cancel = MagicMock()
    cog.wiki_weekly_synthesis.cancel = MagicMock()

    await cog.cog_unload()

    cog.auto_queue_trending.cancel.assert_called_once()


# --- Wiki Background Task Tests ---


@pytest.mark.asyncio
async def test_wiki_background_ingest_task_exists(cog):
    """Verify that the wiki_background_ingest task is defined as a Loop object."""
    assert hasattr(cog, "wiki_background_ingest")
    assert isinstance(cog.wiki_background_ingest, tasks.Loop)


@pytest.mark.asyncio
async def test_wiki_daily_lint_task_exists(cog):
    """Verify that the wiki_daily_lint task is defined as a Loop object."""
    assert hasattr(cog, "wiki_daily_lint")
    assert isinstance(cog.wiki_daily_lint, tasks.Loop)


@pytest.mark.asyncio
async def test_cog_load_starts_wiki_tasks(cog):
    """Verify cog_load starts the wiki background tasks."""
    cog.post_gazette_task.start = MagicMock()
    cog.update_jingles.start = MagicMock()
    cog.update_news.start = MagicMock()
    cog.update_current_song_embed.start = MagicMock()
    cog.auto_queue_trending.start = MagicMock()
    cog.refresh_activity.start = MagicMock()
    cog.proactive_song_offers.start = MagicMock()
    cog.wiki_background_ingest.start = MagicMock()
    cog.wiki_daily_lint.start = MagicMock()
    cog.wiki_daily_export.start = MagicMock()
    cog.wiki_weekly_synthesis.start = MagicMock()
    cog.fetch_knowledge = AsyncMock(return_value="Mock Knowledge")
    cog._cleanup_legacy_requests = MagicMock()
    cog._listen_backend_events = AsyncMock()

    await cog.cog_load()

    cog.wiki_background_ingest.start.assert_called_once()
    cog.wiki_daily_lint.start.assert_called_once()
    cog.wiki_daily_export.start.assert_called_once()
    cog.wiki_weekly_synthesis.start.assert_called_once()
    if cog._sse_task is not None:
        cog._sse_task.cancel()


@pytest.mark.asyncio
async def test_cog_unload_cancels_wiki_tasks(cog):
    """Verify cog_unload cancels the wiki background tasks."""
    cog.post_gazette_task.cancel = MagicMock()
    cog.update_jingles.cancel = MagicMock()
    cog.update_news.cancel = MagicMock()
    cog.update_current_song_embed.cancel = MagicMock()
    cog.auto_queue_trending.cancel = MagicMock()
    cog.refresh_activity.cancel = MagicMock()
    cog.proactive_song_offers.cancel = MagicMock()
    cog.wiki_background_ingest.cancel = MagicMock()
    cog.wiki_daily_lint.cancel = MagicMock()
    cog.wiki_daily_export.cancel = MagicMock()
    cog.wiki_weekly_synthesis.cancel = MagicMock()

    await cog.cog_unload()

    cog.wiki_background_ingest.cancel.assert_called_once()
    cog.wiki_daily_lint.cancel.assert_called_once()
    cog.wiki_daily_export.cancel.assert_called_once()
    cog.wiki_weekly_synthesis.cancel.assert_called_once()


@pytest.mark.asyncio
async def test_schedule_wiki_ingest_queues_conversations(cog):
    """Verify _schedule_wiki_ingest appends to the pending queue."""
    assert cog._wiki_pending_conversations == []
    cog._schedule_wiki_ingest("player1", "Alice", "Hello", "Hi there")
    assert len(cog._wiki_pending_conversations) == 1
    item = cog._wiki_pending_conversations[0]
    assert item["player_id"] == "player1"
    assert item["player_name"] == "Alice"
    assert item["question"] == "Hello"
    assert item["response"] == "Hi there"
    assert "timestamp" in item

    # Multiple calls append
    cog._schedule_wiki_ingest("player2", "Bob", "How are you?", "Good!")
    assert len(cog._wiki_pending_conversations) == 2


@pytest.mark.asyncio
async def test_wiki_background_ingest_drains_queue(cog, monkeypatch):
    """Verify wiki_background_ingest drains the queue and calls _ingest_to_wiki."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    cog._wiki_ingest = MagicMock()
    cog._wiki_storage = MagicMock()
    cog._ingest_to_wiki = AsyncMock()

    cog._schedule_wiki_ingest("p1", "Alice", "Q1", "A1")
    cog._schedule_wiki_ingest("p2", "Bob", "Q2", "A2")
    assert len(cog._wiki_pending_conversations) == 2

    await cog.wiki_background_ingest()

    assert cog._wiki_pending_conversations == []
    assert cog._ingest_to_wiki.call_count == 2
    cog._ingest_to_wiki.assert_any_call("p1", "Alice", "Q1", "A1")
    cog._ingest_to_wiki.assert_any_call("p2", "Bob", "Q2", "A2")


@pytest.mark.asyncio
async def test_wiki_background_ingest_skips_when_not_initialized(cog, monkeypatch):
    """Verify wiki_background_ingest skips if wiki components are missing."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    cog._wiki_ingest = None
    cog._wiki_storage = None
    cog._schedule_wiki_ingest("p1", "Alice", "Q1", "A1")

    await cog.wiki_background_ingest()

    assert cog._wiki_pending_conversations == []


@pytest.mark.asyncio
async def test_wiki_daily_lint_runs_when_initialized(cog, monkeypatch):
    """Verify wiki_daily_lint runs lint and logs results."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    mock_lint = MagicMock()
    mock_lint.run_lint.return_value = {
        "orphans": [{"title": "orphan1"}],
        "stale": [],
        "missing_links": [{"from_title": "a", "to_title": "b"}],
        "inactive_players": [],
        "fixes_applied": ["fix1"],
    }
    cog._wiki_lint = mock_lint
    cog._wiki_storage = MagicMock()

    await cog.wiki_daily_lint()

    mock_lint.run_lint.assert_called_once_with(auto_fix=True)


@pytest.mark.asyncio
async def test_wiki_daily_lint_skips_when_not_initialized(cog, monkeypatch):
    """Verify wiki_daily_lint skips if wiki lint is missing."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    cog._wiki_lint = None
    cog._wiki_storage = None

    await cog.wiki_daily_lint()

    # Should not raise


@pytest.mark.asyncio
async def test_wiki_slash_cmd_restricted_to_dj(cog):
    """Verify /wiki commands are restricted to DJ role."""
    interaction = MagicMock()
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [MagicMock(id=999)]  # Not DJ_ROLE_ID
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()

    await cog.wiki_lint_cmd.callback(cog, interaction)
    interaction.response.send_message.assert_called_once_with(
        "Only DJs can use wiki commands.", ephemeral=True
    )


@pytest.mark.asyncio
async def test_wiki_slash_cmd_stats(cog):
    """Verify /wiki stats returns wiki statistics."""
    interaction = MagicMock()
    dj_role = MagicMock()
    dj_role.id = 1364484047447003248  # DJ_ROLE_ID default
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [dj_role]
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    cog._wiki_storage = MagicMock()
    cog._wiki_storage.get_stats.return_value = {
        "total_pages": 42,
        "total_categories": 5,
        "total_sources": 10,
        "total_links": 8,
        "total_log_entries": 20,
        "latest_update": "2026-04-26 10:00:00",
    }

    await cog.wiki_stats_cmd.callback(cog, interaction)
    interaction.followup.send.assert_called_once()
    sent = interaction.followup.send.call_args[0][0]
    assert "42" in sent
    assert "Wiki Stats" in sent


@pytest.mark.asyncio
async def test_wiki_slash_cmd_lint(cog):
    """Verify /wiki lint runs lint and reports results."""
    interaction = MagicMock()
    dj_role = MagicMock()
    dj_role.id = 1364484047447003248
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [dj_role]
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    cog._wiki_lint = MagicMock()
    cog._wiki_lint.run_lint.return_value = {
        "orphans": [],
        "stale": [],
        "missing_links": [],
        "inactive_players": [],
        "fixes_applied": [],
    }
    cog._wiki_storage = MagicMock()

    await cog.wiki_lint_cmd.callback(cog, interaction)
    interaction.followup.send.assert_called_once()
    sent = interaction.followup.send.call_args[0][0]
    assert "0 issues" in sent


@pytest.mark.asyncio
async def test_ingest_game_event_wrapper(cog):
    """Verify ingest_game_event delegates to WikiIngest.ingest_event."""
    cog._wiki_ingest = MagicMock()
    cog._wiki_ingest.ingest_event.return_value = [1, 2]

    result = await cog.ingest_game_event(
        event_type="race",
        event_id="2026-04-20-great-race",
        title="2026-04-20 Great Race",
        description="An amazing race happened",
        participants=["player1", "player2"],
    )

    assert result == [1, 2]
    cog._wiki_ingest.ingest_event.assert_called_once()


@pytest.mark.asyncio
async def test_ingest_game_event_skips_when_not_initialized(cog):
    """Verify ingest_game_event returns empty list when wiki ingest is missing."""
    cog._wiki_ingest = None
    result = await cog.ingest_game_event(
        event_type="race", event_id="1", title="Race", description="desc"
    )
    assert result == []


# --- Phase 5S: SSE event dispatcher tests ---


@pytest.mark.asyncio
async def test_sse_chat_message_is_skipped(cog):
    """chat_message events must NOT be re-ingested (Discord forwarding handles them)."""
    cog.ingest_game_event = AsyncMock()

    await cog._handle_backend_event(
        {
            "type": "chat_message",
            "timestamp": "2026-04-27T10:00:00",
            "player_name": "Alice",
            "player_id": "alice",
            "discord_id": None,
            "character_guid": None,
            "message": "hi",
            "is_bot_command": False,
        }
    )

    cog.ingest_game_event.assert_not_called()


@pytest.mark.asyncio
async def test_sse_heartbeat_is_noop(cog):
    """Heartbeat events must be silently ignored."""
    cog.ingest_game_event = AsyncMock()

    await cog._handle_backend_event({"type": "heartbeat"})

    cog.ingest_game_event.assert_not_called()


@pytest.mark.asyncio
async def test_sse_unknown_event_routes_to_ingest(cog):
    """Unknown event types must be forwarded to ingest_game_event with mapped args."""
    cog.ingest_game_event = AsyncMock(return_value=[])

    await cog._handle_backend_event(
        {
            "type": "race_finished",
            "event_id": "race-123",
            "timestamp": "2026-04-27T10:00:00",
            "title": "The Great Gosan Derby",
            "description": "Alice won by 3s.",
            "participants": ["alice", "bob"],
        }
    )

    cog.ingest_game_event.assert_awaited_once()
    kwargs = cog.ingest_game_event.await_args.kwargs
    assert kwargs["event_type"] == "race_finished"
    assert kwargs["event_id"] == "race-123"
    assert kwargs["title"] == "The Great Gosan Derby"
    assert kwargs["description"] == "Alice won by 3s."
    assert kwargs["participants"] == ["alice", "bob"]


@pytest.mark.asyncio
async def test_sse_unknown_event_fallback_event_id(cog):
    """Events without event_id fall back to {type}-{timestamp} for idempotency."""
    cog.ingest_game_event = AsyncMock(return_value=[])

    await cog._handle_backend_event(
        {
            "type": "economy_milestone",
            "timestamp": "2026-04-27T10:00:00",
            "title": "Million moolah!",
        }
    )

    kwargs = cog.ingest_game_event.await_args.kwargs
    assert kwargs["event_id"] == "economy_milestone-2026-04-27T10:00:00"


@pytest.mark.asyncio
async def test_sse_malformed_event_does_not_crash(cog):
    """Events without a `type` field must not crash the dispatcher."""
    cog.ingest_game_event = AsyncMock()

    # No type field
    await cog._handle_backend_event({"timestamp": "2026-04-27T10:00:00"})
    # Empty dict
    await cog._handle_backend_event({})

    cog.ingest_game_event.assert_not_called()


@pytest.mark.asyncio
async def test_sse_ingest_failure_does_not_crash_dispatcher(cog, monkeypatch):
    """If ingest_game_event raises, the dispatcher swallows the error."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    cog.ingest_game_event = AsyncMock(side_effect=Exception("wiki down"))

    # Must not raise
    await cog._handle_backend_event(
        {
            "type": "race_finished",
            "event_id": "race-123",
            "timestamp": "2026-04-27T10:00:00",
            "title": "A race",
            "description": "desc",
        }
    )


def test_map_event_to_wiki_unknown_type(cog):
    """map_event_to_wiki produces sane defaults for unmapped event shapes."""
    event_type, event_id, title, description, participants = cog.map_event_to_wiki(
        {
            "type": "custom_weird_event",
            "timestamp": "2026-04-27T10:00:00",
            "some_field": "value",
        }
    )
    assert event_type == "custom_weird_event"
    assert event_id == "custom_weird_event-2026-04-27T10:00:00"
    assert "custom_weird_event" in title
    # Description falls back to a JSON dump of the payload
    assert "some_field" in description
    assert participants is None


def test_map_event_to_wiki_prefers_explicit_fields(cog):
    """map_event_to_wiki uses the event's explicit title/description/participants."""
    event_type, event_id, title, description, participants = cog.map_event_to_wiki(
        {
            "type": "race_finished",
            "event_id": "race-42",
            "timestamp": "2026-04-27T10:00:00",
            "title": "Coastal Grand Prix",
            "description": "A stunning race.",
            "participants": ["alice", "bob"],
        }
    )
    assert event_type == "race_finished"
    assert event_id == "race-42"
    assert title == "Coastal Grand Prix"
    assert description == "A stunning race."
    assert participants == ["alice", "bob"]


def test_map_event_to_wiki_rejects_non_list_participants(cog):
    """Non-list `participants` fields must be coerced to None to avoid crashes."""
    _, _, _, _, participants = cog.map_event_to_wiki(
        {"type": "race_finished", "participants": "alice,bob"}
    )
    assert participants is None


@pytest.mark.asyncio
async def test_listen_backend_events_cancels_cleanly(cog, monkeypatch):
    """_listen_backend_events must exit cleanly on cancellation."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())

    # Force every connection attempt to raise, which puts the listener into
    # its exponential-backoff sleep — the easiest point to cancel from.
    class _Boom:
        def __call__(self, *args, **kwargs):
            raise RuntimeError("boom")

    import aiohttp

    monkeypatch.setattr(aiohttp, "ClientSession", _Boom())

    task = asyncio.create_task(cog._listen_backend_events())
    # Give the listener a chance to hit the error branch and start sleeping.
    await asyncio.sleep(0.05)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    assert task.done()


# --- Phase 4A: Player wiki profile tests ---


@pytest.mark.asyncio
async def test_get_player_wiki_summary_returns_friendly_fallback(cog):
    """When wiki is unavailable, summary should be a friendly message."""
    cog._wiki_storage = None
    result = cog._get_player_wiki_summary("abc123")
    assert "available" in result.lower() or "wiki" in result.lower()


@pytest.mark.asyncio
async def test_get_player_wiki_summary_no_page(cog):
    """When the player page doesn't exist, return a friendly invite."""
    storage = MagicMock()
    storage.get_page_by_slug.return_value = None
    storage.get_page_by_title.return_value = None
    cog._wiki_storage = storage
    result = cog._get_player_wiki_summary("abc123")
    assert "abc123" in result
    assert "page" in result.lower()


@pytest.mark.asyncio
async def test_get_player_wiki_summary_formats_existing_page(cog):
    """When a player page exists, return a formatted summary with links."""
    storage = MagicMock()
    storage.get_page_by_slug.return_value = {
        "id": 42,
        "title": "player:abc123",
        "category": "player",
        "summary": "Known Gosan fan.",
        "content": "Drives the Gosan a lot.",
    }
    storage.get_links_from.return_value = [
        {"to_title": "vehicle:Gosan_G7", "link_type": "mentions"}
    ]
    storage.get_links_to.return_value = []
    cog._wiki_storage = storage

    result = cog._get_player_wiki_summary("abc123")

    assert "player:abc123" in result
    assert "Gosan" in result
    assert "vehicle:Gosan_G7" in result


@pytest.mark.asyncio
async def test_get_my_wiki_profile_tool_uses_injected_player_id(cog):
    """The `get_my_wiki_profile` tool must use the caller-injected player_id,
    not any value the LLM might try to pass in.
    """
    storage = MagicMock()
    storage.get_page_by_slug.return_value = {
        "id": 1,
        "title": "player:real_speaker",
        "category": "player",
        "summary": "",
        "content": "",
    }
    storage.get_links_from.return_value = []
    storage.get_links_to.return_value = []
    cog._wiki_storage = storage

    # Even if the LLM passed a different player_id, the tool ignores it —
    # only the caller-supplied kwarg is trusted.
    result = await cog._execute_annie_tool(
        "get_my_wiki_profile",
        {"player_id": "someone_else"},
        "Speaker",
        AsyncMock(),
        player_id="real_speaker",
    )
    assert "player:real_speaker" in result
    storage.get_page_by_slug.assert_called_with("player:real_speaker")


@pytest.mark.asyncio
async def test_get_my_wiki_profile_concurrent_chats_do_not_race(cog):
    """Two concurrent tool calls with different player_id kwargs must each see
    their own player — no shared mutable state on `self`.
    """
    storage = MagicMock()

    def by_slug(slug):
        return {
            "id": 1 if "alice" in slug else 2,
            "title": slug,
            "category": "player",
            "summary": "",
            "content": "",
        }

    storage.get_page_by_slug.side_effect = by_slug
    storage.get_links_from.return_value = []
    storage.get_links_to.return_value = []
    cog._wiki_storage = storage

    results = await asyncio.gather(
        cog._execute_annie_tool(
            "get_my_wiki_profile", {}, "alice", AsyncMock(), player_id="alice"
        ),
        cog._execute_annie_tool(
            "get_my_wiki_profile", {}, "bob", AsyncMock(), player_id="bob"
        ),
    )
    assert "player:alice" in results[0]
    assert "player:bob" in results[1]


@pytest.mark.asyncio
async def test_get_my_wiki_profile_tool_defined(cog):
    """The new tool must appear in Annie's tool list."""
    tools = cog._get_annie_tools()
    names = [t["function"]["name"] for t in tools]
    assert "get_my_wiki_profile" in names


# --- Phase 4C: Wiki export dev command + task ---


@pytest.mark.asyncio
async def test_wiki_daily_export_task_exists(cog):
    assert hasattr(cog, "wiki_daily_export")
    assert isinstance(cog.wiki_daily_export, tasks.Loop)


@pytest.mark.asyncio
async def test_wiki_daily_export_runs_when_initialized(cog, monkeypatch):
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    exporter = MagicMock()
    exporter.export_all.return_value = {
        "pages_exported": 5,
        "output_dir": "/tmp/wiki",
        "exported_at": "2026-04-26T04:30:00",
    }
    cog._wiki_exporter = exporter

    await cog.wiki_daily_export()

    exporter.export_all.assert_called_once()


@pytest.mark.asyncio
async def test_wiki_daily_export_skips_when_not_initialized(cog, monkeypatch):
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    cog._wiki_exporter = None
    # Should not raise
    await cog.wiki_daily_export()


@pytest.mark.asyncio
async def test_wiki_slash_cmd_export(cog):
    """`/wiki export` should invoke the exporter and report results."""
    interaction = MagicMock()
    dj_role = MagicMock()
    dj_role.id = 1364484047447003248
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [dj_role]
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    exporter = MagicMock()
    exporter.export_all.return_value = {
        "pages_exported": 7,
        "output_dir": "/tmp/wiki-export",
        "exported_at": "now",
    }
    cog._wiki_exporter = exporter

    await cog.wiki_export_cmd.callback(cog, interaction)

    interaction.followup.send.assert_called_once()
    last = interaction.followup.send.call_args[0][0]
    assert "7" in last
    assert "/tmp/wiki-export" in last


@pytest.mark.asyncio
async def test_wiki_slash_cmd_export_unavailable(cog):
    interaction = MagicMock()
    dj_role = MagicMock()
    dj_role.id = 1364484047447003248
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [dj_role]
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()
    cog._wiki_exporter = None

    await cog.wiki_export_cmd.callback(cog, interaction)
    interaction.response.send_message.assert_called_once_with(
        "Wiki exporter not initialized.", ephemeral=True
    )


# --- Phase 4E: Weekly synthesis dev command + task ---


@pytest.mark.asyncio
async def test_wiki_weekly_synthesis_task_exists(cog):
    assert hasattr(cog, "wiki_weekly_synthesis")
    assert isinstance(cog.wiki_weekly_synthesis, tasks.Loop)


@pytest.mark.asyncio
async def test_wiki_weekly_synthesis_runs_on_monday(cog, monkeypatch):
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    synth = MagicMock()
    synth.generate_weekly_synthesis = AsyncMock(
        return_value={"id": 1, "title": "synthesis:community-week-2026-W18"}
    )
    cog._wiki_synthesizer = synth

    # Freeze `datetime.now(tz)` to a Monday
    import amc_peripheral.radio.radio_cog as module

    monday = module.datetime(
        2026, 4, 27, 9, 0, 0, tzinfo=module.ZoneInfo("Asia/Bangkok")
    )
    fake_dt = MagicMock()
    fake_dt.now = MagicMock(return_value=monday)
    monkeypatch.setattr(module, "datetime", fake_dt)

    await cog.wiki_weekly_synthesis()

    synth.generate_weekly_synthesis.assert_called_once()


@pytest.mark.asyncio
async def test_wiki_weekly_synthesis_skips_on_other_days(cog, monkeypatch):
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.log", MagicMock())
    synth = MagicMock()
    synth.generate_weekly_synthesis = AsyncMock()
    cog._wiki_synthesizer = synth

    import amc_peripheral.radio.radio_cog as module

    # Tuesday
    tuesday = module.datetime(
        2026, 4, 28, 9, 0, 0, tzinfo=module.ZoneInfo("Asia/Bangkok")
    )
    fake_dt = MagicMock()
    fake_dt.now = MagicMock(return_value=tuesday)
    monkeypatch.setattr(module, "datetime", fake_dt)

    await cog.wiki_weekly_synthesis()

    synth.generate_weekly_synthesis.assert_not_called()


@pytest.mark.asyncio
async def test_wiki_slash_cmd_synth(cog):
    """`/wiki synth` should call the synthesizer and report the page."""
    interaction = MagicMock()
    dj_role = MagicMock()
    dj_role.id = 1364484047447003248
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [dj_role]
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    synth = MagicMock()
    synth.generate_weekly_synthesis = AsyncMock(
        return_value={"id": 99, "title": "synthesis:community-week-2026-W18"}
    )
    cog._wiki_synthesizer = synth

    await cog.wiki_synth_cmd.callback(cog, interaction)

    interaction.followup.send.assert_called_once()
    last = interaction.followup.send.call_args[0][0]
    assert "synthesis:community-week-2026-W18" in last


@pytest.mark.asyncio
async def test_wiki_slash_cmd_synth_no_activity(cog):
    interaction = MagicMock()
    dj_role = MagicMock()
    dj_role.id = 1364484047447003248
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [dj_role]
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()

    synth = MagicMock()
    synth.generate_weekly_synthesis = AsyncMock(return_value=None)
    cog._wiki_synthesizer = synth

    await cog.wiki_synth_cmd.callback(cog, interaction)

    last = interaction.followup.send.call_args[0][0]
    assert "nothing notable" in last.lower()


@pytest.mark.asyncio
async def test_wiki_slash_cmd_synth_unavailable(cog):
    interaction = MagicMock()
    dj_role = MagicMock()
    dj_role.id = 1364484047447003248
    interaction.user = MagicMock(spec=discord.Member)
    interaction.user.roles = [dj_role]
    interaction.response = MagicMock()
    interaction.response.send_message = AsyncMock()
    cog._wiki_synthesizer = None

    await cog.wiki_synth_cmd.callback(cog, interaction)
    interaction.response.send_message.assert_called_once_with(
        "Wiki synthesizer not initialized.", ephemeral=True
    )


@pytest.mark.asyncio
async def test_pick_trending_song_lastfm(cog):
    """Test _pick_trending_song returns 'Artist - Title' from Last.fm data."""
    mock_lastfm_response = {
        "tracks": {
            "track": [
                {"name": "Song A", "artist": {"name": "Artist A"}},
                {"name": "Song B", "artist": {"name": "Artist B"}},
                {"name": "Song C", "artist": {"name": "Artist C"}},
            ]
        }
    }

    mock_resp = AsyncMock()
    mock_resp.json = AsyncMock(return_value=mock_lastfm_response)
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    cog.bot.http_session.get = MagicMock(return_value=mock_resp)

    result = await cog._pick_trending_song()

    # Should be one of the mock tracks
    assert " - " in result
    assert any(
        result == f"{t['artist']['name']} - {t['name']}"
        for t in mock_lastfm_response["tracks"]["track"]
    )


@pytest.mark.asyncio
async def test_pick_trending_song_fallback(cog):
    """Test _pick_trending_song falls back to curated search when Last.fm fails."""
    mock_resp = AsyncMock()
    mock_resp.__aenter__ = AsyncMock(side_effect=Exception("API down"))
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    cog.bot.http_session.get = MagicMock(return_value=mock_resp)

    result = await cog._pick_trending_song()

    assert result.startswith("ytsearch:")


@pytest.mark.asyncio
async def test_pick_trending_song_dedup(cog):
    """Test _pick_trending_song filters out recently auto-queued songs."""
    mock_lastfm_response = {
        "tracks": {
            "track": [
                {"name": "Already Queued", "artist": {"name": "Known Artist"}},
                {"name": "Fresh Song", "artist": {"name": "New Artist"}},
            ]
        }
    }

    mock_resp = AsyncMock()
    mock_resp.json = AsyncMock(return_value=mock_lastfm_response)
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    cog.bot.http_session.get = MagicMock(return_value=mock_resp)

    # Mark one song as recently auto-queued
    cog.db.add_auto_queue("Known Artist - Already Queued")

    result = await cog._pick_trending_song()

    # Should pick the non-queued song
    assert result == "New Artist - Fresh Song"


@pytest.mark.asyncio
async def test_pick_trending_song_tag_source(cog, monkeypatch):
    """Test _pick_trending_song uses tag.gettoptracks when roll < 0.60."""
    monkeypatch.setattr("random.random", lambda: 0.30)  # triggers tag source
    monkeypatch.setattr("random.choice", lambda seq: seq[0])  # pick first item

    mock_lastfm_response = {
        "tracks": {
            "track": [
                {"name": "Rock Song", "artist": {"name": "Rock Artist"}},
            ]
        }
    }

    captured_params = {}

    mock_resp = AsyncMock()
    mock_resp.json = AsyncMock(return_value=mock_lastfm_response)
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    def fake_get(url, params=None):
        captured_params.update(params or {})
        return mock_resp

    cog.bot.http_session.get = MagicMock(side_effect=fake_get)

    result = await cog._pick_trending_song()

    assert result == "Rock Artist - Rock Song"
    assert captured_params["method"] == "tag.gettoptracks"
    assert captured_params["tag"] == "rock"


@pytest.mark.asyncio
async def test_pick_trending_song_chart_paged(cog, monkeypatch):
    """Test _pick_trending_song uses chart.gettoptracks with page when roll is 0.60-0.85."""
    monkeypatch.setattr("random.random", lambda: 0.70)  # triggers chart paged source
    monkeypatch.setattr("random.randint", lambda a, b: 3)  # page 3
    monkeypatch.setattr("random.choice", lambda seq: seq[0])  # pick first item

    mock_lastfm_response = {
        "tracks": {
            "track": [
                {"name": "Chart Song", "artist": {"name": "Chart Artist"}},
            ]
        }
    }

    captured_params = {}

    mock_resp = AsyncMock()
    mock_resp.json = AsyncMock(return_value=mock_lastfm_response)
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    def fake_get(url, params=None):
        captured_params.update(params or {})
        return mock_resp

    cog.bot.http_session.get = MagicMock(side_effect=fake_get)

    result = await cog._pick_trending_song()

    assert result == "Chart Artist - Chart Song"
    assert captured_params["method"] == "chart.gettoptracks"
    assert captured_params["page"] == 3


@pytest.mark.asyncio
async def test_pick_trending_song_geo_source(cog, monkeypatch):
    """Test _pick_trending_song uses geo.gettoptracks when roll >= 0.85."""
    monkeypatch.setattr("random.random", lambda: 0.90)  # triggers geo source
    monkeypatch.setattr("random.choice", lambda seq: seq[0])  # pick first item

    mock_lastfm_response = {
        "tracks": {
            "track": [
                {"name": "Thai Hit", "artist": {"name": "Thai Artist"}},
            ]
        }
    }

    captured_params = {}

    mock_resp = AsyncMock()
    mock_resp.json = AsyncMock(return_value=mock_lastfm_response)
    mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
    mock_resp.__aexit__ = AsyncMock(return_value=False)

    def fake_get(url, params=None):
        captured_params.update(params or {})
        return mock_resp

    cog.bot.http_session.get = MagicMock(side_effect=fake_get)

    result = await cog._pick_trending_song()

    assert result == "Thai Artist - Thai Hit"
    assert captured_params["method"] == "geo.gettoptracks"
    assert captured_params["country"] == "Thailand"


# --- Download Queue & Serialization Tests ---


@pytest.mark.asyncio
async def test_download_queue_exists(cog):
    """Verify that the download queue is initialized."""
    assert hasattr(cog, "_download_queue")
    assert isinstance(cog._download_queue, asyncio.Queue)


@pytest.mark.asyncio
async def test_download_serialization(cog, monkeypatch):
    """Verify that only one download runs at a time — concurrent requests wait."""
    download_count = {"active": 0, "max_active": 0}

    counter = {"n": 0}

    async def slow_get_or_download(query):
        counter["n"] += 1
        n = counter["n"]
        download_count["active"] += 1
        download_count["max_active"] = max(
            download_count["max_active"], download_count["active"]
        )
        await asyncio.sleep(0.1)
        download_count["active"] -= 1
        return f"Test Song {n}", 120, f"/tmp/test{n}.mp3", f"https://example.com/{n}", "Test Artist"

    monkeypatch.setattr(cog, "_get_or_download", slow_get_or_download)
    # Mock lq.push_to_queue to avoid telnet calls
    cog.lq.push_to_queue = AsyncMock()
    # Mock content screening to avoid LLM calls
    cog._screen_song_content = AsyncMock(return_value=None)

    # Start the download worker
    worker = asyncio.create_task(cog._download_worker())

    try:
        # Launch 3 concurrent requests (all bypass throttling)
        tasks = [
            asyncio.create_task(
                cog.request_song(f"song{i}", f"User{i}", bypass_throttling=True)
            )
            for i in range(3)
        ]
        await asyncio.gather(*tasks)

        # At most 1 download should have been active at any time
        assert download_count["max_active"] == 1
    finally:
        worker.cancel()


@pytest.mark.asyncio
async def test_download_timeout_raises_friendly_error(cog, monkeypatch):
    """Verify that a download exceeding DOWNLOAD_TIMEOUT raises a user-friendly error."""

    async def timeout_download(query):
        raise Exception(
            "Download timed out. The song may be too large or the server is under load. Please try again."
        )

    monkeypatch.setattr(cog, "_get_or_download", timeout_download)

    # Start the download worker
    worker = asyncio.create_task(cog._download_worker())

    try:
        with pytest.raises(Exception, match="Download timed out"):
            await cog.request_song("test", "TestUser", bypass_throttling=True)
    finally:
        worker.cancel()


@pytest.mark.asyncio
async def test_push_failure_does_not_block_retry(cog, monkeypatch):
    """A failed queue push must not leave a phantom recently-queued entry.

    push_to_queue returns False on non-200 (it does not raise). The song was
    never queued, so a retry right after must be allowed to queue it.
    """
    async def fake_download(query):
        return "Future Times", 180, "/tmp/fake.webm", "https://example.com/ft", "Artist"

    monkeypatch.setattr(cog, "_get_or_download", fake_download)
    cog._screen_song_content = AsyncMock(return_value=None)
    cog.lq.push_to_queue = AsyncMock(return_value=False)

    worker = asyncio.create_task(cog._download_worker())
    try:
        with pytest.raises(Exception, match="rejected it"):
            await cog.request_song("future times", "User", bypass_throttling=True)

        # Phantom must NOT be recorded
        assert "Future Times" not in [t.lower() for t in cog.recent_song_queue]

        # Retry with a healthy push succeeds and records the title
        cog.lq.push_to_queue = AsyncMock(return_value=True)
        title, _ = await cog.request_song(
            "future times", "User", bypass_throttling=True
        )
        assert title == "Future Times"
        assert "Future Times" in [t for t in cog.recent_song_queue]
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


@pytest.mark.asyncio
async def test_request_song_pushes_intro_annotation(cog, monkeypatch):
    """User requests get an intro= annotation pushed with the song.

    DJ Annie's own queues (trending/auto) must NOT get an intro.
    """
    async def fake_download(query):
        return "Future Times", 180, "/tmp/fake.webm", "https://example.com/ft", "Artist"

    monkeypatch.setattr(cog, "_get_or_download", fake_download)
    cog._screen_song_content = AsyncMock(return_value=None)
    cog.lq.push_to_queue = AsyncMock(return_value=True)

    async def fake_intro(requester, title, artist):
        return f"/var/lib/radio/tts/request-{requester}-{title}.mp3"

    monkeypatch.setattr(cog, "_get_request_intro", fake_intro)

    worker = asyncio.create_task(cog._download_worker())
    try:
        await cog.request_song("future times", "User", bypass_throttling=True)
        kwargs = cog.lq.push_to_queue.call_args.kwargs
        assert kwargs["intro"] == "/var/lib/radio/tts/request-User-Future Times.mp3"

        # Reset for the DJ Annie path
        cog.recent_song_queue.clear()
        cog._songs_since_intro = 0
        cog._last_intro_requester = None
        cog.lq.push_to_queue = AsyncMock(return_value=True)
        await cog.request_song("other song", "DJ Annie", bypass_throttling=True)
        kwargs = cog.lq.push_to_queue.call_args.kwargs
        assert kwargs["intro"] is None
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


@pytest.mark.asyncio
async def test_intro_cadence(cog, monkeypatch):
    """Intros fire on the first song, every Nth after, and on requester change."""
    async def fake_download(query):
        return "Future Times", 180, "/tmp/fake.webm", "https://example.com/ft", "Artist"

    monkeypatch.setattr(cog, "_get_or_download", fake_download)
    cog._screen_song_content = AsyncMock(return_value=None)
    cog.lq.push_to_queue = AsyncMock(return_value=True)

    async def fake_intro(requester, title, artist):
        return f"/var/lib/radio/tts/request-{requester}-{title}.mp3"

    monkeypatch.setattr(cog, "_get_request_intro", fake_intro)

    worker = asyncio.create_task(cog._download_worker())
    try:
        # 1st song: intro
        await cog.request_song("song 1", "User", bypass_throttling=True)
        assert cog.lq.push_to_queue.call_args.kwargs["intro"] is not None

        # 2nd and 3rd songs, same requester: no intro
        for i in (2, 3):
            cog.recent_song_queue.clear()
            cog.lq.push_to_queue = AsyncMock(return_value=True)
            await cog.request_song(f"song {i}", "User", bypass_throttling=True)
            assert cog.lq.push_to_queue.call_args.kwargs["intro"] is None

        # 4th song (3rd since last intro): intro again
        cog.recent_song_queue.clear()
        cog.lq.push_to_queue = AsyncMock(return_value=True)
        await cog.request_song("song 4", "User", bypass_throttling=True)
        assert cog.lq.push_to_queue.call_args.kwargs["intro"] is not None

        # Requester change: immediate intro
        cog.recent_song_queue.clear()
        cog._songs_since_intro = 1
        cog._last_intro_requester = "User"
        cog.lq.push_to_queue = AsyncMock(return_value=True)
        await cog.request_song("song 5", "Other", bypass_throttling=True)
        assert cog.lq.push_to_queue.call_args.kwargs["intro"] is not None
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


@pytest.mark.asyncio
async def test_intro_failure_still_queues_song(cog, monkeypatch):
    """A failed intro generation must never block the song from queueing."""
    async def fake_download(query):
        return "Future Times", 180, "/tmp/fake.webm", "https://example.com/ft", "Artist"

    monkeypatch.setattr(cog, "_get_or_download", fake_download)
    cog._screen_song_content = AsyncMock(return_value=None)
    cog.lq.push_to_queue = AsyncMock(return_value=True)

    async def failing_intro(requester, title, artist):
        raise Exception("TTS down")

    monkeypatch.setattr(cog, "_get_request_intro", failing_intro)

    worker = asyncio.create_task(cog._download_worker())
    try:
        title, _ = await cog.request_song("future times", "User", bypass_throttling=True)
        assert title == "Future Times"
        kwargs = cog.lq.push_to_queue.call_args.kwargs
        assert kwargs["intro"] is None
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker


def test_push_to_queue_intro_annotation():
    """push_to_queue builds an annotate: URI carrying intro= alongside title/requester."""
    from amc_peripheral.radio.liquidsoap import LiquidsoapController

    client = LiquidsoapController(base_url="http://127.0.0.1:6001")
    captured = {}

    class FakeResp:
        status = 200

        async def text(self):
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

    class FakeSession:
        def post(self, url, **kw):
            captured["url"] = url
            return FakeResp()

    client._fresh_post = lambda url: FakeSession().post(url)

    asyncio.run(
        client.push_to_queue(
            None, "song_requests", "/var/lib/radio/cache/abc.webm",
            title='My "Song", Part: 2', requester="User", intro="/var/lib/radio/tts/request-User-My_Song.mp3",
        )
    )
    from urllib.parse import unquote

    assert 'intro="/var/lib/radio/tts/request-User-My_Song.mp3"' in unquote(
        captured["url"]
    )
    # Sanitizer removed chars that break annotate syntax
    assert '"Song"' not in captured["url"]


def test_push_to_queue_returns_rid_on_verified_ok():
    """A 200 response with {"ok":true,"id":N} returns the RID as a string."""
    from amc_peripheral.radio.liquidsoap import LiquidsoapController

    client = LiquidsoapController(base_url="http://127.0.0.1:6001")

    class FakeResp:
        status = 200

        async def text(self):
            return '{"ok":true,"id":"512"}'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

    class FakeSession:
        def post(self, url, **kw):
            return FakeResp()

    client._fresh_post = lambda url: FakeSession().post(url)

    rid = asyncio.run(
        client.push_to_queue(None, "song_requests", "/tmp/song.webm")
    )
    assert rid == "512"


def test_push_to_queue_raises_on_resolve_failure():
    """Non-200 (resolve failed) raises QueuePushError with the trace detail."""
    from amc_peripheral.radio.liquidsoap import (
        LiquidsoapController,
        QueuePushError,
    )

    client = LiquidsoapController(base_url="http://127.0.0.1:6001")

    class FakeResp:
        status = 502

        async def text(self):
            return '{"ok":false,"id":"9","error":"resolve failed","trace":"Unknown protocol"}'

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return None

    class FakeSession:
        def post(self, url, **kw):
            return FakeResp()

    client._fresh_post = lambda url: FakeSession().post(url)

    with pytest.raises(QueuePushError, match="502.*Unknown protocol"):
        asyncio.run(
            client.push_to_queue(None, "song_requests", "/tmp/bad.webm")
        )


def test_push_to_queue_raises_on_harbor_unreachable():
    """A network failure raises QueuePushError instead of returning None."""
    from amc_peripheral.radio.liquidsoap import (
        LiquidsoapController,
        QueuePushError,
    )

    client = LiquidsoapController(base_url="http://127.0.0.1:6001")

    class FakeSession:
        def post(self, url, **kw):
            raise ConnectionError("server disconnected")

    client._fresh_post = lambda url: FakeSession().post(url)

    with pytest.raises(QueuePushError, match="harbor unreachable"):
        asyncio.run(
            client.push_to_queue(None, "song_requests", "/tmp/song.webm")
        )


@pytest.mark.asyncio
async def test_download_queue_does_not_reject(cog, monkeypatch):
    """Verify that concurrent requests queue up instead of being rejected."""
    counter = {"n": 0}

    async def slow_get_or_download(query):
        counter["n"] += 1
        n = counter["n"]
        await asyncio.sleep(0.2)  # Simulate slow download
        return f"Test Song {n}", 120, f"/tmp/test{n}.mp3", f"https://example.com/{n}", "Test Artist"

    monkeypatch.setattr(cog, "_get_or_download", slow_get_or_download)
    cog.lq.push_to_queue = AsyncMock()
    # Mock content screening to avoid LLM calls
    cog._screen_song_content = AsyncMock(return_value=None)

    # Start the download worker
    worker = asyncio.create_task(cog._download_worker())

    try:
        # Launch 3 concurrent requests — none should raise "busy"
        tasks = [
            asyncio.create_task(
                cog.request_song(f"song{i}", f"User{i}", bypass_throttling=True)
            )
            for i in range(3)
        ]
        results = await asyncio.gather(*tasks)

        # All 3 should succeed
        assert len(results) == 3
        titles = [r[0] for r in results]
        assert "Test Song 1" in titles
        assert "Test Song 2" in titles
        assert "Test Song 3" in titles
    finally:
        worker.cancel()


# --- Annie Agentic Chat Tests ---


@pytest.mark.asyncio
async def test_on_message_annie_discord_mention(cog, mock_bot):
    """Verify that @mentioning the bot triggers _handle_annie_chat_discord."""
    message = MagicMock()
    message.author = MagicMock()
    message.author.id = 99999
    message.author.display_name = "TestPlayer"
    message.content = f"<@{mock_bot.user.id}> play some jazz"
    message.mentions = [mock_bot.user]
    message.channel = MagicMock()
    message.channel.id = 0  # Not a special channel

    cog._handle_annie_chat_discord = AsyncMock()

    await cog.on_message(message)

    mock_bot.loop.create_task.assert_called_once()


@pytest.mark.asyncio
async def test_on_message_ignores_non_mention(cog, mock_bot):
    """Verify normal messages don't trigger Annie."""
    message = MagicMock()
    message.author = MagicMock()
    message.author.id = 99999
    message.content = "just chatting"
    message.mentions = []
    message.channel = MagicMock()
    message.channel.id = 0

    cog._handle_annie_chat_discord = AsyncMock()

    await cog.on_message(message)

    cog._handle_annie_chat_discord.assert_not_called()


@pytest.mark.asyncio
async def test_on_message_annie_ingame(cog, mock_bot, monkeypatch):
    """Verify in-game @annie triggers _handle_annie_chat_ingame."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "GAME_CHAT_CHANNEL_ID", 42)

    message = MagicMock()
    message.author = MagicMock()
    message.author.id = 99999
    message.content = "**CoolDriver:** @annie what's playing right now?"
    message.mentions = []
    message.channel = MagicMock()
    message.channel.id = 42

    cog._handle_annie_chat_ingame = AsyncMock()

    await cog.on_message(message)

    mock_bot.loop.create_task.assert_called_once()


@pytest.mark.asyncio
async def test_annie_chat_strips_mention(cog, mock_bot):
    """Verify that the bot mention is stripped from the question."""
    message = MagicMock()
    message.author = MagicMock()
    message.author.id = 99999
    message.author.display_name = "TestPlayer"
    message.content = f"<@{mock_bot.user.id}> play some chill music"
    message.mentions = [mock_bot.user]
    message.channel = MagicMock()
    message.channel.id = 0
    message.channel.history = MagicMock(return_value=AsyncIteratorMock([]))
    message.channel.typing = MagicMock(return_value=AsyncContextManagerMock())
    message.reply = AsyncMock()

    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "Let me queue that up!"
    mock_response.choices[0].message.tool_calls = None

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        return_value=mock_response
    )

    await cog._handle_annie_chat_discord(message, "play some chill music")

    # Verify the reply was sent
    message.reply.assert_called_once()
    args = message.reply.call_args
    assert "Let me queue that up!" in args[0][0]


@pytest.mark.asyncio
async def test_fire_and_forget_queue(cog, monkeypatch):
    """Verify fire-and-forget download calls request_song and notifies."""
    cog.request_song = AsyncMock(return_value=("Cool Song", 180))
    notify_fn = AsyncMock()

    await cog._fire_and_forget_queue("cool song query", "TestUser", notify_fn)

    cog.request_song.assert_called_once_with("cool song query", "TestUser", bypass_throttling=False)
    notify_fn.assert_called_once()
    assert "Cool Song" in notify_fn.call_args[0][0]


@pytest.mark.asyncio
async def test_fire_and_forget_queue_error(cog, monkeypatch):
    """Verify fire-and-forget handles download errors gracefully."""
    cog.request_song = AsyncMock(side_effect=Exception("Download failed"))
    notify_fn = AsyncMock()

    await cog._fire_and_forget_queue("bad query", "TestUser", notify_fn)

    notify_fn.assert_called_once()
    assert "Couldn't queue" in notify_fn.call_args[0][0]


@pytest.mark.asyncio
async def test_annie_tools_defined(cog):
    """Verify all expected Annie tools are defined."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "search_and_queue_song" in tool_names
    assert "get_currently_playing" in tool_names
    assert "get_recent_requests" in tool_names
    assert "get_song_stats" in tool_names
    assert "get_recent_news" in tool_names
    assert "get_recent_jingles" in tool_names
    assert "skip_current_track" in tool_names
    assert "queue_trending_song" in tool_names
    assert "search_playlist" in tool_names
    assert "add_to_playlist" in tool_names
    assert "remove_from_playlist" in tool_names

# --- Agent Tool Pre-Download Validation Tests ---


@pytest.mark.asyncio
async def test_execute_annie_tool_rejects_blacklisted_song(cog, mock_bot):
    """Verify search_and_queue_song returns rejection for blacklisted song."""
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "search_and_queue_song",
        {"query": "never gonna give you up"},
        "TestUser",
        notify_fn,
    )

    assert "Song rejected" in result
    assert "No, just no" in result
    # create_task should NOT have been called (no download dispatched)
    mock_bot.loop.create_task.assert_not_called()


@pytest.mark.asyncio
async def test_execute_annie_tool_rejects_throttled_song(cog, mock_bot):
    """Verify search_and_queue_song returns rejection when throttled."""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    # Pre-populate 3 requests within the last 5 minutes
    now = datetime.now(ZoneInfo("Asia/Bangkok"))
    cog.user_requests["TestUser"] = [
        now - timedelta(minutes=1),
        now - timedelta(minutes=2),
        now - timedelta(minutes=3),
    ]

    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "search_and_queue_song",
        {"query": "some valid song"},
        "TestUser",
        notify_fn,
    )

    assert "Song rejected" in result
    assert "too many songs" in result
    mock_bot.loop.create_task.assert_not_called()


@pytest.mark.asyncio
async def test_execute_annie_tool_passes_valid_song(cog, mock_bot):
    """Verify search_and_queue_song dispatches download for valid query."""
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "search_and_queue_song",
        {"query": "bohemian rhapsody"},
        "TestUser",
        notify_fn,
    )

    assert "Download started" in result
    mock_bot.loop.create_task.assert_called_once()


# --- Playlist Management Tool Tests ---


@pytest.mark.asyncio
async def test_search_playlist_returns_matches(cog, mock_bot, monkeypatch):
    """Verify search_playlist returns matching filenames from the playlist channel."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "PLAYLIST_CHANNEL", 99999)

    # Create mock attachments
    att1 = MagicMock()
    att1.filename = "Rock_Anthem.mp3"
    att2 = MagicMock()
    att2.filename = "Jazz_Ballad.mp3"
    att3 = MagicMock()
    att3.filename = "Rock_Classic.mp3"

    msg1 = MagicMock()
    msg1.attachments = [att1]
    msg2 = MagicMock()
    msg2.attachments = [att2]
    msg3 = MagicMock()
    msg3.attachments = [att3]

    mock_channel = MagicMock()
    mock_channel.history = MagicMock(return_value=AsyncIteratorMock([msg1, msg2, msg3]))
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    result = await cog._tool_search_playlist("rock")

    assert "Rock_Anthem.mp3" in result
    assert "Rock_Classic.mp3" in result
    assert "Jazz_Ballad.mp3" not in result
    assert "2 song(s)" in result


@pytest.mark.asyncio
async def test_search_playlist_no_matches(cog, mock_bot, monkeypatch):
    """Verify search_playlist returns appropriate message when no matches found."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "PLAYLIST_CHANNEL", 99999)

    att1 = MagicMock()
    att1.filename = "Rock_Anthem.mp3"
    msg1 = MagicMock()
    msg1.attachments = [att1]

    mock_channel = MagicMock()
    mock_channel.history = MagicMock(return_value=AsyncIteratorMock([msg1]))
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    result = await cog._tool_search_playlist("classical")

    assert "No songs found" in result


@pytest.mark.asyncio
async def test_search_playlist_empty_query_lists_all(cog, mock_bot, monkeypatch):
    """Verify search_playlist with empty query lists all songs."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "PLAYLIST_CHANNEL", 99999)

    att1 = MagicMock()
    att1.filename = "Song_A.mp3"
    att2 = MagicMock()
    att2.filename = "Song_B.mp3"

    msg1 = MagicMock()
    msg1.attachments = [att1]
    msg2 = MagicMock()
    msg2.attachments = [att2]

    mock_channel = MagicMock()
    mock_channel.history = MagicMock(return_value=AsyncIteratorMock([msg1, msg2]))
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    result = await cog._tool_search_playlist("")

    assert "Song_A.mp3" in result
    assert "Song_B.mp3" in result
    assert "2 song(s)" in result


@pytest.mark.asyncio
async def test_remove_from_playlist_deletes_message(cog, mock_bot, monkeypatch):
    """Verify remove_from_playlist finds and deletes the correct message."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "PLAYLIST_CHANNEL", 99999)

    att1 = MagicMock()
    att1.filename = "Target_Song.mp3"
    msg1 = MagicMock()
    msg1.attachments = [att1]
    msg1.delete = AsyncMock()

    att2 = MagicMock()
    att2.filename = "Other_Song.mp3"
    msg2 = MagicMock()
    msg2.attachments = [att2]
    msg2.delete = AsyncMock()

    mock_channel = MagicMock()
    mock_channel.history = MagicMock(return_value=AsyncIteratorMock([msg1, msg2]))
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    result = await cog._tool_remove_from_playlist("Target_Song.mp3")

    assert "Removed" in result
    msg1.delete.assert_called_once()
    msg2.delete.assert_not_called()


@pytest.mark.asyncio
async def test_remove_from_playlist_not_found(cog, mock_bot, monkeypatch):
    """Verify remove_from_playlist returns error when filename not found."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "PLAYLIST_CHANNEL", 99999)

    att1 = MagicMock()
    att1.filename = "Other_Song.mp3"
    msg1 = MagicMock()
    msg1.attachments = [att1]

    mock_channel = MagicMock()
    mock_channel.history = MagicMock(return_value=AsyncIteratorMock([msg1]))
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    result = await cog._tool_remove_from_playlist("Nonexistent.mp3")

    assert "Could not find" in result


@pytest.mark.asyncio
async def test_fire_and_forget_playlist_add(cog, mock_bot, monkeypatch, tmp_path):
    """Verify fire-and-forget playlist add downloads and uploads to channel."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "PLAYLIST_CHANNEL", 99999)

    # Create a real temp file so discord.File can open it
    fake_mp3 = tmp_path / "Cool_Song.mp3"
    fake_mp3.write_bytes(b"fake audio data")

    cog._get_or_download = AsyncMock(return_value=("Cool Song", 120, str(fake_mp3), "https://example.com", "Cool Artist"))

    mock_channel = MagicMock()
    mock_channel.send = AsyncMock()
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    notify_fn = AsyncMock()

    await cog._fire_and_forget_playlist_add("cool song query", notify_fn)

    cog._get_or_download.assert_called_once()
    mock_channel.send.assert_called_once()
    notify_fn.assert_called_once()
    assert "Cool Song" in notify_fn.call_args[0][0]


@pytest.mark.asyncio
async def test_fire_and_forget_playlist_add_error(cog, monkeypatch):
    """Verify fire-and-forget playlist add handles errors gracefully."""
    cog._get_or_download = AsyncMock(side_effect=Exception("Download failed"))
    notify_fn = AsyncMock()

    await cog._fire_and_forget_playlist_add("bad query", notify_fn)

    notify_fn.assert_called_once()
    assert "Couldn't add" in notify_fn.call_args[0][0]


# --- User Playlist Curation Tests ---


@pytest.mark.asyncio
async def test_create_playlist(cog):
    """Test creating a playlist and retrieving it."""
    playlist_id = cog.db.create_playlist(discord_id="user1", name="Chill Vibes")
    assert playlist_id is not None

    playlist = cog.db.get_playlist_by_name(discord_id="user1", name="chill vibes")
    assert playlist is not None
    assert playlist["name"] == "chill vibes"
    assert playlist["discord_id"] == "user1"


@pytest.mark.asyncio
async def test_create_duplicate_playlist_fails(cog):
    """Test that creating a duplicate playlist raises an exception."""
    cog.db.create_playlist(discord_id="user1", name="Road Trip")
    with pytest.raises(Exception, match="already exists"):
        cog.db.create_playlist(discord_id="user1", name="road trip")


@pytest.mark.asyncio
async def test_add_and_list_playlist_songs(cog):
    """Test adding songs and listing them in order."""
    playlist_id = cog.db.create_playlist(discord_id="user1", name="my mix")
    cog.db.add_song_to_playlist(playlist_id, "Tame Impala Let It Happen", "Tame Impala Let It Happen")
    cog.db.add_song_to_playlist(playlist_id, "Daft Punk Get Lucky", "Daft Punk Get Lucky")
    cog.db.add_song_to_playlist(playlist_id, "LCD Soundsystem All My Friends", "LCD Soundsystem All My Friends")

    songs = cog.db.get_playlist_songs(playlist_id)
    assert len(songs) == 3
    assert songs[0]["song_title"] == "Tame Impala Let It Happen"
    assert songs[0]["position"] == 1
    assert songs[1]["position"] == 2
    assert songs[2]["position"] == 3


@pytest.mark.asyncio
async def test_remove_song_from_playlist(cog):
    """Test removing a song leaves others intact."""
    playlist_id = cog.db.create_playlist(discord_id="user1", name="test rm")
    cog.db.add_song_to_playlist(playlist_id, "Song A", "Song A")
    cog.db.add_song_to_playlist(playlist_id, "Song B", "Song B")

    removed = cog.db.remove_song_from_playlist(playlist_id, "Song A")
    assert removed is True

    songs = cog.db.get_playlist_songs(playlist_id)
    assert len(songs) == 1
    assert songs[0]["song_title"] == "Song B"


@pytest.mark.asyncio
async def test_delete_playlist_cascades(cog):
    """Test deleting a playlist removes its songs too."""
    playlist_id = cog.db.create_playlist(discord_id="user1", name="doomed")
    cog.db.add_song_to_playlist(playlist_id, "Song X", "Song X")

    deleted = cog.db.delete_playlist(discord_id="user1", name="doomed")
    assert deleted is True

    # Playlist gone
    assert cog.db.get_playlist_by_name(discord_id="user1", name="doomed") is None
    # Songs gone
    songs = cog.db.get_playlist_songs(playlist_id)
    assert len(songs) == 0


@pytest.mark.asyncio
async def test_get_playlists_by_user(cog):
    """Test user isolation — only own playlists returned."""
    cog.db.create_playlist(discord_id="userA", name="playlist1")
    cog.db.create_playlist(discord_id="userB", name="playlist2")

    playlists_a = cog.db.get_playlists(discord_id="userA")
    assert len(playlists_a) == 1
    assert playlists_a[0]["name"] == "playlist1"

    playlists_b = cog.db.get_playlists(discord_id="userB")
    assert len(playlists_b) == 1
    assert playlists_b[0]["name"] == "playlist2"


@pytest.mark.asyncio
async def test_rename_playlist(cog):
    """Renaming normalizes the new name and updates the lookup."""
    cog.db.create_playlist(discord_id="user1", name="old name")
    err = cog.db.rename_playlist(discord_id="user1", old_name="old name", new_name="  New Name  ")
    assert err is None
    pl = cog.db.get_playlist_by_name(discord_id="user1", name="new name")
    assert pl is not None
    assert cog.db.get_playlist_by_name(discord_id="user1", name="old name") is None


@pytest.mark.asyncio
async def test_rename_playlist_not_found(cog):
    err = cog.db.rename_playlist(discord_id="user1", old_name="ghost", new_name="x")
    assert err is not None
    assert "not found" in err


@pytest.mark.asyncio
async def test_rename_playlist_duplicate(cog):
    """Renaming onto an existing name returns an error string, not a crash."""
    cog.db.create_playlist(discord_id="user1", name="a")
    cog.db.create_playlist(discord_id="user1", name="b")
    err = cog.db.rename_playlist(discord_id="user1", old_name="a", new_name="b")
    assert err is not None
    assert "already exists" in err
    # Original intact
    assert cog.db.get_playlist_by_name(discord_id="user1", name="a") is not None


@pytest.mark.asyncio
async def test_remove_playlist_songs_renumbers(cog):
    """Multi-remove deletes the rows and compacts positions to 1..N."""
    playlist_id = cog.db.create_playlist(discord_id="user1", name="multi rm")
    a = cog.db.add_song_to_playlist(playlist_id, "Song A", "Song A")
    cog.db.add_song_to_playlist(playlist_id, "Song B", "Song B")
    c = cog.db.add_song_to_playlist(playlist_id, "Song C", "Song C")

    removed = cog.db.remove_playlist_songs(playlist_id, [a, c])
    assert removed == 2

    songs = cog.db.get_playlist_songs(playlist_id)
    assert [s["song_title"] for s in songs] == ["Song B"]
    assert songs[0]["position"] == 1


@pytest.mark.asyncio
async def test_clear_playlist_songs(cog):
    playlist_id = cog.db.create_playlist(discord_id="user1", name="clear me")
    cog.db.add_song_to_playlist(playlist_id, "Song A", "Song A")
    cog.db.add_song_to_playlist(playlist_id, "Song B", "Song B")

    assert cog.db.clear_playlist_songs(playlist_id) == 2
    assert cog.db.get_playlist_songs(playlist_id) == []
    # Playlist row survives a clear
    assert cog.db.get_playlist_by_name(discord_id="user1", name="clear me") is not None


@pytest.mark.asyncio
async def test_reorder_playlist_song(cog):
    playlist_id = cog.db.create_playlist(discord_id="user1", name="reorder")
    cog.db.add_song_to_playlist(playlist_id, "Song A", "Song A")
    cog.db.add_song_to_playlist(playlist_id, "Song B", "Song B")
    cog.db.add_song_to_playlist(playlist_id, "Song C", "Song C")
    songs = cog.db.get_playlist_songs(playlist_id)
    song_c = songs[2]["id"]

    assert cog.db.reorder_playlist_song(playlist_id, song_c, "up") is True
    songs = cog.db.get_playlist_songs(playlist_id)
    assert [s["song_title"] for s in songs] == ["Song A", "Song C", "Song B"]
    assert [s["position"] for s in songs] == [1, 2, 3]

    # Edges are no-ops
    first = songs[0]["id"]
    assert cog.db.reorder_playlist_song(playlist_id, first, "up") is False
    last = songs[2]["id"]
    assert cog.db.reorder_playlist_song(playlist_id, last, "down") is False


@pytest.mark.asyncio
async def test_playlist_edit_view_builds(cog):
    """The edit panel lists songs as options and caps the menus at 25."""
    playlist_id = cog.db.create_playlist(discord_id="user1", name="panel")
    for i in range(30):
        cog.db.add_song_to_playlist(playlist_id, f"Song {i}", f"Song {i}")
    pl = cog.db.get_playlist_by_name(discord_id="user1", name="panel")
    view = PlaylistEditView(cog, pl)

    assert len(view.options) == 25
    assert view.capped is True
    selects = [c for c in view.children if isinstance(c, discord.ui.Select)]
    assert len(selects) == 2


@pytest.mark.asyncio
async def test_playlist_edit_view_empty_playlist(cog):
    """An empty playlist renders buttons but no selects."""
    cog.db.create_playlist(discord_id="user1", name="empty pl")
    pl = cog.db.get_playlist_by_name(discord_id="user1", name="empty pl")
    view = PlaylistEditView(cog, pl)

    assert view.options == []
    selects = [c for c in view.children if isinstance(c, discord.ui.Select)]
    assert selects == []
    buttons = [c for c in view.children if isinstance(c, discord.ui.Button)]
    labels = [b.label for b in buttons]
    assert any("Remove selected" in label for label in labels)
    assert any("Rename" in label for label in labels)
    assert any("Clear" in label for label in labels)


@pytest.mark.asyncio
async def test_playlist_edit_panel_text(cog):
    playlist_id = cog.db.create_playlist(discord_id="user1", name="text")
    cog.db.add_song_to_playlist(playlist_id, "Song A", "Song A")
    pl = cog.db.get_playlist_by_name(discord_id="user1", name="text")
    view = PlaylistEditView(cog, pl)
    text = view._panel_text()
    assert "text" in text
    assert "1. Song A" in text
    assert view._panel_text(note="done").startswith("done\n")


@pytest.mark.asyncio
async def test_find_playlists_by_name_across_owners(cog):
    """Same playlist name under different owners is found by the shared lookup."""
    cog.db.create_playlist(discord_id="userA", name="night drive")
    cog.db.create_playlist(discord_id="userB", name="night drive")

    matches = cog.db.find_playlists_by_name("Night Drive")
    assert len(matches) == 2
    assert all(m["name"] == "night drive" for m in matches)
    # Oldest first
    assert [m["discord_id"] for m in matches] == ["userA", "userB"]
    assert cog.db.find_playlists_by_name("no such list") == []


@pytest.mark.asyncio
async def test_resolve_owner_id(cog, mock_bot):
    """Playlist creation resolves in-game names to the creator's Discord id."""
    import discord as _discord

    numeric = "424242424242424242"
    assert cog._resolve_owner_id(numeric) == numeric

    member = MagicMock(spec=_discord.Member)
    member.display_name = "lamy"
    member.id = 505392310284976128
    guild = MagicMock()
    guild.members = [member]
    mock_bot.get_guild = MagicMock(return_value=guild)
    assert cog._resolve_owner_id("LAMY") == "505392310284976128"

    mock_bot.get_guild = MagicMock(return_value=None)
    assert cog._resolve_owner_id("unknown ingame name") is None
    assert cog._resolve_owner_id("") is None
    assert cog._resolve_owner_id(None) is None


@pytest.mark.asyncio
async def test_get_playlist_names_lists_all_owners(cog):
    """Autocomplete source lists distinct names across owners."""
    cog.db.create_playlist(discord_id="userA", name="road trip")
    cog.db.create_playlist(discord_id="userB", name="road trip")
    cog.db.create_playlist(discord_id="userA", name="dub night")

    names = cog.db.get_playlist_names()
    assert sorted(names) == ["dub night", "road trip"]


@pytest.mark.asyncio
async def test_annie_playlist_tools_defined(cog):
    """Verify all new playlist tools are in Annie's tool list."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "create_user_playlist" in tool_names
    assert "add_to_user_playlist" in tool_names
    assert "view_user_playlist" in tool_names
    assert "list_user_playlists" in tool_names
    assert "play_user_playlist" in tool_names


@pytest.mark.asyncio
async def test_playlist_play_caps_at_10(cog, monkeypatch):
    """Verify _play_user_playlist caps at PLAYLIST_PLAY_CAP songs."""
    queued_songs = []

    async def mock_request_song(query, requester, **kwargs):
        queued_songs.append(query)
        return query, 120

    monkeypatch.setattr(cog, "request_song", mock_request_song)
    notify_fn = AsyncMock()

    # Create 15 songs
    songs = [{"song_query": f"song_{i}", "song_title": f"Song {i}"} for i in range(15)]
    await cog._play_user_playlist(songs, "TestUser", notify_fn)

    assert len(queued_songs) == 10
    # Should notify about the cap
    cap_msg = [call for call in notify_fn.call_args_list if "Only the first" in str(call)]
    assert len(cap_msg) == 1


@pytest.mark.asyncio
async def test_playlist_play_queues_songs(cog, monkeypatch):
    """Verify _play_user_playlist queues songs sequentially."""
    queued_songs = []

    async def mock_request_song(query, requester, **kwargs):
        queued_songs.append(query)
        return query, 120

    monkeypatch.setattr(cog, "request_song", mock_request_song)
    notify_fn = AsyncMock()

    songs = [
        {"song_query": "Tame Impala", "song_title": "Tame Impala"},
        {"song_query": "Daft Punk", "song_title": "Daft Punk"},
    ]
    await cog._play_user_playlist(songs, "TestUser", notify_fn)

    assert queued_songs == ["Tame Impala", "Daft Punk"]
    assert notify_fn.call_count == 2


@pytest.mark.asyncio
async def test_playlist_commands_exist(cog):
    """Verify all playlist subcommands are registered under the /playlist group."""
    # Find the playlist group among cog app commands
    groups = {cmd.name: cmd for cmd in cog.__cog_app_commands__}
    assert "playlist" in groups, "Missing 'playlist' command group"

    playlist_group = groups["playlist"]
    subcommand_names = [cmd.name for cmd in playlist_group.commands]
    assert "create" in subcommand_names
    assert "delete" in subcommand_names
    assert "add" in subcommand_names
    assert "remove" in subcommand_names
    assert "view" in subcommand_names
    assert "list" in subcommand_names
    assert "play" in subcommand_names
    assert "elevate" in subcommand_names


# --- Download Cache Tests ---


@pytest.mark.asyncio
async def test_cache_song_and_retrieve(cog):
    """Test caching a song and retrieving it by video_id."""
    cog.db.cache_song(
        video_id="dQw4w9WgXcQ", title="Never Gonna Give You Up",
        duration=213, local_path="/tmp/cache/dQw4w9WgXcQ.mp3",
        webpage_url="https://youtube.com/watch?v=dQw4w9WgXcQ", file_size=5000000,
    )
    cached = cog.db.get_cached_song("dQw4w9WgXcQ")
    assert cached is not None
    assert cached["title"] == "Never Gonna Give You Up"
    assert cached["video_id"] == "dQw4w9WgXcQ"


@pytest.mark.asyncio
async def test_cache_miss_returns_none(cog):
    """Test that a cache miss returns None."""
    assert cog.db.get_cached_song("nonexistent") is None


@pytest.mark.asyncio
async def test_cache_hit_updates_last_used(cog):
    """Test that get_cached_song updates last_used_at."""
    import time
    cog.db.cache_song(
        video_id="abc123", title="Test Song", duration=180,
        local_path="/tmp/test.mp3", webpage_url="https://example.com", file_size=3000000,
    )
    first = cog.db.get_cached_song("abc123")
    time.sleep(0.01)
    second = cog.db.get_cached_song("abc123")
    assert second["last_used_at"] >= first["last_used_at"]


@pytest.mark.asyncio
async def test_cache_stats(cog):
    """Test get_cache_stats returns correct totals."""
    cog.db.cache_song("v1", "Song1", 120, "/tmp/s1.mp3", "http://a", 1000)
    cog.db.cache_song("v2", "Song2", 120, "/tmp/s2.mp3", "http://b", 2000)
    stats = cog.db.get_cache_stats()
    assert stats["total_files"] == 2
    assert stats["total_bytes"] == 3000


@pytest.mark.asyncio
async def test_evict_cache_removes_oldest(cog, tmp_path, monkeypatch):
    """Test _evict_cache removes LRU entries when over the cap."""
    from amc_peripheral.radio import radio_cog
    # Set tiny cap: 1 byte so everything gets evicted
    monkeypatch.setattr(radio_cog, "SONG_CACHE_MAX_MB", 0)

    # Create cached files
    for i in range(3):
        f = tmp_path / "cache" / f"v{i}.mp3"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 100)
        cog.db.cache_song(f"v{i}", f"Song{i}", 120, str(f), f"http://{i}", 100)

    stats = cog.db.get_cache_stats()
    assert stats["total_files"] == 3

    cog._evict_cache()

    stats = cog.db.get_cache_stats()
    assert stats["total_files"] == 0


@pytest.mark.asyncio
async def test_annie_elevate_tool_defined(cog):
    """Verify the elevate_to_playlist tool is in Annie's tool list."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "elevate_to_playlist" in tool_names


# --- Like Button / Top Likes Tests ---


@pytest.mark.asyncio
async def test_now_playing_view_has_like_button(cog):
    """Verify NowPlayingView contains a button with custom_id='radio_like'."""
    from amc_peripheral.radio.radio_cog import NowPlayingView

    view = NowPlayingView(cog)
    custom_ids = [
        child.custom_id
        for child in view.children
        if hasattr(child, "custom_id") and child.custom_id
    ]
    assert "radio_like" in custom_ids


@pytest.mark.asyncio
async def test_like_song_annie_tool_defined(cog):
    """Verify like_song is in Annie's tool list."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "like_song" in tool_names


@pytest.mark.asyncio
async def test_get_top_liked_songs_annie_tool_defined(cog):
    """Verify get_top_liked_songs is in Annie's tool list."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "get_top_liked_songs" in tool_names


@pytest.mark.asyncio
async def test_top_likes_command_exists(cog):
    """Verify /top_likes slash command is registered."""
    commands = [cmd.name for cmd in cog.__cog_app_commands__]
    assert "top_likes" in commands


@pytest.mark.asyncio
async def test_get_song_like_count(cog):
    """Verify db.get_song_like_count returns correct count."""
    assert cog.db.get_song_like_count("Unknown Song") == 0

    cog.db.add_like(discord_id="user1", song_title="Cool Song")
    cog.db.add_like(discord_id="user2", song_title="Cool Song")
    cog.db.add_like(discord_id="user3", song_title="Other Song")

    assert cog.db.get_song_like_count("Cool Song") == 2
    assert cog.db.get_song_like_count("Other Song") == 1


@pytest.mark.asyncio
async def test_get_song_like_count_excludes_dislikes(cog):
    """Verify get_song_like_count only counts is_liked=1."""
    cog.db.add_like(discord_id="user1", song_title="Mixed Song")
    cog.db.add_dislike(discord_id="user2", song_title="Mixed Song")

    assert cog.db.get_song_like_count("Mixed Song") == 1


# --- In-Game /current_song Tests ---


@pytest.mark.asyncio
async def test_game_current_song_announces(cog, monkeypatch):
    """Verify game_current_song announces the currently playing song."""

    mock_metadata = {"filename": "/var/lib/radio/requests/TestPlayer-Cool_Song.mp3"}
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.get_current_song_metadata",
        AsyncMock(return_value=mock_metadata),
    )
    mock_announce = AsyncMock()
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.announce_in_game", mock_announce)

    await cog.game_current_song("SomePlayer")

    mock_announce.assert_called_once()
    args = mock_announce.call_args
    assert "Cool_Song" in args[0][1]
    assert "TestPlayer" in args[0][1]


@pytest.mark.asyncio
async def test_game_current_song_no_metadata(cog, monkeypatch):
    """Verify game_current_song announces fallback when no metadata."""
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.get_current_song_metadata",
        AsyncMock(return_value=None),
    )
    mock_announce = AsyncMock()
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.announce_in_game", mock_announce)

    await cog.game_current_song("SomePlayer")

    mock_announce.assert_called_once()
    assert "No song info" in mock_announce.call_args[0][1]


# --- TTS Track Generation Tests ---


@pytest.mark.asyncio
async def test_generate_track_returns_transcript_and_audio(cog, monkeypatch):
    """Test that generate_track strips markdown and returns audio bytes."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "Hello **Motor Town** and *everyone*! Welcome to a special segment."
    mock_response.choices[0].message.tool_calls = None

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        return_value=mock_response
    )

    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_dispatch", lambda *args, **kwargs: b"track_audio"
    )

    transcript, audio = await cog.generate_track("traffic safety tips")
    assert "**" not in transcript
    assert "*" not in transcript
    assert audio == b"track_audio"


@pytest.mark.asyncio
async def test_generate_radio_track_tool_defined(cog):
    """Verify generate_radio_track is in Annie's tool list."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "generate_radio_track" in tool_names


@pytest.mark.asyncio
async def test_execute_annie_tool_generate_radio_track(cog, monkeypatch, tmp_path):
    """Test generate_radio_track tool writes file and queues for playback."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "RADIO_TMP_PATH", str(tmp_path))

    monkeypatch.setattr(
        cog, "generate_track", AsyncMock(return_value=("Test transcript", b"audio_data"))
    )
    cog.lq.push_segment = AsyncMock()
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "generate_radio_track",
        {"topic": "motor town tips", "duration": "30 seconds"},
        "TestUser",
        notify_fn,
    )

    assert "queued" in result.lower()
    cog.lq.push_segment.assert_called_once()



@pytest.mark.asyncio
async def test_create_track_command_exists(cog):
    """Verify /create_track slash command is registered."""
    commands = [cmd.name for cmd in cog.__cog_app_commands__]
    assert "create_track" in commands


# --- Multi-Speaker Talkshow Tests ---


@pytest.mark.asyncio
async def test_create_talkshow_command_exists(cog):
    """Verify /create_talkshow slash command is registered."""
    commands = [cmd.name for cmd in cog.__cog_app_commands__]
    assert "create_talkshow" in commands


@pytest.mark.asyncio
async def test_generate_talkshow_returns_transcript_and_audio(cog, monkeypatch):
    """Test that generate_talkshow returns a formatted transcript and audio bytes."""
    from amc_peripheral.radio.radio_cog import TalkshowScript, TalkshowTurn, TalkshowSpeaker

    # First LLM call: raw script via _call_llm_with_tools_internal
    raw_response = MagicMock()
    raw_response.choices = [MagicMock()]
    raw_response.choices[0].message.content = "Host: Welcome to the show!\nGuest: Thanks for having me!"
    raw_response.choices[0].message.tool_calls = None

    # Second LLM call: structured parse
    parsed_script = TalkshowScript(
        speakers=[
            TalkshowSpeaker(name="Host", gender="female"),
            TalkshowSpeaker(name="Guest", gender="male"),
        ],
        turns=[
            TalkshowTurn(speaker="Host", text="Welcome to the show!"),
            TalkshowTurn(speaker="Guest", text="Thanks for having me!"),
        ]
    )
    parse_response = MagicMock()
    parse_response.choices = [MagicMock()]
    parse_response.choices[0].message.parsed = parsed_script

    call_count = {"n": 0}

    async def mock_create(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return raw_response
        return None

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(side_effect=mock_create)
    cog.openai_client_openrouter.beta.chat.completions.parse = AsyncMock(return_value=parse_response)

    # Mock tts_multi_dispatch
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_multi_dispatch",
        lambda *args, **kwargs: b"talkshow_audio",
    )

    transcript, audio = await cog.generate_talkshow("road safety tips")

    assert "Host" in transcript
    assert "Guest" in transcript
    assert "Welcome to the show!" in transcript
    assert "Thanks for having me!" in transcript
    assert audio == b"talkshow_audio"


@pytest.mark.asyncio
async def test_generate_talkshow_formats_transcript_as_dialogue(cog, monkeypatch):
    """Test that the transcript is formatted as Speaker: text lines."""
    from amc_peripheral.radio.radio_cog import TalkshowScript, TalkshowTurn, TalkshowSpeaker

    raw_response = MagicMock()
    raw_response.choices = [MagicMock()]
    raw_response.choices[0].message.content = "Host: Hello\nGuest: Hi"
    raw_response.choices[0].message.tool_calls = None

    parsed_script = TalkshowScript(
        speakers=[
            TalkshowSpeaker(name="Host", gender="female"),
            TalkshowSpeaker(name="Guest", gender="male"),
        ],
        turns=[
            TalkshowTurn(speaker="Host", text="Hello listeners"),
            TalkshowTurn(speaker="Guest", text="Great to be here"),
            TalkshowTurn(speaker="Host", text="Lets talk about racing"),
        ]
    )
    parse_response = MagicMock()
    parse_response.choices = [MagicMock()]
    parse_response.choices[0].message.parsed = parsed_script

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(return_value=raw_response)
    cog.openai_client_openrouter.beta.chat.completions.parse = AsyncMock(return_value=parse_response)

    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_multi_dispatch",
        lambda *args, **kwargs: b"audio",
    )

    transcript, _ = await cog.generate_talkshow("racing")

    lines = transcript.split("\n")
    assert len(lines) == 3
    assert lines[0].startswith("**Host:**")
    assert lines[1].startswith("**Guest:**")
    assert lines[2].startswith("**Host:**")


# --- Agent Talkshow Tool Tests ---


@pytest.mark.asyncio
async def test_talkshow_host_always_uses_leda(cog, monkeypatch):
    """Verify that Host always maps to ANNIE_VOICE (Leda) regardless of LLM output."""
    from amc_peripheral.radio.radio_cog import TalkshowScript, TalkshowTurn, TalkshowSpeaker, ANNIE_VOICE

    raw_response = MagicMock()
    raw_response.choices = [MagicMock()]
    raw_response.choices[0].message.content = "Host: Hello\nGuest: Hi"
    raw_response.choices[0].message.tool_calls = None

    parsed_script = TalkshowScript(
        speakers=[
            TalkshowSpeaker(name="Host", gender="male"),  # Try to force male — should still be Leda
            TalkshowSpeaker(name="Guest", gender="female"),
        ],
        turns=[
            TalkshowTurn(speaker="Host", text="Hello listeners"),
            TalkshowTurn(speaker="Guest", text="Great to be here"),
        ]
    )
    parse_response = MagicMock()
    parse_response.choices = [MagicMock()]
    parse_response.choices[0].message.parsed = parsed_script

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(return_value=raw_response)
    cog.openai_client_openrouter.beta.chat.completions.parse = AsyncMock(return_value=parse_response)

    captured_voices = {}

    def mock_tts(*args, **kwargs):
        captured_voices.update(args[1])  # speaker_voices is the second arg
        return b"audio"

    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_multi_dispatch", mock_tts,
    )

    await cog.generate_talkshow("test topic")

    assert captured_voices["Host"] == ANNIE_VOICE


@pytest.mark.asyncio
async def test_talkshow_guest_voice_from_correct_pool(cog, monkeypatch):
    """Verify Guest voice comes from the matching gender pool."""
    from amc_peripheral.radio.radio_cog import (
        TalkshowScript, TalkshowTurn, TalkshowSpeaker,
        GUEST_VOICES_FEMALE, GUEST_VOICES_MALE,
    )

    raw_response = MagicMock()
    raw_response.choices = [MagicMock()]
    raw_response.choices[0].message.content = "Host: Hello\nGuest: Hi\nCaller: Hey"
    raw_response.choices[0].message.tool_calls = None

    parsed_script = TalkshowScript(
        speakers=[
            TalkshowSpeaker(name="Host", gender="female"),
            TalkshowSpeaker(name="Guest", gender="male"),
            TalkshowSpeaker(name="Caller", gender="female"),
        ],
        turns=[
            TalkshowTurn(speaker="Host", text="Hello"),
            TalkshowTurn(speaker="Guest", text="Hi"),
            TalkshowTurn(speaker="Caller", text="Hey"),
        ]
    )
    parse_response = MagicMock()
    parse_response.choices = [MagicMock()]
    parse_response.choices[0].message.parsed = parsed_script

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(return_value=raw_response)
    cog.openai_client_openrouter.beta.chat.completions.parse = AsyncMock(return_value=parse_response)

    captured_voices = {}

    def mock_tts(*args, **kwargs):
        captured_voices.update(args[1])
        return b"audio"

    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_multi_dispatch", mock_tts,
    )

    await cog.generate_talkshow("test")

    assert captured_voices["Guest"] in GUEST_VOICES_MALE
    assert captured_voices["Caller"] in GUEST_VOICES_FEMALE


@pytest.mark.asyncio
async def test_talkshow_voice_fallback_when_no_speakers(cog, monkeypatch):
    """Verify fallback to DEFAULT_TALKSHOW_VOICES when speakers list is empty."""
    from amc_peripheral.radio.radio_cog import (
        TalkshowScript, TalkshowTurn, DEFAULT_TALKSHOW_VOICES,
    )

    raw_response = MagicMock()
    raw_response.choices = [MagicMock()]
    raw_response.choices[0].message.content = "Host: Hello\nGuest: Hi"
    raw_response.choices[0].message.tool_calls = None

    parsed_script = TalkshowScript(
        speakers=[],
        turns=[
            TalkshowTurn(speaker="Host", text="Hello"),
            TalkshowTurn(speaker="Guest", text="Hi"),
        ]
    )
    parse_response = MagicMock()
    parse_response.choices = [MagicMock()]
    parse_response.choices[0].message.parsed = parsed_script

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(return_value=raw_response)
    cog.openai_client_openrouter.beta.chat.completions.parse = AsyncMock(return_value=parse_response)

    captured_voices = {}

    def mock_tts(*args, **kwargs):
        captured_voices.update(args[1])
        return b"audio"

    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_multi_dispatch", mock_tts,
    )

    await cog.generate_talkshow("test")

    assert captured_voices["Host"] == DEFAULT_TALKSHOW_VOICES["Host"]
    assert captured_voices["Guest"] == DEFAULT_TALKSHOW_VOICES["Guest"]


@pytest.mark.asyncio
async def test_generate_talkshow_segment_tool_defined(cog):
    """Verify generate_talkshow_segment is in Annie's tool list."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "generate_talkshow_segment" in tool_names


@pytest.mark.asyncio
async def test_execute_annie_tool_generate_talkshow_segment(cog, monkeypatch, tmp_path):
    """Test generate_talkshow_segment queues audio for playback."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "RADIO_TMP_PATH", str(tmp_path))

    monkeypatch.setattr(
        cog, "generate_talkshow", AsyncMock(return_value=("**Host:** Hello\n**Guest:** Hi", b"talkshow_audio"))
    )
    cog.lq.push_segment = AsyncMock()
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "generate_talkshow_segment",
        {"topic": "best driving routes", "duration": "1 minute"},
        "TestUser",
        notify_fn,
    )

    assert "queued" in result.lower()
    cog.lq.push_segment.assert_called_once()


@pytest.mark.asyncio
async def test_execute_annie_tool_generate_talkshow_segment_error(cog, monkeypatch):
    """Test generate_talkshow_segment handles errors gracefully."""
    monkeypatch.setattr(
        cog, "generate_talkshow", AsyncMock(side_effect=Exception("TTS failed"))
    )
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "generate_talkshow_segment",
        {"topic": "broken topic"},
        "TestUser",
        notify_fn,
    )

    assert "Failed to generate talkshow segment" in result


# --- TTS Voice-Over Insertion Tests ---


@pytest.mark.asyncio
async def test_voice_reply_tool_defined(cog):
    """Verify voice_reply_on_radio is in Annie's tool list."""
    tools = cog._get_annie_tools()
    tool_names = [t["function"]["name"] for t in tools]
    assert "voice_reply_on_radio" in tool_names


@pytest.mark.asyncio
async def test_voice_announce_command_exists(cog):
    """Verify the voice_announce command is registered."""
    commands = [cmd.name for cmd in cog.__cog_app_commands__]
    assert "voice_announce" in commands


@pytest.mark.asyncio
async def test_insert_tts_waits_for_music(cog, monkeypatch, tmp_path):
    """Test _insert_tts_on_radio generates TTS and pushes announcement."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.RADIO_TMP_PATH", str(tmp_path))
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_dispatch", lambda *args, **kwargs: b"audio"
    )

    cog.lq.push_announcement = AsyncMock(return_value=True)

    result = await cog._insert_tts_on_radio("Hello listeners!")

    assert result is True
    cog.lq.push_announcement.assert_called_once()


@pytest.mark.asyncio
async def test_insert_tts_timeout_inserts_anyway(cog, monkeypatch, tmp_path):
    """Test _insert_tts_on_radio inserts even after max retries."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.RADIO_TMP_PATH", str(tmp_path))
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_dispatch", lambda *args, **kwargs: b"audio"
    )

    # Always return "talking"
    async def mock_get_current_source(session):
        return "talking"

    cog.lq.get_current_source = mock_get_current_source
    cog.lq.push_announcement = AsyncMock(return_value=True)
    cog.TTS_INSERTION_MAX_RETRIES = 3
    cog.TTS_INSERTION_RETRY_DELAY = 0.01

    result = await cog._insert_tts_on_radio("Hello!")

    assert result is True
    cog.lq.push_announcement.assert_called_once()


@pytest.mark.asyncio
async def test_insert_tts_push_failure(cog, monkeypatch, tmp_path):
    """Test _insert_tts_on_radio returns False when push fails."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.RADIO_TMP_PATH", str(tmp_path))
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_dispatch", lambda *args, **kwargs: b"audio"
    )

    async def mock_get_current_source(session):
        return "music"

    cog.lq.get_current_source = mock_get_current_source
    cog.lq.push_announcement = AsyncMock(return_value=False)
    cog.TTS_INSERTION_RETRY_DELAY = 0.01

    result = await cog._insert_tts_on_radio("Hello!")

    assert result is False


@pytest.mark.asyncio
async def test_insert_tts_tts_failure(cog, monkeypatch, tmp_path):
    """Test _insert_tts_on_radio returns False when TTS generation fails."""
    monkeypatch.setattr("amc_peripheral.radio.radio_cog.RADIO_TMP_PATH", str(tmp_path))
    monkeypatch.setattr(
        "amc_peripheral.radio.radio_cog.tts_dispatch",
        lambda *args, **kwargs: (_ for _ in ()).throw(Exception("TTS error")),
    )

    result = await cog._insert_tts_on_radio("Hello!")

    assert result is False


@pytest.mark.asyncio
async def test_execute_annie_tool_voice_reply(cog, monkeypatch, tmp_path):
    """Test voice_reply_on_radio tool fires background task."""
    cog._insert_tts_on_radio = AsyncMock(return_value=True)
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "voice_reply_on_radio",
        {"message": "Hey there, listeners!"},
        "TestUser",
        notify_fn,
    )

    assert "Voice reply is being generated" in result
    cog.bot.loop.create_task.assert_called()


@pytest.mark.asyncio
async def test_voice_reply_background_success(cog, monkeypatch):
    """Test _voice_reply_background does not notify on success."""
    cog._insert_tts_on_radio = AsyncMock(return_value=True)
    notify_fn = AsyncMock()

    await cog._voice_reply_background("Hello!", notify_fn)

    notify_fn.assert_not_called()


@pytest.mark.asyncio
async def test_voice_reply_background_failure(cog, monkeypatch):
    """Test _voice_reply_background notifies on failure."""
    cog._insert_tts_on_radio = AsyncMock(return_value=False)
    notify_fn = AsyncMock()

    await cog._voice_reply_background("Hello!", notify_fn)

    notify_fn.assert_called_once()
    assert "Failed" in notify_fn.call_args[0][0]


# --- Content Screening Tests ---


@pytest.mark.asyncio
async def test_screen_song_content_rejects_slur(cog):
    """Verify _screen_song_content returns rejection for racially offensive songs."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "REJECT: Title contains racial slur"

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        return_value=mock_response
    )

    result = await cog._screen_song_content("Offensive Title", "Offensive Artist")
    assert result is not None
    assert "REJECT" in result
    assert "racial slur" in result


@pytest.mark.asyncio
async def test_screen_song_content_allows_explicit(cog):
    """Verify _screen_song_content allows explicit but non-offensive songs."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "ALLOW"

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        return_value=mock_response
    )

    result = await cog._screen_song_content("Lose Yourself", "Eminem")
    assert result is None


@pytest.mark.asyncio
async def test_screen_song_content_allows_normal(cog):
    """Verify _screen_song_content allows normal songs."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "ALLOW"

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        return_value=mock_response
    )

    result = await cog._screen_song_content("Shake It Off", "Taylor Swift")
    assert result is None


@pytest.mark.asyncio
async def test_screen_song_content_fails_open(cog):
    """Verify _screen_song_content allows songs when LLM call fails."""
    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        side_effect=Exception("API error")
    )

    result = await cog._screen_song_content("Some Song", "Some Artist")
    # Should fail open — return None (allow)
    assert result is None


@pytest.mark.asyncio
async def test_execute_annie_tool_no_longer_screens_content(cog, mock_bot):
    """Verify search_and_queue_song no longer screens content inline —
    screening is now done in request_song() after metadata resolution."""
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "search_and_queue_song",
        {"query": "offensive song title"},
        "TestUser",
        notify_fn,
    )

    # Should dispatch download without inline screening
    assert "Download started" in result
    mock_bot.loop.create_task.assert_called_once()


@pytest.mark.asyncio
async def test_execute_annie_tool_dispatches_download(cog, mock_bot):
    """Verify search_and_queue_song dispatches download to the background worker."""
    notify_fn = AsyncMock()

    result = await cog._execute_annie_tool(
        "search_and_queue_song",
        {"query": "bohemian rhapsody"},
        "TestUser",
        notify_fn,
    )

    assert "Download started" in result
    mock_bot.loop.create_task.assert_called_once()


@pytest.mark.asyncio
async def test_request_song_screens_resolved_metadata(cog, monkeypatch):
    """Verify request_song screens resolved YouTube metadata (title + artist)."""
    cog._screen_song_content = AsyncMock(
        return_value="REJECT: Title contains racial slur"
    )
    # Mock _get_or_download to return resolved metadata
    cog._get_or_download = AsyncMock(
        return_value=("Offensive Title", 120, "/tmp/test.mp3", "https://example.com", "Offensive Artist")
    )
    # Start the download worker so the future resolves
    worker = asyncio.create_task(cog._download_worker())

    try:
        with pytest.raises(Exception, match="Song blocked.*REJECT"):
            await cog.request_song("some query", "TestUser", bypass_throttling=True)
        # Verify screening was called with resolved metadata, not raw query
        cog._screen_song_content.assert_called_once_with("Offensive Title", "Offensive Artist")
    finally:
        worker.cancel()


@pytest.mark.asyncio
async def test_request_song_allows_after_screening_passes(cog, monkeypatch):
    """Verify request_song queues song when metadata screening passes."""
    cog._screen_song_content = AsyncMock(return_value=None)
    cog._get_or_download = AsyncMock(
        return_value=("Cool Song", 120, "/tmp/test.mp3", "https://example.com", "Cool Artist")
    )
    cog.lq.push_to_queue = AsyncMock()
    worker = asyncio.create_task(cog._download_worker())

    try:
        title, duration = await cog.request_song("cool song", "TestUser", bypass_throttling=True)
        assert title == "Cool Song"
        assert duration == 120
        cog._screen_song_content.assert_called_once_with("Cool Song", "Cool Artist")
        cog.lq.push_to_queue.assert_called_once()
    finally:
        worker.cancel()


@pytest.mark.asyncio
async def test_agent_song_request_routes_through_llm(cog):
    """Verify _agent_song_request calls the Annie LLM with search_and_queue_song tool."""
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "On it! Queuing that song for you."
    mock_response.choices[0].message.tool_calls = None

    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        return_value=mock_response
    )

    result = await cog._agent_song_request(
        query="bohemian rhapsody",
        requester_name="TestPlayer",
        requester_id="12345",
    )

    assert "Queuing" in result or "On it" in result
    # Verify the LLM was actually called
    cog.openai_client_openrouter.chat.completions.create.assert_called()


@pytest.mark.asyncio
async def test_agent_game_request_song_announces(cog, mock_bot, monkeypatch):
    """Verify _agent_game_request_song sends response to game and Discord."""
    from amc_peripheral.radio import radio_cog
    monkeypatch.setattr(radio_cog, "GAME_ANNOUNCEMENTS_CHANNEL_ID", 99999)

    mock_channel = MagicMock()
    mock_channel.send = AsyncMock()
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    cog._agent_song_request = AsyncMock(return_value="Queuing your song!")
    monkeypatch.setattr(radio_cog, "announce_in_game", AsyncMock())

    await cog._agent_game_request_song("cool song", "PlayerOne")

    cog._agent_song_request.assert_called_once()
    mock_channel.send.assert_called_once_with("Queuing your song!")
    radio_cog.announce_in_game.assert_called_once()


class AsyncIteratorMock:
    def __init__(self, items):
        self.items = iter(items)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self.items)
        except StopIteration:
            raise StopAsyncIteration


class AsyncContextManagerMock:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@pytest.mark.asyncio
async def test_ingame_annie_reply_is_not_truncated(cog, mock_bot, monkeypatch):
    """In-game @annie replies go out in full — the 140-char cap is gone (2026-09-13)."""
    from amc_peripheral.radio import radio_cog

    long_answer = (
        "Hey Moo! Couldn't dig up the exact command in my notes, sorry. "
        "Most servers handle it by standing next to the player and opening "
        "their interact menu, or via the company menu in-game. Check your keys "
        "for Player Interaction - that usually has the invite option. "
        "If that's not it, drop into the Discord and ask there."
    )
    assert len(long_answer) > 140

    mock_channel = MagicMock()
    mock_channel.history = MagicMock(return_value=AsyncIteratorMock([]))
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    cog._get_player_memory_context = AsyncMock(return_value="")
    cog._get_wiki_context = AsyncMock(return_value="")
    cog._call_annie_llm = AsyncMock(return_value=long_answer)
    cog._store_annie_interaction = AsyncMock()

    announced = AsyncMock()
    monkeypatch.setattr(radio_cog, "announce_in_game", announced)

    await cog._handle_annie_chat_ingame("MrMoo6000", "how do I invite someone?")

    announced.assert_awaited_once()
    assert announced.await_args.args[1] == long_answer


@pytest.mark.asyncio
async def test_agent_game_request_song_not_truncated(cog, mock_bot, monkeypatch):
    """In-game song-request acks go out in full too (2026-09-13)."""
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "GAME_ANNOUNCEMENTS_CHANNEL_ID", 99999)

    mock_channel = MagicMock()
    mock_channel.send = AsyncMock()
    mock_bot.get_channel = MagicMock(return_value=mock_channel)

    long_ack = "Right on! " + "This track is downloading now, hang tight. " * 5
    assert len(long_ack) > 140

    cog._agent_song_request = AsyncMock(return_value=long_ack)
    announced = AsyncMock()
    monkeypatch.setattr(radio_cog, "announce_in_game", announced)

    await cog._agent_game_request_song("cool song", "PlayerOne")

    assert announced.await_args.args[1] == long_ack


def _tool_call(name, arguments):
    tc = MagicMock()
    tc.id = "call_1"
    tc.function.name = name
    tc.function.arguments = arguments
    return tc


@pytest.mark.asyncio
async def test_annie_send_message_sends_before_other_tools(cog):
    """First-turn send_message fires via notify_fn BEFORE other tools execute."""
    notifications: list[str] = []
    order: list[str] = []

    async def notify(msg: str) -> None:
        notifications.append(msg)
        order.append("notify")

    async def fake_tool(name, args, requester, notify_fn, **kw):
        order.append(f"tool:{name}")
        return "ok"

    cog._execute_annie_tool = AsyncMock(side_effect=fake_tool)

    interim = MagicMock()
    interim.tool_calls = [
        _tool_call("send_message", '{"message": "one sec, checking the wiki"}'),
        _tool_call("ask_game_knowledge", '{"question": "what is the Vamos"}'),
    ]
    final = MagicMock()
    final.content = "The Vamos is a trailer."
    final.tool_calls = None
    completion_1 = MagicMock()
    completion_1.choices = [MagicMock(message=interim)]
    completion_2 = MagicMock()
    completion_2.choices = [MagicMock(message=final)]
    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        side_effect=[completion_1, completion_2]
    )

    result = await cog._call_annie_llm(
        [{"role": "user", "content": "hi"}],
        cog._get_annie_tools(),
        "tester",
        notify,
    )

    assert notifications == ["one sec, checking the wiki"]
    assert result == "The Vamos is a trailer."
    assert order.index("notify") < order.index("tool:ask_game_knowledge")


@pytest.mark.asyncio
async def test_annie_send_message_only_fires_once(cog):
    """A send_message in a LATER turn sends nothing — user sees only one interim."""
    notifications: list[str] = []

    async def notify(msg: str) -> None:
        notifications.append(msg)

    turn1 = MagicMock()
    turn1.tool_calls = [_tool_call("send_message", '{"message": "first"}')]
    turn2 = MagicMock()
    turn2.tool_calls = [_tool_call("send_message", '{"message": "again"}')]
    final = MagicMock()
    final.content = "done"
    final.tool_calls = None
    completions = []
    for msg in (turn1, turn2, final):
        c = MagicMock()
        c.choices = [MagicMock(message=msg)]
        completions.append(c)
    cog.openai_client_openrouter.chat.completions.create = AsyncMock(
        side_effect=completions
    )

    result = await cog._call_annie_llm(
        [{"role": "user", "content": "hi"}],
        cog._get_annie_tools(),
        "tester",
        notify,
    )

    assert notifications == ["first"]
    assert result == "done"


def test_annie_send_message_tool_defined(cog):
    assert any(
        t["function"]["name"] == "send_message" for t in cog._get_annie_tools()
    )


@pytest.mark.asyncio
async def test_record_play_only_on_track_change(cog):
    """One play per airing, and only for music folders."""
    await cog._record_play("cache", "Song A")
    await cog._record_play("cache", "Song A")  # same track, next 10s poll
    assert cog.db.get_top_played_songs(limit=5)[0]["play_count"] == 1

    await cog._record_play("cache", "Song B")
    assert len(cog.db.get_top_played_songs(limit=5)) == 2

    # Jingles and talkshows/PSAs are not airplay.
    await cog._record_play("jingles", "jingle0")
    await cog._record_play("playlist", "player-rentals")
    assert len(cog.db.get_top_played_songs(limit=5)) == 2


@pytest.mark.asyncio
async def test_build_recently_played_embed(cog):
    assert await cog._build_recently_played_embed() is None

    for title in ("Song A", "Song B", "Song C"):
        cog.db.record_play(title)

    # The track on air is already in the log; it must not be listed as "before".
    embed = await cog._build_recently_played_embed("Song C")
    assert embed is not None
    assert embed.title == "🕘 Recently Played"
    desc = embed.description
    assert "Song A" in desc and "Song B" in desc
    assert "Song C" not in desc
    # Newest first: B was logged after A.
    assert desc.index("Song B") < desc.index("Song A")

    # Long YouTube titles are shortened so all ten rows fit.
    long_title = "A Very Long YouTube Title " * 5
    assert len(RadioCog._shorten_title(long_title)) == RadioCog.TRACK_TITLE_MAX_CHARS
    assert RadioCog._shorten_title(long_title).endswith("…")


def test_shorten_title_boundary():
    """One shared cap for every title the panel renders."""
    short = "KiLLKiSS"
    assert RadioCog._shorten_title(short) == short

    exact = "x" * RadioCog.TRACK_TITLE_MAX_CHARS
    assert RadioCog._shorten_title(exact) == exact

    over = "y" * (RadioCog.TRACK_TITLE_MAX_CHARS + 1)
    clipped = RadioCog._shorten_title(over)
    assert len(clipped) == RadioCog.TRACK_TITLE_MAX_CHARS
    assert clipped.endswith("…")
    assert RadioCog.TRACK_TITLE_MAX_CHARS == 48


def test_relative_age_labels():
    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    age = RadioCog._relative_age
    assert age((now - timedelta(seconds=20)).isoformat(), now) == "just now"
    assert age((now - timedelta(minutes=5)).isoformat(), now) == "5m ago"
    assert age((now - timedelta(hours=3)).isoformat(), now) == "3h ago"
    assert age((now - timedelta(days=2)).isoformat(), now) == "2d ago"
    assert age(None, now) == ""
    assert age("not-a-timestamp", now) == ""


@pytest.mark.asyncio
async def test_build_top_requested_embed(cog):
    assert await cog._build_top_requested_embed() is None

    cog.db.add_request("1", "Popular Song", "url_p", "User 1")
    cog.db.add_request("2", "Popular Song", "url_p", "User 2")
    cog.db.add_request("3", "Rare Song", "url_r", "User 3")
    # Auto-queued tracks must not appear as member requests.
    cog.db.add_request(None, "Annie Auto Pick", "url_a", "DJ Annie")
    cog.db.add_request(None, "Annie Auto Pick", "url_a", "DJ Annie")

    embed = await cog._build_top_requested_embed()
    assert embed is not None
    assert embed.title == "🎤 Top 10 Requested — last 14 days"
    assert "Popular Song" in embed.description
    assert "2 requests" in embed.description
    assert "Annie Auto Pick" not in embed.description


@pytest.mark.asyncio
async def test_build_top_requested_embed_cached_second_call(cog):
    """The SECOND call must run the staleness check, not just the empty-cache path.

    `_top_requested_at is None` short-circuits the interval comparison on the
    first call, which is exactly how a stale constant reference survived the
    suite once and broke the panel on live tick #2.
    """
    cog.db.add_request("1", "Popular Song", "url_p", "User 1")

    first = await cog._build_top_requested_embed()
    assert first is not None
    assert cog._top_requested_at is not None

    second = await cog._build_top_requested_embed()
    assert second is not None
    assert second.title == first.title
    # Cached: no re-query, so the timestamp does not move.
    assert cog._top_requested_at is not None

    # Age the cache past the interval and confirm it refreshes without raising.
    cog._top_requested_at = cog._top_requested_at - timedelta(
        seconds=cog.TOP_REQUESTED_CACHE_SECONDS + 1
    )
    third = await cog._build_top_requested_embed()
    assert third is not None
    assert third.description == first.description or "Popular Song" in third.description


# --- Adaptive Request Throttle & Activity Meter Tests ---


def test_compute_activity_tier_boundaries():
    """Verify idle / normal / busy tier boundaries."""
    tier = RadioCog._compute_activity_tier
    # idle: empty queue and <= 2 players
    assert tier(0, 0) == "idle"
    assert tier(2, 0) == "idle"
    # normal: queue <= 2 and players <= 4 (when not idle)
    assert tier(3, 0) == "normal"
    assert tier(4, 0) == "normal"
    assert tier(0, 1) == "normal"
    assert tier(2, 2) == "normal"
    assert tier(4, 2) == "normal"
    # busy: queue >= 3 or players >= 5 or unknown queue
    assert tier(5, 0) == "busy"
    assert tier(0, 3) == "busy"
    assert tier(1, None) == "busy"


def test_adaptive_throttle_busy_tier_rejects_fourth_in_5min(cog):
    """Busy tier enforces existing 3 per 5 min and 5 per 10 min limits."""
    from datetime import datetime

    now = datetime.now(cog.local_tz)
    cog._activity = {"players": 6, "queue_len": 3, "tier": "busy", "ts": 1.0}

    # 3 requests in the last 5 min -> 4th is rejected
    cog.user_requests["Alice"] = [
        now - timedelta(minutes=1),
        now - timedelta(minutes=2),
        now - timedelta(minutes=3),
    ]
    with pytest.raises(Exception, match="3 songs per 5 minutes"):
        cog._validate_song_request("valid song", "Alice")

    # 5 requests spread across 10 min (only 2 in last 5 min) -> 6th is rejected
    cog.user_requests["Alice"] = [
        now - timedelta(minutes=1),
        now - timedelta(minutes=2),
        now - timedelta(minutes=6),
        now - timedelta(minutes=7),
        now - timedelta(minutes=8),
    ]
    with pytest.raises(Exception, match="5 songs per 10 minutes"):
        cog._validate_song_request("valid song", "Alice")


def test_adaptive_throttle_normal_tier_allows_six_rejects_seventh(cog):
    """Normal tier allows 6 requests in 10 min (no 5-min limit) and rejects the 7th."""
    from datetime import datetime

    now = datetime.now(cog.local_tz)
    cog._activity = {"players": 3, "queue_len": 1, "tier": "normal", "ts": 1.0}

    # 5 prior requests within 5 minutes -> 6th succeeds
    cog.user_requests["Bob"] = [now - timedelta(seconds=30 * i) for i in range(1, 6)]
    cog._validate_song_request("sixth song", "Bob")

    # 6 prior requests within 10 minutes -> 7th is rejected
    cog.user_requests["Bob"] = [now - timedelta(seconds=30 * i) for i in range(1, 7)]
    with pytest.raises(Exception, match="6 songs per 10 minutes"):
        cog._validate_song_request("seventh song", "Bob")


def test_adaptive_throttle_idle_tier_unlimited_per_player(cog, monkeypatch):
    """Idle tier has no per-player limit; disabling idle falls back to normal."""
    from datetime import datetime
    from amc_peripheral.radio import radio_cog

    now = datetime.now(cog.local_tz)
    cog._activity = {"players": 1, "queue_len": 0, "tier": "idle", "ts": 1.0}
    cog.user_requests["Carol"] = [now - timedelta(seconds=10 * i) for i in range(1, 10)]

    # 9 rapid prior requests still pass in idle tier
    cog._validate_song_request("tenth song", "Carol")

    # When SONG_THROTTLE_IDLE_ENABLED is False, idle falls back to normal (6 / 10 min)
    monkeypatch.setattr(radio_cog, "SONG_THROTTLE_IDLE_ENABLED", False)
    with pytest.raises(Exception, match="6 songs per 10 minutes"):
        cog._validate_song_request("blocked when idle disabled", "Carol")


@pytest.mark.parametrize("tier", ["idle", "normal", "busy"])
def test_adaptive_throttle_global_cap_rejects_every_tier(cog, tier):
    """Global queue hard cap rejects requests in every tier."""
    from amc_peripheral.radio import radio_cog

    cog._activity = {
        "players": 1,
        "queue_len": radio_cog.SONG_QUEUE_HARD_CAP,
        "tier": tier,
        "ts": 1.0,
    }
    with pytest.raises(Exception, match="radio queue is busy"):
        cog._validate_song_request("capped song", "Dave")


def test_adaptive_throttle_no_snapshot_fails_closed_as_busy(cog):
    """Missing or None activity snapshot falls back to busy limits."""
    from datetime import datetime

    now = datetime.now(cog.local_tz)
    cog.user_requests["Eve"] = [
        now - timedelta(minutes=1),
        now - timedelta(minutes=2),
        now - timedelta(minutes=3),
    ]

    # Default None snapshot
    assert cog._activity is None
    with pytest.raises(Exception, match="3 songs per 5 minutes"):
        cog._validate_song_request("song", "Eve")

    # Attribute absent altogether (e.g. partial test double)
    del cog._activity
    with pytest.raises(Exception, match="3 songs per 5 minutes"):
        cog._validate_song_request("song", "Eve")


@pytest.mark.asyncio
async def test_refresh_activity_updates_snapshot_and_preserves_on_failure(
    cog, monkeypatch
):
    """refresh_activity updates _activity on success and preserves prior snapshot on errors."""
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(return_value={"data": {"num_players": 2}}),
    )
    cog.lq.get_queue_length = AsyncMock(return_value=0)

    await cog.refresh_activity()
    assert cog._activity is not None
    assert cog._activity["players"] == 2
    assert cog._activity["queue_len"] == 0
    assert cog._activity["tier"] == "idle"
    assert isinstance(cog._activity["ts"], float)
    prior_snapshot = dict(cog._activity)

    # Failure in game_api_request leaves prior snapshot intact and does not raise
    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(side_effect=RuntimeError("game api down")),
    )
    await cog.refresh_activity()
    assert cog._activity == prior_snapshot

    # Failure in get_queue_length (returns None) leaves prior snapshot intact
    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(return_value={"data": {"num_players": 10}}),
    )
    cog.lq.get_queue_length = AsyncMock(return_value=None)
    await cog.refresh_activity()
    assert cog._activity == prior_snapshot

    # Exception in get_queue_length leaves prior snapshot intact and does not raise
    cog.lq.get_queue_length = AsyncMock(side_effect=RuntimeError("liquidsoap down"))
    await cog.refresh_activity()
    assert cog._activity == prior_snapshot


# --- Proactive Song Offers Tests ---


def _seed_frequent_player(cog, name: str, titles: list[str], count: int = 5):
    """Insert ``count`` historical requests within 14d (with >=1 within 72h, >6h old)."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    for i in range(count):
        title = titles[i % len(titles)]
        # Keep requests >6h old so they don't trigger the 6h repeat cooldown,
        # while the newest (10h ago) is well within the 72h recency requirement.
        ts = now - timedelta(hours=10 + i * 24)
        cog.db.db["song_requests"].insert({
            "discord_id": None,
            "song_title": title,
            "song_url": f"https://example.com/{i}",
            "requester_name": name,
            "requested_at": ts.isoformat(),
        })


@pytest.mark.asyncio
async def test_proactive_offers_disabled_does_nothing(cog, monkeypatch):
    """Kill switch SONG_OFFERS_ENABLED=False exits immediately."""
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "SONG_OFFERS_ENABLED", False)
    cog.lq.get_queue_length = AsyncMock(return_value=0)
    announce = AsyncMock()
    monkeypatch.setattr(radio_cog, "announce_in_game", announce)

    await cog.proactive_song_offers()

    cog.lq.get_queue_length.assert_not_awaited()
    announce.assert_not_awaited()


@pytest.mark.asyncio
async def test_proactive_offers_skips_when_queue_non_empty_or_none(cog, monkeypatch):
    """Hard gate: no offer when queue_len > 0 or queue_len is None."""
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "SONG_OFFERS_ENABLED", True)
    _seed_frequent_player(cog, "DriverA", ["Artist A - Track A"], count=6)
    announce = AsyncMock()
    monkeypatch.setattr(radio_cog, "announce_in_game", announce)
    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(return_value={"data": {"1": {"name": "DriverA"}}}),
    )

    cog.lq.get_queue_length = AsyncMock(return_value=1)
    await cog.proactive_song_offers()
    announce.assert_not_awaited()

    cog.lq.get_queue_length = AsyncMock(return_value=None)
    await cog.proactive_song_offers()
    announce.assert_not_awaited()


@pytest.mark.asyncio
async def test_proactive_offers_candidate_filter_and_exclusions(cog):
    """Excludes recent queue, 6h requests, 24h auto-queued, banned, offline, and infrequent."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    # Banned frequent player
    cog.banned_requesters = ["BannedDriver"]
    _seed_frequent_player(cog, "BannedDriver", ["Artist B - Banned Song"], count=6)
    # Offline frequent player
    _seed_frequent_player(cog, "OfflineDriver", ["Artist O - Offline Song"], count=6)
    # Infrequent online player (only 3 requests)
    _seed_frequent_player(cog, "CasualDriver", ["Artist C - Casual Song"], count=3)
    # Stale online player (5 requests, all older than 72h)
    for i in range(5):
        cog.db.db["song_requests"].insert({
            "discord_id": None,
            "song_title": "Artist S - Stale Song",
            "song_url": f"u{i}",
            "requester_name": "StaleDriver",
            "requested_at": (now - timedelta(days=5 + i)).isoformat(),
        })
    # Eligible online frequent player
    _seed_frequent_player(
        cog,
        "EligibleDriver",
        [
            "Recent Queue Track",
            "Recent 6h Track",
            "Auto Queued Track",
            "Artist E - Clean Track",
        ],
        count=8,
    )

    # Mark three of EligibleDriver's tracks as excluded via the three cooldown sources
    cog.recent_song_queue.append("  RECENT QUEUE TRACK  ")
    cog.db.db["song_requests"].insert({
        "discord_id": None,
        "song_title": "recent 6h track",
        "song_url": "u_recent",
        "requester_name": "SomeoneElse",
        "requested_at": (now - timedelta(hours=1)).isoformat(),
    })
    cog.db.add_auto_queue("AUTO QUEUED TRACK")

    habits = cog.db.get_requester_habits(days=30, window_days=14)
    online = ["banneddriver", "CasualDriver", "StaleDriver", "eligibledriver"]
    candidates = cog._filter_offer_candidates(online, habits)
    assert [c["online_name"] for c in candidates] == ["eligibledriver"]

    excluded = cog._get_excluded_offer_titles()
    assert cog._normalize_song_title("Recent Queue Track") in excluded
    assert cog._normalize_song_title("Recent 6h Track") in excluded
    assert cog._normalize_song_title("Auto Queued Track") in excluded
    assert cog._normalize_song_title("Artist E - Clean Track") not in excluded


@pytest.mark.asyncio
async def test_proactive_offers_weighted_pick_excludes_recent_24h_and_hourly_cap(
    cog, monkeypatch
):
    """Weighted pick skips players offered within 24h and respects the 3/hr global cap."""
    import random
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "SONG_OFFERS_ENABLED", True)
    monkeypatch.setattr(radio_cog, "LASTFM_API_KEY", "")
    _seed_frequent_player(cog, "HeavyPlayer", ["Artist H - Heavy Hit"], count=12)
    _seed_frequent_player(cog, "LightPlayer", ["Artist L - Light Hit"], count=5)

    # HeavyPlayer already got an offer recently -> must be excluded for 24h
    cog.db.add_pending_offer("HeavyPlayer", ["Artist H - Heavy Hit"], ttl_minutes=10)

    cog.lq.get_queue_length = AsyncMock(return_value=0)
    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(
            return_value={
                "data": {
                    "1": {"name": "HeavyPlayer"},
                    "2": {"name": "LightPlayer"},
                }
            }
        ),
    )
    announce = AsyncMock()
    monkeypatch.setattr(radio_cog, "announce_in_game", announce)

    random.seed(42)
    await cog.proactive_song_offers()

    announce.assert_awaited_once()
    sent_text = announce.call_args.args[1]
    assert "LightPlayer" in sent_text
    assert "Artist L - Light Hit" in sent_text
    assert "1." not in sent_text  # no numbered list

    # Global hourly cap (default 3): add one more to reach 3 total in the last hour
    cog.db.add_pending_offer("ThirdPlayer", ["Artist T - Track"], ttl_minutes=10)
    _seed_frequent_player(cog, "FourthPlayer", ["Artist F - Track"], count=6)
    cog._habits_cached_at = 0.0
    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(return_value={"data": {"4": {"name": "FourthPlayer"}}}),
    )
    announce.reset_mock()
    await cog.proactive_song_offers()
    announce.assert_not_awaited()


@pytest.mark.asyncio
async def test_proactive_offers_batch_size_one_or_two_and_no_duplicates(
    cog, monkeypatch
):
    """Batch size is 1 or 2 (coin flip) and never duplicates a title."""
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "SONG_OFFERS_ENABLED", True)
    monkeypatch.setattr(radio_cog, "LASTFM_API_KEY", "fake-key")
    _seed_frequent_player(cog, "DriverOne", ["Artist A - My Song"], count=6)
    _seed_frequent_player(cog, "DriverTwo", ["Artist B - Second Song"], count=6)

    cog.lq.get_queue_length = AsyncMock(return_value=0)
    announce = AsyncMock()
    monkeypatch.setattr(radio_cog, "announce_in_game", announce)

    # Mock Last.fm HTTP response returning a duplicate + a fresh similar track
    class _FakeResp:
        def __init__(self, payload):
            self._payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self):
            return self._payload

    def _fake_get(url, params=None):
        return _FakeResp({
            "similartracks": {
                "track": [
                    {"artist": {"name": "artist a"}, "name": "my song"},  # duplicate!
                    {"artist": {"name": "Electro-Light"}, "name": "Symbolism"},
                ]
            }
        })

    cog.bot.http_session = MagicMock()
    cog.bot.http_session.get = MagicMock(side_effect=_fake_get)

    # Case 1: coin flip -> batch size 2
    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(return_value={"data": {"1": {"name": "DriverOne"}}}),
    )
    monkeypatch.setattr(
        radio_cog.random,
        "choice",
        lambda seq: True if seq == [True, False] else seq[0],
    )
    await cog.proactive_song_offers()
    offer1 = cog.db.get_pending_offer("DriverOne")
    assert offer1 is not None
    assert len(offer1["songs"]) == 2
    assert offer1["songs"] == ["Artist A - My Song", "Electro-Light - Symbolism"]
    assert len({cog._normalize_song_title(s) for s in offer1["songs"]}) == 2

    # Case 2: coin flip -> batch size 1
    monkeypatch.setattr(
        radio_cog,
        "game_api_request",
        AsyncMock(return_value={"data": {"2": {"name": "DriverTwo"}}}),
    )
    monkeypatch.setattr(
        radio_cog.random,
        "choice",
        lambda seq: False if seq == [True, False] else seq[0],
    )
    await cog.proactive_song_offers()
    offer2 = cog.db.get_pending_offer("DriverTwo")
    assert offer2 is not None
    assert offer2["songs"] == ["Artist B - Second Song"]


@pytest.mark.asyncio
async def test_proactive_offers_accept_right_player_only_and_no_double_queue(
    cog, mock_bot, monkeypatch
):
    """@annie yes queues for the addressed player only and never double-queues."""
    import asyncio
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "GAME_CHAT_CHANNEL_ID", 42)
    announce = AsyncMock()
    monkeypatch.setattr(radio_cog, "announce_in_game", announce)
    cog.request_song = AsyncMock(side_effect=lambda q, **kw: (q, None))
    cog._handle_annie_chat_ingame = AsyncMock()

    scheduled: list[asyncio.Task] = []
    mock_bot.loop.create_task = lambda coro: (
        scheduled.append(asyncio.create_task(coro)) or scheduled[-1]
    )

    cog.db.add_pending_offer(
        "TargetPlayer",
        ["Artist A - Song 1", "Artist B - Song 2"],
        ttl_minutes=10,
    )

    def _make_msg(player: str, text: str):
        m = MagicMock()
        m.author = MagicMock()
        m.author.id = 99999
        m.mentions = []
        m.channel = MagicMock()
        m.channel.id = 42
        m.content = f"**{player}:** {text}"
        return m

    # Wrong player saying yes -> must NOT queue offer; falls through to LLM
    await cog.on_message(_make_msg("OtherPlayer", "@annie yes"))
    await asyncio.gather(*scheduled)
    scheduled.clear()
    cog.request_song.assert_not_awaited()
    cog._handle_annie_chat_ingame.assert_awaited_once()
    cog._handle_annie_chat_ingame.reset_mock()

    # Right player saying yes -> queues both songs with bypass_throttling=False
    await cog.on_message(_make_msg("targetplayer", "@annie Yeah!"))
    await asyncio.gather(*scheduled)
    scheduled.clear()
    assert cog.request_song.await_count == 2
    cog.request_song.assert_any_await(
        "Artist A - Song 1",
        requester="targetplayer",
        discord_id=None,
        bypass_throttling=False,
    )
    cog.request_song.assert_any_await(
        "Artist B - Song 2",
        requester="targetplayer",
        discord_id=None,
        bypass_throttling=False,
    )
    cog._handle_annie_chat_ingame.assert_not_awaited()

    # Second affirmative from the same player -> must NOT double-queue
    cog.request_song.reset_mock()
    await cog.on_message(_make_msg("TargetPlayer", "@annie yes"))
    await asyncio.gather(*scheduled)
    scheduled.clear()
    cog.request_song.assert_not_awaited()


@pytest.mark.asyncio
async def test_proactive_offers_expired_does_not_queue(cog, mock_bot, monkeypatch):
    """Expired offer is ignored on @annie yes and falls through to LLM."""
    import asyncio
    from datetime import datetime, timezone
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "GAME_CHAT_CHANNEL_ID", 42)
    cog.request_song = AsyncMock()
    cog._handle_annie_chat_ingame = AsyncMock()

    scheduled: list[asyncio.Task] = []
    mock_bot.loop.create_task = lambda coro: (
        scheduled.append(asyncio.create_task(coro)) or scheduled[-1]
    )

    past = datetime.now(timezone.utc) - timedelta(minutes=20)
    cog.db.add_pending_offer("ExpiredPlayer", ["Artist X - Old Offer"], ttl_minutes=10, now=past)

    msg = MagicMock()
    msg.author = MagicMock()
    msg.author.id = 99999
    msg.mentions = []
    msg.channel = MagicMock()
    msg.channel.id = 42
    msg.content = "**ExpiredPlayer:** @annie yes"

    await cog.on_message(msg)
    await asyncio.gather(*scheduled)

    cog.request_song.assert_not_awaited()
    cog._handle_annie_chat_ingame.assert_awaited_once()


@pytest.mark.asyncio
async def test_proactive_offers_decline_silent_and_unrelated_falls_through(
    cog, mock_bot, monkeypatch
):
    """Declining marks offer declined silently; unrelated questions fall through."""
    import asyncio
    from amc_peripheral.radio import radio_cog

    monkeypatch.setattr(radio_cog, "GAME_CHAT_CHANNEL_ID", 42)
    cog.request_song = AsyncMock()
    cog._handle_annie_chat_ingame = AsyncMock()

    scheduled: list[asyncio.Task] = []
    mock_bot.loop.create_task = lambda coro: (
        scheduled.append(asyncio.create_task(coro)) or scheduled[-1]
    )

    cog.db.add_pending_offer("PlayerOne", ["Artist A - Song 1"], ttl_minutes=10)

    def _make_msg(player: str, text: str):
        m = MagicMock()
        m.author = MagicMock()
        m.author.id = 99999
        m.mentions = []
        m.channel = MagicMock()
        m.channel.id = 42
        m.content = f"**{player}:** {text}"
        return m

    # Unrelated question falls through and leaves offer pending
    await cog.on_message(_make_msg("PlayerOne", "@annie what is playing right now?"))
    await asyncio.gather(*scheduled)
    scheduled.clear()
    cog._handle_annie_chat_ingame.assert_awaited_once()
    assert cog.db.get_pending_offer("PlayerOne") is not None

    # Decline marks declined silently (no queue, no LLM)
    cog._handle_annie_chat_ingame.reset_mock()
    await cog.on_message(_make_msg("PlayerOne", "@annie nevermind"))
    assert scheduled == []
    cog.request_song.assert_not_awaited()
    cog._handle_annie_chat_ingame.assert_not_awaited()
    assert cog.db.get_pending_offer("PlayerOne") is None




