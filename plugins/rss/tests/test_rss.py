"""
Checks of the rss plugin with feeds served by this script, without a homeserver: a feed that takes very long or very much memory
to read doesn't stop the bot or the other feeds, and what's stored of a feed stays short.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/rss/tests/test_rss.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import json
import os
import sys
import time

from aiohttp import web

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from rss import rss  # noqa: E402

LEELA = "@leela:example"
# checked in this order
BEFORE, ODD, AFTER = ROOMS = ("!bridge:example", "!lab:example", "!kitchen:example")

failures: list[str] = []
pages: dict[str, str | web.Response] = {}


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


def item(number: int) -> str:
    link: str = f"https://planet-express.example/{number}"
    return f"<item><title>Delivery {number}</title><guid>{link}</guid><link>{link}</link><pubDate>Tue, 0{number} Dec 2026 10:00:00 GMT</pubDate></item>"


def feed(*items: str, head: str = "<link>https://planet-express.example/</link>") -> str:
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>Good news</title>{head}{"".join(items)}</channel></rss>'


async def answer(request: web.Request) -> web.Response:
    page = pages[request.path]
    return page() if callable(page) else web.Response(text=page, content_type="application/rss+xml")


async def subscribed(url: str) -> FakeBot:
    """:return: a bot with a feed in each room, their first items seen"""

    bot = FakeBot(rss.plugin, config=rss.Config(allow_private_addresses=True), members={room: {LEELA: "Leela"} for room in ROOMS}, power_levels={LEELA: 50})
    for number, room in enumerate(ROOMS):
        pages[f"/{number}"] = feed(item(1))
        await bot.command(f"!rss_add {url}/{number}", room_id=room, sender=LEELA)
    bot.sent.clear()
    return bot


async def new_items(bot: FakeBot, checks: int = 2) -> dict[str, int]:
    """:return: the number of messages by room after some checks"""

    bot.sent.clear()
    for _ in range(checks):
        await bot.run_timer(rss.check_all_feeds)
    return {room: len(bot.texts(room)) for room in ROOMS}


async def error(bot: FakeBot) -> str:
    """:return: the warning rss_list shows for the odd feed"""

    await bot.command("!rss_list", room_id=ODD, sender=LEELA)
    return bot.sent[-1].text.partition("⚠️ ")[2]


async def longest_pause(task: asyncio.Task) -> float:
    """:return: how long nothing else could run until the task was done, in seconds"""

    longest, last = 0.0, time.monotonic()
    while not task.done():
        await asyncio.sleep(0.01)
        longest, last = max(longest, time.monotonic() - last), time.monotonic()
    return longest


async def hostile_feeds(url: str) -> None:
    """Feeds that take feedparser hours or many GB"""

    once: dict[str, int] = dict.fromkeys(ROOMS, 1) | {ODD: 0}
    doctype: str = f'\n<!DOCTYPE rss [\n<!ENTITY e "{"x" * 50000}">\n]>'
    start: str = '<?xml version="1.0" encoding="utf-8"?>'
    for name, page, seconds, expected in (
        ("reader's own time limit", feed(item(2)).replace(start, start + "\n" * 1000000), 30, "it takes too long to read"),
        ("time limit of the plugin", feed(f"<item><author>{'a' * 1000000}</author></item>"), 2, "it takes too long to read"),
        ("memory", feed(f"<item><title>{'&e;' * 14000}</title></item>").replace(start, start + doctype), 30, "it takes too much memory to read"),
        ("result", feed(f"<item><title>{'a' * 3000000}</title></item>"), 30, "it takes too much memory to read"),
    ):
        bot = await subscribed(url)
        pages["/0"] = pages["/2"] = feed(item(2), item(1))
        pages["/1"] = page
        rss.READ_TIMEOUT_SECONDS = seconds
        check_task = asyncio.create_task(new_items(bot, checks=1))
        pause: float = await longest_pause(check_task)
        check(f"hostile feed, {name}: other feeds posted once", check_task.result() == once, check_task.result())
        check(f"hostile feed, {name}: the bot goes on meanwhile", pause < 1, pause)
        check(f"hostile feed, {name}: named in rss_list", await error(bot) == expected, bot.texts(ODD))
        rss.READ_TIMEOUT_SECONDS = 30
        pages["/1"] = feed(item(2), item(1))
        posted = await new_items(bot)
        check(f"hostile feed, {name}: posted once it's repaired", posted == dict.fromkeys(ROOMS, 0) | {ODD: 1}, posted)

    # more items than are read, with the oldest first
    bot = await subscribed(url)
    dated = (  # noqa: E731
        lambda number: f"<item><guid>{number}</guid><title>Many {number}</title><pubDate>{time.strftime('%a, %d %b %Y %H:%M:%S GMT', time.gmtime(1767225600 + number * 60))}</pubDate></item>"
    )
    pages["/1"] = feed(*(dated(number) for number in range(3000)))
    await bot.command(f"!rss_add {url}/1?many", room_id=ODD, sender=LEELA)
    check("3000 items: all counted, the newest shown", "(3000 items)" in bot.sent[-1].text and "Many 2999" in bot.sent[-1].text, bot.sent[-1].text)


async def long_values(url: str) -> None:
    # ids that only differ at the end, as 1.0.0 has stored them, and all else that may be long
    long_item = lambda number: f"<item><title>Long {number}</title><guid>https://planet-express.example/{'x' * 3000}/{number}</guid></item>"  # noqa: E731
    link: str = f"https://planet-express.example/{'x' * 3000}"
    old: dict = {"url": f"{url}/1", "label": "l" * 3000, "added_by": LEELA, "added": 1, "seen": [f"{link}/1", f"{link}/2"], "newest": None, "error": "e" * 3000}
    old |= {"title": "t" * 3000, "link": link, "etag": "e" * 3000, "modified": "m" * 3000, "titles_only": False}
    bot = FakeBot(
        rss.plugin,
        config=rss.Config(allow_private_addresses=True),
        members={room: {LEELA: "Leela"} for room in ROOMS},
        data={"feeds": {ODD: {old["url"]: old}}},
        power_levels={LEELA: 50},
    )
    await bot.start()
    size: int = len(json.dumps(await bot.data.get("feeds")))
    check("long values of earlier versions are shortened at the start", size < 1500, size)
    pages["/1"] = feed(long_item(2), long_item(1))
    posted = await new_items(bot)
    check("items with long ids seen before the update aren't posted again", posted == dict.fromkeys(ROOMS, 0), posted)
    pages["/1"] = feed(long_item(3), long_item(2), long_item(1))
    posted = await new_items(bot)
    check("a new item whose long id only differs at the end is posted once", posted == dict.fromkeys(ROOMS, 0) | {ODD: 1}, posted)

    pages["/1"] = feed(long_item(3)).replace("Good news", "Good news" * 1000)
    await new_items(bot)
    size = len(json.dumps(await bot.data.get("feeds")))
    check("a feed's new title is stored shortened", size < 1500, size)

    # relative links: 500 long ones of a short feed
    pages["/2"] = (
        f'<rss version="2.0" xml:base="https://planet-express.example/{"x" * 1000}/"><channel><title>{"T" * 5000}</title><link>https://planet-express.example/{"x" * 1500}</link>'
    )
    pages["/2"] += "".join(f"<item><link>{number}</link></item>" for number in range(500)) + "</channel></rss>"
    await bot.command(f"!rss_add {url}/2 {'l' * 3000}", room_id=AFTER, sender=LEELA)
    size = len(json.dumps((await bot.data.get("feeds"))[AFTER]))
    check("what's stored of a feed with long links, title and label is short", size < 60000, size)
    await bot.command("!rss_list", room_id=AFTER, sender=LEELA)
    check("rss_list with a long title, label and link", len(bot.sent[-1].text) < 1000, len(bot.sent[-1].text))
    await bot.command(f"!rss_add {url}/2?{'x' * 3000}", room_id=AFTER, sender=LEELA)
    check("a very long address is refused", "more than 2000 characters" in bot.sent[-1].text, bot.sent[-1].text[:100])
    check("very long links are shown as text", rss.link("Bender", link) == "Bender")
    for key in ("a" * 98, "a" * 99, '"' * 49, '"' * 50, "\ud800" * 40, "\u00e9" * 50, "\x01" * 17):
        short: str = rss.short_key(key)
        if rss.short_key(short) != short or len(json.dumps(short, ensure_ascii=False).encode("utf-8", "surrogatepass")) > rss.MAX_KEY_BYTES:
            check("short keys", False, repr(key[:10]))


async def odd_headers(url: str) -> None:
    async def answer_latin1(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        body: bytes = feed(item(1)).encode()
        head: str = f'HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\nETag: "caf\u00e9"\r\nLast-Modified: Tue\r\nConnection: close\r\n\r\n'
        writer.write(head.encode("latin-1") + body)
        await writer.drain()
        writer.close()

    # aiohttp's server only sends headers in UTF-8
    async with await asyncio.start_server(answer_latin1, "127.0.0.1", 0) as server:
        odd: str = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/1"
        bot = await subscribed(url)
        await bot.command(f"!rss_add {odd}", room_id=ODD, sender=LEELA)
        stored: dict = (await bot.data.get("feeds"))[ODD].get(odd, {})
        validators = stored.get("etag", "not added"), stored.get("modified")
        check("an ETag that isn't UTF-8 isn't kept", validators == (None, "Tue"), ascii(validators))


async def turns(url: str) -> None:
    """The rest of the bot gets its turn between the feeds, also if none of them has new items"""

    bot = await subscribed(url)
    count: int = 0
    seen: list[int] = []

    async def others() -> None:
        nonlocal count
        while True:
            count += 1
            await asyncio.sleep(0)

    new_entries = rss.new_entries
    rss.new_entries = lambda *args: seen.append(count) or new_entries(*args)
    task = asyncio.create_task(others())
    try:
        await bot.run_timer(rss.check_all_feeds)
    finally:
        task.cancel()
        rss.new_entries = new_entries
    check("the bot goes on between the feeds", len(set(seen)) == len(ROOMS), seen)


async def main() -> None:
    app = web.Application()
    app.router.add_get("/{number}", answer)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url: str = f"http://127.0.0.1:{runner.addresses[0][1]}"
    try:
        await hostile_feeds(url)
        await long_values(url)
        await odd_headers(url)
        await turns(url)
    finally:
        await runner.cleanup()


log = LogWatch()
asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected(
    [
        Expected(r"plugins\.rss \[WARNING\] Could not check feed .*/1 for !lab:example: it takes too (long|much memory) to read", 4),
    ]
)
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
