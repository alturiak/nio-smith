"""
What the plugin loader knows about a loaded plugin, whichever interface it's written for: plugins of the new interface
`smith_api` are run by core/smith_runtime.py, those of the old one (core/compat/plugin.py) through the adapter in
core/compat/legacy.py. The loader finds commands, events, buttons and timers for the plugins and runs what they return
one after another per plugin, logging exceptions.
"""

import datetime
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from nio import MatrixRoom

from core.scheduler import Job

# how old messages may be at most for handlers of edits to get their edits, unless they set another lifetime
DEFAULT_REPLACE_LIFETIME: datetime.timedelta = datetime.timedelta(minutes=60)
from smith_api.types import Edit, Message, Reaction


@dataclass(frozen=True)
class Origin:
    """
    The matrix-nio objects an event came with, for plugins of the old interface, which get them directly. Goes once the old
    interface gets nio-like objects from the compatibility layer (phase 5 of docs/RUST_REWRITE.md on the rust-rewrite branch)
    """

    room: MatrixRoom
    event: Any


@dataclass(frozen=True)
class CommandInfo:
    """
    A command of a plugin

    :param name: the command's name, without the prefix
    :param help: one line about what it does
    :param power_level: the power level users need in the room, None if it's missing in the plugin's configuration: the
                        command isn't run then
    :param rooms: the rooms the command is offered in, all if empty
    """

    name: str
    help: str
    power_level: int | None
    rooms: list[str]

    def is_offered_in(self, room_id: str) -> bool:
        return not self.rooms or room_id in self.rooms


@dataclass(frozen=True)
class Call:
    """
    A handler of a plugin, ready to be run by the plugin loader

    :param what: what it handles, for log messages
    :param run: runs it
    """

    what: str
    run: Callable[[], Awaitable[Any]]


@dataclass(frozen=True)
class EditCall:
    """
    A handler of edits, ready to be run once the edited message has been checked

    :param what: what it handles, for log messages
    :param lifetime: the age in seconds up to which edits of messages are handled
    :param run: runs it, with whether the edited message has been the room's latest one when the edit arrived; it checks
                again whether it still applies, as it may have waited for its plugin's lock
    """

    what: str
    lifetime: float
    run: Callable[[bool], Awaitable[None]]


@dataclass(frozen=True)
class ButtonCall(Call):
    """
    A button clicked by a reaction

    :param remove_clicks: whether the reaction is redacted afterwards, so that the button can be clicked again
    """

    remove_clicks: bool = True


class LoadedPlugin(ABC):
    """
    A loaded plugin, as the plugin loader sees it

    :param name: its name, also the name of its folder and files
    :param category: where help lists it
    :param description: one line about what it does
    :param doc_url: the address of its documentation, if configured
    :param concurrent: whether its handlers may run at the same time, instead of one after another
    :param on_change: called when its commands change, set by the plugin loader to update its index of commands
    """

    name: str
    category: str
    description: str
    doc_url: str | None
    concurrent: bool = False
    on_change: Callable[[], None] = staticmethod(lambda: None)

    @property
    @abstractmethod
    def view(self) -> Any:
        """The plugin as plugins of the old interface see it, e.g. help through `PluginLoader.get_plugins()`"""

    @property
    @abstractmethod
    def configuration(self) -> Any:
        """The items of its configuration file as read, None if there's none"""

    @property
    @abstractmethod
    def config_filename(self) -> str:
        """Its configuration file"""

    @abstractmethod
    def commands(self) -> dict[str, CommandInfo]:
        """Its current commands, by name"""

    @abstractmethod
    def event_types(self) -> list[str]:
        """The types of events it handles, for the log: `m.room.message`, `m.reaction`, `m.replace` (edits)"""

    @abstractmethod
    def command_call(self, name: str, line: str, message: Message, origin: Origin) -> Call:
        """
        :param name: one of its commands
        :param line: the command line as sent, without the prefix, the command possibly mistyped
        :param message: the message containing it
        """

    @abstractmethod
    def event_calls(self, event: Message | Reaction, origin: Origin) -> list[Call]:
        """Its handlers of an event: a message without commands or a reaction"""

    @abstractmethod
    def edit_calls(self, edit: Edit, origin: Origin, has_commands: bool) -> list[EditCall]:
        """
        Its handlers of an edit, by someone else than the bot

        :param has_commands: whether the new content contains commands, which only handlers waiting for edits of the specific
                             message receive
        """

    @abstractmethod
    def button_call(self, reaction: Reaction, origin: Origin) -> ButtonCall | None:
        """Its button clicked by a reaction, if it is one"""

    @abstractmethod
    def jobs(self, tz: datetime.tzinfo) -> list[Job]:
        """
        Its timers and scheduled calls, with when they're due next

        :param tz: the bot's time zone, of timers running at a time of day
        """

    @abstractmethod
    def timer_descriptions(self) -> list[str]:
        """Its timers, for the log: their names and when they run"""

    @abstractmethod
    async def load_data(self) -> None:
        """Read its data, once after loading it"""

    @abstractmethod
    def load_state(self) -> None:
        """Read the state of its dynamic registrations and timers, once after loading it"""

    @abstractmethod
    def save_state(self) -> None:
        """Save the state of its dynamic registrations and timers, e.g. after a timer has run"""

    @abstractmethod
    def count_message(self, room_id: str, event_id: str) -> None:
        """Count a new message or notice towards what expires after a number of messages"""

    @abstractmethod
    def expire(self) -> None:
        """Remove what has expired, called regularly"""

    @abstractmethod
    def room_ids(self) -> set[str]:
        """The rooms its commands and handlers are restricted to"""

    @abstractmethod
    def migrate_room(self, old_room_id: str, new_room_id: str) -> None:
        """Move the restrictions of its commands and handlers to rooms from one room to its replacement"""

    @abstractmethod
    def start_calls(self) -> list[Call]:
        """Its handlers run when the bot starts, raising an exception if the plugin can't run"""

    @abstractmethod
    def stop_calls(self) -> list[Call]:
        """Its handlers run when the bot stops"""

    @abstractmethod
    def room_upgrade_calls(self, old_room_id: str, new_room_id: str) -> list[Call]:
        """Its handlers moving its data to the replacement of a room, each returning messages about manual changes, if any"""
