"""Arguments of commands, parsed from the signature of their handlers"""

import inspect
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from smith_api.errors import DeclarationError

TYPES: dict[type, str] = {str: "text", int: "a whole number", float: "a number", bool: "yes or no"}
TRUE: set[str] = {"yes", "y", "true", "on", "1"}
FALSE: set[str] = {"no", "n", "false", "off", "0"}


class ArgumentError(Exception):
    """The arguments of a command don't match what its handler takes"""


@dataclass(frozen=True)
class Parameter:
    """
    An argument of a command

    :param name: the name of the handler's parameter, shown in usage lines
    :param type: str, int, float or bool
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
    float or bool (str if not annotated), optional if they have a default, and at most one `*name` at the end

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
        if value_type not in TYPES:
            raise DeclarationError(f"{handler.__qualname__}: parameter {parameter.name} has an unsupported type {value_type}, use one of str, int, float, bool")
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

    if param.type is str:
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
    raise ArgumentError(f"`{value}` isn't {TYPES[param.type]} (`<{param.name}>`).")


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
        raise ArgumentError(f"Too many arguments: `{' '.join(remaining)}`.")
    return values
