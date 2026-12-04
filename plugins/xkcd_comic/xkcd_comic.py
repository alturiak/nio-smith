import asyncio
import datetime
import logging
import os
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

logger = logging.getLogger(__name__)
plugin = Plugin("xkcd_comic", "General", "Fetch an xkcd-comic and post it to the room")


def setup():
    """
    This just moves the initial setup-commands to the top for better readability
    :return: -
    """

    plugin.add_config("url_only", is_required=True, default_value=False)
    plugin.add_config("notification_only", is_required=True, default_value=True)
    plugin.add_config("room_list", is_required=False, default_value=[])
    plugin.add_command("xkcd", xkcd_command, "Post the most recent or a specific xkcd-comic")
    plugin.add_timer(xkcd_check, datetime.timedelta(hours=1))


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


async def format_message(comic: Comic, link_comic: bool = False) -> str:
    """
    Format a message posting xkcd Comic number, title, alt-text and link to the explanation
    :param comic: the Comic
    :param link_comic: whether to include the link to the comic in the message
    :return:
    """

    message: str = f"xkcd {comic.number}:  {comic.title}  \n{comic.alt_text}  \nExplanation: {comic.explanation}"

    if link_comic:
        message = message.replace(f"xkcd {comic.number}", f"[xkcd {comic.number}]({comic.link})", 1)

    return message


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

    if plugin.read_config("url_only") == False:
        image: Image.Image | None = await fetch_comic_image(comic)
        if image is not None:
            # the comic is shown already, a preview of the explanation would only take up space
            await plugin.send_image(client, room_id, image, caption=await format_message(comic), link_previews=False)
        else:
            # error retrieving the actual image, fall back to posting the url
            await plugin.send_message(client, room_id, await format_message(comic, link_comic=True))

    else:
        # relies on clients' link previews to show the comic
        await plugin.send_message(client, room_id, await format_message(comic, link_comic=True))


async def xkcd_command(command: Command):
    """
    Parse !xkcd-command and post comic to room if successfully fetched
    :param command:
    :return:
    """

    comic: Comic | None

    if len(command.args) == 0:
        # post most recent xkcd_comic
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

    else:
        await plugin.respond_notice(command, f"Too many arguments or malformed id - Usage: `{plugin.command_prefix}xkcd [id]`")
        return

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


async def xkcd_check(client):
    """
    Check for a new xkcd comic and post a message about its availability if room_list is specified.
    :param client:
    :return:
    """

    room_list: list[str] = plugin.read_config("room_list")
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
