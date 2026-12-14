"""
The services of the bot for plugins written for the plugin interface `smith_api`, on matrix-nio, and the conversion of
matrix-nio's events to the types of `smith_api`. core/smith_runtime.py runs the plugins.
"""

import asyncio
import datetime
import io
import logging
from asyncio import sleep
from pathlib import Path
from collections.abc import Awaitable, Callable
from typing import Any

import requests
from nio import (
    AsyncClient,
    EncryptionError,
    JoinedMembersResponse,
    MatrixRoom,
    ProfileGetResponse,
    MegolmEvent,
    ReactionEvent,
    RoomForgetResponse,
    RoomGetEventResponse,
    RoomMessageNotice,
    RoomMessageText,
    RoomResolveAliasResponse,
    RoomRedactResponse,
    RoomSendResponse,
)

from core import fuzzy, membership, paths, roommap
from core.devicetrust import DeviceTrust
from core.version import VERSION
from core.chat_functions import (
    expandable_body,
    get_latest_content,
    get_new_content,
    get_replaced_event_id,
    redact_event,
    send_image,
    send_reaction,
    send_replace,
    send_text_to_room,
)
from core.powerlevels import get_user_level
from PIL import Image
from smith_api.data import Data
from smith_api.errors import MatrixRequestError
from smith_api.host import Host, SendOptions
from smith_api.types import Edit, Message, Profile, Reaction

logger = logging.getLogger(__name__)

# checks the devices messages were sent from, if insecure devices are excluded, set by main.py
device_trust: DeviceTrust | None = None


def request_error(message: str, response: object) -> MatrixRequestError:
    """A MatrixRequestError for a failed request, with the homeserver's error code if it sent one"""
    return MatrixRequestError(f"{message}: {response}", errcode=getattr(response, "status_code", None))


class NioHost(Host):
    """The services of the bot for one plugin, on matrix-nio"""

    def __init__(self, client: AsyncClient, command_prefix: str, plugin_name: str, config: Any, data: Data, tz: datetime.tzinfo, privileged: bool = False):
        super().__init__(plugin_name, config, data, privileged)
        # moves everything from one room to another (RoomUpgrader.request), set by the plugin loader for privileged plugins
        self.room_upgrade: Callable[[str, str], Awaitable[None]] | None = None
        self.__client: AsyncClient = client
        self.__command_prefix: str = command_prefix
        self.__timezone: datetime.tzinfo = tz

    @property
    def user_id(self) -> str:
        return self.__client.user_id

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
            await self.__client.room_typing(room_id, timeout=delay)
            await sleep(delay / 1000)
            await self.__client.room_typing(room_id, typing_state=False)
        if options.expanded:
            text = expandable_body(text, options.expanded)
        response = await send_text_to_room(
            self.__client,
            room_id,
            text,
            notice=options.notice,
            markdown_convert=options.markdown,
            link_previews=options.link_previews,
            mention_room=options.mention_room,
            mention_users=options.mentions,
            msgtype="" if options.notice else options.msgtype,
        )
        if not isinstance(response, RoomSendResponse):
            # not the message itself, it may contain confidential data
            logger.warning(f"Error sending a message to {room_id}: {response}")
            raise request_error(f"Could not send a message to {room_id}", response)
        return response.event_id

    async def edit(self, room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        if options.expanded:
            text = expandable_body(text, options.expanded)
        await send_replace(
            self.__client,
            room_id,
            event_id,
            text,
            message_type="m.notice" if options.notice else "m.text",
            link_previews=options.link_previews,
            mention_room=options.mention_room,
            mention_users=options.mentions,
        )

    async def redact(self, room_id: str, event_id: str, reason: str = "") -> None:
        response = await redact_event(self.__client, room_id, event_id, reason)
        if not isinstance(response, RoomRedactResponse):
            raise request_error(f"Could not redact {event_id} in {room_id}", response)

    async def react(self, room_id: str, event_id: str, key: str) -> str:
        reaction_id: str | None = await send_reaction(self.__client, room_id, event_id, key)
        if reaction_id is None:
            raise MatrixRequestError(f"Could not react to {event_id} in {room_id}")
        return reaction_id

    @property
    def server_name(self) -> str:
        return self.__client.user_id.split(":", 1)[1]

    @property
    def version(self) -> str:
        return VERSION

    @property
    def rate_limited(self) -> bool:
        return membership.is_ratelimited("send")

    async def leave_room(self, room_id: str, forget: bool) -> None:
        if not await membership.leave(self.__client, room_id):
            raise MatrixRequestError(f"Could not leave {room_id}, see the log")
        if forget:
            response = await self.__client.room_forget(room_id)
            if not isinstance(response, RoomForgetResponse):
                raise request_error(f"Left {room_id}, but could not forget it", response)

    async def request_room_upgrade(self, old_room_id: str, new_room_id: str) -> None:
        if self.room_upgrade is None:
            raise MatrixRequestError("Room upgrades aren't available")
        await self.room_upgrade(old_room_id, new_room_id)

    def resolve_room(self, room_id: str) -> str:
        return roommap.resolve(room_id)

    def rooms(self) -> list[str]:
        return list(self.__client.rooms)

    def room_details(self, room_id: str) -> dict[str, Any]:
        room: MatrixRoom | None = self.__client.rooms.get(room_id)
        if room is None:
            return {}
        return {
            "version": room.room_version,
            "encrypted": room.encrypted,
            "member_count": room.member_count,
            "named": bool(room.name or room.canonical_alias),
            "invited": {user_id: room.user_name(user_id) or user_id for user_id in room.invited_users},
        }

    def room_user_ids(self, room_id: str) -> list[str]:
        room: MatrixRoom | None = self.__client.rooms.get(room_id)
        return list(room.users) if room else []

    async def send_image(self, room_id: str, image: Any, caption: str, options: SendOptions) -> str:
        response = await send_image(self.__client, room_id, image, caption=caption, markdown_convert=options.markdown, link_previews=options.link_previews)
        if not isinstance(response, RoomSendResponse):
            raise request_error(f"Could not send an image to {room_id}", response)
        return response.event_id

    async def fetch_image(self, url: str) -> Any:
        try:
            response = await asyncio.to_thread(requests.get, url, timeout=30)
            response.raise_for_status()
            return Image.open(io.BytesIO(response.content))
        except Exception as err:
            logger.debug(f"Could not fetch an image from {url}: {err!r}")
            return None

    async def resolve_alias(self, alias: str) -> str | None:
        response = await self.__client.room_resolve_alias(alias)
        return response.room_id if isinstance(response, RoomResolveAliasResponse) else None

    async def read_message(self, room_id: str, event_id: str) -> Message | None:
        response = await self.__client.room_get_event(room_id, event_id)
        if not isinstance(response, RoomGetEventResponse):
            logger.warning(f"Could not get {event_id} in {room_id}: {response}")
            return None
        event = response.event
        if isinstance(event, MegolmEvent):
            event.room_id = room_id
            try:
                event = self.__client.decrypt_event(event)
            except EncryptionError as err:
                logger.warning(f"Could not decrypt {event_id} in {room_id}: {err}")
                return None
        if not isinstance(event, (RoomMessageText, RoomMessageNotice)) or get_replaced_event_id(event):
            return None
        room: MatrixRoom | None = self.__client.rooms.get(room_id)
        if device_trust and (room is None or not await device_trust.sender_is_cross_signed(room, event)):
            return None
        content: dict[str, Any] = dict(await get_latest_content(self.__client, room_id, event))
        body: Any = content.get("body")
        if not isinstance(body, str):
            return None
        # an edit's new content doesn't repeat the relation to the message replied to
        relation: Any = event.source.get("content", {}).get("m.relates_to")
        if relation:
            content["m.relates_to"] = relation
        if isinstance(relation, dict) and relation.get("m.in_reply_to"):
            body = strip_reply_fallback(body)
        formatted: Any = content.get("formatted_body")
        return Message(
            id=event.event_id,
            room_id=room_id,
            sender=event.sender,
            timestamp=event.server_timestamp,
            source=dict(event.source) | {"content": content},
            body=body,
            formatted_body=formatted if isinstance(formatted, str) else None,
        )

    async def members(self, room_id: str) -> dict[str, str]:
        response = await self.__client.joined_members(room_id)
        if not isinstance(response, JoinedMembersResponse):
            raise request_error(f"Could not get the members of {room_id}", response)
        return {member.user_id: member.display_name or member.user_id for member in response.members}

    async def profile(self, user_id: str) -> Profile:
        response = await self.__client.get_profile(user_id)
        if not isinstance(response, ProfileGetResponse):
            error = request_error(f"Could not get the profile of {user_id}", response)
            transport = getattr(response, "transport_response", None)
            error.status = getattr(transport, "status", None)
            raise error
        return Profile(user_id, response.displayname, response.avatar_url)

    def similarity(self, first: str, second: str) -> int | None:
        return fuzzy.ratio(first, second)

    def room_name(self, room_id: str) -> str:
        room: MatrixRoom | None = self.__client.rooms.get(room_id)
        return room.display_name if room else room_id

    async def display_name(self, room_id: str | None, user_id: str) -> str:
        room: MatrixRoom | None = self.__client.rooms.get(room_id) if room_id else None
        if room and user_id in room.users:
            return room.user_name(user_id) or user_id
        response = await self.__client.get_profile(user_id)
        if isinstance(response, ProfileGetResponse) and response.displayname:
            return response.displayname
        return user_id

    async def power_level(self, room_id: str, user_id: str) -> int:
        room: MatrixRoom | None = self.__client.rooms.get(room_id)
        return await get_user_level(self.__client, room, user_id) if room else 0


def strip_reply_fallback(body: str) -> str:
    """The body of a reply without the quote of the message it replies to, which older clients put in front of it"""

    lines: list[str] = body.split("\n")
    if not lines[0].startswith("> <"):
        return body
    quoted: int = next((i for i, line in enumerate(lines) if not line.startswith(">")), len(lines))
    return "\n".join(lines[quoted:]).lstrip("\n")


def message(room_id: str, event: RoomMessageText) -> Message:
    return Message(
        id=event.event_id,
        room_id=room_id,
        sender=event.sender,
        timestamp=event.server_timestamp,
        source=event.source,
        body=event.body,
        formatted_body=event.formatted_body,
    )


def reaction(room_id: str, event: ReactionEvent) -> Reaction:
    return Reaction(
        id=event.event_id,
        room_id=room_id,
        sender=event.sender,
        timestamp=event.server_timestamp,
        source=event.source,
        key=event.key,
        relates_to=event.reacts_to,
    )


def edit(room_id: str, event: RoomMessageText) -> Edit:
    return Edit(
        id=event.event_id,
        room_id=room_id,
        sender=event.sender,
        timestamp=event.server_timestamp,
        source=event.source,
        replaces=get_replaced_event_id(event) or "",
        new_content=get_new_content(event),
    )
