"""
The dynamic registrations of a plugin written for `smith_api`: watches, buttons and dynamic commands, kept as JSON with the
plugin's state, their handlers referred to by name. core/smith_runtime.py dispatches events to them.
"""

import datetime
import logging
import math
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from smith_api.plugin import Plugin
from smith_api.types import Edit, Event, Message, Reaction

logger = logging.getLogger(__name__)

EVENT_TYPES: dict[str, type[Event]] = {"Message": Message, "Reaction": Reaction, "Edit": Edit}


def relates_to(event: Event) -> str | None:
    """The event id of the event an event relates to, None if it relates to none"""
    return (event.content.get("m.relates_to") or {}).get("event_id")


def replaced(room_ids: list[str], old_room_id: str, new_room_id: str) -> list[str]:
    """Rooms with one replaced by another. The result contains at least the new room: an empty list would allow all rooms"""
    return list(dict.fromkeys(new_room_id if room_id == old_room_id else room_id for room_id in room_ids))


@dataclass
class WatchRecord:
    """A watch, see smith_api.context.Context.watch()"""

    event_type: str
    handler: str
    of: str | None = None
    room_ids: list[str] = field(default_factory=list)
    expires: float | None = None
    messages_left: int | None = None
    context: Any = None

    def key(self) -> tuple:
        return self.event_type, self.handler, self.of, tuple(self.room_ids)

    def is_expired(self) -> bool:
        return (self.messages_left is not None and self.messages_left <= 0) or time.time() >= (self.expires if self.expires is not None else math.inf)

    def matches(self, event: Event) -> bool:
        """Whether the watch receives an event, apart from the rules for edits without `of`"""

        if EVENT_TYPES.get(self.event_type) is not type(event) or self.is_expired():
            return False
        if self.room_ids and event.room_id not in self.room_ids:
            return False
        if self.of is None:
            return True
        if isinstance(event, Reaction):
            return event.relates_to == self.of
        if isinstance(event, Edit):
            return event.replaces == self.of
        return relates_to(event) == self.of


@dataclass
class ButtonRecord:
    """A button, see smith_api.types.SentMessage.add_buttons()"""

    room_id: str
    event_id: str
    key: str
    handler: str
    reaction_id: str | None = None
    remove_clicks: bool = True
    context: Any = None


@dataclass
class CommandRecord:
    """A dynamic command, see smith_api.context.Commands"""

    name: str
    handler: str
    help: str = ""
    power_level: int = 0
    room_ids: list[str] = field(default_factory=list)
    context: Any = None


@dataclass
class ScheduledRecord:
    """A scheduled call, see smith_api.context.Schedule"""

    handler: str
    key: str
    # when it's run next, ISO 8601 in UTC
    next_run: str
    # seconds between runs, None if it's run once
    interval: float | None = None
    context: Any = None

    def every(self) -> datetime.timedelta | None:
        """:return: the time between runs, None if it's run once"""
        if not self.interval:
            return None
        # at least a second, so that it doesn't run without a break; the longest possible one is rounded up to an impossible one as a number
        return datetime.timedelta(seconds=min(max(self.interval, 1), 86400 * 999999999))

    def due(self) -> datetime.datetime:
        return datetime.datetime.fromisoformat(self.next_run)


class Registry:
    """
    The dynamic registrations of a plugin

    :param plugin: the plugin, whose handlers they refer to
    :param save: called after each change, to save the plugin's state
    """

    def __init__(self, plugin: Plugin, save: Callable[[], None]):
        self.__plugin: Plugin = plugin
        self.__save: Callable[[], None] = save
        self.watches: list[WatchRecord] = []
        self.buttons: list[ButtonRecord] = []
        self.commands: dict[str, CommandRecord] = {}
        self.scheduled: list[ScheduledRecord] = []

    def handler(self, name: str) -> Callable | None:
        """The handler of a registration, None if the plugin doesn't declare it (anymore)"""
        return self.__plugin.handlers.get(name)

    def changed(self) -> None:
        self.__save()

    # watches

    def add_watch(self, watch: WatchRecord) -> None:
        self.watches = [existing for existing in self.watches if existing.key() != watch.key()] + [watch]
        self.changed()

    def find_watches(self, event_type: str | None, handler: str | None, of: str | None) -> list[WatchRecord]:
        return [
            watch
            for watch in self.watches
            if (event_type is None or watch.event_type == event_type)
            and (handler is None or watch.handler == handler)
            and (of is None or watch.of == of)
            and not watch.is_expired()
        ]

    def remove_watches(self, event_type: str | None, handler: str | None, of: str | None) -> int:
        removed: list[WatchRecord] = self.find_watches(event_type, handler, of)
        if removed:
            self.watches = [watch for watch in self.watches if watch not in removed]
            self.changed()
        return len(removed)

    def set_watch_context(self, key: tuple, context: Any) -> None:
        for watch in self.watches:
            if watch.key() == key:
                watch.context = context
                self.changed()
                return

    def count_message(self, room_id: str, event_id: str) -> None:
        """Count a new message towards the watches ending after a number of messages, not the watched message itself"""

        changed: bool = False
        for watch in self.watches:
            if watch.messages_left and (not watch.room_ids or room_id in watch.room_ids) and watch.of != event_id:
                watch.messages_left -= 1
                changed = True
        if changed:
            self.changed()

    def expire(self) -> None:
        """Remove the watches which have ended"""

        if expired := [watch for watch in self.watches if watch.is_expired()]:
            self.watches = [watch for watch in self.watches if watch not in expired]
            logger.debug(f"Plugin {self.__plugin.name}: {len(expired)} watches ended")
            self.changed()

    # buttons

    def button(self, room_id: str, event_id: str, key: str) -> ButtonRecord | None:
        return next((button for button in self.buttons if button.event_id == event_id and button.key == key and button.room_id == room_id), None)

    def buttons_of(self, event_id: str) -> list[ButtonRecord]:
        return [button for button in self.buttons if button.event_id == event_id]

    # scheduled calls

    def find_scheduled(self, handler: str | None, key: str | None) -> list[ScheduledRecord]:
        return [call for call in self.scheduled if (handler is None or call.handler == handler) and (key is None or call.key == key)]

    def add_scheduled(self, call: ScheduledRecord) -> None:
        self.scheduled = [existing for existing in self.scheduled if (existing.handler, existing.key) != (call.handler, call.key)] + [call]
        self.changed()

    def cancel(self, handler: str | None, key: str | None) -> int:
        cancelled: list[ScheduledRecord] = self.find_scheduled(handler, key)
        if cancelled:
            self.scheduled = [call for call in self.scheduled if call not in cancelled]
            self.changed()
        return len(cancelled)

    # room upgrades

    def room_ids(self) -> set[str]:
        room_ids: set[str] = set()
        for watch in self.watches:
            room_ids.update(watch.room_ids)
        for command in self.commands.values():
            room_ids.update(command.room_ids)
        return room_ids

    def migrate_room(self, old_room_id: str, new_room_id: str) -> None:
        """
        Move the watches and dynamic commands restricted to a room to its replacement. Buttons stay with the messages
        offering them, in the old room
        """

        changed: bool = False
        for watch in self.watches:
            if old_room_id in watch.room_ids:
                watch.room_ids = replaced(watch.room_ids, old_room_id, new_room_id)
                changed = True
        for command in self.commands.values():
            if old_room_id in command.room_ids:
                command.room_ids = replaced(command.room_ids, old_room_id, new_room_id)
                changed = True
        if changed:
            self.changed()

    # state

    def to_json(self) -> dict[str, Any]:
        return {
            "watches": [asdict(watch) for watch in self.watches],
            "buttons": [asdict(button) for button in self.buttons],
            "commands": [asdict(command) for command in self.commands.values()],
            "scheduled": [asdict(call) for call in self.scheduled],
        }

    def load(self, state: dict[str, Any], filename: str) -> None:
        """Restore the registrations from the plugin's state, dropping those whose handlers it doesn't declare anymore"""

        def records[R](kind: str, record_class: type[R]) -> list[R]:
            result: list[R] = []
            for item in state.get(kind) or []:
                try:
                    record: R = record_class(**item)
                except TypeError as err:
                    logger.warning(f"{filename}: ignoring an entry of {kind}, {err}")
                    continue
                if self.handler(record.handler) is None:
                    logger.warning(f"Plugin {self.__plugin.name}: dropping an entry of {kind}, its handler {record.handler} isn't declared anymore")
                    continue
                result.append(record)
            return result

        self.watches = records("watches", WatchRecord)
        self.buttons = records("buttons", ButtonRecord)
        self.commands = {command.name: command for command in records("commands", CommandRecord)}
        self.scheduled = []
        for call in records("scheduled", ScheduledRecord):
            try:
                call.due()
            except (TypeError, ValueError):
                logger.warning(f"{filename}: ignoring the call of {call.handler}, {call.next_run!r} isn't a time")
                continue
            self.scheduled.append(call)
