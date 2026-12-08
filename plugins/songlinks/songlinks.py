import asyncio
import re
from yarl import URL
from urlextract import URLExtract
import requests

from nio import AsyncClient, RoomMessageText
from core.bot_commands import Command
from core.chat_functions import get_new_content, get_replaced_event_id
from core.plugin import Plugin
import logging

logger = logging.getLogger(__name__)

plugin = Plugin("songlinks", "General", "Automatically fetches songlinks for music links")


def setup():
    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("allowed_domains", default_value=None, is_required=True)
    plugin.add_config("patterns", default_value=None, is_required=True)
    plugin.add_config("API-key", default_value=None, is_required=True)
    plugin.add_command("songlinks", songlinks_command, "Enable/disable automatic songlinks", room_id=plugin.read_config("room_list"), power_level=50)


async def songlinks_command(command: Command):
    """
    Turn automatic songlinks links on or off
    :param command:
    :return:
    """

    if plugin.has_hook("m.room.message", songlinks_message, room_id_list=[command.room.room_id]):
        # disable songlinks
        plugin.del_hook("m.room.message", songlinks_message, room_id_list=[command.room.room_id])
        plugin.del_hook("m.replace", songlinks_edit, room_id_list=[command.room.room_id])
        await plugin.respond_notice(command, f"Automatic songlinks disabled.")

    else:
        # enable songlinks
        plugin.add_hook("m.room.message", songlinks_message, room_id_list=[command.room.room_id], hook_type="dynamic")
        plugin.add_hook("m.replace", songlinks_edit, room_id_list=[command.room.room_id], hook_type="dynamic")
        await plugin.respond_notice(command, f"Automatic songlinks enabled.")


def find_song_urls(body: str) -> list[str]:
    """
    :param body: the body of a message
    :return: the links to songs on supported music platforms in the message, except in the text of a replied-to message
    """

    # strip body of replied-to text from the message
    message: str = "\n".join([line for line in body.split("\n") if not line.startswith("> ")])
    allowed_domains = plugin.read_config("allowed_domains")
    patterns = plugin.read_config("patterns")

    urls: list[str] = []
    for url in URLExtract().find_urls(message):
        try:
            parsed_url: URL = URL(url)
        except ValueError:
            continue
        # check url for supported service
        if parsed_url.scheme == "https" and parsed_url.host in allowed_domains:
            if re.match(patterns.get(allowed_domains.get(parsed_url.host)), parsed_url.path):
                urls.append(url)
    return urls


async def song_message(url: str) -> str | None:
    """
    :param url: the link to a song
    :return: the songlink for it, None if it couldn't be retrieved
    """

    try:
        r = await asyncio.to_thread(
            requests.get,
            "https://api.musiclink.one/v2/resolve",
            params={"q": url},
            headers={"Authorization": f"Bearer {plugin.read_config('API-key')}"},
            timeout=30,
        )
    except requests.exceptions.RequestException as err:
        logger.warning(f"Connection to song.link failed fetching {url}: {err}")
        return None
    if r.status_code != 200:
        logger.warning(f"song.link error {r.status_code} fetching {url}")
        return None

    item = (r.json().get("data") or [{}])[0]
    song_artist = item.get("artist")
    song_name = item.get("title")
    song_url = item.get("url")
    return f'Listen on your favorite streaming service: <a href="{song_url}">{song_artist} - {song_name}</a>'


async def songlinks_message(client: AsyncClient, room_id: str, event: RoomMessageText):
    """
    Post a songlink for each link to a song in a message
    :param client:
    :param room_id:
    :param event:
    :return:
    """

    # for rooms in which songlinks have been enabled before edits were followed
    plugin.add_hook("m.replace", songlinks_edit, room_id_list=[room_id], hook_type="dynamic")

    if notices := await plugin.update_notices(client, room_id, {}, find_song_urls(event.body), song_message):
        # to edit the songlinks along with the message
        plugin.set_hook_context("m.replace", songlinks_edit, event.event_id, notices)


async def songlinks_edit(client: AsyncClient, room_id: str, event: RoomMessageText, context: dict[str, str] | None):
    """
    Follow the edit of a message: songlinks for links no longer in the message are replaced with those for new ones, or
    redacted, further ones are posted
    :param client:
    :param room_id:
    :param event: the edit
    :param context: the songlinks posted for the message so far, by link
    :return:
    """

    notices: dict[str, str] = await plugin.update_notices(
        client, room_id, context or {}, find_song_urls(get_new_content(event).get("body") or ""), song_message
    )
    if notices != (context or {}):
        plugin.set_hook_context("m.replace", songlinks_edit, get_replaced_event_id(event), notices or None)


setup()
