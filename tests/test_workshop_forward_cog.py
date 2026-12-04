import os

import pytest
import discord
from discord.ext import commands
from unittest.mock import AsyncMock, MagicMock

os.environ.setdefault("GUILD_ID", "1341775494026231859")

from amc_peripheral.bot import workshop_forward_cog as wf
from amc_peripheral.bot.workshop_forward_cog import WorkshopForwardCog

SHARE_ID = 1347237492943880336
FORUM_ID = 1353368480988008448
SELF_ID = 111111111111111111


class MockBot(commands.Bot):
    def __init__(self, share_channel=None):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="/", intents=intents)
        self.http_session = AsyncMock()
        self._connection = MagicMock()
        self._connection.user = MagicMock()
        self._connection.user.id = SELF_ID
        self.share_channel = share_channel or AsyncMock()
        self.share_channel.send = AsyncMock()

    def get_channel(self, channel_id):
        return self.share_channel if channel_id == SHARE_ID else None


def make_attachment(filename="shot.png", content_type="image/png", size=1024):
    att = MagicMock()
    att.filename = filename
    att.content_type = content_type
    att.size = size
    att.url = "https://cdn.example/" + filename
    att.read = AsyncMock(return_value=b"\x89PNG" + filename.encode())
    return att


def make_message(
    attachments=(),
    parent_id=FORUM_ID,
    author_id=42,
    author_bot=False,
    channel_id=None,
):
    msg = MagicMock()
    msg.id = 1000
    msg.author = MagicMock()
    msg.author.id = author_id
    msg.author.bot = author_bot
    msg.author.name = "member"
    msg.author.display_name = "Member"
    msg.content = "my build"
    msg.jump_url = "https://discord.com/channels/1/2/1000"
    msg.guild = MagicMock()
    msg.channel = MagicMock()
    msg.channel.id = channel_id if channel_id is not None else 900
    msg.channel.parent_id = parent_id
    msg.attachments = list(attachments)
    return msg


@pytest.fixture
def cog():
    return WorkshopForwardCog(MockBot())


def sent_kwargs(cog):
    return cog.bot.share_channel.send.await_args.kwargs


def test_is_image_by_content_type():
    assert wf.is_image(make_attachment(content_type="image/jpeg"))


def test_is_image_by_suffix_when_type_missing():
    att = make_attachment(filename="build.WEBP", content_type=None)
    assert wf.is_image(att)


def test_non_image_attachment_ignored():
    att = make_attachment(filename="mod.pak", content_type="application/octet-stream")
    assert not wf.is_image(att)


def test_is_workshop_post_via_parent_thread(cog):
    assert wf.is_workshop_post(make_message(parent_id=FORUM_ID))


def test_is_workshop_post_via_channel_id(cog):
    assert wf.is_workshop_post(make_message(parent_id=None, channel_id=FORUM_ID))


def test_other_channel_is_not_workshop(cog):
    assert not wf.is_workshop_post(make_message(parent_id=1234, channel_id=900))


def test_build_content_names_author_and_links_post(cog):
    content = wf.build_content(make_message([make_attachment()]))
    assert "**Member**" in content
    assert f"<#{FORUM_ID}>" in content
    assert "my build" in content
    assert "https://discord.com/channels/1/2/1000" in content


@pytest.mark.asyncio
async def test_image_post_is_mirrored_with_files(cog):
    msg = make_message([make_attachment()])
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_awaited_once()
    files = sent_kwargs(cog)["files"]
    assert [f.filename for f in files] == ["shot.png"]


@pytest.mark.asyncio
async def test_text_only_post_is_not_mirrored(cog):
    msg = make_message([])
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_non_image_attachment_is_not_mirrored(cog):
    msg = make_message([make_attachment("a.zip", "application/zip")])
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_message_outside_forum_is_not_mirrored(cog):
    msg = make_message([make_attachment()], parent_id=42, channel_id=900)
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_own_post_is_ignored(cog):
    msg = make_message([make_attachment()], author_id=SELF_ID, author_bot=True)
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_other_bot_post_is_mirrored(cog):
    msg = make_message([make_attachment()], author_id=777, author_bot=True)
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_dm_is_ignored(cog):
    msg = make_message([make_attachment()])
    msg.guild = None
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_duplicate_event_posts_once(cog):
    msg = make_message([make_attachment()])
    await cog.on_message(msg)
    await cog.on_message(msg)
    cog.bot.share_channel.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_oversize_image_becomes_a_link(cog):
    msg = make_message([make_attachment(size=wf.MAX_UPLOAD_BYTES + 1)])
    await cog.on_message(msg)
    assert sent_kwargs(cog)["files"] == []
    assert "https://cdn.example/shot.png" in sent_kwargs(cog)["content"]


@pytest.mark.asyncio
async def test_download_failure_becomes_a_link(cog):
    att = make_attachment()
    att.read = AsyncMock(side_effect=discord.HTTPException(MagicMock(), "boom"))
    await cog.on_message(make_message([att]))
    assert sent_kwargs(cog)["files"] == []
    assert "https://cdn.example/shot.png" in sent_kwargs(cog)["content"]


@pytest.mark.asyncio
async def test_send_failure_falls_back_to_links(cog):
    msg = make_message([make_attachment()])
    cog.bot.share_channel.send = AsyncMock(
        side_effect=[discord.HTTPException(MagicMock(), "Missing Access"), None]
    )
    await cog.on_message(msg)
    assert cog.bot.share_channel.send.await_count == 2
    fallback = cog.bot.share_channel.send.await_args.args[0]
    assert "https://cdn.example/shot.png" in fallback


@pytest.mark.asyncio
async def test_missing_share_channel_does_not_raise():
    bot = MockBot()
    bot.get_channel = lambda channel_id: None
    bot.fetch_channel = AsyncMock(
        side_effect=discord.HTTPException(MagicMock(), "Missing Access")
    )
    cog = WorkshopForwardCog(bot)
    await cog.on_message(make_message([make_attachment()]))


@pytest.mark.asyncio
async def test_share_channel_is_fetched_when_not_cached():
    bot = MockBot()
    bot.get_channel = lambda channel_id: None
    fetched = AsyncMock()
    bot.fetch_channel = AsyncMock(return_value=fetched)
    cog = WorkshopForwardCog(bot)
    await cog.on_message(make_message([make_attachment()]))
    bot.fetch_channel.assert_awaited_once_with(SHARE_ID)
    fetched.send.assert_awaited_once()
