import os
import json

OPENAI_API_KEY_OPENROUTER = os.environ.get("OPENAI_API_KEY_OPENROUTER")
MIMO_API_KEY = os.environ.get("MIMO_API_KEY")
TTS_PROVIDER = os.environ.get("TTS_PROVIDER", "google")  # "google", "mimo", or "qwen3"
QWEN3_TTS_ENDPOINT_URL = os.environ.get("QWEN3_TTS_ENDPOINT_URL", "")
QWEN3_TTS_API_TOKEN = os.environ.get("QWEN3_TTS_API_TOKEN", "")
QWEN3_TTS_ENDPOINT_NAME = os.environ.get("QWEN3_TTS_ENDPOINT_NAME", "qwen3-tts")
QWEN3_TTS_DEFAULT_SPEAKER = os.environ.get("QWEN3_TTS_DEFAULT_SPEAKER", "Ryan")
QWEN3_TTS_DEFAULT_LANGUAGE = os.environ.get("QWEN3_TTS_DEFAULT_LANGUAGE", "English")
QWEN3_TTS_CLONE_ENDPOINT_URL = os.environ.get("QWEN3_TTS_CLONE_ENDPOINT_URL", "")
QWEN3_TTS_CLONE_ENDPOINT_NAME = os.environ.get("QWEN3_TTS_CLONE_ENDPOINT_NAME", "qwen3-tts-clone")
LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "")

DISCORD_TOKEN = os.environ.get("DISCORD_TOKEN")
DISCORD_TOKEN_RADIO = os.environ.get("DISCORD_TOKEN_RADIO")
DISCORD_GATEWAY = os.environ.get(
    "DISCORD_GATEWAY", "wss://gateway.discord.gg/?v=10&encoding=json"
)
API_BASE_URL = os.environ.get("API_BASE_URL", "https://discord.com/api/v10")
APPLICATION_ID = os.environ.get("APPLICATION_ID")
GUILD_ID = int(os.environ.get("GUILD_ID", "1341775494026231859"))

# Host Web API password for the Motor Town game server.
# GAME_SERVER_API_PASSWORD is the name the backend uses; it is preferred so the
# units can set it without colliding with an empty GAME_API_PASSWORD inherited
# from an env file (systemd applies EnvironmentFile= AFTER Environment=).
GAME_API_PASSWORD = os.environ.get("GAME_API_PASSWORD") or os.environ.get(
    "GAME_SERVER_API_PASSWORD", ""
)

# Liquidsoap
LIQUIDSOAP_TELNET_HOST = os.environ.get("LIQUIDSOAP_TELNET_HOST", "localhost")
LIQUIDSOAP_TELNET_PORT = int(os.environ.get("LIQUIDSOAP_TELNET_PORT", "1234"))

# Paths
STATIC_PATH = os.environ.get("STATIC_PATH", "/srv/www")
YT_COOKIES_PATH = os.environ.get("YT_COOKIES_PATH")
DENO_PATH = os.environ.get("DENO_PATH")

# yt-dlp routes YouTube traffic through a SOCKS5 tunnel to asean-mt-server:
# amc-peripheral's Vultr IP is blocked. Set to "" for a direct connection.
YTDL_PROXY = os.environ.get("YTDL_PROXY", "socks5h://127.0.0.1:1081")

# AI Config
DEFAULT_AI_MODEL = os.environ.get("DEFAULT_AI_MODEL", "qwen/qwen3.7-flash")
TRANSLATION_AI_MODEL = os.environ.get("TRANSLATION_AI_MODEL", "google/gemma-4-31b-it")
LOCAL_TIMEZONE = os.environ.get("LOCAL_TIMEZONE", "Asia/Bangkok")

# Bot Agentic Loop Configuration
BOT_MAX_ITERATIONS = int(os.environ.get("BOT_MAX_ITERATIONS", "8"))
BOT_TOOL_STATUS_DELAY_SECONDS = float(os.environ.get("BOT_TOOL_STATUS_DELAY_SECONDS", "5.0"))

# Channels
TEAMS_CHANNEL = int(os.environ.get("TEAMS_CHANNEL", "1373884428493000714"))
STATUS_CHANNEL_ID = int(os.environ.get("STATUS_CHANNEL_ID", "1347246236234678423"))
GENERAL_CHANNEL_ID = int(os.environ.get("GENERAL_CHANNEL_ID", "1341775494496129116"))
GAME_ANNOUNCEMENTS_CHANNEL_ID = int(
    os.environ.get("GAME_ANNOUNCEMENTS_CHANNEL_ID", "1373149137897263124")
)
# Tailnet IP literal for asean-mt-server (no MagicDNS/public dependency).
GAME_SERVER_API_URL = os.environ.get(
    "GAME_SERVER_API_URL", "http://100.127.35.95:8080"
)
BACKEND_API_URL = os.environ.get(
    "BACKEND_API_URL", "http://100.127.35.95:9000"
)
GAME_CHAT_CHANNEL_ID = int(
    os.environ.get("GAME_CHAT_CHANNEL_ID", "1344219722886938626")
)
KNOWLEDGE_FORUM_CHANNEL_ID = int(
    os.environ.get("KNOWLEDGE_FORUM_CHANNEL_ID", "1348530437768745020")
)
NEWS_CHANNEL_ID = int(os.environ.get("NEWS_CHANNEL_ID", "1359088371514867746"))
KNOWLEDGE_LOG_CHANNEL_ID = int(
    os.environ.get("KNOWLEDGE_LOG_CHANNEL_ID", "1359033463864299594")
)
ECO_GAME_CHAT_CHANNEL_ID = int(os.environ.get("ECO_GAME_CHAT_CHANNEL_ID", "1455485088799129741"))
OFF_TOPIC_CHANNEL_ID = int(os.environ.get("OFF_TOPIC_CHANNEL_ID", "1344350019066794045"))
ASK_BOT_CHANNEL_ID = int(os.environ.get("ASK_BOT_CHANNEL_ID", "1349258054599835740"))
ECO_GAME_CHAT_CHINESE_CHANNEL_ID = int(
    os.environ.get("ECO_GAME_CHAT_CHINESE_CHANNEL_ID", "1456228574313844870")
)
TIMEZONES_CHANNEL_ID = int(
    os.environ.get("TIMEZONES_CHANNEL_ID", "1355738561865056346")
)
# #workshop is a forum channel; image posts there are mirrored into #share.
WORKSHOP_FORUM_CHANNEL_ID = int(
    os.environ.get("WORKSHOP_FORUM_CHANNEL_ID", "1353368480988008448")
)
WORKSHOP_SHARE_CHANNEL_ID = int(
    os.environ.get("WORKSHOP_SHARE_CHANNEL_ID", "1347237492943880336")
)

# Radio Channels
RADIO_CHANNEL_ID = int(os.environ.get("RADIO_CHANNEL_ID", "1422525934103171125"))
JINGLES_CHANNEL_ID = int(os.environ.get("JINGLES_CHANNEL_ID", "1392041491471274056"))
FILES_CHANNEL_ID = int(os.environ.get("FILES_CHANNEL_ID", "1359033463864299594"))
EDITORIAL_CHANNEL_ID = int(
    os.environ.get("EDITORIAL_CHANNEL_ID", "1359088371514867746")
)
DYNAMIC_NEWS_CHANNEL = int(
    os.environ.get("DYNAMIC_NEWS_CHANNEL", "1360265161536962580")
)
PLAYLIST_CHANNEL = int(os.environ.get("PLAYLIST_CHANNEL", "1359058724710256640"))
SONGS_CHANNEL = int(os.environ.get("SONGS_CHANNEL", "1360679318438547753"))
EVENT_SONGS_CHANNEL = int(os.environ.get("EVENT_SONGS_CHANNEL", "1364828221425713152"))
RACE_SONGS_CHANNEL = int(os.environ.get("RACE_SONGS_CHANNEL", "1365619448056385617"))

# Roles
DJ_ROLE_ID = int(os.environ.get("DJ_ROLE_ID", "1364484047447003248"))
ADMIN_ROLE_ID = int(os.environ.get("ADMIN_ROLE_ID", "1395460420189421713"))
FINANCIAL_MINISTER_ROLE_ID = int(os.environ.get("FINANCIAL_MINISTER_ROLE_ID", "0"))
ECONOMY_AUDIT_CHANNEL_ID = int(os.environ.get("ECONOMY_AUDIT_CHANNEL_ID", "0"))

# Radio Paths
YT_COOKIES_PATH = os.environ.get("YT_COOKIES_PATH", "/var/lib/radio/cookies.txt")
RADIO_PATH = os.environ.get("RADIO_PATH", "/var/lib/radio")
PLAYLIST_PATH = os.environ.get("PLAYLIST_PATH", "/var/lib/radio/playlists")
REQUESTS_PATH = os.environ.get("REQUESTS_PATH", "/var/lib/radio/requests")
SONG_CACHE_PATH = os.environ.get("SONG_CACHE_PATH", "/var/lib/radio/cache")
SONG_CACHE_MAX_MB = int(os.environ.get("SONG_CACHE_MAX_MB", "20480"))  # 20GB default
SONGS_PATH = os.environ.get("SONGS_PATH", "/var/lib/radio/songs")
JINGLES_PATH = os.environ.get("JINGLES_PATH", "/var/lib/radio/jingles")
SONG_INTROS_PATH = os.environ.get(
    "SONG_INTROS_PATH", "/var/lib/radio/tts"
)
RADIO_DB_PATH = os.environ.get("RADIO_DB_PATH", os.path.join(RADIO_PATH, "radio.db"))
YT_DLP_NODE_PATH = os.environ.get("YT_DLP_NODE_PATH", "node")

# Radio Adaptive Request Throttle
SONG_THROTTLE_IDLE_ENABLED = os.environ.get(
    "SONG_THROTTLE_IDLE_ENABLED", "true"
).strip().lower() not in ("0", "false", "no", "off")
SONG_THROTTLE_NORMAL_MAX_PER_10MIN = int(
    os.environ.get("SONG_THROTTLE_NORMAL_MAX_PER_10MIN", "6")
)
SONG_THROTTLE_BUSY_MAX_PER_5MIN = int(
    os.environ.get("SONG_THROTTLE_BUSY_MAX_PER_5MIN", "3")
)
SONG_THROTTLE_BUSY_MAX_PER_10MIN = int(
    os.environ.get("SONG_THROTTLE_BUSY_MAX_PER_10MIN", "5")
)
SONG_QUEUE_HARD_CAP = int(os.environ.get("SONG_QUEUE_HARD_CAP", "8"))
SONG_ACTIVITY_REFRESH_SECONDS = int(
    os.environ.get("SONG_ACTIVITY_REFRESH_SECONDS", "60")
)

# Radio Proactive Song Offers
SONG_OFFERS_ENABLED = os.environ.get(
    "SONG_OFFERS_ENABLED", "false"
).strip().lower() in ("1", "true", "yes", "on")
OFFER_INTERVAL_MIN = int(os.environ.get("OFFER_INTERVAL_MIN", "15"))
OFFER_MAX_PER_HOUR = int(os.environ.get("OFFER_MAX_PER_HOUR", "3"))
OFFER_COOLDOWN_HOURS = int(os.environ.get("OFFER_COOLDOWN_HOURS", "24"))
OFFER_TTL_MINUTES = int(os.environ.get("OFFER_TTL_MINUTES", "10"))
FREQUENT_MIN_REQUESTS = int(os.environ.get("FREQUENT_MIN_REQUESTS", "5"))
FREQUENT_WINDOW_DAYS = int(os.environ.get("FREQUENT_WINDOW_DAYS", "14"))
FREQUENT_RECENT_HOURS = int(os.environ.get("FREQUENT_RECENT_HOURS", "72"))

# Game Database
GAME_DB_PATH = os.environ.get("GAME_DB_PATH", "/var/lib/motortown/gamedata.db")

# Memory Storage (Long-term memory for bot)
# NixOS: Set MEMORY_DATA_DIR=/var/lib/amc-peripheral via StateDirectory
MEMORY_DATA_DIR = os.environ.get("MEMORY_DATA_DIR", "./data")
MEMORY_DB_PATH = os.path.join(MEMORY_DATA_DIR, "player_memories.db")

# Shared in-game announcements store. Both bot services read the SAME list —
# amc-bot's utils_cog rotation loop and (via ANNIE tools) amc-radio's DJ Annie.
# Default keeps the per-service layout; on the host both point at one file.
ANNOUNCEMENTS_DB_PATH = os.environ.get(
    "ANNOUNCEMENTS_DB_PATH", os.path.join(MEMORY_DATA_DIR, "announcements.db")
)

# Wiki Storage (Annie's structured knowledge base)
WIKI_DB_PATH = os.path.join(MEMORY_DATA_DIR, "annie_wiki.db")
WIKI_EXPORT_PATH = os.environ.get(
    "WIKI_EXPORT_PATH", os.path.join(MEMORY_DATA_DIR, "annie-wiki-export")
)

# Public DokuWiki page store (the single consolidated knowledge source).
# wiki_kb.py also defaults to this; defining it here lets the plain-text
# memory substrate and other modules share one canonical value.
WIKI_PAGES_PATH = os.environ.get(
    "WIKI_PAGES_PATH",
    "/var/lib/dokuwiki/wiki.aseanmotorclub.com/data/pages",
)

# Plain-text memory substrate (architecture revamp: all memory in plain text,
# not SQL/vector stores). Memory pages live as Markdown-body DokuWiki `.txt`
# files under the public page store's `memory/` namespace so they are
# web-renderable (native GFM via $conf['syntax']="dw+md"). Annie writes here
# freely; the curated `core/` knowledge quadrant stays read-only to her.
PLAIN_MEMORY_PATH = os.environ.get(
    "PLAIN_MEMORY_PATH", os.path.join(WIKI_PAGES_PATH, "memory")
)


# Mapping Helpers
def get_env_dict(var_name, default):
    val = os.environ.get(var_name)
    if val:
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            pass
    return default


LANGUAGE_CHANNELS = get_env_dict(
    "LANGUAGE_CHANNELS",
    {
        "english": 1346733584169435136,
        "indonesian": 1346744118130245682,
        "malay": 1346744692137791509,
        "thai": 1346744784185983008,
        "vietnamese": 1377566939811024896,
        "tagalog": 1346744822660206623,
        "chinese": 1348247390099996763,
        "japanese": 1364643230443900928,
        "russian": 1584079567142920213,
    },
)

TRANSLATION_CHANNELS_GAME = get_env_dict(
    "TRANSLATION_CHANNELS_GAME",
    {
        "english": 1346733584169435136,
        "vietnamese": 1377566939811024896,
        "thai": 1346744784185983008,
        "indonesian": 1346744118130245682,
        "chinese": 1348247390099996763,
        "japanese": 1364643230443900928,
    },
)

TRANSLATION_CHANNELS_GENERAL = get_env_dict(
    "TRANSLATION_CHANNELS_GENERAL",
    {
        "vietnamese": 1386266972303392798,
        "thai": 1358687778572865646,
        "indonesian": 1358687629503365280,
        "chinese": 1358687813394108577,
        "japanese": 1364643176085848074,
    },
)


LANGUAGE_CHANNELS_GENERAL = get_env_dict(
    "LANGUAGE_CHANNELS_GENERAL",
    {
        "indonesian": 1358687629503365280,
        "malay": 1358687751930646741,
        "thai": 1358687778572865646,
        "tagalog": 1358687811414392942,
        "chinese": 1358687813394108577,
        "japanese": 1364643176085848074,
    },
)

# JARVIS Dev Bot
DISCORD_TOKEN_DEV = os.environ.get("DISCORD_TOKEN_DEV")
JARVIS_REPO_PATH = os.environ.get("JARVIS_REPO_PATH")
JARVIS_AI_MODEL = os.environ.get("JARVIS_AI_MODEL", "anthropic/claude-sonnet-4.5")
JARVIS_ALLOWED_CHANNELS = get_env_dict(
    "JARVIS_ALLOWED_CHANNELS",
    [],  # Empty list = all channels allowed
)

# Sharry File Sharing
SHARRY_API_URL = os.environ.get("SHARRY_API_URL", "http://127.0.0.1:9090")
SHARRY_ACCOUNT = os.environ.get("SHARRY_ACCOUNT", "")
SHARRY_PASSWORD = os.environ.get("SHARRY_PASSWORD", "")

# Backend Database (read-only PostgreSQL access via Tailscale)
BACKEND_DB_URL = os.environ.get("BACKEND_DB_URL")

# Radio Web Interface (Discord Activity & Internal Bridge)
DISCORD_CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID", "")
DISCORD_CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", "")
RADIO_API_HOST = os.environ.get("RADIO_API_HOST", "127.0.0.1")
RADIO_API_PORT = int(os.environ.get("RADIO_API_PORT", "7001"))
RADIO_INTERNAL_TOKEN = os.environ.get("RADIO_INTERNAL_TOKEN", "")

# Auction System
AUCTION_CHANNEL_ID = int(os.environ.get("AUCTION_CHANNEL_ID", "0")) or None

# Court (Private Channel Manager)
COURT_CATEGORY_ID = int(os.environ.get("COURT_CATEGORY_ID", "0"))
COURT_CHANNEL_ID = int(os.environ.get("COURT_CHANNEL_ID", "0"))

# ASEAN City Dedicated Server Integration
ASEANCITY_API_URL = os.environ.get("ASEANCITY_API_URL", "http://127.0.0.1:8089")
ASEANCITY_BRIDGE_TOKEN = os.environ.get("ASEANCITY_BRIDGE_TOKEN", "")
ASEANCITY_API_TOKEN = os.environ.get("ASEANCITY_API_TOKEN", "")
ASEANCITY_PUBLIC_URL = os.environ.get("ASEANCITY_PUBLIC_URL", "")
ASEANCITY_WEBHOOK_HOST = os.environ.get("ASEANCITY_WEBHOOK_HOST", "127.0.0.1")
ASEANCITY_WEBHOOK_PORT = int(os.environ.get("ASEANCITY_WEBHOOK_PORT", "7012"))
ASEANCITY_WEBHOOK_SECRET = os.environ.get("ASEANCITY_WEBHOOK_SECRET", "")
ASEANCITY_STATUS_CHANNEL_ID = int(os.environ.get("ASEANCITY_STATUS_CHANNEL_ID", "0"))
ASEANCITY_GAME_CHAT_CHANNEL_ID = int(
    os.environ.get("ASEANCITY_GAME_CHAT_CHANNEL_ID", "0")
)
ASEANCITY_EVENTS_CHANNEL_ID = int(os.environ.get("ASEANCITY_EVENTS_CHANNEL_ID", "0"))
ASEANCITY_DELIVERIES_CHANNEL_ID = int(
    os.environ.get("ASEANCITY_DELIVERIES_CHANNEL_ID", "0")
)
ASEANCITY_SOCIAL_CHANNEL_ID = int(os.environ.get("ASEANCITY_SOCIAL_CHANNEL_ID", "0"))
