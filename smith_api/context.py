"""The contexts handed to the handlers of plugins"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Any

from smith_api import arguments
from smith_api.data import Data, normalised
from smith_api.errors import PrivilegeError
from smith_api.host import DynamicCommand, Host, ScheduledCall, SendOptions, Watch
from smith_api.types import Edit, Event, Member, Message, NoticeSet, PluginSummary, Profile, Reaction, Room, SentMessage, User

# the events watches may wait for
WATCHABLE: tuple[type[Event], ...] = (Message, Reaction, Edit)


def event_id_of(event: str | Event | SentMessage | None) -> str | None:
    if event is None or isinstance(event, str):
        return event
    return event.id


class Users:
    """Finding users (`ctx.users`)"""

    def __init__(self, host: Host):
        self.__host: Host = host

    async def find(self, room_id: str, name: str, *, strictness: str = "loose", fuzziness: int = 75) -> Member | None:
        """
        Find a member of a room by their display name, e.g. one a user mentioned by name

        :param name: the display name
        :param strictness: `strict` (exactly the name), `loose` (ignoring case) or `fuzzy` (the closest similar name, loose if
                           rapidfuzz isn't installed)
        :param fuzziness: how similar a name has to be for fuzzy matching, in percent
        :return: the member, None if none matches
        """

        members: list[tuple[str, str]] = list((await self.__host.members(room_id)).items())
        if strictness == "fuzzy" and self.__host.similarity("", "") is not None:
            scored = [(self.__host.similarity(name.lower(), display.lower()) or 0, user_id, display) for user_id, display in members if display]
            best = max(scored, default=None)
            return Member(best[1], best[2], room_id) if best and best[0] >= fuzziness else None
        for user_id, display in members:
            if display == name if strictness == "strict" else display.lower() == name.lower():
                return Member(user_id, display, room_id)
        return None

    async def profile(self, user_id: str) -> Profile:
        """
        A user's global profile

        :raises MatrixRequestError: if it couldn't be requested, e.g. with status 404 if the user doesn't exist
        """

        return await self.__host.profile(user_id)


class Federation:
    """The servers of the users the bot shares rooms with (`ctx.federation`), as of the last sync"""

    def __init__(self, host: Host):
        self.__host: Host = host

    def __rooms(self, room_ids: list[str] | None) -> list[str]:
        known: list[str] = self.__host.rooms()
        return [room_id for room_id in room_ids if room_id in known] if room_ids else known

    def servers(self, room_ids: list[str] | None = None) -> list[str]:
        """
        The servers of the members of rooms, sorted

        :param room_ids: the rooms, all rooms of the bot if None or empty
        """

        return sorted({user_id.split(":", 1)[1] for room_id in self.__rooms(room_ids) for user_id in self.__host.room_user_ids(room_id)})

    def users_on(self, servers: list[str], room_ids: list[str] | None = None) -> dict[str, list[str]]:
        """
        The members of rooms on the given servers

        :param room_ids: the rooms, all rooms of the bot if None or empty
        :return: user ids by server, servers without members left out
        """

        # a single name works as well
        wanted: set[str] = {servers} if isinstance(servers, str) else set(servers)
        # dictionaries as ordered sets: rooms can have tens of thousands of members
        users: dict[str, dict[str, None]] = {}
        for room_id in self.__rooms(room_ids):
            for user_id in self.__host.room_user_ids(room_id):
                server: str = user_id.split(":", 1)[1]
                if server in wanted:
                    users.setdefault(server, {})[user_id] = None
        return {server: list(user_ids) for server, user_ids in users.items()}

    def rooms_on(self, server: str) -> list[str]:
        """The rooms the bot shares with users of a server"""
        return [room_id for room_id in self.__host.rooms() if any(user_id.split(":", 1)[1] == server for user_id in self.__host.room_user_ids(room_id))]


class Schedule:
    """
    The plugin's scheduled calls (`ctx.schedule`): handlers run at a time or at an interval, kept across restarts. The
    handlers are declared with @plugin.handler and get a TimerContext, with the context given here as ctx.context. A call
    due while the bot was down runs once after the start

        ctx.schedule.at(datetime(2015, 10, 21, 16, 29), arrival, key="hill valley", context={"by": ctx.sender.id})
    """

    def __init__(self, host: Host):
        self.__host: Host = host

    def at(self, when: datetime, handler: Callable, *, key: str = "", context: Any = None) -> None:
        """
        Run a handler once, at a time. Scheduling the same handler and key again replaces the call

        :param when: the time, in the bot's time zone if it has none
        :param handler: a handler declared with @plugin.handler
        :param key: tells calls of the same handler apart, e.g. the name of a date
        :param context: JSON values handed to the handler as ctx.context
        :raises TypeError: if the context can't be stored as JSON
        """

        if when.tzinfo is None:
            when = when.replace(tzinfo=self.__host.timezone)
        self.__host.schedule(ScheduledCall(handler=handler, key=key, next_run=when.astimezone(UTC), context=normalised("context", context)))

    def after(self, delay: timedelta, handler: Callable, *, key: str = "", context: Any = None) -> None:
        """Run a handler once, after some time, see at()"""
        self.at(datetime.now(UTC) + delay, handler, key=key, context=context)

    def every(self, interval: timedelta, handler: Callable, *, key: str = "", context: Any = None, first: datetime | None = None) -> None:
        """
        Run a handler at an interval, until the call is cancelled. Scheduling the same handler and key again replaces the
        call

        :param interval: the time between two runs
        :param first: when it runs the first time, right away if not given
        :raises ValueError: if the interval isn't positive
        """

        if interval <= timedelta(0):
            raise ValueError("The interval has to be positive")
        if first is not None and first.tzinfo is None:
            first = first.replace(tzinfo=self.__host.timezone)
        next_run: datetime = (first or datetime.now(UTC)).astimezone(UTC)
        self.__host.schedule(ScheduledCall(handler=handler, key=key, next_run=next_run, interval=interval, context=normalised("context", context)))

    def cancel(self, handler: Callable | None = None, *, key: str | None = None) -> int:
        """
        Cancel the calls matching all of the given values, all calls if none is given

        :return: how many have been cancelled
        """

        return self.__host.cancel(handler, key)

    def scheduled(self, handler: Callable | None = None, *, key: str | None = None) -> list[ScheduledCall]:
        """The calls matching all of the given values, all if none is given"""
        return self.__host.scheduled(handler, key)


class Commands:
    """
    The plugin's dynamic commands (`ctx.commands`): commands added while the bot runs, e.g. by users, kept across restarts.
    Their handlers are declared with @plugin.handler and take arguments like those of declared commands
    """

    def __init__(self, host: Host):
        self.__host: Host = host

    def add(
        self,
        name: str,
        handler: Callable,
        *,
        help: str = "",
        power_level: int = 0,
        rooms: list[str] | None = None,
        context: Any = None,
    ) -> None:
        """
        Add a command, replacing a dynamic command of the same name

        :param name: the command's name, without the prefix
        :param handler: a handler declared with @plugin.handler
        :param help: one line about what it does, the first paragraph of the handler's docstring if not given
        :param power_level: the power level users need in the room to use it
        :param rooms: the rooms it's offered in, all if not given
        :param context: JSON values handed to the handler as ctx.context
        :raises ValueError: if the name isn't one, or the plugin declares a command of that name
        :raises TypeError: if the context can't be stored as JSON
        """

        self.__host.add_command(
            DynamicCommand(
                name=name.lower(),
                handler=handler,
                help=help,
                power_level=power_level,
                room_ids=list(rooms or []),
                context=normalised(f"context of command {name}", context),
            )
        )

    def remove(self, name: str) -> bool:
        """
        Remove a dynamic command

        :return: whether there was one
        """

        return self.__host.remove_command(name.lower())

    def names(self) -> list[str]:
        """The names of the plugin's dynamic commands"""
        return [command.name for command in self.__host.commands()]

    def __contains__(self, name: str) -> bool:
        return name.lower() in self.names()


class Bot:
    """What plugins may know about the bot"""

    def __init__(self, host: Host):
        self.__host: Host = host

    @property
    def user_id(self) -> str:
        return self.__host.user_id

    @property
    def command_prefix(self) -> str:
        return self.__host.command_prefix

    @property
    def timezone(self) -> tzinfo:
        """The bot's time zone, of timers running at a time of day"""
        return self.__host.timezone

    @property
    def server_name(self) -> str:
        """The bot's homeserver"""
        return self.__host.server_name

    @property
    def version(self) -> str:
        """The bot's version"""
        return self.__host.version

    @property
    def build(self) -> str:
        """
        The commits since the release of the bot's version, if it runs code from after it: their number and the latest
        commit, e.g. `+5 (cf8b1f2)`, `(cf8b1f2, modified)` with uncommitted changes, "" for a release or if it's unknown
        """
        return self.__host.build

    @property
    def backend(self) -> str:
        """The bot's Matrix client: `rust` (matrix-rust-sdk), since 1.0.0 removed `nio` (matrix-nio)"""
        return self.__host.backend

    @property
    def rate_limited(self) -> bool:
        """
        Whether the homeserver has rate-limited the bot's messages within the last minute, e.g. to leave out optional
        edits: all further messages of the bot are delayed then
        """

        return self.__host.rate_limited

    def rooms(self) -> list[Room]:
        """The rooms the bot is in"""
        return [Room(self.__host, room_id) for room_id in self.__host.rooms()]

    def is_in_room(self, room_id: str) -> bool:
        return room_id in self.__host.rooms()

    def plugins(self) -> list[PluginSummary]:
        """The loaded plugins, with their commands, e.g. for help"""
        return self.__host.plugins()

    def resolve_room(self, room_id: str) -> str:
        """The room replacing a room after room upgrades, the room itself if it hasn't been replaced"""
        return self.__host.resolve_room(room_id)

    async def find_room(self, address: str) -> Room | None:
        """
        A room given by its id, address (`#name:server`) or matrix.to link, as users give rooms in commands, None if it
        isn't one or its address can't be resolved. The bot needn't be in the room
        """

        room_id: str | None = await arguments.find_room(self.__host, address)
        return Room(self.__host, room_id) if room_id else None


class Context:
    """
    What every handler gets

    :param config: the plugin's configuration, an instance of the class it declares, None if it declares none
    :param data: the plugin's data, kept across restarts
    :param commands: the plugin's dynamic commands
    :param schedule: the plugin's scheduled calls
    :param users: finding users
    :param federation: the servers of the users the bot shares rooms with
    :param bot: the bot's user id, command prefix, rooms and plugins
    :param log: the plugin's logger
    """

    def __init__(self, host: Host):
        self._host: Host = host
        self.config: Any = host.config
        self.data: Data = host.data
        self.commands: Commands = Commands(host)
        self.schedule: Schedule = Schedule(host)
        self.users: Users = Users(host)
        self.federation: Federation = Federation(host)
        self.bot: Bot = Bot(host)
        self.log: logging.Logger = logging.getLogger(f"plugins.{host.plugin_name}")

    @property
    def files(self) -> Path:
        """
        The plugin's own folder for files it writes, e.g. caches or downloads, created when it's first used. Data to keep
        belongs in ctx.data, files shipped with the plugin are found with plugin.resource()
        """

        folder: Path = self._host.files
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _room_id(self) -> str | None:
        """The room of the command or event, None if there's none"""
        return None

    def watch(
        self,
        event_type: type[Event],
        *,
        handler: Callable,
        of: str | Event | SentMessage | None = None,
        rooms: list[str] | None = None,
        expires: timedelta | None = None,
        max_messages: int | None = None,
        context: Any = None,
    ) -> None:
        """
        Wait for events, kept across restarts: the handler gets them with an EventContext until the watch ends. Watching
        the same events with the same handler again replaces the watch, e.g. to change its context

            ctx.watch(Edit, of=ctx.event, handler=links_edited, expires=timedelta(hours=1), context={"reply": sent.id})

        :param event_type: Message (messages without commands), Reaction or Edit (edits by the sender of the edited message)
        :param handler: a handler declared with @plugin.handler
        :param of: the event (or its id) the events relate to: the message reactions are to or edits are of, the message
                   messages relate to (e.g. in its thread). All events of the type if not given, edits only of a room's
                   latest message then
        :param rooms: the rooms of the events, by default the room of `of`, or else the room of the command or event, all
                      rooms if empty
        :param expires: how long it lasts, without end if not given
        :param max_messages: the number of new messages in its rooms after which it ends, without end if not given
        :param context: JSON values handed to the handler as ctx.context
        :raises ValueError: if the event type can't be watched
        :raises TypeError: if the context can't be stored as JSON
        """

        if event_type not in WATCHABLE:
            raise ValueError(f"Events of type {getattr(event_type, '__name__', event_type)} can't be watched")
        if rooms is None:
            room_id: str | None = getattr(of, "room_id", None) or self._room_id()
            rooms = [room_id] if room_id else []
        self._host.watch(
            Watch(
                event_type=event_type,
                handler=handler,
                of=event_id_of(of),
                room_ids=list(rooms),
                expires=time.time() + expires.total_seconds() if expires is not None else None,
                max_messages=max_messages,
                context=normalised(f"context of the watch by {getattr(handler, '__name__', handler)}", context),
            )
        )

    def unwatch(self, event_type: type[Event] | None = None, *, handler: Callable | None = None, of: str | Event | SentMessage | None = None) -> int:
        """
        End watches matching all of the given values, e.g. all watches of reactions to a message

        :return: how many have ended
        """

        return self._host.unwatch(event_type, handler, event_id_of(of))

    def watching(self, event_type: type[Event] | None = None, *, handler: Callable | None = None, of: str | Event | SentMessage | None = None) -> bool:
        """:return: whether there are watches matching all of the given values"""
        return bool(self._host.watches(event_type, handler, event_id_of(of)))

    async def send(
        self,
        room_id: str,
        text: str,
        *,
        notice: bool = True,
        markdown: bool = True,
        expanded: str = "",
        link_previews: bool = True,
        mention_room: bool = False,
        mentions: bool = True,
        delay: int = 0,
        msgtype: str = "",
        ref: Any = None,
    ) -> SentMessage:
        """
        Send a message or notice to a room

        :param room_id: the room
        :param text: Markdown, unless markdown is False
        :param notice: send a notice (default), which clients don't notify about, or a message
        :param markdown: convert the text from Markdown to HTML
        :param expanded: Markdown only shown after expanding the message, e.g. details below a summary
        :param link_previews: whether clients may show previews of links in the message
        :param mention_room: whether the message mentions the whole room (`@room`), notifying all its members
        :param mentions: whether the users linked in the message are mentioned, notifying them
        :param delay: milliseconds to show the bot as typing before a message (not a notice) is sent, at most 1000
        :param msgtype: another msgtype of a message (not a notice) than `m.text`, e.g. a chat effect like `nic.custom.confetti`,
                        which Element shows to everyone who has the room open, if the text is its emoji
        :param ref: JSON values the plugin reads back from the message with Room.ref_of() or Room.read_message(), e.g. the
                    item it shows, for commands replying to it or reactions to it. Kept in the message itself (readable by
                    the room's members), only for this plugin, and only taken from messages of the bot
        :return: the sent message, e.g. to edit it later
        :raises MatrixRequestError: if it couldn't be sent
        """

        options = SendOptions(
            notice=notice,
            markdown=markdown,
            expanded=expanded,
            link_previews=link_previews,
            mention_room=mention_room,
            mentions=mentions,
            delay=delay,
            msgtype=msgtype,
            ref=normalised("ref of a message", ref),
        )
        event_id: str = await self._host.send(room_id, text, options)
        return SentMessage(self._host, room_id, event_id, notice=notice)

    def __require_privilege(self, what: str) -> None:
        if not self._host.privileged:
            raise PrivilegeError(f"Plugin {self._host.plugin_name} isn't privileged, it can't {what}: declare it with Plugin(..., privileged=True)")

    async def leave_room(self, room_id: str, *, forget: bool = False) -> None:
        """
        Make the bot leave a room, for privileged plugins (`Plugin(..., privileged=True)`)

        :param forget: also forget the room, the bot's copy of its history
        :raises PrivilegeError: if the plugin isn't privileged
        :raises MatrixRequestError: if the room couldn't be left
        """

        self.__require_privilege("leave rooms")
        await self._host.leave_room(room_id, forget)

    async def request_room_upgrade(self, old_room_id: str, new_room_id: str) -> None:
        """
        Move everything from one room to another as after a room upgrade, without verifying that it is the old room's
        replacement: the bot joins the new room, plugins' registrations and data move along. For privileged plugins.

        :raises PrivilegeError: if the plugin isn't privileged
        """

        self.__require_privilege("request room upgrades")
        await self._host.request_room_upgrade(old_room_id, new_room_id)

    async def send_image(self, room_id: str, image: Any, *, caption: str = "", markdown: bool = True, link_previews: bool = True) -> SentMessage:
        """
        Send an image to a room, uploaded encrypted in encrypted rooms

        :param image: a `PIL.Image.Image`, e.g. from `fetch_image()`; a fetched JPEG keeps its format, others are sent as PNG
        :param caption: shown with the image, Markdown unless markdown is False
        :return: the sent image, e.g. to redact it later
        :raises MatrixRequestError: if it couldn't be uploaded or sent
        """

        options = SendOptions(notice=False, markdown=markdown, link_previews=link_previews)
        return SentMessage(self._host, room_id, await self._host.send_image(room_id, image, caption, options))

    async def fetch_image(self, url: str) -> Any:
        """An image (`PIL.Image.Image`) from a URL, None if it couldn't be fetched or isn't a JPEG, PNG, GIF or WebP image"""
        return await self._host.fetch_image(url)

    def notices(self, render: Callable, *, room_id: str | None = None, posted: dict[str, str] | None = None, link_previews: bool = True) -> NoticeSet:
        """
        Notices kept in step with a set of keys, e.g. one per link in a message: `await notices.update(keys)` posts, edits or
        redacts them. Keep `notices.posted` as the context of a watch of the message's edits, and pass it again as `posted`
        when handling an edit.

        :param render: `async (key) -> str | None`, the notice (Markdown) for a key, None for none, e.g. if a lookup failed
        :param room_id: the room, the one of the command or event if None
        :param posted: the notices posted before, event ids by key
        """

        room_id = room_id or self._room_id()
        if room_id is None:
            raise ValueError("notices() needs a room_id outside of rooms")
        return NoticeSet(self._host, room_id, render, posted, link_previews)


class RoomContext(Context):
    """
    What handlers of commands and events get

    :param room: the room of the command or event
    :param sender: who sent it
    """

    def __init__(self, host: Host, room_id: str, sender: str):
        super().__init__(host)
        self.room: Room = Room(host, room_id)
        self.sender: User = User(host, sender, room_id)

    def _room_id(self) -> str | None:
        return self.room.id

    async def reply(
        self,
        text: str,
        *,
        notice: bool = True,
        markdown: bool = True,
        expanded: str = "",
        link_previews: bool = True,
        mention_room: bool = False,
        mentions: bool = True,
        delay: int = 0,
        msgtype: str = "",
        ref: Any = None,
    ) -> SentMessage:
        """Send a message or notice to the room of the command or event, see send()"""

        return await self.send(
            self.room.id,
            text,
            notice=notice,
            markdown=markdown,
            expanded=expanded,
            link_previews=link_previews,
            mention_room=mention_room,
            mentions=mentions,
            delay=delay,
            msgtype=msgtype,
            ref=ref,
        )


class CommandContext(RoomContext):
    """
    What handlers of commands get

    :param event: the message containing the command
    :param command: the name of the command, as declared
    :param args: the arguments as given, split at whitespace, also passed to the handler converted to its parameters
    :param context: the context of a dynamic command, None for declared ones
    """

    def __init__(self, host: Host, event: Message, command: str, args: list[str], context: Any = None):
        super().__init__(host, event.room_id, event.sender)
        self.event: Message = event
        self.command: str = command
        self.args: list[str] = args
        self.context: Any = context


class EventContext[E: Event](RoomContext):
    """
    What handlers of events get

    :param event: the event
    :param context: the context of the watch the event is handed over by, None for declared handlers
    """

    def __init__(self, host: Host, event: E, watch: Watch | None = None):
        super().__init__(host, event.room_id, event.sender)
        self.event: E = event
        self.__watch: Watch | None = watch
        self.context: Any = watch.context if watch else None

    def set_context(self, context: Any) -> None:
        """
        Replace the context of the watch the event is handed over by, for the following events

        :raises ValueError: if the event isn't handed over by a watch
        :raises TypeError: if the context can't be stored as JSON
        """

        if self.__watch is None:
            raise ValueError("Only events handed over by watches have a context")
        self.context = normalised("context", context)
        self._host.set_watch_context(self.__watch, self.context)


class ButtonContext(RoomContext):
    """
    What handlers of buttons get, see SentMessage.add_buttons()

    :param message: the message offering the button
    :param key: the button's key, e.g. 🗑️
    :param event: the reaction clicking it
    :param context: the context given with the button
    """

    def __init__(self, host: Host, message: SentMessage, key: str, event: Reaction, context: Any = None):
        super().__init__(host, event.room_id, event.sender)
        self.message: SentMessage = message
        self.key: str = key
        self.event: Reaction = event
        self.context: Any = context


class UpgradeContext(Context):
    """What handlers of room upgrades get, see Plugin.on_room_upgrade()"""


class TimerContext(Context):
    """
    What handlers of timers and scheduled calls get

    :param context: the context of a scheduled call, None for declared timers
    """

    def __init__(self, host: Host, context: Any = None):
        super().__init__(host)
        self.context: Any = context
