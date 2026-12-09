from nio import AsyncClient, UnknownEvent
from core import roommap
from core.plugin import Plugin
import datetime
import random
import re
from shlex import split
from urllib.parse import quote as url_quote

import logging

logger = logging.getLogger(__name__)

STORAGE_VERSION: int = 3
"""version of the storage format: plain JSON per room since version 3, jsonpickle objects of Quote before"""

NO_ROOM: str = ""
"""key of the quotes stored by earlier versions without a room, until they're moved to legacy_room"""

MAX_POSTED: int = 100
"""number of quotes posted last per room whose reactions are counted"""

plugin = Plugin(
    "quote",
    "General",
    "Store (more or less) funny quotes and access them randomly or by search term",
)


def setup():
    """
    Register commands and hooks
    :return:
    """

    plugin.add_config("manage_quote_rooms", default_value=[], is_required=False)
    plugin.add_config("legacy_room", default_value="", is_required=False)
    plugin.add_command(
        "quote",
        quote_command,
        "Post quotes, either randomly, by id, or by search string",
    )
    plugin.add_command("quote_add", quote_add_command, "Add a quote")
    plugin.add_command(
        "quote_stats",
        quote_stats_command,
        "Display various stats about the quotes of the room",
    )

    plugin.add_command(
        "quote_del",
        quote_delete_command,
        "Delete a quote (can be restored)",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_restore",
        quote_restore_command,
        "Restore a quote",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_replace",
        quote_replace_command,
        "Replace a specific quote with the supplied text (can be undone)",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_undo",
        quote_undo_command,
        "Undo the last change of a quote",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_replace_nick",
        quote_replace_nick_command,
        "Replace a nickname in *ALL QUOTES* of the room with another nickname. USE WITH CAUTION!",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )

    plugin.add_command(
        "quote_del_annotations",
        quote_del_annotations_command,
        "Remove all annotations from a specific quote (can be undone)",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )

    plugin.add_command(
        "quote_share",
        quote_share_command,
        "Share the quotes of the room with another room, or list the rooms they're shared with",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_unshare",
        quote_unshare_command,
        "Stop sharing the quotes of the room with another room",
        power_level=50,
        room_id=plugin.read_config("manage_quote_rooms"),
    )

    plugin.add_command(
        "quote_links",
        quote_links_command,
        "Toggle automatic nickname linking",
        power_level=100,
        room_id=plugin.read_config("manage_quote_rooms"),
    )
    plugin.add_command(
        "quote_links_fuzzy",
        quote_fuzzy_matching,
        "Toggle fuzzy matching for nick linking",
        power_level=100,
        room_id=plugin.read_config("manage_quote_rooms"),
    )

    plugin.add_hook("m.reaction", quote_add_reaction)
    plugin.add_room_upgrade_handler(migrate_room)


class QuoteLine:
    """
    A line of a quote as stored by versions before STORAGE_VERSION 3, as jsonpickle objects. Only kept so that jsonpickle
    can restore them to be migrated by migrate_legacy_quotes().
    """

    nick: str | None
    message: str
    message_type: str


class Quote:
    """
    A quote as stored by versions before STORAGE_VERSION 3, as jsonpickle objects. Only kept so that jsonpickle can restore
    them to be migrated by migrate_legacy_quotes(). Quotes of version 0 and 1 only have their text, without lines.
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
    dropped when the quotes are migrated.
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


def parse_quote(command, quote_id: str | None = None) -> list[dict]:
    """
    Parse the text of a quote given to quote_add or quote_replace: in irc-style if it's a single line, otherwise in
    matrix-style, as copied from clients, with nickname and message on separate lines
    :param command:
    :param quote_id: the id of the quote to replace, which precedes the text
    :return: the quote's lines
    :raises ParseError: if the quote's text can't be parsed
    """

    if command.command.find("\n") == -1:
        return parse_irc_text(" ".join(command.args[1:] if quote_id else command.args))

    # strip command name and the id of the quote to replace, each followed by a space or the line break
    text: str = re.sub(r"^\S+[ \t]*\n?", "", command.command, count=1)
    if quote_id:
        text = re.sub(rf"^{re.escape(quote_id)}[ \t]*\n?", "", text, count=1)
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
            raise ParseError(f"Error: the nickname in line {index + 1} has no message, quote not {'replaced' if quote_id else 'added'}")
    return quote_lines


async def identify_users(command, lines: list[dict]):
    """
    Store the user id of the members of the room whose display name matches a nickname of the quote, so that they're
    linked even after they've changed their display name
    :param command:
    :param lines: the quote's lines, changed in place
    """

    for line in lines:
        line.pop("user_id", None)
        if line.get("nick"):
            if user_id := await plugin.get_mx_user_id(command.client, command.room.room_id, line["nick"]):
                line["user_id"] = user_id


def new_store() -> dict:
    return {"version": STORAGE_VERSION, "next_id": 1, "rooms": {}}


def new_room() -> dict:
    return {"settings": {}, "quotes": {}, "posted": [], "shared_with": []}


def sorted_ids(quote_ids) -> list[str]:
    return sorted(quote_ids, key=lambda quote_id: int(quote_id) if str(quote_id).isdigit() else 0)


async def read_store() -> dict:
    """
    Read the quotes of all rooms, migrating data stored by earlier versions first. Changes are stored with store_store()
    right after reading, without awaiting anything else in between, so that changes made in the meantime aren't overwritten.
    :return: {"version": STORAGE_VERSION, "next_id": the id of the next quote, unique across rooms,
              "rooms": {room id: {"settings": {"nick_links": True, "nick_links_fuzzy": True}, only if turned on,
                                  "quotes": {id: quote}, "posted": [{"event_id", "quote", "at"}, newest first],
                                  "shared_with": [ids of the rooms which show the room's quotes]}}}
              A quote: {"lines": [line], "added": {"by", "at"}, "deleted": {"by", "at"}, "history": [{"by", "at", "lines"}],
                        "reactions": {emoji: [user id]}, "legacy": {"chan", "user", "rank", "reactions": {emoji: count}, "text"}},
                        all but lines and added only if there are any, see new_line() for the lines.
    """

    legacy: dict[str, Quote] | None = await plugin.read_data("quotes")
    if legacy is not None:
        await migrate_legacy_quotes(legacy)
    store: dict = await plugin.read_data("store") or new_store()
    legacy_room: str = plugin.read_config("legacy_room")
    if legacy_room and NO_ROOM in store["rooms"]:
        count: int = len(store["rooms"][NO_ROOM]["quotes"])
        move_room(store, NO_ROOM, legacy_room)
        await store_store(store)
        logger.info(f"quote: moved {count} quotes without a room to the legacy_room {legacy_room}")
    return store


async def store_store(store: dict):
    # rooms without quotes, posted quotes or settings aren't kept
    store["rooms"] = {room_id: room for room_id, room in store["rooms"].items() if any(room.values())}
    await plugin.store_data("store", store)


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
    room["posted"] = (room["posted"] + old_room["posted"])[:MAX_POSTED]
    for name, value in old_room["settings"].items():
        room["settings"].setdefault(name, value)
    # a room doesn't share its quotes with itself, e.g. if the old room shared them with the new one
    shared_with: list[str] = room.get("shared_with", []) + old_room.get("shared_with", [])
    room["shared_with"] = [shared for shared in dict.fromkeys(shared_with) if shared != new_room_id]


def legacy_lines(old: Quote) -> list[dict]:
    """
    :return: the lines of a quote stored by an earlier version, parsed from its text before version 2
    """

    old_lines: list[QuoteLine] = getattr(old, "lines", None) or []
    if getattr(old, "version", 0) < 2 or not old_lines:
        # without the status of irc users, "<@op>" and "<+voice>", as earlier versions showed them
        return parse_irc_text((getattr(old, "text", "") or "").replace("<@", "<").replace("<+", "<"))
    return [new_line(getattr(line, "message_type", "message"), getattr(line, "message", "") or "", getattr(line, "nick", None)) for line in old_lines]


def legacy_quote(old: Quote) -> dict:
    """
    Convert a quote stored by an earlier version. What only matters for the quotes added on irc is kept in "legacy".
    """

    date: float | None = getattr(old, "date", None)
    at: str | None = datetime.datetime.fromtimestamp(date).astimezone().isoformat(timespec="seconds") if date else None
    quote: dict = {"lines": legacy_lines(old), "added": {"by": getattr(old, "mxuser", "") or None, "at": at}}
    if getattr(old, "deleted", False):
        quote["deleted"] = {"by": None, "at": None}
    legacy: dict = {
        "chan": getattr(old, "chan", ""),
        "user": getattr(old, "user", ""),
        "rank": getattr(old, "rank", 0),
        "reactions": getattr(old, "reactions", {}),
        "text": getattr(old, "text", "") if getattr(old, "version", 0) < 2 else "",
    }
    legacy = {name: value for name, value in legacy.items() if value}
    if legacy:
        quote["legacy"] = legacy
    return quote


async def migrate_legacy_quotes(legacy: dict[str, Quote]):
    """
    Convert the quotes stored by versions before STORAGE_VERSION 3, keeping a backup of the old data. Quotes without a
    room are kept apart until legacy_room is configured.
    :param legacy: the old quotes by id
    """

    await plugin.backup_data()
    store: dict = await plugin.read_data("store") or new_store()
    settings: dict = {name: True for name in ("nick_links", "nick_links_fuzzy") if await plugin.read_data(name)}
    used: set[str] = {quote_id for room in store["rooms"].values() for quote_id in room["quotes"]}
    # quotes keep their id, unless it's taken already
    taken: set[int] = {int(quote_id) for quote_id in used | set(legacy) if str(quote_id).isdigit()}
    renumbered: int = 0
    without_room: int = 0
    for key in sorted_ids(legacy):
        room_id: str = roommap.resolve(getattr(legacy[key], "mxroom", "") or NO_ROOM)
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
    await store_store(store)
    for name in ("quotes", "tracked_quotes", "nick_links", "nick_links_fuzzy", "store_version"):
        await plugin.clear_data(name)
    details: str = f", {renumbered} renumbered as their id was taken" if renumbered else ""
    logger.info(f"quote: migrated {len(legacy)} quotes to the storage format of version {STORAGE_VERSION}, {without_room} without a room{details}")
    if without_room and not plugin.read_config("legacy_room"):
        logger.warning(f"quote: {without_room} quotes without a room are kept until legacy_room is set in plugins/quote/quote.yaml")


async def migrate_room(client: AsyncClient, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Move the quotes of an upgraded room to its replacement
    """

    store: dict = await read_store()
    move_room(store, old_room_id, new_room_id)
    await store_store(store)
    return []


async def display_text(command, quote_id: str, quote: dict, settings: dict) -> str:
    """
    Build the textual representation of a quote
    :param command:
    :param quote_id:
    :param quote: the quote as stored
    :param settings: the settings of the room
    :return: the quote, to be converted with markdown
    """

    nick_links: bool = bool(settings.get("nick_links"))
    nick_links_fuzzy: bool = bool(settings.get("nick_links_fuzzy"))
    quote_text: str = ""
    for line in quote["lines"]:
        if line["type"] == "annotation":
            # escaped brackets inside keep it from becoming a link
            quote_text += f"[{escape(line['text'])}]  \n"
            continue

        message: str = escape(line["text"])
        line_nick: str = line.get("nick") or ""
        nick: str = escape(line_nick)
        linked: bool = False
        if nick_links and line.get("user_id"):
            # linked with the nickname of the quote, even if the user's display name has changed
            nick = f'<a href="https://matrix.to/#/{url_quote(line["user_id"], safe="@:")}">{nick}</a>'
            linked = True
        elif nick_links:
            fuzzy: dict = {"strictness": "fuzzy", "fuzziness": 80} if nick_links_fuzzy else {}
            # link_user() returns the nick unchanged if it doesn't match a member of the room
            link: str = await plugin.link_user(command.client, command.room.room_id, line_nick, **fuzzy)
            if link != line_nick:
                nick, linked = link, True

        if line["type"] == "action":
            quote_text += f"\\* {nick} {message}  \n"
        elif linked:
            quote_text += f"{nick} {message}  \n"
        else:
            quote_text += f"&lt;{nick}&gt; {message}  \n"

    return f"**Quote {quote_id}**:  \n{quote_text}"


def matches(quote: dict, search_terms: list[str]) -> bool:
    """
    Check if each of the search terms is contained, case-insensitive, in a nickname or text of the quote's lines
    """

    texts: list[str] = [text.lower() for line in quote["lines"] for text in (line.get("nick") or "", line["text"])]
    return all(any(term.lower() in text for text in texts) for term in search_terms)


def reaction_counts(quote: dict) -> dict[str, int]:
    """
    :return: the number of reactions to a quote by emoji: users who reacted, and the counts of earlier versions
    """

    counts: dict[str, int] = dict(quote.get("legacy", {}).get("reactions", {}))
    for reaction, users in quote.get("reactions", {}).items():
        counts[reaction] = counts.get(reaction, 0) + len(users)
    return counts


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


async def quote_command(command):
    """
    Display a quote of the room, either randomly selected or by specific id or search terms
    :param command:
    :return: -
    """

    store: dict = await read_store()
    quotes: dict[str, dict] = visible_quotes(store, command.room.room_id)
    settings: dict = room_settings(store, command.room.room_id)
    if not quotes:
        await plugin.respond_notice(command, "Error: no quotes stored")
        return

    if len(command.args) == 0:
        # no id or search term supplied, randomly select a quote
        quote_id: str = random.choice(list(quotes))
        await post_quote(command, quote_id, quotes[quote_id], settings)

    elif len(command.args) == 1 and command.args[0].isdigit():
        if command.args[0] in quotes:
            await post_quote(command, command.args[0], quotes[command.args[0]], settings)
        else:
            await plugin.respond_notice(command, f"Quote {command.args[0]} not found")

    else:
        terms: list[str]
        match_id: int = 0
        if command.args[-1].isdigit():
            # a specific match is requested
            terms = split_terms(" ".join(command.args[:-1]))
            match_id = int(command.args[-1])
        else:
            terms = split_terms(" ".join(command.args))

        matching: list[str] = [quote_id for quote_id, quote in quotes.items() if matches(quote, terms)]
        if not matching:
            await plugin.respond_notice(command, f"No quote found matching {terms}")
            return
        match_index: int = match_id if 0 < match_id <= len(matching) else random.randint(1, len(matching))
        quote_id = matching[match_index - 1]
        await post_quote(command, quote_id, quotes[quote_id], settings, match_index, len(matching))


async def post_quote(command, quote_id: str, quote: dict, settings: dict, match_index: int = -1, total_matches: int = -1):
    """
    Post a quote to the room, reacting with the reactions it has received, and keep the event to count reactions to it
    :param command:
    :param quote_id:
    :param quote: the quote to be posted
    :param settings: the settings of the room
    :param match_index: index of the quote in matching quotes if found by search term
    :param total_matches: number of total matches if found by search term
    :return:
    """

    text: str = await display_text(command, quote_id, quote, settings)
    if match_index != -1:
        text += f"  \nMatch {match_index} of {total_matches}"
    event_id: str | None = await plugin.respond_message(command, text, mention_users=False)
    if not event_id:
        return

    for reaction in reaction_counts(quote):
        await plugin.send_reaction(command.client, command.room.room_id, event_id, reaction)

    store: dict = await read_store()
    room: dict = get_room(store, command.room.room_id)
    room["posted"] = [{"event_id": event_id, "quote": quote_id, "at": now()}, *room["posted"]][:MAX_POSTED]
    await store_store(store)


async def find_quote(command, quote_id: str) -> tuple[dict, dict] | None:
    """
    Find a quote of the room, deleted or not, to be changed, answering the command if there's none. Quotes shared with the
    room by another room can only be changed there.
    :param command:
    :param quote_id:
    :return: the store and the quote, None if it hasn't been found
    """

    store: dict = await read_store()
    quote: dict | None = store["rooms"].get(command.room.room_id, {}).get("quotes", {}).get(quote_id)
    if quote is None and quote_id in visible_quotes(store, command.room.room_id):
        await plugin.respond_notice(command, f"Quote {quote_id} is shared by another room and can only be changed there")
        return None
    if quote is None:
        await plugin.respond_notice(command, f"Quote {quote_id} not found")
        return None
    return store, quote


async def quote_add_command(command):
    """
    Add a new quote to the room
    :param command:
    :return:
    """

    if len(command.args) == 0:
        await plugin.respond_notice(command, "Usage: quote_add <quote_text>")
        return
    try:
        lines: list[dict] = parse_quote(command)
    except ParseError as err:
        await plugin.respond_notice(command, str(err))
        return
    await identify_users(command, lines)

    store: dict = await read_store()
    quote_id: str = str(store["next_id"])
    store["next_id"] += 1
    get_room(store, command.room.room_id)["quotes"][quote_id] = {"lines": lines, "added": {"by": command.event.sender, "at": now()}}
    await store_store(store)
    await plugin.respond_notice(command, f"Quote {quote_id} added")


async def change_lines(command, quote_id: str, lines: list[dict]):
    """
    Replace the lines of a quote, keeping the old ones to be restored with quote_undo, and answer with the changed quote
    :param command:
    :param quote_id:
    :param lines: the new lines
    """

    if not (found := await find_quote(command, quote_id)):
        return
    store, quote = found
    old_quote: dict = dict(quote)
    quote.setdefault("history", []).append({"by": command.event.sender, "at": now(), "lines": quote["lines"]})
    quote["lines"] = lines
    await store_store(store)
    settings: dict = room_settings(store, command.room.room_id)
    await plugin.respond_notice(
        command,
        await display_text(command, quote_id, quote, settings),
        expanded_message=f"**Old:**  \n{await display_text(command, quote_id, old_quote, settings)}  \n\n",
    )


async def quote_replace_command(command):
    """
    Replace the text of a quote
    :param command:
    :return:
    """

    if len(command.args) < 2 or not command.args[0].isdigit():
        await plugin.respond_notice(command, "Usage: `quote_replace <quote_id> <quote_text>`")
        return
    try:
        lines: list[dict] = parse_quote(command, command.args[0])
    except ParseError as err:
        await plugin.respond_notice(command, str(err))
        return
    await identify_users(command, lines)
    await change_lines(command, command.args[0], lines)


async def quote_del_annotations_command(command):
    """
    Remove all annotations from a quote
    :param command:
    :return:
    """

    if len(command.args) != 1 or not command.args[0].isdigit():
        await plugin.respond_notice(command, f"Usage: quote_del_annotations <id>")
        return
    if not (found := await find_quote(command, command.args[0])):
        return
    lines: list[dict] = [line for line in found[1]["lines"] if line["type"] != "annotation"]
    if len(lines) == len(found[1]["lines"]):
        await plugin.respond_notice(command, f"Quote {command.args[0]} has no annotations")
        return
    await change_lines(command, command.args[0], lines)


async def quote_undo_command(command):
    """
    Restore the lines of a quote before its last change
    :param command:
    :return:
    """

    if len(command.args) != 1 or not command.args[0].isdigit():
        await plugin.respond_notice(command, f"Usage: quote_undo <id>")
        return
    quote_id: str = command.args[0]
    if not (found := await find_quote(command, quote_id)):
        return
    store, quote = found
    if not quote.get("history"):
        await plugin.respond_notice(command, f"Quote {quote_id} hasn't been changed")
        return
    old_quote: dict = dict(quote)
    quote["lines"] = quote["history"].pop()["lines"]
    if not quote["history"]:
        del quote["history"]
    await store_store(store)
    settings: dict = room_settings(store, command.room.room_id)
    await plugin.respond_notice(
        command,
        await display_text(command, quote_id, quote, settings),
        expanded_message=f"**Undone:**  \n{await display_text(command, quote_id, old_quote, settings)}  \n\n",
    )


async def quote_delete_command(command):
    """
    Delete a quote, keeping it to be restored
    :param command: Command containing the delete_command
    :return:
    """

    if len(command.args) != 1 or not command.args[0].isdigit():
        await plugin.respond_notice(command, f"Usage: quote_delete <id>")
        return
    quote_id: str = command.args[0]
    if not (found := await find_quote(command, quote_id)):
        return
    store, quote = found
    if "deleted" in quote:
        await plugin.respond_notice(command, f"Quote {quote_id} is already deleted")
        return
    quote["deleted"] = {"by": command.event.sender, "at": now()}
    await store_store(store)
    await plugin.respond_notice(command, f"Quote {quote_id} deleted")


async def quote_restore_command(command):
    """
    Restore a deleted quote
    :param command: Command containing the restore_command
    :return:
    """

    if len(command.args) != 1 or not command.args[0].isdigit():
        await plugin.respond_notice(command, f"Usage: quote_restore <id>")
        return
    quote_id: str = command.args[0]
    if not (found := await find_quote(command, quote_id)):
        return
    store, quote = found
    if "deleted" not in quote:
        await plugin.respond_notice(command, f"Quote {quote_id} isn't deleted")
        return
    del quote["deleted"]
    await store_store(store)
    await plugin.respond_notice(command, f"Quote {quote_id} restored")


async def toggle_setting(command, name: str) -> bool:
    """
    Toggle a setting of the room
    :return: the new value
    """

    store: dict = await read_store()
    settings: dict = get_room(store, command.room.room_id)["settings"]
    value: bool = not settings.get(name, False)
    if value:
        settings[name] = True
    else:
        settings.pop(name, None)
    await store_store(store)
    return value


async def quote_links_command(command):
    """
    Toggle linking of nicknames in the room on or off
    :param command:
    :return:
    """

    await plugin.respond_notice(command, f"Nick linking: {await toggle_setting(command, 'nick_links')}")


async def quote_fuzzy_matching(command):
    """
    Toggle fuzzy matching of nicknames in the room on or off
    :param command:
    :return:
    """

    await plugin.respond_notice(command, f"Fuzzy matching for nick linking: {await toggle_setting(command, 'nick_links_fuzzy')}")


async def quote_stats_command(command):
    """
    Display various stats about the quotes of the room
    :param command:
    :return:
    """

    quotes: dict[str, dict] = visible_quotes(await read_store(), command.room.room_id)
    if not quotes:
        await plugin.respond_notice(command, "Error: no quotes stored")
        return

    full_output: bool = len(command.args) == 1 and command.args[0] == "full"
    quote_nicks: dict[str, list[str]] = {}
    lengths: dict[str, int] = {}
    reactions: dict[str, int] = {}
    ranks: dict[str, int] = {}
    for quote_id, quote in quotes.items():
        lengths[quote_id] = sum(len(line["text"]) for line in quote["lines"])
        reactions[quote_id] = sum(reaction_counts(quote).values())
        ranks[quote_id] = quote.get("legacy", {}).get("rank", 0)
        for line in quote["lines"]:
            if line.get("nick") is not None and quote_id not in quote_nicks.setdefault(line["nick"], []):
                quote_nicks[line["nick"]].append(quote_id)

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
    for count, nick in enumerate(sorted(quote_nicks, key=lambda n: len(quote_nicks[n]), reverse=True), start=1):
        ids: str = f" ({', '.join(quote_nicks[nick])})" if len(quote_nicks[nick]) < 10 else ""
        stats_details += f"{escape(nick)}: {len(quote_nicks[nick])}{ids}  \n"
        if not full_output and count >= 5:
            break

    if full_output:
        # split stats to build expandable message
        message: str = "".join(stats_details.splitlines(keepends=True)[0:5])
        expanded_message: str = "".join(stats_details.splitlines(keepends=True)[5:])
        await plugin.respond_notice(command, stats_message + message, expanded_message=expanded_message)
    else:
        await plugin.respond_notice(command, stats_message + stats_details)


async def quote_add_reaction(client: AsyncClient, room_id: str, event: UnknownEvent):
    """
    Count a reaction to one of the quotes posted last in the room, once per user and emoji
    :param client: AsyncClient:
    :param room_id: str:
    :param event: UnknownEvent
    :return:
    """

    relates_to: dict = event.source.get("content", {}).get("m.relates_to", {})
    if not relates_to.get("event_id") or not relates_to.get("key"):
        return
    store: dict = await read_store()
    room: dict = store["rooms"].get(room_id) or new_room()
    quote_id: str | None = next((posted["quote"] for posted in room["posted"] if posted["event_id"] == relates_to["event_id"]), None)
    # the reactions to quotes shared by other rooms are stored with the quote in the other room
    quote: dict | None = visible_quotes(store, room_id).get(quote_id) if quote_id else None
    if not quote:
        return
    # strip " <int>" from reactions to avoid tracking clicks on self-posted reactions
    reaction: str = re.sub(r"\s\d+", "", relates_to["key"])
    users: list[str] = quote.setdefault("reactions", {}).setdefault(reaction, [])
    if event.sender not in users:
        users.append(event.sender)
        await store_store(store)


def room_name(command, room_id: str) -> str:
    """
    :return: the name of a room the bot is in, followed by its id, or only its id
    """

    room = command.client.rooms.get(room_id)
    return f"{escape(room.display_name)} (`{room_id}`)" if room and room.display_name else f"`{room_id}`"


async def quote_share_command(command):
    """
    Share the quotes of the room with another room, which shows them, but can't change them. The sender and the bot need
    to be members of the other room. Without a room id, list the rooms the quotes are shared with and the rooms sharing
    their quotes with the room.
    :param command:
    :return:
    """

    room_id: str = command.room.room_id
    if len(command.args) == 0:
        store: dict = await read_store()
        shared_with: list[str] = store["rooms"].get(room_id, {}).get("shared_with", [])
        sharing: list[str] = sharing_rooms(store, room_id)
        message: str = ""
        if shared_with:
            message += "Quotes of this room are shared with:  \n" + "".join(f"- {room_name(command, other)}  \n" for other in shared_with)
        else:
            message += "Quotes of this room aren't shared with other rooms.  \n"
        if sharing:
            message += "This room shows the quotes of:  \n" + "".join(f"- {room_name(command, other)}  \n" for other in sharing)
        await plugin.respond_notice(command, message + "\nUsage: `quote_share <room id>`, `quote_unshare <room id>`")
        return

    other_id: str = command.args[0]
    if len(command.args) != 1 or not re.match(r"^![^`\s]+$", other_id):
        await plugin.respond_notice(command, "Usage: `quote_share <room id>`")
        return
    if other_id == room_id:
        await plugin.respond_notice(command, "Error: quotes can't be shared with the room itself")
        return
    if other_id not in command.client.rooms:
        await plugin.respond_notice(command, f"Error: I'm not in the room `{other_id}`, quotes not shared")
        return
    if not await plugin.is_user_id_in_room(command.client, other_id, command.event.sender):
        await plugin.respond_notice(command, f"Error: you're not in the room `{other_id}`, quotes not shared")
        return

    store = await read_store()
    shared_with = get_room(store, room_id).setdefault("shared_with", [])
    if other_id in shared_with:
        await plugin.respond_notice(command, f"Quotes of this room are already shared with {room_name(command, other_id)}")
        return
    shared_with.append(other_id)
    await store_store(store)
    await plugin.respond_notice(
        command, f"Quotes of this room are now shared with {room_name(command, other_id)}: they're shown there, but can only be changed here."
    )
    await plugin.send_notice(
        command.client,
        other_id,
        f"This room now shows the quotes of {room_name(command, room_id)}, shared by {escape(command.event.sender)}.",
        mention_users=False,
    )


async def quote_unshare_command(command):
    """
    Stop sharing the quotes of the room with another room
    :param command:
    :return:
    """

    if len(command.args) != 1:
        await plugin.respond_notice(command, "Usage: `quote_unshare <room id>`")
        return
    other_id: str = command.args[0]
    store: dict = await read_store()
    shared_with: list[str] = store["rooms"].get(command.room.room_id, {}).get("shared_with", [])
    if other_id not in shared_with:
        await plugin.respond_notice(command, f"Quotes of this room aren't shared with {room_name(command, other_id)}")
        return
    shared_with.remove(other_id)
    await store_store(store)
    await plugin.respond_notice(command, f"Quotes of this room are no longer shared with {room_name(command, other_id)}")


async def quote_replace_nick_command(command):
    """
    Replace a given nickname with another given nickname in ALL QUOTES of the room!
    This creates a backup of the plugin's data before replacing the nicks, and each quote's change can be undone.

    :param command:
    :return:
    """

    if not (len(command.args) == 2 or (len(command.args) == 3 and command.args[0] == "-s")):
        await plugin.respond_notice(
            command,
            f"Usage: `quote_replace_nick [-s] <old_nick> <new_nick>`  \n`-s` switch skips adding an annotation",
        )
        return

    no_comment: bool = command.args[0] == "-s"
    orig_nick, new_nick = command.args[-2:]
    if not active_quotes(await read_store(), command.room.room_id):
        await plugin.respond_notice(command, f"Error: no quotes stored")
        return
    # create a backup file, don't replace anything unless it is successful
    if not await plugin.backup_data():
        await plugin.respond_notice(command, f"Error creating backup file, nicks not replaced.")
        return
    new_user_id: str | None = await plugin.get_mx_user_id(command.client, command.room.room_id, new_nick)

    store: dict = await read_store()
    quotes: dict[str, dict] = get_room(store, command.room.room_id)["quotes"]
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
                if new_user_id:
                    line["user_id"] = new_user_id
        if count:
            if not no_comment:
                lines.insert(0, new_line("annotation", f"{new_nick} as {repr(orig_nick)}"))
            quote.setdefault("history", []).append({"by": command.event.sender, "at": now(), "lines": quote["lines"]})
            quote["lines"] = lines
            num_nicks += count
            quote_ids.append(quote_id)

    if quote_ids:
        await store_store(store)
    await plugin.respond_notice(
        command,
        f"**{num_nicks}** occurrences of **{repr(orig_nick)}** replaced by **{new_nick}** in **{len(quote_ids)}** quotes.",
        expanded_message=f"Affected quotes: {', '.join(quote_ids)}",
    )


setup()
