"""
Helpers for sending of the old plugin interface, deprecated with it: they take the client plugins of the old interface get
(core/compat/client.py) and send through the backend, with the content built by core/messages.py. Plugins of the new
interface `smith_api` send through their contexts.
"""

import logging
from typing import Any

from core import events, messages
from core.backend import Backend
from core.compat.client import error_response, nio

# moved to core.messages, imported here for plugins of the old interface using them
from core.messages import HTML_TAGS, NO_LINK_PREVIEWS, USER_LINK, MLStripper, expandable_body, mentions, strip_tags  # noqa: F401
from smith_api.errors import MatrixRequestError

logger = logging.getLogger(__name__)


def backend_of(client: Any) -> Backend:
    """The backend of the client plugins of the old interface get"""

    backend: Backend | None = getattr(client, "backend", None)
    if backend is None:
        raise TypeError(f"core.chat_functions takes the client plugins get, not {type(client).__name__}")
    return backend


def source_of(event: Any) -> dict:
    """The JSON of an event of matrix-nio or its stand-in, with its id, sender and timestamp"""
    return dict(event.source) | {"event_id": event.event_id, "sender": event.sender, "origin_server_ts": event.server_timestamp}


async def room_send(client: Any, room_id: str, message_type: str, content: dict, tx_id: str | None = None, ignore_unverified_devices: bool = False) -> Any:
    """
    Send an event, trying again as long as the homeserver rate-limits it, see Backend.send()
    :return: RoomSendResponse, or RoomSendError if it couldn't be sent
    """

    return await client.room_send(room_id, message_type, content, tx_id, ignore_unverified_devices)


async def send_text_to_room(
    client: Any,
    room_id: str,
    message: str,
    notice: bool = True,
    markdown_convert: bool = True,
    link_previews: bool = True,
    mention_room: bool = False,
    msgtype: str = "",
    mention_users: bool = True,
) -> Any:
    """
    Send text to a room, see core.messages.text_content()
    :return: RoomSendResponse, or RoomSendError if it couldn't be sent
    """

    content: dict = await messages.in_background(messages.text_content, message, notice, markdown_convert, link_previews, mention_room, msgtype, mention_users)
    return await client.room_send(room_id, "m.room.message", content)


async def redact_event(client: Any, room_id: str, event_id: str, reason: str = "", log_forbidden: bool = True) -> Any:
    """
    Redact an event, trying again as long as the homeserver rate-limits it. Failures are logged
    :param log_forbidden: False if the caller logs it when the bot isn't allowed to redact the event (M_FORBIDDEN)
    :return: RoomRedactResponse if the event has been redacted, RoomRedactError otherwise
    """

    try:
        await backend_of(client).redact(room_id, event_id, reason, log_forbidden=log_forbidden)
    except MatrixRequestError as err:
        return error_response(nio().RoomRedactError, err)
    return nio().RoomRedactResponse("", room_id)


async def send_reaction(client: Any, room_id: str, event_id: str, reaction: str) -> str | None:
    """
    React to an event
    :return: the event id of the reaction, None if it couldn't be sent
    """

    try:
        return await messages.send_reaction(backend_of(client), room_id, event_id, reaction)
    except MatrixRequestError:
        return None


async def get_latest_content(client: Any, room_id: str, original_event: Any) -> dict:
    """
    The current content of a message, taking its edits into account, see core.messages.latest_content()
    :param original_event: the original, unedited message, decrypted
    """

    return await messages.latest_content(backend_of(client), room_id, source_of(original_event))


def is_replacement(event: Any) -> bool:
    """Whether an event, decrypted if it was encrypted, replaces (edits) an earlier one"""
    return events.is_replacement(event.source)


def get_new_content(event: Any) -> dict:
    """The edited message's new content of an edit, empty if the event isn't an edit"""
    return events.new_content(event.source)


def get_replaced_event_id(event: Any) -> str | None:
    """The id of the message an edit replaces, also for edits of edits, None if the event isn't an edit"""
    return events.replaced_event_id(event.source)


async def send_replace(
    client: Any,
    room_id: str,
    event_id: str,
    message: str,
    message_type: str = "m.text",
    link_previews: bool = True,
    mention_room: bool = False,
    mention_users: bool = True,
) -> Any:
    """
    Edit a message of the bot, if its text changes, see core.messages.edit_text()
    :return: RoomSendResponse of the edit, RoomSendError if it couldn't be sent, None if the message hasn't been edited
    """

    try:
        edit_id: str | None = await messages.edit_text(backend_of(client), room_id, event_id, message, message_type, link_previews, mention_room, mention_users)
    except MatrixRequestError as err:
        return error_response(nio().RoomSendError, err)
    return nio().RoomSendResponse(edit_id, room_id) if edit_id else None


async def send_image(client: Any, room_id: str, image: Any, caption: str = "", markdown_convert: bool = True, link_previews: bool = True) -> Any:
    """
    Upload an image and send it, see core.messages.send_image()
    :return: RoomSendResponse, None if it couldn't be uploaded or sent
    """

    try:
        return nio().RoomSendResponse(await messages.send_image(backend_of(client), room_id, image, caption, markdown_convert, link_previews), room_id)
    except MatrixRequestError as err:
        logger.warning(f"Failed to send an image to {room_id}: {err}")
        return None
