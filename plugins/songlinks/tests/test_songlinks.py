"""
Checks of the songlinks plugin with a stand-in for musiclink.one's API, without a homeserver: the songlink posted for a
link, following an edit of the message, and that neither lets clients show previews of the link.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/songlinks/tests/test_songlinks.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import gzip
import http.server
import io
import json
import os
import resource
import sys
import threading
from typing import Any

import requests
import yaml

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from smith_api.host import SendOptions  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from songlinks import songlinks  # noqa: E402

ROOM = "!planet-express:example"
FRY = "@fry:example"
SONGS: dict[str, dict[str, str]] = {
    "https://open.spotify.com/track/walking": {"artist": "The Proclaimers", "title": "I'm Gonna Be (500 Miles)", "url": "https://musiclink.one/walking"},
    "https://open.spotify.com/track/sunshine": {"artist": "Katrina", "title": "Walking on Sunshine", "url": "https://musiclink.one/sunshine"},
}

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


def resolve(url: str, params: dict[str, str], **_) -> requests.Response:
    """Answers like musiclink.one's API"""

    response = requests.Response()
    response.status_code = 200
    response.raw = io.BytesIO(json.dumps({"data": [SONGS[params["q"]]]}).encode())
    return response


get = requests.get
# what the service answers: status, headers and text, by path
answers: dict[str, tuple[int, dict[str, str], bytes]] = {}
asked: list[str] = []


class Service(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        asked.append(self.path.partition("?")[0])
        status, headers, body = answers[asked[-1]]
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            pass

    def log_message(self, *_: Any) -> None:
        pass


def memory() -> int:
    """:return: the most memory this process has used so far, in MB"""

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


async def taken_over(bot: FakeBot) -> None:
    """What a service that has been taken over can do"""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # only the address is replaced, everything else is what the plugin does
    songlinks.requests.get = lambda url, **kwargs: get(f"http://127.0.0.1:{server.server_port}/resolve", **kwargs)
    link, song = next(iter(SONGS.items()))
    answers["/elsewhere"] = (200, {}, json.dumps({"data": [song]}).encode())
    packed: dict[str, str] = {"Content-Encoding": "gzip"}
    # 200 MB once it's unpacked
    large: bytes = gzip.compress(b" " * 1_000_000) * 200

    async def posted(status: int, headers: dict[str, str], body: bytes) -> str:
        answers["/resolve"] = (status, headers, body)
        bot.sent.clear()
        asked.clear()
        await bot.message(link, room_id=ROOM, sender=FRY)
        return "\n".join(bot.texts())

    check("songlink with the stand-in", "https://musiclink.one/walking" in await posted(*answers["/elsewhere"]), bot.texts())
    for status in (301, 302, 303, 307, 308):
        text: str = await posted(status, {"Location": "/elsewhere"}, b"")
        check(f"redirect, {status}: not followed, nothing posted", not text and asked == ["/resolve"], (text, asked))
    before: int = memory()
    for name, status in {"answer": 200, "text of a redirect": 302, "text of an error": 500}.items():
        check(f"large {name}: nothing posted", not await posted(status, {"Location": "/elsewhere", **packed}, large), bot.texts())
    check("large answers don't fill the memory", memory() - before < 60, f"{memory() - before} MB more")
    for name, body in {"a page": b"<html>", "a list": b"[]", "very many lists": b"[" * 1_000_000, "wrong characters": b'{"data": "\xff"}'}.items():
        check(f"{name} instead of a song: nothing posted", not await posted(200, {}, body), bot.texts())
    text = await posted(200, {}, json.dumps({"data": [{**song, "url": "https://example.org/\n\n# Heading"}]}).encode())
    check("line breaks in the song's address don't end the link", "Proclaimers" in text and "\n#" not in text, text)
    server.shutdown()
    server.server_close()


async def main() -> None:
    songlinks.requests.get = resolve
    with open(os.path.join("plugins", "songlinks", "songlinks.sample.yaml")) as f:
        sample: dict = yaml.safe_load(f)
    config = songlinks.Config(sample["allowed_domains"], sample["patterns"], api_key="good news, everyone")
    bot = FakeBot(songlinks.plugin, config=config, members={ROOM: {FRY: "Fry"}}, power_levels={FRY: 50})

    # the fake bot doesn't keep the options of edits
    edits: list[SendOptions] = []
    edit = bot.host.edit

    async def recorded_edit(room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        edits.append(options)
        await edit(room_id, event_id, text, options)

    bot.host.edit = recorded_edit

    walking, sunshine = SONGS
    await bot.message(walking, room_id=ROOM, sender=FRY)
    check("nothing posted before songlinks are enabled", not bot.sent, bot.texts())

    await bot.command("!songlinks", room_id=ROOM, sender=FRY)
    message = await bot.message(f"Listen to {walking}", room_id=ROOM, sender=FRY)
    posted = bot.sent[-1]
    check("songlink posted", "https://musiclink.one/walking" in posted.text and posted.notice, posted)
    check("songlink without link previews", not posted.options.link_previews, posted.options)

    await bot.edit(message.id, f"Listen to {sunshine}", room_id=ROOM, sender=FRY)
    check("songlink edited along with the message", "https://musiclink.one/sunshine" in posted.current, posted)
    check("edited songlink without link previews", len(edits) == 1 and not edits[0].link_previews, edits)

    for text in [f"I love {walking}.", f"(see {walking})", f"**{walking}**", f"[{walking}]({walking})"]:
        count: int = len(bot.sent)
        await bot.message(text, room_id=ROOM, sender=FRY)
        check(f"one songlink for {text}", len(bot.sent) == count + 1 and "https://musiclink.one/walking" in bot.sent[-1].text, bot.texts()[count:])

    count = len(bot.sent)
    await bot.message(f"https://xn--a/ https://xn--a.com/ {walking}", room_id=ROOM, sender=FRY)
    check("a link with a name that can't be decoded doesn't hide the others", len(bot.sent) == count + 1, bot.texts()[count:])

    await taken_over(bot)


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected(
    [Expected(r"plugins\.songlinks \[WARNING\] song\.link error fetching https://open\.spotify\.com/track/walking: .*", most=None)]
)
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
