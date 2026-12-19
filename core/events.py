"""
Events as JSON, converted to the types of `smith_api` at the boundary of the backend (core/backend.py), whichever client
received them.
"""

from typing import Any

from smith_api.types import Edit, Message, Reaction

# the relation of an edit, see https://spec.matrix.org/latest/client-server-api/#event-replacements
REPLACEMENT: str = "m.replace"


def content(source: dict) -> dict:
    """The content of an event, empty if it has none"""
    value: Any = source.get("content")
    return value if isinstance(value, dict) else {}


def is_replacement(source: dict) -> bool:
    """Whether an event, decrypted if it was encrypted, replaces (edits) an earlier one"""

    relation: Any = content(source).get("m.relates_to")
    return isinstance(relation, dict) and relation.get("rel_type") == REPLACEMENT and isinstance(content(source).get("m.new_content"), dict)


def new_content(source: dict) -> dict:
    """
    The edited message's new content of an edit, e.g. its `body` without the `* ` of the fallback for clients without edit
    support, empty if the event isn't an edit
    """

    return content(source)["m.new_content"] if is_replacement(source) else {}


def replaced_event_id(source: dict) -> str | None:
    """The id of the message an edit replaces, also for edits of edits, None if the event isn't an edit"""

    return content(source)["m.relates_to"].get("event_id") if is_replacement(source) else None


def formatted_body(message_content: dict) -> str | None:
    """The HTML of a message's content, None if it has none"""

    value: Any = message_content.get("formatted_body")
    return value if message_content.get("format") == "org.matrix.custom.html" and isinstance(value, str) else None


def message(room_id: str, source: dict) -> Message:
    """A message or notice"""

    body: Any = content(source).get("body")
    return Message(
        id=source["event_id"],
        room_id=room_id,
        sender=source["sender"],
        timestamp=source.get("origin_server_ts", 0),
        source=source,
        body=body if isinstance(body, str) else "",
        formatted_body=formatted_body(content(source)),
    )


def reaction(room_id: str, source: dict) -> Reaction | None:
    """A reaction, None if the event lacks the annotation it's made of"""

    relation: Any = content(source).get("m.relates_to")
    if not isinstance(relation, dict) or relation.get("rel_type") != "m.annotation" or not relation.get("event_id") or not relation.get("key"):
        return None
    return Reaction(
        id=source["event_id"],
        room_id=room_id,
        sender=source["sender"],
        timestamp=source.get("origin_server_ts", 0),
        source=source,
        key=relation["key"],
        relates_to=relation["event_id"],
    )


def edit(room_id: str, source: dict) -> Edit:
    """An edit, see is_replacement()"""

    return Edit(
        id=source["event_id"],
        room_id=room_id,
        sender=source["sender"],
        timestamp=source.get("origin_server_ts", 0),
        source=source,
        replaces=replaced_event_id(source) or "",
        new_content=new_content(source),
    )


def is_notice(message: Message) -> bool:
    return message.content.get("msgtype") == "m.notice"
