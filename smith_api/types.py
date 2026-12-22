"""Rooms, users, events and messages, as handed to plugins"""

import html
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote

from smith_api.data import normalised
from smith_api.host import Host, SendOptions

# Marks the links to users plugins make on purpose: only these mention the user, not links in text from users or websites,
# which can't know it. Removed before a message is sent (split_mentions())
_MENTION: str = f' data-mention="{secrets.token_hex(16)}"'
_MENTIONED: re.Pattern = re.compile(f'<a{_MENTION} href="https://matrix\\.to/#/([^"]+)">')

# characters with a meaning in HTML or Markdown
_MARKUP: re.Pattern = re.compile(r"[&<>\"'\\`*_\[\]#+\-=~|!{}]|(?<=\d)[.)]")

# as escape() writes them
_ESCAPED: re.Pattern = re.compile(r"&#(\d{2,3});")


def user_link(user_id: str, text: str) -> str:
    """A link to a user, which clients show as a pill and which mentions them"""
    return f'<a{_MENTION} href="https://matrix.to/#/{quote(user_id, safe="@:")}">{escape(text)}</a>'


def split_mentions(text: str) -> tuple[str, list[str]]:
    """
    :param text: the HTML or Markdown of a message
    :return: the text to send, and the users it mentions: those linked with user_link(), e.g. by User.link()
    """

    return text.replace(_MENTION, ""), sorted({unquote(user_id) for user_id in _MENTIONED.findall(text)})


def escape(text: str) -> str:
    """
    Text from users or websites for a message, in Markdown as well as in HTML: shown as it is, so that it can't add links,
    formatting or images. Not for text in backticks, use code() there
    """

    return _MARKUP.sub(lambda match: f"&#{ord(match.group())};", text)


def shorten_escapes(text: str) -> str:
    """HTML without the escapes only Markdown needs, which would make long texts too large to send"""

    return _ESCAPED.sub(lambda match: html.escape(chr(int(match[1]))), text)


def code(text: str) -> str:
    """Text from users or websites as code in a message in Markdown, which can't end the code"""

    return f"`{' '.join(text.replace('`', "'").split())}`"


@dataclass(frozen=True)
class Member:
    """
    A member of a room

    :param id: the user id
    :param display_name: the display name in the room, the user id if there's none
    :param room_id: the room
    """

    id: str
    display_name: str
    room_id: str

    def link(self) -> str:
        """A link to the member with their display name, which mentions them"""
        return user_link(self.id, self.display_name)


@dataclass(frozen=True)
class Profile:
    """
    A user's global profile

    :param display_name: None if there's none
    :param avatar_url: the `mxc://` address of the avatar, None if there's none
    """

    user_id: str
    display_name: str | None = None
    avatar_url: str | None = None


@dataclass(frozen=True)
class CommandSummary:
    """
    A command, as help shows it

    :param usage: the usage line, without the prefix, e.g. `rss_add <url> [<label>]`, the name for commands of the old interface
    :param rooms: the rooms the command is offered in, all if empty
    :param power_level: the power level it needs, None if it's missing in the plugin's configuration
    """

    name: str
    help: str
    usage: str
    power_level: int | None
    rooms: list[str] = field(default_factory=list)

    def is_offered_in(self, room_id: str) -> bool:
        return not self.rooms or room_id in self.rooms


@dataclass(frozen=True)
class PluginSummary:
    """A loaded plugin, as help shows it"""

    name: str
    category: str
    description: str
    commands: list[CommandSummary]
    doc_url: str | None = None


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

    async def link(self) -> str:
        """A link to the user with their display name, which mentions them"""
        return user_link(self.id, await self.display_name())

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

    async def edit(self, text: str, *, expanded: str = "", link_previews: bool = True, mention_room: bool = False, mentions: bool = True, ref: Any = None):
        """
        Replace the message's text (Markdown), if it differs. Only messages of the bot can be edited
        :param ref: replaces what the plugin attached to the message (see Context.send()), kept if None
        """
        options = SendOptions(
            notice=self.notice,
            expanded=expanded,
            link_previews=link_previews,
            mention_room=mention_room,
            mentions=mentions,
            ref=normalised("ref of a message", ref),
        )
        await self.__host.edit(self.room_id, self.id, text, options)

    async def redact(self, reason: str = "") -> None:
        """:raises MatrixRequestError: if the bot may not redact it"""
        await self.__host.redact(self.room_id, self.id, reason)

    async def react(self, key: str) -> str:
        """:return: the event id of the reaction"""
        return await self.__host.react(self.room_id, self.id, key)

    async def add_buttons(self, buttons: dict[str, Callable], *, remove_clicks: bool = True, context: Any = None) -> None:
        """
        Offer buttons on the message, kept across restarts: the bot reacts to it with each button's key, and a user
        reacting with the same key calls the button's handler with a ButtonContext. Adding a key the message offers
        already replaces its handler

            await sent.add_buttons({"🗑️": remove})

        :param buttons: the keys, e.g. emoji, and their handlers, declared with @plugin.handler
        :param remove_clicks: redact the users' reactions afterwards, so that the button can be clicked again. Needs a
                              power level allowing to redact other users' events
        :param context: JSON values handed to the handlers as ctx.context
        :raises MatrixRequestError: if a reaction couldn't be sent, the button is offered anyway
        """
        await self.__host.add_buttons(self.room_id, self.id, buttons, remove_clicks, normalised("context of buttons", context))

    async def remove_buttons(self, keys: list[str] | None = None) -> None:
        """Remove buttons from the message, all if keys aren't given"""
        await self.__host.remove_buttons(self.id, keys)

    def buttons(self) -> list[str]:
        """The keys of the buttons the message offers"""
        return self.__host.buttons(self.id)

    def __repr__(self) -> str:
        return f"SentMessage({self.room_id!r}, {self.id!r})"


class NoticeSet:
    """
    Notices kept in step with a set of keys, e.g. one per link in a message, updated when the message is edited: notices
    of keys that are still there stay as they are, notices of keys that are gone are edited to show new keys, and
    redacted if there are fewer keys than before. Created by `ctx.notices()`.

    :param posted: the notices posted, event ids by key, JSON, e.g. to keep as a watch's context
    """

    def __init__(self, host: Host, room_id: str, render: Callable, posted: dict[str, str] | None = None, link_previews: bool = True):
        self.__host: Host = host
        self.room_id: str = room_id
        self.__render: Callable = render
        self.__link_previews: bool = link_previews
        self.posted: dict[str, str] = dict(posted or {})

    async def update(self, keys: list[str]) -> dict[str, str]:
        """
        Bring the notices in step with the keys

        :param keys: the current keys, in order, duplicates are ignored
        :return: the notices posted now, event ids by key
        """

        from smith_api.host import SendOptions

        options = SendOptions(notice=True, link_previews=self.__link_previews)
        current: dict[str, str] = {}
        reusable: list[str] = [event_id for key, event_id in self.posted.items() if key not in keys]
        for key in dict.fromkeys(keys):
            if key in self.posted:
                current[key] = self.posted[key]
                continue
            text: str | None = await self.__render(key)
            if text is None:
                continue
            if reusable:
                event_id: str = reusable.pop(0)
                await self.__host.edit(self.room_id, event_id, text, options)
            else:
                event_id = await self.__host.send(self.room_id, text, options)
            current[key] = event_id
        for event_id in reusable:
            await self.__host.redact(self.room_id, event_id)
        self.posted = current
        return dict(current)


class Room:
    """A room the bot is in"""

    def __init__(self, host: Host, room_id: str):
        self.__host: Host = host
        self.id: str = room_id

    @property
    def name(self) -> str:
        """The room's name as clients show it"""
        return self.__host.room_name(self.id)

    @property
    def version(self) -> str | None:
        """The room version, None if the bot doesn't know the room"""
        return self.__host.room_details(self.id).get("version")

    @property
    def encrypted(self) -> bool:
        return bool(self.__host.room_details(self.id).get("encrypted"))

    @property
    def member_count(self) -> int:
        """The number of members, joined and invited"""
        return int(self.__host.room_details(self.id).get("member_count") or 0)

    @property
    def has_name(self) -> bool:
        """Whether the room has a name or an address: clients name rooms without either after their members"""
        return bool(self.__host.room_details(self.id).get("named"))

    @property
    def invited(self) -> list[Member]:
        """The invited members, as of the last sync"""
        return [Member(user_id, name, self.id) for user_id, name in (self.__host.room_details(self.id).get("invited") or {}).items()]

    @property
    def is_direct(self) -> bool:
        """Whether the bot and one other user are its only members"""
        return self.member_count == 2

    async def members(self) -> list[Member]:
        """The joined members"""
        return [Member(user_id, name, self.id) for user_id, name in (await self.__host.members(self.id)).items()]

    async def member(self, user_id: str) -> Member | None:
        """A joined member, None if the user isn't one"""
        name: str | None = (await self.__host.members(self.id)).get(user_id)
        return Member(user_id, name, self.id) if name is not None else None

    async def power_level(self, user_id: str) -> int:
        """The power level of a user in the room, taking the creators of version 12 rooms into account"""
        return await self.__host.power_level(self.id, user_id)

    async def read_message(self, event_id: str) -> "Message | None":
        """
        A message in the room, e.g. the one a command replies to (Message.reply_to): its current text, taking edits into
        account, without the quote of the message it replies to itself (a reply fallback), and what the plugin attached to
        it if the bot sent it (Message.ref). Notices are read too. None if it isn't a text message, can't be fetched or
        decrypted, or, as with the messages the bot passes to plugins, was sent from a device the bot doesn't trust
        """
        return await self.__host.read_message(self.id, event_id)

    async def ref_of(self, event_id: str | None) -> Any:
        """
        What the plugin attached to a message of the bot it sent (`send(ref=)`), e.g. the item a message a command replies
        to (Message.reply_to) or a reaction reacts to (Reaction.relates_to) shows. None if it has nothing attached, isn't
        the bot's or can't be read (see read_message()), or event_id is None
        """
        if event_id is None:
            return None
        message: Message | None = await self.read_message(event_id)
        return message.ref if message else None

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
    :param ref: what the plugin attached to a message of the bot it sent (`send(ref=)`), read with Room.read_message():
                None for messages of others, of other plugins or without one
    """

    body: str
    formatted_body: str | None = None
    ref: Any = None

    @property
    def reply_to(self) -> str | None:
        """The event id of the message it replies to, None if it isn't a reply"""
        reply: Any = (self.content.get("m.relates_to") or {}).get("m.in_reply_to")
        return str(reply["event_id"]) if isinstance(reply, dict) and reply.get("event_id") else None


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
