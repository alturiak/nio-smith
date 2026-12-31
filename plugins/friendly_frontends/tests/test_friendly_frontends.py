"""
Checks of the friendly_frontends plugin with frontends served by this script, without a homeserver: whatever a frontend sends,
the bot goes on, and pages are judged the same in whatever pieces they arrive.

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


async def main() -> None:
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
