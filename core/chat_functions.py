import asyncio
import json
import logging
from collections.abc import Awaitable
import os
import re
from asyncio import sleep
from urllib.parse import unquote
from io import StringIO
from html.parser import HTMLParser

import aiofiles.os
from PIL import Image
import uuid

from nio import (
    SendRetryError,
    RoomSendResponse,
    Event,
    RoomGetEventResponse,
    RoomGetEventError,
    UploadResponse,
    UploadError,
    MatrixRoom,
    AsyncClient,
    RoomSendError,
    MegolmEvent,
    EncryptionError,
    RoomRedactResponse,
    ErrorResponse,
)
from nio.api import Api, RelationshipType
import commonmark

from core import blurhash
from core.membership import with_retries

logger = logging.getLogger(__name__)

# retries of an event as long as the homeserver rate-limits it. Events are sent one after another, so they don't compete
# for the slots the homeserver allows, and a retry usually succeeds, unless the bot is sending a lot (e.g. leaving rooms,
# which counts as a message, or other clients of the bot's account)
SEND_RATELIMIT_RETRIES: int = 10
# retries of an event after other errors
SEND_ERROR_RETRIES: int = 3


# tags removed from the plain-text body of messages, anything else in angle brackets is kept as text, e.g. placeholders like
# `help <pluginname>` or nicks in quotes
# fmt: off
HTML_TAGS: set[str] = {
    "a", "b", "blockquote", "br", "caption", "code", "del", "details", "div", "em", "font", "h1", "h2", "h3", "h4", "h5", "h6",
    "hr", "i", "img", "li", "mx-reply", "ol", "p", "pre", "s", "span", "strike", "strong", "sub", "summary", "sup", "table",
    "tbody", "td", "th", "thead", "tr", "u", "ul",
}
# fmt: on


class MLStripper(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = StringIO()

    def handle_data(self, d):
        self.text.write(d)

    def handle_starttag(self, tag, attrs):
        if tag not in HTML_TAGS:
            self.text.write(self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag not in HTML_TAGS:
            self.text.write(f"</{tag}>")

    def get_data(self):
        return self.text.getvalue()


def strip_tags(html):
    s = MLStripper()
    s.feed(html)
    return s.get_data()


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


# an empty list of URLs to preview asks clients not to show any link previews (MSC4095, accepted, and its unstable prefix)
NO_LINK_PREVIEWS: dict = {"m.url_previews": [], "com.beeper.linkpreviews": []}


# links to users in the formatted body: matrix.to permalinks and matrix: URIs
USER_LINK: re.Pattern = re.compile(r'href="(?:https://matrix\.to/#/(?:@|%40)|matrix:u/)([^"?/]+)')


def mentions(formatted_body: str, room: bool = False, users: bool = True) -> dict:
    """
    The intentional mentions of a message (MSC3952, https://spec.matrix.org/latest/client-server-api/#user-and-room-mentions):
    the users linked in it, as plugins link users they mention, e.g. with Plugin.link_user(). Clients only notify those,
    without them they'd search the body for display names and "@room" instead.
    :param formatted_body: the HTML of the message
    :param room: whether the message mentions the whole room, e.g. with "@room"
    :param users: whether the message mentions the users linked in it. Without, nobody is notified about the links.
    :return: the content of m.mentions
    """

    user_ids: list[str] = sorted({f"@{unquote(match)}" for match in USER_LINK.findall(formatted_body or "")}) if users else []
    result: dict = {"user_ids": user_ids} if user_ids else {}
    if room:
        result["room"] = True
    return result


def expandable_body(header: str, body: str) -> str:
    """
    HTML of a message of which only a part is shown until it's expanded
    :param header: Markdown, always shown
    :param body: Markdown, only shown after expanding the message (at least on Element Web)
    :return: the HTML
    """

    return f"<details><summary>{commonmark.commonmark(header)}</summary><br>{commonmark.commonmark(body)}</details>"


async def send_text_to_room(
    client: AsyncClient,
    room_id: str,
    message,
    notice=True,
    markdown_convert=True,
    link_previews=True,
    mention_room: bool = False,
    msgtype: str = "",
    mention_users: bool = True,
) -> RoomSendResponse | None:
    """
    Send text to a matrix room
    :param client: (nio.AsyncClient) The client to communicate to matrix with
    :param room_id: (str) The ID of the room to send the message to
    :param message: (str) The message content
    :param notice: (bool) Whether the message should be sent with an "m.notice" message type (will not ping users)
    :param markdown_convert: (bool) Whether to convert the message content to markdown.
                                    Defaults to true.
    :param link_previews: (bool) Whether clients may show previews of links in the message. Defaults to true.
    :param mention_room: (bool) Whether the message mentions the whole room ("@room"), notifying all its members
    :param msgtype: (str) a custom message type instead of m.notice or m.text, e.g. a chat effect. Clients which don't
                    know it show the body.
    :param mention_users: (bool) Whether the message mentions the users linked in it, notifying them. Defaults to true.
    """

    # Determine whether to ping room members or not
    msgtype = msgtype or ("m.notice" if notice else "m.text")

    if markdown_convert:
        formatted_message: str = commonmark.commonmark(message)
    else:
        formatted_message: str = message

    content = {
        "msgtype": msgtype,
        "body": strip_tags(message),
        "format": "org.matrix.custom.html",
        "formatted_body": formatted_message,
        "m.mentions": mentions(formatted_message, mention_room, mention_users),
    }
    if not link_previews:
        content.update(NO_LINK_PREVIEWS)

    response: RoomSendResponse

    try:
        response = await room_send(client, room_id, "m.room.message", content, ignore_unverified_devices=True)
        return response
    except SendRetryError:
        logger.exception(f"Unable to send message response to {room_id}")
        return None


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


async def send_reaction(client, room_id, event_id: str, reaction: str) -> str | None:
    """
    Send a reaction to a specific event
    :param client: (nio.AsyncClient) The client to communicate to matrix with
    :param room_id: (str) room_id to send the reaction to (is this actually being used?)
    :param event_id: (str) event_id to react to
    :param reaction: (str) the reaction to send
    :return: the event_id of the reaction, or None if it couldn't be sent
    """

    content = {
        "m.relates_to": {
            "event_id": event_id,
            "rel_type": "m.annotation",
            "key": reaction,
        }
    }

    response = await room_send(client, room_id, "m.reaction", content, ignore_unverified_devices=True)
    return response.event_id if isinstance(response, RoomSendResponse) else None


async def get_latest_content(client: AsyncClient, room_id: str, original_event: Event) -> dict:
    """
    Get the current content of a message, taking previous edits into account. The server returns the original event even
    if it has been edited, so the edits have to be requested separately.
    :param client: (nio.AsyncClient) The client to communicate to matrix with
    :param room_id: (str) room_id of the event
    :param original_event: the original, unedited event
    :return:    (dict) the content of the most recent edit,
                the content of the original event if there is no edit or the edits couldn't be retrieved
    """

    try:
        # edits are returned newest first
        async for event in client.room_get_event_relations(room_id, original_event.event_id, rel_type=RelationshipType.replacement):
            # only edits by the sender of the original event are valid
            if event.sender != original_event.sender:
                continue

            if isinstance(event, MegolmEvent):
                event.room_id = room_id
                try:
                    event = client.decrypt_event(event)
                except EncryptionError as err:
                    logger.warning(f"Could not decrypt edit {event.event_id} of {original_event.event_id}: {err}")
                    # we don't know the current content
                    return {}

            # redacted edits don't have any new content
            if new_content := event.source.get("content", {}).get("m.new_content"):
                return new_content

    except Exception as err:
        logger.warning(f"Could not retrieve edits of {original_event.event_id}: {err}")

    return original_event.source["content"]


def is_replacement(event: Event) -> bool:
    """
    :param event: a room event, decrypted if it was encrypted (matrix-nio copies the unencrypted m.relates_to to it)
    :return: True if the event replaces (edits) an earlier one, see
             https://spec.matrix.org/latest/client-server-api/#event-replacements
    """

    content: dict = event.source.get("content", {})
    relation: dict = content.get("m.relates_to") or {}
    return relation.get("rel_type") == RelationshipType.replacement.value and isinstance(content.get("m.new_content"), dict)


def get_new_content(event: Event) -> dict:
    """
    :param event: an edit, see is_replacement()
    :return: the edited message's new content, e.g. its "body" without the "* " of the fallback for clients without edit
             support, empty if the event isn't an edit
    """

    return event.source.get("content", {}).get("m.new_content") if is_replacement(event) else {}


def get_replaced_event_id(event: Event) -> str | None:
    """
    :param event: an edit, see is_replacement()
    :return: the id of the original message the edit replaces, also for edits of edits, None if the event isn't an edit
    """

    return event.source["content"]["m.relates_to"].get("event_id") if is_replacement(event) else None


async def send_replace(
    client,
    room_id: str,
    event_id: str,
    message: str,
    message_type: str = "m.text",
    link_previews: bool = True,
    mention_room: bool = False,
    mention_users: bool = True,
) -> str | None:
    """
    Send a replacement message (edit a previous message).
    Gets the event and its latest edit from the server first and compares the current content against the new content. Only if the content differs, will the
    m.replace event be sent
    :param message_type:
    :param client: (nio.AsyncClient) The client to communicate to matrix with
    :param room_id: (str) room_id to send the edit to
    :param event_id: (str) event_id to react to
    :param message: (str) the new message body
    :param link_previews: (bool) Whether clients may show previews of links in the new message. Defaults to true.
    :param mention_room: (bool) Whether the new message mentions the whole room ("@room")
    :param mention_users: (bool) Whether the new message mentions the users linked in it. Defaults to true.
    :return:    (str) the event-id of the new room-event, if the original event has been replaced or
                None, if the event has not been edited
    """

    try:
        original_response: RoomGetEventResponse | RoomGetEventError = await client.room_get_event(room_id, event_id)
        original_event: Event = original_response.event
        original_content = original_event.source["content"]
    except Exception:
        return None

    if isinstance(original_response, RoomGetEventResponse) and original_content != {}:

        replacement: dict = {
            "msgtype": message_type,
            "format": "org.matrix.custom.html",
            "body": strip_tags(message),
            "formatted_body": commonmark.commonmark(message),
        }
        replacement["m.mentions"] = mentions(replacement["formatted_body"], mention_room, mention_users)
        # the fallback for clients that don't support edits is marked with "* "
        new_content = {
            "m.new_content": replacement,
            "m.relates_to": {"rel_type": RelationshipType.replacement.value, "event_id": event_id},
            "msgtype": message_type,
            "format": "org.matrix.custom.html",
            "body": f"* {replacement['body']}",
            "formatted_body": f"* {replacement['formatted_body']}",
        }
        if not link_previews:
            # the new content replaces the original one, including whether links are previewed
            new_content["m.new_content"].update(NO_LINK_PREVIEWS)
            new_content.update(NO_LINK_PREVIEWS)

        # check if there are any differences in body or formatted_body before actually sending the m.replace-event
        current_content: dict = await get_latest_content(client, room_id, original_event)
        # the edit itself only mentions those not mentioned before, so that they aren't notified again
        before: dict = current_content.get("m.mentions") or {}
        new_mentions: dict = {}
        if added := [user_id for user_id in replacement["m.mentions"].get("user_ids", []) if user_id not in before.get("user_ids", [])]:
            new_mentions["user_ids"] = added
        if mention_room and not before.get("room"):
            new_mentions["room"] = True
        new_content["m.mentions"] = new_mentions
        if replacement["body"] != current_content.get("body") or replacement["formatted_body"] != current_content.get("formatted_body"):
            return await room_send(client, room_id, "m.room.message", new_content, ignore_unverified_devices=True)
        else:
            return None
    else:
        return None


async def send_image(
    client: AsyncClient, room_id: str, image: Image.Image, caption: str = "", markdown_convert: bool = True, link_previews: bool = True
) -> RoomSendResponse | RoomSendError | None:
    """
    Uploads the given Image-Object to the matrix-server and sends a new message including the image.
    :param client:
    :param room_id:
    :param image:
    :param caption: (str) optional caption shown with the image, in markdown
    :param markdown_convert: (bool) Whether to convert the caption from markdown, or if it's html already. Defaults to true.
    :param link_previews: (bool) Whether clients may show previews of links in the caption. Defaults to true.
    :return:    the homeserver's response to sending the event,
                None if saving or uploading the image failed
    """

    # without encryption, the image would be uploaded unencrypted before room_send() refuses to send the event
    if cannot_encrypt(client, room_id):
        logger.warning(f"Not sending an image to {room_id}: the room is encrypted or unknown, and encryption is disabled (matrix.enable_encryption)")
        return None

    # temporarily save the image to a file, keeping the format of a fetched JPEG to avoid making it larger or worse
    if image.format == "JPEG":
        extension, mime_type, save_options = "jpg", "image/jpeg", {"format": "JPEG", "quality": "keep"}
    else:
        extension, mime_type, save_options = "png", "image/png", {"format": "PNG"}
    temp_filename: str = f"{uuid.uuid4().hex}.{extension}"
    try:
        image.save(temp_filename, **save_options)
    except (OSError, ValueError):
        return None

    width, height = image.size  # image.size returns (width,height) tuple

    # first do an upload of image, then send URI of upload to room. In an encrypted room, the image is uploaded encrypted, the
    # event carries the key to decrypt it: the homeserver must not see the image the event itself is encrypted for. A room
    # the bot hasn't synced yet may be encrypted.
    room: MatrixRoom | None = client.rooms.get(room_id)
    encrypt: bool = room is None or room.encrypted
    file_stat = await aiofiles.os.stat(temp_filename)
    image_hash = await asyncio.to_thread(blurhash.encode, image, x_components=4, y_components=3)

    resp: UploadResponse | UploadError | None = None
    decryption_keys: dict | None = None
    try:
        async with aiofiles.open(temp_filename, "r+b") as f:
            resp, decryption_keys = await client.upload(
                f,
                content_type=mime_type,
                filename=os.path.basename(temp_filename),
                encrypt=encrypt,
                filesize=file_stat.st_size,
            )
    except OSError as err:
        logger.warning(f"Failed to upload image file {temp_filename}: {err}")
    try:
        os.remove(temp_filename)
    except OSError:
        logger.warning(f"Failed to remove temporary image file {temp_filename}")

    if isinstance(resp, UploadResponse):
        content = {
            "body": os.path.basename(temp_filename),
            "info": {
                "size": file_stat.st_size,
                "mimetype": mime_type,
                "w": width,  # width in pixel
                "h": height,  # height in pixel
                "xyz.amorgan.blurhash": image_hash,
            },
            "msgtype": "m.image",
            "m.mentions": {},
        }
        if encrypt:
            content["file"] = {"url": resp.content_uri, **decryption_keys}
        else:
            content["url"] = resp.content_uri
        if caption:
            # a body differing from the filename is the caption (Matrix 1.10)
            content.update(
                {
                    "filename": os.path.basename(temp_filename),
                    "body": strip_tags(caption),
                    "format": "org.matrix.custom.html",
                    "formatted_body": commonmark.commonmark(caption) if markdown_convert else caption,
                }
            )
            content["m.mentions"] = mentions(content["formatted_body"])
            if not link_previews:
                content.update(NO_LINK_PREVIEWS)

        try:
            return await room_send(client, room_id, message_type="m.room.message", content=content, ignore_unverified_devices=True)
        except Exception as err:
            logger.warning(f"Failed to send an image to {room_id}: {err}")
            return None
    else:
        logger.warning(f"Failed to upload an image for {room_id}: {resp}")
        return None
