"""Forward image posts from the #workshop forum to the #share channel.

The #workshop channel is a MINI WORKSHOP forum: every post is a thread, and the
post that matters to #share is the one that carries a screenshot. When a member
opens a post (or replies in one) with an image attached, the message is forwarded
into #share so the build gets seen there too.

Only messages with at least one image attachment are forwarded, and only from
threads whose parent is the workshop forum — text-only chatter stays put.
"""

import logging

import discord
from discord.ext import commands

from ..settings import WORKSHOP_FORUM_CHANNEL_ID, WORKSHOP_SHARE_CHANNEL_ID

log = logging.getLogger(__name__)

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".avif")


def is_image(attachment: discord.Attachment) -> bool:
    """True when the attachment looks like an image we want to forward."""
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


class WorkshopForwardCog(commands.Cog):
    """Mirror image-bearing workshop forum posts into #share."""

    def __init__(self, bot):
        self.bot = bot
        self._seen: set[int] = set()

    def _remember(self, message_id: int) -> bool:
        """Track forwarded message ids so a redelivered event forwards once."""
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
        if message.guild is None or message.author.bot:
            return
        if not is_workshop_post(message):
            return
        if not image_attachments(message):
            return
        if not self._remember(message.id):
            return

        share = await self._share_channel()
        if share is None:
            return

        try:
            await message.forward(share)
        except discord.HTTPException:
            log.exception(
                "WorkshopForward: forward failed for message %s, falling back to links",
                message.id,
            )
            links = "\n".join(att.url for att in image_attachments(message))
            try:
                await share.send(links)
            except discord.HTTPException:
                log.exception("WorkshopForward: link fallback failed too")
