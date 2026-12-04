import asyncio
import datetime
import html
import logging
import os
import random
import re
import time
from dataclasses import dataclass

import requests
from PIL import Image
from nio import AsyncClient, ReactionEvent

from core.bot_commands import Command
from core.plugin import Plugin

# how long a reaction to the notification about a new comic posts it
REACTION_HOURS: int = 24
# the reaction to the notification about a new comic posting it
REACTION_KEY: str = "👀"

# the current comic, or one by its number
LATEST_URL: str = "https://xkcd.com/info.0.json"
COMIC_URL: str = "https://xkcd.com/{number}/info.0.json"
# all comics' numbers and titles, to search them
ARCHIVE_URL: str = "https://xkcd.com/archive/"
ARCHIVE_ENTRY: re.Pattern = re.compile(r'<a href="/(\d+)/"[^>]*>([^<]*)</a>')
# how long the archive is kept before it's fetched again
ARCHIVE_SECONDS: int = 3600
# how many matching comics a search lists
SEARCH_RESULTS: int = 10

logger = logging.getLogger(__name__)
plugin = Plugin("xkcd", "General", "Fetch an xkcd-comic and post it to the room")


def setup():
    """
    This just moves the initial setup-commands to the top for better readability
    :return: -
    """

    plugin.add_config("url_only", is_required=True, default_value=False)
    plugin.add_config("notification_only", is_required=True, default_value=True)
    # replaced by xkcd_auto, only read once to move its rooms to the plugin's data
    plugin.add_config("room_list", is_required=False, default_value=[])
    plugin.add_command("xkcd", xkcd_command, "Post the most recent, a specific or a random xkcd-comic, or search them by title")
    plugin.add_command("xkcd_auto", xkcd_auto_command, "Turn posting new xkcd-comics to this room on or off", power_level=50)
    plugin.add_timer(xkcd_check, datetime.timedelta(hours=1))
    plugin.add_room_upgrade_handler(migrate_room)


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
        response: requests.Response = await asyncio.to_thread(requests.get, url, timeout=30)
        if response.status_code == 404 and number is not None:
            raise ComicNotFound(number)
        response.raise_for_status()
        data: dict = response.json()
        return Comic(int(data["num"]), data["safe_title"], data["alt"], data["img"])
    except ComicNotFound:
        raise
    except Exception as err:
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
        response: requests.Response = await asyncio.to_thread(requests.get, ARCHIVE_URL, timeout=30)
        response.raise_for_status()
        archive = [(int(number), html.unescape(title)) for number, title in ARCHIVE_ENTRY.findall(response.text)]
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
    exact: list[tuple[int, str]] = [comic for comic in comics if comic[1].casefold() == query]
    if exact:
        return exact[:1]
    patterns: list[re.Pattern] = [re.compile(rf"\b{re.escape(term)}", re.IGNORECASE) for term in terms]
    return [comic for comic in comics if all(pattern.search(comic[1]) for pattern in patterns)]


async def fetch_comic_image(comic: Comic) -> Image.Image | None:
    """
    Fetch the double resolution image of a comic, or the normal one if there's none, as for older comics
    :param comic: the Comic
    :return:    Image-Object if successfully retrieved,
                None otherwise
    """

    root, extension = os.path.splitext(comic.image_link)
    image: Image.Image | None = await plugin.fetch_image_from_url(f"{root}_2x{extension}")
    if image is None:
        image = await plugin.fetch_image_from_url(comic.image_link)
    return image


async def post_xkcd(client: AsyncClient, room_id: str, comic: Comic):
    """
    Post an xkcd-comic to a room
    :param client:
    :param room_id:
    :param comic:
    :return:
    """

    message: str = await format_message(comic)
    if plugin.read_config("url_only") == False:
        image: Image.Image | None = await fetch_comic_image(comic)
        if image is not None:
            # the comic is shown already, a preview of the links would only take up space
            await plugin.send_image(client, room_id, image, caption=message, markdown_convert=False, link_previews=False)
        else:
            # error retrieving the actual image or interactive comic without one, the link to the comic is all there is
            await plugin.send_message(client, room_id, message, markdown_convert=False)

    else:
        # relies on clients' link previews to show the comic
        await plugin.send_message(client, room_id, message, markdown_convert=False)


async def xkcd_command(command: Command):
    """
    Parse !xkcd-command and post comic to room if successfully fetched
    :param command:
    :return:
    """

    comic: Comic | None

    if len(command.args) == 0:
        # post most recent comic
        comic = await get_comic()

    elif len(command.args) == 1 and command.args[0].isdigit():
        # get a specific comic by id
        try:
            comic = await get_comic(int(command.args[0]))
        except ComicNotFound:
            latest: Comic | None = await get_comic()
            if latest is not None and int(command.args[0]) > latest.number:
                await plugin.respond_notice(command, f"There's no comic {command.args[0]}, the latest is {latest.number}.")
            else:
                await plugin.respond_notice(command, f"There's no comic {command.args[0]}.")
            return

    elif len(command.args) == 1 and command.args[0].casefold() == "random":
        comic = await get_random_comic()

    else:
        # search the comics' titles
        results: list[tuple[int, str]] | None = await search_comics(command.args)
        if results is None:
            await plugin.respond_notice(command, "Error searching comics.")
            return
        elif not results:
            await plugin.respond_notice(command, f"No comic found for &quot;{html.escape(' '.join(command.args))}&quot;.", markdown_convert=False)
            return
        elif len(results) > 1:
            lines: list[str] = [f"{number}: {html.escape(title)}" for number, title in results[:SEARCH_RESULTS]]
            if len(results) > SEARCH_RESULTS:
                lines.append(f"and {len(results) - SEARCH_RESULTS} more")
            await plugin.respond_notice(
                command,
                f"{len(results)} comics found, post one with <code>{plugin.command_prefix}xkcd &lt;id&gt;</code>:<br>\n" + "<br>\n".join(lines),
                markdown_convert=False,
            )
            return
        try:
            comic = await get_comic(results[0][0])
        except ComicNotFound:
            comic = None

    if comic is None:
        await plugin.respond_notice(command, "Error fetching comic.")
    else:
        await post_xkcd(command.client, command.room.room_id, comic)


async def xkcd_react(client: AsyncClient, room_id: str, event: ReactionEvent):
    """
    Triggered by a reaction to an xkcd_check message, posts the most recent xkcd-Comic if it's a 👀-reaction
    :param client:
    :param room_id: (str) the room-id, the reaction has been received on
    :param event: the event of the reaction
    :return:
    """

    if event.key == REACTION_KEY and plugin.has_hook("m.reaction", xkcd_react, [room_id]):
        comic: Comic | None = await get_comic()
        if comic is not None:
            await post_xkcd(client, room_id, comic)
        plugin.del_hook("m.reaction", xkcd_react, [room_id])


async def read_rooms() -> list[str]:
    """
    Read the rooms new comics are posted to. They used to be configured as room_list, which is moved to the plugin's data
    the first time.
    :return: the rooms' ids
    """

    rooms: list[str] | None = await plugin.read_data("rooms")
    if rooms is None:
        rooms = plugin.read_config("room_list") or []
        if rooms:
            await plugin.store_data("rooms", rooms)
            logger.warning(f"Moved the rooms of room_list to the plugin's data, remove room_list from {plugin.config_items_filename}, use xkcd_auto instead")
    return rooms


async def migrate_room(client: AsyncClient, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Post new comics to the replacement of an upgraded room
    :param client:
    :param old_room_id: the replaced room
    :param new_room_id: its replacement
    :return:
    """

    rooms: list[str] = await read_rooms()
    if old_room_id in rooms:
        rooms.remove(old_room_id)
        if new_room_id not in rooms:
            rooms.append(new_room_id)
        await plugin.store_data("rooms", rooms)
    return []


async def xkcd_auto_command(command: Command):
    """
    Turn posting new comics to the current room on or off
    :param command:
    :return:
    """

    if command.args:
        await plugin.respond_notice(command, f"Usage: `{plugin.command_prefix}xkcd_auto`")
        return

    room_id: str = command.room.room_id
    rooms: list[str] = await read_rooms()
    if room_id in rooms:
        rooms.remove(room_id)
        await plugin.store_data("rooms", rooms)
        await plugin.respond_notice(command, "New comics won't be posted to this room anymore.")
    else:
        rooms.append(room_id)
        await plugin.store_data("rooms", rooms)
        if plugin.read_config("notification_only") == True:
            await plugin.respond_notice(command, "New comics will be announced in this room.")
        else:
            await plugin.respond_notice(command, "New comics will be posted to this room.")


async def xkcd_check(client):
    """
    Check for a new xkcd comic and post it, or a message about its availability, to the rooms it has been turned on for
    :param client:
    :return:
    """

    room_list: list[str] = await read_rooms()
    if room_list:
        known_recent: int = await plugin.read_data("known_recent") or 0

        comic: Comic | None = await get_comic()
        if comic is None:
            return
        if comic.number > known_recent:
            if plugin.read_config("notification_only") == True:
                # notification_only is set, only post a notification about a new comic
                plugin.del_hook("m.reaction", xkcd_react)
                message_ids: list[str] = []
                for room_id in room_list:
                    message_id: str | None = await plugin.send_notice(
                        client,
                        room_id,
                        f"New xkcd-Comic: [{comic.title} ({comic.number})]({comic.link}). `{plugin.command_prefix}xkcd` or {REACTION_KEY} to display.",
                        # the comic is only shown when asked for
                        link_previews=False,
                    )
                    if message_id is not None:
                        await plugin.send_reaction(client, room_id, message_id, REACTION_KEY)
                        message_ids.append(message_id)
                if message_ids:
                    plugin.add_hook(
                        "m.reaction",
                        xkcd_react,
                        room_list,
                        message_ids,
                        hook_type="dynamic",
                        expires_after=datetime.timedelta(hours=REACTION_HOURS),
                    )

            else:
                for room_id in room_list:
                    await post_xkcd(client, room_id, comic)
            await plugin.store_data("known_recent", comic.number)


setup()
