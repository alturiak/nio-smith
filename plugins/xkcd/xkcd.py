import asyncio
import datetime
import html
import json
import logging
import os
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any

import requests
from PIL import Image

from smith_api import CommandContext, Context, EventContext, MatrixRequestError, OldState, Plugin, Reaction, TimerContext, UpgradeContext, UserError

# how long a reaction to the notification about a new comic posts it
REACTION_HOURS: int = 24
# the reaction to the notification about a new comic posting it
REACTION_KEY: str = "👀"

# the current comic, or one by its number
LATEST_URL: str = "https://xkcd.com/info.0.json"
COMIC_URL: str = "https://xkcd.com/{number}/info.0.json"
# all comics' numbers and titles, to search them
ARCHIVE_URL: str = "https://xkcd.com/archive/"
ARCHIVE_ENTRY: re.Pattern = re.compile(r'<a href="/(\d+)/"[^<>]*>([^<]*)</a>')
# larger answers aren't read, the archive is the largest one
MAX_ANSWER_BYTES: int = 1024 * 1024
# higher numbers aren't believed
MAX_NUMBER: int = 100_000
# how long the archive is kept before it's fetched again
ARCHIVE_SECONDS: int = 3600
# how many matching comics a search lists
SEARCH_RESULTS: int = 10
# longer texts aren't searched for, no title is that long
SEARCH_LENGTH: int = 200

# the plugin's logger, as ctx.log, for the functions without a context
logger = logging.getLogger("plugins.xkcd")


@dataclass
class Config:
    """xkcd.yaml"""

    # post the link only, not the image
    url_only: bool = False
    # announce new comics, instead of posting them
    notification_only: bool = True
    # replaced by xkcd_auto, only read once to move its rooms to the plugin's data
    room_list: list[str] = field(default_factory=list)


plugin = Plugin("xkcd", category="General", description="Fetch an xkcd-comic and post it to the room", config=Config)


@dataclass
class Comic:
    number: int
    title: str
    alt_text: str
    image_link: str

    @property
    def link(self) -> str:
        return f"https://xkcd.com/{self.number}/"

    @property
    def explanation(self) -> str:
        return f"https://explainxkcd.com/{self.number}"


class ComicNotFound(Exception):
    """There's no comic with the requested number"""


class UnexpectedAnswer(Exception):
    """xkcd.com answers with an error, or with something else than expected"""


def check_status(response: requests.Response, **_: Any) -> None:
    """
    Called with the headers of an answer. Has to be a hook, as requests otherwise reads the whole text of a redirect, however
    large, even if it isn't followed
    """

    if response.status_code == 200:
        return
    response.close()
    if response.status_code == 404:
        raise ComicNotFound("status 404")
    raise UnexpectedAnswer(f"status {response.status_code}{', redirects are not followed' if response.is_redirect else ''}")


def fetch(url: str) -> bytes:
    """
    Ask xkcd.com, in a thread, as large answers take a while to read. Redirects aren't followed, they could lead into the bot's
    network
    :raises requests.exceptions.RequestException: if it can't be reached
    :raises ComicNotFound: if there's nothing at that address
    :raises UnexpectedAnswer: if it answers with another error, a redirect, or too much
    """

    body: bytearray = bytearray()
    with requests.get(url, timeout=30, allow_redirects=False, stream=True, hooks={"response": check_status}) as response:
        # unpacked bit by bit, so that little data can't become a lot of it
        for part in response.iter_content(16 * 1024):
            body += part
            if len(body) > MAX_ANSWER_BYTES:
                raise UnexpectedAnswer(f"more than {MAX_ANSWER_BYTES} bytes")
    return bytes(body)


def read_comic(body: bytes) -> Comic:
    """:raises Exception: if the answer isn't a comic's data"""

    data: dict[str, Any] = json.loads(body)
    comic: Comic = Comic(int(data["num"]), data["safe_title"], data["alt"], data["img"])
    if not 0 < comic.number <= MAX_NUMBER:
        raise UnexpectedAnswer("impossible number of a comic")
    if not all(isinstance(text, str) for text in (comic.title, comic.alt_text, comic.image_link)):
        raise UnexpectedAnswer("something else than text in a comic's data")
    return comic


async def format_message(comic: Comic) -> str:
    """
    Format a message posting the comic's number linked to the comic, its title, the alt-text and a link to the explanation
    :param comic: the Comic
    :return: the message in html
    """

    return (
        f'<a href="{comic.link}">xkcd {comic.number}</a>: {html.escape(comic.title)}<br>\n'
        f"{html.escape(comic.alt_text)}<br>\n"
        f'<a href="{comic.explanation}">Explanation</a>'
    )


async def get_comic(number: int | None = None) -> Comic | None:
    """
    Retrieve the most recent or a specified xkcd-Comic
    :param number: the comic's number, the most recent one if None
    :return:    Comic if successfully retrieved,
                None otherwise
    :raises ComicNotFound: if there's no comic with the given number
    """

    url: str = LATEST_URL if number is None else COMIC_URL.format(number=number)
    try:
        return read_comic(await asyncio.to_thread(fetch, url))
    except Exception as err:
        if isinstance(err, ComicNotFound) and number is not None:
            raise
        logger.warning(f"Unable to get xkcd-Comic {number or 'latest'}: {err}")
        return None


async def get_random_comic() -> Comic | None:
    """
    Retrieve a random xkcd-Comic
    :return:    Comic if successfully retrieved,
                None otherwise
    """

    latest: Comic | None = await get_comic()
    if latest is None:
        return None
    # there's no comic 404
    number: int = random.choice([number for number in range(1, latest.number + 1) if number != 404])
    try:
        return await get_comic(number)
    except ComicNotFound:
        return None


# numbers and titles of all comics, newest first, and when they've been fetched
archive: list[tuple[int, str]] = []
archive_time: float = 0


async def get_archive() -> list[tuple[int, str]]:
    """
    Retrieve the numbers and titles of all comics from xkcd's archive, or the ones fetched during the last hour
    :return: the comics' numbers and titles, newest first, an empty list if they can't be retrieved
    """

    global archive, archive_time
    if archive and time.monotonic() - archive_time < ARCHIVE_SECONDS:
        return archive
    try:
        page: str = (await asyncio.to_thread(fetch, ARCHIVE_URL)).decode(errors="replace")
        archive = [(int(number), html.unescape(title)) for number, title in ARCHIVE_ENTRY.findall(page)]
        archive_time = time.monotonic()
    except Exception as err:
        logger.warning(f"Unable to get the xkcd-archive: {err}")
    return archive


async def search_comics(terms: list[str]) -> list[tuple[int, str]] | None:
    """
    Search the comics' titles
    :param terms: the words to search for, a word of the title has to begin with each of them
    :return:    the numbers and titles of the matching comics, newest first, only the comic if one is titled exactly so,
                None if the archive can't be retrieved
    """

    comics: list[tuple[int, str]] = await get_archive()
    if not comics:
        return None
    query: str = " ".join(terms).casefold()
    if len(query) > SEARCH_LENGTH:
        return []
    exact: list[tuple[int, str]] = [comic for comic in comics if comic[1].casefold() == query]
    if exact:
        return exact[:1]
    patterns: list[re.Pattern] = [re.compile(rf"\b{re.escape(term)}", re.IGNORECASE) for term in dict.fromkeys(terms)]
    return [comic for comic in comics if all(pattern.search(comic[1]) for pattern in patterns)]


async def fetch_comic_image(ctx: Context, comic: Comic) -> Image.Image | None:
    """
    Fetch the double resolution image of a comic, or the normal one if there's none, as for older comics
    :return: the image, None if it couldn't be retrieved
    """

    root, extension = os.path.splitext(comic.image_link)
    image: Image.Image | None = await ctx.fetch_image(f"{root}_2x{extension}")
    if image is None:
        image = await ctx.fetch_image(comic.image_link)
    return image


async def post_xkcd(ctx: Context, room_id: str, comic: Comic):
    """Post an xkcd-comic to a room"""

    message: str = await format_message(comic)
    if not ctx.config.url_only:
        image: Image.Image | None = await fetch_comic_image(ctx, comic)
        if image is not None:
            # the comic is shown already, a preview of the links would only take up space
            await ctx.send_image(room_id, image, caption=message, markdown=False, link_previews=False)
            return
    # relies on clients' link previews to show the comic, or there's no image, e.g. for interactive comics
    await ctx.send(room_id, message, notice=False, markdown=False)


@plugin.command()
async def xkcd(ctx: CommandContext, *search: str):
    """Post the most recent, a specific or a random xkcd-comic, or search them by title"""

    comic: Comic | None

    if len(search) == 0:
        # post most recent comic
        comic = await get_comic()

    elif len(search) == 1 and search[0].isdigit():
        # get a specific comic by id
        try:
            comic = await get_comic(int(search[0]))
        except ComicNotFound:
            latest: Comic | None = await get_comic()
            if latest is not None and int(search[0]) > latest.number:
                raise UserError(f"There's no comic {search[0]}, the latest is {latest.number}.")
            raise UserError(f"There's no comic {search[0]}.")

    elif len(search) == 1 and search[0].casefold() == "random":
        comic = await get_random_comic()

    else:
        # search the comics' titles
        results: list[tuple[int, str]] | None = await search_comics(list(search))
        if results is None:
            raise UserError("Error searching comics.")
        if not results:
            await ctx.reply(f"No comic found for &quot;{html.escape(' '.join(search))}&quot;.", markdown=False)
            return
        if len(results) > 1:
            lines: list[str] = [f"{number}: {html.escape(title)}" for number, title in results[:SEARCH_RESULTS]]
            if len(results) > SEARCH_RESULTS:
                lines.append(f"and {len(results) - SEARCH_RESULTS} more")
            await ctx.reply(
                f"{len(results)} comics found, post one with <code>{ctx.bot.command_prefix}xkcd &lt;id&gt;</code>:<br>\n" + "<br>\n".join(lines),
                markdown=False,
            )
            return
        try:
            comic = await get_comic(results[0][0])
        except ComicNotFound:
            comic = None

    if comic is None:
        raise UserError("Error fetching comic.")
    await post_xkcd(ctx, ctx.room.id, comic)


@plugin.handler
async def xkcd_react(ctx: EventContext[Reaction]):
    """Post the most recent comic when someone reacts with 👀 to the announcement of a new one, once per room"""

    if ctx.event.key != REACTION_KEY:
        return
    ctx.unwatch(Reaction, handler=xkcd_react, of=ctx.event.relates_to)
    comic: Comic | None = await get_comic()
    if comic is not None:
        await post_xkcd(ctx, ctx.room.id, comic)


@plugin.on_old_state
async def pending_announcements(ctx: Context, state: OldState):
    """Take over the announcements of new comics that still post the comic when reacted to, kept as dynamic hooks by the old plugin interface"""

    for hook in state.hooks:
        if hook.event_type == "m.reaction" and hook.handler == "xkcd_react":
            for event_id in hook.event_ids:
                ctx.watch(Reaction, of=event_id, rooms=hook.rooms, handler=xkcd_react, expires=datetime.timedelta(hours=REACTION_HOURS))


async def read_rooms(ctx: Context) -> list[str]:
    """
    Read the rooms new comics are posted to. They used to be configured as room_list, which is moved to the plugin's data
    the first time.
    :return: the rooms' ids
    """

    rooms: list[str] | None = await ctx.data.get("rooms")
    if rooms is None:
        rooms = list(ctx.config.room_list)
        if rooms:
            await ctx.data.set("rooms", rooms)
            ctx.log.warning("Moved the rooms of room_list to the plugin's data, remove room_list from plugins/xkcd/xkcd.yaml, use xkcd_auto instead")
    return rooms


@plugin.on_room_upgrade
async def migrate_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """Post new comics to the replacement of an upgraded room"""

    rooms: list[str] = await read_rooms(ctx)
    if old_room_id in rooms:
        rooms.remove(old_room_id)
        if new_room_id not in rooms:
            rooms.append(new_room_id)
        await ctx.data.set("rooms", rooms)
    return []


@plugin.command(power_level=50)
async def xkcd_auto(ctx: CommandContext):
    """Turn posting new xkcd-comics to this room on or off"""

    rooms: list[str] = await read_rooms(ctx)
    if ctx.room.id in rooms:
        rooms.remove(ctx.room.id)
        await ctx.data.set("rooms", rooms)
        await ctx.reply("New comics won't be posted to this room anymore.")
    else:
        rooms.append(ctx.room.id)
        await ctx.data.set("rooms", rooms)
        if ctx.config.notification_only:
            await ctx.reply("New comics will be announced in this room.")
        else:
            await ctx.reply("New comics will be posted to this room.")


@plugin.every(datetime.timedelta(hours=1))
async def xkcd_check(ctx: TimerContext):
    """Check for a new xkcd comic and post it, or a message about its availability, to the rooms it has been turned on for"""

    room_list: list[str] = await read_rooms(ctx)
    if not room_list:
        return
    known_recent: int = await ctx.data.get("known_recent") or 0
    comic: Comic | None = await get_comic()
    if comic is None or comic.number <= known_recent:
        return
    if ctx.config.notification_only:
        # only announce a new comic, a reaction to the announcement posts it
        ctx.unwatch(Reaction, handler=xkcd_react)
        for room_id in room_list:
            try:
                sent = await ctx.send(
                    room_id,
                    f"New xkcd-Comic: [{comic.title} ({comic.number})]({comic.link}). `{ctx.bot.command_prefix}xkcd` or {REACTION_KEY} to display.",
                    # the comic is only shown when asked for
                    link_previews=False,
                )
                ctx.watch(Reaction, of=sent, handler=xkcd_react, expires=datetime.timedelta(hours=REACTION_HOURS))
                await sent.react(REACTION_KEY)
            except MatrixRequestError as err:
                ctx.log.warning(f"Could not announce xkcd {comic.number} in {room_id}: {err}")
    else:
        for room_id in room_list:
            try:
                await post_xkcd(ctx, room_id, comic)
            except MatrixRequestError as err:
                ctx.log.warning(f"Could not post xkcd {comic.number} to {room_id}: {err}")
    await ctx.data.set("known_recent", comic.number)
