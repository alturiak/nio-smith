"""
Sending on matrix-nio, behind the nio backend (core/nio_backend.py): retries while the homeserver rate-limits events,
encrypted reactions, and refusing to send unencrypted events to encrypted rooms.
"""

import asyncio
import json
import logging
import uuid
from asyncio import sleep
from collections.abc import Awaitable

from nio import AsyncClient, ErrorResponse, MatrixRoom, RoomRedactResponse, RoomSendError, RoomSendResponse
from nio.api import Api

from core.membership import with_retries
from core.messages import text_content

logger = logging.getLogger(__name__)

# retries of an event as long as the homeserver rate-limits it. Events are sent one after another, so they don't compete
# for the slots the homeserver allows, and a retry usually succeeds, unless the bot is sending a lot (e.g. leaving rooms,
# which counts as a message, or other clients of the bot's account)
SEND_RATELIMIT_RETRIES: int = 10
# retries of an event after other errors
SEND_ERROR_RETRIES: int = 3


def cannot_encrypt(client: AsyncClient, room_id: str) -> bool:
    """
    Without encryption, matrix-nio sends events to encrypted rooms in plain text, which the homeservers of all members
    can read. That must not happen, e.g. if a plugin posts confidential data.
    :param client: (nio.AsyncClient) The client to communicate to matrix with
    :param room_id: (str) The room an event is to be sent to
    :return: True, if the room is encrypted, or may be, and the bot can't encrypt events
    """

    if client.olm:
        return False
    room = client.rooms.get(room_id)
    # without encryption, the bot can't know whether a room it hasn't synced yet is encrypted
    return room is None or room.encrypted


async def send_encrypted_reaction(
    client: AsyncClient, room: MatrixRoom, content: dict, tx_id: str, ignore_unverified_devices: bool
) -> RoomSendResponse | RoomSendError:
    """
    Send a reaction encrypted, as clients like Element do and expect: matrix-nio's room_send() sends reactions unencrypted
    even to encrypted rooms. Prepares the room key like room_send() does, relying on matrix-nio internals.
    :param room: an encrypted room
    :param tx_id: the transaction id
    :return:
    """

    if not room.members_synced:
        await client.joined_members(room.room_id)
        if client.should_query_keys:
            await client.keys_query()
    if client.olm.should_share_group_session(room.room_id):
        sharing: asyncio.Event | None = client.sharing_session.get(room.room_id)
        if sharing is not None:
            await sharing.wait()
        else:
            await client.share_group_session(room.room_id, ignore_unverified_devices=ignore_unverified_devices)
    event_type, encrypted = client.encrypt(room.room_id, "m.reaction", content)
    method, path, data = Api.room_send(client.access_token, room.room_id, event_type, encrypted, tx_id)
    return await client._send(RoomSendResponse, method, path, data, (room.room_id,))


async def room_send(
    client: AsyncClient, room_id: str, message_type: str, content: dict, tx_id: str | None = None, ignore_unverified_devices: bool = False
) -> RoomSendResponse | RoomSendError:
    """
    Wrapper for client.room_send which tries again if sending fails. Events are sent one after another, and as long as the
    homeserver rate-limits them, each waits as long as the homeserver asks (see core.membership.with_retries): retrying
    several events at the same time, they would use up each other's slots, and events would be lost if the bot is busy.
    :param client: (nio.AsyncClient) The client to communicate to matrix with
    :param room_id: (str) The room id of the room where the message should be sent to.
    :param message_type: (str) A string identifying the type of the message.
    :param content: (dict) A dictionary containing the content of the message.
    :param tx_id: (str) The transaction ID of this event used to uniquely identify this message.
    :param ignore_unverified_devices: (bool) If the room is encrypted and contains unverified devices, the devices can be marked as ignored here. Ignored
    devices will still receive encryption keys for messages but they won't be marked as verified.
    :return: RoomSendResponse, or RoomSendError if sending failed or the event would not have been encrypted
    """

    if cannot_encrypt(client, room_id):
        logger.warning(f"Not sending {message_type} to {room_id}: the room is encrypted or unknown, and encryption is disabled (matrix.enable_encryption)")
        return RoomSendError("the room is encrypted or unknown, and encryption is disabled", room_id=room_id)

    # the same transaction id for all attempts, so that the homeserver doesn't post an event twice if a response got lost
    tx_id = tx_id or str(uuid.uuid4())
    description: str = f"send {message_type} to {room_id}"

    def send() -> Awaitable[RoomSendResponse | RoomSendError]:
        room: MatrixRoom | None = client.rooms.get(room_id)
        if message_type == "m.reaction" and client.olm and room is not None and room.encrypted:
            return send_encrypted_reaction(client, room, content, tx_id, ignore_unverified_devices)
        return client.room_send(room_id, message_type, content, tx_id, ignore_unverified_devices)

    send_retries: int = 0
    send_response: RoomSendResponse | RoomSendError = await with_retries(send, description, "send", max_retries=SEND_RATELIMIT_RETRIES)
    while isinstance(send_response, RoomSendError):
        if send_response.status_code == "M_FORBIDDEN":
            # e.g. the power level is too low, which doesn't change by trying again
            logger.warning(f"Not allowed to send {message_type} to {room_id}: {send_response.message}")
            return send_response
        if send_response.status_code == "M_TOO_LARGE":
            # larger than the homeserver accepts (64KiB, including the encryption's overhead), which doesn't change either
            size: int = len(json.dumps(content).encode())
            logger.warning(f"Not sending {message_type} to {room_id}: the event is too large ({size} bytes of content). The event is lost!")
            return send_response
        if send_response.status_code == "M_LIMIT_EXCEEDED" or send_retries >= SEND_ERROR_RETRIES:
            break

        # unknown error, just try again after three seconds
        send_retries += 1
        logger.warning(f"Error sending {message_type} to {room_id}: {send_response}. Retrying in 3s (Retry: {send_retries}/{SEND_ERROR_RETRIES}).")
        await sleep(3)
        send_response = await with_retries(send, description, "send", max_retries=SEND_RATELIMIT_RETRIES)

    if isinstance(send_response, RoomSendError):
        logger.warning(f"Could not send {message_type} to {room_id}, giving up: {send_response}. The event is lost!")
    return send_response


async def redact_event(client: AsyncClient, room_id: str, event_id: str, reason: str = "", log_forbidden: bool = True) -> RoomRedactResponse | ErrorResponse:
    """
    Redact an event, trying again as long as the homeserver rate-limits it. Redactions count as messages, so they wait for
    the events being sent, like these wait for each other (see room_send). Failures are logged.
    :param client: (nio.AsyncClient) The client to communicate to matrix with
    :param room_id: the event's room
    :param event_id: the event to redact
    :param reason: optional reason for the redaction
    :param log_forbidden: False if the caller logs it when the bot isn't allowed to redact the event (M_FORBIDDEN)
    :return: the homeserver's response: RoomRedactResponse if the event has been redacted
    """

    response = await with_retries(lambda: client.room_redact(room_id, event_id, reason or None), f"redact {event_id} in {room_id}", "send")
    if not isinstance(response, RoomRedactResponse) and (log_forbidden or getattr(response, "status_code", None) != "M_FORBIDDEN"):
        logger.warning(f"Could not redact {event_id} in {room_id}: {response}")
    return response


async def send_text_to_room(client: AsyncClient, room_id: str, message: str, notice: bool = True) -> RoomSendResponse | RoomSendError:
    """Send text (Markdown) to a room, see core.messages.text_content()"""
    return await room_send(client, room_id, "m.room.message", text_content(message, notice=notice), ignore_unverified_devices=True)
