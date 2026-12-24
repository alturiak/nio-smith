"""
The services of the bot for plugins written for the plugin interface `smith_api`, built on the backend (core/backend.py),
whichever Matrix client it uses. core/smith_runtime.py runs the plugins.
"""

import datetime
import io
import logging
from asyncio import sleep
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

from core import events, fuzzy, messages, paths, roommap, webfetch
from core.backend import Backend, RoomInfo
from core.version import BUILD, VERSION
from PIL import Image
from smith_api.data import Data
from smith_api.errors import MatrixRequestError
from smith_api.host import Host, SendOptions
from smith_api.types import Message, Profile

logger = logging.getLogger(__name__)

# a small file can hold a huge image, which would use up the memory when it's decoded
MAX_IMAGE_PIXELS: int = 50_000_000
# the only formats of downloaded images which are read: Pillow knows many more, and files from the web could reach the code of each
IMAGE_FORMATS: tuple[str, ...] = ("JPEG", "PNG", "GIF", "WEBP")


class BackendHost(Host):
    """The services of the bot for one plugin"""

    def __init__(self, backend: Backend, command_prefix: str, plugin_name: str, config: Any, data: Data, tz: datetime.tzinfo, privileged: bool = False):
        super().__init__(plugin_name, config, data, privileged)
        # moves everything from one room to another (RoomUpgrader.request), set by the plugin loader for privileged plugins
        self.room_upgrade: Callable[[str, str], Awaitable[None]] | None = None
        self.__backend: Backend = backend
        self.__command_prefix: str = command_prefix
        self.__timezone: datetime.tzinfo = tz

    @property
    def user_id(self) -> str:
        return self.__backend.user_id

    @property
    def command_prefix(self) -> str:
        return self.__command_prefix

    @property
    def timezone(self) -> datetime.tzinfo:
        return self.__timezone

    @property
    def files(self) -> Path:
        return Path(paths.plugin_data(self.plugin_name)).absolute()

    async def send(self, room_id: str, text: str, options: SendOptions) -> str:
        if options.delay > 0 and not options.notice:
            delay: int = min(options.delay, 1000)
            await self.__backend.typing(room_id, True, timeout=delay)
            await sleep(delay / 1000)
            await self.__backend.typing(room_id, False)
        if options.expanded:
            text = await messages.in_background(messages.expandable_body, text, options.expanded)
        try:
            return await messages.send_text(
                self.__backend,
                room_id,
                text,
                notice=options.notice,
                markdown=options.markdown,
                link_previews=options.link_previews,
                mention_room=options.mention_room,
                mention_users=options.mentions,
                msgtype="" if options.notice else options.msgtype,
                ref=self.__ref(options),
            )
        except MatrixRequestError as err:
            # not the message itself, it may contain confidential data
            logger.warning(f"Error sending a message to {room_id}: {err}")
            raise

    def __ref(self, options: SendOptions) -> dict | None:
        """:return: what the plugin attaches to a message, under its name, None if it attaches nothing"""
        return {self.plugin_name: options.ref} if options.ref is not None else None

    async def edit(self, room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        if options.expanded:
            text = await messages.in_background(messages.expandable_body, text, options.expanded)
        try:
            await messages.edit_text(
                self.__backend,
                room_id,
                event_id,
                text,
                message_type="m.notice" if options.notice else "m.text",
                link_previews=options.link_previews,
                mention_room=options.mention_room,
                mention_users=options.mentions,
                ref=self.__ref(options),
            )
        except MatrixRequestError as err:
            # edits are best effort, like updates of notices
            logger.warning(f"Could not edit {event_id} in {room_id}: {err}")

    async def redact(self, room_id: str, event_id: str, reason: str = "") -> None:
        await self.__backend.redact(room_id, event_id, reason)

    async def react(self, room_id: str, event_id: str, key: str) -> str:
        return await messages.send_reaction(self.__backend, room_id, event_id, key)

    @property
    def server_name(self) -> str:
        return self.__backend.server_name

    @property
    def version(self) -> str:
        return VERSION

    @property
    def build(self) -> str:
        return BUILD

    @property
    def backend(self) -> str:
        return self.__backend.name

    @property
    def rate_limited(self) -> bool:
        return self.__backend.rate_limited

    async def leave_room(self, room_id: str, forget: bool) -> None:
        if not await self.__backend.leave(room_id):
            raise MatrixRequestError(f"Could not leave {room_id}, see the log")
        if forget:
            try:
                await self.__backend.forget(room_id)
            except MatrixRequestError as err:
                raise MatrixRequestError(f"Left {room_id}, but could not forget it: {err}", err.status, err.errcode) from err

    async def request_room_upgrade(self, old_room_id: str, new_room_id: str) -> None:
        if self.room_upgrade is None:
            raise MatrixRequestError("Room upgrades aren't available")
        await self.room_upgrade(old_room_id, new_room_id)

    def resolve_room(self, room_id: str) -> str:
        return roommap.resolve(room_id)

    def rooms(self) -> list[str]:
        return self.__backend.rooms()

    def room_details(self, room_id: str) -> dict[str, Any]:
        room: RoomInfo | None = self.__backend.room(room_id)
        if room is None:
            return {}
        return {"version": room.version, "encrypted": room.encrypted, "member_count": room.member_count, "named": room.named, "invited": dict(room.invited)}

    def room_user_ids(self, room_id: str) -> list[str]:
        return self.__backend.room_user_ids(room_id)

    async def send_image(self, room_id: str, image: Any, caption: str, options: SendOptions) -> str:
        return await messages.send_image(self.__backend, room_id, image, caption=caption, markdown=options.markdown, link_previews=options.link_previews)

    async def fetch_image(self, url: str) -> Any:
        try:
            image: Any = Image.open(io.BytesIO(await webfetch.fetch(url)), formats=IMAGE_FORMATS)
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError(f"{image.width}x{image.height} is too large")
            return image
        except Exception as err:
            logger.debug(f"Could not fetch an image from {url}: {err!r}")
            return None

    async def resolve_alias(self, alias: str) -> str | None:
        return await self.__backend.resolve_alias(alias)

    async def read_message(self, room_id: str, event_id: str) -> Message | None:
        source: dict | None = await self.__backend.get_event(room_id, event_id)
        if source is None or source.get("type") != "m.room.message" or events.content(source).get("msgtype") not in ("m.text", "m.notice"):
            return None
        if events.replaced_event_id(source):
            return None
        content: dict[str, Any] = dict(await messages.latest_content(self.__backend, room_id, source))
        body: Any = content.get("body")
        if not isinstance(body, str):
            return None
        # an edit's new content doesn't repeat the relation to the message replied to
        relation: Any = events.content(source).get("m.relates_to")
        if relation:
            content["m.relates_to"] = relation
        if isinstance(relation, dict) and relation.get("m.in_reply_to"):
            body = strip_reply_fallback(body)
        formatted: Any = content.get("formatted_body")
        # what the plugin attached, only from the bot's own messages: anyone else could put anything there
        refs: Any = content.get(messages.REF_KEY) if source["sender"] == self.__backend.user_id else None
        return Message(
            id=source["event_id"],
            room_id=room_id,
            sender=source["sender"],
            timestamp=source.get("origin_server_ts", 0),
            source=source | {"content": content},
            body=body,
            formatted_body=formatted if isinstance(formatted, str) else None,
            ref=refs.get(self.plugin_name) if isinstance(refs, dict) else None,
        )

    async def members(self, room_id: str) -> dict[str, str]:
        return {user_id: profile.display_name or user_id for user_id, profile in (await self.__backend.joined_members(room_id)).items()}

    async def profile(self, user_id: str) -> Profile:
        return await self.__backend.profile(user_id)

    def similarity(self, first: str, second: str) -> int | None:
        return fuzzy.ratio(first, second)

    def room_name(self, room_id: str) -> str:
        room: RoomInfo | None = self.__backend.room(room_id)
        return room.name if room else room_id

    async def display_name(self, room_id: str | None, user_id: str) -> str:
        if room_id and (name := self.__backend.room_user_name(room_id, user_id)):
            return name
        try:
            profile: Profile = await self.__backend.profile(user_id)
        except MatrixRequestError:
            return user_id
        return profile.display_name or user_id

    async def power_level(self, room_id: str, user_id: str) -> int:
        return await self.__backend.power_level(room_id, user_id)


def strip_reply_fallback(body: str) -> str:
    """The body of a reply without the quote of the message it replies to, which older clients put in front of it"""

    lines: list[str] = body.split("\n")
    if not lines[0].startswith("> <"):
        return body
    quoted: int = next((i for i, line in enumerate(lines) if not line.startswith(">")), len(lines))
    return "\n".join(lines[quoted:]).lstrip("\n")
