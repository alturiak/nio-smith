"""Rooms, users, events and messages, as handed to plugins"""

from dataclasses import dataclass, field
from typing import Any

from smith_api.host import Host, SendOptions


class User:
    """A Matrix user, seen from a room if it's known"""

    def __init__(self, host: Host, user_id: str, room_id: str | None = None):
        self.__host: Host = host
        self.id: str = user_id
        self.room_id: str | None = room_id

    @property
    def server(self) -> str:
        """The user's homeserver, e.g. `aperturescience.com` for `@glados:aperturescience.com`"""
        return self.id.split(":", 1)[1]

    async def display_name(self) -> str:
        """The user's display name, in the room if known, the user id if there's none"""
        return await self.__host.display_name(self.room_id, self.id)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, User) and other.id == self.id

    def __hash__(self) -> int:
        return hash(self.id)

    def __repr__(self) -> str:
        return f"User({self.id!r})"


class SentMessage:
    """A message in a room, e.g. one the bot has sent, to edit, redact or react to"""

    def __init__(self, host: Host, room_id: str, event_id: str, notice: bool = False):
        self.__host: Host = host
        self.room_id: str = room_id
        self.id: str = event_id
        self.notice: bool = notice

    async def edit(self, text: str, *, expanded: str = "", link_previews: bool = True, mention_room: bool = False, mentions: bool = True):
        """Replace the message's text (Markdown), if it differs. Only messages of the bot can be edited"""
        options = SendOptions(notice=self.notice, expanded=expanded, link_previews=link_previews, mention_room=mention_room, mentions=mentions)
        await self.__host.edit(self.room_id, self.id, text, options)

    async def redact(self, reason: str = "") -> None:
        """:raises MatrixRequestError: if the bot may not redact it"""
        await self.__host.redact(self.room_id, self.id, reason)

    async def react(self, key: str) -> str:
        """:return: the event id of the reaction"""
        return await self.__host.react(self.room_id, self.id, key)

    def __repr__(self) -> str:
        return f"SentMessage({self.room_id!r}, {self.id!r})"


class Room:
    """A room the bot is in"""

    def __init__(self, host: Host, room_id: str):
        self.__host: Host = host
        self.id: str = room_id

    @property
    def name(self) -> str:
        """The room's name as clients show it"""
        return self.__host.room_name(self.id)

    async def power_level(self, user_id: str) -> int:
        """The power level of a user in the room, taking the creators of version 12 rooms into account"""
        return await self.__host.power_level(self.id, user_id)

    def message(self, event_id: str, notice: bool = False) -> SentMessage:
        """A message in the room, to edit, redact or react to. `notice` keeps an edited notice a notice"""
        return SentMessage(self.__host, self.id, event_id, notice=notice)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Room) and other.id == self.id

    def __hash__(self) -> int:
        return hash(self.id)

    def __repr__(self) -> str:
        return f"Room({self.id!r})"


@dataclass(frozen=True, kw_only=True)
class Event:
    """
    An event in a room

    :param id: the event id
    :param room_id: the room it was sent to
    :param sender: the user id of its sender
    :param timestamp: when it was sent, in milliseconds since the epoch, as the sender's homeserver says
    :param source: the whole event as JSON, decrypted
    """

    id: str
    room_id: str
    sender: str
    timestamp: int
    source: dict[str, Any] = field(repr=False)

    @property
    def content(self) -> dict[str, Any]:
        return self.source.get("content", {})


@dataclass(frozen=True, kw_only=True)
class Message(Event):
    """
    A text message (`m.text`, or another msgtype that isn't a notice)

    :param body: the plain text
    :param formatted_body: the HTML, if there is one
    """

    body: str
    formatted_body: str | None = None


@dataclass(frozen=True, kw_only=True)
class Reaction(Event):
    """
    A reaction (`m.reaction`)

    :param key: the reaction, e.g. an emoji
    :param relates_to: the event id of the event it reacts to
    """

    key: str
    relates_to: str


@dataclass(frozen=True, kw_only=True)
class Edit(Event):
    """
    An edit of a message by its sender

    :param replaces: the event id of the edited message
    :param new_content: the message's new content
    """

    replaces: str
    new_content: dict[str, Any] = field(repr=False)

    @property
    def body(self) -> str:
        """The new plain text"""
        return self.new_content.get("body") or ""

    @property
    def formatted_body(self) -> str | None:
        """The new HTML, if there is one"""
        return self.new_content.get("formatted_body")
