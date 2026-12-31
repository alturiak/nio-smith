import asyncio
import bisect
import contextlib
import datetime
import html
import json
import logging
import random
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from shlex import split
from typing import Any
from urllib.parse import quote as url_quote

from smith_api import CommandContext, Context, EventContext, Plugin, Reaction, Room, UpgradeContext, UserError

STORAGE_VERSION: int = 3
"""version of the format of the quotes in "store": plain JSON per room since version 3, jsonpickle objects of Quote before"""

NO_ROOM: str = ""
"""key of the quotes stored by earlier versions without a room, until they're moved to legacy_room"""

LISTED: int = 5
"""number of quotes quote_list and quote_search list with a line each"""

SNIPPET_LENGTH: int = 80
"""number of characters of a quote's line quote_list and quote_search show, and of a nickname in quote_stats"""

MAX_LINES: int = 100
"""most lines of a quote, and most shown of longer ones stored by earlier versions"""

MAX_CHARACTERS: int = 5000
"""most characters of a quote, nicknames included"""

MAX_BYTES: int = 62000
MAX_ENCRYPTED_BYTES: int = 46000
"""most bytes of a message: homeservers refuse events of more than 64 KiB, and encrypted ones take a third more"""

MAX_HISTORY: int = 10
"""most earlier versions kept per quote: they can be undone, but must not grow the data without bound"""

MAX_QUOTES_PER_USER: int = 1000
"""most quotes a user can have added, in all rooms together: a limit per room wouldn't help, as anyone can make rooms and accounts"""

MAX_TOTAL_CHARACTERS: int = 10_000_000
"""most characters of all quotes together, earlier versions included: they're all kept in memory"""

MAX_SEARCH_CHARACTERS: int = 500
"""most characters to search for: the time of a search grows with them and with the size of all quotes"""

CHARACTERS_PER_QUOTE: int = 200
"""what a quote counts in addition to its lines, towards MAX_TOTAL_CHARACTERS"""

CHARACTERS_PER_LINE: int = 50
"""what a line counts in addition to its texts, towards MAX_TOTAL_CHARACTERS: empty ones take memory, too"""

MAX_REACTION_LENGTH: int = 100
"""most characters of a reaction that's stored: custom pictures are the longest ones, with their address (mxc://)"""

MAX_DIFFERENT_REACTIONS: int = 50
"""most different emoji stored per quote, and as many texts and pictures: counted apart, so that these don't keep out emoji"""

MAX_REACTIONS_PER_USER: int = 10
"""most different reactions stored per quote and user, so that no one takes all of MAX_DIFFERENT_REACTIONS"""

MAX_REACTIONS_BY_USER: int = 2000
"""most reactions stored per user, to all quotes together, so that no one takes all of MAX_REACTION_CHARACTERS"""

MAX_REACTION_CHARACTERS: int = 3_000_000
"""most characters of all reactions together, see reaction_characters(): apart from those of the quotes, as anyone can react"""

MAX_REACTION_SECONDS: float = 10.0
"""most seconds per minute spent on reactions, further ones are left out: the plugin's commands wait meanwhile. Each one means
a request to the homeserver and copying all quotes, during which the whole bot waits"""

CHARACTERS_PER_REACTION: int = 50
"""what each user's reaction and each different reaction counts in addition to its text, towards MAX_REACTION_CHARACTERS"""

SYMBOL: str = (
    "(?:[\u00a9\u00ae\u203c\u2049\u2122\u2139\u2194-\u21aa\u231a-\u23ff\u24c2\u25aa-\u25fe\u2600-\u27bf\u2934\u2935\u2b05-\u2b55\u3030\u303d"
    "\u3297\u3299\U0001f000-\U0001f0ff\U0001f170\U0001f171\U0001f17e\U0001f17f\U0001f18e\U0001f191-\U0001f19a\U0001f201-\U0001f251"
    "\U0001f300-\U0001faff][\ufe0e\ufe0f]?[\U0001f3fb-\U0001f3ff]?)"
)
"""an emoji or a similar symbol, with a skin tone or without"""

EMOJI: re.Pattern[str] = re.compile(
    # up to four joined ones, e.g. a family; flags of countries and regions; numbers in a box
    f"{SYMBOL}(?:\u200d{SYMBOL}){{0,3}}"
    "|[\U0001f1e6-\U0001f1ff]{2}|\U0001f3f4[\U000e0030-\U000e0039\U000e0061-\U000e007a]{3,6}\U000e007f|[0-9#*][\ufe0e\ufe0f]?\u20e3"
)
"""a reaction which is a single emoji"""

# the logger of the plugin, as ctx.log, for the migration, which gets no context
logger = logging.getLogger("plugins.quote")

# the day it was last logged that there's no room for more quotes
full_logged: datetime.date | None = None

# the day it was last logged that there's no room for more reactions
reactions_full_logged: datetime.date | None = None

# the current minute, and the seconds reactions have taken in it
reactions_minute: int = 0
reactions_seconds: float = 0.0

# one search at a time: each one has a copy of all quotes in memory
search_lock: asyncio.Lock = asyncio.Lock()


@dataclass
class Config:
    """quote.yaml"""

    # the rooms the quotes may be changed in, all if empty
    manage_quote_rooms: list[str] = field(default_factory=list)
    # the room the quotes stored without a room by earlier versions are moved to
    legacy_room: str = ""


# data_version 2: the data of the old plugin interface, with the quotes stored by versions before STORAGE_VERSION 3 converted
plugin = Plugin(
    "quote",
    category="General",
    description="Store (more or less) funny quotes and access them randomly or by search term",
    config=Config,
    data_version=2,
)


def manage_rooms(config: Config) -> list[str]:
    return config.manage_quote_rooms


class QuoteLine:
    """
    A line of a quote as stored by versions before STORAGE_VERSION 3, as jsonpickle objects. Only kept so that jsonpickle
    can restore them to be converted by the migration from data version 1.
    """

    nick: str | None
    message: str
    message_type: str


class Quote:
    """
    A quote as stored by versions before STORAGE_VERSION 3, as jsonpickle objects. Only kept so that jsonpickle can restore
    them to be converted by the migration from data version 1. Quotes of version 0 and 1 only have their text, without lines.
    """

    id: str
    type: str
    text: str
    url: str
    date: float
    chan: str
    mxroom: str
    user: str
    mxuser: str
    version: int
    lines: list[QuoteLine]
    deleted: bool
    rank: int
    reactions: dict[str, int]
    members: list[str]


class TrackedQuote:
    """
    A posted quote as stored by versions before STORAGE_VERSION 3. Only kept so that jsonpickle can restore them, they're
    dropped when the quotes are converted.
    """

    event_id: str
    quote_id: str
    timestamp: float


class ParseError(Exception):
    """A quote's text which couldn't be parsed, with the message for the user"""


def escape(text: str) -> str:
    """
    Escape text for a quote's message, so that neither HTML nor markdown in it are rendered
    :param text: the text as stored
    :return: the text, to be converted with markdown
    """

    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]])", r"\\\1", text)


def short_line(text: str, length: int = SNIPPET_LENGTH) -> str:
    """:return: a text on a single line, with at most `length` characters"""

    text = " ".join(text.split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def shown_bytes(text: str) -> int:
    """
    :param text: a line of a message in Markdown
    :return: how many bytes it takes in the message at most, as homeservers count: it's sent as HTML and as plain text
    """

    parts: list[str] = [text.replace('"', "&quot;"), html.unescape(re.sub(r"<[^>]*>", "", text))]
    # 20: the line breaks
    return len(json.dumps(parts, ensure_ascii=False).encode(errors="replace")) + 20


def max_bytes(ctx: CommandContext) -> int:
    """:return: how many bytes the lines of a message to the room may take, leaving some for what else it consists of"""

    return (MAX_ENCRYPTED_BYTES if ctx.room.encrypted else MAX_BYTES) - 1000


def split_terms(text: str) -> list[str]:
    """
    Split search terms at spaces, keeping "quoted substrings" together
    :param text: the search terms
    :return: the single terms, split at spaces only if the quotes aren't balanced, e.g. by an apostrophe in "don't"
    """

    try:
        return split(text)
    except ValueError:
        return text.split()


def search_terms(words: tuple[str, ...]) -> list[str]:
    """
    :return: the terms to search for, each different one once, as first given
    :raises UserError: if they're too long
    """

    different: dict[str, str] = {}
    for term in split_terms(" ".join(words)):
        different.setdefault(term.lower(), term)
    terms: list[str] = list(different.values())
    characters: int = len(" ".join(terms))
    if characters > MAX_SEARCH_CHARACTERS:
        raise UserError(f"That's too much to search for: {characters} characters, at most {MAX_SEARCH_CHARACTERS} are possible.")
    return terms


def now() -> str:
    """
    :return: the current local time with its UTC offset, as stored
    """

    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def new_line(line_type: str, text: str, nick: str | None = None) -> dict:
    """
    :param line_type: "message", "action" or "annotation"
    :param text: the message, action or annotation
    :param nick: the nickname of who wrote the message or did the action, None for annotations
    :return: a line of a quote as stored: {"type", "text", "nick", "user_id"}, nick and user_id only if known
    """

    line: dict = {"type": line_type, "text": text}
    if nick is not None and line_type != "annotation":
        line["nick"] = nick
    return line


def parse_irc_text(text: str) -> list[dict]:
    """
    Split a quote in irc-style into its lines: "<nick> message", "* nick action" or "[annotation]", separated by line
    breaks or " | "
    :param text: the quote's text
    :return: the quote's lines
    """

    lines: list[dict] = []
    for line in re.split("\r\n?|\n| [|] ", text):
        words: list[str] = line.split(" ")
        if line == "":
            continue
        if line[0] == "*":
            lines.append(new_line("action", " ".join(words[2:]), nick=words[1] if len(words) > 1 else ""))
        elif re.match(r"^\[.*]$", line):
            lines.append(new_line("annotation", line[1:-1]))
        else:
            lines.append(new_line("message", " ".join(words[1:]), nick=words[0].replace("<", "").replace(">", "")))
    return lines


def command_text(ctx: CommandContext) -> str:
    """
    :return: the paragraph of the message containing the command, without the command prefix and the command's name, as
             given, with its line breaks
    """

    prefix: str = ctx.bot.command_prefix
    for paragraph in ctx.event.body.split("\n\n"):
        line: str = paragraph[len(prefix) :].lstrip() if paragraph.startswith(prefix) else ""
        if line and line.split()[1:] == ctx.args:
            # strip the command's name, followed by a space or the line break
            return re.sub(r"^\S+[ \t]*\n?", "", line, count=1)
    return " ".join(ctx.args)


def parse_quote(ctx: CommandContext, words: tuple[str, ...], quote_id: int | None = None) -> list[dict]:
    """
    Parse the text of a quote given to quote_add or quote_replace: in irc-style if it's a single line, otherwise in
    matrix-style, as copied from clients, with nickname and message on separate lines
    :param ctx:
    :param words: the quote's text, split at whitespace
    :param quote_id: the id of the quote to replace, which precedes the text
    :return: the quote's lines
    :raises ParseError: if the quote's text can't be parsed
    """

    text: str = command_text(ctx)
    if text.find("\n") == -1:
        return parse_irc_text(" ".join(words))

    # strip the id of the quote to replace, followed by a space or the line break
    if quote_id is not None:
        text = re.sub(r"^\S+[ \t]*\n?", "", text, count=1)
    lines: list[str] = text.rstrip().split("\n")
    index: int = 0
    quote_lines: list[dict] = []
    while index < len(lines):
        if re.match(r"^\[.*]$", lines[index]):
            quote_lines.append(new_line("annotation", lines[index][1:-1]))
            index += 1
        elif index + 1 < len(lines):
            quote_lines.append(new_line("message", lines[index + 1], nick=lines[index]))
            index += 2
        else:
            raise ParseError(f"Error: the nickname in line {index + 1} has no message, quote not {'replaced' if quote_id is not None else 'added'}")
    return quote_lines


def check_length(lines: list[dict]):
    """:raises UserError: if a quote is too long"""

    if len(lines) > MAX_LINES:
        raise UserError(f"That's too long for a quote: {len(lines)} lines, at most {MAX_LINES} are possible.")
    characters: int = sum(len(line.get("nick") or "") + len(line["text"]) for line in lines)
    if characters > MAX_CHARACTERS:
        raise UserError(f"That's too long for a quote: {characters} characters, at most {MAX_CHARACTERS} are possible.")


def line_characters(lines: list[dict]) -> int:
    """:return: how much the lines of a quote count towards MAX_TOTAL_CHARACTERS"""
    return sum(CHARACTERS_PER_LINE + sum(len(line.get(name) or "") for name in ("nick", "user_id", "text")) for line in lines)


def quote_characters(quote: dict) -> int:
    """:return: how much a quote counts towards MAX_TOTAL_CHARACTERS: its lines and all earlier versions kept"""
    versions: list[list[dict]] = [quote.get("lines") or []] + [entry.get("lines") or [] for entry in quote.get("history") or []]
    return CHARACTERS_PER_QUOTE + sum(line_characters(lines) for lines in versions)


def room_characters(room: dict) -> int:
    return sum(quote_characters(quote) for quote in (room.get("quotes") or {}).values())


def total_characters(store: dict) -> int:
    """:return: how much all quotes of all rooms count towards MAX_TOTAL_CHARACTERS"""
    return sum(room_characters(room) for room in store["rooms"].values())


def quotes_added_by(store: dict, user_id: str) -> int:
    """:return: the number of quotes the user has added and not deleted, in all rooms together"""
    return sum(
        1
        for room in store["rooms"].values()
        for quote in (room.get("quotes") or {}).values()
        if (quote.get("added") or {}).get("by") == user_id and "deleted" not in quote
    )


def keep_history(quote: dict, entry: dict) -> None:
    """Keep an earlier version of a quote, at most MAX_HISTORY of them, so the data can't grow without bound"""
    history: list[dict] = quote.setdefault("history", [])
    history.append(entry)
    del history[:-MAX_HISTORY]


def log_full(ctx: Context, store: dict) -> None:
    """Log at most once a day that there's no room for more quotes, naming the rooms with the most"""

    global full_logged
    if full_logged == datetime.date.today():
        return
    full_logged = datetime.date.today()
    largest: list[str] = sorted(store["rooms"], key=lambda room_id: room_characters(store["rooms"][room_id]), reverse=True)[:5]
    ctx.log.warning(
        f"quote: no more quotes are stored, all together have more than {MAX_TOTAL_CHARACTERS} characters. The rooms with the most: "
        + ", ".join(f"{room_id} ({room_characters(store['rooms'][room_id])})" for room_id in largest)
        + '. See "Limits" in the plugin\'s README'
    )


def check_size(ctx: CommandContext, store: dict, before: int) -> None:
    """
    To be called after a change, before it's stored
    :param before: how many characters all quotes together had before the change
    :raises UserError: if there are too many now. What's stored already is kept, and can be changed if it doesn't grow
    """

    if total_characters(store) > max(before, MAX_TOTAL_CHARACTERS):
        log_full(ctx, store)
        raise UserError("There's no room for more quotes in the bot's memory. Its admin finds more about it in the log.")


def check_amount(ctx: CommandContext, store: dict) -> None:
    """:raises UserError: if the user has added too many quotes"""

    added: int = quotes_added_by(store, ctx.sender.id)
    if added >= MAX_QUOTES_PER_USER:
        raise UserError(
            f"You have added {added} quotes in all rooms, at most {MAX_QUOTES_PER_USER} are possible. "
            f"A moderator can delete some with `{ctx.bot.command_prefix}quote_del`."
        )


async def identify_users(ctx: CommandContext, lines: list[dict]):
    """
    Store the user id of the members of the room whose display name matches a nickname of the quote, so that they're
    linked even after they've changed their display name
    :param ctx:
    :param lines: the quote's lines, changed in place
    """

    for line in lines:
        line.pop("user_id", None)
        if line.get("nick"):
            if member := await ctx.users.find(ctx.room.id, line["nick"]):
                line["user_id"] = member.id


def new_store() -> dict:
    return {"version": STORAGE_VERSION, "next_id": 1, "rooms": {}}


def new_room() -> dict:
    return {"settings": {}, "quotes": {}, "shared_with": []}


def sorted_ids(quote_ids) -> list[str]:
    return sorted(quote_ids, key=lambda quote_id: int(quote_id) if str(quote_id).isdigit() else 0)


async def read_store(ctx: Context) -> dict:
    """
    Read the quotes of all rooms
    :return: {"version": STORAGE_VERSION, "next_id": the id of the next quote, unique across rooms,
              "rooms": {room id: {"settings": {"nick_links": True, "nick_links_fuzzy": True}, only if turned on,
                                  "quotes": {id: quote}, "last": the id of the quote posted last in the room,
                                  "posted": [{"event_id", "quote", "at"}, newest first]: quotes posted before the
                                            messages carried their id (ref=), whose reactions still count; not added
                                            to anymore,
                                  "shared_with": [ids of the rooms which show the room's quotes]}}}
              A message posting a quote carries {"quote": its id}.
              A quote: {"lines": [line], "added": {"by", "at"}, "deleted": {"by", "at"}, "history": [{"by", "at", "lines"}],
                        "reactions": {emoji: [user id]}, "legacy": {"chan", "user", "rank", "reactions": {emoji: count}, "text"}},
                        all but lines and added only if there are any, see new_line() for the lines.
    """

    return await ctx.data.get("store") or new_store()


def kept_rooms(store: dict) -> dict:
    """
    :return: the store without the rooms which have no quotes, posted quotes, settings or shares
    """

    store["rooms"] = {room_id: room for room_id, room in store["rooms"].items() if any(room.values())}
    return store


async def store_store(ctx: Context, store: dict):
    await ctx.data.set("store", kept_rooms(store))


def get_room(store: dict, room_id: str) -> dict:
    """
    :return: the data of a room, added to the store if there's none yet
    """

    return store["rooms"].setdefault(room_id, new_room())


def move_room(store: dict, old_room_id: str, new_room_id: str):
    """
    Move the quotes of a room to another one, and the shares with it. Quote ids are unique across rooms, so they can't
    collide.
    """

    # rooms sharing their quotes with the old room share them with the new one, even if it has no data of its own
    for other in store["rooms"].values():
        if old_room_id in other.get("shared_with", []):
            other["shared_with"] = list(dict.fromkeys(new_room_id if shared == old_room_id else shared for shared in other["shared_with"]))
    old_room: dict | None = store["rooms"].pop(old_room_id, None)
    if not old_room:
        return
    room: dict = get_room(store, new_room_id)
    room["quotes"].update(old_room["quotes"])
    if posted := room.get("posted", []) + old_room.get("posted", []):
        room["posted"] = posted
    if old_room.get("last"):
        room.setdefault("last", old_room["last"])
    for name, value in old_room["settings"].items():
        room["settings"].setdefault(name, value)
    # a room doesn't share its quotes with itself, e.g. if the old room shared them with the new one
    shared_with: list[str] = room.get("shared_with", []) + old_room.get("shared_with", [])
    room["shared_with"] = [shared for shared in dict.fromkeys(shared_with) if shared != new_room_id]


def attribute(old: Any, name: str, default: Any = None) -> Any:
    """
    :return: an attribute of an object stored by an earlier version: restored by jsonpickle, or a dictionary if its class
             couldn't be imported
    """

    if isinstance(old, dict):
        return old.get(name, default)
    return getattr(old, name, default)


def legacy_lines(old: Any) -> list[dict]:
    """
    :return: the lines of a quote stored by an earlier version, parsed from its text before version 2
    """

    old_lines: list = attribute(old, "lines") or []
    if (attribute(old, "version") or 0) < 2 or not old_lines:
        # without the status of irc users, "<@op>" and "<+voice>", as earlier versions showed them
        return parse_irc_text((attribute(old, "text") or "").replace("<@", "<").replace("<+", "<"))
    return [new_line(attribute(line, "message_type") or "message", attribute(line, "message") or "", attribute(line, "nick")) for line in old_lines]


def legacy_quote(old: Any) -> dict:
    """
    Convert a quote stored by an earlier version. What only matters for the quotes added on irc is kept in "legacy".
    """

    date: float | None = attribute(old, "date")
    at: str | None = datetime.datetime.fromtimestamp(date).astimezone().isoformat(timespec="seconds") if date else None
    quote: dict = {"lines": legacy_lines(old), "added": {"by": attribute(old, "mxuser") or None, "at": at}}
    if attribute(old, "deleted"):
        quote["deleted"] = {"by": None, "at": None}
    legacy: dict = {
        "chan": attribute(old, "chan") or "",
        "user": attribute(old, "user") or "",
        "rank": attribute(old, "rank") or 0,
        "reactions": dict(attribute(old, "reactions") or {}),
        "text": (attribute(old, "text") or "") if (attribute(old, "version") or 0) < 2 else "",
    }
    legacy = {name: value for name, value in legacy.items() if value}
    if legacy:
        quote["legacy"] = legacy
    return quote


@plugin.migration(from_version=1)
def convert_legacy_quotes(data: dict) -> dict:
    """
    Data of the old plugin interface: convert the quotes stored by versions before STORAGE_VERSION 3 under "quotes",
    jsonpickle objects, to "store". Quotes without a room are kept apart until legacy_room is configured, those of rooms
    upgraded since are moved when the plugin starts.
    """

    store: dict = data.get("store") or new_store()
    legacy: dict = data.get("quotes") or {}
    if legacy:
        settings: dict = {name: True for name in ("nick_links", "nick_links_fuzzy") if data.get(name)}
        used: set[str] = {quote_id for room in store["rooms"].values() for quote_id in room["quotes"]}
        # quotes keep their id, unless it's taken already
        taken: set[int] = {int(quote_id) for quote_id in used | set(legacy) if str(quote_id).isdigit()}
        renumbered: int = 0
        without_room: int = 0
        for key in sorted_ids(legacy):
            room_id: str = attribute(legacy[key], "mxroom") or NO_ROOM
            quote_id: str = str(key)
            if not quote_id.isdigit() or quote_id in used:
                quote_id = str(max(taken | {store["next_id"] - 1}) + 1)
                taken.add(int(quote_id))
                renumbered += 1
            used.add(quote_id)
            room: dict = get_room(store, room_id)
            for name, value in settings.items():
                room["settings"].setdefault(name, value)
            room["quotes"][quote_id] = legacy_quote(legacy[key])
            store["next_id"] = max(store["next_id"], int(quote_id) + 1)
            without_room += room_id == NO_ROOM
        details: str = f", {renumbered} renumbered as their id was taken" if renumbered else ""
        logger.info(f"quote: migrated {len(legacy)} quotes to the storage format of version {STORAGE_VERSION}, {without_room} without a room{details}")
    return {"store": kept_rooms(store)}


@plugin.on_start
async def move_quotes(ctx: Context):
    """
    Move the quotes of rooms which have been upgraded meanwhile to their replacement, and the quotes stored without a room
    by earlier versions to legacy_room, once it's configured
    """

    store: dict = await read_store(ctx)
    changed: bool = False
    if removed := remove_surplus_reactions(store):
        try:
            backup: str = await ctx.data.backup()
            changed = True
            ctx.log.warning(f"quote: removed {removed} reactions which are too long or too many for a quote. A copy with them is kept: {backup}")
        except OSError as err:
            # tried again at the next start
            ctx.log.warning(f"quote: {removed} reactions are too long or too many for a quote, but are kept, as the data can't be copied: {err}")
            store = await read_store(ctx)
    for room_id in list(store["rooms"]):
        if room_id != NO_ROOM and (new_room_id := ctx.bot.resolve_room(room_id)) != room_id:
            move_room(store, room_id, new_room_id)
            changed = True
    for room in store["rooms"].values():
        shared_with: list[str] = list(dict.fromkeys(ctx.bot.resolve_room(shared) for shared in room.get("shared_with", [])))
        if shared_with != room.get("shared_with", []):
            room["shared_with"] = shared_with
            changed = True

    without_room: int = len(store["rooms"].get(NO_ROOM, {}).get("quotes", {}))
    legacy_room: str = ctx.config.legacy_room
    if legacy_room and NO_ROOM in store["rooms"]:
        move_room(store, NO_ROOM, legacy_room)
        changed = True
        ctx.log.info(f"quote: moved {without_room} quotes without a room to the legacy_room {legacy_room}")
    elif without_room:
        ctx.log.warning(f"quote: {without_room} quotes without a room are kept until legacy_room is set in plugins/quote/quote.yaml")
    if changed:
        await store_store(ctx, store)


@plugin.on_room_upgrade
async def migrate_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Move the quotes of an upgraded room to its replacement
    """

    store: dict = await read_store(ctx)
    move_room(store, old_room_id, new_room_id)
    await store_store(ctx, store)
    return []


async def nick_link(ctx: CommandContext, line: dict, settings: dict) -> Callable[[str], str] | None:
    """
    :param line: a line of a quote as stored
    :param settings: the settings of the room
    :return: what links the line's nickname to a user of the room, None if it isn't linked
    """

    nick: str = line.get("nick") or ""
    if not settings.get("nick_links") or line["type"] == "annotation":
        return None
    if line.get("user_id"):
        # linked with the nickname of the quote, even if the user's display name has changed
        return lambda name: f'<a href="https://matrix.to/#/{url_quote(line["user_id"], safe="@:")}">{escape(name)}</a>'
    if nick:
        fuzzy: dict = {"strictness": "fuzzy", "fuzziness": 80} if settings.get("nick_links_fuzzy") else {}
        if member := await ctx.users.find(ctx.room.id, nick, **fuzzy):
            return lambda name: member.link()
    return None


def display_line(line: dict, link: Callable[[str], str] | None, length: int | None = None) -> str:
    """
    :param line: a line of a quote as stored
    :param link: what links its nickname, None to show it without a link
    :param length: show only this many characters of the nickname and the text
    :return: the line, to be converted with markdown
    """

    nick: str = line.get("nick") or ""
    text: str = line["text"]
    if length is not None:
        text = text[: max(length - len(nick), 0)] + "…"
        nick = nick[:length]
    if line["type"] == "annotation":
        # escaped brackets inside keep it from becoming a link
        return f"[{escape(text)}]  \n"
    shown_nick: str = link(nick) if link else escape(nick)
    if line["type"] == "action":
        return f"\\* {shown_nick} {escape(text)}  \n"
    return f"{shown_nick if link else f'&lt;{shown_nick}&gt;'} {escape(text)}  \n"


async def display_text(ctx: CommandContext, quote_id: str, quote: dict, settings: dict, versions: int = 1) -> str:
    """
    Build the textual representation of a quote, shortened if it's too long for a message, as those stored by earlier
    versions may be
    :param ctx:
    :param quote_id:
    :param quote: the quote as stored
    :param settings: the settings of the room
    :param versions: how many versions of the quote the message shows
    :return: the quote, to be converted with markdown
    """

    left: int = max_bytes(ctx) // versions
    shown: int = 0
    quote_text: str = ""
    for line in quote["lines"][:MAX_LINES]:
        link: Callable[[str], str] | None = await nick_link(ctx, line, settings)
        text: str = display_line(line, link)
        size: int = shown_bytes(text)
        if size > left:
            # as much of the line as fits, each character takes at least 2 bytes
            lengths: range = range(min(len(line.get("nick") or "") + len(line["text"]), left // 2))
            length: int = bisect.bisect_right(lengths, left, key=lambda n: shown_bytes(display_line(line, link, n))) - 1
            if length > 0:
                quote_text += display_line(line, link, length)
                shown += 1
            break
        quote_text += text
        left -= size
        shown += 1

    if len(quote["lines"]) > shown:
        quote_text += f"… and {len(quote['lines']) - shown} more line{'s' if len(quote['lines']) - shown > 1 else ''}  \n"
    return f"**Quote {quote_id}**:  \n{quote_text}"


def matches(quote: dict, search_terms: list[str]) -> bool:
    """
    Check if each of the search terms is contained, case-insensitive, in a nickname or text of the quote's lines
    :param search_terms: the terms in lower case, without line breaks
    """

    # line breaks keep terms from being found across nicknames and texts
    text: str = "\n".join([text for line in quote["lines"] for text in (line.get("nick") or "", line["text"])]).lower()
    return all(term in text for term in search_terms)


def matching_quotes(quotes: dict[str, dict], terms: list[str]) -> list[str]:
    """:return: the ids of the quotes containing all terms, in the order of the quotes"""

    lowered: list[str] = [term.lower() for term in terms]
    return [quote_id for quote_id, quote in quotes.items() if matches(quote, lowered)]


async def search_quotes(ctx: CommandContext, terms: list[str]) -> tuple[dict, dict[str, dict], list[str]]:
    """
    Search the quotes shown in the room, in a thread, so that the bot goes on meanwhile
    :return: the store, the quotes shown in the room, and the ids of those containing all terms
    :raises UserError: if there are none
    """

    async with search_lock:
        store: dict = await read_store(ctx)
        quotes: dict[str, dict] = visible_quotes(store, ctx.room.id)
        if not quotes:
            raise UserError("Error: no quotes stored")
        matching: list[str] = await asyncio.to_thread(matching_quotes, quotes, terms)
    if not matching:
        raise UserError(f"No quote found matching {escape(str(terms))}")
    return store, quotes, matching


def reaction_counts(quote: dict) -> dict[str, int]:
    """
    :return: the number of reactions to a quote by emoji: users who reacted, and the counts of earlier versions
    """

    counts: dict[str, int] = dict(quote.get("legacy", {}).get("reactions", {}))
    for reaction, users in quote.get("reactions", {}).items():
        counts[reaction] = counts.get(reaction, 0) + len(users)
    return counts


def all_quotes(store: dict) -> list[dict]:
    """:return: the quotes of all rooms, deleted ones included"""
    return [quote for room in store["rooms"].values() for quote in (room.get("quotes") or {}).values()]


def reaction_characters(quote: dict) -> int:
    """:return: how much the reactions to a quote count towards MAX_REACTION_CHARACTERS"""
    return sum(
        CHARACTERS_PER_REACTION + len(reaction) + sum(CHARACTERS_PER_REACTION + len(user) for user in users)
        for reaction, users in quote.get("reactions", {}).items()
    )


def log_reactions_full(ctx: Context, store: dict) -> None:
    """Log at most once a day that no more reactions are stored, naming the rooms with the most"""

    global reactions_full_logged
    if reactions_full_logged == datetime.date.today():
        return
    reactions_full_logged = datetime.date.today()
    characters: dict[str, int] = {room_id: sum(map(reaction_characters, (room.get("quotes") or {}).values())) for room_id, room in store["rooms"].items()}
    ctx.log.warning(
        f"quote: no more reactions are stored, all together have more than {MAX_REACTION_CHARACTERS} characters. The rooms with the most: "
        + ", ".join(f"{room_id} ({characters[room_id]})" for room_id in sorted(characters, key=lambda room_id: characters[room_id], reverse=True)[:5])
        + '. See "Limits" in the plugin\'s README'
    )


def may_react(ctx: Context, store: dict, quote: dict, reaction: str, user_id: str) -> bool:
    """
    :return: whether a user's reaction to a quote can be stored: if not, it's left out without an answer, reactions aren't
             commands. What's stored already is kept
    """

    stored: dict[str, list[str]] = quote.get("reactions", {})
    if reaction not in stored:
        emoji: bool = bool(EMOJI.fullmatch(reaction))
        if sum(1 for other in stored if bool(EMOJI.fullmatch(other)) == emoji) >= MAX_DIFFERENT_REACTIONS:
            return False
    if sum(user_id in users for users in stored.values()) >= MAX_REACTIONS_PER_USER:
        return False
    quotes: list[dict] = all_quotes(store)
    if sum(user_id in users for other in quotes for users in other.get("reactions", {}).values()) >= MAX_REACTIONS_BY_USER:
        return False
    if sum(map(reaction_characters, quotes)) < MAX_REACTION_CHARACTERS:
        return True
    log_reactions_full(ctx, store)
    return False


@contextlib.contextmanager
def reaction_time() -> Iterator[bool]:
    """
    Count the time taken towards MAX_REACTION_SECONDS

    :return: whether there's time left in this minute
    """

    global reactions_minute, reactions_seconds
    started: float = time.monotonic()
    if reactions_minute != int(started // 60):
        reactions_minute = int(started // 60)
        reactions_seconds = 0.0
    try:
        yield reactions_seconds < MAX_REACTION_SECONDS
    finally:
        reactions_seconds += time.monotonic() - started


def remove_surplus_reactions(store: dict) -> int:
    """
    Remove the reactions stored by earlier versions which aren't stored anymore: too long ones, and the least used ones of
    quotes with too many different ones
    :return: how many different ones were removed
    """

    removed: int = 0
    for quote in all_quotes(store):
        stored: dict[str, list[str]] = quote.get("reactions", {})
        kept: set[str] = set()
        for emoji in (True, False):
            short: list[str] = [reaction for reaction in stored if len(reaction) <= MAX_REACTION_LENGTH and bool(EMOJI.fullmatch(reaction)) == emoji]
            kept.update(sorted(short, key=lambda reaction: len(stored[reaction]), reverse=True)[:MAX_DIFFERENT_REACTIONS])
        if len(kept) < len(stored):
            removed += len(stored) - len(kept)
            quote["reactions"] = {reaction: users for reaction, users in stored.items() if reaction in kept}
    return removed


def active_quotes(store: dict, room_id: str) -> dict[str, dict]:
    """
    :return: the quotes of a room which aren't deleted, by id in ascending order
    """

    quotes: dict[str, dict] = store["rooms"].get(room_id, {}).get("quotes", {})
    return {quote_id: quotes[quote_id] for quote_id in sorted_ids(quotes) if "deleted" not in quotes[quote_id]}


def sharing_rooms(store: dict, room_id: str) -> list[str]:
    """
    :return: the ids of the rooms which share their quotes with a room
    """

    return [other_id for other_id, other in store["rooms"].items() if room_id in other.get("shared_with", []) and other_id != room_id]


def visible_quotes(store: dict, room_id: str) -> dict[str, dict]:
    """
    :return: the quotes shown in a room, which aren't deleted: its own and those shared with it by other rooms, by id in
             ascending order. Quotes shared with a room aren't shared on to further rooms.
    """

    quotes: dict[str, dict] = active_quotes(store, room_id)
    for other_id in sharing_rooms(store, room_id):
        quotes.update(active_quotes(store, other_id))
    return {quote_id: quotes[quote_id] for quote_id in sorted_ids(quotes)}


def room_settings(store: dict, room_id: str) -> dict:
    return store["rooms"].get(room_id, {}).get("settings", {})


def quotes_by_room(store: dict, room_id: str) -> dict[str, dict[str, dict]]:
    """
    :return: the quotes shown in a room which aren't deleted, by the room they belong to: the room itself first, then the
             rooms sharing their quotes with it, only those with quotes
    """

    return {other_id: quotes for other_id in [room_id, *sharing_rooms(store, room_id)] if (quotes := active_quotes(store, other_id))}


def numbers(quote_ids) -> list[int]:
    """:return: the quote ids as numbers, in ascending order"""

    return sorted(int(quote_id) for quote_id in quote_ids if str(quote_id).isdigit())


def id_ranges(quote_ids) -> str:
    """
    :return: quote ids as ranges, e.g. `1–5, 9, 12, 13`: three or more ids in a row are shown as a range
    """

    ranges: list[list[int]] = []
    for number in numbers(quote_ids):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ", ".join(str(first) if first == last else f"{first}–{last}" if last > first + 1 else f"{first}, {last}" for first, last in ranges)


def nearest(quote_ids, quote_id: int) -> str:
    """
    :return: the nearest ids below and above an id that isn't among quote ids, to be appended to a message, e.g.
             `, the nearest are 7 and 12`, nothing if there are none
    """

    ids: list[int] = numbers(quote_ids)
    found: list[str] = [
        str(number)
        for number in (max((n for n in ids if n < quote_id), default=None), min((n for n in ids if n > quote_id), default=None))
        if number is not None
    ]
    if not found:
        return ""
    return f", the nearest {'are' if len(found) == 2 else 'is'} {' and '.join(found)}"


def snippet(quote: dict, terms: list[str] | None = None) -> str:
    """
    :param quote: the quote as stored
    :param terms: search terms: the line containing one of them is shown
    :return: a line of the quote, its first message or action if no terms are given, shortened, to be converted with
             markdown
    """

    lines: list[dict] = quote["lines"]
    lowered: list[str] = [term.lower() for term in terms or []]

    def contains(line: dict) -> bool:
        texts: list[str] = [(line.get("nick") or "").lower(), line["text"].lower()]
        return any(term in text for term in lowered for text in texts)

    line: dict | None = next((line for line in lines if contains(line)), None) if terms else None
    line = line or next((line for line in lines if line["type"] != "annotation"), None) or (lines[0] if lines else None)
    if line is None:
        return ""
    if line["type"] == "annotation":
        text: str = f"[{line['text']}]"
    elif line["type"] == "action":
        text = f"* {line.get('nick') or ''} {line['text']}"
    else:
        text = f"<{line.get('nick') or ''}> {line['text']}"
    return escape(short_line(text))


@plugin.command("quote")
async def quote_command(ctx: CommandContext, *search: str):
    """
    Post quotes, either randomly, by id, or by search string

    The last argument picks a match by its number, e.g. `quote towel 2`. `quote next` and `quote prev` post the quote
    after or before the one posted last in the room.
    """

    if len(search) > 1 or (search and not search[0].isdigit() and search[0] not in ("next", "prev")):
        await post_match(ctx, search)
        return

    store: dict = await read_store(ctx)
    quotes: dict[str, dict] = visible_quotes(store, ctx.room.id)
    settings: dict = room_settings(store, ctx.room.id)
    if not quotes:
        raise UserError("Error: no quotes stored")

    if len(search) == 0:
        # no id or search term supplied, randomly select a quote
        quote_id: str = random.choice(list(quotes))
        await post_quote(ctx, quote_id, quotes[quote_id], settings)

    elif search[0].isdigit():
        if search[0] not in quotes:
            raise UserError(f"Quote {search[0]} not found{nearest(quotes, int(search[0]))}")
        await post_quote(ctx, search[0], quotes[search[0]], settings)

    else:
        ids: list[int] = numbers(quotes)
        room: dict = store["rooms"].get(ctx.room.id, {})
        last: str | None = room.get("last") or next((posted["quote"] for posted in room.get("posted", [])), None)
        following: int | None
        if last is None or not last.isdigit():
            # nothing posted yet: the first or the last quote
            following = ids[0] if search[0] == "next" else ids[-1]
        elif search[0] == "next":
            following = min((n for n in ids if n > int(last)), default=None)
        else:
            following = max((n for n in ids if n < int(last)), default=None)
        if following is None:
            raise UserError(f"No quote {'after' if search[0] == 'next' else 'before'} {last}")
        await post_quote(ctx, str(following), quotes[str(following)], settings)


async def post_match(ctx: CommandContext, search: tuple[str, ...]):
    """Post one of the quotes matching search terms, either the one with the number given at the end, or a random one"""

    match_id: int = 0
    if search[-1].isdigit():
        # a specific match is requested
        match_id = int(search[-1])
        search = search[:-1]
    store, quotes, matching = await search_quotes(ctx, search_terms(search))
    match_index: int = match_id if 0 < match_id <= len(matching) else random.randint(1, len(matching))
    quote_id: str = matching[match_index - 1]
    await post_quote(ctx, quote_id, quotes[quote_id], room_settings(store, ctx.room.id), match_index, len(matching))


@plugin.command("quote_add")
async def quote_add_command(ctx: CommandContext, *quote_text: str):
    """Add a quote"""

    lines: list[dict] = parsed_quote(ctx, quote_text)
    check_length(lines)
    await identify_users(ctx, lines)

    store: dict = await read_store(ctx)
    check_amount(ctx, store)
    before: int = total_characters(store)
    quote_id: str = str(store["next_id"])
    store["next_id"] += 1
    get_room(store, ctx.room.id)["quotes"][quote_id] = {"lines": lines, "added": {"by": ctx.sender.id, "at": now()}}
    check_size(ctx, store, before)
    await store_store(ctx, store)
    await ctx.reply(f"Quote {quote_id} added")


@plugin.command("quote_list")
async def quote_list_command(ctx: CommandContext, start: int | None = None):
    """
    List the ids of the quotes of the room, or the quotes from an id on with their first line

    Quotes shared by other rooms are listed with their room.
    """

    store: dict = await read_store(ctx)
    prefix: str = ctx.bot.command_prefix
    if start is None:
        groups: dict[str, dict[str, dict]] = quotes_by_room(store, ctx.room.id)
        if not groups:
            raise UserError("Error: no quotes stored")
        message: str = ""
        for room_id, quotes in groups.items():
            label: str = "Quotes of this room" if room_id == ctx.room.id else f"Shared by {room_name(ctx, room_id)}"
            message += f"**{label}:** {id_ranges(quotes)}  \n"
        await ctx.reply(f"{message}\n`{prefix}quote_list <id>` lists the quotes from an id on with their first line.")
        return

    quotes = visible_quotes(store, ctx.room.id)
    if not quotes:
        raise UserError("Error: no quotes stored")
    ids: list[str] = [str(number) for number in numbers(quotes) if number >= start]
    if not ids:
        raise UserError(f"No quotes from {start} on, the last one is {numbers(quotes)[-1]}")
    message = f"**Quotes from {ids[0]} on:**  \n" + "".join(f"{quote_id}: {snippet(quotes[quote_id])}  \n" for quote_id in ids[:LISTED])
    if len(ids) > LISTED:
        message += f"\nMore: `{prefix}quote_list {ids[LISTED]}`"
    await ctx.reply(message)


@plugin.command("quote_search")
async def quote_search_command(ctx: CommandContext, *search: str):
    """
    List the quotes matching search terms, with the line they're found in

    Like `quote`, "quoted terms" are kept together.
    """

    prefix: str = ctx.bot.command_prefix
    if not search:
        raise UserError(f"Usage: `{prefix}quote_search <search terms>`")
    terms: list[str] = search_terms(search)
    _, quotes, matching = await search_quotes(ctx, terms)
    snippets: list[str] = await asyncio.to_thread(lambda: [snippet(quotes[quote_id], terms) for quote_id in matching[:LISTED]])
    message: str = f"**{len(matching)} {'quote matches' if len(matching) == 1 else 'quotes match'}** {escape(' '.join(terms))}:  \n"
    message += "".join(f"{quote_id}: {text}  \n" for quote_id, text in zip(matching, snippets))
    if len(matching) > LISTED:
        message += f"… and {len(matching) - LISTED} more  \n"
    await ctx.reply(f"{message}\n`{prefix}quote <id>` posts one of them.")


@plugin.command("quote_stats")
async def quote_stats_command(ctx: CommandContext, full: str = ""):
    """Display various stats about the quotes of the room"""

    quotes: dict[str, dict] = visible_quotes(await read_store(ctx), ctx.room.id)
    if not quotes:
        raise UserError("Error: no quotes stored")

    full_output: bool = full == "full"
    quote_nicks: dict[str, dict[str, None]] = {}  # the ids of each nickname's quotes, in ascending order
    lengths: dict[str, int] = {}
    reactions: dict[str, int] = {}
    ranks: dict[str, int] = {}
    for quote_id, quote in quotes.items():
        lengths[quote_id] = sum(len(line["text"]) for line in quote["lines"])
        reactions[quote_id] = sum(reaction_counts(quote).values())
        ranks[quote_id] = quote.get("legacy", {}).get("rank", 0)
        for line in quote["lines"]:
            if line.get("nick") is not None:
                quote_nicks.setdefault(line["nick"], {})[quote_id] = None

    # the first quote of the most, shortest, ... ones
    shortest: str = min(lengths, key=lambda quote_id: lengths[quote_id])
    longest: str = max(lengths, key=lambda quote_id: lengths[quote_id])
    most_reactions: str = max(reactions, key=lambda quote_id: reactions[quote_id])
    highest_rank: str = max(ranks, key=lambda quote_id: ranks[quote_id])
    stats_message: str = (
        f"**Total Quotes:** {len(quotes)}  \n"
        f"**Highest ID:** {list(quotes)[-1]}  \n"
        f"**Shortest Quote:** {shortest} ({lengths[shortest]} chars)  \n"
        f"**Longest Quote:** {longest} ({lengths[longest]} chars)  \n"
    )
    if ranks[highest_rank]:
        stats_message += f"**Highest Legacy Rank:** {highest_rank} ({ranks[highest_rank]})  \n"
    if reactions[most_reactions]:
        stats_message += f"**Most Reactions:** {most_reactions} ({reactions[most_reactions]})  \n"
    stats_message += "  \n**Most Participated** "

    if not full_output:
        stats_message += f"(Top 5 of {len(quote_nicks)} in `quote_stats full`):  \n"
    else:
        stats_message += f"(Expand message for full stats):  \n"

    stats_details: str = ""
    left: int = max_bytes(ctx)
    for count, nick in enumerate(sorted(quote_nicks, key=lambda n: len(quote_nicks[n]), reverse=True), start=1):
        ids: str = f" ({', '.join(quote_nicks[nick])})" if len(quote_nicks[nick]) < 10 else ""
        details: str = f"{escape(short_line(nick))}: {len(quote_nicks[nick])}{ids}  \n"
        left -= shown_bytes(details)
        if left < 0:
            stats_details += f"… and {len(quote_nicks) - count + 1} more  \n"
            break
        stats_details += details
        if not full_output and count >= 5:
            break

    if full_output:
        # split stats to build expandable message
        message: str = "".join(stats_details.splitlines(keepends=True)[0:5])
        expanded_message: str = "".join(stats_details.splitlines(keepends=True)[5:])
        await ctx.reply(stats_message + message, expanded=expanded_message)
    else:
        await ctx.reply(stats_message + stats_details)


@plugin.command("quote_del", power_level=50, rooms=manage_rooms)
async def quote_delete_command(ctx: CommandContext, quote_id: int):
    """Delete a quote (can be restored)"""

    store, quote = await find_quote(ctx, quote_id)
    if "deleted" in quote:
        raise UserError(f"Quote {quote_id} is already deleted")
    quote["deleted"] = {"by": ctx.sender.id, "at": now()}
    await store_store(ctx, store)
    await ctx.reply(f"Quote {quote_id} deleted")


@plugin.command("quote_restore", power_level=50, rooms=manage_rooms)
async def quote_restore_command(ctx: CommandContext, quote_id: int):
    """Restore a quote"""

    store, quote = await find_quote(ctx, quote_id)
    if "deleted" not in quote:
        raise UserError(f"Quote {quote_id} isn't deleted")
    del quote["deleted"]
    await store_store(ctx, store)
    await ctx.reply(f"Quote {quote_id} restored")


@plugin.command("quote_replace", power_level=50, rooms=manage_rooms)
async def quote_replace_command(ctx: CommandContext, quote_id: int, *quote_text: str):
    """Replace a specific quote with the supplied text (can be undone)"""

    lines: list[dict] = parsed_quote(ctx, quote_text, quote_id)
    check_length(lines)
    await identify_users(ctx, lines)
    await change_lines(ctx, quote_id, lines)


@plugin.command("quote_undo", power_level=50, rooms=manage_rooms)
async def quote_undo_command(ctx: CommandContext, quote_id: int):
    """Undo the last change of a quote"""

    store, quote = await find_quote(ctx, quote_id)
    if not quote.get("history"):
        raise UserError(f"Quote {quote_id} hasn't been changed")
    old_quote: dict = dict(quote)
    quote["lines"] = quote["history"].pop()["lines"]
    if not quote["history"]:
        del quote["history"]
    await store_store(ctx, store)
    settings: dict = room_settings(store, ctx.room.id)
    await ctx.reply(
        await display_text(ctx, str(quote_id), quote, settings, versions=2),
        expanded=f"**Undone:**  \n{await display_text(ctx, str(quote_id), old_quote, settings, versions=2)}  \n\n",
        mentions=False,
    )


@plugin.command("quote_replace_nick", power_level=50, rooms=manage_rooms)
async def quote_replace_nick_command(ctx: CommandContext, *args: str):
    """
    Replace a nickname in *ALL QUOTES* of the room with another nickname. USE WITH CAUTION!

    This creates a backup of the plugin's data before replacing the nicks, and each quote's change can be undone.
    `-s` skips adding an annotation: `quote_replace_nick [-s] <old_nick> <new_nick>`
    """

    if not (len(args) == 2 or (len(args) == 3 and args[0] == "-s")):
        raise UserError(f"Usage: `{ctx.bot.command_prefix}quote_replace_nick [-s] <old_nick> <new_nick>`  \n`-s` switch skips adding an annotation")

    no_comment: bool = args[0] == "-s"
    orig_nick, new_nick = args[-2:]
    if not active_quotes(await read_store(ctx), ctx.room.id):
        raise UserError("Error: no quotes stored")
    new_member = await ctx.users.find(ctx.room.id, new_nick)

    store: dict = await read_store(ctx)
    quotes: dict[str, dict] = get_room(store, ctx.room.id)["quotes"]
    before: int = total_characters(store)
    num_nicks: int = 0
    quote_ids: list[str] = []
    for quote_id in sorted_ids(quotes):
        quote: dict = quotes[quote_id]
        lines: list[dict] = [dict(line) for line in quote["lines"]]
        count: int = 0
        for line in lines:
            if line.get("nick") == orig_nick:
                count += 1
                line["nick"] = new_nick
                line.pop("user_id", None)
                if new_member:
                    line["user_id"] = new_member.id
        if count:
            if not no_comment:
                lines.insert(0, new_line("annotation", f"{new_nick} as {repr(orig_nick)}"))
            keep_history(quote, {"by": ctx.sender.id, "at": now(), "lines": quote["lines"]})
            quote["lines"] = lines
            num_nicks += count
            quote_ids.append(quote_id)

    # only if there's something to replace: nothing is stored until here
    if quote_ids:
        check_size(ctx, store, before)
        # create a backup file, don't replace anything unless it is successful
        try:
            await ctx.data.backup()
        except OSError as err:
            ctx.log.warning(f"quote: could not back up the data before replacing nicks: {err}")
            raise UserError("Error creating backup file, nicks not replaced.") from err
        await store_store(ctx, store)
    await ctx.reply(
        f"**{num_nicks}** occurrences of **{repr(orig_nick)}** replaced by **{new_nick}** in **{len(quote_ids)}** quotes.",
        expanded=f"Affected quotes: {', '.join(quote_ids)}",
    )


@plugin.command("quote_del_annotations", power_level=50, rooms=manage_rooms)
async def quote_del_annotations_command(ctx: CommandContext, quote_id: int):
    """Remove all annotations from a specific quote (can be undone)"""

    store, quote = await find_quote(ctx, quote_id)
    lines: list[dict] = [line for line in quote["lines"] if line["type"] != "annotation"]
    if len(lines) == len(quote["lines"]):
        raise UserError(f"Quote {quote_id} has no annotations")
    await change_lines(ctx, quote_id, lines)


# needed in both rooms
SHARE_POWER_LEVEL: int = 50


@plugin.command("quote_share", power_level=SHARE_POWER_LEVEL, rooms=manage_rooms)
async def quote_share_command(ctx: CommandContext, room: Room | None = None):
    """
    Share the quotes of the room with another room, or list the rooms they're shared with

    The other room shows them, but can't change them. The sender and the bot need to be members of the other room.
    """

    room_id: str = ctx.room.id
    if room is None:
        store: dict = await read_store(ctx)
        shared_with: list[str] = store["rooms"].get(room_id, {}).get("shared_with", [])
        sharing: list[str] = sharing_rooms(store, room_id)
        message: str = ""
        if shared_with:
            message += "Quotes of this room are shared with:  \n" + "".join(f"- {room_name(ctx, other)}  \n" for other in shared_with)
        else:
            message += "Quotes of this room aren't shared with other rooms.  \n"
        if sharing:
            message += "This room shows the quotes of:  \n" + "".join(f"- {room_name(ctx, other)}  \n" for other in sharing)
        await ctx.reply(message + "\nUsage: `quote_share <room id>`, `quote_unshare <room id>`")
        return

    other_id: str = room.id
    if not re.match(r"^![^`\s]+$", other_id):
        raise UserError(f"Usage: `{ctx.bot.command_prefix}quote_share <room id>`")
    if other_id == room_id:
        raise UserError("Error: quotes can't be shared with the room itself")
    other: Room | None = bot_room(ctx, other_id)
    if other is None:
        raise UserError(f"Error: I'm not in the room `{other_id}`, quotes not shared")
    if not await other.member(ctx.sender.id):
        raise UserError(f"Error: you're not in the room `{other_id}`, quotes not shared")
    if await other.power_level(ctx.sender.id) < SHARE_POWER_LEVEL:
        raise UserError(f"Error: sharing quotes with `{other_id}` needs power level {SHARE_POWER_LEVEL} there too, quotes not shared")

    store = await read_store(ctx)
    shared_with = get_room(store, room_id).setdefault("shared_with", [])
    if other_id in shared_with:
        raise UserError(f"Quotes of this room are already shared with {room_name(ctx, other_id)}")
    shared_with.append(other_id)
    await store_store(ctx, store)
    await ctx.reply(f"Quotes of this room are now shared with {room_name(ctx, other_id)}: they're shown there, but can only be changed here.")
    await ctx.send(other_id, f"This room now shows the quotes of {room_name(ctx, room_id)}, shared by {escape(ctx.sender.id)}.", mentions=False)


@plugin.command("quote_unshare", power_level=50, rooms=manage_rooms)
async def quote_unshare_command(ctx: CommandContext, room: Room):
    """Stop sharing the quotes of the room with another room"""

    other_id: str = room.id
    store: dict = await read_store(ctx)
    shared_with: list[str] = store["rooms"].get(ctx.room.id, {}).get("shared_with", [])
    if other_id not in shared_with:
        raise UserError(f"Quotes of this room aren't shared with {room_name(ctx, other_id)}")
    shared_with.remove(other_id)
    await store_store(ctx, store)
    await ctx.reply(f"Quotes of this room are no longer shared with {room_name(ctx, other_id)}")


@plugin.command("quote_links", power_level=100, rooms=manage_rooms)
async def quote_links_command(ctx: CommandContext):
    """Toggle automatic nickname linking"""

    await ctx.reply(f"Nick linking: {await toggle_setting(ctx, 'nick_links')}")


@plugin.command("quote_links_fuzzy", power_level=100, rooms=manage_rooms)
async def quote_fuzzy_matching(ctx: CommandContext):
    """Toggle fuzzy matching for nick linking"""

    await ctx.reply(f"Fuzzy matching for nick linking: {await toggle_setting(ctx, 'nick_links_fuzzy')}")


async def post_quote(ctx: CommandContext, quote_id: str, quote: dict, settings: dict, match_index: int = -1, total_matches: int = -1):
    """
    Post a quote to the room, reacting with the reactions it has received, and keep the event to count reactions to it
    :param ctx:
    :param quote_id:
    :param quote: the quote to be posted
    :param settings: the settings of the room
    :param match_index: index of the quote in matching quotes if found by search term
    :param total_matches: number of total matches if found by search term
    :return:
    """

    text: str = await display_text(ctx, quote_id, quote, settings)
    if match_index != -1:
        text += f"  \nMatch {match_index} of {total_matches}"
    # the message carries the quote's id, for the reactions to it
    sent = await ctx.reply(text, notice=False, mentions=False, ref={"quote": quote_id})

    for reaction in reaction_counts(quote):
        await sent.react(reaction)

    store: dict = await read_store(ctx)
    get_room(store, ctx.room.id)["last"] = quote_id
    await store_store(ctx, store)


async def find_quote(ctx: CommandContext, quote_id: int) -> tuple[dict, dict]:
    """
    Find a quote of the room, deleted or not, to be changed. Quotes shared with the room by another room can only be
    changed there.
    :param ctx:
    :param quote_id:
    :return: the store and the quote
    :raises UserError: if it hasn't been found
    """

    store: dict = await read_store(ctx)
    quote: dict | None = store["rooms"].get(ctx.room.id, {}).get("quotes", {}).get(str(quote_id))
    if quote is None and str(quote_id) in visible_quotes(store, ctx.room.id):
        raise UserError(f"Quote {quote_id} is shared by another room and can only be changed there")
    if quote is None:
        raise UserError(f"Quote {quote_id} not found{nearest(store['rooms'].get(ctx.room.id, {}).get('quotes', {}), quote_id)}")
    return store, quote


def parsed_quote(ctx: CommandContext, words: tuple[str, ...], quote_id: int | None = None) -> list[dict]:
    """
    :return: the lines of the quote given to quote_add or quote_replace
    :raises UserError: if it's missing or can't be parsed
    """

    if not words:
        usage: str = f"quote_replace {quote_id} <quote_text>" if quote_id is not None else "quote_add <quote_text>"
        raise UserError(f"Usage: `{ctx.bot.command_prefix}{usage}`")
    try:
        return parse_quote(ctx, words, quote_id)
    except ParseError as err:
        raise UserError(str(err)) from err


async def change_lines(ctx: CommandContext, quote_id: int, lines: list[dict]):
    """
    Replace the lines of a quote, keeping the old ones to be restored with quote_undo, and answer with the changed quote
    :param ctx:
    :param quote_id:
    :param lines: the new lines
    """

    store, quote = await find_quote(ctx, quote_id)
    old_quote: dict = dict(quote)
    before: int = total_characters(store)
    keep_history(quote, {"by": ctx.sender.id, "at": now(), "lines": quote["lines"]})
    quote["lines"] = lines
    check_size(ctx, store, before)
    await store_store(ctx, store)
    settings: dict = room_settings(store, ctx.room.id)
    await ctx.reply(
        await display_text(ctx, str(quote_id), quote, settings, versions=2),
        expanded=f"**Old:**  \n{await display_text(ctx, str(quote_id), old_quote, settings, versions=2)}  \n\n",
        mentions=False,
    )


async def toggle_setting(ctx: CommandContext, name: str) -> bool:
    """
    Toggle a setting of the room
    :return: the new value
    """

    store: dict = await read_store(ctx)
    settings: dict = get_room(store, ctx.room.id)["settings"]
    value: bool = not settings.get(name, False)
    if value:
        settings[name] = True
    else:
        settings.pop(name, None)
    await store_store(ctx, store)
    return value


@plugin.on(Reaction)
async def quote_add_reaction(ctx: EventContext[Reaction]):
    """
    Count a reaction to a quote the bot has posted, once per user and emoji
    """

    reaction: Reaction = ctx.event
    if not reaction.relates_to or not isinstance(reaction.key, str) or len(reaction.key) > MAX_REACTION_LENGTH:
        return
    # strip " <int>" from reactions to avoid tracking clicks on self-posted reactions
    key: str = re.sub(r"\s\d+", "", reaction.key)
    if not key:
        return
    with reaction_time() as time_left:
        if time_left:
            await count_reaction(ctx, key)


async def count_reaction(ctx: EventContext[Reaction], key: str):
    """
    Store a reaction with the quote, if it's one to a quote and there's room for it

    :param key: the reaction as it's stored
    """

    reaction: Reaction = ctx.event
    store: dict = await read_store(ctx)
    shown: dict[str, dict] = visible_quotes(store, reaction.room_id)
    # only rooms with quotes are worth reading the message reacted to, a request to the homeserver
    if not shown:
        return
    room: dict = store["rooms"].get(reaction.room_id) or new_room()
    ref: Any = await ctx.room.ref_of(reaction.relates_to)
    quote_id: str | None = str(ref["quote"]) if isinstance(ref, dict) and ref.get("quote") is not None else None
    if quote_id is None:
        # posted before messages carried their quote's id
        quote_id = next((posted["quote"] for posted in room.get("posted", []) if posted["event_id"] == reaction.relates_to), None)
    # the reactions to quotes shared by other rooms are stored with the quote in the other room
    quote: dict | None = shown.get(quote_id) if quote_id else None
    if not quote:
        return
    if reaction.sender not in quote.get("reactions", {}).get(key, []) and may_react(ctx, store, quote, key, reaction.sender):
        quote.setdefault("reactions", {}).setdefault(key, []).append(reaction.sender)
        await store_store(ctx, store)


def bot_room(ctx: Context, room_id: str) -> Room | None:
    """
    :return: a room the bot is in, None if it isn't
    """

    return next((room for room in ctx.bot.rooms() if room.id == room_id), None)


def room_name(ctx: Context, room_id: str) -> str:
    """
    :return: the name of a room the bot is in, followed by its id, or only its id
    """

    room: Room | None = bot_room(ctx, room_id)
    name: str = room.name if room else ""
    return f"{escape(name)} (`{room_id}`)" if name and name != room_id else f"`{room_id}`"
