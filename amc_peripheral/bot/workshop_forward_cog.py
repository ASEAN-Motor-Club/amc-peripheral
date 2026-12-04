"""Mirror image posts from the #workshop forum into the #share channel.

The #workshop channel is a workshop forum: every post is a thread, and the message
that matters to #share is the one carrying a screenshot. When a member opens a
post (or replies in one) with an image attached, the images are re-posted into
#share so the build gets seen there too.

Only messages with at least one image attachment are mirrored, and only from
threads whose parent is the workshop forum — text-only chatter stays put.

Discord rejects API forwards from bot accounts (error 160008 on every source
channel), so the images are downloaded and uploaded again instead.
"""

import io
import logging

import discord
from discord.ext import commands

from ..settings import WORKSHOP_FORUM_CHANNEL_ID, WORKSHOP_SHARE_CHANNEL_ID

log = logging.getLogger(__name__)

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif")

# Upload caps: keep well under Discord's 10 MB default so one oversized shot
# cannot sink the whole mirror. Anything bigger is posted as a link instead.
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_FILES_PER_MESSAGE = 10
MAX_CONTENT_CHARS = 1500


def is_image(attachment: discord.Attachment) -> bool:
    """True when the attachment looks like an image we want to mirror."""
    content_type = (attachment.content_type or "").lower()
    if content_type.startswith("image/"):
        return True
    filename = (attachment.filename or "").lower()
    return filename.endswith(IMAGE_SUFFIXES)


def image_attachments(message: discord.Message) -> list[discord.Attachment]:
    return [att for att in message.attachments if is_image(att)]


def is_workshop_post(message: discord.Message) -> bool:
    """True when the message lives in the workshop forum (thread or channel)."""
    channel = message.channel
    if getattr(channel, "id", None) == WORKSHOP_FORUM_CHANNEL_ID:
        return True
    return getattr(channel, "parent_id", None) == WORKSHOP_FORUM_CHANNEL_ID


def build_content(message: discord.Message) -> str:
    """Header naming the author, the original text, and a link to the post."""
    author = getattr(message.author, "display_name", None) or message.author.name
    parts = [f"**{author}** shared in <#{WORKSHOP_FORUM_CHANNEL_ID}>"]
    body = (message.content or "").strip()
    if body:
        parts.append(body[:MAX_CONTENT_CHARS])
    jump_url = getattr(message, "jump_url", None)
    if jump_url:
        parts.append(f"-# [Original post]({jump_url})")
    return "\n".join(parts)


async def build_files(images: list[discord.Attachment]):
    """Download the images that fit the upload cap. Returns (files, skipped)."""
    files: list[discord.File] = []
    skipped: list[discord.Attachment] = []
    for att in images[:MAX_FILES_PER_MESSAGE]:
        if (att.size or 0) > MAX_UPLOAD_BYTES:
            skipped.append(att)
            continue
        try:
            data = await att.read()
        except discord.HTTPException:
            log.warning("WorkshopForward: could not download %s", att.filename)
            skipped.append(att)
            continue
        files.append(discord.File(io.BytesIO(data), filename=att.filename))
    skipped.extend(images[MAX_FILES_PER_MESSAGE:])
    return files, skipped


class WorkshopForwardCog(commands.Cog):
    """Mirror image-bearing workshop forum posts into #share."""

    def __init__(self, bot):
        self.bot = bot
        self._seen: set[int] = set()

    def _remember(self, message_id: int) -> bool:
        """Track mirrored message ids so a redelivered event posts once."""
        if message_id in self._seen:
            return False
        self._seen.add(message_id)
        if len(self._seen) > 512:
            # Bounded: drop the oldest half rather than growing forever.
            self._seen = set(sorted(self._seen)[-256:])
        return True

    async def _share_channel(self):
        """Resolve the #share target channel (cached lookup, then API fetch)."""
        channel = self.bot.get_channel(WORKSHOP_SHARE_CHANNEL_ID)
        if channel is not None:
            return channel
        try:
            return await self.bot.fetch_channel(WORKSHOP_SHARE_CHANNEL_ID)
        except discord.HTTPException:
            log.exception("WorkshopForward: cannot resolve #share channel")
            return None

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild is None:
            return
        if message.author.id == getattr(self.bot.user, "id", None):
            # Never mirror our own posts — that is the only loop that can exist.
            return
        if not is_workshop_post(message):
            return
        images = image_attachments(message)
        if not images:
            return
        if not self._remember(message.id):
            return

        share = await self._share_channel()
        if share is None:
            return

        files, skipped = await build_files(images)
        content = build_content(message)
        if skipped:
            links = "\n".join(att.url for att in skipped)
            content = f"{content}\n{links}"

        try:
            await share.send(content=content, files=files)
        except discord.HTTPException:
            log.exception(
                "WorkshopForward: send failed for message %s, falling back to links",
                message.id,
            )
            links = "\n".join(att.url for att in images)
            try:
                await share.send(f"{content}\n{links}")
            except discord.HTTPException:
                log.exception("WorkshopForward: link fallback failed too")
