"""
Reads a feed for rss.py in a process of its own, with limits of time and memory: feedparser needs hours or many GB for some
crafted feeds, and neither a thread nor a time limit within the bot could stop it, as nothing else runs during a regular expression.

stdin: a line of JSON (url, content_type, preview_length), then the feed. stdout: JSON, see read(), or an error's class
"""

import calendar
import datetime
import io
import json
import sys
from html.parser import HTMLParser
from typing import Any

import feedparser

# seconds of CPU time, an ordinary feed of 5 MiB needs up to 8
MAX_CPU_SECONDS = 15
# address space, an ordinary feed of 5 MiB needs up to 120 MiB
MAX_MEMORY_BYTES = 256 * 1024 * 1024
# items given to the bot, the newest ones if all have a date, else the feed's first ones
MAX_ENTRIES = 1000
# size of the result, fewer items are given if they're longer
MAX_RESULT_BYTES = 2 * 1024 * 1024
# length of the feed's title and link
MAX_HEAD_LENGTH = 2000


def limit_resources() -> None:
    """Have the system end this process if it takes too long, and refuse more memory"""

    try:
        import resource
    except ImportError:
        # Windows, rss.py ends it after a while
        return
    for name, value in (("RLIMIT_CPU", MAX_CPU_SECONDS), ("RLIMIT_AS", MAX_MEMORY_BYTES)):
        try:
            resource.setrlimit(getattr(resource, name), (value, value))
        except (AttributeError, ValueError, OSError):
            # not supported, or there's a lower limit already
            pass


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


def read_entry(entry: dict[str, Any], preview_length: int) -> dict[str, Any]:
    """
    The parts of an item the plugin uses, as text, and its time. An element of a feed can replace any value feedparser gives,
    also with one of another type, so nothing else reads them
    :param entry: the item as parsed by feedparser
    :param preview_length: maximum length of the preview
    :return: id, link, title, published, preview and author, empty if it has none, and time: when it has been published or last
             updated, timestamp, None if the feed doesn't tell or it can't be shown
    """

    published: Any = entry.get("published_parsed") or entry.get("updated_parsed")
    timestamp: float | None = None
    if isinstance(published, tuple):
        try:
            timestamp = datetime.datetime.fromtimestamp(calendar.timegm(published)).timestamp()
        except (OverflowError, ValueError, OSError):
            # e.g. in the year 10000 in the bot's time zone
            pass
    summary: Any = entry.get("summary")
    content: Any = entry.get("content")
    if not summary and isinstance(content, list) and content and isinstance(content[0], dict):
        summary = content[0].get("value")
    return {
        "id": str(entry.get("id") or ""),
        "link": str(entry.get("link") or ""),
        "title": " ".join(str(entry.get("title") or "").split()),
        "published": str(entry.get("published") or entry.get("updated") or ""),
        "preview": preview_text(str(summary or ""), preview_length),
        "author": " ".join(str(entry.get("author") or "").split()),
        "time": timestamp,
    }


def read(body: bytes, url: str, content_type: str, preview_length: int) -> bytes:
    """
    :param body: the feed
    :param url: its address
    :param content_type: the header its server has sent
    :param preview_length: maximum length of the items' previews
    :return: JSON: is_feed, total: number of its items, feed: its title and link, entries: its items, see read_entry()
    """

    # as a stream: feedparser takes bytes for the name of a file or a url first, so that a server could have it read others
    parsed: Any = feedparser.parse(io.BytesIO(body), response_headers={"content-location": url, "content-type": content_type})
    entries: list[dict[str, Any]] = [read_entry(entry, preview_length) for entry in parsed.entries]
    if len(entries) > MAX_ENTRIES and all(entry["time"] is not None for entry in entries):
        entries.sort(key=lambda entry: entry["time"], reverse=True)
    result: dict[str, Any] = {
        "is_feed": bool(parsed.get("version") or entries),
        "total": len(entries),
        "feed": {"title": str(parsed.feed.get("title") or "")[:MAX_HEAD_LENGTH], "link": str(parsed.feed.get("link") or "")[:MAX_HEAD_LENGTH]},
        "entries": entries[:MAX_ENTRIES],
    }
    # half a character stays as it is, as in the keys stored by earlier versions
    while len(output := json.dumps(result, ensure_ascii=False).encode("utf-8", "surrogatepass")) > MAX_RESULT_BYTES:
        if len(result["entries"]) <= 1:
            raise MemoryError
        result["entries"] = result["entries"][: len(result["entries"]) // 2]
    return output


def main() -> None:
    limit_resources()
    try:
        request: dict[str, Any] = json.loads(sys.stdin.buffer.readline())
        output: bytes = read(sys.stdin.buffer.read(), **request)
    except Exception as err:
        output = json.dumps({"error": type(err).__name__}).encode()
    sys.stdout.buffer.write(output)


if __name__ == "__main__":
    main()
