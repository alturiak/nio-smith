"""
The content of the bot's messages (Markdown converted to HTML, mentions, link previews, edits, images) and sending them
through the backend (core/backend.py), whichever client it uses.
"""

import asyncio
import io
import logging
import re
import uuid
from collections.abc import Callable
from html.parser import HTMLParser
from io import StringIO
from typing import Any, TypeVar
from urllib.parse import unquote

from markdown_it import MarkdownIt

from core import blurhash, events
from core.backend import Backend
from smith_api.errors import MatrixRequestError

logger = logging.getLogger(__name__)

T = TypeVar("T")

MARKDOWN: MarkdownIt = MarkdownIt("commonmark")
# Users decide about parts of the bot's messages, and a crafted text mustn't keep the bot busy: longer texts are sent as they
# are, instead of converting them from Markdown
MAX_MARKDOWN_LENGTH: int = 10_000
# longer texts are converted in the background (in_background()), shorter ones take 0.1s at most
MAX_BLOCKING_LENGTH: int = 1000

# the key of a message's content under which plugins attach JSON values to the bot's messages, by plugin name, e.g. the item
# a message shows for commands replying to it (smith_api: send(ref=), Message.ref)
REF_KEY: str = "rocks.pack.nio_smith.ref"

# tags removed from the plain-text body of messages, anything else in angle brackets is kept as text, e.g. placeholders like
# `help <pluginname>` or nicks in quotes
# fmt: off
HTML_TAGS: set[str] = {
    "a", "b", "blockquote", "br", "caption", "code", "del", "details", "div", "em", "font", "h1", "h2", "h3", "h4", "h5", "h6",
    "hr", "i", "img", "li", "mx-reply", "ol", "p", "pre", "s", "span", "strike", "strong", "sub", "summary", "sup", "table",
    "tbody", "td", "th", "thead", "tr", "u", "ul",
}
# fmt: on

# an empty list of URLs to preview asks clients not to show any link previews (MSC4095, accepted, and its unstable prefix)
NO_LINK_PREVIEWS: dict = {"m.url_previews": [], "com.beeper.linkpreviews": []}

# links to users in the formatted body: matrix.to permalinks and matrix: URIs
USER_LINK: re.Pattern = re.compile(r'href="(?:https://matrix\.to/#/(?:@|%40)|matrix:u/)([^"?/]+)')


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


def strip_tags(text):
    s = MLStripper()
    s.feed(text)
    return s.get_data()


def mentions(formatted_body: str, room: bool = False, users: bool = True) -> dict:
    """
    The intentional mentions of a message (MSC3952, https://spec.matrix.org/latest/client-server-api/#user-and-room-mentions):
    the users linked in it, as plugins link users they mention, e.g. with User.link(). Clients only notify those,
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


def to_html(text: str) -> str:
    """
    :param text: Markdown
    :return: the HTML, ending with a line break, texts longer than MAX_MARKDOWN_LENGTH only with their line breaks. HTML is
             kept as it is
    """

    if len(text) > MAX_MARKDOWN_LENGTH:
        logger.warning(f"Not converting a text of {len(text)} characters from Markdown, the limit is {MAX_MARKDOWN_LENGTH}")
        return text if text.lstrip().startswith("<") else text.replace("\n", "<br>\n")
    result: str = MARKDOWN.render(text)
    return result if not result or result.endswith("\n") else result + "\n"


async def in_background(function: Callable[..., T], text: str, *args: Any) -> T:
    """Call a function converting a text, in a thread if it's long, so that the bot goes on with everything else meanwhile"""

    if len(text) + sum(len(arg) for arg in args if isinstance(arg, str)) <= MAX_BLOCKING_LENGTH:
        return function(text, *args)
    return await asyncio.to_thread(function, text, *args)


def expandable_body(header: str, body: str) -> str:
    """
    HTML of a message of which only a part is shown until it's expanded
    :param header: Markdown, always shown
    :param body: Markdown, only shown after expanding the message (at least on Element Web)
    :return: the HTML
    """

    return f"<details><summary>{to_html(header)}</summary><br>{to_html(body)}</details>"


def text_content(
    text: str,
    notice: bool = True,
    markdown: bool = True,
    link_previews: bool = True,
    mention_room: bool = False,
    msgtype: str = "",
    mention_users: bool = True,
    ref: dict | None = None,
) -> dict:
    """
    The content of a message
    :param text: Markdown, or HTML without markdown
    :param notice: send it as a notice (`m.notice`), which clients don't notify about
    :param markdown: convert the text from Markdown to HTML
    :param link_previews: whether clients may show previews of links in it
    :param mention_room: whether it mentions the whole room ("@room"), notifying all its members
    :param msgtype: a custom msgtype instead of `m.notice` or `m.text`, e.g. a chat effect. Clients which don't know it
                    show the body.
    :param mention_users: whether it mentions the users linked in it, notifying them
    :param ref: what plugins attach to it, by plugin name (REF_KEY)
    """

    formatted: str = to_html(text) if markdown else text
    content: dict = {
        "msgtype": msgtype or ("m.notice" if notice else "m.text"),
        "body": strip_tags(text),
        "format": "org.matrix.custom.html",
        "formatted_body": formatted,
        "m.mentions": mentions(formatted, mention_room, mention_users),
    }
    if not link_previews:
        content.update(NO_LINK_PREVIEWS)
    if ref:
        content[REF_KEY] = ref
    return content


def replacement_content(
    event_id: str,
    text: str,
    message_type: str,
    link_previews: bool,
    mention_room: bool,
    mention_users: bool,
    current_content: dict,
    ref: dict | None = None,
) -> dict | None:
    """
    The content of an edit of a message
    :param event_id: the edited message
    :param text: its new text, Markdown
    :param message_type: its msgtype, e.g. `m.notice`
    :param current_content: its current content, taking earlier edits into account
    :param ref: what plugins attach to it, by plugin name, replacing the current values of these plugins (REF_KEY)
    :return: the content, None if the text, HTML and what plugins attach wouldn't change
    """

    replacement: dict = {
        "msgtype": message_type,
        "format": "org.matrix.custom.html",
        "body": strip_tags(text),
        "formatted_body": to_html(text),
    }
    # the new content replaces the original one: what plugins attached is kept
    current_ref: Any = current_content.get(REF_KEY)
    new_ref: dict = (current_ref if isinstance(current_ref, dict) else {}) | (ref or {})
    if new_ref:
        replacement[REF_KEY] = new_ref
    if (
        replacement["body"] == current_content.get("body")
        and replacement["formatted_body"] == current_content.get("formatted_body")
        and replacement.get(REF_KEY) == current_content.get(REF_KEY)
    ):
        return None
    replacement["m.mentions"] = mentions(replacement["formatted_body"], mention_room, mention_users)
    # the fallback for clients that don't support edits is marked with "* "
    content: dict = {
        "m.new_content": replacement,
        "m.relates_to": {"rel_type": events.REPLACEMENT, "event_id": event_id},
        "msgtype": message_type,
        "format": "org.matrix.custom.html",
        "body": f"* {replacement['body']}",
        "formatted_body": f"* {replacement['formatted_body']}",
    }
    if not link_previews:
        # the new content replaces the original one, including whether links are previewed
        replacement.update(NO_LINK_PREVIEWS)
        content.update(NO_LINK_PREVIEWS)
    # the edit itself only mentions those not mentioned before, so that they aren't notified again
    before: dict = current_content.get("m.mentions") or {}
    new_mentions: dict = {}
    if added := [user_id for user_id in replacement["m.mentions"].get("user_ids", []) if user_id not in before.get("user_ids", [])]:
        new_mentions["user_ids"] = added
    if mention_room and not before.get("room"):
        new_mentions["room"] = True
    content["m.mentions"] = new_mentions
    return content


async def send_text(
    backend: Backend,
    room_id: str,
    text: str,
    notice: bool = True,
    markdown: bool = True,
    link_previews: bool = True,
    mention_room: bool = False,
    msgtype: str = "",
    mention_users: bool = True,
    ref: dict | None = None,
) -> str:
    """
    Send a message, see text_content()
    :return: its event id
    :raises MatrixRequestError: if it couldn't be sent
    """

    content: dict = await in_background(text_content, text, notice, markdown, link_previews, mention_room, msgtype, mention_users, ref)
    return await backend.send(room_id, "m.room.message", content)


async def send_reaction(backend: Backend, room_id: str, event_id: str, key: str) -> str:
    """
    React to an event
    :return: the event id of the reaction
    :raises MatrixRequestError: if it couldn't be sent
    """

    return await backend.send(room_id, "m.reaction", {"m.relates_to": {"event_id": event_id, "rel_type": "m.annotation", "key": key}})


async def latest_content(backend: Backend, room_id: str, original: dict) -> dict:
    """
    The current content of a message, taking its edits into account. The server returns the original event even if it has
    been edited, so the edits have to be requested separately
    :param original: the original message, decrypted
    :return: the content of the most recent edit by its sender, the original content if there is none or the edits couldn't
             be requested, empty if the latest edit couldn't be decrypted
    """

    try:
        async for edit in backend.replacements(room_id, original["event_id"]):
            # only edits by the sender of the original event are valid
            if edit.get("sender") != original.get("sender"):
                continue
            if edit.get("type") == "m.room.encrypted":
                logger.warning(f"Could not decrypt edit {edit.get('event_id')} of {original['event_id']}")
                # we don't know the current content
                return {}
            # redacted edits don't have any new content
            if replaced := events.content(edit).get("m.new_content"):
                return replaced
    except MatrixRequestError as err:
        logger.warning(f"Could not retrieve edits of {original['event_id']}: {err}")
    return events.content(original)


async def edit_text(
    backend: Backend,
    room_id: str,
    event_id: str,
    text: str,
    message_type: str = "m.text",
    link_previews: bool = True,
    mention_room: bool = False,
    mention_users: bool = True,
    ref: dict | None = None,
) -> str | None:
    """
    Edit a message of the bot, if its text changes: gets the message and its latest edit first to compare the current
    content with the new one
    :param event_id: the original message
    :param text: its new text, Markdown
    :param ref: what plugins attach to it, by plugin name, see replacement_content()
    :return: the event id of the edit, None if the message hasn't been edited, as it wouldn't change or couldn't be fetched
    :raises MatrixRequestError: if the edit couldn't be sent
    """

    original: dict | None = await backend.get_event(room_id, event_id)
    if not original or not events.content(original):
        return None
    current: dict = await latest_content(backend, room_id, original)
    content: dict | None = await in_background(
        lambda new: replacement_content(event_id, new, message_type, link_previews, mention_room, mention_users, current, ref), text
    )
    if content is None:
        return None
    return await backend.send(room_id, "m.room.message", content)


def encode_image(image: Any) -> tuple[bytes, str, str]:
    """
    An image as a file, keeping the format of a fetched JPEG to avoid making it larger or worse
    :param image: a `PIL.Image.Image`
    :return: its bytes, its extension and its mime type
    :raises OSError, ValueError: if it couldn't be encoded
    """

    if image.format == "JPEG":
        extension, mime_type, save_options = "jpg", "image/jpeg", {"format": "JPEG", "quality": "keep"}
    else:
        extension, mime_type, save_options = "png", "image/png", {"format": "PNG"}
    buffer = io.BytesIO()
    image.save(buffer, **save_options)
    return buffer.getvalue(), extension, mime_type


async def send_image(backend: Backend, room_id: str, image: Any, caption: str = "", markdown: bool = True, link_previews: bool = True) -> str:
    """
    Upload an image and send it. In an encrypted room, it's uploaded encrypted and the event carries the key to decrypt it:
    the homeserver must not see the image the event itself is encrypted for. A room the bot hasn't synced yet may be
    encrypted
    :param image: a `PIL.Image.Image`
    :param caption: shown with the image, Markdown, or HTML without markdown
    :param link_previews: whether clients may show previews of links in the caption
    :return: the event id
    :raises MatrixRequestError: if it couldn't be encoded, uploaded or sent
    """

    try:
        data, extension, mime_type = await asyncio.to_thread(encode_image, image)
    except (OSError, ValueError) as err:
        raise MatrixRequestError(f"Could not encode an image for {room_id}: {err}") from err
    filename: str = f"{uuid.uuid4().hex}.{extension}"
    room = backend.room(room_id)
    encrypt: bool = room is None or room.encrypted
    image_hash: str = await asyncio.to_thread(blurhash.encode, image, x_components=4, y_components=3)
    uri, keys = await backend.upload(data, mime_type, filename, encrypt)

    width, height = image.size
    content: dict = {
        "body": filename,
        "info": {"size": len(data), "mimetype": mime_type, "w": width, "h": height, "xyz.amorgan.blurhash": image_hash},
        "msgtype": "m.image",
        "m.mentions": {},
    }
    if keys is not None:
        content["file"] = {"url": uri, **keys}
    else:
        content["url"] = uri
    if caption:
        # a body differing from the filename is the caption (Matrix 1.10)
        content.update(
            {
                "filename": filename,
                "body": strip_tags(caption),
                "format": "org.matrix.custom.html",
                "formatted_body": await in_background(to_html, caption) if markdown else caption,
            }
        )
        content["m.mentions"] = mentions(content["formatted_body"])
        if not link_previews:
            content.update(NO_LINK_PREVIEWS)
    return await backend.send(room_id, "m.room.message", content)
