"""
What plugins of the old interface get instead of matrix-nio's client, rooms and events, built on the backend
(core/backend.py), so that they keep working whichever Matrix client the bot uses:

- `CompatClient` instead of `AsyncClient`: the parts plugins use, returning nio-like responses
- `CompatRoom` instead of `MatrixRoom`: a room the bot is in, with nio's names
- events as nio's classes (`RoomMessageText`, `ReactionEvent`, ...), built from the events of `smith_api`

They're built from matrix-nio's own classes if it's installed, otherwise from the stand-in registered as `nio`
(core/compat/nio_standin.py), so `isinstance()` checks of plugins keep working. On matrix-nio, what isn't offered here
falls back to its client and rooms, logged once per plugin and name, as it stops working with the Rust client.
"""

import importlib
import logging
import sys
from collections.abc import Iterator, Mapping
from types import ModuleType, SimpleNamespace
from typing import Any

from core.backend import Backend, RoomInfo
from smith_api.errors import MatrixRequestError
from smith_api.types import Event, Profile

logger = logging.getLogger(__name__)

# the uses of matrix-nio's own client and rooms which have been logged, by plugin and name
_logged: set[tuple[str, str]] = set()


def nio() -> ModuleType:
    """matrix-nio if it's installed, otherwise the stand-in, registered as `nio` for plugins importing from it"""

    module: ModuleType | None = sys.modules.get("nio")
    if module is not None:
        return module
    try:
        return importlib.import_module("nio")
    except ImportError:
        from core.compat import nio_standin

        sys.modules["nio"] = nio_standin
        logger.info("matrix-nio isn't installed: plugins of the old interface get the stand-in of the compatibility layer as `nio`")
        return nio_standin


def install() -> None:
    """Register the stand-in as `nio` if matrix-nio isn't installed, before plugins are imported"""
    nio()


def error_response(cls: type, err: MatrixRequestError) -> Any:
    """A nio-like error response for a failed request, with the HTTP status as `transport_response.status`"""

    response: Any = cls(str(err), status_code=err.errcode)
    response.transport_response = SimpleNamespace(status=err.status, headers={})
    return response


def compat_event(event: Event | dict) -> Any:
    """An event as matrix-nio's class of it, e.g. `RoomMessageText` or `ReactionEvent`"""

    source: dict = event.source if isinstance(event, Event) else event
    parsed: Any = nio().Event.parse_event(source)
    if isinstance(event, Event):
        parsed.room_id = event.room_id
    return parsed


def warn_native(plugin_name: str, name: str) -> None:
    if (plugin_name, name) not in _logged:
        _logged.add((plugin_name, name))
        logger.warning(
            f"Plugin {plugin_name} uses {name} of matrix-nio, which the compatibility layer doesn't offer: it stops working with another Matrix client "
            "than matrix-nio (matrix.backend)."
        )


class CompatUser:
    """A member of a room, as matrix-nio's `MatrixUser`"""

    def __init__(self, user_id: str, display_name: str | None):
        self.user_id: str = user_id
        self.display_name: str | None = display_name
        self.name: str = display_name or user_id
        self.avatar_url: str | None = None

    def __repr__(self) -> str:
        return f"CompatUser({self.user_id!r}, {self.display_name!r})"


class CompatRoom:
    """A room the bot is in, as matrix-nio's `MatrixRoom`, as of the last sync"""

    def __init__(self, backend: Backend, room_id: str, plugin_name: str):
        self.__backend: Backend = backend
        self.__plugin_name: str = plugin_name
        self.room_id: str = room_id

    @property
    def __class__(self) -> type:
        # matrix-nio's class, if it's installed, so that isinstance() checks of plugins keep working
        return nio().MatrixRoom

    def __info(self) -> RoomInfo:
        return self.__backend.room(self.room_id) or RoomInfo(self.room_id, self.room_id, "1", False, 0, False)

    @property
    def display_name(self) -> str:
        return self.__info().name

    @property
    def room_version(self) -> str:
        return self.__info().version

    @property
    def encrypted(self) -> bool:
        return self.__info().encrypted

    @property
    def member_count(self) -> int:
        return self.__info().member_count

    @property
    def joined_count(self) -> int:
        return self.__info().member_count

    @property
    def invited_count(self) -> int:
        return len(self.__info().invited)

    @property
    def is_group(self) -> bool:
        """Whether its name is computed from its members, as it has neither a name nor an address"""
        return not self.__info().named

    @property
    def replacement_room(self) -> str | None:
        return self.__info().replacement_room

    @property
    def users(self) -> dict[str, CompatUser]:
        return {user_id: CompatUser(user_id, self.__backend.room_user_name(self.room_id, user_id)) for user_id in self.__backend.room_user_ids(self.room_id)}

    @property
    def invited_users(self) -> dict[str, CompatUser]:
        return {user_id: CompatUser(user_id, name) for user_id, name in self.__info().invited.items()}

    def user_name(self, user_id: str) -> str | None:
        return self.__backend.room_user_name(self.room_id, user_id)

    def __getattr__(self, name: str) -> Any:
        native: Any = getattr(self.__backend, "client", None)
        room: Any = native.rooms.get(self.room_id) if native is not None else None
        if room is None:
            raise AttributeError(f"{name}: the compatibility layer's rooms don't offer it")
        warn_native(self.__plugin_name, f"MatrixRoom.{name}")
        return getattr(room, name)

    def __repr__(self) -> str:
        return f"CompatRoom({self.room_id!r})"


class CompatRooms(Mapping):
    """The rooms the bot is in, by room id, read-only"""

    def __init__(self, backend: Backend, plugin_name: str):
        self.__backend: Backend = backend
        self.__plugin_name: str = plugin_name

    def __getitem__(self, room_id: str) -> CompatRoom:
        if self.__backend.room(room_id) is None:
            raise KeyError(room_id)
        return CompatRoom(self.__backend, room_id, self.__plugin_name)

    def __iter__(self) -> Iterator[str]:
        return iter(self.__backend.rooms())

    def __len__(self) -> int:
        return len(self.__backend.rooms())


class CompatClient:
    """
    What plugins of the old interface get instead of matrix-nio's `AsyncClient`, one per plugin

    :param backend: the bot's Matrix client
    :param plugin_name: the plugin, for the log
    """

    def __init__(self, backend: Backend, plugin_name: str):
        self.backend: Backend = backend
        self.plugin_name: str = plugin_name
        self.rooms: CompatRooms = CompatRooms(backend, plugin_name)

    @property
    def __class__(self) -> type:
        # matrix-nio's class, if it's installed, so that isinstance() checks of plugins keep working
        return nio().AsyncClient

    @property
    def user_id(self) -> str:
        return self.backend.user_id

    @property
    def user(self) -> str:
        return self.backend.user_id

    @property
    def device_id(self) -> str:
        return self.backend.device_id

    async def joined_members(self, room_id: str) -> Any:
        try:
            members: dict[str, Profile] = await self.backend.joined_members(room_id)
        except MatrixRequestError as err:
            return error_response(nio().JoinedMembersError, err)
        return nio().JoinedMembersResponse([nio().RoomMember(p.user_id, p.display_name, p.avatar_url) for p in members.values()], room_id)

    async def get_profile(self, user_id: str | None = None) -> Any:
        try:
            profile: Profile = await self.backend.profile(user_id or self.backend.user_id)
        except MatrixRequestError as err:
            return error_response(nio().ProfileGetError, err)
        return nio().ProfileGetResponse(profile.display_name, profile.avatar_url)

    async def room_get_event(self, room_id: str, event_id: str) -> Any:
        source: dict | None = await self.backend.get_event(room_id, event_id)
        if source is None:
            return nio().RoomGetEventError(f"Could not get {event_id} in {room_id}")
        response: Any = nio().RoomGetEventResponse()
        response.event = compat_event(source)
        response.event.room_id = room_id
        return response

    async def room_get_state(self, room_id: str) -> Any:
        try:
            return nio().RoomGetStateResponse(await self.backend.room_state(room_id), room_id)
        except MatrixRequestError as err:
            return error_response(nio().RoomGetStateError, err)

    async def room_send(self, room_id: str, message_type: str, content: dict, tx_id: str | None = None, ignore_unverified_devices: bool = False) -> Any:
        try:
            return nio().RoomSendResponse(await self.backend.send(room_id, message_type, content), room_id)
        except MatrixRequestError as err:
            return error_response(nio().RoomSendError, err)

    async def room_redact(self, room_id: str, event_id: str, reason: str | None = None, tx_id: str | None = None) -> Any:
        try:
            await self.backend.redact(room_id, event_id, reason or "")
        except MatrixRequestError as err:
            return error_response(nio().RoomRedactError, err)
        # the redaction's own event id isn't known to the backend
        return nio().RoomRedactResponse("", room_id)

    async def room_typing(self, room_id: str, typing_state: bool = True, timeout: int = 30000) -> Any:
        await self.backend.typing(room_id, typing_state, timeout)
        return nio().RoomTypingResponse()

    async def room_resolve_alias(self, room_alias: str) -> Any:
        room_id: str | None = await self.backend.resolve_alias(room_alias)
        if room_id is None:
            return nio().RoomResolveAliasError(f"No room for {room_alias}")
        return nio().RoomResolveAliasResponse(room_alias, room_id, [])

    async def join(self, room_id: str) -> Any:
        try:
            await self.backend.join(room_id)
        except MatrixRequestError as err:
            return error_response(nio().JoinError, err)
        return nio().JoinResponse(room_id)

    async def room_leave(self, room_id: str) -> Any:
        if await self.backend.leave(room_id):
            return nio().RoomLeaveResponse()
        return nio().RoomLeaveError(f"Could not leave {room_id}")

    async def room_forget(self, room_id: str) -> Any:
        try:
            await self.backend.forget(room_id)
        except MatrixRequestError as err:
            return error_response(nio().RoomForgetError, err)
        return nio().RoomForgetResponse(room_id)

    async def upload(
        self,
        data_provider: Any,
        content_type: str = "application/octet-stream",
        filename: str | None = None,
        encrypt: bool = False,
        monitor=None,
        filesize=None,
    ) -> tuple[Any, dict | None]:
        data: Any = data_provider
        if hasattr(data, "read"):
            data = data.read()
            if hasattr(data, "__await__"):
                data = await data
        if isinstance(data, str):
            data = data.encode()
        if not isinstance(data, (bytes, bytearray)):
            return nio().UploadError("the compatibility layer only uploads bytes and files"), None
        try:
            uri, keys = await self.backend.upload(bytes(data), content_type, filename or "file", encrypt)
        except MatrixRequestError as err:
            return error_response(nio().UploadError, err), None
        return nio().UploadResponse(uri), keys

    def __getattr__(self, name: str) -> Any:
        native: Any = getattr(self.backend, "client", None)
        if native is None or name.startswith("__"):
            raise AttributeError(f"AsyncClient.{name}: the compatibility layer doesn't offer it")
        warn_native(self.plugin_name, f"AsyncClient.{name}")
        return getattr(native, name)

    def __repr__(self) -> str:
        return f"CompatClient({self.backend.user_id!r})"
