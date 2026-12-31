import html
import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import requests
from yarl import URL

from smith_api import CommandContext, Context, Edit, EventContext, Message, OldState, Plugin, UpgradeContext, item, escape
from smith_api.links import find_links

# how long edits of a message are followed after its songlinks have been posted, as the old plugin interface did
EDITS_FOLLOWED: timedelta = timedelta(minutes=60)

# the services' answers have a few kB
MAX_ANSWER_BYTES: int = 1024 * 1024


@dataclass
class Config:
    """songlinks.yaml"""

    # the domains of supported music platforms, with the name of their pattern
    allowed_domains: dict[str, str]
    # the patterns of the paths of links to songs, by name
    patterns: dict[str, str]
    # the key of the musiclink.one API
    api_key: str = item(old_names=["API-key"])
    # the rooms the command is offered in, all if empty
    room_list: list[str] = field(default_factory=list)


plugin = Plugin("songlinks", category="General", description="Automatically fetches songlinks for music links", config=Config)


@plugin.on_old_state
async def enabled_rooms(ctx: Context, state: OldState):
    """Take over the rooms songlinks were turned on in, kept as dynamic hooks by the old plugin interface"""

    rooms: list[str] = await ctx.data.get("rooms", [])
    await ctx.data.set("rooms", list(dict.fromkeys(rooms + state.hook_rooms("m.room.message", "songlinks_message"))))


@plugin.on_room_upgrade
async def move_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    rooms: list[str] = await ctx.data.get("rooms", [])
    if old_room_id in rooms:
        await ctx.data.set("rooms", list(dict.fromkeys(new_room_id if room == old_room_id else room for room in rooms)))
    return []


async def is_enabled(ctx: Context, room_id: str) -> bool:
    return room_id in await ctx.data.get("rooms", [])


@plugin.command(power_level=50, rooms=lambda config: config.room_list)
async def songlinks(ctx: CommandContext):
    """Enable/disable automatic songlinks"""

    rooms: list[str] = await ctx.data.get("rooms", [])
    if ctx.room.id in rooms:
        rooms.remove(ctx.room.id)
        await ctx.data.set("rooms", rooms)
        await ctx.reply("Automatic songlinks disabled.")
    else:
        await ctx.data.set("rooms", rooms + [ctx.room.id])
        await ctx.reply("Automatic songlinks enabled.")


def find_song_urls(config: Config, body: str) -> list[str]:
    """
    :param config: the plugin's configuration
    :param body: the body of a message
    :return: the links to songs on supported music platforms in the message, except in the text of a replied-to message
    """

    # strip body of replied-to text from the message
    message: str = "\n".join([line for line in body.split("\n") if not line.startswith("> ")])

    urls: list[str] = []
    for url in find_links(message):
        try:
            parsed_url: URL = URL(url)
            # only decoded here, fails for names like xn--a
            host: str | None = parsed_url.host
        except ValueError:
            continue
        # check url for supported service
        if parsed_url.scheme == "https" and host in config.allowed_domains:
            pattern: str | None = config.patterns.get(config.allowed_domains[host])
            if pattern and re.match(pattern, parsed_url.path):
                urls.append(url)
    return urls


class UnexpectedAnswer(Exception):
    """A service answers with an error, or with something else than expected"""


def check_status(response: requests.Response, **_: Any) -> None:
    """
    Called with the headers of an answer. Has to be a hook, as requests otherwise reads the whole text of a redirect, however
    large, even if it isn't followed
    """

    if response.status_code != 200:
        response.close()
        raise UnexpectedAnswer(f"status {response.status_code}{', redirects are not followed' if response.is_redirect else ''}")


def fetch_json(url: str, **kwargs: Any) -> dict[str, Any]:
    """
    Ask a service, in a thread, as large answers take a while to read. Redirects aren't followed
    :raises requests.exceptions.RequestException: if it can't be reached
    :raises UnexpectedAnswer: if it answers with an error or a redirect, with too much, or not with a JSON object, e.g. with a page
    """

    body: bytearray = bytearray()
    with requests.get(url, allow_redirects=False, stream=True, hooks={"response": check_status}, **kwargs) as response:
        # unpacked bit by bit, so that little data can't become a lot of it
        for part in response.iter_content(16 * 1024):
            body += part
            if len(body) > MAX_ANSWER_BYTES:
                raise UnexpectedAnswer(f"more than {MAX_ANSWER_BYTES} bytes")
    try:
        answer: Any = json.loads(body)
    # wrong characters are a ValueError, too, JSON nested too deeply a RecursionError
    except (ValueError, RecursionError) as err:
        raise UnexpectedAnswer(type(err).__name__) from None
    if not isinstance(answer, dict):
        raise UnexpectedAnswer(f"{type(answer).__name__} instead of an object")
    return answer


async def song_message(ctx: Context, url: str) -> str | None:
    """
    :param ctx:
    :param url: the link to a song
    :return: the songlink for it, None if it couldn't be retrieved
    """

    try:
        answer: dict[str, Any] = await asyncio.to_thread(
            fetch_json,
            "https://api.musiclink.one/v2/resolve",
            params={"q": url},
            headers={"Authorization": f"Bearer {ctx.config.api_key}"},
            timeout=30,
        )
    except requests.exceptions.RequestException as err:
        ctx.log.warning(f"Connection to song.link failed fetching {url}: {type(err).__name__}")
        return None
    except UnexpectedAnswer as err:
        ctx.log.warning(f"song.link error fetching {url}: {err}")
        return None

    item = (answer.get("data") or [{}])[0]
    song_artist = item.get("artist")
    song_name = item.get("title")
    # line breaks would end the link
    song_url = "".join(str(item.get("url")).split())
    return f'Listen on your favorite streaming service: <a href="{html.escape(song_url)}">{escape(f"{song_artist} - {song_name}")}</a>'


async def update_songlinks(ctx: EventContext, body: str, posted: dict[str, str] | None = None) -> dict[str, str]:
    """
    Bring the songlinks for a message in step with its links: post those for new links, replace or redact those for links
    no longer in it
    :param ctx:
    :param body: the message's current body
    :param posted: the songlinks posted for it so far, event ids by link
    :return: the songlinks posted for it now, event ids by link
    """

    notices = ctx.notices(lambda url: song_message(ctx, url), posted=posted, link_previews=False)
    return await notices.update(find_song_urls(ctx.config, body))


@plugin.on(Message)
async def songlinks_message(ctx: EventContext[Message]):
    """Post a songlink for each link to a song in a message, and follow its edits"""

    if await is_enabled(ctx, ctx.room.id) and (posted := await update_songlinks(ctx, ctx.event.body)):
        ctx.watch(Edit, of=ctx.event, handler=songlinks_edited, expires=EDITS_FOLLOWED, context=posted)


@plugin.on(Edit)
async def songlinks_edit(ctx: EventContext[Edit]):
    """Post songlinks for links added by editing the room's latest message, if it has none yet"""

    if ctx.watching(Edit, handler=songlinks_edited, of=ctx.event.replaces) or not await is_enabled(ctx, ctx.room.id):
        return
    if posted := await update_songlinks(ctx, ctx.event.body):
        ctx.watch(Edit, of=ctx.event.replaces, handler=songlinks_edited, expires=EDITS_FOLLOWED, context=posted)


@plugin.handler
async def songlinks_edited(ctx: EventContext[Edit]):
    """Follow the edit of a message with songlinks: those for links no longer in the message are replaced or redacted"""

    if not await is_enabled(ctx, ctx.room.id):
        return
    if posted := await update_songlinks(ctx, ctx.event.body, ctx.context):
        ctx.set_context(posted)
    else:
        ctx.unwatch(Edit, handler=songlinks_edited, of=ctx.event.replaces)
