"""Typed configuration of plugins"""

import dataclasses
import types
import typing
from typing import Any

from smith_api.errors import ConfigError

# items every plugin may have, read by the bot itself
COMMON_ITEMS: set[str] = {"doc_url"}
# the key in the metadata of a field listing the earlier names of its item, still read if the item isn't given by its name
OLD_NAMES: str = "old_names"


def item(*, old_names: tuple[str, ...] | list[str] = (), **kwargs: Any) -> Any:
    """
    A field of a configuration, like dataclasses.field(), for an item that has been renamed, e.g. from a name that isn't a
    Python identifier. Its earlier names are still read if it isn't given by its name, with a warning to rename it

        api_key: str = item(old_names=["API-key"])

    :param old_names: the item's earlier names
    :param kwargs: what dataclasses.field() takes, e.g. default
    """

    return dataclasses.field(metadata={**kwargs.pop("metadata", {}), OLD_NAMES: tuple(old_names)}, **kwargs)


def given_name(field: dataclasses.Field, values: dict[str, Any]) -> str | None:
    """
    :return: the name the item of a field is given by in a configuration file: its name, or else one of its earlier names,
             None if it isn't given
    """

    return next((name for name in (field.name, *field.metadata.get(OLD_NAMES, ())) if name in values), None)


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
        given: str | None = given_name(field, values)
        if given is not None:
            value: Any = values[given]
            hint: Any = hints.get(name, Any)
            if not matches(value, hint):
                problems.append(f"`{given}` has to be {getattr(hint, '__name__', hint)}, not {type(value).__name__}")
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
    fields: set[str] = {name for field in dataclasses.fields(config_class) for name in (field.name, *field.metadata.get(OLD_NAMES, ()))}
    return sorted(str(name) for name in values if name not in fields and name not in COMMON_ITEMS)


def renamed_items(config_class: type, values: dict[str, Any] | None) -> list[tuple[str, str]]:
    """
    :return: the items in a configuration file given by an earlier name, as (earlier name, name), to be renamed
    """

    if not isinstance(values, dict) or config_class is None:
        return []
    renamed: list[tuple[str, str]] = []
    for field in dataclasses.fields(config_class):
        given: str | None = given_name(field, values)
        if given is not None and given != field.name:
            renamed.append((given, field.name))
    return renamed
