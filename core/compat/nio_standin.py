"""
A stand-in for matrix-nio, registered as `nio` when matrix-nio isn't installed, e.g. with the Rust client: offers the names
plugins of the old interface import from it, with the constructors and attributes of matrix-nio's classes they use. The
compatibility layer (core/compat/client.py) builds its responses, rooms and events from whichever of the two is loaded, so
`isinstance()` checks of plugins keep working. A name it doesn't offer makes a plugin importing it fail to load, with a
message naming it (core/pluginloader.py).
"""

import time
from dataclasses import dataclass, field
from typing import Any

# the stand-in's version, telling it apart from matrix-nio
__version__ = "0+smith-compat"
STANDIN: bool = True


# responses


class Response:
    """A response of the homeserver"""

    def __init__(self, *args: Any, **kwargs: Any):
        self.uuid: str = ""
        self.start_time: float | None = None
        self.end_time: float | None = time.time()
        self.timeout: int = 0
        self.transport_response: Any = None


class ErrorResponse(Response):
    def __init__(self, message: str, status_code: str | None = None, retry_after_ms: int | None = None, soft_logout: bool = False, **kwargs: Any):
        super().__init__()
        self.message: str = message
        self.status_code: str | None = status_code
        self.retry_after_ms: int | None = retry_after_ms
        self.soft_logout: bool = soft_logout
        for name, value in kwargs.items():
            setattr(self, name, value)

    def __str__(self) -> str:
        code: str = f"{self.status_code} " if self.status_code else ""
        return f"{type(self).__name__}: {code}{self.message}"


@dataclass
class RoomMember:
    user_id: str
    display_name: str | None
    avatar_url: str | None


@dataclass
class RoomSendResponse(Response):
    event_id: str
    room_id: str

    def __post_init__(self):
        Response.__init__(self)


class RoomSendError(ErrorResponse):
    pass


@dataclass
class RoomRedactResponse(Response):
    event_id: str
    room_id: str

    def __post_init__(self):
        Response.__init__(self)


class RoomRedactError(ErrorResponse):
    pass


class RoomGetEventResponse(Response):
    def __init__(self):
        super().__init__()
        self.event: Any = None


class RoomGetEventError(ErrorResponse):
    pass


@dataclass
class JoinedMembersResponse(Response):
    members: list[RoomMember]
    room_id: str

    def __post_init__(self):
        Response.__init__(self)


class JoinedMembersError(ErrorResponse):
    pass


@dataclass
class ProfileGetResponse(Response):
    displayname: str | None = None
    avatar_url: str | None = None
    other_info: dict = field(default_factory=dict)

    def __post_init__(self):
        Response.__init__(self)


class ProfileGetError(ErrorResponse):
    pass


@dataclass
class RoomGetStateResponse(Response):
    events: list[dict]
    room_id: str

    def __post_init__(self):
        Response.__init__(self)


class RoomGetStateError(ErrorResponse):
    pass


@dataclass
class RoomResolveAliasResponse(Response):
    room_alias: str
    room_id: str
    servers: list[str] = field(default_factory=list)

    def __post_init__(self):
        Response.__init__(self)


class RoomResolveAliasError(ErrorResponse):
    pass


@dataclass
class JoinResponse(Response):
    room_id: str

    def __post_init__(self):
        Response.__init__(self)


class JoinError(ErrorResponse):
    pass


class RoomLeaveResponse(Response):
    pass


class RoomLeaveError(ErrorResponse):
    pass


@dataclass
class RoomForgetResponse(Response):
    room_id: str

    def __post_init__(self):
        Response.__init__(self)


class RoomForgetError(ErrorResponse):
    pass


class RoomTypingResponse(Response):
    pass


class RoomTypingError(ErrorResponse):
    pass


@dataclass
class UploadResponse(Response):
    content_uri: str

    def __post_init__(self):
        Response.__init__(self)


class UploadError(ErrorResponse):
    pass


class SendRetryError(Exception):
    pass


class LocalProtocolError(Exception):
    pass


# events


class Event:
    """A room event, built from its JSON"""

    def __init__(self, source: dict):
        self.source: dict = source
        self.event_id: str = source.get("event_id", "")
        self.sender: str = source.get("sender", "")
        self.server_timestamp: int = source.get("origin_server_ts", 0)
        self.decrypted: bool = False
        self.verified: bool = False
        self.sender_key: str | None = None
        self.session_id: str | None = None
        self.transaction_id: str | None = (source.get("unsigned") or {}).get("transaction_id")
        self.room_id: str | None = source.get("room_id")

    @property
    def flattened(self) -> dict:
        return self.source

    @classmethod
    def parse_event(cls, event_dict: dict) -> "Event":
        """The event as an instance of the class matching its type, like matrix-nio's"""

        event_type: Any = event_dict.get("type")
        content: dict = event_dict.get("content") or {}
        if event_type == "m.room.message":
            return MESSAGE_TYPES.get(content.get("msgtype"), RoomMessageUnknown)(event_dict)
        if event_type == "m.reaction":
            relation: dict = content.get("m.relates_to") or {}
            if relation.get("rel_type") == "m.annotation":
                return ReactionEvent(event_dict)
        return UnknownEvent(event_dict)

    parse_decrypted_event = parse_event

    def __repr__(self) -> str:
        return f"{type(self).__name__}(event_id={self.event_id!r}, sender={self.sender!r})"


class RoomMessage(Event):
    pass


class RoomMessageFormatted(RoomMessage):
    def __init__(self, source: dict):
        super().__init__(source)
        content: dict = source.get("content") or {}
        self.body: str = content.get("body", "")
        self.format: str | None = content.get("format")
        self.formatted_body: str | None = content.get("formatted_body") if self.format == "org.matrix.custom.html" else None


class RoomMessageText(RoomMessageFormatted):
    pass


class RoomMessageNotice(RoomMessageFormatted):
    pass


class RoomMessageEmote(RoomMessageFormatted):
    pass


class RoomMessageMedia(RoomMessage):
    def __init__(self, source: dict):
        super().__init__(source)
        content: dict = source.get("content") or {}
        self.body: str = content.get("body", "")
        self.url: str | None = content.get("url")


class RoomMessageImage(RoomMessageMedia):
    pass


class RoomMessageUnknown(RoomMessage):
    def __init__(self, source: dict):
        super().__init__(source)
        self.content: dict = source.get("content") or {}
        self.msgtype: str | None = self.content.get("msgtype")


class ReactionEvent(Event):
    def __init__(self, source: dict):
        super().__init__(source)
        relation: dict = (source.get("content") or {}).get("m.relates_to") or {}
        self.reacts_to: str = relation.get("event_id", "")
        self.key: str = relation.get("key", "")


class UnknownEvent(Event):
    def __init__(self, source: dict):
        super().__init__(source)
        self.type: str = source.get("type", "")


MESSAGE_TYPES: dict[str, type[RoomMessage]] = {
    "m.text": RoomMessageText,
    "m.notice": RoomMessageNotice,
    "m.emote": RoomMessageEmote,
    "m.image": RoomMessageImage,
}


def __getattr__(name: str) -> Any:
    # the client and its rooms are the compatibility layer's own, imported late, as it imports this module
    if name in ("AsyncClient", "MatrixRoom"):
        from core.compat import client

        return client.CompatClient if name == "AsyncClient" else client.CompatRoom
    raise AttributeError(f"module 'nio' (the compatibility layer's stand-in for matrix-nio) has no attribute {name!r}")
