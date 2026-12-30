"""
What the bot offers plugins, implemented by the core. Plugins don't use it directly, but through their contexts and the
types handed to them: it's the boundary that keeps plugins independent of the Matrix client the bot uses.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any

from smith_api.data import Data

if TYPE_CHECKING:
    from smith_api.types import Message, PluginSummary, Profile


@dataclass(frozen=True, kw_only=True)
class SendOptions:
    """
    How a message is sent

    :param notice: send it as a notice (`m.notice`), which clients don't notify about, instead of a message (`m.text`)
    :param markdown: convert the text from Markdown to HTML
    :param expanded: Markdown only shown after expanding the message, e.g. details below a summary
    :param link_previews: whether clients may show previews of links in the message
    :param mention_room: whether the message mentions the whole room (`@room`), notifying all its members
    :param mentions: whether the users linked in the message are mentioned, notifying them
    :param delay: milliseconds to show the bot as typing before a message (not a notice) is sent, at most 1000
    :param msgtype: another msgtype of a message (not a notice) than `m.text`, e.g. a chat effect like `nic.custom.confetti`
    :param ref: JSON values the plugin reads back from the message (Message.ref), e.g. what it shows; for edits None keeps
                the message's
    """

    notice: bool = True
    markdown: bool = True
    expanded: str = ""
    link_previews: bool = True
    mention_room: bool = False
    mentions: bool = True
    delay: int = 0
    msgtype: str = ""
    ref: Any = None


@dataclass(frozen=True, kw_only=True)
class Watch:
    """
    Events a handler waits for, see Context.watch()

    :param event_type: Message, Reaction or Edit
    :param handler: a handler declared with @plugin.handler
    :param of: the event id of the event the events relate to, e.g. the message reactions are to, None for all
    :param room_ids: the rooms of the events, all if empty
    :param expires: when it ends, a timestamp, None if it doesn't
    :param max_messages: the number of new messages in its rooms after which it ends, None if it doesn't
    :param context: JSON values handed to the handler with each event
    """

    event_type: type
    handler: Callable
    of: str | None = None
    room_ids: list[str] = field(default_factory=list)
    expires: float | None = None
    max_messages: int | None = None
    context: Any = None


@dataclass(frozen=True, kw_only=True)
class DynamicCommand:
    """
    A command added while the bot runs, see Commands.add()

    :param name: the command's name, without the prefix
    :param handler: a handler declared with @plugin.handler, taking arguments like the handlers of declared commands
    :param help: one line about what it does
    :param power_level: the power level users need in the room
    :param room_ids: the rooms it's offered in, all if empty
    :param context: JSON values handed to the handler with each use
    """

    name: str
    handler: Callable
    help: str = ""
    power_level: int = 0
    room_ids: list[str] = field(default_factory=list)
    context: Any = None


# the last time a call can be due, a day before the end of the calendar, so that it exists in all time zones
LATEST: datetime = datetime(9999, 12, 30, tzinfo=UTC)


def later(when: datetime, interval: timedelta) -> datetime:
    """The time an interval after another, LATEST if the calendar ends before"""

    try:
        return min(when + interval, LATEST)
    except OverflowError:
        return LATEST


@dataclass(frozen=True, kw_only=True)
class ScheduledCall:
    """
    A call of a handler at a time, see Schedule

    :param handler: a handler declared with @plugin.handler, getting a TimerContext
    :param key: tells calls of the same handler apart: scheduling a handler with the same key again replaces the call
    :param next_run: when it's run (next), with a time zone
    :param interval: the time between runs of a repeated call, None if it's run once
    :param context: JSON values handed to the handler as ctx.context
    """

    handler: Callable
    key: str = ""
    next_run: datetime
    interval: timedelta | None = None
    context: Any = None


class Host(ABC):
    """
    The services of the bot, one instance per plugin

    :param plugin_name: the plugin's name
    :param config: the plugin's configuration, an instance of the class it declares, None if it declares none
    :param data: the plugin's data
    :param privileged: whether the plugin may change the bot's rooms
    """

    def __init__(self, plugin_name: str, config: Any, data: Data, privileged: bool = False):
        self.plugin_name: str = plugin_name
        self.config: Any = config
        self.data: Data = data
        # whether the plugin may change the bot's rooms, see Plugin(privileged=)
        self.privileged: bool = privileged

    @property
    @abstractmethod
    def user_id(self) -> str:
        """The bot's user id"""

    @property
    @abstractmethod
    def command_prefix(self) -> str:
        """The prefix of commands, e.g. `!`"""

    @property
    @abstractmethod
    def timezone(self) -> tzinfo:
        """The bot's time zone, of timers running at a time of day"""

    @property
    @abstractmethod
    def server_name(self) -> str:
        """The bot's homeserver, e.g. `aperturescience.com`"""

    @property
    @abstractmethod
    def version(self) -> str:
        """The bot's version"""

    @property
    @abstractmethod
    def build(self) -> str:
        """The commits since the release of the bot's version, e.g. `+5 (cf8b1f2)`, "" for a release or if unknown"""

    @property
    @abstractmethod
    def backend(self) -> str:
        """The bot's Matrix client, `rust` (matrix-rust-sdk), always since v0.3.0, before also `nio` (matrix-nio)"""

    @property
    @abstractmethod
    def rate_limited(self) -> bool:
        """Whether the homeserver has rate-limited the bot's messages within the last minute"""

    @abstractmethod
    async def leave_room(self, room_id: str, forget: bool) -> None:
        """
        Leave a room, and forget it (the bot's copy of its history) if asked to; only for privileged plugins

        :raises MatrixRequestError: if it couldn't be left
        """

    @abstractmethod
    async def request_room_upgrade(self, old_room_id: str, new_room_id: str) -> None:
        """Move the bot's rooms, plugins' registrations and data from one room to another; only for privileged plugins"""

    @abstractmethod
    def resolve_room(self, room_id: str) -> str:
        """The room replacing a room after room upgrades, the room itself if it hasn't been replaced"""

    @abstractmethod
    def rooms(self) -> list[str]:
        """The rooms the bot is in"""

    @abstractmethod
    def room_details(self, room_id: str) -> dict[str, Any]:
        """
        `version`, `encrypted`, `member_count`, `named` (whether it has a name or an address) and `invited` (the invited
        users' display names, the user id if there's none, by user id) of a room the bot is in, as of the last sync, empty
        if it isn't
        """

    @abstractmethod
    def room_user_ids(self, room_id: str) -> list[str]:
        """The members of a room the bot is in as of the last sync, joined and invited, without a request"""

    @abstractmethod
    async def send_image(self, room_id: str, image: Any, caption: str, options: SendOptions) -> str:
        """
        Upload an image (`PIL.Image.Image`) and send it, encrypted in encrypted rooms

        :return: the event id
        :raises MatrixRequestError: if it couldn't be uploaded or sent
        """

    @abstractmethod
    async def fetch_image(self, url: str) -> Any:
        """An image (`PIL.Image.Image`) from a URL, None if it couldn't be fetched or read"""

    @abstractmethod
    async def read_message(self, room_id: str, event_id: str) -> "Message | None":
        """A text message or notice in a room, see Room.read_message()"""

    @abstractmethod
    async def resolve_alias(self, alias: str) -> str | None:
        """The room id of a room address (`#name:server`), None if there's no such room"""

    @abstractmethod
    async def members(self, room_id: str) -> dict[str, str]:
        """
        The joined members of a room and their display names (their user ids if they have none)

        :raises MatrixRequestError: if they couldn't be requested
        """

    @abstractmethod
    async def profile(self, user_id: str) -> "Profile":
        """
        A user's global profile

        :raises MatrixRequestError: if it couldn't be requested, e.g. with status 404 for a user without one
        """

    @abstractmethod
    def similarity(self, first: str, second: str) -> int | None:
        """How similar two strings are, 0 to 100, None if fuzzy matching isn't available"""

    @abstractmethod
    def plugins(self) -> list["PluginSummary"]:
        """The loaded plugins"""

    @property
    @abstractmethod
    def files(self) -> Path:
        """The plugin's folder in the data folder, for files it writes, not necessarily created yet"""

    @abstractmethod
    async def send(self, room_id: str, text: str, options: SendOptions) -> str:
        """
        :return: the event id of the sent message
        :raises MatrixRequestError: if it couldn't be sent
        """

    @abstractmethod
    async def edit(self, room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        """Replace the content of a message of the bot, if it differs"""

    @abstractmethod
    async def redact(self, room_id: str, event_id: str, reason: str = "") -> None:
        """:raises MatrixRequestError: if the event couldn't be redacted"""

    @abstractmethod
    async def react(self, room_id: str, event_id: str, key: str) -> str:
        """
        :return: the event id of the reaction
        :raises MatrixRequestError: if it couldn't be sent
        """

    @abstractmethod
    def room_name(self, room_id: str) -> str:
        """The name of a room as clients show it, its id if the bot doesn't know the room"""

    @abstractmethod
    async def display_name(self, room_id: str | None, user_id: str) -> str:
        """The display name of a user, in a room if given, the user id if there's none"""

    @abstractmethod
    async def power_level(self, room_id: str, user_id: str) -> int:
        """The power level of a user in a room, taking the creators of version 12 rooms into account"""

    @abstractmethod
    def watch(self, watch: Watch) -> None:
        """Add a watch, replacing one for the same events and handler"""

    @abstractmethod
    def unwatch(self, event_type: type | None, handler: Callable | None, of: str | None) -> int:
        """
        Remove the watches matching all of the given values

        :return: how many have been removed
        """

    @abstractmethod
    def watches(self, event_type: type | None, handler: Callable | None, of: str | None) -> list[Watch]:
        """The watches matching all of the given values"""

    @abstractmethod
    def set_watch_context(self, watch: Watch, context: Any) -> None:
        """Replace the context of a watch, if it still exists"""

    @abstractmethod
    async def add_buttons(self, room_id: str, event_id: str, buttons: dict[str, Callable], remove_clicks: bool, context: Any) -> None:
        """
        Offer buttons on an event by reacting to it with their keys, replacing the handlers of keys it offers already

        :raises MatrixRequestError: if a reaction couldn't be sent, the button is offered anyway
        """

    @abstractmethod
    async def remove_buttons(self, event_id: str, keys: list[str] | None) -> None:
        """Remove buttons from an event, redacting the reactions offering them, all if keys is None"""

    @abstractmethod
    def buttons(self, event_id: str) -> list[str]:
        """The keys of the buttons offered on an event"""

    @abstractmethod
    def add_command(self, command: DynamicCommand) -> None:
        """
        Add a command, replacing a dynamic one of the same name

        :raises ValueError: if the plugin declares a command of that name
        """

    @abstractmethod
    def remove_command(self, name: str) -> bool:
        """
        Remove a dynamic command

        :return: whether there was one
        """

    @abstractmethod
    def commands(self) -> list[DynamicCommand]:
        """The dynamic commands of the plugin"""

    @abstractmethod
    def schedule(self, call: ScheduledCall) -> None:
        """Schedule a call, replacing one of the same handler and key"""

    @abstractmethod
    def cancel(self, handler: Callable | None, key: str | None) -> int:
        """
        Cancel the scheduled calls matching all of the given values

        :return: how many have been cancelled
        """

    @abstractmethod
    def scheduled(self, handler: Callable | None, key: str | None) -> list[ScheduledCall]:
        """The scheduled calls matching all of the given values"""
