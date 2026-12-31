import asyncio
import datetime
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

from dataclasses import dataclass

import aiohttp
import feedparser  # noqa: F401  used by reader.py, the plugin isn't loaded without it

from smith_api import CommandContext, Context, MatrixRequestError, Plugin, TimerContext, UpgradeContext, UserError

# the plugin's logger, as ctx.log, for the functions without a context
logger = logging.getLogger("plugins.rss")


@dataclass
class Config:
    """rss.yaml"""

    # minutes between checks of the subscribed feeds, at least one
    check_interval: float = 5
    # the power level needed to add, remove and check feeds
    power_level: int = 50
    # new items posted per feed and check at most, older ones are counted only
    max_items: int = 5
    # the length of an item's preview at most, in characters
    preview_length: int = 300
    # feeds per room at most
    max_feeds: int = 20
    # feeds of all rooms at most
    max_feeds_total: int = 200
    # allow feeds on loopback, private and other non-public addresses
    allow_private_addresses: bool = False


plugin = Plugin("rss", category="General", description="Subscribe to RSS and Atom feeds and post their new items", config=Config)

# time to wait for a feed's server
FETCH_TIMEOUT_SECONDS = 20
# feeds larger than this aren't read
MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
# feeds fetched at the same time
MAX_CONCURRENT_FETCHES = 5
# reads a feed in a process of its own, with limits of time and memory
READER = Path(__file__).with_name("reader.py")
# feeds read at the same time, each may take the memory reader.py allows
MAX_CONCURRENT_READS = 2
# time to wait for the reader, longer than the CPU time it allows itself
READ_TIMEOUT_SECONDS = 30
# keys of seen items kept per feed (id, link, title with date), more than feeds usually contain
MAX_SEEN_IDS = 1500
# what's stored of a feed comes from its server, or from who adds it, and may be of any length
# bytes of a key in rss.json at most, a hash is kept instead of longer ones
MAX_KEY_BYTES = 100
# characters of a feed's title and label, longer ones are cut off
MAX_NAME_LENGTH = 100
# characters of a feed's address, longer ones are refused, longer links are shown as text only
MAX_URL_LENGTH = 2000
# characters of the link to a feed's website, longer ones are left out
MAX_LINK_LENGTH = 1000
# characters of ETag and Last-Modified, longer ones aren't kept: the feed is then downloaded with each check
MAX_VALIDATOR_LENGTH = 1000
# maximum length of a message's markdown, events are limited to 64KiB including the HTML version and encryption
MAX_MESSAGE_LENGTH = 16000
# maximum length of the message about a feed that couldn't be checked
MAX_ERROR_LENGTH = 200
# characters kept in urls of links, all others are percent-encoded
URL_SAFE = ":/?#[]@!$&'()*+,;=%~"
USER_AGENT = "nio-smith rss plugin (+https://code.pack.rocks/alturiak/nio-smith)"

# characters formatting text anywhere in markdown
MARKDOWN_INLINE = re.compile(r"([\\`*_\[\]<>&~|])")
# markers of headings, lists and quotes, only formatting text at the start of a line
MARKDOWN_LINE_START = re.compile(r"^(\s*)([#>+\-=])")
MARKDOWN_ORDERED_LIST = re.compile(r"^(\s*\d+)([.)])")

type Feed = dict[str, Any]

reading = asyncio.Semaphore(MAX_CONCURRENT_READS)


@dataclass
class ParsedFeed:
    """A feed as read by reader.py"""

    # title and link
    feed: dict[str, str]
    # its items, see read_entry() of reader.py
    entries: list[dict[str, Any]]
    # the number of all its items, also of those left out if there are very many
    total: int


class FeedError(Exception):
    """A feed couldn't be fetched or read, the message can be shown to users"""


# --- formatting


def escape(text: str, line_start: bool = False) -> str:
    """
    Escape text taken from a feed, so that it's shown as it is instead of being formatted as markdown
    :param text: the text
    :param line_start: True if the text starts a line, where markers of lists, headings and quotes have to be escaped too
    :return: the escaped text
    """

    text = MARKDOWN_INLINE.sub(r"\\\1", text)
    if line_start:
        if MARKDOWN_ORDERED_LIST.match(text):
            return MARKDOWN_ORDERED_LIST.sub(r"\1\\\2", text)
        return MARKDOWN_LINE_START.sub(r"\1\\\2", text)
    return text


def link(text: str, url: str | None) -> str:
    """
    Markdown link, or just the escaped text if the url isn't a web link or very long
    :param text: the link's text, unescaped
    :param url: the link's target
    :return: the link
    """

    # urlsplit() keeps the last 128 addresses in memory
    if not url or len(url) > MAX_URL_LENGTH or urlsplit(url).scheme not in ("http", "https"):
        return escape(text)
    # in angle brackets, the url may contain parentheses, but no spaces or angle brackets
    return f"[{escape(text)}](<{quote(url, safe=URL_SAFE)}>)"


def short_key(key: str) -> str:
    """
    A key as it's stored: feeds may have ids, links and titles of several MB
    :param key: an item's id, link or title with its date, or a stored key, also of earlier versions, which kept them whole
    :return: the key, or its hash if it's long. Unchanged if it has been shortened already
    """

    # as it's written: quotes and control characters take more bytes than one
    if len(json.dumps(key, ensure_ascii=False).encode("utf-8", "surrogatepass")) <= MAX_KEY_BYTES:
        return key
    return f"sha256:{hashlib.sha256(key.encode('utf-8', 'surrogatepass')).hexdigest()}"


def shortened(feed: dict[str, Any]) -> dict[str, Any]:
    """
    A subscription as it's stored
    :param feed: the subscription, stays unchanged
    :return: the subscription, nothing in it is longer than needed
    """

    short: dict[str, Any] = dict(feed)
    for name in ("title", "label"):
        if len(value := feed.get(name) or "") > MAX_NAME_LENGTH:
            # not again if it has been cut off already
            short[name] = value[: MAX_NAME_LENGTH - 1].rstrip() + "…"
    for name, length in (("link", MAX_LINK_LENGTH), ("etag", MAX_VALIDATOR_LENGTH), ("modified", MAX_VALIDATOR_LENGTH)):
        # a part of it would be wrong
        if len(quote(str(feed.get(name) or ""), safe=URL_SAFE, errors="replace")) > length:
            short[name] = None
    if feed.get("error"):
        short["error"] = feed["error"][:MAX_ERROR_LENGTH]
    short["seen"] = list(dict.fromkeys(map(short_key, feed.get("seen") or [])))
    return short


def entry_keys(entry: dict[str, Any]) -> list[str]:
    """
    Identify a feed's item. Some feeds change their items' ids or links, so an item counts as seen if any of its keys is
    known
    :param entry: the item, see read_entry() of reader.py
    :return: its id or guid, its link and its title with its date, if it has them
    """

    keys: list[str] = [str(key) for key in (entry.get("id"), entry.get("link")) if key]
    title: str = " ".join(str(entry.get("title") or "").split())
    if published := entry.get("published") or entry.get("updated"):
        keys.append(f"{title}|{published}")
    return list(dict.fromkeys(map(short_key, keys))) or [short_key(title)]


def newest_time(entries: list[dict[str, Any]], newest: float | None = None) -> float | None:
    """
    Time of the most recent of a feed's items
    :param entries: the items, see read_entry() of reader.py
    :param newest: the time of the most recent item seen before, timestamp
    :return: the most recent time of all, timestamp, None if no item has a date
    """

    times: list[float] = [published.timestamp() for entry in entries if (published := entry_time(entry))]
    if newest is not None:
        times.append(newest)
    return max(times, default=None)


def entry_time(entry: dict[str, Any]) -> datetime.datetime | None:
    """
    Time an item has been published or last updated
    :param entry: the item, see read_entry() of reader.py
    :return: the time in the bot's time zone, None if the feed doesn't tell
    """

    return datetime.datetime.fromtimestamp(entry["time"]) if entry["time"] is not None else None


def compose_item(config: Config, entry: dict[str, Any]) -> str:
    """
    Format a feed's item: its title as a link, a preview of its summary, its author and date
    :param entry: the item, see read_entry() of reader.py
    :return: the item's lines
    """

    title: str = " ".join(str(entry.get("title") or "").split()) or "(untitled)"
    lines: list[str] = [f"**{link(title, entry.get('link'))}**"]

    if preview := entry["preview"]:
        # feeds often repeat the title as summary
        if preview != title:
            lines.append(escape(preview, line_start=True))

    if details := item_details(entry):
        lines.append(details)

    return "  \n".join(lines)


def item_details(entry: dict[str, Any]) -> str:
    """
    Author and date of a feed's item
    :param entry: the item, see read_entry() of reader.py
    :return: the details in italics, empty if the item has neither
    """

    details: list[str] = []
    if author := " ".join(str(entry.get("author") or "").split()):
        details.append(escape(author))
    if published := entry_time(entry):
        details.append(published.strftime("%Y-%m-%d %H:%M"))
    return f"*{' · '.join(details)}*" if details else ""


def compose_title(feed: Feed, entry: dict[str, Any]) -> str:
    """
    Format a feed's item in one line, for feeds showing titles only: the feed's name, the item's title as a link, its author
    and date
    :param feed: the subscribed feed
    :param entry: the item, see read_entry() of reader.py
    :return: the line
    """

    title: str = " ".join(str(entry.get("title") or "").split()) or "(untitled)"
    line: str = f"**{link(feed_name(feed), feed.get('link'))}**: {link(title, entry.get('link'))}"
    if details := item_details(entry):
        line += f" · {details}"
    return line


def feed_name(feed: Feed) -> str:
    """
    Name of a subscribed feed
    :param feed:
    :return: its label, its title if it has none, or its url
    """

    return feed.get("label") or feed.get("title") or feed["url"]


def compose_message(config: Config, feed: Feed, entries: list[dict[str, Any]]) -> str:
    """
    Format a message about a feed's new items, the most recent first, one line each for feeds showing titles only. If there
    are more than max_items or the message gets too long, the oldest ones are left out
    :param feed: the subscribed feed
    :param entries: its new items, newest first
    :return: the message
    """

    max_items: int = max(int(config.max_items), 1)
    shown: list[dict[str, Any]] = entries[:max_items]
    while True:
        count: int = len(entries)
        hidden: int = count - len(shown)
        if feed.get("titles_only"):
            lines: list[str] = [compose_title(feed, entry) for entry in shown]
            if hidden:
                lines.append(f"*{hidden} older new item{'s' if hidden != 1 else ''} not shown*")
            message: str = "  \n".join(lines)
            if len(message) <= MAX_MESSAGE_LENGTH or len(shown) == 1:
                return message[:MAX_MESSAGE_LENGTH]
            shown = shown[:-1]
            continue
        header: str = f"**{link(feed_name(feed), feed.get('link'))}**: {count} new item{'s' if count != 1 else ''}"
        message = header + "\n\n" + "\n\n".join(compose_item(config, entry) for entry in shown)
        if hidden:
            message += f"\n\n*{hidden} older new item{'s' if hidden != 1 else ''} not shown*"
        if len(message) <= MAX_MESSAGE_LENGTH or len(shown) == 1:
            return message[:MAX_MESSAGE_LENGTH]
        shown = shown[:-1]


# --- fetching


async def check_address(url: str, allow_private: bool):
    """
    Refuse urls that aren't http(s), or whose host resolves to a loopback, private or otherwise non-public address, unless
    allow_private_addresses is set: the feed's content is posted to the room, which mustn't reveal services of the
    bot's network
    :param url: the url
    :return:
    :raises FeedError: if the url is refused
    """

    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FeedError("only http and https urls are supported")
    if allow_private:
        return

    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError) as err:
        raise FeedError(f"can't resolve {parts.hostname}") from err
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0].split("%")[0])
        if not ip.is_global:
            raise FeedError(f"{parts.hostname} is not a public address")


class PublicResolver(aiohttp.ThreadedResolver):
    """
    Resolves host names for connections, refusing non-public addresses: check_address() resolves the name separately, a server
    could give it another address than the connection
    """

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> list[Any]:
        results = await super().resolve(host, port, family)
        if not all(ipaddress.ip_address(result["host"].split("%")[0]).is_global for result in results):
            raise OSError(f"{host} is not a public address")
        return results


def connector(allow_private: bool) -> aiohttp.TCPConnector:
    return aiohttp.TCPConnector() if allow_private else aiohttp.TCPConnector(resolver=PublicResolver())


async def fetch_feed(url: str, config: Config, etag: str | None = None, modified: str | None = None) -> tuple[ParsedFeed, str | None, str | None] | None:
    """
    Fetch and parse a feed
    :param url: the feed's url
    :param config: whether feeds on non-public addresses are allowed, and the length of previews
    :param etag: ETag of the last response, to only get the feed if it has changed
    :param modified: Last-Modified of the last response, to only get the feed if it has changed
    :return: the parsed feed with the response's ETag and Last-Modified, or None if it hasn't changed
    :raises FeedError: if the feed couldn't be fetched or isn't a feed
    """

    headers: dict[str, str] = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*;q=0.1"}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified

    try:
        async with aiohttp.ClientSession(
            connector=connector(config.allow_private_addresses), timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS), headers=headers
        ) as session:
            # redirects are followed here, so that their targets are checked as well
            for _ in range(MAX_REDIRECTS + 1):
                await check_address(url, config.allow_private_addresses)
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308) and "Location" in response.headers:
                        url = urljoin(url, response.headers["Location"])
                        continue
                    if response.status == 304:
                        return None
                    if response.status != 200:
                        raise FeedError(f"HTTP status {response.status}")
                    # read() of the stream only returns what has arrived so far, larger feeds come in several chunks
                    body: bytearray = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        body += chunk
                        if len(body) > MAX_FEED_BYTES:
                            raise FeedError(f"the feed is larger than {MAX_FEED_BYTES // 1024 // 1024} MiB")
                    content_type: str = response.headers.get("Content-Type", "")
                    # those that aren't UTF-8 couldn't be sent back
                    new_etag, new_modified = (
                        value if value and value == value.encode(errors="replace").decode() else None
                        for value in (response.headers.get("ETag"), response.headers.get("Last-Modified"))
                    )
                    break
            else:
                raise FeedError("too many redirects")
    except TimeoutError as err:
        raise FeedError(f"no response within {FETCH_TIMEOUT_SECONDS}s") from err
    except aiohttp.ClientError as err:
        raise FeedError(f"connection failed ({type(err).__name__})") from err
    except ValueError as err:
        # e.g. redirected to a malformed url
        raise FeedError(f"invalid address ({err})") from err

    return await read_feed(bytes(body), url, content_type, int(config.preview_length)), new_etag, new_modified


async def read_feed(body: bytes, url: str, content_type: str, preview_length: int) -> ParsedFeed:
    """
    Read a feed in a process of its own: a crafted one could keep the whole bot from running for hours, also in a thread, or
    take all of its memory
    :param body: the feed
    :param url: its address
    :param content_type: the header its server has sent
    :param preview_length: maximum length of the items' previews
    :return: the feed
    :raises FeedError: if it isn't a feed, or takes too long or too much memory
    """

    request: bytes = json.dumps({"url": url, "content_type": content_type, "preview_length": preview_length}).encode()
    async with reading:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-B",
            "-P",
            str(READER),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            # the modules the bot uses, wherever they're installed
            env={**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)},
        )
        try:
            async with asyncio.timeout(READ_TIMEOUT_SECONDS):
                output, _ = await process.communicate(request + b"\n" + body)
        except TimeoutError as err:
            raise FeedError("it takes too long to read") from err
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
    if not output:
        # ended by the system
        raise FeedError("it takes too long to read" if process.returncode else "it can't be read")
    result: dict[str, Any] = json.loads(output)
    if result.get("error") == "MemoryError":
        raise FeedError("it takes too much memory to read")
    if result.get("error"):
        raise FeedError(f"unexpected error ({result['error']})")
    if not result["is_feed"]:
        raise FeedError("not an RSS or Atom feed")
    return ParsedFeed(result["feed"], result["entries"], result["total"])


def new_entries(parsed: ParsedFeed, seen: list[str], newest: float | None = None) -> list[dict[str, Any]]:
    """
    Items of a feed that haven't been seen yet: none of their keys is known, and they aren't older than the
    most recent item seen before, e.g. old items whose id has changed. Items as old as it are new, as feeds often give
    times in seconds or minutes only
    :param parsed: the feed
    :param seen: keys of the items seen before
    :param newest: time of the most recent item seen before, timestamp
    :return: the new items, newest first
    """

    known: set[str] = set(map(short_key, seen))
    entries: list[dict[str, Any]] = [
        entry
        for entry in parsed.entries
        if not known.intersection(entry_keys(entry)) and (newest is None or not (published := entry_time(entry)) or published.timestamp() >= newest)
    ]
    # feeds usually list their newest items first, those without dates keep this order
    if all(entry_time(entry) for entry in entries):
        entries.sort(key=lambda entry: entry_time(entry), reverse=True)
    return entries


def remember(parsed: ParsedFeed, seen: list[str]) -> list[str]:
    """
    Keys of seen items after reading a feed: those of the feed's current items first, then those seen before
    :param parsed: the feed
    :param seen: keys of the items seen before
    :return: the keys to store
    """

    return list(dict.fromkeys([key for entry in parsed.entries for key in entry_keys(entry)] + [short_key(key) for key in seen]))[:MAX_SEEN_IDS]


def update_details(feed: Feed, parsed: ParsedFeed, etag: str | None, modified: str | None):
    """
    Store a feed's title, website and cache validators
    :param feed: the subscribed feed
    :param parsed: the feed
    :param etag:
    :param modified:
    :return:
    """

    feed["title"] = " ".join(str(parsed.feed.get("title") or "").split()) or feed.get("title")
    feed["link"] = parsed.feed.get("link") or feed.get("link")
    feed["etag"], feed["modified"] = etag, modified


# --- data


async def read_feeds(ctx: Context) -> dict[str, dict[str, Feed]]:
    """
    :return: the subscribed feeds by room id and url
    """

    return await ctx.data.get("feeds") or {}


@plugin.on_start
async def shorten_feeds(ctx: Context):
    """Shorten what earlier versions have stored, also of feeds that don't change or can't be fetched anymore"""

    feeds: dict[str, dict[str, Feed]] = await read_feeds(ctx)
    try:
        # only written if it makes a difference
        await ctx.data.set("feeds", {room_id: {url: shortened(feed) for url, feed in found.items()} for room_id, found in feeds.items()})
    except OSError as err:
        # the plugin works nevertheless, the core has logged it
        ctx.log.warning(f"The stored feeds stay as they are: {err}")


@plugin.on_room_upgrade
async def migrate_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """Move the subscriptions of an upgraded room to its replacement"""

    feeds: dict[str, dict[str, Feed]] = await read_feeds(ctx)
    if old_room_id in feeds:
        moved: dict[str, Feed] = feeds.pop(old_room_id)
        feeds[new_room_id] = moved | feeds.get(new_room_id, {})
        await ctx.data.set("feeds", feeds)
    return []


# --- commands

NO_FEEDS: str = "This room isn't subscribed to any feeds. Add one with `rss_add [--titles] <url> [label]`."
TITLES_FLAG: str = "--titles"


def find_feed(room_feeds: dict[str, Feed], url: str) -> Feed | None:
    """
    A feed of a room, given by its url or its number in rss_list
    :param room_feeds: the room's feeds by url
    :param url: the url or number
    :return: the feed, None if the room isn't subscribed to it
    """

    urls: list[str] = list(room_feeds)
    if url.isdigit() and 1 <= int(url) <= len(urls):
        url = urls[int(url) - 1]
    return room_feeds.get(url)


@plugin.command(power_level=lambda config: config.power_level)
async def rss_add(ctx: CommandContext, *args: str):
    """
    `rss_add [--titles] <url> [label]` - subscribe this room to a feed

    Its most recent item is posted, its current items are marked as seen: only items added later are posted. With
    `--titles`, new items are posted in one line each, with their title, author and date.
    """

    titles_only: bool = bool(args) and args[0] == TITLES_FLAG
    if titles_only:
        args = args[1:]
    if not args or not urlsplit(args[0]).scheme:
        raise UserError(
            "Usage: `rss_add [--titles] <url> [label]`, e.g. `rss_add https://blackmesa.example.org/feed.xml Black Mesa blog`, "
            "with `--titles` to post only the titles of new items"
        )

    url: str = args[0]
    if len(url) > MAX_URL_LENGTH:
        raise UserError(f"Could not subscribe: the address has more than {MAX_URL_LENGTH} characters.")
    label: str = " ".join(args[1:])
    room_id: str = ctx.room.id
    feeds: dict[str, dict[str, Feed]] = await read_feeds(ctx)
    room_feeds: dict[str, Feed] = feeds.get(room_id, {})
    if url in room_feeds:
        raise UserError(f"This room is subscribed to {escape(feed_name(room_feeds[url]))} already.")
    if len(room_feeds) >= int(ctx.config.max_feeds):
        raise UserError(f"This room is subscribed to {len(room_feeds)} feeds, the maximum. Remove one first.")
    if sum(len(others) for others in feeds.values()) >= int(ctx.config.max_feeds_total):
        raise UserError("The bot checks as many feeds as it may already (max_feeds_total).")

    try:
        result = await fetch_feed(url, ctx.config)
    except FeedError as err:
        raise UserError(f"Could not subscribe to {escape(url)}: {escape(str(err))}")
    parsed, etag, modified = result

    feed: Feed = {
        "url": url,
        "label": label,
        "added_by": ctx.event.sender,
        "added": time.time(),
        "seen": remember(parsed, []),
        "newest": newest_time(parsed.entries),
        "error": None,
        "titles_only": titles_only,
    }
    update_details(feed, parsed, etag, modified)
    feed = shortened(feed)
    feeds.setdefault(room_id, {})[url] = feed
    await ctx.data.set("feeds", feeds)

    count: int = parsed.total
    message: str = f"Subscribed to **{link(feed_name(feed), feed.get('link'))}** ({count} item{'s' if count != 1 else ''}). New items will be posted here."
    if parsed.entries:
        latest: dict[str, Any] = new_entries(parsed, [])[0]
        message += "\n\nThe most recent item:\n\n" + (compose_title(feed, latest) if titles_only else compose_item(ctx.config, latest))
    await ctx.reply(message[:MAX_MESSAGE_LENGTH], link_previews=False)


@plugin.command(power_level=lambda config: config.power_level)
async def rss_remove(ctx: CommandContext, *args: str):
    """`rss_remove <url or number>` - unsubscribe this room from a feed"""

    if len(args) != 1:
        raise UserError("Usage: `rss_remove <url or number>`, see `rss_list` for the numbers")

    feeds: dict[str, dict[str, Feed]] = await read_feeds(ctx)
    room_feeds: dict[str, Feed] = feeds.get(ctx.room.id, {})
    if not (feed := find_feed(room_feeds, args[0])):
        raise UserError(f"This room isn't subscribed to {escape(args[0])}.")

    del room_feeds[feed["url"]]
    if not room_feeds:
        del feeds[ctx.room.id]
    await ctx.data.set("feeds", feeds)
    await ctx.reply(f"Unsubscribed from {escape(feed_name(feed))}.")


@plugin.command(power_level=lambda config: config.power_level)
async def rss_titles(ctx: CommandContext, *args: str):
    """
    `rss_titles <url or number> [on|off]` - post only the titles of a feed's new items, or with previews again

    With `on`, the default, new items are posted in one line each, with the feed's name, their title, author and date.
    """

    if len(args) not in (1, 2) or (len(args) == 2 and args[1].lower() not in ("on", "off")):
        raise UserError("Usage: `rss_titles <url or number> [on|off]`, see `rss_list` for the numbers")

    feeds: dict[str, dict[str, Feed]] = await read_feeds(ctx)
    if not (feed := find_feed(feeds.get(ctx.room.id, {}), args[0])):
        raise UserError(f"This room isn't subscribed to {escape(args[0])}.")

    feed["titles_only"] = len(args) == 1 or args[1].lower() == "on"
    await ctx.data.set("feeds", feeds)
    if feed["titles_only"]:
        await ctx.reply(f"New items of {escape(feed_name(feed))} are posted with their titles only.")
    else:
        await ctx.reply(f"New items of {escape(feed_name(feed))} are posted with previews.")


@plugin.command()
async def rss_list(ctx: CommandContext):
    """List the feeds this room is subscribed to"""

    room_feeds: dict[str, Feed] = (await read_feeds(ctx)).get(ctx.room.id, {})
    if not room_feeds:
        await ctx.reply(NO_FEEDS)
        return

    interval = ctx.config.check_interval
    lines: list[str] = [f"**Feeds of this room** (checked every {'minute' if interval == 1 else f'{interval} minutes'})  "]
    for number, feed in enumerate(room_feeds.values(), start=1):
        line: str = f"{number}. {link(feed_name(feed), feed.get('link'))}: {escape(feed['url'])}"
        if feed.get("titles_only"):
            line += " (titles only)"
        if feed.get("error"):
            line += f" ⚠️ {escape(feed['error'])}"
        lines.append(line)
    await ctx.reply("\n".join(lines), link_previews=False)


@plugin.command(power_level=lambda config: config.power_level)
async def rss_check(ctx: CommandContext):
    """Check this room's feeds for new items now"""

    if not (await read_feeds(ctx)).get(ctx.room.id):
        await ctx.reply(NO_FEEDS)
        return

    checked: list[tuple[str, Feed, int]] = await check_feeds(ctx, [ctx.room.id])
    new: int = sum(count for _, _, count in checked)
    lines: list[str] = [
        f"Checked {len(checked)} feed{'s' if len(checked) != 1 else ''}: " + (f"{new} new item{'s' if new != 1 else ''}." if new else "no new items.")
    ]
    lines += [f"⚠️ {escape(feed_name(feed))}: {escape(feed['error'])}" for _, feed, _ in checked if feed.get("error")]
    await ctx.reply("  \n".join(lines))


# --- timer


@plugin.every(lambda config: datetime.timedelta(minutes=max(float(config.check_interval), 1)))
async def check_all_feeds(ctx: TimerContext):
    """Check all subscribed feeds and post their new items"""

    await check_feeds(ctx)


async def check_feeds(ctx: Context, room_ids: list[str] | None = None) -> list[tuple[str, Feed, int]]:
    """
    Fetch the subscribed feeds and post their new items to the rooms subscribed to them. Each url is fetched once, also if
    several rooms are subscribed to it
    :param room_ids: only check the feeds of these rooms, all if None
    :return: the checked subscriptions: room, feed and the number of new items posted
    """

    feeds: dict[str, dict[str, Feed]] = await read_feeds(ctx)
    # rooms the bot has left keep their subscriptions, e.g. if it's invited again, but aren't checked
    subscriptions: list[tuple[str, Feed]] = [
        (room_id, feed)
        for room_id, room_feeds in feeds.items()
        if ctx.bot.is_in_room(room_id) and (room_ids is None or room_id in room_ids)
        for feed in room_feeds.values()
    ]
    if not subscriptions:
        return []

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)

    async def fetch(url: str, etag: str | None, modified: str | None) -> tuple[ParsedFeed, str | None, str | None] | None | FeedError:
        async with semaphore:
            try:
                return await fetch_feed(url, ctx.config, etag, modified)
            except FeedError as err:
                return err
            except Exception as err:
                # the other feeds are still checked
                ctx.log.exception(f"Checking feed {url} failed:")
                return FeedError(f"unexpected error ({type(err).__name__})")

    # the cache validators are only sent if all subscriptions of a url have the same ones, e.g. not if posting the new
    # items failed in one of the rooms: the server would answer that nothing has changed, and they'd never be posted
    validators: dict[str, set[tuple[str | None, str | None]]] = {}
    for _, feed in subscriptions:
        validators.setdefault(feed["url"], set()).add((feed.get("etag"), feed.get("modified")))
    urls: list[str] = list(validators)
    results = await asyncio.gather(*(fetch(url, *(next(iter(validators[url])) if len(validators[url]) == 1 else (None, None))) for url in urls))
    by_url = dict(zip(urls, results))

    checked: list[tuple[str, Feed, int]] = []
    for room_id, feed in subscriptions:
        # the rest of the bot gets its turn after each feed: comparing its items with those seen before takes a while
        await asyncio.sleep(0)
        result = by_url[feed["url"]]
        if isinstance(result, FeedError):
            error: str = str(result)[:MAX_ERROR_LENGTH]
            if feed.get("error") != error:
                ctx.log.warning(f"Could not check feed {feed['url']} for {room_id}: {error}")
            feed["error"] = error
            checked.append((room_id, feed, 0))
            continue
        feed["error"] = None
        if result is None:
            # not modified since the last check
            checked.append((room_id, feed, 0))
            continue

        parsed, etag, modified = result
        entries: list[dict[str, Any]] = new_entries(parsed, feed.get("seen", []), feed.get("newest"))
        if entries:
            # the title of a feed that has been renamed
            feed["title"] = " ".join(str(parsed.feed.get("title") or "").split()) or feed.get("title")
            feed.update(shortened(feed))
            try:
                await ctx.send(room_id, compose_message(ctx.config, feed, entries), link_previews=False)
            except MatrixRequestError as err:
                ctx.log.warning(f"Could not post the new items of {feed['url']} to {room_id}: {err}")
                # the items stay unseen and the cache validators unchanged, so they're posted with the next check
                feed["error"] = "the new items couldn't be posted"
                checked.append((room_id, feed, 0))
                continue
        update_details(feed, parsed, etag, modified)
        feed["seen"] = remember(parsed, feed.get("seen", []))
        feed["newest"] = newest_time(parsed.entries, feed.get("newest"))
        feed.update(shortened(feed))
        checked.append((room_id, feed, len(entries)))

    await ctx.data.set("feeds", feeds)
    return checked
