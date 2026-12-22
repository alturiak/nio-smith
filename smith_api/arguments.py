"""Arguments of commands, parsed from the signature of their handlers"""

import inspect
import types
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from smith_api.errors import DeclarationError, MatrixRequestError
from smith_api.host import Host
from smith_api.types import Room, User, code

TYPES: dict[type, str] = {str: "text", int: "a whole number", float: "a number", bool: "yes or no", User: "a user", Room: "a room"}
# the start of links to users and rooms, as clients write them into messages
MATRIX_TO: str = "https://matrix.to/#/"
TRUE: set[str] = {"yes", "y", "true", "on", "1"}
FALSE: set[str] = {"no", "n", "false", "off", "0"}


class ArgumentError(Exception):
    """The arguments of a command don't match what its handler takes"""


@dataclass(frozen=True)
class Parameter:
    """
    An argument of a command

    :param name: the name of the handler's parameter, shown in usage lines
    :param type: str, int, float, bool, User or Room
    :param required: False if the parameter has a default
    :param rest: True for `*name`, taking all remaining arguments
    """

    name: str
    type: type
    required: bool
    rest: bool

    def usage(self) -> str:
        if self.rest:
            return f"[<{self.name}> ...]"
        return f"<{self.name}>" if self.required else f"[<{self.name}>]"


def parameters(handler: Callable) -> list[Parameter]:
    """
    Read the arguments of a command from its handler: its parameters after the context, positional, typed as str, int,
    float, bool, User or Room (str if not annotated, `X | None` for optional ones), optional if they have a default, and at most one `*name` at the end

    :raises DeclarationError: if the handler takes anything else
    """

    hints: dict[str, Any] = typing.get_type_hints(handler)
    result: list[Parameter] = []
    signature: inspect.Signature = inspect.signature(handler)
    if not signature.parameters:
        raise DeclarationError(f"{handler.__qualname__}: the first parameter has to take the context")
    for index, parameter in enumerate(signature.parameters.values()):
        if index == 0:
            # the context
            if parameter.kind not in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD):
                raise DeclarationError(f"{handler.__qualname__}: the first parameter has to take the context")
            continue
        kind_ok: bool = parameter.kind in (parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD, parameter.VAR_POSITIONAL)
        if not kind_ok:
            raise DeclarationError(f"{handler.__qualname__}: parameter {parameter.name} has to be positional")
        value_type: Any = hints.get(parameter.name, str)
        # `Room | None = None`: optional, the type is the one besides None
        members: tuple = typing.get_args(value_type) if isinstance(value_type, types.UnionType) or typing.get_origin(value_type) is typing.Union else ()
        if len(members) == 2 and type(None) in members:
            value_type = next(member for member in members if member is not type(None))
        if value_type not in TYPES:
            raise DeclarationError(
                f"{handler.__qualname__}: parameter {parameter.name} has an unsupported type {value_type}, use one of str, int, float, bool, User, Room"
            )
        rest: bool = parameter.kind == parameter.VAR_POSITIONAL
        if result and result[-1].rest:
            raise DeclarationError(f"{handler.__qualname__}: *{result[-1].name} has to be the last parameter")
        result.append(Parameter(parameter.name, value_type, parameter.default is parameter.empty and not rest, rest))
    first_optional: int | None = next((i for i, p in enumerate(result) if not p.required and not p.rest), None)
    if first_optional is not None and any(p.required for p in result[first_optional:]):
        raise DeclarationError(f"{handler.__qualname__}: required parameters can't follow optional ones")
    return result


def usage(command: str, params: list[Parameter]) -> str:
    """The usage line of a command, e.g. `rss_add <url> [<label>]`, without the command prefix"""

    return " ".join([command] + [param.usage() for param in params])


def convert(param: Parameter, value: str) -> Any:
    """:raises ArgumentError: if the value doesn't match the parameter's type"""

    if param.type in (str, User, Room):
        # users and rooms are looked up by resolve_arguments()
        return value
    if param.type is bool:
        if value.lower() in TRUE:
            return True
        if value.lower() in FALSE:
            return False
    else:
        try:
            return param.type(value)
        except ValueError:
            pass
    raise ArgumentError(f"{code(value)} isn't {TYPES[param.type]} (`<{param.name}>`).")


def parse(params: list[Parameter], args: list[str]) -> list[Any]:
    """
    Convert the arguments of a command for its handler

    :param params: the handler's parameters, see parameters()
    :param args: the arguments as given, split at whitespace
    :return: the values to pass to the handler after the context
    :raises ArgumentError: if there are too many or too few, or one doesn't match its type
    """

    values: list[Any] = []
    remaining: list[str] = list(args)
    for param in params:
        if param.rest:
            values += [convert(param, value) for value in remaining]
            remaining = []
        elif remaining:
            values.append(convert(param, remaining.pop(0)))
        elif param.required:
            raise ArgumentError(f"`<{param.name}>` is missing.")
        else:
            break
    if remaining:
        raise ArgumentError(f"Too many arguments: {code(' '.join(remaining))}.")
    return values


async def find_room(host: Host, address: str) -> str | None:
    """
    :return: the id of a room given by its id, alias or matrix.to link, None if it isn't one or the alias can't be resolved
    """

    text: str = address.removeprefix(MATRIX_TO).split("?", 1)[0]
    # room ids of room version 12 have no server name
    if text.startswith("!") and len(text) > 1:
        return text
    if text.startswith("#") and ":" in text:
        return await host.resolve_alias(text)
    return None


async def resolve_one(param: Parameter, value: Any, host: Host, room_id: str) -> Any:
    """
    Look up a user or room given as an argument: a user by id, link or display name among the members of the room, a room
    by id, alias or link

    :raises ArgumentError: if there's no such user or room
    """

    if param.type not in (User, Room) or not isinstance(value, str):
        return value
    text: str = value.removeprefix(MATRIX_TO).split("?", 1)[0]
    if param.type is User:
        if text.startswith("@") and ":" in text:
            return User(host, text, room_id)
        try:
            members: dict[str, str] = await host.members(room_id)
        except MatrixRequestError:
            members = {}
        for user_id, name in members.items():
            if name.lower() == text.lower():
                return User(host, user_id, room_id)
        raise ArgumentError(f"There's no {code(value)} in this room (`<{param.name}>`), try their user id.")
    found: str | None = await find_room(host, value)
    if found:
        return Room(host, found)
    raise ArgumentError(f"{code(value)} isn't a room (`<{param.name}>`), use its id or address (`#name:server`).")


async def resolve_arguments(params: list[Parameter], values: list[Any], host: Host, room_id: str) -> list[Any]:
    """
    Look up the users and rooms among the values parse() returned

    :raises ArgumentError: if one isn't found
    """

    result: list[Any] = []
    for index, value in enumerate(values):
        param: Parameter = params[min(index, len(params) - 1)]
        result.append(await resolve_one(param, value, host, room_id))
    return result
