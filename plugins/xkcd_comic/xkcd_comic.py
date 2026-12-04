import asyncio
import datetime
import os

from PIL import Image
from nio import AsyncClient, ReactionEvent

from core.bot_commands import Command
from core.plugin import Plugin
import logging
import xkcd

# how long a reaction to the notification about a new comic posts it
REACTION_HOURS: int = 24
# the reaction to the notification about a new comic posting it
REACTION_KEY: str = "👀"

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


async def format_message(comic: xkcd.Comic, link_comic: bool = False) -> str:
    """
    Format a message posting xkcd Comic number, title, alt-text and link to the explanation
    :param comic: the xkcd.Comic Object
    :param link_comic: whether to include the link to the comic in the message
    :return:
    """

    message: str = f"xkcd {comic.number}:  {comic.getTitle()}  \n{comic.altText}  \nExplanation: {comic.getExplanation()}"

    if link_comic:
        message = message.replace(f"xkcd {comic.number}", f"[xkcd {comic.number}]({comic.link})")

    return message


async def get_comic(comic_id: int | None = None) -> xkcd.Comic | None:
    """
    Retrieve the most recent or a specified xkcd-Comic
    :return:    xkcd.Comic if successfully retrieved,
                None otherwise
    """

    comic: xkcd.Comic
    try:
        if comic_id is None:
            return await asyncio.to_thread(xkcd.getLatestComic)
        else:
            return await asyncio.to_thread(xkcd.getComic, comic_id)
    except Exception:
        return None


async def fetch_comic_image(comic: xkcd.Comic) -> Image.Image | None:
    """
    Fetch the double resolution image of a comic, or the normal one if there's none, as for older comics
    :param comic: the xkcd.Comic Object
    :return:    Image-Object if successfully retrieved,
                None otherwise
    """

    root, extension = os.path.splitext(comic.imageLink)
    image: Image.Image | None = await plugin.fetch_image_from_url(f"{root}_2x{extension}")
    if image is None:
        image = await plugin.fetch_image_from_url(comic.imageLink)
    return image


async def post_xkcd(client: AsyncClient, room_id: str, comic: xkcd.Comic):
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

    comic: xkcd.Comic

    if len(command.args) == 0:
        # post most recent xkcd_comic
        comic = await get_comic()

    elif len(command.args) == 1 and command.args[0].isdigit():
        # get a specific comic by id
        comic = await get_comic(command.args[0])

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
        comic: xkcd.Comic = await get_comic()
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

        try:
            comic: xkcd.Comic = await asyncio.to_thread(xkcd.getLatestComic)
        except Exception:
            logger.warning(f"Unable to get latest xkcd-Comic.")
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
