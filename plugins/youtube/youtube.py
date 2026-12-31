import html
import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import requests
from humanize import intword, naturaldate, precisedelta
from yarl import URL

from smith_api import CommandContext, Context, Edit, EventContext, Message, OldState, Plugin, UpgradeContext, escape
from smith_api.links import find_links

# length of youtube's video ids
VIDEO_ID_LENGTH: int = 11

# the services' answers have a few kB
MAX_ANSWER_BYTES: int = 1024 * 1024

# how long edits of a message are followed after its previews have been posted, as the old plugin interface did
EDITS_FOLLOWED: timedelta = timedelta(minutes=60)


@dataclass
class Config:
    """youtube.yaml"""

    # the key of the YouTube Data API
    api_key: str
    # the rooms the command is offered in, all if empty
    room_list: list[str] = field(default_factory=list)
    # also show the dislikes estimated by returnyoutubedislike.com
    enable_dislikes: bool = True
    # the power level needed to turn previews on and off
    power_level: int = 50


plugin = Plugin(
    "youtube",
    category="Lookup",
    description="Watches for youtube links and posts video title, description, thumbnail and other various details",
    config=Config,
)


@plugin.on_old_state
async def enabled_rooms(ctx: Context, state: OldState):
    """Take over the rooms previews were turned on in, kept as dynamic hooks by the old plugin interface"""

    rooms: list[str] = await ctx.data.get("rooms", [])
    await ctx.data.set("rooms", list(dict.fromkeys(rooms + state.hook_rooms("m.room.message", "youtube_message"))))


@plugin.on_room_upgrade
async def move_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    rooms: list[str] = await ctx.data.get("rooms", [])
    if old_room_id in rooms:
        await ctx.data.set("rooms", list(dict.fromkeys(new_room_id if room == old_room_id else room for room in rooms)))
    return []


async def is_enabled(ctx: Context, room_id: str) -> bool:
    return room_id in await ctx.data.get("rooms", [])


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


@plugin.command(rooms=lambda config: config.room_list, power_level=lambda config: config.power_level)
async def youtube(ctx: CommandContext):
    """Enable/disable automatic youtube link preview"""

    rooms: list[str] = await ctx.data.get("rooms", [])
    if ctx.room.id in rooms:
        rooms.remove(ctx.room.id)
        await ctx.data.set("rooms", rooms)
        await ctx.reply("Automatic youtube previews disabled.")
    else:
        await ctx.data.set("rooms", rooms + [ctx.room.id])
        await ctx.reply("Automatic youtube previews enabled.")


def find_video_ids(body: str) -> list[str]:
    """
    :param body: the body of a message
    :return: the ids of the videos linked in the message, except in the text of a replied-to message, without duplicates
    """

    # strip body of replied-to text from the message
    line: str
    actual_message: str = "\n".join([line for line in body.split("\n") if not line.startswith("> ")])

    video_ids: list[str] = []
    for url in find_links(actual_message):
        try:
            parsed_url: URL = URL(url)
            # only decoded here, fails for names like xn--a
            host: str | None = parsed_url.host
        except ValueError:
            continue
        if parsed_url.scheme != "https":
            continue

        video_id: str | None = None
        segments: list[str] = [segment for segment in parsed_url.path.split("/") if segment]
        if host in ["www.youtube.com", "youtube.com"]:
            if segments[:1] == ["shorts"] and len(segments) > 1:
                video_id = segments[1]
            else:
                video_id = parsed_url.query.get("v")
        elif host == "youtu.be" and segments:
            video_id = segments[0]

        if video_id:
            video_ids.append(video_id[:VIDEO_ID_LENGTH])
    return list(dict.fromkeys(video_ids))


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


async def video_message(ctx: Context, video_id: str) -> str | None:
    """
    :param ctx:
    :param video_id: the id of a video
    :return: the details of the video, None if they couldn't be retrieved, e.g. because there's no video with this id
    """

    parts: str = "snippet,contentDetails,statistics"
    # The part parameter identifies groups of properties that should be returned for a resource.
    fields: str = "items(snippet(title,publishedAt,thumbnails,channelTitle),contentDetails(duration),statistics(viewCount,likeCount))"
    # The fields parameter filters the API response to only return specific properties within the requested resource parts.

    try:
        response_json: dict[str, Any] = await asyncio.to_thread(
            fetch_json,
            "https://www.googleapis.com/youtube/v3/videos",
            params={"id": video_id, "fields": fields, "part": parts},
            # not in the address, which errors contain
            headers={"X-Goog-Api-Key": ctx.config.api_key},
            timeout=10,
        )
    except requests.exceptions.RequestException as err:
        ctx.log.warning(f"Connection to youtube-API failed: {type(err).__name__}")
        return None
    except UnexpectedAnswer as err:
        ctx.log.warning(f"Error in youtube API response: {err}")
        return None

    if not response_json.get("items"):
        # e.g. a typo in the link
        ctx.log.debug(f"No youtube video with id {video_id}")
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
    if ctx.config.enable_dislikes:
        try:
            youtube_dislike_answer: dict[str, Any] = await asyncio.to_thread(
                fetch_json, "https://returnyoutubedislikeapi.com/Votes", params={"videoId": video_id}, timeout=10
            )
            # only a number, as it's posted as it is
            if type(youtube_dislike_answer.get("dislikes")) is int:
                youtube_dislike_dislikes = youtube_dislike_answer["dislikes"]
        except UnexpectedAnswer as err:
            ctx.log.warning(f"Error in youtube-dislike API response: {err}")
        except requests.exceptions.RequestException as err:
            ctx.log.warning(f"Connection to youtube-dislike-API failed: {type(err).__name__}")

    # line breaks would end the link
    video_thumbnail = "".join(video_thumbnail.split())
    if video_thumbnail.startswith("https://"):
        link: str = f'<a href="{html.escape(video_thumbnail)}">-</a>'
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
        f"{escape(channel_title)} {link} **{escape(video_title)}**  \n📅 {naturaldate(video_date_dt)} | ⌛ {video_duration_str} | 👀 {intword(youtube_views)} | 👍 {intword(youtube_likes)}"
    )

    if youtube_dislike_dislikes is not None:
        message += f" | 👎 ~{intword(youtube_dislike_dislikes)}"
    return message


async def update_previews(ctx: EventContext, body: str, posted: dict[str, str] | None = None) -> dict[str, str]:
    """
    Bring the previews for a message in step with the videos it links: post those of new videos, replace or redact those
    of videos no longer linked
    :param ctx:
    :param body: the message's current body
    :param posted: the previews posted for it so far, event ids by video id
    :return: the previews posted for it now, event ids by video id
    """

    notices = ctx.notices(lambda video_id: video_message(ctx, video_id), posted=posted)
    return await notices.update(find_video_ids(body))


@plugin.on(Message)
async def youtube_message(ctx: EventContext[Message]):
    """Post the details of each video linked in a message, and follow its edits"""

    if await is_enabled(ctx, ctx.room.id) and (posted := await update_previews(ctx, ctx.event.body)):
        ctx.watch(Edit, of=ctx.event, handler=youtube_edited, expires=EDITS_FOLLOWED, context=posted)


@plugin.on(Edit)
async def youtube_edit(ctx: EventContext[Edit]):
    """Post previews for videos linked by editing the room's latest message, if it has none yet"""

    if ctx.watching(Edit, handler=youtube_edited, of=ctx.event.replaces) or not await is_enabled(ctx, ctx.room.id):
        return
    if posted := await update_previews(ctx, ctx.event.body):
        ctx.watch(Edit, of=ctx.event.replaces, handler=youtube_edited, expires=EDITS_FOLLOWED, context=posted)


@plugin.handler
async def youtube_edited(ctx: EventContext[Edit]):
    """Follow the edit of a message with previews: those of videos no longer linked are replaced or redacted"""

    if not await is_enabled(ctx, ctx.room.id):
        return
    if posted := await update_previews(ctx, ctx.event.body, ctx.context):
        ctx.set_context(posted)
    else:
        ctx.unwatch(Edit, handler=youtube_edited, of=ctx.event.replaces)
