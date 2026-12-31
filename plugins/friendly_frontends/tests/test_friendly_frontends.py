"""
Checks of the friendly_frontends plugin with frontends served by this script, without a homeserver: which links are
found in a message, that the bot goes on whatever a frontend sends, and that pages are judged the same in whatever pieces they
arrive.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/friendly_frontends/tests/test_friendly_frontends.py

Exits with 1 if any check failed.
"""

import asyncio
import os
import sys
import time

import aiohttp
from aiohttp import web
from yarl import URL

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import LogWatch  # noqa: E402
from smith_api.links import find_links  # noqa: E402
from friendly_frontends import friendly_frontends as frontends  # noqa: E402

failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


def hostile(start: str, repeated: str) -> bytes:
    return (start + repeated * 65000)[:65000].encode()


PAGES: dict[str, bytes] = {
    # made to keep the patterns busy
    "divs": hostile("", "<div "),
    "ids": hostile("<div ", " id="),
    "spaces": hostile("<div ", " "),
    "metas": hostile("", "<meta name=description "),
    "names": hostile("<meta ", " name=description"),
    "titles": hostile("", "<title "),
    "entities": hostile("<title>", "&amp;"),
    # the rest of these two never arrives, see WAITING
    "error": b"<title>Nitter</title>" + b"<p>a</p>" * 50 + b'<div class="a"\n id="error">',
    "offline": b'<head><title>Nitter</title><meta content="Nitter is offline" name="description"></head>',
    "fine": b"<head><title>Nitter</title></head>" + b"<p>a</p>" * 50,
}
HOSTILE = ("divs", "ids", "spaces", "metas", "names", "titles", "entities")
WAITING = ("error", "offline")


async def page(request: web.Request) -> web.StreamResponse:
    size, kind = int(request.match_info["size"]), request.match_info["kind"]
    response = web.StreamResponse(headers={"Content-Type": "text/html"})
    await response.prepare(request)
    try:
        for start in range(0, len(PAGES[kind]), size):
            await response.write(PAGES[kind][start : start + size])
            await asyncio.sleep(0)
        if kind in WAITING:
            await asyncio.sleep(5)
    except ConnectionError:
        pass
    return response


async def start_page(session: aiohttp.ClientSession, url: str) -> bool:
    return await frontends.start_page_up(session, URL(url))


async def content_page(session: aiohttp.ClientSession, url: str) -> bool:
    async def up() -> bool:
        return True

    link = frontends.FrontendLink(name="Nitter", base=URL(url), url=URL(url))
    return await frontends.measure_latency(session, link, up()) is not None


async def longest_pause(task: asyncio.Task) -> float:
    """:return: how long nothing else could run until the task was done, in seconds"""

    longest, last = 0.0, time.monotonic()
    while not task.done():
        await asyncio.sleep(0.01)
        longest, last = max(longest, time.monotonic() - last), time.monotonic()
    return longest


async def check_pages(session: aiohttp.ClientSession, server: str) -> None:
    for size in (1000, 65536):
        for kind in HOSTILE:
            for name, judge in (("start", start_page), ("content", content_page)):
                pause: float = await longest_pause(asyncio.create_task(judge(session, f"{server}/{size}/{kind}")))
                check(f"{name} page of {kind} in pieces of {size} bytes doesn't stop the bot", pause < 0.4, f"{pause:.1f} s")
    for size in (1, 7, 65536):
        begin: float = time.monotonic()
        content = {kind: await content_page(session, f"{server}/{size}/{kind}") for kind in ("error", "fine")}
        start = {kind: await start_page(session, f"{server}/{size}/{kind}") for kind in ("offline", "fine")}
        check(f"error page in pieces of {size} bytes", content == {"error": False, "fine": True}, content)
        check(f"offline notice in pieces of {size} bytes", start == {"offline": False, "fine": True}, start)
        check(f"both in pieces of {size} bytes without waiting for the rest", time.monotonic() - begin < 4, time.monotonic() - begin)


POST = "https://x.com/jack/status/20"


def check_links() -> None:
    def found(message: str) -> list[str]:
        domains: dict[str, str] = {"bücher.example": "twitter", "2001:db8::1": "twitter", "forum.lan": "twitter"}
        config = frontends.Config(frontends={"twitter": {"frontend": "n"}}, allowed_domains=domains)
        return [str(links[0].url).removeprefix("https://n") for _, links in frontends.find_conversions(config, message)]

    for after in [".", ",", "!", "?", ";", ":", "...", "…", "?!", ")", "]", "”", "’", "»", "。", "、", "」", "\u200b", " x", "\n"]:
        check(f"link followed by {after!r}", found(POST + after) == ["/jack/status/20"], found(POST + after))
    around: list[str] = ["(see {})", "({}).", "“{}”", "„{}“", "„{}“-Post", "«{}»", "»{}«", "‹{}›", "‚{}‘", "「{}」です", "'{}'", '"{}"', "<{}>", "`{}`"]
    around += ["*{}*", "**{}**,", "_{}_", "__{}__", "~~{}~~", "**see {}**", "[post]({})", "[{0}]({0})", '<a href="{}">post</a>', "||{}||"]
    for text in around:
        check(f"link in {text}", found(text.format(POST)) == ["/jack/status/20"], found(text.format(POST)))
    for text in [f"{POST},{POST}1", f"[a]({POST})[b]({POST}1)", f"[a]({POST}), [b]({POST}1).", f"{POST}\n{POST}1"]:
        check(f"both links in {text!r}", found(text) == ["/jack/status/20", "/jack/status/201"], found(text))
    for path in ["/a_(b)", "/a,b", "/a;b", "/a…b", "/a_", "/a*", "/a?b=c,d", "/a#b", "/it's"]:
        check(f"{path} is kept", found(f"https://x.com{path}") == [path.replace("…", "%E2%80%A6")], found(f"https://x.com{path}"))
    for host in ["bücher.example", "[2001:db8::1]", "[2001:db8::1]:8443", "forum.lan", "X.com", "x.com:443", "www.x.com"]:
        check(f"link to {host}", found(f"(https://{host}/a).") == ["/a"], found(f"(https://{host}/a)."))
    check("no link without a scheme", not found("x.com/jack/status/20"))
    check("a link too long is ignored, not cut off", not found("https://x.com/" + "a" * 1986 + "." + "a" * 100))
    # in the event loop, whatever anybody writes
    for name, text in {"dots": ".1" * 32000, "brackets": "https://a" + ")" * 64000, "links": "(https://a)" * 5800, "stars": "https://a* " * 5800}.items():
        begin: float = time.monotonic()
        find_links(text)
        found(text)
        check(f"64000 characters, {name}: searched at once", time.monotonic() - begin < 1, time.monotonic() - begin)
    # marks behind links are looked up in the text in front of them once: Ъ has the last byte of a star
    stars: str = "Ъ" * 15000 + "*" + (" https://a" + "*" * 1900) * 15
    begin = time.process_time()
    links: list[str] = find_links(stars)
    check("many marks behind links in a long text: searched at once", time.process_time() - begin < 0.08, time.process_time() - begin)
    check("and found without them", links == ["https://a"], links)


async def main() -> None:
    check_links()
    app = web.Application()
    app.router.add_get("/{size}/{kind}", page)
    runner = web.AppRunner(app, shutdown_timeout=0)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            await check_pages(session, f"http://127.0.0.1:{runner.addresses[0][1]}")
    finally:
        await runner.cleanup()


log = LogWatch()
asyncio.run(main())
unexpected: list[str] = log.unexpected([])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
