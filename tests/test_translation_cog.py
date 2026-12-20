import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from amc_peripheral.bot.translation_cog import TranslationCog


@pytest.fixture
def mock_bot():
    bot = MagicMock()
    bot.user = MagicMock()
    bot.user.id = 12345
    bot.http_session = AsyncMock()
    bot.loop = MagicMock()
    bot.loop.create_task = MagicMock()
    bot.tree = MagicMock()
    bot.tree.add_command = MagicMock()
    return bot


@pytest.fixture
def cog(mock_bot, tmp_path):
    # Use temp db path for tests
    db_path = str(tmp_path / "test_radio.db")
    with patch("amc_peripheral.bot.translation_cog.RADIO_DB_PATH", db_path):
        return TranslationCog(mock_bot)


def test_translation_cog_init(cog):
    """Verify TranslationCog initializes with correct state."""
    assert cog.messages == []
    assert cog.eco_game_messages == []
    assert cog.openai_client_openrouter is not None


@pytest.mark.asyncio
async def test_translate_method_exists(cog):
    """Verify translate method exists and has correct signature."""
    assert hasattr(cog, 'translate')
    assert callable(cog.translate)


@pytest.mark.asyncio
async def test_translate_multi_method_exists(cog):
    """Verify translate_multi method exists and has correct signature."""
    assert hasattr(cog, 'translate_multi')
    assert callable(cog.translate_multi)


@pytest.mark.asyncio
async def test_translate_multi_with_english_method_exists(cog):
    """Verify translate_multi_with_english method exists and has correct signature."""
    assert hasattr(cog, 'translate_multi_with_english')
    assert callable(cog.translate_multi_with_english)


@pytest.mark.asyncio
async def test_translate_to_language_method_exists(cog):
    """Verify translate_to_language method exists and has correct signature."""
    assert hasattr(cog, 'translate_to_language')
    assert callable(cog.translate_to_language)


# --- _parse_completion tests ---

def test_parse_completion_returns_parsed_when_available(cog):
    """When parsed is not None, _parse_completion should return it directly."""
    from amc_peripheral.bot.ai_models import TranslationResponse
    expected = TranslationResponse(translation="hello")
    
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.parsed = expected
    
    result = cog._parse_completion(TranslationResponse, completion)
    assert result is expected


def test_parse_completion_fallback_from_content(cog):
    """When parsed is None but content has valid JSON, should parse manually."""
    from amc_peripheral.bot.ai_models import TranslationResponse
    
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.parsed = None
    completion.choices[0].message.content = '{"translation": "hello world"}'
    
    result = cog._parse_completion(TranslationResponse, completion)
    assert result is not None
    assert result.translation == "hello world"


def test_parse_completion_strips_think_tags(cog):
    """When content has <think> tags, should strip them and parse the JSON."""
    from amc_peripheral.bot.ai_models import TranslationResponse
    
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.parsed = None
    completion.choices[0].message.content = '<think>I need to translate this...</think>{"translation": "bonjour"}'
    
    result = cog._parse_completion(TranslationResponse, completion)
    assert result is not None
    assert result.translation == "bonjour"


def test_parse_completion_empty_content_returns_none(cog):
    """When parsed is None and content is empty, should return None."""
    from amc_peripheral.bot.ai_models import TranslationResponse
    
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.parsed = None
    completion.choices[0].message.content = ""
    
    result = cog._parse_completion(TranslationResponse, completion)
    assert result is None


def test_parse_completion_invalid_json_returns_none(cog):
    """When content is not valid JSON, should return None."""
    from amc_peripheral.bot.ai_models import TranslationResponse
    
    completion = MagicMock()
    completion.choices = [MagicMock()]
    completion.choices[0].message.parsed = None
    completion.choices[0].message.content = "this is not json at all"
    
    result = cog._parse_completion(TranslationResponse, completion)
    assert result is None


@pytest.mark.asyncio
async def test_ingest_dashboard_translations_posts_valid_languages(cog):
    from types import SimpleNamespace

    captured = {}

    class FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    def fake_post(url, headers=None, json=None, timeout=None):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        return FakeResp()

    cog.bot.http_session = MagicMock()
    cog.bot.http_session.post = fake_post

    multi = SimpleNamespace(
        english="Need fuel",
        chinese="需要燃料",
        indonesian="Butuh bensin",
        thai="ต้องการน้ำมัน",
        vietnamese="Cần nhiên liệu",
        japanese="",
        russian="Нужно топливо",
    )

    with (
        patch("amc_peripheral.bot.translation_cog.RADIO_INTERNAL_TOKEN", "bridge-secret"),
        patch("amc_peripheral.bot.translation_cog.BACKEND_API_URL", "http://asean-mt-server:9000"),
    ):
        await cog._ingest_dashboard_translations(
            "Butuh bensin",
            multi,
            source_language="indonesian",
            discord_message={
                "discord_message_id": 123,
                "channel_id": 1346744118130245682,
                "author_name": "Driver",
                "discord_user_id": 456,
                "timestamp": "2026-12-07T15:00:00+00:00",
            },
        )

    assert captured["url"] == "http://asean-mt-server:9000/api/dashboard/chat/ingest-translation"
    assert captured["headers"] == {"X-Internal-Token": "bridge-secret"}
    assert captured["json"]["source_language"] == "id"
    assert captured["json"]["translations"] == {
        "en": "Need fuel",
        "zh-hans": "需要燃料",
        "id": "Butuh bensin",
        "th": "ต้องการน้ำมัน",
        "vi": "Cần nhiên liệu",
        "ru": "Нужно топливо",
    }
    assert captured["json"]["discord_message"]["author_name"] == "Driver"


@pytest.mark.asyncio
async def test_translate_multi_with_english_uses_backend_cache_when_complete(cog):
    class FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self):
            return {
                "translations": {
                    "en": "gg",
                    "zh-hans": "打得好",
                    "id": "gg",
                    "th": "gg",
                    "vi": "gg",
                    "ja": "gg",
                    "ru": "гг",
                }
            }

    cog.bot.http_session = MagicMock()
    cog.bot.http_session.get = MagicMock(return_value=FakeResp())
    cog._translate_structured = AsyncMock()

    with (
        patch("amc_peripheral.bot.translation_cog.RADIO_INTERNAL_TOKEN", "bridge-secret"),
        patch("amc_peripheral.bot.translation_cog.BACKEND_API_URL", "http://asean-mt-server:9000"),
    ):
        res = await cog.translate_multi_with_english("Driver", "gg")

    cog._translate_structured.assert_not_awaited()
    assert res.russian == "гг"
    assert res.chinese == "打得好"


def test_language_channels_maps_russian_and_all_translated_fields():
    """Every language the translator emits must have a Discord channel mapped."""
    from amc_peripheral.bot.ai_models import MultiTranslationWithEnglish
    from amc_peripheral.settings import LANGUAGE_CHANNELS

    assert LANGUAGE_CHANNELS["russian"] == 1584079567142920213
    missing = set(MultiTranslationWithEnglish.model_fields) - set(LANGUAGE_CHANNELS)
    assert not missing, f"translated languages without a channel: {missing}"


def test_supported_languages_includes_russian():
    from amc_peripheral.bot.translation_cog import SUPPORTED_LANGUAGES

    assert "Russian" in SUPPORTED_LANGUAGES
