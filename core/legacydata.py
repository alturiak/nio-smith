"""
Reading data written by the old plugin interface with jsonpickle. Its files name classes and functions, which jsonpickle
imports and calls: a manipulated file could run anything. So only what such files really contain is restored: objects of the
plugins' own classes, dates and times, and the classes the bot itself has kept in them. Anything else is refused.
"""

import json
from collections.abc import Iterable
from types import FunctionType
from typing import Any

import jsonpickle
from jsonpickle.unpickler import loadclass

# besides the plugins' classes
CLASSES: frozenset[str] = frozenset(
    f"{module}.{name}"
    for module, names in {
        "datetime": ("date", "datetime", "time", "timedelta", "timezone"),
        "zoneinfo": ("ZoneInfo",),
        "collections": ("OrderedDict", "defaultdict", "deque", "Counter"),
        "builtins": ("dict", "list", "set", "tuple", "frozenset", "str", "int", "float", "bool", "bytes"),
        "uuid": ("UUID",),
        "decimal": ("Decimal",),
    }.items()
    for name in names
)
PLUGINS: str = "plugins."
# what the state of the old plugin interface consists of
OLD_INTERFACE_CLASSES: tuple[str, ...] = ("core.plugin.PluginCommand", "core.plugin.PluginButton", "core.plugin.PluginHook", "core.timer.Timer")
# jsonpickle's keys whose values are evaluated or called
REFUSED_KEYS: frozenset[str] = frozenset({"py/repr", "py/function", "py/method", "py/mod", "py/module", "py/property"})
CLASS_KEYS: frozenset[str] = frozenset({"py/object", "py/type", "py/class"})


def check_class(path: Any, further: frozenset[str]) -> None:
    """:raises ValueError: unless it's one of the classes data may contain"""

    if isinstance(path, str) and (path in CLASSES or path in further):
        return
    if isinstance(path, str) and path.startswith(PLUGINS):
        found: Any = loadclass(path)
        # a class that doesn't exist anymore isn't restored. Modules plugins import can be reached through them as well
        if found is None or (isinstance(found, type) and found.__module__.startswith(PLUGINS)):
            return
    raise ValueError(f"it contains {path!r}, which isn't data")


def check_function(path: Any) -> None:
    """:raises ValueError: unless it's a function a plugin defines, or one it doesn't have anymore, which isn't restored"""

    if isinstance(path, str) and path.startswith(PLUGINS):
        found: Any = loadclass(path)
        if found is None or (isinstance(found, FunctionType) and found.__module__.startswith(PLUGINS)):
            return
    raise ValueError(f"it contains the function {path!r}, which isn't a plugin's")


def check(value: Any, further: frozenset[str], functions: bool = False) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "py/function" and functions:
                check_function(item)
            elif key in REFUSED_KEYS:
                raise ValueError(f"it contains {key} {item!r}, which isn't data")
            if key in CLASS_KEYS:
                check_class(item, further)
            elif key in ("py/reduce", "__reduce__"):
                # what's called to restore an object: only a class
                called: Any = item[0] if isinstance(item, list) and item else None
                if not isinstance(called, dict) or not set(called) & {"py/type", "py/class"}:
                    raise ValueError(f"it contains a call of {called!r}, which isn't data")
            check(item, further, functions)
    elif isinstance(value, list):
        for item in value:
            check(item, further, functions)


def decode(content: str, further: Iterable[str] = (), functions: bool = False) -> Any:
    """
    :param content: JSON written by jsonpickle
    :param further: full names of further classes it may contain
    :param functions: whether it may refer to functions of plugins, as the state of the old plugin interface does
    :return: the data
    :raises ValueError: if it isn't JSON, or contains anything but data
    """

    check(json.loads(content), frozenset(further), functions)
    return jsonpickle.decode(content, keys=False)
