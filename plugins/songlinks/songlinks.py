import asyncio
import re
from yarl import URL
from urlextract import URLExtract
import requests

from nio import AsyncClient, RoomMessageText
from core.bot_commands import Command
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
        await plugin.respond_notice(command, f"Automatic songlinks disabled.")

    else:
        # enable songlinks
        plugin.add_hook("m.room.message", songlinks_message, room_id_list=[command.room.room_id], hook_type="dynamic")
        await plugin.respond_notice(command, f"Automatic songlinks enabled.")


async def songlinks_message(client: AsyncClient, room_id: str, event: RoomMessageText):

    # check message for url
    extractor = URLExtract()
    urls = extractor.find_urls(event.body)
    allowed_domains = plugin.read_config("allowed_domains")
    patterns = plugin.read_config("patterns")

    for url in urls:
        parsed_url = URL(url)
        # check url for supported service
        if parsed_url.scheme == "https" and parsed_url.host in allowed_domains:
            pattern = patterns.get(allowed_domains.get(parsed_url.host))
            compiled_pattern = re.compile(pattern)
            if compiled_pattern.match(parsed_url.path):
                # fetch songlinks-link
                r = await asyncio.to_thread(
                    requests.get,
                    "https://api.musiclink.one/v2/resolve",
                    params={"q": url},
                    headers={"Authorization": f"Bearer {plugin.read_config('API-key')}"},
                    timeout=30,
                )
                if r.status_code == 200:
                    # post songlinks-link
                    item = (r.json().get("data") or [{}])[0]
                    song_artist = item.get("artist")
                    song_name = item.get("title")
                    song_url = item.get("url")

                    await plugin.send_notice(
                        client, room_id, f'Listen on your favorite streaming service: <a href="{song_url}">{song_artist} - {song_name}</a>'
                    )
                else:
                    logger.warning(f"song.link error {r.status_code} fetching {url}")


setup()
