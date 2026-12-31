"""The data plugins store, kept as JSON by the bot"""

import contextlib
import json
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any


class DataStore(ABC):
    """Where the bot keeps a plugin's data, implemented by the core"""

    @abstractmethod
    def write(self, values: dict[str, Any]) -> None:
        """
        Store all of the plugin's data, replacing what's stored

        :raises OSError: if it couldn't be stored
        """

    @abstractmethod
    def backup(self, values: dict[str, Any]) -> str:
        """
        Store a copy of the plugin's data next to it

        :return: the name of the copy, for messages
        :raises OSError: if it couldn't be stored
        """


# lists and dictionaries within each other a value may have, far below what Python can write, read, compare and copy
MAX_DEPTH: int = 100


def depth_within(value: Any, limit: int) -> bool:
    """:return: whether lists and dictionaries are nested at most limit levels deep"""

    if not isinstance(value, (dict, list)):
        return True
    return limit > 0 and all(depth_within(item, limit - 1) for item in (value.values() if isinstance(value, dict) else value))


def stored_form(key: str, value: Any) -> Any:
    """
    A value as it's read back from JSON: tuples become lists, keys of dictionaries strings, and half of a character outside
    the basic plane (a surrogate without its other half), which can't be written as UTF-8, becomes U+FFFD

    :raises TypeError: if it can't be stored as JSON
    """

    try:
        # by way of UTF-16, so that two halves next to each other are the character they stand for
        return json.loads(json.dumps(value, ensure_ascii=False).encode("utf-16", "surrogatepass").decode("utf-16", "replace"))
    except (TypeError, ValueError, RecursionError) as err:
        raise TypeError(f"Data {key!r} can't be stored as JSON: {err}") from err


def copied(value: Any) -> Any:
    """
    A copy of a stored value. Texts are shared with it, not copied, as there may be many MB of them. Not copy.deepcopy(), which
    fails for values nested deeper than about 450 levels, as versions up to 1.0.0 have stored them
    """

    if not isinstance(value, (dict, list)):
        return value
    result: dict | list = value.copy()
    parts: list[dict | list] = [result]
    while parts:
        part: Any = parts.pop()
        for key, item in part.items() if isinstance(part, dict) else enumerate(part):
            if isinstance(item, (dict, list)):
                part[key] = item.copy()
                parts.append(part[key])
    return result


def stored_key(key: Any) -> Any:
    """A key of `ctx.data` as it's stored, see stored_form(). Anything but a string stays, it's never among them"""

    return stored_form(key, key) if isinstance(key, str) and not key.isascii() else key


def normalised(key: str, value: Any) -> Any:
    """
    A value as it's stored, see stored_form()

    :raises TypeError: if it can't be stored as JSON, or is nested too deep
    """

    value = stored_form(key, value)
    if not depth_within(value, MAX_DEPTH):
        raise TypeError(f"Data {key!r} can't be stored, it's nested more than {MAX_DEPTH} levels deep")
    return value


class Data:
    """
    A plugin's data (`ctx.data`): values stored under keys, kept across restarts. Values are anything JSON can hold:
    dictionaries with strings as keys, lists, strings, numbers, booleans and None. Tuples are read back as lists, the keys
    of dictionaries as strings. Changes are written right away, or at the end of a transaction.

        feeds = await ctx.data.get("feeds", {})
        feeds[ctx.room.id] = url
        await ctx.data.set("feeds", feeds)
    """

    def __init__(self, store: DataStore, values: dict[str, Any] | None = None):
        self.__store: DataStore = store
        self.__values: dict[str, Any] = values or {}
        # the values before the current transaction, None if there's none
        self.__before: dict[str, Any] | None = None

    def _load(self, values: dict[str, Any]) -> None:
        """Replace the values with those read by the core"""
        self.__values = values

    async def get(self, key: str, default: Any = None) -> Any:
        """
        :return: a copy of the value stored under the key, default if there's none. Changing it changes nothing stored
        """

        key = stored_key(key)
        return copied(self.__values[key]) if key in self.__values else default

    async def set(self, key: str, value: Any) -> None:
        """
        Store a value under a key, replacing the one stored there

        :raises TypeError: if the value can't be stored as JSON
        :raises OSError: if the data couldn't be written, the value isn't stored then
        """

        if not isinstance(key, str):
            raise TypeError(f"Keys of data are strings, not {type(key).__name__}")
        key, value = stored_key(key), normalised(key, value)
        if self.__values.get(key, ...) == value:
            return
        before: Any = self.__values.get(key, ...)
        self.__values[key] = value
        try:
            self.__write()
        except BaseException:
            self.__restore(key, before)
            raise

    async def delete(self, key: str) -> bool:
        """
        Remove a key and its value

        :return: whether there was a value
        :raises OSError: if the data couldn't be written, the value is kept then
        """

        key = stored_key(key)
        if key not in self.__values:
            return False
        before: Any = self.__values.pop(key)
        try:
            self.__write()
        except BaseException:
            self.__restore(key, before)
            raise
        return True

    async def keys(self) -> list[str]:
        """The keys values are stored under"""
        return list(self.__values)

    async def backup(self) -> str:
        """
        Keep a copy of the data as it is, e.g. before changing much of it

        :return: the name of the copy, for messages
        :raises OSError: if it couldn't be written
        """

        return self.__store.backup(dict(self.__values))

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """
        Change several values at once: they're written together at the end. If the block raises an exception or the data
        can't be written, all values are restored to what they were before it

            async with ctx.data.transaction():
                await ctx.data.set("feeds", feeds)
                await ctx.data.delete("errors")
        """

        if self.__before is not None:
            # nested: part of the outer transaction
            yield
            return
        # values are only replaced, never changed
        self.__before = dict(self.__values)
        try:
            yield
        except BaseException:
            self.__values = self.__before
            self.__before = None
            raise
        before: dict[str, Any] = self.__before
        self.__before = None
        if before != self.__values:
            try:
                self.__write()
            except BaseException:
                self.__values = before
                raise

    def __write(self) -> None:
        if self.__before is None:
            self.__store.write(self.__values)

    def __restore(self, key: str, before: Any) -> None:
        if before is ...:
            self.__values.pop(key, None)
        else:
            self.__values[key] = before
