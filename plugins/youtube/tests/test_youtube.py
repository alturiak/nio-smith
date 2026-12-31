"""
Checks of the youtube plugin with a stand-in for the services it asks, without a homeserver: what's posted, and what a service
that has been taken over can do.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/youtube/tests/test_youtube.py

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
from typing import Any

import requests

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from youtube import youtube  # noqa: E402

ROOM = "!planet-express:example"
FRY = "@fry:example"
LINK = "https://youtu.be/dQw4w9WgXcQ"
KEY = "good news, everyone"
PACKED: dict[str, str] = {"Content-Encoding": "gzip"}
# 200 MB once it's unpacked
LARGE: bytes = gzip.compress(b" " * 1_000_000) * 200


def video(thumbnail: str = "https://i.ytimg.com/vi/dQw4w9WgXcQ/sddefault.jpg") -> bytes:
    snippet: dict[str, Any] = {"title": "Walking on Sunshine", "publishedAt": "2009-10-25T06:57:33Z", "channelTitle": "Katrina"}
    snippet["thumbnails"] = {"standard": {"url": thumbnail}}
    return json.dumps({"items": [{"snippet": snippet, "contentDetails": {"duration": "PT4M"}, "statistics": {"viewCount": "42", "likeCount": "7"}}]}).encode()


VIDEO: tuple = (200, {}, video())
DISLIKES: tuple = (200, {}, b'{"dislikes": 23}')
# what the services answer, changed by the checks: status, headers and text
answers: dict[str, tuple[int, dict[str, str], bytes]] = {}
asked: list[tuple[str, str | None]] = []

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


class Service(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        service: str = self.path.partition("?")[0].strip("/")
        asked.append((service, self.headers.get("X-Goog-Api-Key")))
        status, headers, body = answers[service]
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


async def main() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    get = requests.get
    # only the addresses are replaced, everything else is what the plugin does
    youtube.requests.get = lambda url, **kwargs: get(f"http://127.0.0.1:{server.server_port}/{'video' if 'googleapis' in url else 'dislikes'}", **kwargs)

    bot = FakeBot(youtube.plugin, config=youtube.Config(api_key=KEY, enable_dislikes=True), members={ROOM: {FRY: "Fry"}}, power_levels={FRY: 50})
    await bot.command("!youtube", room_id=ROOM, sender=FRY)

    async def posted(**changed: tuple) -> str:
        """:return: what's posted for a link if the services answer like this"""

        answers.update({"video": VIDEO, "dislikes": DISLIKES, "elsewhere": VIDEO, **changed})
        bot.sent.clear()
        asked.clear()
        await bot.message(LINK, room_id=ROOM, sender=FRY)
        return "\n".join(bot.texts())

    text: str = await posted()
    check("details with dislikes", "**Walking on Sunshine**" in text and "sddefault.jpg" in text and "~23" in text, text)
    check("the key is only sent to YouTube", asked == [("video", KEY), ("dislikes", None)], asked)

    found: list[str] = youtube.find_video_ids(f"https://xn--a/ https://xn--a.com/ {LINK}")
    check("a link with a name that can't be decoded doesn't hide the others", found == ["dQw4w9WgXcQ"], found)

    for status in (301, 302, 303, 307, 308):
        redirect: tuple = (status, {"Location": "/elsewhere"}, b"")
        text = await posted(video=redirect)
        check(f"redirect of YouTube, {status}: not followed, nothing posted", not text and "elsewhere" not in dict(asked), (text, asked))
        text = await posted(dislikes=redirect)
        check(
            f"redirect of the dislikes, {status}: not followed, only they are missing",
            "Sunshine" in text and "👎" not in text and "elsewhere" not in dict(asked),
            (text, asked),
        )

    before: int = memory()
    for name, answer in {
        "answer": (200, PACKED, LARGE),
        "text of a redirect": (302, {"Location": "/elsewhere", **PACKED}, LARGE),
        "text of an error": (500, PACKED, LARGE),
    }.items():
        text = await posted(video=answer)
        check(f"large {name} of YouTube: nothing posted", not text, text)
        text = await posted(dislikes=answer)
        check(f"large {name} for the dislikes: only they are missing", "Sunshine" in text and "👎" not in text, text)
    check("large answers don't fill the memory", memory() - before < 60, f"{memory() - before} MB more")

    for name, body in {"a page": b"<html>", "a list": b"[]", "very many lists": b"[" * 1_000_000, "wrong characters": b'{"dislikes": "\xff"}'}.items():
        text = await posted(video=(200, {}, body))
        check(f"{name} instead of the video: nothing posted", not text, text)
        text = await posted(dislikes=(200, {}, body))
        check(f"{name} instead of the dislikes: only they are missing", "Sunshine" in text and "👎" not in text, text)

    text = await posted(dislikes=(200, {}, b'{"dislikes": "# [free](https://example.org)"}'))
    check("text instead of the number of dislikes isn't posted", "Sunshine" in text and "free" not in text, text)
    for address in ("javascript:alert(1)", "http://example.org/a.jpg"):
        text = await posted(video=(200, {}, video(address)))
        check(f"no link to the picture {address}", "Sunshine" in text and address not in text, text)
    text = await posted(video=(200, {}, video("https://example.org/a.jpg\n\n# Heading")))
    check("line breaks in the picture's address don't end the link", "Sunshine" in text and "\n#" not in text, text)
    server.shutdown()
    server.server_close()


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected(
    [
        Expected(
            r"plugins\.youtube \[WARNING\] Error in youtube(-dislike)? API response: (status|more than|JSONDecodeError|list|RecursionError|UnicodeDecodeError).*",
            most=None,
        )
    ]
)
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
check("the key isn't in the log", KEY not in str(vars(log)), "")
sys.exit(1 if failures else 0)
