"""The plugin object and its declarations"""

import inspect
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import time, timedelta
from pathlib import Path
from typing import Any

from smith_api import arguments
from smith_api.errors import DeclarationError
from smith_api.types import Edit, Event, Message, Reaction

# the version of the interface, see Plugin(api=)
API_VERSION: int = 3

COMMAND_NAME = re.compile(r"^\w+$")

# a value given directly, or read from the plugin's configuration when it's loaded
type Configurable[T] = T | Callable[[Any], T]


@dataclass(frozen=True)
class CommandDeclaration:
    name: str
    handler: Callable
    parameters: list[arguments.Parameter]
    help: str
    power_level: Configurable[int]
    rooms: Configurable[list[str] | None]

    def usage(self) -> str:
        """The usage line, without the command prefix"""
        return arguments.usage(self.name, self.parameters)


@dataclass(frozen=True)
class EventDeclaration:
    event_type: type[Event]
    handler: Callable
    rooms: Configurable[list[str] | None]


@dataclass(frozen=True)
class TimerDeclaration:
    """A timer: at an interval, or daily at a time of day, on a day of the week if `on` is given"""

    handler: Callable
    interval: Configurable[timedelta] | None = None
    at: Configurable[str | time] | None = None
    on: Configurable[str | int] | None = None


@dataclass(frozen=True)
class MigrationDeclaration:
    from_version: int
    handler: Callable


def resolve[T](value: Configurable[T], config: Any) -> T:
    """The value of a declaration's option, read from the configuration if it's given as a function of it"""

    return value(config) if callable(value) else value


def check_handler(handler: Callable, what: str) -> None:
    if not inspect.iscoroutinefunction(handler):
        raise DeclarationError(f"{what} {getattr(handler, '__qualname__', handler)} has to be a coroutine function (`async def`)")


class Plugin:
    """
    A plugin: the module-level object `plugin` of `plugins/<name>/<name>.py`, its handlers declared with its decorators

    :param name: the plugin's name, which is also the name of its folder and files
    :param category: where help lists it, e.g. `General`
    :param description: one line about what it does, shown by help
    :param config: a dataclass describing the plugin's configuration, read from `<name>.yaml`; its fields are the items,
                   those without a default are required
    :param data_version: the version of the format of the plugin's data, raised when it changes: data stored by an earlier
                         version is converted by the plugin's migrations (see migration()) when it's loaded. Data stored
                         by the old plugin interface is read as version 1
    :param concurrent: let the plugin's handlers run at the same time. By default, they run one after another, so a
                       handler doesn't have to protect the plugin's data against others changing it meanwhile
    :param privileged: let the plugin change the bot's rooms: leave them, request room upgrades (`ctx.leave_room()`,
                       `ctx.request_room_upgrade()`), for administering the bot
    :param api: the version of the interface the plugin is written for, newer ones are refused
    """

    def __init__(
        self,
        name: str,
        *,
        category: str,
        description: str,
        config: type | None = None,
        data_version: int = 1,
        concurrent: bool = False,
        privileged: bool = False,
        api: int = API_VERSION,
    ):
        if api > API_VERSION:
            raise DeclarationError(f"Plugin {name} needs version {api} of the plugin interface, the bot offers version {API_VERSION}")
        if config is not None and not hasattr(config, "__dataclass_fields__"):
            raise DeclarationError(f"Plugin {name}: config has to be a dataclass")
        if not isinstance(data_version, int) or isinstance(data_version, bool) or data_version < 1:
            raise DeclarationError(f"Plugin {name}: data_version has to be a whole number of at least 1")
        self.name: str = name
        self.category: str = category
        self.description: str = description
        self.config_class: type | None = config
        self.data_version: int = data_version
        self.concurrent: bool = concurrent
        # whether it may use the services changing the bot's rooms, e.g. leaving them (manage_bot)
        self.privileged: bool = privileged
        # the folder of the module declaring the plugin, for resource()
        caller: str | None = sys._getframe(1).f_globals.get("__file__")
        self.folder: Path | None = Path(caller).resolve().parent if caller else None
        self.api: int = api
        self.commands: list[CommandDeclaration] = []
        self.events: list[EventDeclaration] = []
        self.timers: list[TimerDeclaration] = []
        self.migrations: dict[int, MigrationDeclaration] = {}
        # handlers dynamic registrations refer to, by name, see handler()
        self.handlers: dict[str, Callable] = {}
        self.start_handlers: list[Callable] = []
        self.stop_handlers: list[Callable] = []
        self.room_upgrade_handlers: list[Callable] = []
        self.old_state_handlers: list[Callable] = []

    def command(self, name: str | None = None, *, power_level: Configurable[int] = 0, rooms: Configurable[list[str] | None] = None) -> Callable:
        """
        Declare a command. Its arguments are the handler's parameters after the context (see smith_api.arguments), its help
        text the first paragraph of the handler's docstring

        :param name: the command's name, without the prefix, the handler's name if not given
        :param power_level: the power level users need in the room to use the command
        :param rooms: the rooms the command is offered in, all if not given
        """

        def declare(handler: Callable) -> Callable:
            check_handler(handler, "Command")
            command_name: str = (name or handler.__name__).lower()
            if not COMMAND_NAME.match(command_name):
                raise DeclarationError(f"Command {command_name!r} of plugin {self.name}: names consist of letters, digits and underscores")
            if any(declaration.name == command_name for declaration in self.commands):
                raise DeclarationError(f"Command {command_name!r} of plugin {self.name} is declared twice")
            doc: str = inspect.getdoc(handler) or ""
            self.commands.append(
                CommandDeclaration(command_name, handler, arguments.parameters(handler), doc.split("\n\n")[0].replace("\n", " "), power_level, rooms)
            )
            return handler

        return declare

    def on(self, event_type: type[Event], *, rooms: Configurable[list[str] | None] = None) -> Callable:
        """
        Declare a handler of events

        :param event_type: Message (messages that don't contain commands), Reaction, or Edit (edits of messages by their
                           sender that don't contain commands, of the room's latest message or one the plugin stored a
                           context for)
        :param rooms: the rooms the handler gets events of, all if not given
        """

        if event_type not in (Message, Reaction, Edit):
            raise DeclarationError(f"Plugin {self.name}: events of type {getattr(event_type, '__name__', event_type)} aren't supported")

        def declare(handler: Callable) -> Callable:
            check_handler(handler, "Event handler")
            self.events.append(EventDeclaration(event_type, handler, rooms))
            return handler

        return declare

    def every(self, interval: Configurable[timedelta]) -> Callable:
        """
        Declare a timer, run at an interval, the first time right away. After a restart, it runs when the interval has
        passed since its last run, right away if that has been while the bot was down

        :param interval: the time between two runs
        """

        def declare(handler: Callable) -> Callable:
            check_handler(handler, "Timer")
            self.timers.append(TimerDeclaration(handler, interval=interval))
            return handler

        return declare

    def daily(self, at: Configurable[str | time] = "00:00") -> Callable:
        """
        Declare a timer, run once a day. If the bot was down at that time, it runs once after the start

        :param at: the time of day, `HH:MM` in the bot's time zone (option `timezone` of the bot)
        """

        def declare(handler: Callable) -> Callable:
            check_handler(handler, "Timer")
            self.timers.append(TimerDeclaration(handler, at=at))
            return handler

        return declare

    def weekly(self, on: Configurable[str | int] = "monday", at: Configurable[str | time] = "00:00") -> Callable:
        """
        Declare a timer, run once a week. If the bot was down at that time, it runs once after the start

        :param on: the day of the week, e.g. `monday`
        :param at: the time of day, `HH:MM` in the bot's time zone (option `timezone` of the bot)
        """

        def declare(handler: Callable) -> Callable:
            check_handler(handler, "Timer")
            self.timers.append(TimerDeclaration(handler, at=at, on=on))
            return handler

        return declare

    def resource(self, name: str) -> Path:
        """
        A file shipped with the plugin, next to the module declaring it, e.g. a list of quotes. Read-only: the plugin's
        folder may be in a read-only container image

            with plugin.resource("spruchdb.txt").open() as file:
                ...

        :param name: the file's name, relative to the plugin's folder
        """

        if self.folder is None:
            raise FileNotFoundError(f"Plugin {self.name} isn't declared in a file, it has no resources")
        return self.folder / name

    def on_start(self, handler: Callable) -> Callable:
        """
        Declare a handler run when the bot starts, after the plugin's data has been read and before it handles events, e.g.
        to open a session with an external service. It gets a Context. If it raises an exception, the plugin is unloaded
        """

        check_handler(handler, "Start handler")
        self.start_handlers.append(handler)
        return handler

    def on_stop(self, handler: Callable) -> Callable:
        """
        Declare a handler run when the bot stops, after the plugin's other handlers have finished, e.g. to close a session.
        It gets a Context
        """

        check_handler(handler, "Stop handler")
        self.stop_handlers.append(handler)
        return handler

    def on_room_upgrade(self, handler: Callable) -> Callable:
        """
        Declare a handler run when a room has been upgraded, after the bot has moved the plugin's commands, handlers and
        dynamic registrations to the new room: it moves what the plugin keeps about the room in its data. It gets an
        UpgradeContext, the old and the new room id, and may return messages about what admins have to change themselves,
        which the bot posts in the new room

            @plugin.on_room_upgrade
            async def move_feeds(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
                feeds = await ctx.data.get("feeds", {})
                if old_room_id in feeds:
                    feeds[new_room_id] = feeds.pop(old_room_id)
                    await ctx.data.set("feeds", feeds)
                return []
        """

        check_handler(handler, "Room upgrade handler")
        self.room_upgrade_handlers.append(handler)
        return handler

    def on_old_state(self, handler: Callable) -> Callable:
        """
        Declare a handler taking over the dynamic registrations the plugin left in `<name>_state.json` when it was written
        for the old plugin interface, e.g. the rooms a feature was turned on in, by storing them in its data. It's run once,
        when the bot starts and finds such a state, before the start handlers. It gets a Context and an OldState. The old
        state is set aside as `<name>_state.json.old` afterwards; if the handler raises an exception, the plugin is unloaded
        and the state is kept for the next start

            @plugin.on_old_state
            async def enabled_rooms(ctx: Context, state: OldState):
                await ctx.data.set("rooms", state.hook_rooms("m.room.message", "songlinks_message"))
        """

        check_handler(handler, "Old state handler")
        self.old_state_handlers.append(handler)
        return handler

    def handler(self, handler: Callable) -> Callable:
        """
        Declare a handler dynamic registrations refer to: watches (ctx.watch()), buttons (SentMessage.add_buttons()) and
        dynamic commands (ctx.commands.add()). They're stored with the handler's name, so that they're kept across
        restarts: renaming a handler drops what refers to it

            @plugin.handler
            async def remove(ctx: ButtonContext):
                await ctx.message.redact()
        """

        check_handler(handler, "Handler")
        name: str = handler.__name__
        if name in self.handlers and self.handlers[name] is not handler:
            raise DeclarationError(f"Plugin {self.name} declares two handlers named {name}")
        self.handlers[name] = handler
        return handler

    def handler_name(self, handler: Callable) -> str:
        """
        :return: the name a dynamic registration refers to a handler by
        :raises DeclarationError: if it isn't declared with @plugin.handler
        """

        name: str = getattr(handler, "__name__", "")
        if self.handlers.get(name) is not handler:
            raise DeclarationError(f"{getattr(handler, '__qualname__', handler)} has to be declared with @plugin.handler of plugin {self.name}")
        return name

    def migration(self, from_version: int) -> Callable:
        """
        Declare a migration, converting the plugin's data from one version to the next. It gets all of the data, a
        dictionary of the keys and their values, and returns it converted. It's run once, with a copy of the data as it
        was kept next to it. Data stored by the old plugin interface may still contain objects restored by jsonpickle,
        which the migration from version 1 has to convert to JSON values

            @plugin.migration(from_version=1)
            def split_by_room(data: dict) -> dict:
                return {"feeds": {room: feeds for room, feeds in data.items()}}

        :param from_version: the version it converts from, to from_version + 1
        """

        def declare(handler: Callable) -> Callable:
            if not callable(handler):
                raise DeclarationError(f"Migration of plugin {self.name} has to be a function")
            if not 1 <= from_version < self.data_version:
                raise DeclarationError(f"Migration of plugin {self.name} from version {from_version}: data_version is {self.data_version}")
            if from_version in self.migrations:
                raise DeclarationError(f"Plugin {self.name} declares two migrations from version {from_version}")
            self.migrations[from_version] = MigrationDeclaration(from_version, handler)
            return handler

        return declare
