import asyncio
import calendar
import datetime
import ipaddress
import logging
import re
import socket
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import aiohttp
import feedparser
from nio import AsyncClient

from core.bot_commands import Command
from core.plugin import Plugin

logger = logging.getLogger(__name__)

plugin = Plugin("rss", "General", "Subscribe to RSS and Atom feeds and post their new items")

# time to wait for a feed's server
FETCH_TIMEOUT_SECONDS = 20
# feeds larger than this aren't read
MAX_FEED_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
# feeds fetched at the same time
MAX_CONCURRENT_FETCHES = 5
# keys of seen items kept per feed (id, link, title with date), more than feeds usually contain
MAX_SEEN_IDS = 1500
# maximum length of a message's markdown, events are limited to 64KiB including the HTML version and encryption
MAX_MESSAGE_LENGTH = 16000
# characters kept in urls of links, all others are percent-encoded
URL_SAFE = ":/?#[]@!$&'()*+,;=%~"
USER_AGENT = "nio-smith rss plugin (+https://code.pack.rocks/alturiak/nio-smith)"

# characters formatting text anywhere in markdown
MARKDOWN_INLINE = re.compile(r"([\\`*_\[\]<>&~|])")
# markers of headings, lists and quotes, only formatting text at the start of a line
MARKDOWN_LINE_START = re.compile(r"^(\s*)([#>+\-=])")
MARKDOWN_ORDERED_LIST = re.compile(r"^(\s*\d+)([.)])")

type Feed = dict[str, Any]


def setup():
    plugin.add_config("check_interval", default_value=5)
    plugin.add_config("power_level", default_value=50)
    plugin.add_config("max_items", default_value=5)
    plugin.add_config("preview_length", default_value=300)
    plugin.add_config("max_feeds", default_value=20)
    plugin.add_config("allow_private_addresses", default_value=False)

    power_level: int = plugin.read_config("power_level")
    plugin.add_command("rss_add", rss_add, "`rss_add <url> [label]` - subscribe this room to a feed", power_level=power_level)
    plugin.add_command("rss_remove", rss_remove, "`rss_remove <url or number>` - unsubscribe this room from a feed", power_level=power_level)
    plugin.add_command("rss_list", rss_list, "List the feeds this room is subscribed to")
    plugin.add_command("rss_check", rss_check, "Check this room's feeds for new items now", power_level=power_level)
    plugin.add_timer(check_feeds, frequency=datetime.timedelta(minutes=max(float(plugin.read_config("check_interval")), 1)))
    plugin.add_room_upgrade_handler(migrate_room)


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
    Markdown link, or just the escaped text if the url isn't a web link
    :param text: the link's text, unescaped
    :param url: the link's target
    :return: the link
    """

    if not url or urlsplit(url).scheme not in ("http", "https"):
        return escape(text)
    # in angle brackets, the url may contain parentheses, but no spaces or angle brackets
    return f"[{escape(text)}](<{quote(url, safe=URL_SAFE)}>)"


class TextExtractor(HTMLParser):
    """Text of an HTML fragment, e.g. the summary of a feed item"""

    BLOCK_TAGS = {"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre"}
    SKIPPED_TAGS = {"script", "style"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping: int = 0

    def handle_starttag(self, tag: str, attrs):
        if tag in self.SKIPPED_TAGS:
            self.skipping += 1
        elif tag in self.BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str):
        if tag in self.SKIPPED_TAGS and self.skipping:
            self.skipping -= 1
        elif tag in self.BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str):
        if not self.skipping:
            self.parts.append(data)


def preview_text(html: str, length: int) -> str:
    """
    Plain text of an item's summary or content, shortened at a word boundary
    :param html: the summary, HTML or plain text
    :param length: maximum length of the preview
    :return: the preview, empty if there's no text
    """

    extractor = TextExtractor()
    try:
        extractor.feed(html)
        extractor.close()
        text: str = "".join(extractor.parts)
    except Exception:
        text = html
    text = " ".join(text.split())
    if len(text) <= length:
        return text
    shortened: str = text[:length].rsplit(" ", 1)[0] if " " in text[:length] else text[:length]
    return shortened.rstrip(" .,;:-") + "…"


def entry_keys(entry: dict[str, Any]) -> list[str]:
    """
    Identify a feed's item. Some feeds change their items' ids or links, so an item counts as seen if any of its keys is
    known
    :param entry: the item as parsed by feedparser
    :return: its id or guid, its link and its title with its date, if it has them
    """

    keys: list[str] = [str(key) for key in (entry.get("id"), entry.get("link")) if key]
    title: str = " ".join(str(entry.get("title") or "").split())
    if published := entry.get("published") or entry.get("updated"):
        keys.append(f"{title}|{published}")
    return list(dict.fromkeys(keys)) or [title]


def newest_time(entries: list[dict[str, Any]], newest: float | None = None) -> float | None:
    """
    Time of the most recent of a feed's items
    :param entries: the items as parsed by feedparser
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
    :param entry: the item as parsed by feedparser
    :return: the time in the bot's time zone, None if the feed doesn't tell
    """

    parsed: time.struct_time | None = entry.get("published_parsed") or entry.get("updated_parsed")
    if not parsed:
        return None
    try:
        return datetime.datetime.fromtimestamp(calendar.timegm(parsed))
    except (OverflowError, ValueError, OSError):
        return None


def compose_item(entry: dict[str, Any]) -> str:
    """
    Format a feed's item: its title as a link, a preview of its summary, its author and date
    :param entry: the item as parsed by feedparser
    :return: the item's lines
    """

    title: str = " ".join(str(entry.get("title") or "").split()) or "(untitled)"
    lines: list[str] = [f"**{link(title, entry.get('link'))}**"]

    summary: str = str(entry.get("summary") or "")
    if not summary and entry.get("content"):
        summary = str(entry["content"][0].get("value", ""))
    if preview := preview_text(summary, int(plugin.read_config("preview_length"))):
        # feeds often repeat the title as summary
        if preview != title:
            lines.append(escape(preview, line_start=True))

    details: list[str] = []
    if author := " ".join(str(entry.get("author") or "").split()):
        details.append(escape(author))
    if published := entry_time(entry):
        details.append(published.strftime("%Y-%m-%d %H:%M"))
    if details:
        lines.append(f"*{' · '.join(details)}*")

    return "  \n".join(lines)


def feed_name(feed: Feed) -> str:
    """
    Name of a subscribed feed
    :param feed:
    :return: its label, its title if it has none, or its url
    """

    return feed.get("label") or feed.get("title") or feed["url"]


def compose_message(feed: Feed, entries: list[dict[str, Any]]) -> str:
    """
    Format a message about a feed's new items, the most recent first. If there are more than max_items or the message gets
    too long, the oldest ones are left out
    :param feed: the subscribed feed
    :param entries: its new items, newest first
    :return: the message
    """

    max_items: int = max(int(plugin.read_config("max_items")), 1)
    shown: list[dict[str, Any]] = entries[:max_items]
    while True:
        count: int = len(entries)
        header: str = f"**{link(feed_name(feed), feed.get('link'))}**: {count} new item{'s' if count != 1 else ''}"
        message: str = header + "\n\n" + "\n\n".join(compose_item(entry) for entry in shown)
        if hidden := count - len(shown):
            message += f"\n\n*{hidden} older new item{'s' if hidden != 1 else ''} not shown*"
        if len(message) <= MAX_MESSAGE_LENGTH or len(shown) == 1:
            return message[:MAX_MESSAGE_LENGTH]
        shown = shown[:-1]


# --- fetching


async def check_address(url: str):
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
    if plugin.read_config("allow_private_addresses"):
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


async def fetch_feed(url: str, etag: str | None = None, modified: str | None = None) -> tuple[Any, str | None, str | None] | None:
    """
    Fetch and parse a feed
    :param url: the feed's url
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
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS), headers=headers) as session:
            # redirects are followed here, so that their targets are checked as well
            for _ in range(MAX_REDIRECTS + 1):
                await check_address(url)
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
                    new_etag, new_modified = response.headers.get("ETag"), response.headers.get("Last-Modified")
                    break
            else:
                raise FeedError("too many redirects")
    except TimeoutError as err:
        raise FeedError(f"no response within {FETCH_TIMEOUT_SECONDS}s") from err
    except aiohttp.ClientError as err:
        raise FeedError(f"connection failed ({type(err).__name__})") from err

    parsed = await asyncio.to_thread(feedparser.parse, bytes(body), response_headers={"content-location": url, "content-type": content_type})
    if not parsed.get("version") and not parsed.entries:
        raise FeedError("not an RSS or Atom feed")
    return parsed, new_etag, new_modified


def new_entries(parsed: Any, seen: list[str], newest: float | None = None) -> list[dict[str, Any]]:
    """
    Items of a feed that haven't been seen yet: none of their keys is known, and they aren't older than the
    most recent item seen before, e.g. old items whose id has changed. Items as old as it are new, as feeds often give
    times in seconds or minutes only
    :param parsed: the feed as parsed by feedparser
    :param seen: keys of the items seen before
    :param newest: time of the most recent item seen before, timestamp
    :return: the new items, newest first
    """

    known: set[str] = set(seen)
    entries: list[dict[str, Any]] = [
        entry
        for entry in parsed.entries
        if not known.intersection(entry_keys(entry)) and (newest is None or not (published := entry_time(entry)) or published.timestamp() >= newest)
    ]
    # feeds usually list their newest items first, those without dates keep this order
    if all(entry_time(entry) for entry in entries):
        entries.sort(key=lambda entry: entry_time(entry), reverse=True)
    return entries


def remember(parsed: Any, seen: list[str]) -> list[str]:
    """
    Keys of seen items after reading a feed: those of the feed's current items first, then those seen before
    :param parsed: the feed as parsed by feedparser
    :param seen: keys of the items seen before
    :return: the keys to store
    """

    return list(dict.fromkeys([key for entry in parsed.entries for key in entry_keys(entry)] + seen))[:MAX_SEEN_IDS]


def update_details(feed: Feed, parsed: Any, etag: str | None, modified: str | None):
    """
    Store a feed's title, website and cache validators
    :param feed: the subscribed feed
    :param parsed: the feed as parsed by feedparser
    :param etag:
    :param modified:
    :return:
    """

    feed["title"] = " ".join(str(parsed.feed.get("title") or "").split()) or feed.get("title")
    feed["link"] = parsed.feed.get("link") or feed.get("link")
    feed["etag"], feed["modified"] = etag, modified


# --- data


async def read_feeds() -> dict[str, dict[str, Feed]]:
    """
    :return: the subscribed feeds by room id and url
    """

    return await plugin.read_data("feeds") or {}


async def migrate_room(client: AsyncClient, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Move the subscriptions of an upgraded room to its replacement
    :param client:
    :param old_room_id: the replaced room
    :param new_room_id: its replacement
    :return:
    """

    feeds: dict[str, dict[str, Feed]] = await read_feeds()
    if old_room_id in feeds:
        moved: dict[str, Feed] = feeds.pop(old_room_id)
        feeds[new_room_id] = moved | feeds.get(new_room_id, {})
        await plugin.store_data("feeds", feeds)
    return []


# --- commands


async def rss_add(command: Command):
    """
    Subscribe the room to a feed and post its most recent item. Its current items are marked as seen, only items added
    later are posted by check_feeds
    :param command:
    :return:
    """

    if not command.args or not urlsplit(command.args[0]).scheme:
        await plugin.respond_notice(command, "Usage: `rss_add <url> [label]`, e.g. `rss_add https://blackmesa.example.org/feed.xml Black Mesa blog`")
        return

    url: str = command.args[0]
    label: str = " ".join(command.args[1:])
    room_id: str = command.room.room_id
    feeds: dict[str, dict[str, Feed]] = await read_feeds()
    room_feeds: dict[str, Feed] = feeds.get(room_id, {})
    if url in room_feeds:
        await plugin.respond_notice(command, f"This room is subscribed to {escape(feed_name(room_feeds[url]))} already.")
        return
    if len(room_feeds) >= int(plugin.read_config("max_feeds")):
        await plugin.respond_notice(command, f"This room is subscribed to {len(room_feeds)} feeds, the maximum. Remove one first.")
        return

    try:
        result = await fetch_feed(url)
    except FeedError as err:
        await plugin.respond_notice(command, f"Could not subscribe to {escape(url)}: {escape(str(err))}")
        return
    parsed, etag, modified = result

    feed: Feed = {
        "url": url,
        "label": label,
        "added_by": command.event.sender,
        "added": time.time(),
        "seen": remember(parsed, []),
        "newest": newest_time(parsed.entries),
        "error": None,
    }
    update_details(feed, parsed, etag, modified)
    feeds.setdefault(room_id, {})[url] = feed
    await plugin.store_data("feeds", feeds)

    count: int = len(parsed.entries)
    message: str = f"Subscribed to **{link(feed_name(feed), feed.get('link'))}** ({count} item{'s' if count != 1 else ''}). New items will be posted here."
    if parsed.entries:
        latest: dict[str, Any] = new_entries(parsed, [])[0]
        message += "\n\nThe most recent item:\n\n" + compose_item(latest)
    await plugin.respond_notice(command, message[:MAX_MESSAGE_LENGTH], link_previews=False)


async def rss_remove(command: Command):
    """
    Unsubscribe the room from a feed, given by url or by its number in rss_list
    :param command:
    :return:
    """

    if len(command.args) != 1:
        await plugin.respond_notice(command, "Usage: `rss_remove <url or number>`, see `rss_list` for the numbers")
        return

    feeds: dict[str, dict[str, Feed]] = await read_feeds()
    room_feeds: dict[str, Feed] = feeds.get(command.room.room_id, {})
    urls: list[str] = list(room_feeds)
    url: str = command.args[0]
    if url.isdigit() and 1 <= int(url) <= len(urls):
        url = urls[int(url) - 1]
    if url not in room_feeds:
        await plugin.respond_notice(command, f"This room isn't subscribed to {escape(command.args[0])}.")
        return

    feed: Feed = room_feeds.pop(url)
    if not room_feeds:
        del feeds[command.room.room_id]
    await plugin.store_data("feeds", feeds)
    await plugin.respond_notice(command, f"Unsubscribed from {escape(feed_name(feed))}.")


async def rss_list(command: Command):
    """
    List the room's feeds, numbered for rss_remove
    :param command:
    :return:
    """

    room_feeds: dict[str, Feed] = (await read_feeds()).get(command.room.room_id, {})
    if not room_feeds:
        await plugin.respond_notice(command, "This room isn't subscribed to any feeds. Add one with `rss_add <url> [label]`.")
        return

    interval = plugin.read_config("check_interval")
    lines: list[str] = [f"**Feeds of this room** (checked every {'minute' if interval == 1 else f'{interval} minutes'})  "]
    for number, feed in enumerate(room_feeds.values(), start=1):
        line: str = f"{number}. {link(feed_name(feed), feed.get('link'))}: {escape(feed['url'])}"
        if feed.get("error"):
            line += f" ⚠️ {escape(feed['error'])}"
        lines.append(line)
    await plugin.respond_notice(command, "\n".join(lines), link_previews=False)


# --- timer


async def check_feeds(client: AsyncClient, room_ids: list[str] | None = None) -> list[tuple[str, Feed, int]]:
    """
    Fetch the subscribed feeds and post their new items to the rooms subscribed to them. Each url is fetched once, also if
    several rooms are subscribed to it
    :param client:
    :param room_ids: only check the feeds of these rooms, all if None
    :return: the checked subscriptions: room, feed and the number of new items posted
    """

    feeds: dict[str, dict[str, Feed]] = await read_feeds()
    # rooms the bot has left keep their subscriptions, e.g. if it's invited again, but aren't checked
    subscriptions: list[tuple[str, Feed]] = [
        (room_id, feed)
        for room_id, room_feeds in feeds.items()
        if room_id in client.rooms and (room_ids is None or room_id in room_ids)
        for feed in room_feeds.values()
    ]
    if not subscriptions:
        return []

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)

    async def fetch(url: str, etag: str | None, modified: str | None) -> tuple[Any, str | None, str | None] | None | FeedError:
        async with semaphore:
            try:
                return await fetch_feed(url, etag, modified)
            except FeedError as err:
                return err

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
        result = by_url[feed["url"]]
        if isinstance(result, FeedError):
            if feed.get("error") != str(result):
                logger.warning(f"Could not check feed {feed['url']} for {room_id}: {result}")
            feed["error"] = str(result)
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
            event_id: str | None = await plugin.send_notice(client, room_id, compose_message(feed, entries), link_previews=False)
            if not event_id:
                # the items stay unseen and the cache validators unchanged, so they're posted with the next check
                feed["error"] = "the new items couldn't be posted"
                checked.append((room_id, feed, 0))
                continue
        update_details(feed, parsed, etag, modified)
        feed["seen"] = remember(parsed, feed.get("seen", []))
        feed["newest"] = newest_time(parsed.entries, feed.get("newest"))
        checked.append((room_id, feed, len(entries)))

    await plugin.store_data("feeds", feeds)
    return checked


async def rss_check(command: Command):
    """
    Check the room's feeds now, post their new items and report the result
    :param command:
    :return:
    """

    if not (await read_feeds()).get(command.room.room_id):
        await plugin.respond_notice(command, "This room isn't subscribed to any feeds. Add one with `rss_add <url> [label]`.")
        return

    checked: list[tuple[str, Feed, int]] = await check_feeds(command.client, [command.room.room_id])
    new: int = sum(count for _, _, count in checked)
    lines: list[str] = [
        f"Checked {len(checked)} feed{'s' if len(checked) != 1 else ''}: " + (f"{new} new item{'s' if new != 1 else ''}." if new else "no new items.")
    ]
    lines += [f"⚠️ {escape(feed_name(feed))}: {escape(feed['error'])}" for _, feed, _ in checked if feed.get("error")]
    await plugin.respond_notice(command, "  \n".join(lines))


setup()
