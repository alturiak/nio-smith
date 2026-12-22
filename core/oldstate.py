"""
Reading the state of the old plugin interface (`<name>_state.json`, jsonpickle) for plugins rewritten for smith_api, which
take over its dynamic registrations with a handler declared with `@plugin.on_old_state`. The old interface itself is gone
since 1.0.0: its objects in the state (`core.plugin.PluginHook`, `core.timer.Timer`, ...) are read as OldObject.
"""

import datetime
import json
from typing import Any

import jsonpickle

from core import roommap
from smith_api.oldstate import OldCommand, OldHook, OldState, OldTimer

# modules of the old plugin interface whose objects its state holds, removed in 1.0.0
OLD_INTERFACE_MODULES: tuple[str, ...] = ("core.plugin", "core.timer", "core.compat.")


class OldObject:
    """An object of the old plugin interface in its state, with its attributes as stored"""


def is_old_interface_class(path: Any) -> bool:
    """:return: whether a class named in jsonpickle's JSON (`py/object`) belongs to the old plugin interface"""

    return isinstance(path, str) and any(
        path == module or path.startswith(module if module.endswith(".") else module + ".") for module in OLD_INTERFACE_MODULES
    )


def function_names(value: Any) -> Any:
    """
    Replace the references to functions in decoded JSON of jsonpickle with their names: restoring them would import the
    modules of the old plugin, and the functions may not exist anymore. Objects of the old interface's classes become
    OldObject, as their modules don't exist anymore: jsonpickle would leave them, and everything in them, undecoded
    """

    if isinstance(value, dict):
        if set(value) == {"py/function"}:
            return str(value["py/function"]).rsplit(".", 1)[-1]
        converted: dict = {key: function_names(item) for key, item in value.items()}
        if is_old_interface_class(converted.get("py/object")):
            converted["py/object"] = f"{__name__}.OldObject"
        return converted
    if isinstance(value, list):
        return [function_names(item) for item in value]
    return value


def rooms(value: Any) -> list[str]:
    """:return: the room ids of a hook or command, translated to their replacements after room upgrades"""

    if isinstance(value, str):
        value = [value]
    return list(dict.fromkeys(roommap.resolve(room_id) for room_id in value or [] if isinstance(room_id, str)))


def name(value: Any) -> str:
    """:return: the name of a function as function_names() left it"""

    return value if isinstance(value, str) else getattr(value, "__name__", "")


def read_old_state(content: str) -> OldState:
    """
    :param content: the state file of the old interface: a tuple of the dynamic commands by name, the dynamic hooks by event
                    type, the timers, and, since later versions, the buttons
    :return: its dynamic hooks and commands and its timers
    :raises ValueError: if it can't be read
    """

    try:
        # only for files of the bot's own data directory: jsonpickle isn't safe for data from elsewhere
        state: Any = jsonpickle.decode(json.dumps(function_names(json.loads(content))), keys=False)
    except Exception as err:
        raise ValueError(f"it isn't a state of the old plugin interface: {err}") from err
    if not isinstance(state, (tuple, list)) or len(state) < 3:
        raise ValueError("it isn't a state of the old plugin interface")
    commands, hooks, timers = state[:3]

    old_hooks: list[OldHook] = []
    for event_type, hook_list in (hooks or {}).items():
        for hook in hook_list or []:
            if getattr(hook, "hook_type", "dynamic") != "dynamic":
                continue
            old_hooks.append(
                OldHook(
                    event_type=str(event_type),
                    handler=name(getattr(hook, "method", "")),
                    rooms=rooms(getattr(hook, "room_id_list", [])),
                    event_ids=list(getattr(hook, "event_ids", None) or []),
                    context=dict(getattr(hook, "event_context", None) or {}),
                )
            )
    old_commands: list[OldCommand] = [
        OldCommand(
            name=str(getattr(command, "command", command_name)),
            handler=name(getattr(command, "method", "")),
            help=getattr(command, "help_text", "") or "",
            power_level=getattr(command, "power_level", 0) or 0,
            rooms=rooms(getattr(command, "room_id", [])),
        )
        for command_name, command in (commands or {}).items()
        if getattr(command, "command_type", "dynamic") == "dynamic"
    ]
    old_timers: list[OldTimer] = []
    for timer in timers or []:
        last_run: Any = getattr(timer, "last_execution", None)
        frequency: Any = getattr(timer, "frequency", None)
        old_timers.append(
            OldTimer(
                name=str(getattr(timer, "name", "")),
                handler=name(getattr(timer, "method", "")),
                frequency=frequency if isinstance(frequency, (str, datetime.timedelta)) else None,
                last_run=last_run if isinstance(last_run, datetime.datetime) else None,
                dynamic=getattr(timer, "timer_type", "") == "dynamic",
            )
        )
    return OldState(hooks=old_hooks, commands=old_commands, timers=old_timers)


def holds_dynamic_registrations(content: str) -> bool:
    """
    :param content: the state file of the old interface
    :return: whether it holds more than the last runs of the plugin's static timers: dynamic hooks, commands, timers or
             buttons, which a plugin rewritten for smith_api without handlers of the old state doesn't take over
    :raises ValueError: if it can't be read
    """

    old: OldState = read_old_state(content)
    raw: Any = json.loads(content)
    items: Any = raw.get("py/tuple", []) if isinstance(raw, dict) else raw
    buttons: Any = items[3] if isinstance(items, list) and len(items) > 3 else None
    return bool(old.hooks or old.commands or any(timer.dynamic for timer in old.timers) or buttons)
