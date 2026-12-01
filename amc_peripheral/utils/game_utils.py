import asyncio
import urllib.parse
import logging
from yarl import URL
from amc_peripheral import settings
from amc_peripheral.settings import GAME_SERVER_API_URL
from amc_peripheral.utils.text_utils import strip_emoji

log = logging.getLogger(__name__)


def _api_password() -> str:
    """Host Web API password from settings.

    Motor Town 0.7.20+ fails closed: while ``HostWebAPIServerPassword`` is empty
    the game rejects EVERY Host Web API request with ``Invalid password``, so an
    empty query parameter is not "unauthenticated access", it is a hard error
    that silently drops every in-game chat post (DJ Annie replies, the
    announcement rotation, the translation relay).
    """
    return getattr(settings, "GAME_API_PASSWORD", "") or ""


async def game_api_request(http_session, url, method="get", password=None, params={}):
    if password is None:
        password = _api_password()
    req_params = {"password": password, **params}
    # pyrefly: ignore [bad-argument-type]
    params_str = urllib.parse.urlencode(req_params, quote_via=urllib.parse.quote)
    try:
        fn = getattr(http_session, method)
    except AttributeError as e:
        log.error(f"Invalid method: {e}")
        raise e

    full_url = f"{GAME_SERVER_API_URL}{url}?{params_str}"
    log.debug(f"Game API request: {method.upper()} {full_url}")

    async with fn(URL(full_url, encoded=True)) as resp:
        log.debug(f"Game API response status: {resp.status}")
        if resp.status >= 400:
            text = await resp.text()
            log.error(f"Game API error {resp.status}: {text[:200]}")
            raise Exception(f"Game API error {resp.status}: {text[:100]}")
        resp_json = await resp.json()
        return resp_json


CHAT_SEGMENT_CHARS = 180
MAX_CHAT_SEGMENTS = 10


def split_for_game_chat(message: str, limit: int = CHAT_SEGMENT_CHARS) -> list[str]:
    """Split a reply into single-line segments the game chat can actually show.

    Motor Town's chat window renders only the first line of a multi-line
    message, so a numbered answer posted as one string arrives as its first
    line and nothing else (players report "she never answered"). Splitting on
    newlines — and wrapping overlong lines on word boundaries — keeps every
    part visible. Newlines are also what the model likes to emit for lists.
    """
    if not message:
        return []
    segments: list[str] = []
    for raw in message.splitlines():
        line = raw.strip().strip("|").strip()
        if not line:
            continue
        while len(line) > limit:
            cut = line.rfind(" ", 0, limit)
            if cut < limit // 2:
                cut = limit
            segments.append(line[:cut].rstrip())
            line = line[cut:].strip()
        if line:
            segments.append(line)
    return segments


async def announce_in_game(http_session, message, type="message", color="FFFF00"):
    # In-game Motor Town chat renders Unicode emoji as blank squares, so strip
    # them at the ONE chokepoint every game-chat path funnels through
    # (knowledge/radio/utils/translation cogs all post via announce_in_game).
    # Code-enforced, mirrors the knowledge_cog._call_llm_with_tools rule (PR #34)
    # which only covered that cog's own replies — radio_cog was leaking emoji.
    message = strip_emoji(message)
    segments = split_for_game_chat(message)
    if not segments:
        return {
            "data": {},
            "message": "nothing to send",
            "succeeded": False,
            "code": -1,
        }
    if len(segments) > MAX_CHAT_SEGMENTS:
        log.warning(
            "In-game reply truncated: %d segments, sending %d",
            len(segments),
            MAX_CHAT_SEGMENTS,
        )
        segments = segments[:MAX_CHAT_SEGMENTS]

    result = None
    for i, segment in enumerate(segments):
        params = {"message": segment, "type": type}
        if color is not None:
            params["color"] = color
        log.info(f"Announcing in game ({i + 1}/{len(segments)}): {segment}")
        result = await game_api_request(
            http_session, "/chat", method="post", params=params
        )
        log.info(f"Announce result: {result}")
        if i + 1 < len(segments):
            # the chat window drops bursts; give it a beat between lines
            await asyncio.sleep(0.7)
    return result
