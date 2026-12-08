from typing import Any

import asyncio
import requests
from nio import AsyncClient, RoomMessageText
from urlextract import URLExtract

from core.bot_commands import Command
from core.chat_functions import get_new_content, get_replaced_event_id
from core.plugin import Plugin
import logging
import re
from yarl import URL
from datetime import datetime, timedelta
from humanize import naturaldate, intword, precisedelta

logger = logging.getLogger(__name__)
plugin = Plugin(
    "youtube",
    "Lookup",
    "Watches for youtube links and posts video title, description, thumbnail and other various details",
)

# length of youtube's video ids
VIDEO_ID_LENGTH: int = 11


def setup():
    plugin.add_config("api_key", is_required=True)
    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("enable_dislikes", default_value=True, is_required=True)
    plugin.add_command("youtube", youtube_command, "Enable/disable automatic youtube link preview")


def parse_duration(iso_duration):
    """Parses an ISO 8601 duration string into a datetime.timedelta instance.
    Args:
        iso_duration: an ISO 8601 duration string.
    Returns:
        a datetime.timedelta instance
    """
    m = re.match(r"^P(?:(\d+)Y)?(?:(\d+)M)?(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:.\d+)?)S)?$", iso_duration)
    if m is None:
        raise ValueError("invalid ISO 8601 duration string")

    days = 0
    hours = 0
    minutes = 0
    seconds = 0.0

    # Years and months are not being utilized here, as there is not enough
    # information provided to determine which year and which month.
    # Python's time_delta class stores durations as days, seconds and
    # microseconds internally, and therefore we'd have to
    # convert parsed years and months to specific number of days.

    if m[3]:
        days = int(m[3])
    if m[4]:
        hours = int(m[4])
    if m[5]:
        minutes = int(m[5])
    if m[6]:
        seconds = float(m[6])

    return timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)


async def youtube_command(command: Command):
    """
    Turn automatic youtube previews on or off
    :param command:
    :return:
    """

    if plugin.has_hook("m.room.message", youtube_message, room_id_list=[command.room.room_id]):
        # disable youtube previews
        plugin.del_hook("m.room.message", youtube_message, room_id_list=[command.room.room_id])
        plugin.del_hook("m.replace", youtube_edit, room_id_list=[command.room.room_id])
        await plugin.respond_notice(command, f"Automatic youtube previews disabled.")

    else:
        # enable youtube previews
        plugin.add_hook("m.room.message", youtube_message, room_id_list=[command.room.room_id], hook_type="dynamic")
        plugin.add_hook("m.replace", youtube_edit, room_id_list=[command.room.room_id], hook_type="dynamic")
        await plugin.respond_notice(command, f"Automatic youtube previews enabled.")


def find_video_ids(body: str) -> list[str]:
    """
    :param body: the body of a message
    :return: the ids of the videos linked in the message, except in the text of a replied-to message, without duplicates
    """

    # strip body of replied-to text from the message
    line: str
    actual_message: str = "\n".join([line for line in body.split("\n") if not line.startswith("> ")])

    video_ids: list[str] = []
    for url in URLExtract().find_urls(actual_message):
        try:
            parsed_url: URL = URL(url)
        except ValueError:
            continue
        if parsed_url.scheme != "https":
            continue

        video_id: str | None = None
        segments: list[str] = [segment for segment in parsed_url.path.split("/") if segment]
        if parsed_url.host in ["www.youtube.com", "youtube.com"]:
            if segments[:1] == ["shorts"] and len(segments) > 1:
                video_id = segments[1]
            else:
                video_id = parsed_url.query.get("v")
        elif parsed_url.host == "youtu.be" and segments:
            video_id = segments[0]

        if video_id:
            video_ids.append(video_id[:VIDEO_ID_LENGTH])
    return list(dict.fromkeys(video_ids))


async def video_message(video_id: str) -> str | None:
    """
    :param video_id: the id of a video
    :return: the details of the video, None if they couldn't be retrieved, e.g. because there's no video with this id
    """

    parts: str = "snippet,contentDetails,statistics"
    # The part parameter identifies groups of properties that should be returned for a resource.
    fields: str = "items(snippet(title,publishedAt,thumbnails,channelTitle),contentDetails(duration),statistics(viewCount,likeCount))"
    # The fields parameter filters the API response to only return specific properties within the requested resource parts.

    try:
        youtube_response: requests.Response = await asyncio.to_thread(
            requests.get,
            f'https://www.googleapis.com/youtube/v3/videos?id={video_id}&key={plugin.read_config("api_key")}&fields={fields}&part={parts}',
            timeout=10,
        )
    except requests.exceptions.RequestException as err:
        logger.warning(f"Connection to youtube-API failed: {err}")
        return None

    if youtube_response.status_code != 200:
        logger.warning(f"Error in youtube API response: {youtube_response.status_code}")
        return None

    response_json: dict[str, Any] = youtube_response.json()
    if not response_json.get("items"):
        # e.g. a typo in the link
        logger.debug(f"No youtube video with id {video_id}")
        return None
    video = response_json.get("items")[0]
    video_title: str = video.get("snippet").get("title")
    try:
        video_thumbnail: str = video.get("snippet").get("thumbnails").get("standard").get("url")
    except AttributeError:
        video_thumbnail: str = ""
    video_date: str = video.get("snippet").get("publishedAt")
    video_date_dt = datetime.fromisoformat(video_date)
    channel_title: str = video.get("snippet").get("channelTitle")
    try:
        video_duration: timedelta = parse_duration(video.get("contentDetails").get("duration"))
    except TypeError:
        video_duration: timedelta = timedelta(0)
    youtube_views: int = int(video.get("statistics").get("viewCount"))
    # check if public likes have been disabled
    if video.get("statistics").get("likeCount"):
        youtube_likes: int = int(video.get("statistics").get("likeCount"))
    else:
        youtube_likes: str = "❌"

    youtube_dislike_dislikes: int | None = None
    if plugin.read_config("enable_dislikes"):
        try:
            youtube_dislike_response: requests.Response = await asyncio.to_thread(
                requests.get, f"https://returnyoutubedislikeapi.com/Votes?videoId={video_id}", timeout=10
            )
            if youtube_dislike_response.status_code == 200:
                youtube_dislike_dislikes = youtube_dislike_response.json().get("dislikes")
            else:
                logger.warning(f"Error in youtube-dislike API response: {youtube_dislike_response.status_code}")
        except requests.exceptions.RequestException as err:
            logger.warning(f"Connection to youtube-dislike-API failed: {err}")

    if video_thumbnail != "":
        link: str = f'<a href="{video_thumbnail}">-</a>'
    else:
        link: str = "-"

    if video_duration > timedelta(seconds=0):
        if video_duration < timedelta(minutes=1):
            video_duration_str: str = precisedelta(video_duration, minimum_unit="seconds", format="%0.0f")
        else:
            video_duration_str: str = precisedelta(video_duration, minimum_unit="minutes", format="%0.0f")
    else:
        video_duration_str: str = "live"

    message: str = (
        f"{channel_title} {link} **{video_title}**  \n📅 {naturaldate(video_date_dt)} | ⌛ {video_duration_str} | 👀 {intword(youtube_views)} | 👍 {intword(youtube_likes)}"
    )

    if youtube_dislike_dislikes is not None:
        message += f" | 👎 ~{intword(youtube_dislike_dislikes)}"
    return message


async def youtube_message(client: AsyncClient, room_id: str, event: RoomMessageText):
    """
    Post the details of each video linked in a message
    :param client:
    :param room_id:
    :param event:
    :return:
    """

    # for rooms in which the previews have been enabled before edits were followed
    plugin.add_hook("m.replace", youtube_edit, room_id_list=[room_id], hook_type="dynamic")

    if notices := await plugin.update_notices(client, room_id, {}, find_video_ids(event.body), video_message):
        # to edit the details along with the message
        plugin.set_hook_context("m.replace", youtube_edit, event.event_id, notices)


async def youtube_edit(client: AsyncClient, room_id: str, event: RoomMessageText, context: dict[str, str] | None):
    """
    Follow the edit of a message: the details of videos no longer linked are replaced with those of newly linked ones,
    or redacted, further ones are posted
    :param client:
    :param room_id:
    :param event: the edit
    :param context: the details posted for the message so far, by video id
    :return:
    """

    notices: dict[str, str] = await plugin.update_notices(
        client, room_id, context or {}, find_video_ids(get_new_content(event).get("body") or ""), video_message
    )
    if notices != (context or {}):
        plugin.set_hook_context("m.replace", youtube_edit, get_replaced_event_id(event), notices or None)


setup()
