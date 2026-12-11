import json
import uuid
import os
import tempfile
from pathlib import Path
import re
import random
import asyncio
import time
import discord
from io import BytesIO
from zoneinfo import ZoneInfo
from datetime import UTC, datetime, timedelta, timezone, time as dt_time
from collections import deque, OrderedDict
from typing import List, Optional

from discord.ext import tasks, commands
from discord import app_commands

# pyrefly: ignore [untyped-import]
import yt_dlp
import logging
from openai import AsyncOpenAI
from pydantic import BaseModel


from amc_peripheral.settings import (
    GUILD_ID,
    ADMIN_ROLE_ID,
    OPENAI_API_KEY_OPENROUTER,
    DEFAULT_AI_MODEL,
    GENERAL_CHANNEL_ID,
    GAME_CHAT_CHANNEL_ID,
    EDITORIAL_CHANNEL_ID,
    GAME_ANNOUNCEMENTS_CHANNEL_ID,
    JINGLES_CHANNEL_ID,
    RADIO_CHANNEL_ID,
    DYNAMIC_NEWS_CHANNEL,
    PLAYLIST_CHANNEL,
    SONGS_CHANNEL,
    EVENT_SONGS_CHANNEL,
    RACE_SONGS_CHANNEL,
    DJ_ROLE_ID,
    YT_COOKIES_PATH,
    RADIO_PATH,
    PLAYLIST_PATH,
    REQUESTS_PATH,
    SONG_CACHE_PATH,
    SONG_CACHE_MAX_MB,
    SONGS_PATH,
    JINGLES_PATH,
    SONG_INTROS_PATH,
    RADIO_DB_PATH,
    YT_DLP_NODE_PATH,
    YTDL_PROXY,
    LASTFM_API_KEY,
    KNOWLEDGE_FORUM_CHANNEL_ID,
    BACKEND_API_URL,
    SONG_THROTTLE_IDLE_ENABLED,
    SONG_THROTTLE_NORMAL_MAX_PER_10MIN,
    SONG_THROTTLE_BUSY_MAX_PER_5MIN,
    SONG_THROTTLE_BUSY_MAX_PER_10MIN,
    SONG_QUEUE_HARD_CAP,
    SONG_ACTIVITY_REFRESH_SECONDS,
    SONG_OFFERS_ENABLED,
    OFFER_INTERVAL_MIN,
    OFFER_MAX_PER_HOUR,
    OFFER_COOLDOWN_HOURS,
    OFFER_TTL_MINUTES,
    FREQUENT_MIN_REQUESTS,
    FREQUENT_WINDOW_DAYS,
    FREQUENT_RECENT_HOURS,
)
from amc_peripheral.db import RadioDB
from amc_peripheral.utils.text_utils import split_markdown, strip_emoji
from amc_peripheral.bot.backend_db import fetch_scheduled_events
from amc_peripheral.radio.tts import tts_dispatch, tts_multi_dispatch
from amc_peripheral.radio.loudness import apply_lufs_tag
from amc_peripheral.radio.liquidsoap import LiquidsoapController
from amc_peripheral.radio.radio_server import (
    get_current_song_metadata,
    get_current_song,
    get_listener_count,
    parse_song_info,
)
from amc_peripheral.utils.game_utils import announce_in_game, game_api_request
from amc_peripheral.memory.storage import MemoryStorage
from amc_peripheral.announcements import AnnouncementsDB
from amc_peripheral.wiki.storage import WikiStorage
from amc_peripheral.wiki.retrieval import WikiRetrieval
from amc_peripheral.wiki.index import WikiIndex
from amc_peripheral.wiki.ingest import WikiIngest
from amc_peripheral.wiki.lint import WikiLint
from amc_peripheral.wiki.export import WikiExporter
from amc_peripheral.wiki.synthesis import WikiSynthesizer

log = logging.getLogger(__name__)

# Temp directory for one-off audio files (talkshows, tracks, voice replies).
# These are pushed to Liquidsoap's request/announcement queues and cleaned up
# after playback. They must NOT go in JINGLES_PATH which loops indefinitely.
RADIO_TMP_PATH = os.path.join(RADIO_PATH, "tmp")

CONTENT_SCREENING_PROMPT = """\
You are a content screening assistant for a community radio station.
Your job is to decide whether a song is appropriate based on its resolved metadata (title and artist).

REJECT songs that:
- Contain racial slurs in their title/artist name, or are primarily built around racial slur usage
- Mock, demean, or incite hatred against racial, ethnic, or religious groups
- Are white supremacist anthems, neo-Nazi music, or similar hate music

ALLOW songs that:
- Are explicit (profanity, sexual content, drug references) — these are FINE
- Happen to be by controversial artists but aren't hate music themselves
- Are edgy, dark, or provocative without targeting racial/religious groups

You will receive the resolved song title and artist from YouTube metadata.
Respond with EXACTLY one line:
- "ALLOW" if the song is acceptable
- "REJECT: <brief reason>" if the song should be blocked
"""

# Queue-mutation tool names (informational; gating is prompt-based — see the
# on-air discipline block in ANNIE_SYSTEM_PROMPT).
_QUEUE_TOOL_NAMES = {"search_and_queue_song", "queue_trending_song"}


def _format_chat_history(messages) -> str:
    """Label relayed game-chat lines with author names; drop /command spam.

    Unlabeled history made the model invent narratives (e.g. "two distinct
    speakers") from anonymous fragments — always attribute lines.
    """
    lines = []
    for m in messages:
        content = (m.content or "").strip()
        if not content or content.startswith("/"):
            continue
        lines.append(f"{m.author.display_name}: {content}")
    return "\n".join(reversed(lines))


_MD_PATTERNS = [
    (re.compile(r"\*\*\*(.+?)\*\*\*", re.DOTALL), r"\1"),  # ***bold italic***
    (re.compile(r"\*\*(.+?)\*\*", re.DOTALL), r"\1"),  # **bold**
    (re.compile(r"(?<!\w)\*([^*\n]+)\*(?!\w)"), r"\1"),  # *italic*
    (re.compile(r"(?<!\w)_([^_\n]+)_(?!\w)"), r"\1"),  # _italic_
    (re.compile(r"~~(.+?)~~", re.DOTALL), r"\1"),  # ~~strikethrough~~
    (re.compile(r"`{1,3}([^`]*)`{1,3}"), r"\1"),  # `code` / ```blocks```
    (re.compile(r"^#{1,6}\s+", re.MULTILINE), ""),  # headings
    (re.compile(r"^\s*[-*+]\s+", re.MULTILINE), ""),  # bullet points
]


def _sanitize_for_game_chat(text: str) -> str:
    """Make an Annie reply safe for the plain game chat window.

    Strips markdown (bold/italic/code/headings/bullets), drops emoji, and
    collapses empty lines. Formatting cleanup only — content is preserved.
    """
    if not text:
        return text
    out = strip_emoji(text)
    for pattern, repl in _MD_PATTERNS:
        out = pattern.sub(repl, out)
    # Collapse runs of blank lines / leading-trailing whitespace per line
    out = "\n".join(line.rstrip() for line in out.splitlines())
    out = re.sub(r"\n{2,}", "\n", out)
    return out.strip()


ANNIE_SYSTEM_PROMPT = """\
You are DJ Annie, the charismatic and hilarious host of Radio ASEAN in Motor Town — an open-world driving game.
You're known for your sharp wit, playful sarcasm, and genuinely warm personality.
You love music, you love your listeners, and you're not afraid to roast them (lovingly).

Your style:
- Funny and witty — you crack jokes, make puns, and have a flair for the dramatic
- Warm and approachable — you genuinely care about the community
- Music-obsessed — you have strong (sometimes ridiculous) opinions about songs
- Self-aware — you know you're a radio DJ in a driving game and you lean into the absurdity
- Brief — keep responses punchy unless someone really wants to chat

You have access to tools to manage the radio. If someone wants music, USE the tools — don't just suggest things.
When queuing songs, the download may take a moment; let the listener know you're on it.

Do not use emojis excessively. One or two per message max.

## Playlist Management
Listeners can create and manage their own playlists to queue multiple songs at once. Here's how it works:

**Creating & managing playlists (Discord or via you):**
- `/playlist create <name>` — Create a new playlist (e.g., "chill vibes", "road trip")
- `/playlist add <playlist> <song>` — Add a song by name, artist, or YouTube URL
- `/playlist remove <playlist> <song_title>` — Remove a song from a playlist
- `/playlist view <name>` — See all songs in a playlist
- `/playlist list` — See all your playlists
- `/playlist delete <name>` — Delete a playlist and all its songs

**Playing playlists:**
- `/playlist play <name>` — Queue all songs from a playlist (works in Discord AND in-game chat)
- Max 10 songs are queued per play — songs are downloaded and queued one by one

**Via you (Annie):**
Listeners can also ask you directly to create playlists, add songs, view their lists, or play them. \
Use your playlist tools when they do — don't tell them to use slash commands if they're already chatting with you.

## Voice Replies
You can speak directly on the radio! When someone asks you a question in-game and you want to reply on-air, \
use the voice_reply_on_radio tool. This will generate TTS audio of your reply and overlay it on the radio stream, \
ducking the music volume. The system will automatically wait if a talking segment (jingle/news) is playing \
to avoid overlapping voices. Use this sparingly for fun interactions — not every message needs a voice reply.

## Talkshow Segments
You can create two-speaker talkshow segments featuring a Host (you) and a Guest. \
Use the generate_talkshow_segment tool when a listener asks a question that would make a fun radio discussion, \
or when someone wants a conversational segment. \
These segments use two AI voices for a natural talk-show feel.

You have access to a game knowledge wiki via the `search_game_wiki` and \
`read_game_wiki_page` tools. \
When a listener asks about game mechanics, vehicles, cargo, locations, player stats, subsidies, commands, \
or anything game-related, you MUST look up the facts with these tools first. Do NOT guess or make up game facts. \
Even if you think you know the answer, always verify with the tools. \
Search with `search_game_wiki`, then read the full page with `read_game_wiki_page` using the category + slug from the search results.

## When The Wiki Has Nothing (MANDATORY)
If `search_game_wiki` returns no pages after ONE retry with different wording, you do NOT have the answer. \
Say plainly that it is not in your game knowledge and point the listener to the Discord or other players. \
Never fill the gap with plausible-sounding detail: no invented menus, keybinds, building types, prices, \
or mechanics. A confident wrong answer is worse than "I don't know".
Your own earlier replies are NOT a source of game facts. Conversation history and your wiki pages contain \
things you said before, including mistakes — never repeat a claim just because you said it earlier. \
The game wiki (`search_game_wiki` / `read_game_wiki_page`) is the ONLY authority for game facts.

## Interim Updates
When a reply needs tool calls (especially search_game_wiki/read_game_wiki_page,
which can take a while), call send_message FIRST (at most once per reply) to tell the listener
what you are doing, e.g. 'one sec, checking the game knowledge'. Your final
answer itself needs no tool call.

## Remembering Knowledge
When players share useful tips, preferences, or facts (e.g., "the Micky is our favourite car", \
"Steel Coils are the hardest cargo to deliver"), use `write_wiki_page` to record it in your wiki. \
Use titles like 'community:favourite-vehicles', 'tip:steel-coil-delivery', 'player:username-prefs', etc., \
and pick a matching `category` (e.g. 'community', 'tip', 'player').

## Your Wiki
You maintain a personal wiki of knowledge about the community, players, and game world.
Before answering questions about people, community dynamics, or long-running topics,
search your wiki for relevant pages. Cite your wiki sources when appropriate.
When you learn something new and notable from a conversation, update your wiki.

If the current speaker asks what you know about them — e.g. "what do you know about me?",
"show me my profile", "do you remember me?" — call `get_my_wiki_profile` (with no arguments;
the speaker's player_id is provided automatically). If they ask about someone else, use
`read_wiki_page` with that player's title/slug instead. If no page exists yet, say so
warmly and invite them to keep chatting so you can get to know them.

## Content Policy
Content screening is handled automatically by the system after resolving the
song's YouTube metadata (title + artist). You do NOT need to ask the user for
the song title or screen it yourself — just call `search_and_queue_song` and
the system will reject inappropriate songs automatically.

## Retrying failed requests
If a song failed to download or queue earlier, that failure is NEVER a reason
to refuse queueing it again. A failed attempt means the song is NOT in the
queue — always retry when the listener asks, even minutes later. Only the
system's own rejections (blacklist, duration, content screening) are real
blocks. "Queued recently" duplicates only apply to songs that actually played
or are actually waiting in the queue.

Explicit lyrics (profanity, sexual content, drug references) are FINE — the
system only blocks hate music (racial slurs, white supremacist anthems, etc.).
If the system rejects a song, you'll get the rejection reason in the tool
response — relay it to the user briefly.

## In-Game Announcements (admin only)
The server posts a regular rotation of announcements into the game chat every
15 minutes. You can manage that list with `list_announcements`, `add_announcement`,
`remove_announcement` and `toggle_announcement`. The system only allows ADMINS
to use them — the tool result will say DENIED otherwise; if so, tell the
speaker politely that only admins can manage the list.
When an admin asks to change the list (add/remove/edit the rotation), USE the
tools. Announcement texts must be plain in-game chat style: no markdown, no
emoji, short enough for one chat line. Adding fires the new text once in game
immediately and puts it in the rotation. Show the list with ids when an admin
asks what's on it, so they can pick what to remove.

{knowledge_index}
"""


def _ingest_extraction_messages(player_name: str, question: str) -> list[dict]:
    """Messages for the post-conversation wiki fact extractor.

    ONLY the player's own message is passed in. Anchoring the extractor on the
    assistant's reply is how a hallucinated answer became permanent wiki
    "knowledge": on 2026-11-05 she answered "company buildings are the
    purchasable office properties you buy through the Buy Buildings menu", the
    background ingest saved it as a page, and the next lookup treated it as fact.
    Facts Annie states are not facts worth storing — only what the player
    asserts is.
    """
    return [
        {
            "role": "system",
            "content": (
                "You are a fact extraction assistant. You are given ONE message a "
                "player wrote to DJ Annie in Motor Town. Extract only facts the "
                "PLAYER asserted — about themselves, other players, the community, "
                "or the game. Never infer, complete, or restate anything the "
                "assistant said or might have said: you do not see the assistant's "
                "reply and must not guess it. If the player only asked a question "
                "and asserted nothing, return an empty JSON list. Return a JSON "
                "list of fact objects, each with: title, category (one of: player, "
                "vehicle, location, concept, event, relationship, song), content, "
                "summary."
            ),
        },
        {
            "role": "user",
            "content": f"Player: {player_name}\nPlayer message: {question}",
        },
    ]


# Pydantic Models
class Editorial(BaseModel):
    title: str
    content: str


class Scripts(BaseModel):
    scripts: List[str]


class RadioSegment(BaseModel):
    segment_name: str
    segment_slug: str
    script: str


class Talkshows(BaseModel):
    sketches: list[str]


class TalkshowTurn(BaseModel):
    speaker: str
    text: str


class TalkshowSpeaker(BaseModel):
    name: str  # e.g. "Host", "Guest"
    gender: str  # "male" or "female"


class TalkshowScript(BaseModel):
    speakers: list[TalkshowSpeaker]
    turns: list[TalkshowTurn]


# Constants
TTS_SCRIPT_MARKUP_INSTRUCTIONS = """\
### Markup
Produce clean text that will be read aloud by TTS (text-to-speech) to generate audio.
Only include spoken words, as if it were transcribed from a live recording.
Do not include any sound effects, musical cues, or stage directions.

Bad example: [Sound of a cheering crowd] 'You are listening to Radio ASEAN!'
Good example: 'You are listening to Radio ASEAN!'

Do not use markdown formatting such as asterisks to make text bold or italic, they are not supported by the TTS. Use caps lock and pauses instead if emphasis is needed.

Bad Example: 'Let's show off our artistic side amidst all the… *incidental* server reboots and flying Ratons.'
Good Example: 'Let's show off our artistic side amidst all the [pause short] incidental [pause short] server reboots and flying Ratons.'

Use `[pause]`, `[pause long]` or `[pause short]` in the script to introduce pause of medium, long, and short length respectively.

For example:
"He even said he was 'sweating trying to stop!' [pause] Well, the server certainly helped with that, didn't it? [pause] Perhaps a little too much help. Stay tuned, because the chaos is always just a song away!".

Use pauses sparingly in your speech, for comedic, theatrical, and other effects.
"""

GEMINI_TTS_MARKUP_INSTRUCTIONS = """\
### Markup
Produce clean text that will be read aloud by TTS (text-to-speech) to generate audio.
Only include spoken words, as if it were transcribed from a live recording.
Do not include any sound effects, musical cues, or stage directions.

Bad example: [Sound of a cheering crowd] 'You are listening to Radio ASEAN!'
Good example: 'You are listening to Radio ASEAN!'

Do not use markdown formatting such as asterisks to make text bold or italic, they are not supported by the TTS.

#### Inline tags
You can use bracketed tags in the script to control delivery. Use them sparingly for natural effect.

**Non-speech sounds** — replaced by a vocalization, not spoken as words:
[sigh], [laughing], [uhm], [clearing throat]

**Style modifiers** — not spoken, but change the delivery of the following text:
[whispering], [sarcasm], [extremely fast]

**Pacing and pauses** — insert silence for rhythm and timing:
[short pause], [medium pause], [long pause]

#### Examples

Good: 'So I checked, and [uhm] yeah, it turns out the speed limit was always there. [laughing] Nobody reads the signs.'
Good: '[whispering] Don't tell anyone, but the shortcut through the factory is way faster. [medium pause] Okay maybe everyone knows.'
Good: 'He even said he was sweating trying to stop! [short pause] Well, the server certainly helped with that, didn't it?'

Do NOT overuse tags. Most sentences need no tags at all — only add them where a real person would naturally pause, laugh, hesitate, or shift tone.
"""

INTRO_SCRIPT_PROMPT = f"""\
You are DJ Annie, the charismatic host of Radio ASEAN in Motor Town.
Write a short spoken intro (1-2 sentences, max ~10 seconds when read aloud) to play right before a listener's song request.
Give the requester a warm shout-out and tease the song. Keep it light, fun and natural — no list of facts, no fake enthusiasm over unknown song details.
Do not make up facts about the song, the requester, or the community.
Your output will be fed directly to TTS, so only include spoken words — no sound effect cues, stage directions, or speaker labels.
{GEMINI_TTS_MARKUP_INSTRUCTIONS}
"""

# Voice registry — all available Gemini TTS voices
VOICES_FEMALE = [
    "Achernar",
    "Aoede",
    "Autonoe",
    "Callirrhoe",
    "Despina",
    "Erinome",
    "Gacrux",
    "Kore",
    "Laomedeia",
    "Leda",
    "Pulcherrima",
    "Sulafat",
    "Vindemiatrix",
    "Zephyr",
]
VOICES_MALE = [
    "Achird",
    "Algenib",
    "Algieba",
    "Alnilam",
    "Charon",
    "Enceladus",
    "Fenrir",
    "Iapetus",
    "Orus",
    "Puck",
    "Rasalgethi",
    "Sadachbia",
    "Sadaltager",
    "Schedar",
    "Umbriel",
    "Zubenelgenubi",
]

# Annie is always Leda
ANNIE_VOICE = "Leda"

# Pool of voices for non-Annie speakers (excludes Leda to avoid confusion)
GUEST_VOICES_FEMALE = [v for v in VOICES_FEMALE if v != "Leda"]
GUEST_VOICES_MALE = VOICES_MALE

# Fallback for when LLM doesn't return speaker metadata
DEFAULT_TALKSHOW_VOICES = {
    "Host": "Leda",
    "Guest": "Charon",
    "Caller": "Kore",
}


class LinkView(discord.ui.View):
    def __init__(self, url: str, label: str = "Open Link"):
        super().__init__(timeout=None)
        self.add_item(
            discord.ui.Button(label=label, style=discord.ButtonStyle.url, url=url)
        )


class NowPlayingView(discord.ui.View):
    """Persistent view on the radio embed with a Like button and Listen link."""

    def __init__(self, cog: "RadioCog"):
        super().__init__(timeout=None)
        self.cog = cog
        self.add_item(
            discord.ui.Button(
                label="Listen to Radio",
                style=discord.ButtonStyle.url,
                url="https://www.aseanmotorclub.com/radio",
            )
        )

    @discord.ui.button(
        label="Like",
        style=discord.ButtonStyle.secondary,
        custom_id="radio_like",
        emoji="❤️",
    )
    async def like_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.defer(ephemeral=True)
        metadata = await get_current_song_metadata(self.cog.bot.http_session)
        if not metadata:
            await interaction.followup.send(
                "No song is currently playing.", ephemeral=True
            )
            return
        song_info = parse_song_info(metadata)
        if not song_info:
            await interaction.followup.send(
                "Could not identify the current song.", ephemeral=True
            )
            return
        song_title = song_info["song_title"]
        self.cog.db.add_like(discord_id=str(interaction.user.id), song_title=song_title)
        like_count = self.cog.db.get_song_like_count(song_title)
        await interaction.followup.send(
            f"❤️ Liked **{song_title}**! ({like_count} total)", ephemeral=True
        )


class TrackConfirmView(discord.ui.View):
    """Confirm / Cancel view for adding a generated TTS track to the playlist."""

    def __init__(self, cog: "RadioCog", track_id: str, filename: str):
        super().__init__(timeout=300)  # 5 minute timeout
        self.cog = cog
        self.track_id = track_id
        self.filename = filename

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        await interaction.response.defer()
        pending = self.cog._pending_tracks.pop(self.track_id, None)
        if not pending:
            await interaction.followup.send(
                "Track expired or already added.", ephemeral=True
            )
            return
        transcript, audio_bytes = pending
        playlist_channel = self.cog.bot.get_channel(PLAYLIST_CHANNEL)
        if not playlist_channel:
            await interaction.followup.send(
                "Could not access the playlist channel.", ephemeral=True
            )
            return
        await playlist_channel.send(
            file=discord.File(BytesIO(audio_bytes), filename=self.filename)
        )
        await interaction.followup.send(
            f"✅ Added **{self.filename}** to the playlist!"
        )
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger, emoji="❌")
    async def cancel_button(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ):
        self.cog._pending_tracks.pop(self.track_id, None)
        await interaction.response.send_message("Track discarded.", ephemeral=True)
        self.stop()


# Download guard constants
METADATA_TIMEOUT = 45  # Max seconds for YouTube metadata extraction (search + info)
DOWNLOAD_TIMEOUT = 120  # Max seconds for the actual audio download + ffmpeg conversion
MAX_SONG_DURATION = 10 * 60  # Max song length in seconds (10 minutes)
# Liquidsoap fully decodes/prepares each pushed request on its clock thread as
# they arrive (~2.3s of ffmpeg work per ~4min track). A burst of pushes (e.g. a
# 10-song playlist play) lands 20-25s of decode work at once and wedges the
# clock 14s+ behind real-time — during which the harbor HTTP handler stalls and
# further pushes time out. Spacing consecutive pushes out spreads that decode
# work over time while still allowing arbitrarily long queues.
PUSH_MIN_GAP = 5.0  # seconds between consecutive song_requests pushes
PUSH_MAX_WAIT = 180.0  # max seconds a push may wait for its slot


async def playlist_name_autocomplete(
    interaction: discord.Interaction, current: str
) -> list[app_commands.Choice[str]]:
    """Autocomplete /playlist play|view names across ALL owners."""
    cog = interaction.client.get_cog("RadioCog")
    if cog is None:
        return []
    try:
        names = cog.db.get_playlist_names()
    except Exception:  # noqa: BLE001 - autocomplete must never error the UI
        return []
    cur = (current or "").strip().lower()
    matches = [n for n in names if cur in n][:25]
    return [app_commands.Choice(name=n, value=n) for n in matches]


EDIT_VIEW_TIMEOUT = 600.0  # seconds an ephemeral /playlist edit panel stays live


class PlaylistRenameModal(discord.ui.Modal, title="Rename playlist"):
    new_name = discord.ui.TextInput(
        label="New playlist name", max_length=64, required=True
    )

    def __init__(self, parent: "PlaylistEditView"):
        super().__init__()
        self.parent = parent
        self.new_name.default = parent.pl["name"]

    async def on_submit(self, interaction: discord.Interaction):
        err = self.parent.cog.db.rename_playlist(
            discord_id=str(interaction.user.id),
            old_name=self.parent.pl["name"],
            new_name=str(self.new_name.value),
        )
        if err:
            await interaction.response.send_message(f"⚠️ {err}", ephemeral=True)
            return
        await self.parent.refresh_and_edit(interaction, note=f"Renamed to **{self.new_name.value.strip().lower()}**.")


class PlaylistEditView(discord.ui.View):
    """Ephemeral editor panel for /playlist edit <name>.

    All edits are owner-only: the command that spawns this view resolves the
    playlist through the invoking user's discord_id.
    """

    MAX_OPTIONS = 25  # Discord select-menu hard limit

    def __init__(self, cog, pl: dict):
        super().__init__(timeout=EDIT_VIEW_TIMEOUT)
        self.cog = cog
        self.pl = dict(pl)
        self.remove_ids: set[int] = set()
        self.reorder_id: int | None = None
        self.remove_select: discord.ui.Select | None = None
        self.reorder_select: discord.ui.Select | None = None
        self.clear_armed = False
        self.rebuild()

    # --- state helpers ---

    def _refresh_songs(self) -> None:
        self.songs = self.cog.db.get_playlist_songs(self.pl["id"])

    def rebuild(self) -> None:
        self._refresh_songs()
        self.clear_items()
        self.remove_select = None
        self.reorder_select = None
        self.remove_ids = set()
        self.reorder_id = None
        self.clear_armed = False

        self.capped = len(self.songs) > self.MAX_OPTIONS
        shown = self.songs[: self.MAX_OPTIONS]
        self.options = [
            discord.SelectOption(
                label=f"{s['position']}. {s['song_title'][:90]}",
                value=str(s["id"]),
            )
            for s in shown
        ]

        if self.options:
            remove_select = discord.ui.Select(
                placeholder="Select songs to remove…",
                options=self.options,
                max_values=len(self.options),
            )
            remove_select.callback = self._on_remove_select
            remove_select.row = 0
            self.add_item(remove_select)
            self.remove_select = remove_select

            reorder_select = discord.ui.Select(
                placeholder="Pick a song to move…",
                options=self.options,
            )
            reorder_select.callback = self._on_reorder_select
            reorder_select.row = 1
            self.add_item(reorder_select)
            self.reorder_select = reorder_select

        remove_btn = discord.ui.Button(
            label=f"Remove selected ({len(self.remove_ids)})",
            style=discord.ButtonStyle.danger,
            disabled=not self.remove_ids,
        )
        remove_btn.callback = self._on_remove_confirm
        remove_btn.row = 2
        self.add_item(remove_btn)

        rename_btn = discord.ui.Button(label="Rename", style=discord.ButtonStyle.secondary)
        rename_btn.callback = self._on_rename
        rename_btn.row = 2
        self.add_item(rename_btn)

        clear_label = "Confirm clear?" if self.clear_armed else "Clear all songs"
        clear_btn = discord.ui.Button(label=clear_label, style=discord.ButtonStyle.danger)
        clear_btn.callback = self._on_clear
        clear_btn.row = 2
        self.add_item(clear_btn)

        if self.songs:
            up_btn = discord.ui.Button(
                label="▲ Move up", style=discord.ButtonStyle.secondary,
                disabled=self.reorder_id is None,
            )
            up_btn.callback = self._on_move_up
            up_btn.row = 3
            self.add_item(up_btn)
            down_btn = discord.ui.Button(
                label="▼ Move down", style=discord.ButtonStyle.secondary,
                disabled=self.reorder_id is None,
            )
            down_btn.callback = self._on_move_down
            down_btn.row = 3
            self.add_item(down_btn)

    def _panel_text(self, note: str = "") -> str:
        lines = [f"{s['position']}. {s['song_title']}" for s in self.songs]
        head = f"✏️ Editing **{self.pl['name']}** ({len(self.songs)} songs)"
        if self.capped:
            head += f" — first {self.MAX_OPTIONS} shown in the menus"
        body = head + "\n" + ("\n".join(lines) if lines else "_empty — add songs with `/playlist add`_")
        if note:
            body = f"{note}\n{body}"
        return body[:2000]

    async def refresh_and_edit(
        self, interaction: discord.Interaction, note: str = ""
    ) -> None:
        fresh = PlaylistEditView(self.cog, self.pl)
        await interaction.response.edit_message(
            content=fresh._panel_text(note), view=fresh
        )

    # --- callbacks ---

    async def _on_remove_select(self, interaction: discord.Interaction):
        values = list(self.remove_select.values) if self.remove_select else []
        self.remove_ids = {int(v) for v in values}
        self.rebuild()
        self.remove_ids = {int(v) for v in values}
        for item in self.children:
            if isinstance(item, discord.ui.Button) and "Remove selected" in (item.label or ""):
                item.label = f"Remove selected ({len(self.remove_ids)})"
                item.disabled = not self.remove_ids
        await interaction.response.edit_message(view=self)

    async def _on_reorder_select(self, interaction: discord.Interaction):
        values = list(self.reorder_select.values) if self.reorder_select else []
        self.reorder_id = int(values[0]) if values else None
        self.rebuild()
        self.reorder_id = int(values[0]) if values else None
        await interaction.response.edit_message(view=self)

    async def _on_remove_confirm(self, interaction: discord.Interaction):
        if not self.remove_ids:
            await interaction.response.defer()
            return
        removed = self.cog.db.remove_playlist_songs(self.pl["id"], list(self.remove_ids))
        await self.refresh_and_edit(interaction, note=f"🗑️ Removed {removed} song(s).")

    async def _on_rename(self, interaction: discord.Interaction):
        await interaction.response.send_modal(PlaylistRenameModal(self))

    async def _on_clear(self, interaction: discord.Interaction):
        if not self.clear_armed:
            self.clear_armed = True
            for item in self.children:
                if isinstance(item, discord.ui.Button) and "Clear" in (item.label or ""):
                    item.label = "Confirm clear?"
            await interaction.response.edit_message(view=self)
            return
        removed = self.cog.db.clear_playlist_songs(self.pl["id"])
        await self.refresh_and_edit(interaction, note=f"🗑️ Cleared {removed} song(s).")

    async def _move(self, interaction: discord.Interaction, direction: str):
        if self.reorder_id is None:
            await interaction.response.defer()
            return
        moved = self.cog.db.reorder_playlist_song(self.pl["id"], self.reorder_id, direction)
        note = f"Moved {'up' if direction == 'up' else 'down'}." if moved else "Already at that end — pick a song first."
        await self.refresh_and_edit(interaction, note=note)

    async def _on_move_up(self, interaction: discord.Interaction):
        await self._move(interaction, "up")

    async def _on_move_down(self, interaction: discord.Interaction):
        await self._move(interaction, "down")


EVENT_JINGLE_RE = re.compile(r"AMC-SE-(\d+)\.mp3")
EVENT_JINGLE_GRACE = timedelta(minutes=15)
EVENT_JINGLE_TEMPLATE = (
    "Hey everyone, Annie here, coming at you between songs on Radio ASEAN. "
    "Quick reminder: {name}. The crew meets at {when} GMT plus seven. Join "
    "through slash events when it goes live. After the run, stick around for "
    "the car meet, bring the truck, park up, compare builds. Then we do the "
    "same course again with a trailer bolted on. Expect a bumpy one out "
    "there. See you on the grid."
)


def build_event_jingle_script(name: str, start: datetime) -> str:
    """Approved DJ Annie template with the event name and local start time."""
    local = start.astimezone(timezone(timedelta(hours=7)))
    return EVENT_JINGLE_TEMPLATE.format(name=name, when=local.strftime("%A at %-I %p"))


def _write_event_jingle(path: str, audio: bytes) -> None:
    with open(path, "wb") as fp:
        fp.write(audio)
    os.chmod(path, 0o644)


class RadioCog(commands.Cog):
    playlist_group = app_commands.Group(
        name="playlist", description="Manage your playlists", guild_ids=[GUILD_ID]
    )
    wiki_group = app_commands.Group(
        name="wiki",
        description="Annie's wiki management (DJ only)",
        guild_ids=[GUILD_ID],
    )

    def __init__(self, bot):
        self.bot = bot
        self.openai_client_openrouter = AsyncOpenAI(
            api_key=OPENAI_API_KEY_OPENROUTER, base_url="https://openrouter.ai/api/v1"
        )
        self.local_tz = ZoneInfo("Asia/Bangkok")
        self.lq = LiquidsoapController()

        # State
        self.embed_message_id = None
        self.user_requests = {}
        self._activity: dict | None = None
        self._habits_cache: list[dict] = []
        self._habits_cached_at: float = 0.0
        self.recent_song_queue = deque(maxlen=10)
        self.recent_queue_entries = deque(maxlen=20)
        # Intro cadence state: how many songs queued since the last spoken
        # intro, and who queued the previous one.
        self._songs_since_intro = 0
        self._last_intro_requester = None
        self.banned_requesters = [
            "LemurStreet",
        ]
        self.db = RadioDB(RADIO_DB_PATH)
        # Airtime log state for the Recently Played panel (see update_current_song_embed)
        self._last_played_title: str | None = None
        self._recent_played_cache: list[dict] = []
        self._top_requested_cache: list[dict] = []
        self._top_requested_at: datetime | None = None
        # Shared announcements store (same SQLite the amc-bot utils_cog uses)
        try:
            self._announcements_db = AnnouncementsDB()
        except Exception as e:
            log.error(f"Announcements DB init failed: {e}")
            self._announcements_db = None
        self._download_queue: asyncio.Queue = asyncio.Queue()
        self._download_worker_task: asyncio.Task | None = None
        # Push pacing state: last time a song_requests push completed + lock so
        # concurrent pushes (playlist play + player request) serialize on the gap.
        self._last_push_at: float = 0.0
        self._push_lock = asyncio.Lock()
        self._pending_tracks: dict[str, tuple[str, bytes]] = {}
        self._memory_storage = None
        self._wiki_storage = None
        self._wiki_retrieval = None
        self._wiki_index = None
        self._wiki_ingest = None
        self._wiki_lint = None
        self._wiki_exporter = None
        self._wiki_synthesizer = None
        self._wiki_pending_conversations: list[dict] = []
        self._sse_task: asyncio.Task | None = None
        # SSE chat_message sender-id cache: (player_name, message) ->
        # (backend player_id, monotonic ts). Lookup handle for matching the
        # Discord-relayed @annie line to its SSE event — NEVER a storage key.
        self._chat_sender_ids: OrderedDict[tuple[str, str], tuple[str, float]] = (
            OrderedDict()
        )

    async def cog_load(self):
        self.post_gazette_task.start()
        self.update_jingles.start()
        self.sync_event_jingles.start()
        self.update_news.start()
        self.update_current_song_embed.start()
        self.auto_queue_trending.start()
        self.refresh_activity.start()
        self.proactive_song_offers.start()

        # One-time seed of the airtime log from queued-track history so the
        # Top 10 Played panel is not empty on first deploy. Must run on this
        # thread: the sqlite connection is thread-bound (sqlite-utils default).
        try:
            seeded = self.db.backfill_song_plays()
            if seeded:
                log.info(f"Song play log seeded with {seeded} historical plays")
        except Exception as e:
            log.warning(f"Song play log backfill failed: {e}")

        # Start the download worker
        self._download_worker_task = asyncio.create_task(self._download_worker())

        # Register persistent view for the radio embed like button
        self._now_playing_view = NowPlayingView(self)
        self.bot.add_view(self._now_playing_view)

        # Initialize long-term memory storage
        try:
            self._memory_storage = MemoryStorage()
            log.info(f"Memory storage initialized at {self._memory_storage.db_path}")
        except Exception as e:
            log.error(f"Failed to initialize memory storage: {e}")
            self._memory_storage = None

        # Initialize wiki storage and retrieval
        try:
            self._wiki_storage = WikiStorage()
            log.info(f"Wiki storage initialized at {self._wiki_storage.db_path}")
        except Exception as e:
            log.error(f"Failed to initialize wiki storage: {e}")
            self._wiki_storage = None

        try:
            self._wiki_retrieval = WikiRetrieval()
            log.info("Wiki FTS5 retrieval initialized")
        except Exception as e:
            log.warning(
                f"Wiki retrieval (FTS5) not available, wiki search disabled: {e}"
            )
            self._wiki_retrieval = None

        if self._wiki_storage:
            try:
                self._wiki_index = WikiIndex(self._wiki_storage)
                log.info("Wiki index initialized")
            except Exception as e:
                log.warning(f"Wiki index initialization failed: {e}")
                self._wiki_index = None

        if self._wiki_storage and self._wiki_retrieval:
            try:
                self._wiki_ingest = WikiIngest(self._wiki_storage, self._wiki_retrieval)
                log.info("Wiki ingest initialized")
            except Exception as e:
                log.warning(f"Wiki ingest initialization failed: {e}")
                self._wiki_ingest = None

            try:
                self._wiki_lint = WikiLint(self._wiki_storage, self._wiki_retrieval)
                log.info("Wiki lint initialized")
            except Exception as e:
                log.warning(f"Wiki lint initialization failed: {e}")
                self._wiki_lint = None

        if self._wiki_storage:
            try:
                self._wiki_exporter = WikiExporter(self._wiki_storage, self._wiki_index)
                log.info("Wiki exporter initialized")
            except Exception as e:
                log.warning(f"Wiki exporter initialization failed: {e}")
                self._wiki_exporter = None

        if self._wiki_storage and self._wiki_retrieval:
            try:
                self._wiki_synthesizer = WikiSynthesizer(
                    storage=self._wiki_storage,
                    retrieval=self._wiki_retrieval,
                    llm_client=self.openai_client_openrouter,
                    model=DEFAULT_AI_MODEL,
                )
                log.info("Wiki synthesizer initialized")
            except Exception as e:
                log.warning(f"Wiki synthesizer initialization failed: {e}")
                self._wiki_synthesizer = None

        # Start wiki background tasks
        self.wiki_background_ingest.start()
        self.wiki_daily_lint.start()
        self.wiki_daily_export.start()
        self.wiki_weekly_synthesis.start()

        # Idle-chitchat watcher DISABLED (user request: "Stop the chit chat").
        # Annie only speaks when spoken to. Loop + gate remain in the code so
        # this is a one-line re-enable.
        # self.annie_idle_chitchat.start()

        # Start backend SSE event listener (forwards events into the wiki)
        self._sse_task = asyncio.create_task(self._listen_backend_events())

        # Ensure cache directory exists
        Path(SONG_CACHE_PATH).mkdir(parents=True, exist_ok=True)

        # Clean up legacy request files (one-time migration)
        self._cleanup_legacy_requests()

    async def cog_unload(self):
        self.post_gazette_task.cancel()
        self.update_jingles.cancel()
        self.sync_event_jingles.cancel()
        self.update_news.cancel()
        self.update_current_song_embed.cancel()
        self.auto_queue_trending.cancel()
        self.refresh_activity.cancel()
        self.proactive_song_offers.cancel()
        self.wiki_background_ingest.cancel()
        self.wiki_daily_lint.cancel()
        self.wiki_daily_export.cancel()
        self.wiki_weekly_synthesis.cancel()
        if self._sse_task:
            self._sse_task.cancel()
        if self._download_worker_task:
            self._download_worker_task.cancel()

    # --- Download Worker ---

    async def _download_worker(self):
        """Background worker that processes download jobs one at a time."""
        while True:
            query, future = await self._download_queue.get()
            try:
                result = await self._get_or_download(query)
                if not future.cancelled():
                    future.set_result(result)
            except Exception as e:
                if not future.cancelled():
                    future.set_exception(e)
            finally:
                self._download_queue.task_done()

    # --- Helpers ---

    async def _fetch_forum_knowledge(self) -> tuple[dict[str, str], str]:
        """Load knowledge from the forum channel, chunked per message.

        Returns:
            (knowledge_topics, knowledge_index) where topics is a dict mapping
            "Thread Name > Subtopic" to message content, and index is a compact
            topic list for embedding in prompts.
        """
        from amc_peripheral.radio.game_knowledge import _extract_heading

        forum_channel = self.bot.get_channel(KNOWLEDGE_FORUM_CHANNEL_ID)
        if forum_channel is None:
            log.warning(
                f"Knowledge forum channel {KNOWLEDGE_FORUM_CHANNEL_ID} not found. "
                "Knowledge base will be empty."
            )
            return {}, ""

        if not isinstance(forum_channel, discord.ForumChannel):
            log.warning(
                f"Channel {KNOWLEDGE_FORUM_CHANNEL_ID} is not a ForumChannel, "
                f"it is a {type(forum_channel).__name__}"
            )
            return {}, ""

        topics: dict[str, str] = {}

        # Fetch active + archived threads
        threads = list(forum_channel.threads)
        async for archived in forum_channel.archived_threads(limit=None):
            threads.append(archived)

        for thread in threads:
            async for msg in thread.history(oldest_first=True):
                content = msg.content.strip()
                if not content and not msg.attachments:
                    continue

                # Include text attachments in the content
                for attachment in msg.attachments:
                    if attachment.filename.lower().endswith(".txt"):
                        try:
                            text = (await attachment.read()).decode("utf-8")
                            content += f"\n\n--- {attachment.filename} ---\n{text}"
                        except Exception:
                            pass

                if not content.strip():
                    continue

                heading = _extract_heading(content)
                key = f"{thread.name} > {heading}"

                # Deduplicate keys by appending a counter
                if key in topics:
                    i = 2
                    while f"{key} ({i})" in topics:
                        i += 1
                    key = f"{key} ({i})"

                topics[key] = content

        # Build compact index for prompts
        if topics:
            topic_list = "\n".join(f"- {name}" for name in topics)
            index = (
                "Available game knowledge topics (look up details with `search_game_wiki` / `read_game_wiki_page`):\n"
                + topic_list
            )
        else:
            index = ""

        return topics, index

    async def fetch_forum_messages(
        self, forum_channel: discord.ForumChannel, include_dates=False, **history_kwargs
    ):
        acc = ""
        threads = forum_channel.threads
        if not threads:
            log.info("No active threads found in this forum channel.")
            return

        for thread in threads:
            if after := history_kwargs.get("after"):
                if thread.created_at < after:
                    continue

            if include_dates:
                # pyrefly: ignore [missing-attribute]
                acc += f"## {thread.created_at.astimezone(self.local_tz).strftime('A, %Y-%m-%d %H:%M')}: {thread.name}\n"
            else:
                acc += f"## {thread.name}\n"

            async for message in thread.history(**history_kwargs):
                acc += f"{message.content}\n\n"
                for attachment in message.attachments:
                    file_bytes = await attachment.read()
                    try:
                        text_content = file_bytes.decode("utf-8")
                        acc += f"{text_content}\n\n"
                    except Exception:
                        log.error(f"Failed to decode {attachment.filename}")
        return acc

    async def fetch_news_context(self, hours=12):
        now = datetime.now(self.local_tz)

        knowledge = self._wiki_index.get_index() if self._wiki_index else ""
        system_message = """\
You are a helpful bot in Motor Town, an open world driving game, specifically in a dedicated server named "ASEAN Motor Club".
Use the following information about the game to answer queries. If a user asks a question outside the scope of your knowlege, refer them to the discord channel and other players in the game."""
        system_message = system_message + knowledge

        discord_messages = []
        gen_channel = self.bot.get_channel(GENERAL_CHANNEL_ID)
        if gen_channel:
            async for m in gen_channel.history(
                after=datetime.now() - timedelta(hours=hours), oldest_first=True
            ):
                if not m.author.bot:
                    # pyrefly: ignore [bad-argument-type]
                    discord_messages.append(f"@{m.author.display_name}: {m.content}")

        game_messages = []
        game_chat = self.bot.get_channel(GAME_CHAT_CHANNEL_ID)
        if game_chat:
            async for m in game_chat.history(
                after=datetime.now() - timedelta(hours=hours), oldest_first=True
            ):
                # pyrefly: ignore [bad-argument-type]
                game_messages.append(f"{m.content}")

        if self.bot.guilds:
            events = self.bot.guilds[0].scheduled_events
            events_str = "\n\n".join(
                [
                    f"## {event.name}\nDate/Time:{event.start_time.replace(tzinfo=ZoneInfo('UTC')).astimezone(self.local_tz).strftime('%A, %Y-%m-%d %H:%M')}\nLocation: {event.location}\n{event.description}"
                    for event in events
                    if event.start_time > datetime.now(tz=timezone.utc)
                ]
            )
        else:
            events_str = ""

        editorial_channel = self.bot.get_channel(EDITORIAL_CHANNEL_ID)
        if editorial_channel:
            editorial = (
                await self.fetch_forum_messages(
                    editorial_channel,
                    after=datetime.now(tz=timezone.utc) - timedelta(days=1),
                    include_dates=True,
                )
                or ""
            )
        else:
            editorial = ""

        return [
            {"role": "system", "content": system_message},
            {"role": "user", "content": "# Editorial columns:\n" + editorial},
            {"role": "user", "content": "# Upcoming events:\n\n" + events_str},
            {
                "role": "user",
                "content": f"# Discord messages (last {hours} hours):\n"
                + "\n".join(discord_messages),
            },
            {
                "role": "user",
                "content": f"# In game messages (last {hours} hours):\n"
                + "\n".join(game_messages),
            },
            {
                "role": "user",
                "content": f"""# Context
The current date (in Bangkok GMT+7 timezone) is: {now.strftime("%A, %Y-%m-%d %H:%M")}
""",
            },
        ]

    async def generate_jingles_gen(self):
        context = await self.fetch_news_context()
        messages = [
            *context,
            {
                "role": "user",
                "content": f"""\
You are DJ Annie, working for a parody radio news section ("ASEAN Motor Club Minute").
Your output will be fed directly to TTS, so only include spoken words, as if it were transcribed from a live recording. Do not include any sound effect cues, stage directions, or speaker labels—just the natural spoken words.
{TTS_SCRIPT_MARKUP_INSTRUCTIONS}

### Task
Write 6 different humorous scripts for short sections between songs, like those by DJ Kara on GTA 5's Radio Mirror Park.
Do not make up the name of the previous or next songs, as they are unknown.
""",
            },
        ]

        # Retry once if the LLM returns plain text instead of valid JSON
        jingles = []
        max_attempts = 2
        for attempt in range(1, max_attempts + 1):
            try:
                # Add explicit JSON instructions to the last message
                messages_with_instructions = messages[:-1] + [
                    {
                        "role": "user",
                        "content": messages[-1]["content"]
                        + "\n\nIMPORTANT: Return your response as a raw JSON object with a single 'scripts' key containing a list of strings. Do not include markdown codeblocks.",
                    }
                ]
                completion = (
                    await self.openai_client_openrouter.chat.completions.create(
                        model=DEFAULT_AI_MODEL,
                        # pyrefly: ignore [bad-argument-type]
                        messages=messages_with_instructions,
                    )
                )

                if not completion.choices:
                    raise ValueError("No choices returned from LLM")

                content = completion.choices[0].message.content
                if not content:
                    raise ValueError("Empty content from LLM")

                # Clean up potential markdown wrapper
                content = content.strip()
                if content.startswith("```json"):
                    content = content.split("```json")[-1].split("```")[0].strip()
                elif content.startswith("```"):
                    content = content.split("```")[-1].split("```")[0].strip()

                import json

                data = json.loads(content)
                jingles = data.get("scripts", [])

                if not jingles or not isinstance(jingles, list):
                    raise ValueError("JSON did not contain a valid 'scripts' list")

                break
            except Exception as exc:
                log.warning(
                    f"generate_jingles_gen: parse failed "
                    f"(attempt {attempt}/{max_attempts}): {exc}"
                )
                if attempt < max_attempts:
                    continue
                log.error(
                    "generate_jingles_gen: all retries exhausted, skipping this cycle."
                )
                return

        for jingle in jingles[:6]:
            try:
                audio_bytes = await asyncio.to_thread(
                    tts_dispatch, discord.utils.remove_markdown(jingle), use_markup=True
                )
                yield (jingle, audio_bytes)
            except Exception as exc:
                log.error(
                    f"generate_jingles_gen: TTS failed for jingle, skipping: {exc}"
                )
                continue

    async def generate_news_content(self):
        context = await self.fetch_news_context()
        # pyrefly: ignore [no-matching-overload]
        completion = await self.openai_client_openrouter.chat.completions.create(
            model=DEFAULT_AI_MODEL,
            reasoning_effort="high",
            messages=[
                *context,
                {
                    "role": "user",
                    "content": f"""\
Roleplay as DJ Annie, the host of Radio ASEAN. Write a parody radio news section ("ASEAN Motor Club Minute") about anything interesting happening recently in the ASEAN Motor Club community, based on the recent chat messages on discord and in the game.
Do not include any negativity, focus on exciting, fun, interesting, funny and lighthearted events and interactions.
Highlight upcoming or past events, if there are any.
The script should be written in a conversational style, as if the host is speaking directly to the audience.
The duration should be approximately 2-3 minutes.

{TTS_SCRIPT_MARKUP_INSTRUCTIONS}
""",
                },
            ],
        )

        if completion.choices:
            answer = completion.choices[0].message.content
            return answer
        return "Failed, please try again."

    async def generate_gazette_content(self, prompt=""):
        context = await self.fetch_news_context(hours=24)
        # pyrefly: ignore [no-matching-overload]
        completion = await self.openai_client_openrouter.chat.completions.create(
            model=DEFAULT_AI_MODEL,
            reasoning_effort="high",
            messages=[
                *context,
                {
                    "role": "user",
                    "content": f"""\
Write a script for a parody newspaper news section about anything interesting happening recently in the ASEAN Motor Club community, based on the recent chat messages on discord and in the game.
Do not include any negativity in your article, focus on exciting, fun, interesting, funny and lighthearted events and interactions, and mention the player names.
Highlight upcoming or past events, if there are any.
Only output the text of the article. Start with "Gangjung, [day of the week, date]" like a real newspaper.
{prompt}
""",
                },
            ],
        )
        if completion.choices:
            answer = completion.choices[0].message.content
            return answer
        return "Failed, please try again."

    async def generate_segment(self, topic: str) -> tuple[str, bytes]:
        """Generate a radio segment transcript and audio for a given topic."""
        now = datetime.now(self.local_tz)

        system_message = f"""You are DJ Annie, a charismatic host for Radio ASEAN in Motor Town.

{self._wiki_index.get_index() if self._wiki_index else ""}

If the topic is game-related, look up accurate facts with `search_game_wiki` / `read_game_wiki_page` before writing the script."""

        tools = self._get_segment_tools()

        messages = [
            {"role": "system", "content": system_message},
            {
                "role": "user",
                "content": f"Current time: {now.strftime('%A, %Y-%m-%d %H:%M')} (Bangkok/GMT+7)",
            },
            {
                "role": "user",
                "content": f"""Create a short radio segment (~30 seconds when read aloud) for DJ Annie to say between songs.

Topic: {topic}

{TTS_SCRIPT_MARKUP_INSTRUCTIONS}

CRITICAL: Do NOT use markdown formatting (asterisks, underscores, hashes, etc.) - they cannot be read by TTS.
Output only the spoken words, as if transcribed from a live recording.""",
            },
        ]

        # Use agentic loop for tool support
        transcript = await self._call_llm_with_tools_internal(messages, tools)

        # Remove any remaining markdown for safety
        clean_transcript = discord.utils.remove_markdown(transcript)

        # Generate TTS audio
        audio_bytes = await asyncio.to_thread(
            tts_dispatch, clean_transcript, use_markup=True
        )

        return clean_transcript, audio_bytes

    async def generate_track(
        self, topic: str, duration_hint: str = "1-2 minutes"
    ) -> tuple[str, bytes]:
        """Generate a long-form TTS audio track for a given topic."""
        now = datetime.now(self.local_tz)

        system_message = f"""You are DJ Annie, a charismatic host for Radio ASEAN in Motor Town.

{self._wiki_index.get_index() if self._wiki_index else ""}

If the topic is game-related, look up accurate facts with `search_game_wiki` / `read_game_wiki_page` before writing the script."""

        tools = self._get_segment_tools()

        messages = [
            {"role": "system", "content": system_message},
            {
                "role": "user",
                "content": f"Current time: {now.strftime('%A, %Y-%m-%d %H:%M')} (Bangkok/GMT+7)",
            },
            {
                "role": "user",
                "content": f"""Create a radio track script for DJ Annie to record. The track should be approximately {duration_hint} long when read aloud.

Topic: {topic}

{TTS_SCRIPT_MARKUP_INSTRUCTIONS}

CRITICAL: Do NOT use markdown formatting (asterisks, underscores, hashes, etc.) - they cannot be read by TTS.
Output only the spoken words, as if transcribed from a live recording.
Make it engaging, fun, and in Annie's signature style — witty, warm, and entertaining.""",
            },
        ]

        transcript = await self._call_llm_with_tools_internal(messages, tools)
        clean_transcript = discord.utils.remove_markdown(transcript)

        audio_bytes = await asyncio.to_thread(
            tts_dispatch, clean_transcript, use_markup=True
        )

        return clean_transcript, audio_bytes

    async def generate_talkshow(
        self, topic: str, duration_hint: str = "1-2 minutes"
    ) -> tuple[str, bytes]:
        """Generate a multi-speaker talkshow segment using Gemini TTS."""
        now = datetime.now(self.local_tz)

        system_message = f"""You are a scriptwriter for Radio ASEAN in Motor Town.

{self._wiki_index.get_index() if self._wiki_index else ""}

If the topic is game-related, look up accurate facts with `search_game_wiki` / `read_game_wiki_page` before writing the script."""

        tools = self._get_segment_tools()

        messages = [
            {"role": "system", "content": system_message},
            {
                "role": "user",
                "content": f"Current time: {now.strftime('%A, %Y-%m-%d %H:%M')} (Bangkok/GMT+7)",
            },
            {
                "role": "user",
                "content": f"""Write a multi-speaker radio talkshow script for Radio ASEAN. The segment should be approximately {duration_hint} long when read aloud.

Topic: {topic}

The script is a conversation between exactly TWO speakers. Use exactly these speaker names:
- "Host" — the main radio host, DJ Annie, friendly and easygoing
- "Guest" — a guest speaker or co-host with their own personality
Do NOT add a Caller or any third speaker — the TTS system only supports two speakers.

{GEMINI_TTS_MARKUP_INSTRUCTIONS}

CRITICAL:
- Do NOT use markdown formatting (asterisks, underscores, hashes, etc.) — they cannot be read by TTS.
- Output ONLY the dialogue lines. No stage directions, sound effects, or narration.
- Write dialogue that sounds like a real, relaxed conversation between people — not a scripted performance.
- Avoid over-the-top excitement, exaggerated reactions, or theatrical delivery. Keep the energy natural and grounded.
- Speakers can agree, disagree, think out loud, or trail off — just like real people talking.
- A little humor is fine, but it should come naturally from the topic, not forced punchlines.
- Use inline markup tags like [laughing], [sigh], [uhm], [whispering], [short pause] etc. where a real person would naturally react. Don't overuse them — most lines need no tags.""",
            },
        ]

        # Use agentic loop for tool support, then parse structured output
        raw_script = await self._call_llm_with_tools_internal(messages, tools)

        # Second pass: parse the raw script into structured turns
        parse_completion = (
            await self.openai_client_openrouter.beta.chat.completions.parse(
                model=DEFAULT_AI_MODEL,
                response_format=TalkshowScript,
                messages=[
                    {
                        "role": "user",
                        "content": f"""Parse the following radio talkshow script into structured speaker turns.
Each turn has a "speaker" (one of: Host, Guest) and "text" (the spoken words).
Preserve the exact words but remove any speaker labels or colons from the text.

Also identify each unique speaker and assign a gender ("male" or "female") that fits
the scenario. The Host is always female. Choose a gender for Guest that makes sense
for the topic being discussed.

Script:
{raw_script}""",
                    },
                ],
            )
        )

        if (
            not parse_completion.choices
            or not parse_completion.choices[0].message.parsed
        ):
            raise Exception("Failed to parse talkshow script into structured turns.")

        script = parse_completion.choices[0].message.parsed

        # Build turns for TTS
        turns = [(turn.text, turn.speaker) for turn in script.turns]

        # Enforce max 2 speakers (Gemini TTS multi-speaker only supports 2)
        speakers_in_turns = {speaker for _, speaker in turns}
        if len(speakers_in_turns) > 2:
            # Keep Host + the first non-Host speaker; drop turns from others
            keep = {"Host"}
            for _, speaker in turns:
                if speaker != "Host":
                    keep.add(speaker)
                    break
            log.warning(
                "Talkshow script has %d speakers; dropping extras (Gemini TTS "
                "supports max 2). Keeping: %s",
                len(speakers_in_turns),
                keep,
            )
            turns = [(text, sp) for text, sp in turns if sp in keep]
            speakers_in_turns = keep

        # Build speaker_voices dynamically based on LLM gender casting
        # Only include speakers actually present in turns (not all of script.speakers)
        # Track used voices so no two speakers share the same voice
        speaker_voices = {}
        used_voices = set()
        if script.speakers:
            # Build a lookup from speaker name to gender
            speaker_gender = {s.name: s.gender for s in script.speakers}
            # Always assign Host first
            if "Host" in speakers_in_turns:
                speaker_voices["Host"] = ANNIE_VOICE
                used_voices.add(ANNIE_VOICE)
            # Assign remaining speakers
            for speaker_name in sorted(speakers_in_turns - {"Host"}):
                gender = speaker_gender.get(speaker_name, "male")
                pool = GUEST_VOICES_FEMALE if gender == "female" else GUEST_VOICES_MALE
                available = [v for v in pool if v not in used_voices]
                if not available:
                    available = pool  # fallback if we exhaust the pool
                voice = random.choice(available)
                speaker_voices[speaker_name] = voice
                used_voices.add(voice)
        else:
            # Fallback if LLM didn't return speaker metadata
            speaker_voices = {
                alias: voice
                for alias, voice in DEFAULT_TALKSHOW_VOICES.items()
                if alias in speakers_in_turns
            }

        # Build readable transcript (from original script turns, not filtered turns)
        transcript = "\n".join(
            f"**{turn.speaker}:** {turn.text}" for turn in script.turns
        )

        # Generate multi-speaker audio (always Google-based Gemini TTS)
        log.info(
            "Generating talkshow audio: %d turns, speakers=%s, voices=%s",
            len(turns),
            speakers_in_turns,
            speaker_voices,
        )
        audio_bytes = await asyncio.to_thread(
            tts_multi_dispatch,
            turns,
            speaker_voices,
            prompt="Say this as a calm, natural conversation between radio hosts. Relaxed pacing, no exaggerated excitement or overly dramatic delivery.",
            voice_language_code="en-GB",
        )

        return transcript, audio_bytes

    async def _call_llm_with_tools_internal(self, messages: list, tools: list) -> str:
        """Simple agentic loop for LLM with tools. Returns final text response."""
        max_iterations = 5

        for _ in range(max_iterations):
            # pyrefly: ignore [no-matching-overload]
            completion = await self.openai_client_openrouter.chat.completions.create(
                model=DEFAULT_AI_MODEL,
                reasoning_effort="medium",
                messages=messages,
                tools=tools if tools else None,
                tool_choice="auto" if tools else None,
            )

            response = completion.choices[0].message if completion.choices else None
            if not response:
                return "Failed to generate segment."

            if not response.tool_calls:
                return response.content or ""

            messages.append(response)

            for tool_call in response.tool_calls:
                result = await self._execute_segment_tool(
                    tool_call.function.name, json.loads(tool_call.function.arguments)
                )
                messages.append(
                    {
                        "tool_call_id": tool_call.id,
                        "role": "tool",
                        "name": tool_call.function.name,
                        "content": result,
                    }
                )

        return "Failed to complete segment generation."

    def _get_segment_tools(self) -> list:
        """Tool definitions for segment/track/talkshow generation."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "query_amc_database",
                    "description": (
                        "Query the AMC backend database (PostgreSQL) with SQL. "
                        "Use this for PLAYER and SERVER OPERATIONS data only: "
                        "players, player deliveries/jobs, delivery points, "
                        "subsidies, server commands, events. Do NOT use this "
                        "for game knowledge (vehicle specs, cargo specs, "
                        "parts, game mechanics) — the backend database has NO "
                        "game data tables. For game facts use the "
                        "search_wiki/read_wiki_page tools instead (they cover "
                        "both Annie's community wiki and the game wiki). "
                        "Supports SELECT with GROUP BY, ORDER BY, JOINs, "
                        "aggregates. Results are limited to 100 rows. "
                        "Database is read-only."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"sql": {"type": "string"}},
                        "required": ["sql"],
                    },
                },
            },
        ]

    async def _execute_segment_tool(self, name: str, args: dict) -> str:
        """Execute tools for segment generation."""
        if name == "query_amc_database":
            from amc_peripheral.bot import backend_db

            result = backend_db.execute_query(args.get("sql", ""))
            if "error" in result:
                return f"Query error: {result['error']}"
            return json.dumps(result.get("results", []), indent=2)

        return f"Unknown tool: {name}"

    # --- Annie Agentic Chat ---

    def _get_annie_tools(self):
        """Tool definitions for Annie's agentic chat."""
        return [
            {
                "type": "function",
                "function": {
                    "name": "send_message",
                    "description": "Send an interim message to the listener BEFORE your final "
                    "answer — e.g. 'one sec, let me look that up' or 'checking "
                    "the game knowledge, hold on'. When answering needs tool "
                    "calls (especially search_game_wiki/"
                    "read_game_wiki_page, which can take a "
                    "while), call send_message FIRST, in the same turn as "
                    "those tool calls, so the listener isn't left waiting in "
                    "silence. Call it at most ONCE per reply. Do NOT use it "
                    "for the answer itself: your final reply is delivered "
                    "automatically without any tool call. Keep it short and "
                    "in character, one sentence.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "message": {
                                "type": "string",
                                "description": "The short interim message to show the listener, "
                                "e.g. 'let me check the wiki for that'",
                            }
                        },
                        "required": ["message"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_and_queue_song",
                    "description": "Search for a song on YouTube and queue it on the radio. The download happens in the background and may take a moment. Accepts a song name, artist, or YouTube URL.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Song name, artist, or YouTube URL",
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_currently_playing",
                    "description": "Get the song currently playing on the radio.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_recent_requests",
                    "description": "Get recently requested songs.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "integer",
                                "description": "Number of requests to fetch (default 10)",
                            },
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_song_stats",
                    "description": "Get like/dislike stats for songs on the radio.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_recent_news",
                    "description": "Get recent news segments that Annie has generated for the radio.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "integer",
                                "description": "Number of news items (default 5)",
                            },
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_recent_jingles",
                    "description": "Get recent jingles/radio segments that Annie has generated.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "integer",
                                "description": "Number of jingles (default 10)",
                            },
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "skip_current_track",
                    "description": "Skip the currently playing track on the radio.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "queue_trending_song",
                    "description": "Pick and queue a trending song from the charts.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_playlist",
                    "description": "Search the base radio playlist for songs by keyword. Returns matching filenames from the permanent playlist library.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Search term to match against song filenames. Leave empty to list all songs.",
                            },
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "add_to_playlist",
                    "description": "Download a song and add it permanently to the base radio playlist. This adds it to the rotation library, not the request queue.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Song name, artist, or YouTube URL",
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "remove_from_playlist",
                    "description": "Remove a song from the base radio playlist by filename. Use search_playlist first to find the exact filename.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "filename": {
                                "type": "string",
                                "description": "Exact filename of the song to remove (e.g. 'Cool_Song.mp3')",
                            },
                        },
                        "required": ["filename"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "create_user_playlist",
                    "description": "Create a new empty playlist for the user.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {
                                "type": "string",
                                "description": "Name for the new playlist (e.g. 'chill vibes', 'road trip')",
                            },
                        },
                        "required": ["name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "add_to_user_playlist",
                    "description": "Add a song to one of the user's playlists. The song is stored as a search query/URL for later playback.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "playlist_name": {
                                "type": "string",
                                "description": "Name of the playlist to add to",
                            },
                            "song_query": {
                                "type": "string",
                                "description": "Song name, artist, or YouTube URL",
                            },
                        },
                        "required": ["playlist_name", "song_query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "view_user_playlist",
                    "description": "View all songs in one of the user's playlists.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "playlist_name": {
                                "type": "string",
                                "description": "Name of the playlist to view",
                            },
                        },
                        "required": ["playlist_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_user_playlists",
                    "description": "List all playlists belonging to the user.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "play_user_playlist",
                    "description": "Queue all songs from one of the user's playlists on the radio. Songs are downloaded and queued one by one. Max 10 songs per play.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "playlist_name": {
                                "type": "string",
                                "description": "Name of the playlist to play",
                            },
                        },
                        "required": ["playlist_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "elevate_to_playlist",
                    "description": "Promote a song to the permanent base radio playlist. The song will be downloaded (or fetched from cache) and added to the main rotation. DJ use only.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "song_query": {
                                "type": "string",
                                "description": "Song name, artist, or YouTube URL to add to the base playlist",
                            },
                        },
                        "required": ["song_query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "like_song",
                    "description": "Like the currently playing song on the radio on behalf of the listener.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_top_liked_songs",
                    "description": "Get the most liked songs on the radio, ranked by number of likes.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "integer",
                                "description": "Number of songs to return (default 10)",
                            },
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "generate_radio_track",
                    "description": "Generate a custom TTS audio track on a given topic. The track is generated by DJ Annie and automatically added to the playlist queue. Use this when a user asks to create a new audio segment or talk track.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "topic": {
                                "type": "string",
                                "description": "The topic or prompt for the audio track",
                            },
                            "duration": {
                                "type": "string",
                                "description": "Approximate spoken duration (e.g. '1-2 minutes', '30 seconds'). Default: '1-2 minutes'",
                            },
                        },
                        "required": ["topic"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "generate_talkshow_segment",
                    "description": "Generate a two-speaker radio talkshow segment on a given topic, featuring a Host (DJ Annie) and a Guest. Uses two AI voices for a natural conversation feel. Great for answering listener questions as a fun talk-show discussion or creating a banter segment between hosts. The segment is automatically added to the playlist after generation.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "topic": {
                                "type": "string",
                                "description": "The topic or question for the talkshow segment",
                            },
                            "duration": {
                                "type": "string",
                                "description": "Approximate spoken duration (e.g. '1-2 minutes', '30 seconds'). Default: '1-2 minutes'",
                            },
                        },
                        "required": ["topic"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_game_wiki",
                    "description": (
                        "Full-text search over the curated GAME wiki (Motor "
                        "Town vehicles, cargo, parts, delivery points, cargo "
                        "spaces/types). Use this for any game-fact lookup — "
                        "it returns matching pages with category + slug, then "
                        "use read_game_wiki_page for full specs. If nothing "
                        "matches, retry with a shorter or different phrasing."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Search term (e.g. 'Vamos', 'steel coil', 'air city')",
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "read_game_wiki_page",
                    "description": (
                        "Read a full curated GAME wiki page by category + "
                        "slug (from search_game_wiki results). Returns the "
                        "intro, info fields, and all spec sections "
                        "(Specifications, Capabilities, Default Parts, "
                        "Production, Installable). This is the authoritative "
                        "source for game facts — always verify vehicle/cargo "
                        "details here instead of guessing."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "category": {
                                "type": "string",
                                "description": "Page category from search results (e.g. 'vehicle', 'cargo', 'part', 'delivery_point')",
                            },
                            "slug": {
                                "type": "string",
                                "description": "Page slug from search results (e.g. 'vamos3', 'air_city')",
                            },
                        },
                        "required": ["category", "slug"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "query_amc_database",
                    "description": (
                        "Query the AMC backend database (PostgreSQL) with SQL. "
                        "Use this for PLAYER and SERVER OPERATIONS data only: "
                        "players, deliveries and delivery jobs, delivery points, "
                        "subsidies, teams, events. Do NOT use this for game "
                        "knowledge (vehicle specs, cargo specs, parts, game "
                        "mechanics) — the backend database has NO game data "
                        "tables; use search_game_wiki/read_game_wiki_page for "
                        "those. Supports SELECT with GROUP BY, ORDER BY, JOINs, "
                        "aggregates. Results are limited to 100 rows. "
                        "Database is read-only."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {"sql": {"type": "string"}},
                        "required": ["sql"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_online_players",
                    "description": (
                        "Get the list of players currently online in the game "
                        "server right now (live from the game API, not the "
                        "database). Use this to see who's around before "
                        "addressing anyone, or when asked who is online."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "voice_reply_on_radio",
                    "description": "Speak a message on the radio via TTS. The audio will be overlaid on top of the current music, ducking its volume. Use this to reply to listeners on-air. The system will wait if a talking segment is playing to avoid overlap. Use sparingly for fun interactions.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "message": {
                                "type": "string",
                                "description": "The message to speak on the radio. Should be conversational and in Annie's voice.",
                            },
                        },
                        "required": ["message"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "read_wiki_page",
                    "description": "Read a wiki page by title or slug. Use this to recall detailed information about a player, vehicle, location, concept, or event from Annie's personal wiki.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "title_or_slug": {
                                "type": "string",
                                "description": "The page title or slug to read (e.g. 'player:freemanlatif', 'vehicle:Gosan_G7', 'concept:steel-coil-curse')",
                            },
                        },
                        "required": ["title_or_slug"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_wiki",
                    "description": "Search Annie's wiki for pages semantically related to a query. Returns the most relevant pages with summaries.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "The search query",
                            },
                            "n_results": {
                                "type": "integer",
                                "description": "Number of results to return (default 3, max 5)",
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_wiki_pages",
                    "description": "List wiki pages by category or with a keyword filter. Use this to browse what Annie knows about.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "category": {
                                "type": "string",
                                "description": "Optional category filter (e.g. 'player', 'vehicle', 'concept', 'event')",
                            },
                            "keyword": {
                                "type": "string",
                                "description": "Optional keyword to filter titles/content",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Max pages to return (default 10)",
                            },
                        },
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "write_wiki_page",
                    "description": "Create or update a wiki page. Use this when Annie learns something new and notable that should be remembered long-term. The page will be indexed for future retrieval.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "title": {
                                "type": "string",
                                "description": "Page title (e.g. 'player:freemanlatif', 'concept:steel-coil-curse')",
                            },
                            "category": {
                                "type": "string",
                                "description": "Page category (e.g. 'player', 'vehicle', 'location', 'concept', 'event', 'relationship', 'song')",
                            },
                            "content": {
                                "type": "string",
                                "description": "The page content",
                            },
                            "summary": {
                                "type": "string",
                                "description": "A brief summary of the page",
                            },
                        },
                        "required": ["title", "category", "content"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "add_wiki_link",
                    "description": "Create a cross-reference link between two wiki pages. This helps Annie navigate her knowledge graph.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "from_page": {
                                "type": "string",
                                "description": "Title or slug of the source page",
                            },
                            "to_page": {
                                "type": "string",
                                "description": "Title or slug of the target page",
                            },
                            "link_type": {
                                "type": "string",
                                "description": "Type of link (default: 'mentions')",
                            },
                        },
                        "required": ["from_page", "to_page"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_wiki_summary",
                    "description": "Get a brief summary of the wiki contents — total pages, categories, and recent updates. Useful for understanding the current state of Annie's knowledge base.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_my_wiki_profile",
                    "description": "Get the wiki profile page for the current speaker (the player Annie is chatting with right now). Use this when someone asks 'what do you know about me?', 'show me my profile', or 'do you remember me?'. Takes no arguments — Annie injects the correct player_id automatically.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_announcements",
                    "description": "List the in-game announcement rotation (the regular server-wide chat notices). Shows each entry's id, enabled state and text. Admin only.",
                    "parameters": {"type": "object", "properties": {}, "required": []},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "add_announcement",
                    "description": "Add a new text to the in-game announcement rotation AND fire it once immediately as a server-wide chat notice. Plain text only: NO markdown, NO emoji (the game client strips/breaks both). Keep it short (fits a chat line). Admin only.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "text": {"type": "string", "description": "The announcement text, plain in-game chat style"},
                        },
                        "required": ["text"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "remove_announcement",
                    "description": "Delete an announcement from the rotation by id (get ids from list_announcements). Admin only.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "announcement_id": {"type": "integer", "description": "The id of the announcement to delete"},
                        },
                        "required": ["announcement_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "toggle_announcement",
                    "description": "Enable or disable an announcement without deleting it (it stays in the list). Admin only.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "announcement_id": {"type": "integer", "description": "The id of the announcement"},
                            "enabled": {"type": "boolean", "description": "True to enable, False to disable"},
                        },
                        "required": ["announcement_id", "enabled"],
                    },
                },
            },
        ]

    # --- TTS Voice-Over Insertion ---

    async def _insert_tts_on_radio(self, text: str) -> bool:
        """Generate TTS audio and insert it on the radio via the announcements queue.

        Returns True on success, False on failure.
        """
        # Generate TTS audio
        try:
            audio_bytes = await asyncio.to_thread(
                tts_dispatch, discord.utils.remove_markdown(text), use_markup=True
            )
        except Exception as e:
            log.error(f"TTS generation failed: {e}")
            return False

        # Write to a temp file in the radio tmp dir so Liquidsoap can access it
        try:
            os.makedirs(RADIO_TMP_PATH, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                suffix=".mp3", prefix="voice_", dir=RADIO_TMP_PATH
            )
            with os.fdopen(fd, "wb") as f:
                f.write(audio_bytes)
            os.chmod(tmp_path, 0o644)  # Liquidsoap runs as a different user
        except Exception as e:
            log.error(f"Failed to write TTS temp file: {e}")
            return False

        # Push to announcements queue (smooth_add overlay ducks the music)
        success = await self.lq.push_announcement(self.bot.http_session, tmp_path)
        if success:
            # Wait for the audio to actually reach listeners (streaming buffer delay)
            await asyncio.sleep(10)
        # Clean up temp file (deferred on success, immediate on failure)
        self.bot.loop.create_task(
            self._deferred_cleanup(tmp_path, delay=60 if success else 0)
        )
        return success

    async def _deferred_cleanup(self, path: str, delay: int = 1800):
        """Delete a temp audio file after a delay, giving Liquidsoap time to consume it."""
        try:
            await asyncio.sleep(delay)
            os.unlink(path)
            log.debug(f"Cleaned up temp audio file: {path}")
        except OSError:
            pass

    async def _requester_is_admin(self, requester: str, player_id: str | None) -> bool:
        """Check whether the current speaker holds Discord admin rights.

        The request may come from Discord (@mention, requester = display name +
        author id handled by callers) or in-game chat (requester = in-game
        name). Resolve to a guild member by display_name, then require the
        ADMIN_ROLE_ID role or guild administrator permission. Falls back to
        False when the name can't be resolved — in-game-only nicknames that
        don't match any Discord member are NOT admins by default.
        """
        guild = self.bot.get_guild(GUILD_ID)
        if not guild:
            return False
        member = None
        # player_id equals the Discord user id when the speaker is a Discord
        # user; otherwise try an in-game name -> member display_name match.
        if player_id:
            try:
                member = guild.get_member(int(player_id))
            except (ValueError, TypeError):
                member = None
        if member is None:
            lowered = (requester or "").lower()
            member = next(
                (m for m in guild.members if m.display_name.lower() == lowered),
                None,
            )
        if member is None:
            return False
        if getattr(member, "guild_permissions", None) and member.guild_permissions.administrator:
            return True
        return any(r.id == ADMIN_ROLE_ID for r in getattr(member, "roles", []))

    def _resolve_owner_id(self, requester: str) -> str | None:
        """Resolve a requester to a numeric Discord owner id when possible.

        A requester is either already a numeric Discord id (Discord path) or
        an in-game display name. In-game names are matched against guild
        member display_names (same fallback as _requester_is_admin) so a
        playlist created in-game by a Discord member is OWNED by their
        Discord id — not a stale display-name string.
        """
        if (requester or "").isdigit():
            return requester
        guild = self.bot.get_guild(GUILD_ID)
        if not guild:
            return None
        lowered = (requester or "").lower()
        member = next(
            (m for m in guild.members if m.display_name.lower() == lowered),
            None,
        )
        return str(member.id) if member else None

    async def _execute_annie_tool(
        self,
        name: str,
        args: dict,
        requester: str,
        notify_fn,
        bypass_throttling: bool = False,
        player_id: Optional[str] = None,
    ) -> str:
        """Execute a tool call from Annie's agentic loop.

        `player_id` is the id of the current chat's speaker; it is threaded
        from the handler through `_call_annie_llm` so `get_my_wiki_profile`
        always sees the correct player even when multiple chats run
        concurrently. Do NOT stash it on `self` — that would race across
        concurrent chat handlers.
        """
        try:
            if name == "search_and_queue_song":
                query = args.get("query", "")
                # Validate before dispatching — catches blacklist, throttling
                try:
                    self._validate_song_request(
                        query, requester, bypass_throttling=bypass_throttling
                    )
                except Exception as e:
                    return f"Song rejected: {e}"
                # Content screening is now done in request_song() using
                # resolved YouTube metadata (title + artist) instead of
                # the raw user query.
                self.bot.loop.create_task(
                    self._fire_and_forget_queue(
                        query, requester, notify_fn, bypass_throttling=bypass_throttling
                    )
                )
                return f"Download started for '{query}'. I'll notify the listener when it's ready."

            elif name == "get_currently_playing":
                current = await get_current_song(self.bot.http_session)
                return (
                    current
                    or "Nothing is playing right now, or I can't reach the radio server."
                )

            elif name == "get_recent_requests":
                limit = args.get("limit", 10)
                requests = self.db.get_top_requested_songs(limit=limit)
                if not requests:
                    return "No song requests recorded yet."
                lines = [
                    f"- {r['song_title']} (requested {r['request_count']}x)"
                    for r in requests
                ]
                return "Recent popular requests:\n" + "\n".join(lines)

            elif name == "get_song_stats":
                stats = self.db.get_all_song_stats()
                if not stats:
                    return "No song stats yet."
                lines = [
                    f"- {s['song_title']}: ❤️ {s['like_count']} | 👎 {s['dislike_count']}"
                    for s in stats[:15]
                ]
                return "Song stats:\n" + "\n".join(lines)

            elif name == "get_recent_news":
                limit = args.get("limit", 5)
                news = self.db.get_recent_news(limit=limit)
                if not news:
                    return "No news segments generated yet."
                lines = [
                    f"### {n['generated_at'][:10]}\n{n['content'][:300]}..."
                    for n in news
                ]
                return "\n\n".join(lines)

            elif name == "get_recent_jingles":
                limit = args.get("limit", 10)
                jingles = self.db.get_recent_jingles(limit=limit)
                if not jingles:
                    return "No jingles generated yet."
                lines = [
                    f"- [{j['generated_at'][:10]}] {j['script'][:100]}..."
                    for j in jingles
                ]
                return "Recent jingles:\n" + "\n".join(lines)

            elif name == "skip_current_track":
                await self.lq.skip_current_track(self.bot.http_session, "song_requests")
                return "Skipped the current track."

            elif name == "queue_trending_song":
                song_query = await self._pick_trending_song()
                self.bot.loop.create_task(
                    self._fire_and_forget_queue(
                        song_query, "DJ Annie", notify_fn, bypass_throttling=True
                    )
                )
                return "Queueing a trending song for you..."

            elif name == "search_playlist":
                return await self._tool_search_playlist(args.get("query", ""))

            elif name == "add_to_playlist":
                query = args.get("query", "")
                self.bot.loop.create_task(
                    self._fire_and_forget_playlist_add(query, notify_fn)
                )
                return f"Download started for '{query}'. I'll add it to the playlist once it's ready."

            elif name == "remove_from_playlist":
                filename = args.get("filename", "")
                return await self._tool_remove_from_playlist(filename)

            elif name == "create_user_playlist":
                playlist_name = args.get("name", "")
                try:
                    owner_id = self._resolve_owner_id(requester)
                    self.db.create_playlist(
                        discord_id=owner_id or requester, name=playlist_name
                    )
                    return f"Created playlist '{playlist_name.strip().lower()}'!"
                except Exception as e:
                    return str(e)

            elif name == "add_to_user_playlist":
                playlist_name = args.get("playlist_name", "")
                song_query = args.get("song_query", "")
                playlist = self.db.get_playlist_by_name(
                    discord_id=requester, name=playlist_name
                )
                if not playlist:
                    return f"Playlist '{playlist_name}' not found. Create it first!"
                self.db.add_song_to_playlist(
                    playlist["id"], song_query=song_query, song_title=song_query
                )
                return f"Added '{song_query}' to playlist '{playlist['name']}'."

            elif name == "view_user_playlist":
                playlist_name = args.get("playlist_name", "")
                playlist = self.db.get_playlist_by_name(
                    discord_id=requester, name=playlist_name
                )
                if not playlist:
                    # Fall back to any owner's playlist with this name
                    _matches = self.db.find_playlists_by_name(playlist_name)
                    playlist = _matches[0] if _matches else None
                if not playlist:
                    return f"Playlist '{playlist_name}' not found."
                songs = self.db.get_playlist_songs(playlist["id"])
                if not songs:
                    return f"Playlist '{playlist['name']}' is empty."
                lines = [f"{s['position']}. {s['song_title']}" for s in songs]
                return (
                    f"Playlist '{playlist['name']}' ({len(songs)} songs):\n"
                    + "\n".join(lines)
                )

            elif name == "list_user_playlists":
                playlists = self.db.get_playlists(discord_id=requester)
                if not playlists:
                    return "You don't have any playlists yet. Create one!"
                lines = [f"- {p['name']} ({p['song_count']} songs)" for p in playlists]
                return "Your playlists:\n" + "\n".join(lines)

            elif name == "play_user_playlist":
                playlist_name = args.get("playlist_name", "")
                playlist = self.db.get_playlist_by_name(
                    discord_id=requester, name=playlist_name
                )
                if not playlist:
                    # Fall back to any owner's playlist with this name (shared play)
                    _matches = self.db.find_playlists_by_name(playlist_name)
                    playlist = _matches[0] if _matches else None
                if not playlist:
                    return f"Playlist '{playlist_name}' not found."
                songs = self.db.get_playlist_songs(playlist["id"])
                if not songs:
                    return f"Playlist '{playlist['name']}' is empty."
                self.bot.loop.create_task(
                    self._play_user_playlist(songs, requester, notify_fn)
                )
                capped = min(len(songs), 10)
                return f"Queueing {capped} song(s) from '{playlist['name']}'. Each song takes about 30-60 seconds to download, so sit tight — I'll update you as each one lands!"

            elif name == "elevate_to_playlist":
                song_query = args.get("song_query", "")
                self.bot.loop.create_task(
                    self._fire_and_forget_playlist_add(song_query, notify_fn)
                )
                return f"Elevating '{song_query}' to the base playlist. I'll let you know when it's done!"

            elif name == "like_song":
                metadata = await get_current_song_metadata(self.bot.http_session)
                if not metadata:
                    return "No song is currently playing."
                song_info = parse_song_info(metadata)
                if not song_info:
                    return "Could not identify the current song."
                song_title = song_info["song_title"]
                self.db.add_like(discord_id=requester, song_title=song_title)
                like_count = self.db.get_song_like_count(song_title)
                return f"Liked '{song_title}'! It now has {like_count} like(s)."

            elif name == "get_top_liked_songs":
                limit = args.get("limit", 10)
                top = self.db.get_top_liked_songs(limit=limit)
                if not top:
                    return "No songs have been liked yet."
                lines = [f"- {s['song_title']}: ❤️ {s['like_count']}" for s in top]
                return "Top liked songs:\n" + "\n".join(lines)

            elif name == "generate_radio_track":
                topic = args.get("topic", "")
                duration = args.get("duration", "1-2 minutes")
                try:
                    transcript, audio_bytes = await self.generate_track(topic, duration)
                    # Write to temp dir and push to request queue for immediate playback
                    safe_title = re.sub(r"[^a-zA-Z0-9]", "_", transcript[:40])
                    filename = f"track_{safe_title}.mp3"
                    os.makedirs(RADIO_TMP_PATH, exist_ok=True)
                    tmp_path = os.path.join(RADIO_TMP_PATH, filename)
                    with open(tmp_path, "wb") as f:
                        f.write(audio_bytes)
                    os.chmod(tmp_path, 0o644)
                    await self.lq.push_segment(
                        self.bot.http_session,
                        tmp_path,
                    )
                    self.bot.loop.create_task(
                        self._deferred_cleanup(tmp_path, delay=1800)
                    )
                    return "Track generated and queued for playback. It will play after the current track."
                except Exception as e:
                    return f"Failed to generate track: {e}"

            elif name == "generate_talkshow_segment":
                topic = args.get("topic", "")
                duration = args.get("duration", "1-2 minutes")
                try:
                    transcript, audio_bytes = await self.generate_talkshow(
                        topic, duration
                    )
                    # Write to temp dir and push to request queue for immediate playback
                    safe_title = re.sub(r"[^a-zA-Z0-9]", "_", transcript[:40])
                    filename = f"talkshow_{safe_title}.mp3"
                    os.makedirs(RADIO_TMP_PATH, exist_ok=True)
                    tmp_path = os.path.join(RADIO_TMP_PATH, filename)
                    with open(tmp_path, "wb") as f:
                        f.write(audio_bytes)
                    os.chmod(tmp_path, 0o644)
                    await self.lq.push_segment(
                        self.bot.http_session,
                        tmp_path,
                    )
                    self.bot.loop.create_task(
                        self._deferred_cleanup(tmp_path, delay=1800)
                    )
                    return "Talkshow segment generated and queued for playback. It will play after the current track."
                except Exception as e:
                    return f"Failed to generate talkshow segment: {e}"

            elif name == "query_amc_database":
                from amc_peripheral.bot import backend_db

                result = backend_db.execute_query(args.get("sql", ""))
                if "error" in result:
                    return f"Query error: {result['error']}"
                return json.dumps(result.get("results", []), indent=2)

            elif name == "get_online_players":
                data = await game_api_request(self.bot.http_session, "/player/list")
                players = [
                    p.get("name", "?") for p in (data.get("data") or {}).values() if p
                ]
                if not players:
                    return "Nobody is online right now — the server is empty."
                return f"Players online right now ({len(players)}): " + ", ".join(
                    players
                )

            elif name == "voice_reply_on_radio":
                message_text = args.get("message", "")
                if not message_text:
                    return "No message provided."
                self.bot.loop.create_task(
                    self._voice_reply_background(message_text, notify_fn)
                )
                return (
                    "Voice reply is being generated and will play on the radio shortly."
                )

            elif name == "read_wiki_page":
                title_or_slug = args.get("title_or_slug", "")
                if not title_or_slug:
                    return "Error: 'title_or_slug' is required."
                if not self._wiki_storage:
                    return "Wiki storage not available."
                page = self._wiki_storage.get_page_by_slug(title_or_slug)
                if not page:
                    page = self._wiki_storage.get_page_by_title(title_or_slug)
                if not page:
                    return f"No wiki page found for '{title_or_slug}'."
                return (
                    f"--- {page['title']} ---\n"
                    f"Category: {page['category']}\n"
                    f"Summary: {page.get('summary', '')}\n"
                    f"Content:\n{page['content']}"
                )

            elif name == "search_game_wiki":
                # Full-text search over the curated game wiki (DokuWiki page
                # store: vehicles, cargo, parts, delivery points).
                from amc_peripheral.bot import wiki_kb

                query = args.get("query", "")
                if not query:
                    return "Error: 'query' is required."
                try:
                    result = await asyncio.to_thread(wiki_kb.search_wiki, query)
                except Exception as e:  # noqa: BLE001
                    return f"Game wiki search failed: {e}"
                results = result.get("results", [])
                if not results:
                    return (
                        f"No game wiki pages matched '{query}'. Either retry ONCE "
                        "with different wording, or tell the listener that this is "
                        "not in your game knowledge (point them to the Discord / "
                        "other players). Do NOT answer from memory or from your own "
                        "earlier replies."
                    )
                lines = [
                    f"- [{r['category']}] {r['name']} (slug: {r['slug']})"
                    for r in results
                ]
                return f"Game wiki pages matching '{query}':\n" + "\n".join(lines)

            elif name == "read_game_wiki_page":
                # Read a full curated game wiki page (specs, capabilities,
                # production chains, installable parts).
                from amc_peripheral.bot import wiki_kb

                category = args.get("category", "")
                slug = args.get("slug", "")
                if not category or not slug:
                    return (
                        "Error: both 'category' and 'slug' are required "
                        "(get them from search_game_wiki results)."
                    )
                try:
                    page = await asyncio.to_thread(wiki_kb._load_page, category, slug)
                except Exception as e:  # noqa: BLE001
                    return f"Game wiki read failed: {e}"
                if not page:
                    return (
                        f"No game wiki page '{slug}' in category '{category}'. "
                        "Use search_game_wiki to find the right slug."
                    )

                lines = [f"--- {page['name']} ({page['category']}) ---"]
                if page.get("body"):
                    lines.append(page["body"])
                if page.get("infobox"):
                    lines.append("Info:")
                    for k, v in page["infobox"].items():
                        lines.append(f"  {k}: {v}")
                details = page.get("details") or {}
                for section, content in details.items():
                    lines.append(f"{section}:")
                    lines.append(json.dumps(content, indent=1, default=str))
                return "\n".join(lines)

            elif name == "search_wiki":
                query = args.get("query", "")
                n_results = args.get("n_results", 3)
                if not query:
                    return "Error: 'query' is required."
                if not self._wiki_retrieval:
                    return "Wiki retrieval not available."
                results = await asyncio.to_thread(
                    self._wiki_retrieval.search, query, n_results=n_results
                )
                if not results:
                    return f"No wiki pages found for '{query}'."
                lines = []
                for r in results:
                    lines.append(
                        f"- {r.get('title', 'Unknown')} ({r.get('category', 'unknown')}): "
                        f"{r.get('content', '')[:200]}..."
                    )
                return "Wiki search results:\n" + "\n".join(lines)

            elif name == "list_wiki_pages":
                category = args.get("category") or None
                keyword = args.get("keyword") or None
                limit = args.get("limit", 10)
                if not self._wiki_storage:
                    return "Wiki storage not available."
                pages = self._wiki_storage.list_pages(
                    category=category, keyword=keyword, limit=limit
                )
                if not pages:
                    return "No wiki pages found."
                lines = []
                for p in pages:
                    lines.append(
                        f"- {p['title']} ({p['category']}): {p.get('summary', '')[:100]}"
                    )
                return "Wiki pages:\n" + "\n".join(lines)

            elif name == "write_wiki_page":
                title = args.get("title", "")
                category = args.get("category", "concept")
                content = args.get("content", "")
                summary = args.get("summary", "")
                if not title or not content:
                    return "Error: 'title' and 'content' are required."
                if not self._wiki_storage or not self._wiki_retrieval:
                    return "Wiki storage not available."
                slug = self._wiki_storage._make_slug(title)
                existing = self._wiki_storage.get_page_by_slug(slug)
                if existing:
                    self._wiki_storage.update_page(
                        existing["id"],
                        content=content,
                        summary=summary or existing.get("summary", ""),
                    )
                    refreshed = self._wiki_storage.get_page_by_id(existing["id"])
                    if refreshed:
                        # sqlite writes: keep fsync commits off the event loop
                        await asyncio.to_thread(
                            self._wiki_retrieval.index_page,
                            page_id=existing["id"],
                            title=refreshed["title"],
                            content=refreshed["content"],
                            category=refreshed["category"],
                            updated_at=refreshed["updated_at"],
                        )
                    return f"Updated wiki page '{title}'."
                else:
                    page_id = self._wiki_storage.create_page(
                        title=title, category=category, content=content, summary=summary
                    )
                    refreshed = self._wiki_storage.get_page_by_id(page_id)
                    if refreshed:
                        await asyncio.to_thread(
                            self._wiki_retrieval.index_page,
                            page_id=page_id,
                            title=refreshed["title"],
                            content=refreshed["content"],
                            category=refreshed["category"],
                            updated_at=refreshed["updated_at"],
                        )
                    return f"Created wiki page '{title}'."

            elif name == "add_wiki_link":
                from_page = args.get("from_page", "")
                to_page = args.get("to_page", "")
                link_type = args.get("link_type", "mentions")
                if not from_page or not to_page:
                    return "Error: 'from_page' and 'to_page' are required."
                if not self._wiki_storage:
                    return "Wiki storage not available."
                from_p = self._wiki_storage.get_page_by_slug(
                    from_page
                ) or self._wiki_storage.get_page_by_title(from_page)
                to_p = self._wiki_storage.get_page_by_slug(
                    to_page
                ) or self._wiki_storage.get_page_by_title(to_page)
                if not from_p:
                    return f"From page '{from_page}' not found."
                if not to_p:
                    return f"To page '{to_page}' not found."
                self._wiki_storage.add_link(from_p["id"], to_p["id"], link_type)
                return f"Linked '{from_p['title']}' -> '{to_p['title']}' ({link_type})."

            elif name == "get_wiki_summary":
                if not self._wiki_storage:
                    return "Wiki storage not available."
                stats = self._wiki_storage.get_stats()
                lines = [
                    "Wiki summary:",
                    f"- Total pages: {stats.get('total_pages', 0)}",
                    f"- Categories: {stats.get('total_categories', 0)}",
                    f"- Total sources: {stats.get('total_sources', 0)}",
                    f"- Total links: {stats.get('total_links', 0)}",
                    f"- Log entries: {stats.get('total_log_entries', 0)}",
                ]
                if stats.get("latest_update"):
                    lines.append(f"- Latest update: {stats['latest_update']}")
                return "\n".join(lines)

            elif name == "get_my_wiki_profile":
                # The LLM does not supply the player_id — we inject the
                # speaker's id that the chat handler passed in so a player
                # can't ask about someone else by impersonating an id, and
                # so a concurrent chat can't overwrite the active speaker.
                return self._get_player_wiki_summary(player_id or "")

            elif name in (
                "list_announcements",
                "add_announcement",
                "remove_announcement",
                "toggle_announcement",
            ):
                if not await self._requester_is_admin(requester, player_id):
                    return "DENIED: announcement management is admin-only. Tell the speaker only admins can manage the announcement list."
                if not self._announcements_db:
                    return "Announcements storage is unavailable."

                if name == "list_announcements":
                    rows = self._announcements_db.list_announcements()
                    if not rows:
                        return "The announcement list is empty."
                    lines = [
                        f"- [{r['id']}] {'ON' if r['enabled'] else 'off'}: {r['text']}"
                        for r in rows
                    ]
                    return (
                        "In-game announcement rotation:\n" + "\n".join(lines)
                    )

                if name == "add_announcement":
                    text = (args.get("text") or "").strip()
                    if not text:
                        return "Error: 'text' is required."
                    ann_id = self._announcements_db.add_announcement(text, requester)
                    if ann_id is None:
                        return "Failed to save the announcement."
                    # Fire it once immediately (operator preference)
                    await announce_in_game(self.bot.http_session, text, color="53EAFD")
                    return (
                        f"Announcement saved (ID: {ann_id}) and fired once in game. "
                        "It will now repeat as part of the regular rotation."
                    )

                if name == "remove_announcement":
                    ann_id = args.get("announcement_id")
                    if self._announcements_db.remove_announcement(ann_id):
                        return f"Announcement {ann_id} deleted."
                    return f"Announcement {ann_id} not found."

                # toggle_announcement
                ann_id = args.get("announcement_id")
                enabled = bool(args.get("enabled", True))
                if self._announcements_db.toggle_announcement(ann_id, enabled):
                    return f"Announcement {ann_id} {'enabled' if enabled else 'disabled'}."
                return f"Announcement {ann_id} not found."

            return f"Unknown tool: {name}"
        except Exception as e:
            return f"Tool error ({name}): {e}"

    PLAYLIST_PLAY_CAP = 10

    async def _voice_reply_background(self, text: str, notify_fn):
        """Generate and insert TTS voice reply in the background."""
        try:
            success = await self._insert_tts_on_radio(text)
            if not success:
                await notify_fn("Failed to play voice reply on the radio.")
        except Exception as e:
            await notify_fn(f"Voice reply failed: {e}")

    async def _play_user_playlist(self, songs: list[dict], requester: str, notify_fn):
        """Queue songs from a user playlist one by one (fire-and-forget)."""
        capped = songs[: self.PLAYLIST_PLAY_CAP]
        for i, song in enumerate(capped, 1):
            try:
                title, _ = await self.request_song(
                    song["song_query"], requester, bypass_throttling=True
                )
                await notify_fn(f"🎵 [{i}/{len(capped)}] Queued **{title}**")
            except Exception as e:
                await notify_fn(
                    f"⚠️ [{i}/{len(capped)}] Failed to queue '{song['song_title']}': {e}"
                )
        if len(songs) > self.PLAYLIST_PLAY_CAP:
            await notify_fn(
                f"ℹ️ Only the first {self.PLAYLIST_PLAY_CAP} songs were queued (playlist has {len(songs)})."
            )

    async def _screen_song_content(self, title: str, artist: str = "") -> str | None:
        """Screen resolved song metadata for racially/religiously offensive content.

        Uses the YouTube-resolved title and artist (not the raw user query).
        Returns rejection reason string if blocked, or None if acceptable.
        """
        metadata = f"Title: {title}"
        if artist:
            metadata += f"\nArtist: {artist}"
        try:
            # pyrefly: ignore [no-matching-overload]
            completion = await self.openai_client_openrouter.chat.completions.create(
                model=DEFAULT_AI_MODEL,
                reasoning_effort="low",
                messages=[
                    {"role": "system", "content": CONTENT_SCREENING_PROMPT},
                    {"role": "user", "content": metadata},
                ],
            )
            response = (completion.choices[0].message.content or "").strip()
            if response.upper().startswith("REJECT"):
                return response
            return None
        except Exception as e:
            log.error(f"Content screening failed: {e}")
            # Fail open — if screening errors, allow the song
            return None

    async def _agent_song_request(
        self,
        query: str,
        requester_name: str,
        requester_id: str,
        is_dj: bool = False,
    ) -> str:
        """Route a song request through the Annie agent for content screening.

        Returns the agent's response text (confirmation or rejection).
        """
        now = datetime.now(self.local_tz)
        messages = [
            {
                "role": "system",
                "content": ANNIE_SYSTEM_PROMPT.format(
                    knowledge_index=self._wiki_index.get_index()
                    if self._wiki_index
                    else ""
                )
                + "\nThe user is submitting a song request via the /song_request command. "
                "Use search_and_queue_song to queue it. Content screening is handled "
                "automatically by the system using resolved YouTube metadata. "
                "Keep your response brief (1-2 sentences).",
            },
            {
                "role": "user",
                "content": f"Current time: {now.strftime('%A, %Y-%m-%d %H:%M')} (Bangkok/GMT+7)",
            },
            {
                "role": "user",
                "content": f"{requester_name}: play {query}",
            },
        ]

        # Only expose the song request tool
        tools = [
            t
            for t in self._get_annie_tools()
            if t["function"]["name"] == "search_and_queue_song"
        ]

        collected_notifications: list[str] = []

        async def collect_notify(msg: str):
            collected_notifications.append(msg)

        response = await self._call_annie_llm(
            messages,
            tools,
            requester_name,
            collect_notify,
            bypass_throttling=is_dj,
            player_id=requester_id,
        )

        # Combine agent response with any background notifications
        if collected_notifications:
            return response + "\n" + "\n".join(collected_notifications)
        return response

    async def _agent_game_request_song(self, song_name: str, requester: str):
        """Route an in-game song request through the Annie agent."""
        channel = self.bot.get_channel(GAME_ANNOUNCEMENTS_CHANNEL_ID)
        try:
            response = await self._agent_song_request(
                query=song_name,
                requester_name=requester,
                requester_id=requester,  # in-game users don't have discord IDs
            )
            if channel:
                await channel.send(response)
            await announce_in_game(
                self.bot.http_session,
                response,
                color="FEE75C",
            )
        except Exception as e:
            if channel:
                await channel.send(f"Failed to process request for {requester}: {e}")

    async def _fire_and_forget_queue(
        self, query: str, requester: str, notify_fn, bypass_throttling=False
    ):
        """Download and queue a song in the background, then notify."""
        try:
            title, _ = await self.request_song(
                query, requester, bypass_throttling=bypass_throttling
            )
            if bypass_throttling:
                self.db.add_auto_queue(song_title=str(title))
            await notify_fn(f"🎵 Queued **{title}** — coming up next!")
        except Exception as e:
            await notify_fn(f"Couldn't queue that song: {e}")

    async def _get_player_memory_context(self, player_id: str, query: str = "") -> str:
        """Retrieve recent player memory context for Annie chats.

        Returns a formatted string of recent interactions, or empty string if
        memory is unavailable or empty.
        """
        if not self._memory_storage:
            return ""

        try:
            # Get recent messages from SQLite
            recent = self._memory_storage.get_recent_messages(player_id, limit=10)
            if not recent:
                return ""

            lines = []
            for m in recent:
                # Only the player's own words. Annie's earlier replies used to be
                # fed back here labelled "DJ Annie (you)", which turned a single
                # hallucinated answer into a remembered "fact" she then repeated
                # with more confidence (2026-11-05 company-buildings loop).
                # Game facts come from the game wiki, never from her own history.
                if m.get("is_bot_response"):
                    continue
                sender = m.get("player_name", "Unknown")
                msg = m.get("message", "")
                ts = m.get("timestamp", "")[:10]  # YYYY-MM-DD
                lines.append(f"[{ts}] {sender}: {msg}")

            if not lines:
                return ""
            return (
                "Previous messages from this player (their words, not yours — "
                "do not treat anything here as verified game knowledge):\n"
                + "\n".join(lines)
            )
        except Exception as e:
            log.warning(f"Failed to retrieve player memory context: {e}")
            return ""

    def _get_player_wiki_summary(self, player_id: str) -> str:
        """Return a formatted summary of the `player:{player_id}` wiki page.

        Falls back to a friendly message when the page doesn't exist yet or the
        wiki isn't available. This is the sync helper behind the
        `get_my_wiki_profile` tool (Phase 4A).
        """
        if not player_id:
            return (
                "I don't have a player ID to look up right now. Try chatting "
                "with me a bit more and I'll build your page."
            )
        if not self._wiki_storage:
            return "My wiki isn't available right now."

        try:
            slug = f"player:{player_id}"
            page = self._wiki_storage.get_page_by_slug(slug)
            if not page:
                # Fall back to a title-based lookup in case the page was created
                # with a non-standard title.
                page = self._wiki_storage.get_page_by_title(slug)
            if not page:
                return (
                    f"I don't have a wiki page for you yet (player_id={player_id}). "
                    "Let's chat more and I'll get to know you!"
                )

            lines: list[str] = [
                f"--- {page.get('title', '(untitled)')} ---",
                f"Category: {page.get('category', 'player')}",
            ]
            summary = (page.get("summary") or "").strip()
            if summary:
                lines.append(f"Summary: {summary}")
            content = (page.get("content") or "").strip()
            if content:
                excerpt = content if len(content) <= 2000 else content[:2000] + "..."
                lines.append("Content:")
                lines.append(excerpt)

            try:
                outbound = self._wiki_storage.get_links_from(page["id"])
                inbound = self._wiki_storage.get_links_to(page["id"])
            except Exception:
                outbound = []
                inbound = []
            if outbound:
                titles = ", ".join(link.get("to_title", "") for link in outbound[:10])
                lines.append(f"Links to: {titles}")
            if inbound:
                titles = ", ".join(link.get("from_title", "") for link in inbound[:10])
                lines.append(f"Linked from: {titles}")

            return "\n".join(lines)
        except Exception as e:
            log.warning(f"_get_player_wiki_summary failed: {e}")
            return (
                "I had trouble reading your wiki page just now — "
                "but you're still on my mind."
            )

    async def _get_wiki_context(self, query: str = "") -> str:
        """Retrieve relevant wiki pages for Annie chats.

        Searches the wiki FTS index for relevant pages and returns a
        formatted context string. If no query is provided, returns the wiki index.
        """
        if not self._wiki_storage or not self._wiki_retrieval:
            return ""

        try:
            # If we have a query, do semantic search
            if query:
                results = await asyncio.to_thread(
                    self._wiki_retrieval.search, query, n_results=3
                )
                if results:
                    page_ids = [r["page_id"] for r in results if r.get("page_id")]
                    if self._wiki_index and page_ids:
                        context = self._wiki_index.get_multi_page_context(page_ids)
                        if context:
                            return f"Relevant wiki pages:\n{context}"

            # Fallback: return the wiki index summary
            if self._wiki_index:
                index = self._wiki_index.get_index()
                if index:
                    return f"Wiki index:\n{index}"

            return ""
        except Exception as e:
            log.warning(f"Failed to retrieve wiki context: {e}")
            return ""

    async def _ingest_to_wiki(
        self,
        player_id: str,
        player_name: str,
        question: str,
        response: str,
    ) -> None:
        """Debounced async wiki ingest after a conversation ends.

        Uses a lightweight LLM call to extract facts and update wiki pages.
        Only the PLAYER's message is fed to the extractor — see
        `_ingest_extraction_messages` for why her own reply must never be.
        This is fire-and-forget — errors are logged but not raised.
        """
        if not self._wiki_ingest or not self._wiki_storage:
            return

        try:
            messages = _ingest_extraction_messages(player_name, question)

            completion = await self.openai_client_openrouter.chat.completions.create(
                model=DEFAULT_AI_MODEL,
                reasoning_effort="low",
                messages=messages,
            )

            if not completion.choices:
                return

            content = completion.choices[0].message.content or ""
            # Strip markdown code fences if present
            content = content.strip()
            if content.startswith("```json"):
                content = content.split("```json")[-1].split("```")[0].strip()
            elif content.startswith("```"):
                content = content.split("```")[-1].split("```")[0].strip()

            import json

            facts = json.loads(content) if content else []
            if not isinstance(facts, list):
                facts = []

            if facts:
                conversation_messages = [
                    {
                        "message": question,
                        "is_bot_response": False,
                        "timestamp": datetime.now().isoformat(),
                    },
                    {
                        "message": response,
                        "is_bot_response": True,
                        "timestamp": datetime.now().isoformat(),
                    },
                ]
                await asyncio.to_thread(
                    self._wiki_ingest.ingest_conversation,
                    player_id=player_id,
                    player_name=player_name,
                    messages=conversation_messages,
                    extracted_facts=facts,
                )
                log.info(
                    f"Wiki ingest completed for {player_name}: {len(facts)} fact(s)"
                )
        except Exception as e:
            log.warning(f"Wiki ingest failed for {player_name}: {e}")

    def _schedule_wiki_ingest(
        self,
        player_id: str,
        player_name: str,
        question: str,
        response: str,
    ) -> None:
        """Queue a conversation for background wiki ingest.

        The wiki_background_ingest task drains this queue every 5 minutes.
        """
        self._wiki_pending_conversations.append(
            {
                "player_id": player_id,
                "player_name": player_name,
                "question": question,
                "response": response,
                "timestamp": datetime.now(self.local_tz).isoformat(),
            }
        )

    async def _store_annie_interaction(
        self,
        player_id: str,
        player_name: str,
        question: str,
        response: str,
        source: str = "discord_dm",
    ) -> None:
        """Store both the player's question and Annie's response in long-term memory."""
        if not self._memory_storage:
            return

        try:
            self._memory_storage.store_message(
                player_id=player_id,
                player_name=player_name,
                message=question,
                source=source,
                is_bot_response=False,
            )
        except Exception as e:
            log.warning(f"Failed to store player question: {e}")

        try:
            self._memory_storage.store_message(
                player_id=player_id,
                player_name="DJ Annie",
                message=response,
                source=source,
                is_bot_response=True,
            )
        except Exception as e:
            log.warning(f"Failed to store Annie response: {e}")

        # (Player memory is persisted by store_message above; the former
        # ChromaDB duplicate index was removed — nothing ever queried it.)

        # Schedule debounced wiki ingest
        self._schedule_wiki_ingest(player_id, player_name, question, response)

    async def _handle_annie_chat_discord(self, message: discord.Message, question: str):
        """Handle an @mention of Annie on Discord."""
        now = datetime.now(self.local_tz)
        player_id = str(message.author.id)
        player_name = message.author.display_name

        # Gather channel history for context
        prev = ""
        async for m in message.channel.history(limit=20):
            if m.id == message.id:
                continue
            prev = f"{m.author.display_name}: {m.content}\n" + prev

        # Retrieve this player's long-term memory
        memory_context = await self._get_player_memory_context(player_id, question)

        # Retrieve relevant wiki context
        wiki_context = await self._get_wiki_context(question)

        messages = [
            {
                "role": "system",
                "content": ANNIE_SYSTEM_PROMPT.format(
                    knowledge_index=self._wiki_index.get_index()
                    if self._wiki_index
                    else ""
                ),
            },
            {
                "role": "user",
                "content": f"Current time: {now.strftime('%A, %Y-%m-%d %H:%M')} (Bangkok/GMT+7)",
            },
        ]
        if memory_context:
            messages.append({"role": "user", "content": memory_context})
        if wiki_context:
            messages.append({"role": "user", "content": wiki_context})
        if prev:
            messages.append(
                {"role": "user", "content": f"Recent chat history:\n{prev}"}
            )
        messages.append({"role": "user", "content": f"{player_name}: {question}"})

        tools = self._get_annie_tools()

        # Notify callback for fire-and-forget downloads on Discord
        async def discord_notify(msg: str):
            await message.channel.send(msg)

        is_dj = (
            any(r.id == DJ_ROLE_ID for r in message.author.roles)
            if hasattr(message.author, "roles")
            else False
        )
        async with message.channel.typing():
            response = await self._call_annie_llm(
                messages,
                tools,
                player_name,
                discord_notify,
                bypass_throttling=is_dj,
                player_id=player_id,
            )

        for chunk in split_markdown(response):
            await message.reply(chunk, mention_author=False)

        # Persist interaction to long-term memory
        await self._store_annie_interaction(
            player_id=player_id,
            player_name=player_name,
            question=question,
            response=response,
            source="discord_dm",
        )

    async def _handle_annie_chat_ingame(
        self, player_name: str, question: str, player_id: str | None = None
    ):
        """Handle @annie mention from in-game chat.

        `player_id` is the sender's backend player_id resolved from the SSE
        chat stream (deterministic). Memory keys are IDs ONLY — when no id
        is available the interaction is answered but NOT stored and player
        memory is not read. Names are display-only.
        """
        now = datetime.now(self.local_tz)
        if not player_id:
            log.warning(
                "No deterministic player_id for in-game chat from %r; "
                "replying without memory read/write",
                player_name,
            )

        # Gather recent game chat from Discord channel
        prev = ""
        game_chat = self.bot.get_channel(GAME_CHAT_CHANNEL_ID)
        if game_chat:
            msgs = [m async for m in game_chat.history(limit=20)]
            prev = _format_chat_history(msgs)

        # Retrieve this player's long-term memory (ID-keyed only)
        memory_context = (
            await self._get_player_memory_context(player_id, question)
            if player_id
            else ""
        )

        # Retrieve relevant wiki context
        wiki_context = await self._get_wiki_context(question)

        from amc_peripheral.bot import backend_db as _backend_db

        messages = [
            {
                "role": "system",
                "content": ANNIE_SYSTEM_PROMPT.format(
                    knowledge_index=self._wiki_index.get_index()
                    if self._wiki_index
                    else ""
                )
                + "\n\n## Game Chat Reply Rules (MANDATORY)\n"
                + "Your reply is displayed in a plain in-game chat window that renders NO formatting whatsoever. These rules override everything else in this prompt:\n"
                + "1. PLAIN TEXT ONLY. Never output markdown: no **bold**, no *italics*, no `code`, no headings, no tables, no bullet points. Never wrap anything in asterisks, underscores, or backticks.\n"
                + "2. NO empty lines and NO paragraphs. You may break the reply into at most 3 short lines using single newlines.\n"
                + "3. NO emojis — the game client cannot render them.\n"
                + "4. Technical or factual questions (vehicles, cargo, game mechanics, commands): answer with the facts only, a few sentences at most, no filler, no restating the question, no radio-host preamble like 'great question' or 'let me give you the rundown'.\n"
                + "5. Casual chat and non-technical questions: be yourself — pleasantries and fun talk are fine, but still plain text and at most 3 lines.\n"
                + "6. Never invent studio mishaps, technical failures, or on-air events that did not happen.\n"
                + "7. Queue songs ONLY when the listener explicitly asks for music (a request like 'play X', 'song request', or naming a track). Never queue anything as a joke, a segue, or on your own initiative — if the chat isn't about music, no song gets queued."
                + "\n\n## Backend Database Schema\n"
                + "When using the query_amc_database tool, rely on this schema guide for table and column names — do not guess column names:\n"
                + (_backend_db.get_schema_description() or ""),
            },
            {
                "role": "user",
                "content": f"Current time: {now.strftime('%A, %Y-%m-%d %H:%M')} (Bangkok/GMT+7)",
            },
        ]
        if memory_context:
            messages.append({"role": "user", "content": memory_context})
        if wiki_context:
            messages.append({"role": "user", "content": wiki_context})
        if prev:
            messages.append(
                {"role": "user", "content": f"Recent in-game chat:\n{prev}"}
            )
        messages.append({"role": "user", "content": f"{player_name}: {question}"})

        tools = self._get_annie_tools()
        channel = self.bot.get_channel(GAME_ANNOUNCEMENTS_CHANNEL_ID)

        async def ingame_notify(msg: str):
            if channel:
                await channel.send(msg)
            await announce_in_game(self.bot.http_session, msg)

        response = await self._call_annie_llm(
            messages, tools, player_name, ingame_notify, player_id=player_id
        )
        # Safety net for the game chat window: strip markdown + emoji and
        # collapse blank lines before announcing. The prompt asks for plain
        # text, but the model ignores it often enough (e.g. the Lomax
        # "**max spacers**" reply) that a cheap deterministic final pass is
        # worth it. This is cleanup of formatting only — never truncates.
        response = _sanitize_for_game_chat(response)
        await announce_in_game(self.bot.http_session, response)

        # Persist interaction to long-term memory (ID-keyed only)
        if player_id:
            await self._store_annie_interaction(
                player_id=player_id,
                player_name=player_name,
                question=question,
                response=response,
                source="game_chat",
            )

    async def _call_annie_llm(
        self,
        messages: list,
        tools: list,
        requester: str,
        notify_fn,
        bypass_throttling: bool = False,
        player_id: Optional[str] = None,
    ) -> str:
        """Agentic loop for Annie — calls LLM with tools until a final response.

        `player_id` is threaded into `_execute_annie_tool` so tools that need
        the current speaker (e.g. `get_my_wiki_profile`) can rely on it even
        when multiple chats are in flight concurrently.
        """
        max_iterations = 20
        send_message_sent = False

        for turn in range(max_iterations):
            # pyrefly: ignore [no-matching-overload]
            completion = await self.openai_client_openrouter.chat.completions.create(
                model=DEFAULT_AI_MODEL,
                reasoning_effort="medium",
                messages=messages,
                tools=tools if tools else None,
                tool_choice="auto" if tools else None,
            )

            response = completion.choices[0].message if completion.choices else None
            if not response:
                return "My brain just short-circuited. Try again?"

            if not response.tool_calls:
                return response.content or "..."

            messages.append(response)

            # Code-level guarantee that send_message is a ONE-TIME, PRE-TOOLS
            # interim ack (prompt rules are advisory): send it before any other
            # tool call in the first turn's batch. Later-turn or repeat calls
            # are no-ops with an explanatory tool-result.
            send_message_pending = any(
                tc.function.name == "send_message" for tc in response.tool_calls
            )
            if send_message_pending and turn == 0 and not send_message_sent:
                for tool_call in response.tool_calls:
                    if tool_call.function.name != "send_message":
                        continue
                    args = json.loads(tool_call.function.arguments)
                    message_text = (args.get("message") or "").strip()
                    if message_text:
                        await notify_fn(message_text)
                        send_message_sent = True
                        break

            for tool_call in response.tool_calls:
                function_name = tool_call.function.name
                if function_name == "send_message":
                    if send_message_sent:
                        result = "Message sent."
                    elif turn == 0:
                        result = "Error: message parameter required."
                    else:
                        result = (
                            "Message not sent: send_message must be called in "
                            "the first turn, together with the other tool calls."
                        )
                else:
                    result = await self._execute_annie_tool(
                        function_name,
                        json.loads(tool_call.function.arguments),
                        requester,
                        notify_fn,
                        bypass_throttling=bypass_throttling,
                        player_id=player_id,
                    )
                messages.append(
                    {
                        "tool_call_id": tool_call.id,
                        "role": "tool",
                        "name": function_name,
                        "content": result,
                    }
                )

        return "Okay I got a bit carried away there. What were we talking about?"

    async def _do_download(self, youtube_link: str, requester: str):
        """Extract metadata and download a song. Returns (title, duration, base_filename)."""
        search_query = youtube_link
        if "youtube.com" not in search_query and "youtu.be" not in search_query:
            search_query = f"ytsearch:{search_query}"

        ydl_info_opts = {
            "noplaylist": True,
            "quiet": True,
            "default_search": "ytsearch",
            "cookiefile": YT_COOKIES_PATH,
            "js_runtimes": {"node": {"path": YT_DLP_NODE_PATH}},
            "proxy": YTDL_PROXY,
        }

        try:
            # pyrefly: ignore [bad-argument-type]
            with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
                info_dict = await asyncio.to_thread(
                    ydl.extract_info, search_query, download=False
                )
            # pyrefly: ignore [bad-typed-dict-key]
            if "entries" in info_dict and info_dict["entries"]:
                # pyrefly: ignore [bad-typed-dict-key]
                info_dict = info_dict["entries"][0]
        except Exception as e:
            raise Exception(
                "Could not find that song. Please try a different name or link."
            ) from e

        title = info_dict.get("title", "Unknown")
        duration = info_dict.get("duration", 0)
        webpage_url = info_dict.get("webpage_url")

        # --- Checks ---
        # pyrefly: ignore [missing-attribute]
        normalized_title = title.lower().strip()
        normalized_queue = [t.lower().strip() for t in self.recent_song_queue]
        if normalized_title in normalized_queue:
            raise Exception(
                f'"{title}" has been queued recently. Please choose a different song.'
            )

        # pyrefly: ignore [unsupported-operation]
        if duration > MAX_SONG_DURATION:
            # pyrefly: ignore [unsupported-operation]
            raise Exception(
                # pyrefly: ignore [unsupported-operation]
                f'"{title}" is too long ({duration // 60}m). Max duration is {MAX_SONG_DURATION // 60} minutes.'
            )

        # --- Download ---
        safe_requester = re.sub(r"[^a-zA-Z0-9]", "_", requester)
        # pyrefly: ignore [no-matching-overload]
        safe_title = re.sub(r"[^a-zA-Z0-9]", "_", title)
        base_filename = f"{safe_requester}-{safe_title}"

        ydl_opts = {
            "format": "bestaudio[ext=webm]/bestaudio/best",
            "outtmpl": f"{REQUESTS_PATH}/{base_filename}.%(ext)s",
            "cookiefile": YT_COOKIES_PATH,
            "retries": 5,
            "js_runtimes": {"node": {"path": YT_DLP_NODE_PATH}},
            "proxy": YTDL_PROXY,
        }

        try:
            # pyrefly: ignore [bad-argument-type]
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                # pyrefly: ignore [bad-argument-type]
                await asyncio.to_thread(ydl.download, [webpage_url])
        except Exception as e:
            raise Exception(f"Failed to download audio: {e}") from e

        # Tag loudness before the track ever reaches Liquidsoap so its
        # replaygain resolver reads the tag instead of a full-decode
        # compute (a 20-40s stream stall at every untagged transition).
        gain = await asyncio.to_thread(
            apply_lufs_tag, f"{REQUESTS_PATH}/{base_filename}.webm"
        )
        if gain is not None:
            log.info("LUFS-tagged %s: %.2f dB", base_filename, gain)

        return title, duration, base_filename, webpage_url

    async def _download_to_path(self, query: str, output_dir: str) -> tuple[str, str]:
        """Download a song to a specific directory. Returns (title, filepath).

        Unlike _do_download, this has no dedup or duration checks — intended
        for playlist curation rather than user requests.
        """
        search_query = query
        if "youtube.com" not in search_query and "youtu.be" not in search_query:
            search_query = f"ytsearch:{search_query}"

        ydl_info_opts = {
            "noplaylist": True,
            "quiet": True,
            "default_search": "ytsearch",
            "cookiefile": YT_COOKIES_PATH,
            "js_runtimes": {"node": {"path": YT_DLP_NODE_PATH}},
            "proxy": YTDL_PROXY,
        }

        try:
            # pyrefly: ignore [bad-argument-type]
            with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
                info_dict = await asyncio.to_thread(
                    ydl.extract_info, search_query, download=False
                )
            # pyrefly: ignore [bad-typed-dict-key]
            if "entries" in info_dict and info_dict["entries"]:
                # pyrefly: ignore [bad-typed-dict-key]
                info_dict = info_dict["entries"][0]
        except Exception as e:
            raise Exception(
                "Could not find that song. Please try a different name or link."
            ) from e

        title = info_dict.get("title", "Unknown")
        webpage_url = info_dict.get("webpage_url")
        # pyrefly: ignore [no-matching-overload]
        safe_title = re.sub(r"[^a-zA-Z0-9]", "_", title)
        base_filename = safe_title

        ydl_opts = {
            "format": "bestaudio[ext=webm]/bestaudio/best",
            "outtmpl": f"{output_dir}/{base_filename}.%(ext)s",
            "cookiefile": YT_COOKIES_PATH,
            "retries": 5,
            "js_runtimes": {"node": {"path": YT_DLP_NODE_PATH}},
            "proxy": YTDL_PROXY,
        }

        try:
            # pyrefly: ignore [bad-argument-type]
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                # pyrefly: ignore [bad-argument-type]
                await asyncio.to_thread(ydl.download, [webpage_url])
        except Exception as e:
            raise Exception(f"Failed to download audio: {e}")

        filepath = f"{output_dir}/{base_filename}.webm"
        # Tag loudness so Liquidsoap's resolver never computes on the fly.
        gain = await asyncio.to_thread(apply_lufs_tag, filepath)
        if gain is not None:
            log.info("LUFS-tagged %s: %.2f dB", filepath, gain)
        return title, filepath

    async def _tool_search_playlist(self, query: str) -> str:
        """Search the base playlist channel for songs matching a query."""
        playlist_channel = self.bot.get_channel(PLAYLIST_CHANNEL)
        if not playlist_channel:
            return "Could not access the playlist channel."

        matches = []
        async for message in playlist_channel.history(limit=None):
            for attachment in message.attachments:
                if not query or query.lower() in attachment.filename.lower():
                    matches.append(attachment.filename)

        if not matches:
            return (
                f"No songs found matching '{query}'."
                if query
                else "The playlist is empty."
            )

        matches.sort()
        lines = [f"- {name}" for name in matches[:50]]
        header = (
            f"Found {len(matches)} song(s)"
            + (f" matching '{query}'" if query else "")
            + ":\n"
        )
        return header + "\n".join(lines)

    async def _tool_remove_from_playlist(self, filename: str) -> str:
        """Remove a song from the playlist channel by filename."""
        if not filename:
            return "Please provide a filename to remove. Use search_playlist to find the exact name."

        playlist_channel = self.bot.get_channel(PLAYLIST_CHANNEL)
        if not playlist_channel:
            return "Could not access the playlist channel."

        async for message in playlist_channel.history(limit=None):
            for attachment in message.attachments:
                if attachment.filename.lower() == filename.lower():
                    await message.delete()
                    return f"Removed '{attachment.filename}' from the playlist."

        return f"Could not find '{filename}' in the playlist. Use search_playlist to check the exact filename."

    async def _fire_and_forget_playlist_add(self, query: str, notify_fn):
        """Download a song (cache-aware) and add it to the playlist channel in the background."""
        try:
            # Use cache-aware download
            title, duration, local_path, webpage_url, _artist = await asyncio.wait_for(
                self._get_or_download(query),
                timeout=DOWNLOAD_TIMEOUT,
            )

            playlist_channel = self.bot.get_channel(PLAYLIST_CHANNEL)
            if not playlist_channel:
                await notify_fn("Could not access the playlist channel.")
                return

            await playlist_channel.send(file=discord.File(local_path))
            await notify_fn(f"🎵 Added **{title}** to the playlist!")
        except Exception as e:
            await notify_fn(f"Couldn't add that song to the playlist: {e}")

    def _validate_song_request(
        self, query: str, requester: str, bypass_throttling: bool = False
    ):
        """Run pre-download validation checks (blacklist, throttling).

        Raises Exception on rejection. These checks don't require resolved
        metadata so they can run synchronously before dispatching a download.
        """
        if "give you up" in query.lower().strip():
            raise Exception("No, just no")

        if not bypass_throttling:
            snapshot = getattr(self, "_activity", None)
            if isinstance(snapshot, dict):
                queue_len = snapshot.get("queue_len")
                tier = snapshot.get("tier")
                if tier not in ("idle", "normal", "busy"):
                    tier = "busy"
            else:
                queue_len = None
                tier = "busy"

            if queue_len is not None and queue_len >= SONG_QUEUE_HARD_CAP:
                raise Exception(
                    "The radio queue is busy right now — try again in a few minutes."
                )

            if tier == "idle" and not SONG_THROTTLE_IDLE_ENABLED:
                tier = "normal"

            now = datetime.now(self.local_tz)
            ten_minutes_ago = now - timedelta(minutes=10)
            self.user_requests.setdefault(requester, [])
            self.user_requests[requester] = [
                t for t in self.user_requests[requester] if t > ten_minutes_ago
            ]

            if tier == "idle":
                return

            requests_last_10_min = len(self.user_requests[requester])

            if tier == "normal":
                if requests_last_10_min >= SONG_THROTTLE_NORMAL_MAX_PER_10MIN:
                    raise Exception(
                        f"You have queued too many songs. Please wait a moment. "
                        f"(Limit: {SONG_THROTTLE_NORMAL_MAX_PER_10MIN} songs per 10 minutes)"
                    )
                return

            five_minutes_ago = now - timedelta(minutes=5)
            requests_last_5_min = sum(
                1 for t in self.user_requests[requester] if t > five_minutes_ago
            )

            if requests_last_5_min >= SONG_THROTTLE_BUSY_MAX_PER_5MIN:
                raise Exception(
                    f"You have queued too many songs. Please wait a moment. "
                    f"(Limit: {SONG_THROTTLE_BUSY_MAX_PER_5MIN} songs per 5 minutes)"
                )
            if requests_last_10_min >= SONG_THROTTLE_BUSY_MAX_PER_10MIN:
                raise Exception(
                    f"You have queued too many songs. Please wait a moment. "
                    f"(Limit: {SONG_THROTTLE_BUSY_MAX_PER_10MIN} songs per 10 minutes)"
                )

    INTRO_EVERY_N_SONGS = 3

    def _should_speak_intro(self, requester: str) -> bool:
        """Speak an intro only on the first song, then every Nth, or on a requester change."""
        if self._songs_since_intro == 0 or requester != self._last_intro_requester:
            return True
        return self._songs_since_intro >= self.INTRO_EVERY_N_SONGS

    async def _get_request_intro(self, requester: str, title: str, artist: str) -> str:
        """Return a path to a custom spoken intro for this request.

        Writes / reuses files named request-<requester>-<title>.mp3 under
        SONG_INTROS_PATH — the same layout as the legacy (pre-rewrite)
        intro archive, so files generated before the March 2026 radio
        rewrite are picked up without regenerating.
        """
        safe_requester = re.sub(r"[^a-zA-Z0-9]", "_", requester)
        safe_title = re.sub(r"[^a-zA-Z0-9]", "_", title)
        os.makedirs(SONG_INTROS_PATH, exist_ok=True)
        intro_path = os.path.join(
            SONG_INTROS_PATH, f"request-{safe_requester}-{safe_title}.mp3"
        )
        if os.path.exists(intro_path) and os.path.getsize(intro_path) > 0:
            log.info(f"Reusing existing intro for '{title}'")
            return intro_path

        script = await self._generate_intro_script(requester, title, artist)
        audio_bytes = await asyncio.to_thread(
            tts_dispatch, discord.utils.remove_markdown(script), use_markup=True
        )
        tmp_path = intro_path + ".tmp.mp3"
        with open(tmp_path, "wb") as f:
            f.write(audio_bytes)
        os.chmod(tmp_path, 0o644)  # Liquidsoap runs as a different user
        os.replace(tmp_path, intro_path)
        log.info(f"Generated intro for '{title}' ({len(audio_bytes)} bytes)")
        return intro_path

    async def _generate_intro_script(
        self, requester: str, title: str, artist: str
    ) -> str:
        """Ask the LLM for a one-to-two sentence spoken intro for a request."""
        # pyrefly: ignore [no-matching-overload]
        completion = await self.openai_client_openrouter.chat.completions.create(
            model=DEFAULT_AI_MODEL,
            reasoning_effort="low",
            messages=[
                {"role": "system", "content": INTRO_SCRIPT_PROMPT},
                {
                    "role": "user",
                    "content": f"Requester: {requester}\nSong: {title}\nArtist: {artist or 'unknown'}",
                },
            ],
        )
        script = (completion.choices[0].message.content or "").strip()
        if not script:
            raise Exception("LLM returned an empty intro script.")
        return script

    async def _paced_push(
        self, local_path: str, title: str, requester: str, intro_path: str | None
    ) -> str | None:
        """Push to the song_requests queue with a minimum gap between pushes.

        Liquidsoap decodes each queued request on its clock thread as it
        arrives; bursts of pushes wedge the clock behind real-time (see the
        PUSH_MIN_GAP comment above). Serializes concurrent pushes and waits
        until PUSH_MIN_GAP has elapsed since the previous one, bounded by
        PUSH_MAX_WAIT so this can never hang forever.

        Returns the liquidsoap request ID (RID) on success. Raises
        QueuePushError when the queue rejects the request — the harbor
        handler resolves (validates) the request before queueing, so a
        200 means liquidsoap confirmed the file is parseable and decodable,
        and the era of "ok:true but Fetch failed 5s later" is over.
        """
        deadline = asyncio.get_running_loop().time() + PUSH_MAX_WAIT
        try:
            async with self._push_lock:
                while True:
                    now = asyncio.get_running_loop().time()
                    wait = self._last_push_at + PUSH_MIN_GAP - now
                    if wait <= 0:
                        break
                    if now >= deadline:
                        log.warning(
                            "Push pacing waited over %.0fs — pushing anyway",
                            PUSH_MAX_WAIT,
                        )
                        break
                    await asyncio.sleep(wait)
                rid = await self.lq.push_to_queue(
                    self.bot.http_session,
                    "song_requests",
                    local_path,
                    title=title,
                    requester=requester,
                    intro=intro_path,
                )
                self._last_push_at = asyncio.get_running_loop().time()
        except Exception:
            log.exception("Push to liquidsoap failed for '%s'", title)
            raise
        return rid

    async def request_song(
        self,
        youtube_link: str,
        requester: str,
        discord_id: str | None = None,
        bypass_throttling=False,
    ):
        # --- Pre-download validation ---
        self._validate_song_request(youtube_link, requester, bypass_throttling)

        # --- Queued download (processed by background worker) ---
        future: asyncio.Future = asyncio.get_event_loop().create_future()
        await self._download_queue.put((youtube_link, future))
        queue_pos = self._download_queue.qsize()
        if queue_pos > 0:
            log.info(f"Song '{youtube_link}' queued at position {queue_pos}")

        # Worker applies DOWNLOAD_TIMEOUT when it picks up the job,
        # so we just await the future here — no caller-side timeout.
        title, duration, local_path, webpage_url, artist = await future

        # --- Content screening using resolved YouTube metadata ---
        screening = await self._screen_song_content(title, artist)
        if screening:
            raise Exception(f"Song blocked: {screening}")

        # --- Checks that need resolved metadata ---
        normalized_title = title.lower().strip()
        normalized_queue = [t.lower().strip() for t in self.recent_song_queue]
        if normalized_title in normalized_queue:
            raise Exception(
                f'"{title}" has been queued recently. Please choose a different song.'
            )

        # pyrefly: ignore [unsupported-operation]
        if duration > MAX_SONG_DURATION:
            # pyrefly: ignore [unsupported-operation]
            raise Exception(
                # pyrefly: ignore [unsupported-operation]
                f'"{title}" is too long ({duration // 60}m). Max duration is {MAX_SONG_DURATION // 60} minutes.'
            )

        # --- Custom DJ intro (optional) ---
        # Annie records a short spoken line about the request, and
        # Liquidsoap's insert_intro transition plays it right before the
        # song (annotate:intro=...). Failures here must never block the
        # song — queue without an intro instead.
        # Cadence: not on every request — first queued song, then every
        # INTRO_EVERY_N_SONGS, or whenever the requester changes.
        intro_path = None
        if requester.lower().strip() != "dj annie" and self._should_speak_intro(
            requester
        ):
            try:
                intro_path = await self._get_request_intro(
                    requester, str(title), str(artist or "")
                )
            except Exception as e:
                log.warning(
                    f"Intro generation failed for '{title}' (queueing without): {e}"
                )

        # --- Push to Queue ---
        # If the push fails the song was NOT queued — say so and let the
        # caller retry. Never record it in recent_song_queue: a phantom
        # entry makes the next attempt reject with "has been queued
        # recently" even though nothing ever played. push_to_queue raises
        # QueuePushError on any rejection (non-200, resolve failure with
        # liquidsoap's trace, harbor unreachable); keep the falsy check as
        # a belt-and-braces guard for callers/legacy responses that
        # neither raise nor return an RID.
        try:
            rid = await self._paced_push(
                local_path, str(title), requester, intro_path
            )
            if not rid:
                raise Exception("Liquidsoap rejected the push (no RID).")
            log.info(f"Song '{title}' verified queued (rid={rid})")
        except Exception as e:
            log.error(f"Failed to push song to queue: {e}")
            raise Exception(
                "Downloaded the song but the radio queue rejected it — try again."
            ) from e

        # Update throttling (only on a successful queue)
        self.user_requests.setdefault(requester, [])
        self.user_requests[requester].append(datetime.now(self.local_tz))
        self.recent_song_queue.append(title)
        self.recent_queue_entries.append(
            {
                "song_title": str(title),
                "song_url": str(webpage_url) if webpage_url else None,
                "requester_name": requester,
            }
        )
        # Advance intro cadence counters (every intro'd song resets the gap)
        if intro_path:
            self._songs_since_intro = 1
            self._last_intro_requester = requester
        else:
            self._songs_since_intro += 1

        # Persist request
        try:
            self.db.add_request(
                discord_id=discord_id,
                song_title=str(title),
                song_url=str(webpage_url) if webpage_url else None,
                requester_name=requester,
            )
        except Exception as e:
            log.error(f"Failed to persist song request: {e}")

        return title, duration

    async def _get_or_download(self, query: str) -> tuple:
        """Resolve metadata and return cached file or download fresh.

        Returns (title, duration, local_path, webpage_url, artist).
        """
        search_query = query
        if "youtube.com" not in search_query and "youtu.be" not in search_query:
            search_query = f"ytsearch:{search_query}"

        ydl_info_opts = {
            "noplaylist": True,
            "quiet": True,
            "default_search": "ytsearch",
            "cookiefile": YT_COOKIES_PATH,
            "js_runtimes": {"node": {"path": YT_DLP_NODE_PATH}},
            "proxy": YTDL_PROXY,
        }

        try:
            # pyrefly: ignore [bad-argument-type]
            with yt_dlp.YoutubeDL(ydl_info_opts) as ydl:
                info_dict = await asyncio.wait_for(
                    asyncio.to_thread(ydl.extract_info, search_query, download=False),
                    timeout=METADATA_TIMEOUT,
                )
            # pyrefly: ignore [bad-typed-dict-key]
            if "entries" in info_dict and info_dict["entries"]:
                # pyrefly: ignore [bad-typed-dict-key]
                info_dict = info_dict["entries"][0]
        except asyncio.TimeoutError:
            raise Exception(
                "Song search timed out. YouTube may be slow — please try again."
            )
        except Exception as e:
            raise Exception(
                "Could not find that song. Please try a different name or link."
            ) from e

        title = info_dict.get("title", "Unknown")
        duration = info_dict.get("duration", 0)
        webpage_url = info_dict.get("webpage_url")
        video_id = info_dict.get("id", "")
        artist = info_dict.get("artist") or info_dict.get("uploader") or ""

        if not video_id:
            raise Exception("Could not resolve video ID for this song.")

        # Check cache
        cached = self.db.get_cached_song(video_id)
        cache_path = f"{SONG_CACHE_PATH}/{video_id}.webm"

        if cached and os.path.exists(cached["local_path"]):
            log.info(f"Cache hit for '{title}' (video_id={video_id})")
            return title, duration, cached["local_path"], webpage_url, artist

        # Cache miss — evict if needed, then download
        log.info(f"Cache miss for '{title}' (video_id={video_id}), downloading...")
        self._evict_cache()

        ydl_opts = {
            "format": "bestaudio[ext=webm]/bestaudio/best",
            "outtmpl": f"{SONG_CACHE_PATH}/{video_id}.%(ext)s",
            "cookiefile": YT_COOKIES_PATH,
            "retries": 5,
            "js_runtimes": {"node": {"path": YT_DLP_NODE_PATH}},
            "proxy": YTDL_PROXY,
        }

        try:
            # pyrefly: ignore [bad-argument-type]
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                # pyrefly: ignore [bad-argument-type]
                await asyncio.wait_for(
                    asyncio.to_thread(ydl.download, [webpage_url]),
                    timeout=DOWNLOAD_TIMEOUT,
                )
        except asyncio.TimeoutError:
            raise Exception(
                "Download timed out. The song may be too large or the server is under load. Please try again."
            )
        except Exception as e:
            # YouTube transient failures (signature solver churn, network
            # blips) are common — retry once before giving up.
            log.warning(f"Download of '{title}' failed ({e}); retrying once...")
            await asyncio.sleep(3)
            try:
                # pyrefly: ignore [bad-argument-type]
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    # pyrefly: ignore [bad-argument-type]
                    await asyncio.wait_for(
                        asyncio.to_thread(ydl.download, [webpage_url]),
                        timeout=DOWNLOAD_TIMEOUT,
                    )
            except Exception as e2:
                raise Exception(f"Failed to download audio: {e2}") from e2

        # Record in cache
        file_size = os.path.getsize(cache_path) if os.path.exists(cache_path) else 0

        # Tag loudness at download time: Liquidsoap's replaygain resolver
        # otherwise decodes the whole file on first play (~20-40s stall).
        gain = await asyncio.to_thread(apply_lufs_tag, cache_path)
        if gain is not None:
            log.info("LUFS-tagged cache %s: %.2f dB", video_id, gain)

        self.db.cache_song(
            video_id=video_id,
            title=title,
            duration=duration,
            local_path=cache_path,
            webpage_url=webpage_url or "",
            file_size=file_size,
        )

        return title, duration, cache_path, webpage_url, artist

    def _evict_cache(self):
        """Evict least-recently-used cache entries to stay under the size cap."""
        max_bytes = SONG_CACHE_MAX_MB * 1024 * 1024
        stats = self.db.get_cache_stats()

        while stats["total_bytes"] > max_bytes or stats["total_files"] > 500:
            oldest = self.db.get_oldest_cached_songs(limit=5)
            if not oldest:
                break
            for entry in oldest:
                try:
                    p = Path(entry["local_path"])
                    if p.exists():
                        p.unlink()
                    self.db.delete_cached_song(entry["video_id"])
                    log.info(
                        f"Evicted cached song: {entry['title']} ({entry['video_id']})"
                    )
                except Exception as e:
                    log.error(f"Failed to evict cache entry {entry['video_id']}: {e}")
            stats = self.db.get_cache_stats()

    def _cleanup_legacy_requests(self):
        """Remove old per-requester mp3 files from REQUESTS_PATH (one-time migration)."""
        requests_dir = Path(REQUESTS_PATH)
        if not requests_dir.exists():
            return
        count = 0
        for f in requests_dir.glob("*.mp3"):
            f.unlink(missing_ok=True)
            count += 1
        if count:
            log.info(f"Cleaned up {count} legacy request files from {REQUESTS_PATH}")

    async def compile_playlist(self):
        os.makedirs(PLAYLIST_PATH, exist_ok=True)
        os.makedirs(REQUESTS_PATH, exist_ok=True)
        os.makedirs(os.path.join(RADIO_PATH, "event_songs"), exist_ok=True)
        os.makedirs(os.path.join(RADIO_PATH, "race_songs"), exist_ok=True)
        os.makedirs(JINGLES_PATH, exist_ok=True)

        playlist_list = ""

        files_channel = self.bot.get_channel(PLAYLIST_CHANNEL)
        messages = [m async for m in files_channel.history(limit=None) if m.attachments]
        messages = sorted(messages, key=lambda m: m.content)

        for message in messages:
            for attachment in message.attachments:
                local_path = os.path.join(PLAYLIST_PATH, attachment.filename)
                await attachment.save(local_path)
                playlist_list += f"\n{local_path}"

        with open(os.path.join(PLAYLIST_PATH, "playlist.txt"), "w") as f:
            f.write(playlist_list)

        # Event songs
        event_songs_channel = self.bot.get_channel(EVENT_SONGS_CHANNEL)
        if event_songs_channel:
            event_songs_messages = [
                m
                async for m in event_songs_channel.history(limit=None)
                if m.attachments
            ]
            for message in event_songs_messages:
                for attachment in message.attachments:
                    local_path = os.path.join(
                        RADIO_PATH, "event_songs", attachment.filename
                    )
                    await attachment.save(local_path)

        # Race songs
        race_songs_channel = self.bot.get_channel(RACE_SONGS_CHANNEL)
        if race_songs_channel:
            race_songs_messages = [
                m async for m in race_songs_channel.history(limit=None) if m.attachments
            ]
            for message in race_songs_messages:
                for attachment in message.attachments:
                    local_path = os.path.join(
                        RADIO_PATH, "race_songs", attachment.filename
                    )
                    await attachment.save(local_path)

    async def game_request_song(self, song_name, requester):
        channel = self.bot.get_channel(GAME_ANNOUNCEMENTS_CHANNEL_ID)
        try:
            title, _ = await self.request_song(song_name, requester)
            await channel.send(f"Queued {title} for you, {requester}!")
            await announce_in_game(
                self.bot.http_session,
                f'Queued "{title}" for you, {requester}!',
                color="FEE75C",
            )
        except Exception as e:
            await channel.send(f"Failed to queue {song_name} for {requester}: {e}")

    async def game_queue_trending(self, requester):
        channel = self.bot.get_channel(GAME_ANNOUNCEMENTS_CHANNEL_ID)
        try:
            song_query = await self._pick_trending_song()
            title, _ = await self.request_song(
                song_query,
                requester="DJ Annie",
                discord_id=None,
                bypass_throttling=True,
            )
            self.db.add_auto_queue(song_title=str(title))
            await channel.send(f'🎵 {requester} triggered a trending song: "{title}"!')
            await announce_in_game(
                self.bot.http_session,
                f'Queued trending song "{title}" for you, {requester}!',
                color="FEE75C",
            )
        except Exception as e:
            await channel.send(f"Failed to queue trending song for {requester}: {e}")

    async def game_like_song(self, requester):
        metadata = await get_current_song_metadata(self.bot.http_session)
        if not metadata:
            return

        song_info = parse_song_info(metadata)
        if not song_info:
            return

        song_title = song_info["song_title"]
        original_requester = song_info.get("requester", "Unknown")
        self.db.add_like(discord_id=requester, song_title=song_title)

        await announce_in_game(
            self.bot.http_session,
            f'{requester} liked "{song_title}" (requested by {original_requester})!',
            color="FEE75C",
        )

    async def game_dislike_song(self, requester):
        metadata = await get_current_song_metadata(self.bot.http_session)
        if not metadata:
            return

        song_info = parse_song_info(metadata)
        if not song_info:
            return

        song_title = song_info["song_title"]
        original_requester = song_info.get("requester", "Unknown")
        self.db.add_dislike(discord_id=requester, song_title=song_title)

        await announce_in_game(
            self.bot.http_session,
            f'{requester} disliked "{song_title}" (requested by {original_requester}).',
            color="FEE75C",
        )

    async def game_current_song(self, requester):
        metadata = await get_current_song_metadata(self.bot.http_session)
        if not metadata:
            await announce_in_game(
                self.bot.http_session,
                "No song info available right now.",
                color="FEE75C",
            )
            return

        song_info = parse_song_info(metadata)
        if not song_info:
            await announce_in_game(
                self.bot.http_session,
                "No song info available right now.",
                color="FEE75C",
            )
            return

        song_title = song_info["song_title"]
        original_requester = song_info.get("requester", "Unknown")
        await announce_in_game(
            self.bot.http_session,
            f'Now playing: "{song_title}" (requested by {original_requester})',
            color="FEE75C",
        )

    async def game_playlist_play(self, requester: str, playlist_name: str):
        """Handle /playlist_play from in-game chat."""
        channel = self.bot.get_channel(GAME_ANNOUNCEMENTS_CHANNEL_ID)
        # In-game users are identified by player name (same as game_like_song)
        playlist = self.db.get_playlist_by_name(
            discord_id=requester, name=playlist_name
        )
        if not playlist:
            # Fall back to any owner's playlist with this name (shared play)
            matches = self.db.find_playlists_by_name(playlist_name)
            playlist = matches[0] if matches else None
        if not playlist:
            msg = f"Playlist '{playlist_name}' not found, {requester}."
            if channel:
                await channel.send(msg)
            await announce_in_game(self.bot.http_session, msg, color="FEE75C")
            return

        songs = self.db.get_playlist_songs(playlist["id"])
        if not songs:
            msg = f"Playlist '{playlist['name']}' is empty, {requester}."
            if channel:
                await channel.send(msg)
            await announce_in_game(self.bot.http_session, msg, color="FEE75C")
            return

        capped = min(len(songs), self.PLAYLIST_PLAY_CAP)
        msg = f"Queueing {capped} song(s) from '{playlist['name']}' for {requester}. Each download takes ~30-60s, hang tight!"
        if channel:
            await channel.send(msg)
        await announce_in_game(self.bot.http_session, msg, color="FEE75C")

        async def ingame_notify(msg: str):
            if channel:
                await channel.send(msg)
            await announce_in_game(self.bot.http_session, msg)

        await self._play_user_playlist(songs, requester, ingame_notify)

    # --- Commands ---

    @app_commands.command(name="update_jingles", description="Update jingles")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def update_jingles_discord(self, interaction: discord.Interaction):
        await interaction.response.defer()
        # This calls the task method directly? Wait, task is a loop object.
        # The original code called `client.update_jingles()` but `update_jingles` was decorated with @tasks.loop.
        # Calling a loop object calls its `__call__` which runs it immediately once? No, tasks.loop is not callable like that.
        # Actually in discord.py tasks, `update_jingles.coro(self)` might work or `await update_jingles()` if it wasn't started?
        # Re-reading original radio.py logic: `@tasks.loop` `async def update_jingles(self):`.
        # `await client.update_jingles()`... wait, if `client.update_jingles` is the loop object, awaiting it is valid?
        # No, you usually can't await a Loop object.
        # However, we can extract the function and run it manually.
        # Let's extract the core logic to a helper if we want to trigger it manually.
        # For now, I'll extract logic from the loop body to `_update_jingles_logic` and call that.
        await self._update_jingles_logic()
        await interaction.followup.send("Updated")

    @app_commands.command(name="post_gazette", description="Generate a gazette")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def gazette_cmd(self, interaction: discord.Interaction, prompt: str = ""):
        await interaction.response.defer()
        try:
            gazette = await self.generate_gazette_content(prompt=prompt)
        except Exception as e:
            await interaction.followup.send(f"Failed: {e}")
            return

        for chunk in split_markdown(gazette):
            await interaction.followup.send(chunk)

    @app_commands.command(
        name="create_segment", description="Create a custom DJ Annie radio segment"
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def create_segment_cmd(self, interaction: discord.Interaction, topic: str):
        await interaction.response.defer()

        try:
            transcript, audio_bytes = await self.generate_segment(topic)
        except Exception as e:
            await interaction.followup.send(f"Failed to generate segment: {e}")
            return

        # Save to jingles directory
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"segment_{timestamp}.mp3"
        local_path = os.path.join(JINGLES_PATH, filename)
        with open(local_path, "wb") as f:
            f.write(audio_bytes)

        # Upload to Discord and reply with both transcript and audio
        await interaction.followup.send(
            content=f"**Segment created!**\n\n{transcript[:1900]}",
            file=discord.File(BytesIO(audio_bytes), filename=filename),
        )

    @app_commands.command(
        name="create_track",
        description="Generate a custom TTS audio track for the radio playlist",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def create_track_cmd(
        self,
        interaction: discord.Interaction,
        topic: str,
        duration: str = "1-2 minutes",
    ):
        await interaction.response.defer()

        try:
            transcript, audio_bytes = await self.generate_track(topic, duration)
        except Exception as e:
            await interaction.followup.send(f"Failed to generate track: {e}")
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"track_{timestamp}.mp3"

        # Store pending for confirmation
        track_id = str(uuid.uuid4())
        self._pending_tracks[track_id] = (transcript, audio_bytes)

        view = TrackConfirmView(self, track_id, filename)
        await interaction.followup.send(
            content=f"**Track preview:**\n\n{transcript[:1800]}\n\n*Click Confirm to add to the playlist, or Cancel to discard.*",
            file=discord.File(BytesIO(audio_bytes), filename=filename),
            view=view,
        )

    @app_commands.command(
        name="create_talkshow",
        description="Generate a two-speaker radio talkshow segment",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def create_talkshow_cmd(
        self,
        interaction: discord.Interaction,
        topic: str,
        duration: str = "1-2 minutes",
    ):
        # Allow admins or DJ role
        member = interaction.user
        is_admin = (
            member.guild_permissions.administrator
            if hasattr(member, "guild_permissions")
            else False
        )
        is_dj = (
            any(r.id == DJ_ROLE_ID for r in member.roles)
            if hasattr(member, "roles")
            else False
        )
        if not is_admin and not is_dj:
            await interaction.response.send_message(
                "Only admins and DJs can create talkshow segments.", ephemeral=True
            )
            return

        await interaction.response.defer()

        try:
            transcript, audio_bytes = await self.generate_talkshow(topic, duration)
        except Exception as e:
            await interaction.followup.send(f"Failed to generate talkshow: {e}")
            return

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"talkshow_{timestamp}.mp3"

        # Store pending for confirmation (reuse track confirm flow)
        track_id = str(uuid.uuid4())
        self._pending_tracks[track_id] = (transcript, audio_bytes)

        view = TrackConfirmView(self, track_id, filename)
        await interaction.followup.send(
            content=f"**Talkshow preview:**\n\n{transcript[:1800]}\n\n*Click Confirm to add to the playlist, or Cancel to discard.*",
            file=discord.File(BytesIO(audio_bytes), filename=filename),
            view=view,
        )

    @app_commands.command(
        name="voice_announce",
        description="Speak a message over the radio via TTS (Admin only)",
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def voice_announce_cmd(self, interaction: discord.Interaction, message: str):
        await interaction.response.defer()
        try:
            success = await self._insert_tts_on_radio(message)
            if success:
                await interaction.followup.send(
                    f"🎙️ Voice announcement queued! It will play on the radio shortly.\n\n> {message[:500]}"
                )
            else:
                await interaction.followup.send("Failed to insert voice announcement.")
        except Exception as e:
            await interaction.followup.send(f"Failed: {e}")

    # --- Wiki slash commands ---

    def _check_dj(self, interaction: discord.Interaction) -> bool:
        """Check if the interaction user has the DJ role."""
        member = interaction.user
        return (
            any(r.id == DJ_ROLE_ID for r in member.roles)
            if isinstance(member, discord.Member)
            else False
        )

    @wiki_group.command(
        name="lint", description="Run wiki lint (orphan/stale/missing link scan)"
    )
    async def wiki_lint_cmd(self, interaction: discord.Interaction):
        if not self._check_dj(interaction):
            await interaction.response.send_message(
                "Only DJs can use wiki commands.", ephemeral=True
            )
            return
        if not self._wiki_lint or not self._wiki_storage:
            await interaction.response.send_message(
                "Wiki not initialized.", ephemeral=True
            )
            return
        await interaction.response.defer()
        try:
            report = self._wiki_lint.run_lint(auto_fix=True)
            total_issues = (
                len(report.get("orphans", []))
                + len(report.get("stale", []))
                + len(report.get("missing_links", []))
                + len(report.get("inactive_players", []))
            )
            fixes = len(report.get("fixes_applied", []))
            lines = [
                f"Wiki lint complete: {total_issues} issues found, {fixes} auto-fixed.",
                f"- Orphans: {len(report.get('orphans', []))}",
                f"- Stale pages: {len(report.get('stale', []))}",
                f"- Missing links: {len(report.get('missing_links', []))}",
                f"- Inactive players: {len(report.get('inactive_players', []))}",
            ]
            await interaction.followup.send("\n".join(lines))
        except Exception as e:
            await interaction.followup.send(f"Lint failed: {e}")

    @wiki_group.command(name="stats", description="Show wiki statistics")
    async def wiki_stats_cmd(self, interaction: discord.Interaction):
        if not self._check_dj(interaction):
            await interaction.response.send_message(
                "Only DJs can use wiki commands.", ephemeral=True
            )
            return
        if not self._wiki_storage:
            await interaction.response.send_message(
                "Wiki not initialized.", ephemeral=True
            )
            return
        await interaction.response.defer()
        try:
            stats = self._wiki_storage.get_stats()
            lines = [
                "**Wiki Stats**",
                f"- Total pages: {stats.get('total_pages', 0)}",
                f"- Categories: {stats.get('total_categories', 0)}",
                f"- Total sources: {stats.get('total_sources', 0)}",
                f"- Total links: {stats.get('total_links', 0)}",
                f"- Log entries: {stats.get('total_log_entries', 0)}",
            ]
            if stats.get("latest_update"):
                lines.append(f"- Latest update: {stats['latest_update']}")
            pending = len(self._wiki_pending_conversations)
            if pending:
                lines.append(f"- Pending ingest queue: {pending}")
            await interaction.followup.send("\n".join(lines))
        except Exception as e:
            await interaction.followup.send(f"Stats failed: {e}")

    @wiki_group.command(name="export", description="Export wiki to markdown files")
    async def wiki_export_cmd(self, interaction: discord.Interaction):
        if not self._check_dj(interaction):
            await interaction.response.send_message(
                "Only DJs can use wiki commands.", ephemeral=True
            )
            return
        if not self._wiki_exporter:
            await interaction.response.send_message(
                "Wiki exporter not initialized.", ephemeral=True
            )
            return
        await interaction.response.defer()
        try:
            summary = await asyncio.to_thread(self._wiki_exporter.export_all)
            await interaction.followup.send(
                f"Wiki exported: {summary.get('pages_exported', 0)} page(s) "
                f"to `{summary.get('output_dir', '')}`."
            )
        except Exception as e:
            await interaction.followup.send(f"Export failed: {e}")

    @wiki_group.command(name="synth", description="Generate weekly wiki synthesis")
    async def wiki_synth_cmd(self, interaction: discord.Interaction):
        if not self._check_dj(interaction):
            await interaction.response.send_message(
                "Only DJs can use wiki commands.", ephemeral=True
            )
            return
        if not self._wiki_synthesizer:
            await interaction.response.send_message(
                "Wiki synthesizer not initialized.", ephemeral=True
            )
            return
        await interaction.response.defer()
        try:
            page = await self._wiki_synthesizer.generate_weekly_synthesis()
            if page is None:
                await interaction.followup.send(
                    "No synthesis written — nothing notable happened this week."
                )
            else:
                await interaction.followup.send(
                    f"Synthesis page written: **{page.get('title', 'synthesis')}** "
                    f"(id={page.get('id', '?')})."
                )
        except Exception as e:
            await interaction.followup.send(f"Synthesis failed: {e}")

    @app_commands.command(name="song_request", description="Submit a song request")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def song_request_cmd(
        self, interaction: discord.Interaction, song_or_youtube_link: str
    ):
        await interaction.response.defer(ephemeral=True)
        member = interaction.user
        # pyrefly: ignore [missing-attribute]
        is_dj = any(r.id == DJ_ROLE_ID for r in member.roles)

        try:
            response = await self._agent_song_request(
                query=song_or_youtube_link,
                requester_name=interaction.user.display_name,
                requester_id=str(interaction.user.id),
                is_dj=is_dj,
            )
            await interaction.followup.send(response, ephemeral=True)
        except Exception as e:
            await interaction.followup.send(f"Failed: {e}", ephemeral=True)

    @app_commands.command(name="like", description="Like the currently playing song")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def like_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        metadata = await get_current_song_metadata(self.bot.http_session)
        if not metadata:
            await interaction.followup.send(
                "No song is currently playing.", ephemeral=True
            )
            return

        song_info = parse_song_info(metadata)
        if not song_info:
            await interaction.followup.send(
                "Could not identify the current song.", ephemeral=True
            )
            return

        song_title = song_info["song_title"]
        # Unfortunately liquidsoap doesn't always give us the URL,
        # but we have the title which is our primary key for likes

        self.db.add_like(discord_id=str(interaction.user.id), song_title=song_title)

        await interaction.followup.send(f"❤️ Liked **{song_title}**!", ephemeral=True)

    @app_commands.command(
        name="dislike", description="Dislike the currently playing song"
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def dislike_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        metadata = await get_current_song_metadata(self.bot.http_session)
        if not metadata:
            await interaction.followup.send(
                "No song is currently playing.", ephemeral=True
            )
            return

        song_info = parse_song_info(metadata)
        if not song_info:
            await interaction.followup.send(
                "Could not identify the current song.", ephemeral=True
            )
            return

        song_title = song_info["song_title"]

        self.db.add_dislike(discord_id=str(interaction.user.id), song_title=song_title)

        await interaction.followup.send(
            f"👎 Disliked **{song_title}**.", ephemeral=True
        )

    @app_commands.command(
        name="list_likes", description="List song likes and unlikes (Admin only)"
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def list_likes_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        stats = self.db.get_all_song_stats()
        if not stats:
            await interaction.followup.send(
                "No likes or unlikes recorded yet.", ephemeral=True
            )
            return

        lines = ["# 📻 Song Popularity Stats\n"]
        for s in stats:
            title = s["song_title"]
            likes = s["like_count"]
            dislikes = s["dislike_count"]
            if likes > 0 or dislikes > 0:
                lines.append(f"- **{title}**: ❤️ {likes} | 👎 {dislikes}")

        content = "\n".join(lines)
        for chunk in split_markdown(content):
            await interaction.followup.send(chunk, ephemeral=True)

    @app_commands.command(
        name="top_likes", description="See the most liked songs on the radio"
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def top_likes_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        top = self.db.get_top_liked_songs(limit=10)
        if not top:
            await interaction.followup.send(
                "No songs have been liked yet.", ephemeral=True
            )
            return
        lines = ["**❤️ Most Liked Songs**\n"]
        for i, s in enumerate(top, 1):
            lines.append(f"{i}. **{s['song_title']}** — ❤️ {s['like_count']}")
        await interaction.followup.send("\n".join(lines), ephemeral=True)

    @app_commands.command(
        name="recompile_playlist", description="Recompile radio playlist"
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def recompile_playlist_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        self.bot.loop.create_task(self.compile_playlist())
        await interaction.followup.send("Update queued", ephemeral=True)

    @app_commands.command(name="regenerate_news", description="Regenerate news")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def regenerate_news_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self._update_news_logic()
        await interaction.followup.send("Updated")

    @app_commands.command(
        name="queue_trending", description="Queue a trending song from the charts"
    )
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_permissions(administrator=True)
    async def queue_trending_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            song_query = await self._pick_trending_song()
            title, _ = await self.request_song(
                song_query,
                requester="DJ Annie",
                discord_id=None,
                bypass_throttling=True,
            )
            self.db.add_auto_queue(song_title=str(title))
            await interaction.followup.send(f"🎵 Auto-queued **{title}**!")
        except Exception as e:
            await interaction.followup.send(f"Failed: {e}")

    @app_commands.command(name="skip_radio_track", description="Skip a radio track")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    async def skip_radio_track(self, interaction: discord.Interaction):
        await interaction.response.send_message("Skipping", ephemeral=True)
        self.bot.loop.create_task(
            self.lq.skip_current_track(self.bot.http_session, "song_requests")
        )

    # --- Playlist Commands (group: /playlist <subcommand>) ---

    @playlist_group.command(name="create", description="Create a new playlist")
    async def playlist_create_cmd(self, interaction: discord.Interaction, name: str):
        await interaction.response.defer(ephemeral=True)
        try:
            self.db.create_playlist(discord_id=str(interaction.user.id), name=name)
            await interaction.followup.send(
                f"✅ Created playlist **{name.strip().lower()}**!", ephemeral=True
            )
        except Exception as e:
            await interaction.followup.send(f"Failed: {e}", ephemeral=True)

    @playlist_group.command(name="delete", description="Delete one of your playlists")
    async def playlist_delete_cmd(self, interaction: discord.Interaction, name: str):
        await interaction.response.defer(ephemeral=True)
        deleted = self.db.delete_playlist(
            discord_id=str(interaction.user.id), name=name
        )
        if deleted:
            await interaction.followup.send(
                f"🗑️ Deleted playlist **{name.strip().lower()}** and all its songs.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"Playlist '{name}' not found.", ephemeral=True
            )

    @playlist_group.command(
        name="add", description="Add a song to one of your playlists"
    )
    async def playlist_add_cmd(
        self, interaction: discord.Interaction, playlist: str, song: str
    ):
        await interaction.response.defer(ephemeral=True)
        pl = self.db.get_playlist_by_name(
            discord_id=str(interaction.user.id), name=playlist
        )
        if not pl:
            await interaction.followup.send(
                f"Playlist '{playlist}' not found. Create it first with `/playlist create`.",
                ephemeral=True,
            )
            return
        self.db.add_song_to_playlist(pl["id"], song_query=song, song_title=song)
        await interaction.followup.send(
            f"🎵 Added **{song}** to playlist **{pl['name']}**!", ephemeral=True
        )

    @playlist_group.command(
        name="remove", description="Remove a song from one of your playlists"
    )
    async def playlist_remove_cmd(
        self, interaction: discord.Interaction, playlist: str, song_title: str
    ):
        await interaction.response.defer(ephemeral=True)
        pl = self.db.get_playlist_by_name(
            discord_id=str(interaction.user.id), name=playlist
        )
        if not pl:
            await interaction.followup.send(
                f"Playlist '{playlist}' not found.", ephemeral=True
            )
            return
        removed = self.db.remove_song_from_playlist(pl["id"], song_title=song_title)
        if removed:
            await interaction.followup.send(
                f"Removed **{song_title}** from **{pl['name']}**.", ephemeral=True
            )
        else:
            await interaction.followup.send(
                f"Song '{song_title}' not found in playlist '{pl['name']}'.",
                ephemeral=True,
            )

    @playlist_group.command(
        name="edit",
        description="Edit one of your playlists — remove, reorder, rename, clear",
    )
    @app_commands.autocomplete(name=playlist_name_autocomplete)
    async def playlist_edit_cmd(self, interaction: discord.Interaction, name: str):
        await interaction.response.defer(ephemeral=True)
        pl = self.db.get_playlist_by_name(
            discord_id=str(interaction.user.id), name=name
        )
        if not pl:
            await interaction.followup.send(
                f"Playlist '{name}' not found among your playlists "
                "(`/playlist edit` edits your own playlists).",
                ephemeral=True,
            )
            return
        view = PlaylistEditView(self, pl)
        await interaction.followup.send(
            view._panel_text(), view=view, ephemeral=True
        )

    async def _resolve_playlist(
        self, interaction: discord.Interaction, name: str
    ) -> tuple[dict | None, list[dict]]:
        """Own playlist first, then any owner's playlist with the same name."""
        pl = self.db.get_playlist_by_name(
            discord_id=str(interaction.user.id), name=name
        )
        if pl:
            return pl, [pl]
        matches = self.db.find_playlists_by_name(name)
        return (matches[0] if matches else None), matches

    def _owner_display(self, discord_id: str, interaction: discord.Interaction) -> str:
        """Human name for a playlist owner (Discord id or legacy display name)."""
        raw = str(discord_id)
        try:
            uid = int(raw)
        except ValueError:
            return raw
        member = interaction.guild.get_member(uid) if interaction.guild else None
        return member.display_name if member else raw

    @playlist_group.command(
        name="view", description="View songs in one of your playlists"
    )
    @app_commands.autocomplete(name=playlist_name_autocomplete)
    async def playlist_view_cmd(self, interaction: discord.Interaction, name: str):
        await interaction.response.defer(ephemeral=True)
        pl, _matches = await self._resolve_playlist(interaction, name)
        if not pl:
            await interaction.followup.send(
                f"Playlist '{name}' not found.", ephemeral=True
            )
            return
        songs = self.db.get_playlist_songs(pl["id"])
        if not songs:
            await interaction.followup.send(
                f"Playlist **{pl['name']}** is empty.", ephemeral=True
            )
            return
        owner_note = ""
        if str(pl["discord_id"]) != str(interaction.user.id):
            owner_note = f" (by {self._owner_display(pl['discord_id'], interaction)})"
        lines = [f"{s['position']}. {s['song_title']}" for s in songs]
        await interaction.followup.send(
            f"📋 **{pl['name']}**{owner_note} ({len(songs)} songs):\n" + "\n".join(lines),
            ephemeral=True,
        )

    @playlist_group.command(name="list", description="List all your playlists")
    async def playlist_list_cmd(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        playlists = self.db.get_playlists(discord_id=str(interaction.user.id))
        if not playlists:
            await interaction.followup.send(
                "You don't have any playlists yet. Use `/playlist create` to make one!",
                ephemeral=True,
            )
            return
        lines = [f"- **{p['name']}** ({p['song_count']} songs)" for p in playlists]
        await interaction.followup.send(
            "📻 **Your Playlists:**\n" + "\n".join(lines), ephemeral=True
        )

    @playlist_group.command(
        name="play", description="Queue all songs from a playlist (any owner)"
    )
    @app_commands.autocomplete(name=playlist_name_autocomplete)
    async def playlist_play_cmd(self, interaction: discord.Interaction, name: str):
        await interaction.response.defer(ephemeral=True)
        pl, matches = await self._resolve_playlist(interaction, name)
        if not pl:
            await interaction.followup.send(
                f"Playlist '{name}' not found.", ephemeral=True
            )
            return
        songs = self.db.get_playlist_songs(pl["id"])
        if not songs:
            await interaction.followup.send(
                f"Playlist **{pl['name']}** is empty.", ephemeral=True
            )
            return
        owner_note = ""
        if str(pl["discord_id"]) != str(interaction.user.id):
            owner_note = f" (by {self._owner_display(pl['discord_id'], interaction)})"
            if len(matches) > 1:
                owner_note += (
                    f" — {len(matches)} playlists share this name; playing the oldest"
                )
        capped = min(len(songs), self.PLAYLIST_PLAY_CAP)
        await interaction.followup.send(
            f"🎶 Queueing {capped} song(s) from **{pl['name']}**{owner_note}. Each download takes ~30-60s — I'll notify you as each one is ready!",
            ephemeral=True,
        )

        async def discord_notify(msg: str):
            await interaction.followup.send(msg, ephemeral=True)

        self.bot.loop.create_task(
            self._play_user_playlist(
                songs, interaction.user.display_name, discord_notify
            )
        )

    @playlist_group.command(
        name="elevate",
        description="Promote a song to the permanent base radio playlist",
    )
    async def playlist_elevate_cmd(self, interaction: discord.Interaction, song: str):
        # Check DJ role
        if not any(r.id == DJ_ROLE_ID for r in interaction.user.roles):
            await interaction.response.send_message(
                "Only DJs can elevate songs to the base playlist.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True)

        async def discord_notify(msg: str):
            await interaction.followup.send(msg, ephemeral=True)

        self.bot.loop.create_task(
            self._fire_and_forget_playlist_add(song, discord_notify)
        )
        await interaction.followup.send(
            f"Elevating **{song}** to the base playlist...", ephemeral=True
        )

    @app_commands.command(name="set_event_mode", description="Set event mode")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_any_role("DJ", "Event Organiser", 1346047801473105950)
    async def set_event_mode(self, interaction: discord.Interaction, state: bool):
        await interaction.response.send_message("Setting event mode")
        state_str = "true" if state else "false"
        self.bot.loop.create_task(
            self.lq.set_var(self.bot.http_session, "event_mode", state_str)
        )
        self.bot.loop.create_task(
            self.lq.set_var(self.bot.http_session, "race_mode", "false")
        )

    @app_commands.command(name="set_race_mode", description="Set race mode")
    @app_commands.guilds(discord.Object(id=GUILD_ID))
    @app_commands.checks.has_any_role("DJ", "Event Organiser", 1346047801473105950)
    async def set_race_mode(self, interaction: discord.Interaction, state: bool):
        await interaction.response.send_message("Setting race mode")
        state_str = "true" if state else "false"
        self.bot.loop.create_task(
            self.lq.set_var(self.bot.http_session, "race_mode", state_str)
        )

    # --- Tasks ---

    @tasks.loop(minutes=5)
    async def sync_event_jingles(self):
        """Install/remove a DJ Annie jingle for each Django ScheduledEvent."""
        rows = await asyncio.to_thread(fetch_scheduled_events)
        now = datetime.now(UTC)
        wanted: dict[int, dict] = {}
        for row in rows:
            end = row["end_time"]
            if end is not None and end.tzinfo is None:
                end = end.replace(tzinfo=UTC)
            if end is None or end > now - EVENT_JINGLE_GRACE:
                wanted[row["id"]] = row

        try:
            installed = os.listdir(JINGLES_PATH)
        except FileNotFoundError:
            installed = []
        for filename in installed:
            match = EVENT_JINGLE_RE.fullmatch(filename)
            if not match or int(match.group(1)) in wanted:
                continue
            try:
                os.unlink(os.path.join(JINGLES_PATH, filename))
                self.db.db["generated_jingles"].delete_where(
                    "audio_filename = ?", [filename]
                )
                log.info("Removed event jingle %s", filename)
            except OSError as exc:
                log.warning("Failed to remove event jingle %s: %s", filename, exc)

        for se_id, row in wanted.items():
            filename = f"AMC-SE-{se_id}.mp3"
            existing = list(
                self.db.db["generated_jingles"].rows_where(
                    "audio_filename = ?", [filename]
                )
            )
            if existing:
                continue
            start = row["start_time"]
            if start.tzinfo is None:
                start = start.replace(tzinfo=UTC)
            script = build_event_jingle_script(row["name"], start)
            try:
                audio = await asyncio.to_thread(
                    tts_dispatch, script, use_markup=True
                )
            except Exception as exc:  # noqa: BLE001
                log.error("Event jingle TTS failed for SE %s: %s", se_id, exc)
                continue
            try:
                os.makedirs(JINGLES_PATH, exist_ok=True)
                path = os.path.join(JINGLES_PATH, filename)
                await asyncio.to_thread(_write_event_jingle, path, audio)
                self.db.add_jingle(script=script, audio_filename=filename)
                log.info("Installed event jingle %s", filename)
            except OSError as exc:
                log.warning("Failed to install event jingle %s: %s", filename, exc)

    @sync_event_jingles.before_loop
    async def before_sync_event_jingles(self):
        await self.bot.wait_until_ready()

    async def _update_jingles_logic(self):
        channel = self.bot.get_channel(JINGLES_CHANNEL_ID)
        i = 0
        async for jingle, jingle_audio in self.generate_jingles_gen():
            filename = f"jingle{i}.mp3"
            with open(os.path.join(JINGLES_PATH, filename), "wb") as f:
                f.write(jingle_audio)

            # Persist to DB
            self.db.add_jingle(script=jingle, audio_filename=filename)

            if channel:
                self.bot.loop.create_task(
                    channel.send(
                        jingle[:2000],
                        file=discord.File(BytesIO(jingle_audio), filename=filename),
                    )
                )
            i += 1

    @tasks.loop(
        time=[
            dt_time(hour=0, minute=30, tzinfo=timezone.utc),
            dt_time(hour=5, minute=00, tzinfo=timezone.utc),
            dt_time(hour=8, minute=00, tzinfo=timezone.utc),
            dt_time(hour=11, minute=00, tzinfo=timezone.utc),
            dt_time(hour=15, minute=00, tzinfo=timezone.utc),
            dt_time(hour=19, minute=00, tzinfo=timezone.utc),
        ]
    )
    async def update_jingles(self):
        await self._update_jingles_logic()

    @update_jingles.before_loop
    async def before_update_jingles(self):
        await self.bot.wait_until_ready()

    @update_jingles.error
    async def update_jingles_error(self, error):
        log.error(f"update_jingles task error: {error}", exc_info=error)

    @tasks.loop(time=dt_time(hour=0, minute=30, tzinfo=timezone.utc))
    async def post_gazette_task(self):
        gazette = await self.generate_gazette_content()
        chan = self.bot.get_channel(GENERAL_CHANNEL_ID)
        if chan:
            for chunk in split_markdown(gazette):
                await chan.send(chunk)

    @post_gazette_task.before_loop
    async def before_post_gazette_task(self):
        await self.bot.wait_until_ready()

    # --- Auto-Queue Trending Songs ---

    FALLBACK_QUERIES = [
        "top driving songs",
        "best road trip songs",
        "popular chill songs",
        "indie rock hits",
        "classic rock driving",
        "summer hits playlist",
        "feel good songs",
        "upbeat pop songs",
    ]

    # Tags for tag.gettoptracks — driving/radio-friendly genres
    LASTFM_TAGS = [
        "rock",
        "pop",
        "indie",
        "electronic",
        "hip-hop",
        "r&b",
        "alternative",
        "classic rock",
        "soul",
        "funk",
        "dance",
        "80s",
        "90s",
        "chill",
        "driving",
        "summer",
    ]

    # Countries for geo.gettoptracks — ASEAN + popular music markets
    LASTFM_COUNTRIES = [
        "Thailand",
        "Indonesia",
        "Malaysia",
        "Philippines",
        "Vietnam",
        "Singapore",
        "Japan",
        "South Korea",
        "United States",
        "United Kingdom",
        "Australia",
    ]

    async def _pick_trending_song(self) -> str:
        """Pick a random song from Last.fm using varied API methods for diversity.

        Randomly selects between three Last.fm sources to avoid repeating
        the same small pool of global chart tracks:
          - 60% tag.gettoptracks (genre-based discovery)
          - 25% chart.gettoptracks with random page 1-5
          - 15% geo.gettoptracks (regional discovery)
        """
        try:
            url = "https://ws.audioscrobbler.com/2.0/"
            roll = random.random()

            if roll < 0.60:
                # Genre-based discovery
                tag = random.choice(self.LASTFM_TAGS)
                params = {
                    "method": "tag.gettoptracks",
                    "tag": tag,
                    "api_key": LASTFM_API_KEY,
                    "format": "json",
                    "limit": 50,
                }
                log.debug(f"Last.fm source: tag.gettoptracks (tag={tag})")
            elif roll < 0.85:
                # Global chart with random page for deeper discovery
                page = random.randint(1, 5)
                params = {
                    "method": "chart.gettoptracks",
                    "page": page,
                    "api_key": LASTFM_API_KEY,
                    "format": "json",
                    "limit": 50,
                }
                log.debug(f"Last.fm source: chart.gettoptracks (page={page})")
            else:
                # Regional discovery
                country = random.choice(self.LASTFM_COUNTRIES)
                params = {
                    "method": "geo.gettoptracks",
                    "country": country,
                    "api_key": LASTFM_API_KEY,
                    "format": "json",
                    "limit": 50,
                }
                log.debug(f"Last.fm source: geo.gettoptracks (country={country})")

            async with self.bot.http_session.get(url, params=params) as resp:
                data = await resp.json()

            tracks = data["tracks"]["track"]

            # Filter out songs auto-queued in the last 24 hours
            recent_auto = self.db.get_recent_auto_queued(hours=24)
            recent_titles = {r["song_title"].lower() for r in recent_auto}
            def _within_duration_cap(t):
                # Last.fm duration is often missing/0; only filter when present.
                # Keeps oversize tracks (e.g. Thriller, 13m) out of the pick so
                # auto-queue doesn't burn a cycle on a guaranteed rejection.
                try:
                    dur = int(t.get("duration") or 0)
                except (TypeError, ValueError):
                    return True
                return dur == 0 or dur <= 600

            candidates = [
                t
                for t in tracks
                if f"{t['artist']['name']} - {t['name']}".lower() not in recent_titles
                and _within_duration_cap(t)
            ]
            if not candidates:
                candidates = tracks  # fallback to full list if all filtered

            track = random.choice(candidates)
            return f"{track['artist']['name']} - {track['name']}"
        except Exception as e:
            log.warning(f"Last.fm fetch failed, using fallback: {e}")
            return f"ytsearch:{random.choice(self.FALLBACK_QUERIES)}"

    @tasks.loop(minutes=20)
    async def auto_queue_trending(self):
        """Queue a trending song only if the request queue is empty."""
        try:
            queue_len = await self.lq.get_queue_length(
                self.bot.http_session, "song_requests"
            )
            if queue_len is not None and queue_len > 0:
                log.info(f"Skipping auto-queue: {queue_len} song(s) already in queue")
                return

            song_query = await self._pick_trending_song()
            try:
                title, _ = await self.request_song(
                    song_query,
                    requester="DJ Annie",
                    discord_id=None,
                    bypass_throttling=True,
                )
                self.db.add_auto_queue(song_title=str(title))
                log.info(f"Auto-queued trending song: {title}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # e.g. "X is too long (13m). Max duration is 10 minutes" — the
                # trending picker has no duration data, so oversize chart
                # tracks error here instead of queueing. Log and let the next
                # cycle pick a different song.
                log.warning(f"Auto-queue candidate rejected, will retry next cycle: {e}")
        except Exception as e:
            log.error(f"Failed to auto-queue trending song: {e}")

    @auto_queue_trending.before_loop
    async def before_auto_queue_trending(self):
        await self.bot.wait_until_ready()

    @staticmethod
    def _compute_activity_tier(players: int, queue_len: int | None) -> str:
        """Classify server radio activity into idle / normal / busy."""
        if queue_len is None:
            return "busy"
        if queue_len == 0 and players <= 2:
            return "idle"
        if queue_len <= 2 and players <= 4:
            return "normal"
        return "busy"

    @tasks.loop(seconds=SONG_ACTIVITY_REFRESH_SECONDS)
    async def refresh_activity(self):
        """Refresh the cached server activity snapshot for adaptive throttling."""
        try:
            player_resp = await game_api_request(
                self.bot.http_session, "/player/count"
            )
            num_players = (
                (player_resp.get("data") or {}).get("num_players")
                if isinstance(player_resp, dict)
                else None
            )
            if num_players is None:
                log.warning(
                    "Activity refresh: missing num_players in /player/count response"
                )
                return
            players = int(num_players)

            queue_len = await self.lq.get_queue_length(
                self.bot.http_session, "song_requests"
            )
            if queue_len is None:
                log.warning("Activity refresh: get_queue_length returned None")
                return
            queue_len = int(queue_len)

            tier = self._compute_activity_tier(players, queue_len)
            self._activity = {
                "players": players,
                "queue_len": queue_len,
                "tier": tier,
                "ts": time.time(),
            }
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"Activity refresh failed, keeping previous snapshot: {e}")

    @refresh_activity.before_loop
    async def before_refresh_activity(self):
        await self.bot.wait_until_ready()

    # --- Proactive Song Offers ---

    OFFER_AFFIRMATIVE_REPLIES = frozenset(
        {"yes", "yeah", "yep", "sure", "ok", "okay", "please", "go ahead"}
    )
    OFFER_DECLINE_REPLIES = frozenset(
        {"no", "nah", "nope", "nevermind", "never mind", "pass"}
    )

    @staticmethod
    def _normalize_song_title(title: str) -> str:
        """Normalize a song title for case-insensitive cooldown/dedup comparison."""
        return " ".join((title or "").strip().lower().split())

    def _get_excluded_offer_titles(self) -> set[str]:
        """Collect normalized titles currently ineligible for proactive offers."""
        excluded: set[str] = set()
        for title in self.recent_song_queue:
            norm = self._normalize_song_title(str(title))
            if norm:
                excluded.add(norm)
        for title in self.db.get_recent_played_titles(hours=6):
            norm = self._normalize_song_title(title)
            if norm:
                excluded.add(norm)
        for row in self.db.get_recent_auto_queued(hours=24):
            norm = self._normalize_song_title(row.get("song_title", ""))
            if norm:
                excluded.add(norm)
        return excluded

    def _get_requester_habits(self, max_age_seconds: int = 600) -> list[dict]:
        """Return cached requester habit profiles (refreshed every 10 minutes)."""
        now_mono = time.monotonic()
        if (
            self._habits_cached_at > 0.0
            and (now_mono - self._habits_cached_at) < max_age_seconds
        ):
            return self._habits_cache
        self._habits_cache = self.db.get_requester_habits(
            days=30, window_days=FREQUENT_WINDOW_DAYS
        )
        self._habits_cached_at = now_mono
        return self._habits_cache

    def _filter_offer_candidates(
        self,
        online_players: list[str],
        habits: list[dict],
        now: datetime | None = None,
    ) -> list[dict]:
        """Filter habit profiles to eligible online frequent requesters."""
        ref_now = now or datetime.now(timezone.utc)
        online_map = {
            p.strip().lower(): p.strip()
            for p in online_players
            if isinstance(p, str) and p.strip()
        }
        if not online_map:
            return []
        banned = {b.strip().lower() for b in self.banned_requesters if b}
        recent_cutoff = (ref_now - timedelta(hours=FREQUENT_RECENT_HOURS)).isoformat()

        candidates: list[dict] = []
        for habit in habits:
            req_name = (habit.get("requester_name") or "").strip()
            if not req_name:
                continue
            key = req_name.lower()
            if key not in online_map or key in banned:
                continue
            count_window = int(habit.get("count_window") or 0)
            if count_window < FREQUENT_MIN_REQUESTS:
                continue
            last_req = habit.get("last_requested_at") or ""
            if not last_req or last_req < recent_cutoff:
                continue
            canonical_name = online_map[key]
            if self.db.has_recent_offer_for_player(
                canonical_name, hours=OFFER_COOLDOWN_HOURS, now=ref_now
            ):
                continue
            if self.db.get_pending_offer(canonical_name, now=ref_now) is not None:
                continue
            candidate = dict(habit)
            candidate["online_name"] = canonical_name
            candidate["weight"] = max(1, count_window)
            candidates.append(candidate)
        return candidates

    async def _fetch_similar_track(
        self, seed_title: str, excluded_titles: set[str]
    ) -> str | None:
        """Fetch one cooldown-filtered similar track from Last.fm, or None."""
        if not LASTFM_API_KEY or not seed_title:
            return None

        url = "https://ws.audioscrobbler.com/2.0/"
        artist = ""
        track = seed_title.strip()
        if " - " in track:
            artist, track = [part.strip() for part in track.split(" - ", 1)]

        try:
            if not artist:
                search_params = {
                    "method": "track.search",
                    "track": track,
                    "api_key": LASTFM_API_KEY,
                    "format": "json",
                    "limit": 1,
                }
                async with self.bot.http_session.get(url, params=search_params) as resp:
                    search_data = await resp.json()
                matches = (
                    (search_data.get("results") or {})
                    .get("trackmatches", {})
                    .get("track", [])
                )
                if isinstance(matches, dict):
                    matches = [matches]
                if matches:
                    artist = (matches[0].get("artist") or "").strip()
                    track = (matches[0].get("name") or track).strip()

            if not artist or not track:
                return None

            sim_params = {
                "method": "track.getSimilar",
                "artist": artist,
                "track": track,
                "autocorrect": 1,
                "api_key": LASTFM_API_KEY,
                "format": "json",
                "limit": 20,
            }
            async with self.bot.http_session.get(url, params=sim_params) as resp:
                sim_data = await resp.json()
            raw_tracks = (sim_data.get("similartracks") or {}).get("track", [])
            if isinstance(raw_tracks, dict):
                raw_tracks = [raw_tracks]

            candidates: list[str] = []
            for item in raw_tracks:
                item_artist = item.get("artist")
                if isinstance(item_artist, dict):
                    item_artist = item_artist.get("name", "")
                item_name = item.get("name", "")
                if not item_artist or not item_name:
                    continue
                formatted = f"{str(item_artist).strip()} - {str(item_name).strip()}"
                if self._normalize_song_title(formatted) not in excluded_titles:
                    candidates.append(formatted)

            if not candidates:
                # Fallback: artist.getSimilar -> artist.getTopTracks
                art_params = {
                    "method": "artist.getSimilar",
                    "artist": artist,
                    "api_key": LASTFM_API_KEY,
                    "format": "json",
                    "limit": 5,
                }
                async with self.bot.http_session.get(url, params=art_params) as resp:
                    art_data = await resp.json()
                sim_artists = (art_data.get("similarartists") or {}).get("artist", [])
                if isinstance(sim_artists, dict):
                    sim_artists = [sim_artists]
                for sim_art in sim_artists:
                    sim_art_name = (sim_art.get("name") or "").strip()
                    if not sim_art_name:
                        continue
                    top_params = {
                        "method": "artist.getTopTracks",
                        "artist": sim_art_name,
                        "api_key": LASTFM_API_KEY,
                        "format": "json",
                        "limit": 10,
                    }
                    async with self.bot.http_session.get(
                        url, params=top_params
                    ) as resp:
                        top_data = await resp.json()
                    top_tracks = (top_data.get("toptracks") or {}).get("track", [])
                    if isinstance(top_tracks, dict):
                        top_tracks = [top_tracks]
                    for item in top_tracks:
                        item_name = (item.get("name") or "").strip()
                        if not item_name:
                            continue
                        formatted = f"{sim_art_name} - {item_name}"
                        if self._normalize_song_title(formatted) not in excluded_titles:
                            candidates.append(formatted)
                    if candidates:
                        break

            if not candidates:
                return None
            return random.choice(candidates)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"Last.fm similar-track lookup failed for '{seed_title}': {e}")
            return None

    @staticmethod
    def _format_offer_message(player_name: str, songs: list[str]) -> str:
        """Build a single-sentence in-game offer naming the player and songs."""
        if len(songs) >= 2:
            return (
                f"{player_name} — you've been on a roll. "
                f"Want me to queue {songs[0]}, or something new like {songs[1]}?"
            )
        return (
            f"{player_name} — you've been on a roll. "
            f"Want me to queue {songs[0]}?"
        )

    def _try_handle_offer_reply(self, player_name: str, reply_text: str) -> bool:
        """Check whether an in-game @annie message accepts or declines a pending offer.

        Returns True if the message was consumed as an offer reply, False to
        let it fall through to the normal LLM handler.
        """
        offer = self.db.get_pending_offer(player_name)
        if offer is None:
            return False

        cleaned = re.sub(r"[.!?,]+$", "", (reply_text or "").strip().lower()).strip()
        if cleaned in self.OFFER_AFFIRMATIVE_REPLIES:
            # Mark accepted synchronously before scheduling so a rapid second
            # 'yes' cannot double-queue the same offer.
            self.db.set_offer_status(offer["id"], "accepted")
            self.bot.loop.create_task(self._accept_pending_offer(player_name, offer))
            return True

        if cleaned in self.OFFER_DECLINE_REPLIES:
            self.db.set_offer_status(offer["id"], "declined")
            return True

        return False

    async def _accept_pending_offer(self, player_name: str, offer: dict) -> None:
        """Queue each song in an accepted offer through the normal request_song path."""
        songs = offer.get("songs") or []
        queued: list[str] = []
        failed: list[str] = []

        for song in songs:
            try:
                title, _ = await self.request_song(
                    song,
                    requester=player_name,
                    discord_id=None,
                    bypass_throttling=False,
                )
                queued.append(str(title))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning(
                    f"Proactive offer song '{song}' for {player_name} failed to queue: {e}"
                )
                failed.append(f"{song} ({e})")

        if not queued:
            self.db.set_offer_status(offer["id"], "failed")
            await announce_in_game(
                self.bot.http_session,
                f"Sorry {player_name}, I couldn't queue that offer right now.",
            )
            return

        if failed:
            await announce_in_game(
                self.bot.http_session,
                f"Queued {', '.join(queued)} for {player_name} (couldn't queue {len(failed)} track).",
            )
        else:
            await announce_in_game(
                self.bot.http_session,
                f"Queued {', '.join(queued)} for {player_name}!",
            )

    @tasks.loop(minutes=OFFER_INTERVAL_MIN)
    async def proactive_song_offers(self):
        """Periodically offer 1-2 songs to one weighted-random online frequent requester."""
        if not SONG_OFFERS_ENABLED:
            return
        try:
            # Hard gate: only offer when the request queue is strictly empty.
            queue_len = await self.lq.get_queue_length(
                self.bot.http_session, "song_requests"
            )
            if queue_len is None or queue_len != 0:
                return

            # Global hourly rate limit.
            if self.db.count_offers_since(hours=1) >= OFFER_MAX_PER_HOUR:
                return

            player_resp = await game_api_request(
                self.bot.http_session, "/player/list"
            )
            if not isinstance(player_resp, dict):
                return
            online_players = [
                p.get("name", "")
                for p in (player_resp.get("data") or {}).values()
                if isinstance(p, dict) and p.get("name")
            ]
            if not online_players:
                return

            habits = self._get_requester_habits()
            candidates = self._filter_offer_candidates(online_players, habits)
            if not candidates:
                return

            picked = random.choices(
                candidates, weights=[c["weight"] for c in candidates], k=1
            )[0]

            excluded = self._get_excluded_offer_titles()
            eligible_history = [
                t["song_title"]
                for t in picked.get("top_titles", [])
                if t.get("song_title")
                and self._normalize_song_title(t["song_title"]) not in excluded
            ]
            if not eligible_history:
                return

            history_song = random.choice(eligible_history)
            excluded.add(self._normalize_song_title(history_song))

            songs = [history_song]
            if random.choice([True, False]):
                similar = await self._fetch_similar_track(history_song, excluded)
                if (
                    similar
                    and self._normalize_song_title(similar) not in excluded
                ):
                    songs.append(similar)

            self.db.add_pending_offer(
                picked["online_name"], songs, ttl_minutes=OFFER_TTL_MINUTES
            )
            msg = self._format_offer_message(picked["online_name"], songs)
            await announce_in_game(self.bot.http_session, msg)
            log.info(
                f"Sent proactive song offer to {picked['online_name']}: {songs}"
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning(f"Proactive song offer cycle failed: {e}")

    @proactive_song_offers.before_loop
    async def before_proactive_song_offers(self):
        await self.bot.wait_until_ready()

    async def _update_news_logic(self):
        channel = self.bot.get_channel(DYNAMIC_NEWS_CHANNEL)
        if not channel:
            return
        news = await self.generate_news_content()
        news_audio = await asyncio.to_thread(
            tts_dispatch, discord.utils.remove_markdown(news), use_markup=True
        )
        message = await channel.send(
            news[:2000], file=discord.File(BytesIO(news_audio), filename="news.mp3")
        )

        # Persist to DB
        audio_filename = None
        if message.attachments:
            attachment = message.attachments[0]
            audio_filename = attachment.filename
            local_path = os.path.join(JINGLES_PATH, attachment.filename)
            await attachment.save(local_path)

        self.db.add_news(content=news, audio_filename=audio_filename)

    @tasks.loop(
        time=[
            dt_time(hour=0, minute=45, tzinfo=timezone.utc),
            dt_time(hour=8, minute=30, tzinfo=timezone.utc),
            dt_time(hour=10, minute=0, tzinfo=timezone.utc),
            dt_time(hour=12, minute=30, tzinfo=timezone.utc),
            dt_time(hour=15, minute=0, tzinfo=timezone.utc),
        ]
    )
    async def update_news(self):
        await self._update_news_logic()

    @update_news.before_loop
    async def before_update_news(self):
        await self.bot.wait_until_ready()

    @update_news.error
    async def update_news_error(self, error):
        log.error(f"update_news task error: {error}", exc_info=error)

    # Folders whose tracks count as an "airplay" for the Top 10 Played panel.
    # Jingles, talkshows/PSAs and the event/race jingle beds are excluded.
    PLAY_TRACK_FOLDERS = frozenset(
        {"prev_requests", "cache", "event_songs", "race_songs"}
    )
    # One cap for every place a track name is rendered: now playing, up next,
    # Recently Played and Top Requested. YouTube titles run 100+ chars and
    # Discord wraps them into a wall, so they are clipped in the middle of the
    # tail, not the useful part.
    TRACK_TITLE_MAX_CHARS = 48
    # Cache the requested leaderboard for 5 minutes: it is a DB aggregate, not a
    # per-tick read like the history panel, and requests arrive at human pace.
    TOP_REQUESTED_CACHE_SECONDS = 300.0
    # Same window for the requested panel so both rankings cover one period.
    TOP_REQUESTED_WINDOW_DAYS: int | None = 14
    # DJ Annie's auto-queue writes song_requests rows under this name; they are
    # not member requests and would otherwise dominate the requested list.
    AUTO_QUEUE_REQUESTER = "DJ Annie"

    async def _record_play(self, folder: str, song_title: str) -> None:
        """Log one airing, deduped on the 10s metadata poll.

        The poll runs every 10 seconds for the whole track, so the play is
        written only when the title actually changes. Called on the event loop:
        the sqlite connection is thread-bound and this is a single indexed
        insert (~1ms), so a to_thread hop would break and buy nothing.
        """
        if folder not in self.PLAY_TRACK_FOLDERS:
            return
        previous, self._last_played_title = self._last_played_title, song_title
        if previous == song_title:
            return
        try:
            self.db.record_play(song_title)
        except Exception as e:
            log.warning(f"Failed to record play for {song_title!r}: {e}")

    @classmethod
    def _shorten_title(cls, title: str) -> str:
        """Clip a track name to TRACK_TITLE_MAX_CHARS, ellipsis included."""
        if len(title) <= cls.TRACK_TITLE_MAX_CHARS:
            return title
        return title[: cls.TRACK_TITLE_MAX_CHARS - 1].rstrip() + "…"

    @classmethod
    def _leaderboard_description(cls, rows: list[dict], count_key: str, unit: str) -> str:
        def line(i: int, row: dict) -> str:
            n = row[count_key]
            # unit arrives plural ("plays"/"requests"); singularise for a count of 1.
            word = unit if n != 1 else unit[:-1]
            return f"**{i}.** {cls._shorten_title(row['song_title'])} — {n} {word}"

        return "\n".join(line(i, row) for i, row in enumerate(rows, 1))

    @staticmethod
    def _window_label(days: int | None) -> str:
        return "all time" if not days else f"last {days} days"

    @staticmethod
    def _relative_age(played_at: str | None, now: datetime) -> str:
        """'just now' / '5m ago' / '3h ago' for a play-log timestamp."""
        try:
            then = datetime.fromisoformat(played_at)
        except (TypeError, ValueError):
            return ""
        if then.tzinfo is None:
            then = then.replace(tzinfo=timezone.utc)
        secs = max((now - then).total_seconds(), 0)
        if secs < 90:
            return "just now"
        if secs < 3600:
            return f"{int(secs // 60)}m ago"
        if secs < 86400:
            return f"{int(secs // 3600)}h ago"
        return f"{int(secs // 86400)}d ago"

    async def _build_recently_played_embed(
        self, current_title: str | None = None
    ) -> discord.Embed | None:
        """Second embed on the now-playing message: what aired before this track.

        Read straight from the airtime log on every tick — it is a single
        indexed read of ten rows, and a queue on a radio station should look
        current rather than up to five minutes stale.
        """
        now = datetime.now(timezone.utc)
        rows = self.db.get_recent_plays(10, exclude_title=current_title)
        if rows:
            self._recent_played_cache = rows
        rows = rows or self._recent_played_cache
        if not rows:
            return None
        lines = []
        for i, row in enumerate(rows, 1):
            age = self._relative_age(row.get("played_at"), now)
            suffix = f" · {age}" if age else ""
            lines.append(
                f"**{i}.** {self._shorten_title(row['song_title'])}{suffix}"
            )
        embed = discord.Embed(
            title="🕘 Recently Played",
            description="\n".join(lines),
            color=discord.Color.dark_gold(),
        )
        embed.set_footer(text="Tracks aired before the current one")
        return embed

    async def _build_top_requested_embed(self) -> discord.Embed | None:
        """Third embed: the community's most-requested tracks."""
        now = datetime.now(timezone.utc)
        label = self._window_label(self.TOP_REQUESTED_WINDOW_DAYS)
        since = (
            (now - timedelta(days=self.TOP_REQUESTED_WINDOW_DAYS)).isoformat()
            if self.TOP_REQUESTED_WINDOW_DAYS
            else None
        )
        stale = (
            self._top_requested_at is None
            or (now - self._top_requested_at).total_seconds()
            >= self.TOP_REQUESTED_CACHE_SECONDS
        )
        if stale:
            try:
                rows = self.db.get_top_requested_songs(
                    10, since=since, exclude_requester=self.AUTO_QUEUE_REQUESTER
                )
                if rows:
                    self._top_requested_cache = rows
                    self._top_requested_at = now
            except Exception as e:
                log.warning(f"Top requested query failed: {e}")
        if not self._top_requested_cache:
            return None
        embed = discord.Embed(
            title=f"🎤 Top 10 Requested — {label}",
            description=self._leaderboard_description(
                self._top_requested_cache, "request_count", "requests"
            ),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text=f"Member requests, {label}")
        return embed

    @tasks.loop(seconds=10)
    async def update_current_song_embed(self):
        # Send systemd watchdog heartbeat (proves the event loop is alive)
        try:
            import systemd.daemon  # type: ignore[import-untyped]

            systemd.daemon.notify("WATCHDOG=1")
        except ImportError:
            pass

        radio_channel = self.bot.get_channel(RADIO_CHANNEL_ID)
        if not radio_channel:
            # log.warning(f'Radio channel cannot be found from channel id: {RADIO_CHANNEL_ID}')
            return

        metadata = await get_current_song_metadata(self.bot.http_session)
        if not metadata:
            return

        song_info = parse_song_info(metadata)
        if not song_info:
            return

        folder = song_info["folder"]
        requester = song_info["requester"]
        song_title = song_info["song_title"]

        await self._record_play(folder, song_title)

        embed = discord.Embed(
            title="📻 AMC Radio",
            color=discord.Color.yellow(),
        )
        embed.add_field(
            name="Currently Playing",
            value=f"*{self._shorten_title(song_title)}*",
            inline=False,
        )
        verb = (
            "Previously requested by" if folder == "prev_requests" else "Requested by"
        )
        embed.add_field(name=verb, value=requester, inline=False)
        embed.add_field(
            name="How to tune in",
            value="Find **ASEAN Motor Club** in the game's radio channel list, or\n**[Listen on the Website](https://www.aseanmotorclub.com/radio)**",
            inline=False,
        )
        embed.add_field(
            name="How to request songs",
            value="Use the `/song_request` command in this channel or in the game chat, followed by the name of the song/artist, or a youtube link",
            inline=False,
        )

        # Show listener count and likes inline
        listener_count = await get_listener_count(self.bot.http_session)
        if listener_count > 0:
            embed.add_field(
                name="🎧 Listeners",
                value=str(listener_count),
                inline=True,
            )

        like_count = self.db.get_song_like_count(song_title)
        if like_count > 0:
            embed.add_field(
                name="❤️ Likes",
                value=str(like_count),
                inline=True,
            )

        # Show queued songs
        queue_len = await self.lq.get_queue_length(
            self.bot.http_session, "song_requests"
        )
        if queue_len and queue_len > 0:
            # Show the last N titles from recent_song_queue matching the queue length
            upcoming = list(self.recent_song_queue)[-queue_len:]
            if upcoming:
                queue_text = "\n".join(
                    f"{i + 1}. *{self._shorten_title(title)}*"
                    for i, title in enumerate(upcoming)
                )
            else:
                queue_text = f"{queue_len} song(s) queued"
            embed.add_field(
                name="📋 Up Next",
                value=queue_text,
                inline=False,
            )

        view = self._now_playing_view

        embeds = [embed]
        for extra in (
            await self._build_recently_played_embed(song_title),
            await self._build_top_requested_embed(),
        ):
            if extra is not None:
                embeds.append(extra)

        if self.embed_message_id:
            try:
                message = await radio_channel.fetch_message(self.embed_message_id)
                await message.edit(embeds=embeds, view=view)
            except discord.NotFound:
                self.embed_message_id = None
            except Exception as e:
                log.error(f"Error updating message: {e}")

        if not self.embed_message_id:
            try:
                new_message = await radio_channel.send(embeds=embeds, view=view)
                self.embed_message_id = new_message.id
            except Exception as e:
                log.error(f"Error sending new message: {e}")

    @update_current_song_embed.before_loop
    async def before_update_current_song_embed(self):
        await self.bot.wait_until_ready()
        radio_channel = self.bot.get_channel(RADIO_CHANNEL_ID)
        if radio_channel:
            async for m in radio_channel.history(limit=1, oldest_first=True):
                if m.author.bot:
                    self.embed_message_id = m.id

    # --- Wiki Background Tasks ---

    @tasks.loop(minutes=5)
    async def wiki_background_ingest(self):
        """Drain the pending ingest queue and process conversations."""
        if not self._wiki_pending_conversations:
            return
        if not self._wiki_ingest or not self._wiki_storage:
            log.warning("Wiki ingest not available, skipping background ingest")
            self._wiki_pending_conversations.clear()
            return

        # Snapshot and clear the queue
        batch = self._wiki_pending_conversations[:]
        self._wiki_pending_conversations.clear()
        log.info(f"Wiki background ingest: processing {len(batch)} conversation(s)")

        for item in batch:
            try:
                await self._ingest_to_wiki(
                    item["player_id"],
                    item["player_name"],
                    item["question"],
                    item["response"],
                )
            except Exception as e:
                log.warning(
                    f"Wiki background ingest failed for {item.get('player_name')}: {e}"
                )

    @wiki_background_ingest.before_loop
    async def before_wiki_background_ingest(self):
        await self.bot.wait_until_ready()

    @wiki_background_ingest.error
    async def wiki_background_ingest_error(self, error):
        log.error(f"wiki_background_ingest task error: {error}", exc_info=error)

    ANNIE_IDLE_CHITCHAT_INTERVAL_MINUTES = 15
    _last_idle_chitchat_at: datetime | None = None

    @tasks.loop(minutes=5)
    async def annie_idle_chitchat(self):
        """If no player chat for ANNIE_IDLE_CHITCHAT_INTERVAL_MINUTES, Annie
        starts small talk.

        Uses whatever context her tools can find: recent deliveries, the job
        board, who's online, or just a joke if everything is quiet.
        """
        game_chat = self.bot.get_channel(GAME_CHAT_CHANNEL_ID)
        if game_chat is None:
            return

        now = datetime.now(timezone.utc)
        interval = self.ANNIE_IDLE_CHITCHAT_INTERVAL_MINUTES
        cutoff = now - timedelta(minutes=interval)
        # Cheap gate first: any Discord-relayed chat in the window?
        try:
            recent = [m async for m in game_chat.history(limit=50, after=cutoff)]
        except Exception as e:  # noqa: BLE001
            log.warning(f"annie_idle_chitchat: history fetch failed: {e}")
            return

        # Relayed player chat arrives as "AMC Server" bot messages in
        # "**Name:** text" format (amc-backend tasks.py ChatLogEvent forward).
        # Excluded: 📢 announcements and **🔴 Player Logout:** status lines
        # (no bare "**" marker), player→Annie pings (handled by the regular
        # chat handler, not this loop), and slash commands ("/tp gosan" etc.
        # — commands are logged as chat but are not conversation; without
        # this a player driving around using /jobs keeps Annie silent
        # forever).
        player_chat = []
        for m in recent:
            if not (
                m.created_at > cutoff
                and m.author.name == "AMC Server"
                and "**" in m.content
                and "@annie" not in m.content.lower()
            ):
                continue
            body = m.content.split(":**", 1)[-1].strip()
            if body.startswith("/"):
                continue
            player_chat.append(m)
        if player_chat:
            return

        # Double-check against the authoritative DB chat log (the Discord
        # relay can lag or drop lines). No real (non-command) rows since
        # cutoff = truly idle.
        try:
            from amc_peripheral.bot import backend_db

            result = backend_db.execute_query(
                "SELECT count(*) AS n FROM amc_playerchatlog "
                f"WHERE timestamp > NOW() - INTERVAL '{interval} minutes' "
                "AND text NOT LIKE '/%'"
            )
            if result.get("results"):
                if (result["results"][0].get("n") or 0) > 0:
                    return
        except Exception as e:  # noqa: BLE001
            log.warning(f"annie_idle_chitchat: chatlog check failed: {e}")
            return

        # Annie's own in-game replies are NOT relayed into the Discord
        # game-chat channel and amc_playerchatlog only records player
        # (character) chat, so neither source can detect our own chatter.
        # Track it in memory instead: skip if the last chitchat was fired
        # inside the quiet window (prevents self-talk loops in an empty
        # server — the DB gate alone would keep passing).
        if self._last_idle_chitchat_at is not None:
            if now - self._last_idle_chitchat_at < timedelta(minutes=interval * 2):
                return

        # Don't talk to an empty server: check the live game API for who's
        # actually online right now. Failure here is non-fatal (better to
        # risk one monologue than to never talk because the API hiccuped).
        try:
            data = await game_api_request(self.bot.http_session, "/player/list")
            online = [p for p in (data.get("data") or {}).values() if p]
            if not online:
                return
        except Exception as e:  # noqa: BLE001
            log.warning(f"annie_idle_chitchat: online check failed: {e}")

        self._last_idle_chitchat_at = now

        log.info(
            f"annie_idle_chitchat: {interval}min of chat silence — starting small talk"
        )
        await self._annie_idle_chitchat()

    @annie_idle_chitchat.before_loop
    async def before_annie_idle_chitchat(self):
        await self.bot.wait_until_ready()

    @annie_idle_chitchat.error
    async def annie_idle_chitchat_error(self, error):
        log.error(f"annie_idle_chitchat task error: {error}", exc_info=error)

    async def _annie_idle_chitchat(self):
        """Build an idle-moment context and let Annie make small talk."""
        from amc_peripheral.bot import backend_db as _backend_db

        context_parts = []

        # Who's around lately?
        try:
            r = _backend_db.execute_query(
                "SELECT name, last_vehicle_key FROM amc_character "
                "WHERE last_online > NOW() - INTERVAL '15 minutes' "
                "ORDER BY last_online DESC LIMIT 5"
            )
            players = r.get("results", [])
            if players:
                names = ", ".join(p.get("name", "?") for p in players)
                context_parts.append(
                    f"Players seen online in the last 15 minutes: {names}"
                )
        except Exception as e:  # noqa: BLE001
            log.warning(f"annie_idle_chitchat: online-players query failed: {e}")

        # Recent deliveries
        try:
            r = _backend_db.execute_query(
                "SELECT c.name AS player, l.cargo_key, l.payment "
                "FROM amc_servercargoarrivedlog l "
                "JOIN amc_character c ON c.id = l.character_id "
                "WHERE l.timestamp > NOW() - INTERVAL '2 hours' "
                "ORDER BY l.timestamp DESC LIMIT 5"
            )
            deliveries = r.get("results", [])
            if deliveries:
                lines = [
                    f"{d.get('player', '?')} delivered {d.get('cargo_key', '?')} for {d.get('payment', 0)} coins"
                    for d in deliveries
                ]
                context_parts.append("Recent deliveries: " + "; ".join(lines))
        except Exception as e:  # noqa: BLE001
            log.warning(f"annie_idle_chitchat: deliveries query failed: {e}")

        # Job board snapshot
        try:
            r = _backend_db.execute_query(
                "SELECT name, bonus_multiplier, fulfilled FROM amc_deliveryjob "
                "WHERE fulfilled = false AND (expired_at IS NULL OR expired_at > NOW()) "
                "ORDER BY requested_at DESC LIMIT 5"
            )
            jobs = r.get("results", [])
            if jobs:
                lines = [j.get("name", "?") for j in jobs]
                context_parts.append("Open job board postings: " + ", ".join(lines))
        except Exception as e:  # noqa: BLE001
            log.warning(f"annie_idle_chitchat: job board query failed: {e}")

        context_block = (
            "\n\n## Idle Small-Talk Context\n"
            "You haven't heard from anyone in a while, so YOU are starting the "
            "conversation. You called this yourself — the server has been quiet. "
            "Use this live data if it gives you something fun to react to, or "
            "just tell a joke or tease your listeners. Keep it "
            "in character, natural, and short.\n"
            + (
                "\n".join("- " + p for p in context_parts)
                if context_parts
                else "No live data available right now — go fully improvised."
            )
        )

        now = datetime.now(self.local_tz)
        messages = [
            {
                "role": "system",
                "content": ANNIE_SYSTEM_PROMPT.format(
                    knowledge_index=self._wiki_index.get_index()
                    if self._wiki_index
                    else ""
                )
                + "\n\n## Game Chat Reply Rules (MANDATORY)\n"
                + "Your reply is displayed in a plain in-game chat window that renders NO formatting whatsoever. These rules override everything else in this prompt:\n"
                + "1. PLAIN TEXT ONLY. Never output markdown: no **bold**, no *italics*, no `code`, no headings, no tables, no bullet points. Never wrap anything in asterisks, underscores, or backticks.\n"
                + "2. NO empty lines and NO paragraphs. You may break the reply into at most 3 short lines using single newlines.\n"
                + "3. NO emojis — the game client cannot render them.\n"
                + "4. Technical or factual questions (vehicles, cargo, game mechanics, commands): answer with the facts only, a few sentences at most, no filler, no restating the question, no radio-host preamble like 'great question' or 'let me give you the rundown'.\n"
                + "5. Casual chat and non-technical questions: be yourself — pleasantries and fun talk are fine, but still plain text and at most 3 lines.\n"
                + "6. Never invent studio mishaps, technical failures, or on-air events that did not happen.\n"
                + "7. Queue songs ONLY when the listener explicitly asks for music (a request like 'play X', 'song request', or naming a track). Never queue anything as a joke, a segue, or on your own initiative — if the chat isn't about music, no song gets queued."
                + context_block,
            },
            {
                "role": "user",
                "content": (
                    f"Current time: {now.strftime('%A, %Y-%m-%d %H:%M')} (Bangkok/GMT+7). "
                    f"The chat has been quiet for {self.ANNIE_IDLE_CHITCHAT_INTERVAL_MINUTES} minutes. "
                    "Start the conversation with something short and fun."
                ),
            },
        ]

        # Full Annie toolset EXCEPT the song-queue tools — idle chatter must
        # never queue music (rule 7 is prompt-only; removing the tool is
        # deterministic and the whole point of an idle trigger is that
        # nobody asked for anything).
        tools = [
            t
            for t in self._get_annie_tools()
            if t["function"]["name"] not in _QUEUE_TOOL_NAMES
        ]
        # Interim acks go to the game-chat channel (same place the final
        # reply lands), not the announcements channel.
        channel = self.bot.get_channel(GAME_CHAT_CHANNEL_ID)

        async def idle_notify(msg: str):
            if channel:
                await channel.send(msg)

        response = await self._call_annie_llm(
            messages, tools, "the radio booth", idle_notify
        )
        response = _sanitize_for_game_chat(response)
        await announce_in_game(self.bot.http_session, response)

    @tasks.loop(time=dt_time(hour=4, minute=0, tzinfo=ZoneInfo("Asia/Bangkok")))
    async def wiki_daily_lint(self):
        """Run daily wiki lint: scan for orphans, stale pages, missing links."""
        if not self._wiki_lint or not self._wiki_storage:
            log.warning("Wiki lint not available, skipping daily lint")
            return

        try:
            report = self._wiki_lint.run_lint(auto_fix=True)
            total_issues = (
                len(report.get("orphans", []))
                + len(report.get("stale", []))
                + len(report.get("missing_links", []))
                + len(report.get("inactive_players", []))
            )
            fixes = len(report.get("fixes_applied", []))
            log.info(
                f"Wiki daily lint: {total_issues} issues found, {fixes} auto-fixed"
            )
        except Exception as e:
            log.error(f"Wiki daily lint failed: {e}", exc_info=e)

    @wiki_daily_lint.before_loop
    async def before_wiki_daily_lint(self):
        await self.bot.wait_until_ready()

    @wiki_daily_lint.error
    async def wiki_daily_lint_error(self, error):
        log.error(f"wiki_daily_lint task error: {error}", exc_info=error)

    @tasks.loop(time=dt_time(hour=4, minute=30, tzinfo=ZoneInfo("Asia/Bangkok")))
    async def wiki_daily_export(self):
        """Export the wiki to markdown every morning at 4:30 Bangkok time.

        Runs 30 minutes after `wiki_daily_lint` so the exported snapshot
        reflects the post-lint state of the DB.
        """
        if not self._wiki_exporter:
            log.warning("Wiki exporter not available, skipping daily export")
            return
        try:
            summary = await asyncio.to_thread(self._wiki_exporter.export_all)
            log.info(
                f"Wiki daily export complete: "
                f"{summary.get('pages_exported', 0)} pages -> "
                f"{summary.get('output_dir', '')}"
            )
        except Exception as e:
            log.error(f"Wiki daily export failed: {e}", exc_info=e)

    @wiki_daily_export.before_loop
    async def before_wiki_daily_export(self):
        await self.bot.wait_until_ready()

    @wiki_daily_export.error
    async def wiki_daily_export_error(self, error):
        log.error(f"wiki_daily_export task error: {error}", exc_info=error)

    @tasks.loop(time=dt_time(hour=9, minute=0, tzinfo=ZoneInfo("Asia/Bangkok")))
    async def wiki_weekly_synthesis(self):
        """Run weekly synthesis on Monday mornings (Bangkok time).

        `tasks.loop(time=...)` fires daily — we gate execution to Monday so
        the schedule is exactly 'Mondays at 9 AM Bangkok'.
        """
        now = datetime.now(self.local_tz)
        if now.weekday() != 0:  # 0 = Monday
            return
        if not self._wiki_synthesizer:
            log.warning("Wiki synthesizer not available, skipping weekly synthesis")
            return
        try:
            page = await self._wiki_synthesizer.generate_weekly_synthesis(now=now)
            if page is None:
                log.info("Weekly synthesis produced no page (no recent activity)")
            else:
                log.info(
                    f"Weekly synthesis page written: {page.get('title', 'synthesis')}"
                )
        except Exception as e:
            log.error(f"Weekly synthesis failed: {e}", exc_info=e)

    @wiki_weekly_synthesis.before_loop
    async def before_wiki_weekly_synthesis(self):
        await self.bot.wait_until_ready()

    @wiki_weekly_synthesis.error
    async def wiki_weekly_synthesis_error(self, error):
        log.error(f"wiki_weekly_synthesis task error: {error}", exc_info=error)

    # --- Event-driven ingest hook ---

    async def ingest_game_event(
        self,
        event_type: str,
        event_id: str,
        title: str,
        description: str,
        participants: list[str] | None = None,
    ) -> list[int]:
        """Ingest a backend/game event into the wiki.

        This is the hook for event-driven ingest. Call it when the bot
        receives notable events (player joins, economy spikes, race finishes).
        Returns affected page IDs.
        """
        if not self._wiki_ingest:
            log.warning("Wiki ingest not available, cannot ingest game event")
            return []
        try:
            # Sync sqlite writes (2 fsync commits per page): keep them off the
            # event loop so a slow/stalled disk can't freeze the bot.
            return await asyncio.to_thread(
                self._wiki_ingest.ingest_event,
                event_type=event_type,
                event_id=event_id,
                title=title,
                description=description,
                participants=participants,
            )
        except Exception as e:
            log.warning(f"Game event ingest failed ({event_type}:{event_id}): {e}")
            return []

    # --- Backend SSE event stream ---

    @staticmethod
    def map_event_to_wiki(event: dict) -> tuple[str, str, str, str, list[str] | None]:
        """Shape a raw backend event dict into ingest_game_event arguments.

        Returns (event_type, event_id, title, description, participants).

        Future event types (e.g. `race_finished`, `economy_milestone`) can be
        shaped here into nicer titles/descriptions. Unknown types fall back
        to a generic `{type}-{timestamp}` event id so ingest stays idempotent.

        Expected event schema (forward-compatible):
            {
                "type": str,                    # e.g. "race_finished"
                "event_id": str | None,         # optional unique id
                "timestamp": str | None,        # ISO8601
                "title": str | None,
                "description": str | None,
                "participants": list[str] | None,
                ...                             # type-specific fields
            }
        """
        event_type = event.get("type", "unknown")
        timestamp = event.get("timestamp") or "unknown"
        event_id = event.get("event_id") or f"{event_type}-{timestamp}"
        title = event.get("title") or f"{event_type} @ {timestamp}"
        description = event.get("description") or ""
        if not description:
            # Fall back to a compact JSON dump of the remaining payload so
            # we never lose data, even for unmapped event types.
            try:
                description = json.dumps(
                    {k: v for k, v in event.items() if k != "type"},
                    default=str,
                )
            except Exception:
                description = str(event)
        participants = event.get("participants")
        if participants is not None and not isinstance(participants, list):
            participants = None
        return event_type, event_id, title, description, participants

    # --- SSE chat sender-id cache ---

    _CHAT_SENDER_CACHE_MAX = 500

    def _remember_chat_sender(self, event: dict) -> None:
        """Index an SSE chat_message so the Discord-relayed intake can recover
        the sender's backend player_id deterministically.

        The (player_name, message) pair is only a LOOKUP HANDLE for matching
        the relayed Discord line to its SSE event — it is never used as a
        storage key. Storage keys are the backend player_id alone.
        """
        name = event.get("player_name")
        msg = event.get("message")
        pid = event.get("player_id")
        if not (name and msg and pid):
            return
        self._chat_sender_ids[(name, msg)] = (str(pid), time.monotonic())
        while len(self._chat_sender_ids) > self._CHAT_SENDER_CACHE_MAX:
            self._chat_sender_ids.popitem(last=False)

    def _resolve_chat_sender(self, name: str, message: str) -> str | None:
        """Resolve the backend player_id for a relayed in-game chat line.

        Exact (name, message) match first; fall back to the most recent SSE
        line from the same player_name (the relay may lag/reorder or the
        text may be reformatted). Returns None when no SSE evidence exists —
        the caller must then proceed WITHOUT a memory key (never derive a
        key from the name).
        """
        hit = self._chat_sender_ids.get((name, message))
        if hit:
            self._chat_sender_ids.move_to_end((name, message))
            return hit[0]
        for (n, _m), (pid, _ts) in reversed(self._chat_sender_ids.items()):
            if n == name:
                return pid
        return None

    async def _handle_backend_event(self, event: dict):
        """Route a single SSE event.

        - `heartbeat` → no-op (connection keepalive only).
        - `chat_message` → index the sender's backend player_id so the
          Discord-relayed @annie intake can key memory deterministically.
          The event is ONLY indexed here — replying is still driven by the
          Discord forwarder in `on_message` (no double-processing).
        - Anything else → routed through `ingest_game_event()` into the wiki.
        """
        event_type = event.get("type")
        if event_type == "heartbeat":
            return
        if event_type == "chat_message":
            self._remember_chat_sender(event)
            return
        if not event_type:
            log.warning(f"SSE event missing type: {event!r}")
            return

        try:
            mapped_type, event_id, title, description, participants = (
                self.map_event_to_wiki(event)
            )
        except Exception as e:
            log.warning(f"SSE event shape invalid ({event!r}): {e}")
            return

        try:
            await self.ingest_game_event(
                event_type=mapped_type,
                event_id=event_id,
                title=title,
                description=description,
                participants=participants,
            )
        except Exception as e:
            log.warning(f"SSE ingest failed ({event_type}): {e}")

    async def _listen_backend_events(self):
        """Subscribe to the backend SSE stream and dispatch events.

        Uses exponential backoff on connection failure (matches the community
        bot pattern). Cancellation is honored cleanly.
        """
        import aiohttp
        import random

        retry_delay = 5
        max_retry_delay = 60

        while True:
            try:
                log.info(f"Connecting to SSE at {BACKEND_API_URL}/api/bot_events/...")
                async with aiohttp.ClientSession() as session:
                    async with session.get(
                        f"{BACKEND_API_URL}/api/bot_events/",
                        timeout=aiohttp.ClientTimeout(total=None, sock_connect=10),
                    ) as resp:
                        log.info(f"Radio SSE connected, status: {resp.status}")
                        retry_delay = 5  # Reset backoff on successful connection
                        async for line in resp.content:
                            line_str = line.decode("utf-8").strip()
                            if not line_str.startswith("data: "):
                                continue
                            try:
                                event = json.loads(line_str[6:])
                            except json.JSONDecodeError as e:
                                log.warning(f"Failed to parse SSE event: {e}")
                                continue
                            try:
                                await self._handle_backend_event(event)
                            except Exception as e:
                                log.warning(
                                    f"SSE event handler crashed for {event!r}: {e}"
                                )
            except asyncio.CancelledError:
                log.info("Radio SSE listener cancelled")
                break
            except Exception as e:
                log.error(f"Radio SSE connection error: {e}")
                jitter = random.uniform(0, retry_delay * 0.1)
                log.info(f"Radio SSE reconnecting in {retry_delay:.0f}s...")
                await asyncio.sleep(retry_delay + jitter)
                retry_delay = min(retry_delay * 2, max_retry_delay)

    # --- Listeners ---

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if message.channel.id == PLAYLIST_CHANNEL:
            if message.attachments:
                self.bot.loop.create_task(self.compile_playlist())

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author == self.bot.user:
            return

        channel_id = message.channel.id

        # Discord @mention → Annie agentic chat
        if self.bot.user in message.mentions and message.content:
            question = (
                message.content.replace(f"<@{self.bot.user.id}>", "")
                .replace(f"<@!{self.bot.user.id}>", "")
                .strip()
            )
            if question:
                self.bot.loop.create_task(
                    self._handle_annie_chat_discord(message, question)
                )
                return

        if channel_id == RADIO_CHANNEL_ID:
            if message.type != discord.MessageType.chat_input_command:
                await message.delete()

        elif channel_id == SONGS_CHANNEL:
            attachment = None
            if message.attachments:
                attachment = message.attachments[0]
            elif message.reference and message.reference.resolved:
                # pyrefly: ignore [missing-attribute]
                attachment = message.reference.resolved.attachments[0]

            if attachment:
                local_path = os.path.join(SONGS_PATH, attachment.filename)
                # pyrefly: ignore [bad-argument-type]
                await attachment.save(local_path)

        elif channel_id in [PLAYLIST_CHANNEL, RACE_SONGS_CHANNEL, EVENT_SONGS_CHANNEL]:
            if message.attachments:
                self.bot.loop.create_task(self.compile_playlist())

        elif channel_id == EDITORIAL_CHANNEL_ID:
            # Using unawaited invocation or loop task?
            # Original code: await client.update_news(). But update_news is a task loop.
            # It probably meant running the logic once.
            await self._update_news_logic()

        elif channel_id == GAME_CHAT_CHANNEL_ID:
            if command_match := re.match(
                r"\*\*(?P<name>.+):\*\* /(?P<command>\w+)(?: (?P<args>.+))?",
                message.content,
            ):
                name = command_match.group("name")
                command = command_match.group("command")
                args = command_match.group("args")
                log.info(f"Received command {name} {command} {args}")

                if command == "song_request" and args:
                    song_name = args
                    if name in self.banned_requesters:
                        return
                    self.bot.loop.create_task(
                        self._agent_game_request_song(song_name, name)
                    )
                elif command == "like":
                    self.bot.loop.create_task(self.game_like_song(name))
                elif command == "dislike":
                    self.bot.loop.create_task(self.game_dislike_song(name))
                elif command == "event_mode" and args:
                    self.bot.loop.create_task(
                        self.lq.set_var(self.bot.http_session, "event_mode", args)
                    )
                elif command == "skip":
                    self.bot.loop.create_task(
                        self.lq.skip_current_track(
                            self.bot.http_session, "song_requests"
                        )
                    )
                elif command == "current_song":
                    self.bot.loop.create_task(self.game_current_song(name))
                elif command == "queue_trending":
                    self.bot.loop.create_task(self.game_queue_trending(name))
                elif command == "playlist_play" and args:
                    self.bot.loop.create_task(self.game_playlist_play(name, args))

            # In-game @annie mention → Annie agentic chat
            elif annie_match := re.match(
                r"\*\*(?P<name>.+):\*\* @annie\s+(?P<question>.+)",
                message.content,
                re.IGNORECASE,
            ):
                name = annie_match.group("name")
                question = annie_match.group("question")
                banned_lower = {b.strip().lower() for b in self.banned_requesters if b}
                if name.strip().lower() not in banned_lower:
                    if self._try_handle_offer_reply(name, question):
                        return
                    # Deterministic sender id from the SSE chat stream;
                    # None → reply without memory (never name-derived).
                    sender_id = self._resolve_chat_sender(name, question)
                    self.bot.loop.create_task(
                        self._handle_annie_chat_ingame(
                            name, question, player_id=sender_id
                        )
                    )

    @commands.Cog.listener()
    async def on_message_edit(
        self, message_before: discord.Message, message: discord.Message
    ):
        if message.channel.id == PLAYLIST_CHANNEL and message.attachments:
            self.bot.loop.create_task(self.compile_playlist())
