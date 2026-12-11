"""Typed configuration of plugins"""

import dataclasses
import types
import typing
from typing import Any

from smith_api.errors import ConfigError

# items every plugin may have, read by the bot itself
COMMON_ITEMS: set[str] = {"doc_url"}


def matches(value: Any, hint: Any) -> bool:
    """
    Whether a value read from YAML matches a type hint, as far as it can be checked: plain types, their unions and
    optional ones, and the containers list, dict, set and tuple without checking their items

    :param value: the value
    :param hint: the type hint of the configuration item
    :return:
    """

    origin: Any = typing.get_origin(hint)
    if origin in (typing.Union, types.UnionType):
        return any(matches(value, arg) for arg in typing.get_args(hint))
    if hint is type(None):
        return value is None
    if hint is Any:
        return True
    if origin is not None:
        hint = origin
    if not isinstance(hint, type):
        return True
    if hint is float:
        # YAML reads 10 as an int
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if hint is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if hint in (set, tuple):
        return isinstance(value, (list, hint))
    return isinstance(value, hint)


def load(config_class: type, values: dict[str, Any] | None, source: str) -> Any:
    """
    Create a plugin's configuration from the items read from its file

    :param config_class: the dataclass the plugin declares, its fields are the items, those without a default are required
    :param values: the items read from the file, None if there's none or it's empty
    :param source: where the items come from, for messages
    :return: the configuration, an instance of config_class
    :raises ConfigError: if required items are missing, items have the wrong type or the file isn't a mapping
    """

    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise ConfigError(f"{source} has to contain items like `name: value`")
    hints: dict[str, Any] = typing.get_type_hints(config_class)
    fields: dict[str, dataclasses.Field] = {field.name: field for field in dataclasses.fields(config_class) if field.init}
    problems: list[str] = []
    arguments: dict[str, Any] = {}
    for name, field in fields.items():
        if name in values:
            value: Any = values[name]
            hint: Any = hints.get(name, Any)
            if not matches(value, hint):
                problems.append(f"`{name}` has to be {getattr(hint, '__name__', hint)}, not {type(value).__name__}")
                continue
            if typing.get_origin(hint) in (set, tuple) or hint in (set, tuple):
                value = (typing.get_origin(hint) or hint)(value)
            arguments[name] = value
        elif field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING:
            problems.append(f"`{name}` is missing")
    if problems:
        raise ConfigError(f"{source}: {', '.join(problems)}")
    return config_class(**arguments)


def unknown_items(config_class: type, values: dict[str, Any] | None) -> list[str]:
    """
    :return: the items in a configuration file the plugin doesn't declare, e.g. misspelled ones
    """

    if not isinstance(values, dict) or config_class is None:
        return []
    fields: set[str] = {field.name for field in dataclasses.fields(config_class)}
    return sorted(str(name) for name in values if name not in fields and name not in COMMON_ITEMS)
