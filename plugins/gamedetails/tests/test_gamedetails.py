"""
Checks of the gamedetails plugin with a stand-in for all services it asks, without a homeserver: the card, and what a service that
has been taken over can do. The lookup at HowLongToBeat needs howlongtobeatpy.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/gamedetails/tests/test_gamedetails.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import gzip
import http.server
import json
import os
import re
import resource
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
from howlongtobeatpy.HTMLRequests import HTMLRequests

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from gamedetails import gamedetails  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402

ROOM = "!planet-express:example"
FRY = "@fry:example"
PASSWORD = "good news, everyone"
PACKED: dict[str, str] = {"Content-Encoding": "gzip"}
# 200 MB once it's unpacked
LARGE: bytes = gzip.compress(b" " * 1_000_000) * 200

Answer = tuple[int, dict[str, str], bytes]


def as_json(data: Any) -> Answer:
    return 200, {}, json.dumps(data).encode()


CURATOR = '<div class="recommendation" data-ds-appid="{id}"><div class="recommendation_desc">"{text}"</div></div>'
# what the services answer
ANSWERS: dict[str, Answer] = {
    "search": as_json(["Towel", ["Towel"], ["A game"], ["https://www.pcgamingwiki.com/wiki/Towel"]]),
    "token": as_json({"query": {"tokens": {"logintoken": "42"}}}),
    "login": as_json({"login": {"result": "Success"}}),
    "infobox": as_json({"cargoquery": [{"title": {"Released Linux": "2005-04-28", "Steam AppID": "42"}}]}),
    "proton": as_json({"tier": "platinum", "trendingTier": "gold", "total": 7}),
    "price": as_json({"42": {"success": True, "data": {"price_overview": {"final": 1234, "currency": "EUR"}}}}),
    "reviews": as_json({"response": {"query_summary": {"total_reviews": 100, "total_positive": 87}}}),
    "curator": as_json({"success": 1, "total_count": 1, "pagesize": 50, "results_html": CURATOR.format(id=42, text="You can pet the dog")}),
    "itad id": as_json({"game": {"id": "towel"}}),
    "itad prices": as_json([{"deals": [{"shop": {"id": 35, "name": "GOG"}, "price": {"amount": 3.21, "currency": "EUR"}, "cut": 50}]}]),
    "hltb page": (200, {}, b'<html><script src="/_next/static/chunks/main.js"></script></html>'),
    "hltb script": (200, {}, b'fetch("/api/find/site", {method: "POST"})'),
    "hltb token": as_json({"token": "42"}),
    "hltb search": as_json({"data": [{"game_id": 1, "game_name": "Towel", "comp_main": 36000, "comp_plus": 72000, "comp_100": 108000}]}),
}
# those changed by a check
changed: dict[str, Answer] = {}
asked: list[tuple[str, bytes]] = []

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


def requested(method: str, path: str) -> str:
    """:return: which of the answers a request is for"""

    query: dict[str, list[str]] = parse_qs(urlsplit(path).query)
    if "pcgamingwiki" in path:
        return "login" if method == "POST" else {"opensearch": "search", "query": "token", "cargoquery": "infobox"}[query["action"][0]]
    if "/api/find/site" in path:
        return "hltb search" if method == "POST" else "hltb token"
    for part, name in {
        "elsewhere": "elsewhere",
        "protondb": "proton",
        "appdetails": "price",
        "GetAppReviews": "reviews",
        "curator": "curator",
        "games/lookup": "itad id",
        "games/prices": "itad prices",
        "_next/static": "hltb script",
    }.items():
        if part in path:
            return name
    return "hltb page"


class Services(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        name: str = requested(self.command, self.path)
        asked.append((name, self.rfile.read(int(self.headers.get("Content-Length") or 0))))
        status, headers, body = changed.get(name) or ANSWERS.get(name) or (200, {}, b"{}")
        self.send_response(status)
        for header, value in {"Content-Length": str(len(body)), "Content-Type": "application/json", **headers}.items():
            self.send_header(header, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except ConnectionError:
            # the plugin doesn't read all of it
            pass

    do_POST = do_GET

    def log_message(self, *_: object) -> None:
        pass


def memory() -> int:
    """:return: the most memory this process has used so far, in MB"""

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024


def use_stand_in(base: str, folder: str) -> None:
    """Only the hosts are replaced, everything else is what the plugin does"""

    original = requests.Session.request
    requests.Session.request = lambda self, method, url, **kwargs: original(self, method, url.replace("https://", f"{base}/"), **kwargs)
    HTMLRequests.BASE_URL = f"{base}/"
    lookup: Path = Path(folder) / "lookup.py"
    lookup.write_text(
        f"import sys\nsys.path.insert(0, {os.path.dirname(gamedetails.__file__)!r})\nimport playtimes\n"
        f"from howlongtobeatpy.HTMLRequests import HTMLRequests\nHTMLRequests.BASE_URL = {base + '/'!r}\nplaytimes.HOSTS = ({base!r},)\nplaytimes.main()\n"
    )
    gamedetails.HLTB_LOOKUP = lookup


async def card(**answers: Answer) -> str:
    """:return: what the bot answers if the services answer like this, as text"""

    changed.clear()
    changed.update({name.replace("_", " "): answer for name, answer in answers.items()})
    asked.clear()
    gamedetails._pcgw_session = None
    gamedetails._hltb_search = None
    HTMLRequests.CACHED_SEARCH_INFO = None
    gamedetails._petdog_last_failure = 0.0
    config = gamedetails.Config(pcgw_username="fry@bot", pcgw_password=PASSWORD, enable_itad=True, itad_api_key="42")
    bot = FakeBot(gamedetails.plugin, config=config, members={ROOM: {FRY: "Fry"}}, power_levels={FRY: 0})
    try:
        await bot.command("!gd Towel", room_id=ROOM, sender=FRY)
    except Exception as err:
        return f"{type(err).__name__}: {err}"
    return re.sub(r"<[^>]*>", "", "\n".join(bot.texts())).replace("\N{NO-BREAK SPACE}", " ")


# a part of the card that's only there if the service has answered as it should
SHOWN: dict[str, str] = {
    "search": "Towel",
    "token": "2005",
    "login": "2005",
    "infobox": "2005",
    "proton": "Platinum",
    "price": "12,34",
    "reviews": "87",
    "curator": "You can pet the dog",
    "itad id": "3,21",
    "itad prices": "3,21",
    "hltb page": "10 h",
    "hltb script": "10 h",
    "hltb token": "10 h",
    "hltb search": "10 h",
}


async def main() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Services)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as folder:
        use_stand_in(f"http://127.0.0.1:{server.server_port}", folder)
        text: str = await card()
        check("card with all details", all(part in text for name, part in SHOWN.items() if name != "search"), text)

        gamedetails._pcgw_session = None
        asked.clear()
        before: int = memory()
        for name in SHOWN:
            key: str = name.replace(" ", "_")
            for status in (302, 307):
                text = await card(**{key: (status, {"Location": "/elsewhere"}, b"")})
                # HowLongToBeat may redirect within its own site
                followed: list = [body for service, body in asked if service == "elsewhere"]
                check(f"{name}: redirect with status {status} not followed", name.startswith("hltb") or not followed, followed)
                check(f"{name}: what's missing after it isn't shown", text.startswith("Error ") or SHOWN[name] not in text or name == "hltb token", text)
            text = await card(**{key: (200, PACKED, LARGE)})
            check(f"{name}: large answer", text.startswith("Error ") or SHOWN[name] not in text or name == "hltb token", text)
            text = await card(**{key: (200, {}, b"[" * 1_000_000)})
            check(f"{name}: very many lists", text.startswith("Error ") or SHOWN[name] not in text or name == "hltb token", text)
        check("large answers don't fill the memory", memory() - before < 60, f"{memory() - before} MB more")

        text = await card(token=(307, {"Location": "/elsewhere"}, b""), login=(307, {"Location": "/elsewhere"}, b""))
        check("the password isn't sent elsewhere", not any(PASSWORD.split()[0].encode() in body for name, body in asked if name == "elsewhere"), asked)

        text = await card(hltb_page=(200, {}, b'<script src="http://localhost:9/_next/static/chunks/a.js"></script>'))
        check("script of HowLongToBeat elsewhere: only the playtimes are missing", "10 h" not in text and "12,34" in text, text)
        text = await card()
        check("the address of HowLongToBeat's search is kept", bool(gamedetails._hltb_search), gamedetails._hltb_search)
        text = await card(hltb_script=(200, {}, b'fetch("/api/find/site%s", {method: "POST"})' % (b"a" * 60_000)))
        kept: int = len(gamedetails._hltb_search[0]) if gamedetails._hltb_search else 0
        check("a very long address of HowLongToBeat's search isn't kept, the playtimes are shown", "10 h" in text and not kept, (kept, text))
        # a tree of it takes several GB, and searching it hours
        for name, page in {"page": b"<a>" * 5_000_000, "script": b"fetch('/api/a', {" * 60_000}.items():
            begin: float = time.monotonic()
            text = await card(**{f"hltb_{name}": (200, {}, page)})
            seconds: float = time.monotonic() - begin
            check(f"crafted {name} of HowLongToBeat: only the playtimes are missing", "10 h" not in text and "12,34" in text and seconds < 30, (seconds, text))

        many: str = "".join(CURATOR.format(id=number, text="Dog") for number in range(9000))
        text = await card(curator=as_json({"success": 1, "total_count": 1, "results_html": many}))
        check("impossibly long list of the curator isn't kept", "Dog" not in text and "12,34" in text, text)
        for name, part in {"open tags": "<div ", "comments": "<!--", "entities": "&#", "less-than signs": "<", "attributes": "<div a='"}.items():
            begin = time.monotonic()
            gamedetails.parse_curator_list(part * (1_000_000 // len(part)))
            check(f"list of the curator with {name}: read soon", time.monotonic() - begin < 5, f"{time.monotonic() - begin:.1f} s")
    server.shutdown()
    server.server_close()


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected([Expected(r"plugins\.gamedetails \[(WARNING|ERROR)\] [^\n]*", most=None)])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
