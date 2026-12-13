"""
The dynamic registrations of the old plugin interface, handed to plugins rewritten for smith_api once, so that they can
take over what they stand for, e.g. the rooms a feature was turned on in, see Plugin.on_old_state()
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class OldHook:
    """
    A dynamic hook of the old interface (`add_hook(..., hook_type="dynamic")`)

    :param event_type: `m.room.message`, `m.reaction` or `m.replace`
    :param handler: the name of the function it called
    :param rooms: the rooms it was restricted to, translated to their replacements after room upgrades, all if empty
    :param event_ids: the events it was restricted to, e.g. reactions to them or their edits
    :param context: what the plugin kept for the events with set_hook_context(), by event id
    """

    event_type: str
    handler: str
    rooms: list[str] = field(default_factory=list)
    event_ids: list[str] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OldCommand:
    """
    A dynamic command of the old interface (`add_command(..., command_type="dynamic")`)

    :param handler: the name of the function it called
    :param rooms: the rooms it was offered in, translated to their replacements after room upgrades, all if empty
    """

    name: str
    handler: str
    help: str = ""
    power_level: int = 0
    rooms: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class OldTimer:
    """
    A timer of the old interface

    :param name: its name, `<plugin>.<function>`
    :param handler: the name of the function it called
    :param frequency: `daily`, `weekly`, `hourly` or an interval
    :param last_run: when it ran last, None if it hasn't
    :param dynamic: added with `timer_type="dynamic"`
    """

    name: str
    handler: str
    frequency: str | timedelta | None = None
    last_run: datetime | None = None
    dynamic: bool = False


@dataclass(frozen=True)
class OldState:
    """The dynamic registrations of the old interface a plugin left in `<name>_state.json`"""

    hooks: list[OldHook] = field(default_factory=list)
    commands: list[OldCommand] = field(default_factory=list)
    timers: list[OldTimer] = field(default_factory=list)

    def hook_rooms(self, event_type: str, handler: str) -> list[str]:
        """
        :return: the rooms of the hooks of an event type calling a function, e.g. the rooms a feature was turned on in, in
                 the order they were added
        """

        return list(dict.fromkeys(room for hook in self.hooks if hook.event_type == event_type and hook.handler == handler for room in hook.rooms))
