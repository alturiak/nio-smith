"""
Checks of the wiki plugin against a local server answering like wikipedia's API, without a homeserver: articles,
suggestions, ambiguous keywords, languages, what wikipedia answers when it refuses requests, large answers, redirects, and
addresses which aren't wikipedia's.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/wiki/tests/test_wiki.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import gzip
import json
import os
import re
import sys
from urllib.parse import quote

from aiohttp import web

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from wiki import wiki  # noqa: E402

ROOM = "!heart-of-gold:example"
FORD = "@ford:example"
ARTICLES: dict[str, str] = {
    "Towel": "A towel is about the most massively useful thing.\nAny hitchhiker carries one.",
    "The Hitchhiker's Guide to the Galaxy": "Don't panic.",
}
DISAMBIGUATION = """{{wiktionary|Zaphod}}
'''Zaphod''' may refer to:
* [[wikt:zaphod|Zaphod]] in a dictionary
* [[Zaphod Beeblebrox#Heads|Zaphod]], president of the galaxy, see [[Galaxy]]
** the ship [[Heart of Gold]]
* [[Heart of Gold]] again
*** '''[[Zaphod (film)|Zaphod]]''', a film <!-- not [[Zarniwoop]] -->
#* [[Trillian]] in another kind of list
Not in the list: [[Vogon]]
"""
# anybody may write such a page, looking it up mustn't keep the bot busy
HOSTILE = "*" * 100_000 + "\n* [[Krikkit (planet)]]"

# logged for what wikipedia answers when it refuses requests
EXPECTED: list[Expected] = [
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: ValueError\('HTTP status 429'\)"),
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: JSONDecodeError\([^\n]*\)"),
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: ValueError\('too-busy: Try again later'\)"),
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: ValueError\('JSON nested too deeply'\)"),
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: ValueError\('HTTP status 30[12378], redirects are not followed'\)", 5),
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: ValueError\('more than 4194304 bytes'\)", 2),
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: ValueError\(\"the article's address belongs to another site\"\)", 4),
    Expected(r"\S+ \[WARNING\] Invalid response from wikipedia: AttributeError\([^\n]*\)"),
    Expected(r"\S+ \[WARNING\] Could not connect to wikipedia: ClientConnectorError: Cannot connect to host 127\.0\.0\.1:[^\n]*"),
]

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


class Wikipedia:
    """Answers the plugin's requests, `refusals` are the responses to give before that"""

    def __init__(self) -> None:
        self.url: str = ""
        self.refusals: list[web.Response] = []
        self.requests: list[web.Request] = []

    async def handle(self, request: web.Request) -> web.Response:
        self.requests.append(request)
        if self.refusals:
            return self.refusals.pop(0)
        query = request.query
        if query["action"] == "sitematrix":
            wikis = [("en", False), ("de", False), ("aa", True)]
            sites = {
                str(i): {"code": code, "site": [{"url": f"{self.url}/{code}", "code": "wiki", **({"closed": True} if closed else {})}]}
                for i, (code, closed) in enumerate(wikis)
            }
            # an address elsewhere
            sites["3"] = {"code": "fr", "site": [{"url": f"{self.url}:80/fr", "code": "wiki"}]}
            return web.json_response({"sitematrix": {"count": 4, **sites}})
        if query.get("list") == "search":
            found: str = {"towels": "Towel", "hitchhiker's guide": "The Hitchhiker's Guide to the Galaxy"}.get(query["srsearch"], "")
            info: dict = {"suggestion": "hitchhiker's guide"} if query["srsearch"] == "hitchikers gide" else {}
            return web.json_response({"query": {"searchinfo": info, "search": [{"title": found}] if found else []}})
        title: str = query["titles"][:1].upper() + query["titles"][1:]
        if query["prop"] == "revisions":
            content: str = HOSTILE if title == "Krikkit" else DISAMBIGUATION
            return web.json_response({"query": {"pages": [{"revisions": [{"slots": {"main": {"content": content}}}]}]}})
        if title == "De:Towel":
            return web.json_response({"query": {"interwiki": [{"title": "de:Towel", "iw": "de"}]}})
        page: dict = {"title": title, "fullurl": f"{self.url}{request.path.removesuffix('/w/api.php')}/wiki/{quote(title)}"}
        if title in ("Zaphod", "Krikkit"):
            page |= {"pageid": 2, "extract": f"{title} may refer to:", "pageprops": {"disambiguation": ""}}
        elif title in ARTICLES:
            page |= {"pageid": 1, "extract": ARTICLES[title]}
        else:
            page["missing"] = True
        return web.json_response({"query": {"pages": [page]}})


def memory() -> int:
    """:return: the most memory used since the last reset, in MB"""

    with open("/proc/self/status") as status:
        return next(int(line.split()[1]) // 1024 for line in status if line.startswith("VmHWM"))


async def main() -> None:
    wikipedia = Wikipedia()
    app = web.Application()
    app.router.add_get("/{path:.*}", wikipedia.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    wikipedia.url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    wiki.LANGUAGES_URL = wikipedia.url
    wiki.WIKI_URL = re.compile(re.escape(wikipedia.url) + "/[a-z]+")
    wiki.RETRY_SECONDS = 0

    async def answers(command: str) -> list[str]:
        bot = FakeBot(wiki.plugin, config=wiki.Config(), members={ROOM: {FORD: "Ford"}})
        await bot.command(command, room_id=ROOM, sender=FORD)
        return bot.texts()

    async def expect(name: str, command: str, *expected: str) -> None:
        texts: list[str] = await answers(command)
        check(name, texts == list(expected), texts)

    def towel(lang: str = "en") -> str:
        return f"[Towel]({wikipedia.url}/{lang}/wiki/Towel): A towel is about the most massively useful thing. Any hitchhiker carries one."

    refused = "Error: Invalid response from wikipedia, try again later."
    try:
        await expect("article of that title", "!w towel", towel())
        check("says who it is", all(request.headers["User-Agent"] == wiki.USER_AGENT for request in wikipedia.requests))
        await expect("German article", "!wd towel", towel("de"))
        await expect("article in a given language", "!wiki DE towel", towel("de"))
        await expect("article in the default language", "!wiki towel", towel())
        warning = "Warning: invalid language specified, defaulting to en."
        await expect("unknown language", "!wiki xx towel", warning, towel())
        await expect("language of a closed wiki", "!wiki aa towel", warning, towel())
        await expect("found by the search", "!w towels", towel())
        # text from wikipedia is escaped, see smith_api.escape()
        guide = f"[The Hitchhiker&#39;s Guide to the Galaxy]({wikipedia.url}/en/wiki/The%20Hitchhiker%27s%20Guide%20to%20the%20Galaxy): Don&#39;t panic."
        await expect("found with the suggested spelling", "!w hitchikers gide", guide)
        await expect("no article", "!w xyzzy", "Error: No article found.")
        await expect("title of another wiki", "!w de:towel", "Error: No article found.")
        await expect("several titles", "!w towel|zaphod", "Error: No article found.")
        await expect("ambiguous keyword", "!w zaphod", "Error: Disambiguation. You may want to try Zaphod Beeblebrox | Heart of Gold | Zaphod (film). ")
        started: float = asyncio.get_running_loop().time()
        await expect("ambiguous keyword, a page with a long line of asterisks", "!w krikkit", "Error: Disambiguation. You may want to try Krikkit (planet). ")
        seconds: float = asyncio.get_running_loop().time() - started
        check("such a page doesn't keep the bot busy", seconds < 2, f"{seconds:.1f} s")

        both = await asyncio.gather(answers("!w towel"), answers("!wd towel"))
        check("lookups in two languages at once", both == [[towel()], [towel("de")]], both)

        wikipedia.refusals = [web.Response(status=429, headers={"Retry-After": "0"}), web.Response(status=503)]
        await expect("tried again after too many requests", "!w towel", towel())
        wikipedia.refusals = [web.Response(status=429, headers={"Retry-After": "0"}) for _ in range(3)]
        await expect("still too many requests", "!w towel", refused)
        check("tried three times", not wikipedia.refusals)
        wikipedia.refusals = [web.Response(text="<html>Too busy</html>", content_type="text/html")]
        await expect("error page instead of JSON", "!w towel", refused)
        wikipedia.refusals = [web.json_response({"error": {"code": "too-busy", "info": "Try again later"}})]
        await expect("error of the API", "!w towel", refused)
        wikipedia.refusals = [web.json_response([])]
        await expect("unexpected JSON", "!w towel", refused)
        wikipedia.refusals = [web.Response(text='{"query": ' + "[" * 100000)]
        await expect("JSON nested too deeply", "!w towel", refused)

        # whoever runs or has taken over the service
        for status in (301, 302, 303, 307, 308):
            wikipedia.requests.clear()
            wikipedia.refusals = [web.Response(status=status, headers={"Location": f"{wikipedia.url}/de/w/api.php"})]
            await expect(f"redirect with status {status}", "!w towel", refused)
            check(f"which isn't followed ({status})", len(wikipedia.requests) == 1, [str(request.url) for request in wikipedia.requests])
        found: bytes = json.dumps(
            {"query": {"pages": [{"pageid": 1, "title": "Towel", "fullurl": wikipedia.url + "/en/wiki/Towel", "extract": "Large"}]}}
        ).encode()
        large = f"[Towel]({wikipedia.url}/en/wiki/Towel): Large"
        wikipedia.refusals = [web.Response(body=found.ljust(wiki.MAX_ANSWER_BYTES))]
        await expect("an answer of the largest size", "!w towel", large)
        wikipedia.refusals = [web.Response(body=found.ljust(wiki.MAX_ANSWER_BYTES + 1))]
        await expect("a larger one", "!w towel", refused)
        wikipedia.refusals = [web.Response(body=gzip.compress(found.ljust(64 * 1024 * 1024)), headers={"Content-Encoding": "gzip"})]
        with open("/proc/self/clear_refs", "w") as clear_refs:
            clear_refs.write("5")
        before: int = memory()
        await expect("a packed one", "!w towel", refused)
        check("which isn't unpacked", memory() - before < 20, f"{memory() - before} MB more")
        for address in ("javascript:alert(1)", "https://evil.example/", f"{wikipedia.url}/en/wiki/a b", f"{wikipedia.url}.evil.example/"):
            page: dict = {"pageid": 1, "title": "Towel", "fullurl": address, "extract": ""}
            wikipedia.refusals = [web.json_response({"query": {"pages": [page]}})]
            await expect(f"article at {address.replace(wikipedia.url, 'wikipedia')}", "!w towel", refused)
        page["fullurl"] = f"{wikipedia.url}/en/wiki/Towel_(film)"
        wikipedia.refusals = [web.json_response({"query": {"pages": [page]}})]
        await expect("brackets in an address", "!w towel", f"[Towel]({wikipedia.url}/en/wiki/Towel_%28film%29): ")
        check("only wikipedia's addresses taken from the list of languages", set(wiki.wikis) == {"en", "de"}, wiki.wikis)
    finally:
        await runner.cleanup()
    await expect("not reachable", "!w towel", "Error: Error connecting to wikipedia.")


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected(EXPECTED)
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
