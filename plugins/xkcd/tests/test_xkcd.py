"""
Checks of the xkcd plugin with a stand-in for xkcd.com, without a homeserver: searches, and what xkcd.com could do if somebody
else had taken it over.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/xkcd/tests/test_xkcd.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import gzip
import http.server
import json
import os
import resource
import sys
import threading
import time

import requests

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from xkcd import xkcd  # noqa: E402

ROOM = "!heart-of-gold:example"
ARTHUR = "@arthur:example"
TITLES: list[str] = ["Python", "Space Typography", "Spacetime Soccer", "Rejected Space Mission Profiles", "Compiling"]

COMIC: dict = {"num": 3300, "safe_title": "Spacetime Soccer", "alt": "Offside", "img": "https://imgs.xkcd.com/comics/soccer.png"}
PACKED: dict[str, str] = {"Content-Encoding": "gzip"}
# 200 MB once it's unpacked
LARGE: bytes = gzip.compress(b" " * 1_000_000) * 200
# what xkcd.com answers, changed by the checks: status, headers and text
answer: tuple[int, dict[str, str], bytes] = (200, {}, b"")
asked: list[str] = []

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


class Service(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        asked.append(self.path)
        status, headers, body = (200, {}, json.dumps(COMIC).encode()) if self.path == "/elsewhere" else answer
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            # the plugin doesn't read all of it
            pass

    def log_message(self, *_: object) -> None:
        pass


def memory() -> int:
    """:return: the most memory this process has used so far, in MB"""

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


async def taken_over() -> None:
    """What's posted if xkcd.com answers with something else than expected"""

    global answer
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    get = requests.get
    # only the host is replaced, everything else is what the plugin does
    xkcd.requests.get = lambda url, **kwargs: get(url.replace("https://xkcd.com", f"http://127.0.0.1:{server.server_port}"), **kwargs)

    async def posted(command: str, status: int, headers: dict[str, str], body: bytes) -> str:
        global answer
        answer = (status, headers, body)
        asked.clear()
        xkcd.archive = []
        bot = FakeBot(xkcd.plugin, config=xkcd.Config(), members={ROOM: {ARTHUR: "Arthur"}}, power_levels={ARTHUR: 0})
        await bot.command(command, room_id=ROOM, sender=ARTHUR)
        return "\n".join(bot.texts())

    def comic(**changed: object) -> bytes:
        return json.dumps(COMIC | changed).encode()

    for command in ("!xkcd", "!xkcd 3300", "!xkcd random"):
        text: str = await posted(command, 200, {}, comic())
        check(f"{command}: comic posted", "xkcd 3300" in text and "Offside" in text, text)
    text = await posted("!xkcd 3301", 404, {}, b"")
    check("no such comic", text == "There's no comic 3301.", text)
    text = await posted("!xkcd python", 200, {}, b'<a href="/353/" title="2007-12-5">Python</a> <a href="/1987/" title="2018-4-30">Python Environment</a>')
    check("search in the archive fetched", asked == ["/archive/", "/353/info.0.json"], (asked, text))

    before: int = memory()
    for command, error in {"!xkcd": "Error fetching comic.", "!xkcd soccer": "Error searching comics."}.items():
        for status in (301, 302, 303, 307, 308):
            text = await posted(command, status, {"Location": "/elsewhere"}, b"")
            check(f"{command}: redirect with status {status} not followed", text == error and len(asked) == 1, (text, asked))
        for name, (status, headers) in {"answer": (200, {}), "redirect": (302, {"Location": "/elsewhere"}), "error": (500, {})}.items():
            text = await posted(command, status, headers | PACKED, LARGE)
            check(f"{command}: large {name}", text == error, text)
    check("large answers don't fill the memory", memory() - before < 60, f"{memory() - before} MB more")

    for name, body in {
        "a page": b"<html>",
        "a list": b"[]",
        "very many lists": b"[" * 1_000_000,
        "no title": comic(safe_title=None),
        "a list as the text": comic(alt=[]),
        "an impossible number": comic(num=10**12),
        "a negative number": comic(num=-1),
    }.items():
        # with an impossible number, a random one was drawn from a list of all of them
        text = await posted("!xkcd" if name == "an impossible number" else "!xkcd random", 200, {}, body)
        check(f"{name} instead of a comic", text == "Error fetching comic.", text)

    begin: float = time.monotonic()
    text = await posted("!xkcd python", 200, {}, b'<a href="/1/"' * 20_000)
    check("an archive of links without an end is read at once", time.monotonic() - begin < 1, f"{time.monotonic() - begin:.1f} s")
    server.shutdown()


async def main() -> None:
    # as many as there are, the first ones are found
    xkcd.archive = list(enumerate(TITLES + [f"Science of the stars, part {number}" for number in range(3300)], 1))
    xkcd.archive_time = time.monotonic()

    async def found(text: str) -> list[int]:
        return [number for number, _ in await xkcd.search_comics(text.split()) or []]

    for text, numbers in {
        "space": [2, 3, 4],
        "space mission": [4],
        "mission space": [4],
        "space space": [2, 3, 4],
        "PYTHON": [1],
        "pyth": [1],
        "zyzzyva": [],
    }.items():
        check(f"search for {text}", await found(text) == numbers, await found(text))

    # in the event loop, whatever anybody writes
    for name, text in {"one word": "s " * 30000, "many words": " ".join(f"s{number}" for number in range(10000)), "a long word": "s" * 60000}.items():
        begin: float = time.monotonic()
        numbers = await found(text)
        check(
            f"60000 characters, {name}: answered at once", time.monotonic() - begin < 0.5 and not numbers, (f"{time.monotonic() - begin:.1f} s", len(numbers))
        )

    bot = FakeBot(xkcd.plugin, config=xkcd.Config(), members={ROOM: {ARTHUR: "Arthur"}}, power_levels={ARTHUR: 0})
    await bot.command("!xkcd " + "s " * 1000, room_id=ROOM, sender=ARTHUR)
    check("long search: no comic found", len(bot.sent) == 1 and bot.sent[0].text.startswith("No comic found for"), bot.texts())

    await taken_over()


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected([Expected(r"plugins\.xkcd \[WARNING\] Unable to get (xkcd-Comic (latest|353)|the xkcd-archive): .*", most=None)])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
