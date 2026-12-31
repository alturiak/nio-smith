import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any

import aiohttp

from smith_api import CommandContext, Plugin, escape


@dataclass
class Config:
    """wiki.yaml"""

    # the language of lookups without one
    default_lang: str = "en"


plugin = Plugin("wiki", category="Lookup", description="Lookup keywords in various online encyclopedias", config=Config)

# the only addresses taken from the list of languages
WIKI_URL = re.compile(r"https://[a-z0-9-]+\.wikipedia\.org")
# lists wikipedia's languages, any of its wikis does
LANGUAGES_URL: str = "https://en.wikipedia.org"
# wikipedia refuses requests of clients that don't say who they are
USER_AGENT: str = "nio-smith wiki plugin (+https://code.pack.rocks/alturiak/nio-smith)"
TIMEOUT_SECONDS: int = 20
# larger answers aren't read. An article's source, for its options, may have 2 MB
MAX_ANSWER_BYTES: int = 4 * 1024 * 1024
SENTENCES: int = 3
MAX_OPTIONS: int = 10
# requests refused because of too many of them or an overloaded server are tried again, after the time the server asks for
RETRY_STATUS: tuple[int, ...] = (429, 503)
RETRIES: int = 2
RETRY_SECONDS: int = 2
MAX_RETRY_SECONDS: int = 10

# the first link of each list item of a disambiguation page, without links to other wikis like [[wikt:mercury]].
# Anybody may write these pages: `++` and `*+` keep what they've matched, otherwise a line of 100000 asterisks takes 10 s and more
OPTION = re.compile(r"^\*++[^\[\n]*+\[\[(?!:?[a-z-]+:)([^\]|#\n]+)", re.MULTILINE)

# the addresses of wikipedia's wikis by language, once they've been requested
wikis: dict[str, str] = {}


class Disambiguation(Exception):
    """The keyword is ambiguous, the articles it may refer to are in `options`"""

    def __init__(self, options: list[str]):
        super().__init__()
        self.options: list[str] = options


@plugin.command()
async def wiki(ctx: CommandContext, *keyword: str):
    """Lookup a keyword in wikipedia of any language (default: `default_lang` of the configuration, en if not set), e.g. `wiki fr Futurama`"""

    if len(keyword) > 1 and len(keyword[0]) == 2:
        await lookup_wikipedia(ctx, " ".join(keyword[1:]), keyword[0].lower())
    else:
        await lookup_wikipedia(ctx, " ".join(keyword), ctx.config.default_lang)


@plugin.command()
async def w(ctx: CommandContext, *keyword: str):
    """Lookup `keyword` on en.wikipedia.org. Alias for `wiki en <keyword>`."""
    await lookup_wikipedia(ctx, " ".join(keyword), "en")


@plugin.command()
async def wd(ctx: CommandContext, *keyword: str):
    """Lookup `keyword` on de.wikipedia.org. Alias for `wiki de <keyword>`."""
    await lookup_wikipedia(ctx, " ".join(keyword), "de")


async def lookup_wikipedia(ctx: CommandContext, query: str, lang: str):
    """
    Lookup the keyword(s) and post the results to the room.
    :param query: what to look up
    :param lang: the language of wikipedia to do the lookup in, the default language if it doesn't exist
    """

    default_lang: str = ctx.config.default_lang
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS), headers={"User-Agent": USER_AGENT}) as session:
            if not wikis:
                wikis.update(await request_wikis(session))
            if lang not in wikis:
                await ctx.reply(f"Warning: invalid language specified, defaulting to {default_lang}.")
                lang = default_lang if default_lang in wikis else "en"
            page: dict[str, Any] | None = await find_article(session, wikis[lang], query)
        answer: str = "Error: No article found."
        if page is not None:
            summary: str = " ".join(page.get("extract", "").split())
            answer = f"[{escape(page['title'])}]({article_url(wikis[lang], page['fullurl'])}): {escape(summary)}"
    except Disambiguation as err:
        await ctx.reply(f"Error: Disambiguation. You may want to try {' | '.join(escape(option) for option in err.options)}. ")
        return
    except (aiohttp.ClientConnectionError, TimeoutError) as err:
        ctx.log.warning(f"Could not connect to wikipedia: {type(err).__name__}: {err}")
        await ctx.reply("Error: Error connecting to wikipedia.")
        return
    except (aiohttp.ClientError, ValueError, LookupError, TypeError, AttributeError) as err:
        # an error status, an error page instead of JSON, or JSON without what's needed
        ctx.log.warning(f"Invalid response from wikipedia: {err!r}")
        await ctx.reply("Error: Invalid response from wikipedia, try again later.")
        return

    await ctx.reply(answer)


def article_url(wiki_url: str, url: str) -> str:
    """
    :return: the address of an article for a Markdown link
    :raises ValueError: if it isn't one of that wiki
    """

    if not re.fullmatch(rf"{re.escape(wiki_url)}/[^\s<>\"]+", url):
        raise ValueError("the article's address belongs to another site")
    # brackets could end the link
    return url.replace("(", "%28").replace(")", "%29")


async def read_json(response: aiohttp.ClientResponse) -> dict[str, Any]:
    """
    :return: the JSON object a wiki answers with
    :raises ValueError: if it's something else, or too large
    """

    body: bytearray = bytearray()
    # counted after unpacking, as a small packed answer may become a very large one
    async for part in response.content.iter_chunked(16 * 1024):
        body += part
        if len(body) > MAX_ANSWER_BYTES:
            raise ValueError(f"more than {MAX_ANSWER_BYTES} bytes")
    try:
        return json.loads(body)
    except RecursionError as err:
        raise ValueError("JSON nested too deeply") from err


async def request(session: aiohttp.ClientSession, wiki_url: str, **params: str | int) -> dict[str, Any]:
    """
    Send a request to the API of a wiki (https://www.mediawiki.org/wiki/API)
    :raises aiohttp.ClientError: if it can't be reached
    :raises ValueError: if the answer is an error status, no JSON, or an error of the API
    """

    for retries_left in range(RETRIES, -1, -1):
        # redirects could lead into the bot's network
        async with session.get(f"{wiki_url}/w/api.php", params={"format": "json", "formatversion": 2, **params}, allow_redirects=False) as response:
            if response.status not in RETRY_STATUS or not retries_left:
                if response.status != 200:
                    # not raise_for_status(), whose error has the url with the keyword
                    raise ValueError(f"HTTP status {response.status}{', redirects are not followed' if 300 <= response.status < 400 else ''}")
                data: dict[str, Any] = await read_json(response)
                if "error" in data:
                    raise ValueError(f"{data['error'].get('code')}: {data['error'].get('info')}")
                return data
            # the time to wait may also be given as a date
            wait: str = response.headers.get("Retry-After", "")
        await asyncio.sleep(min(int(wait) if wait.isdecimal() else RETRY_SECONDS, MAX_RETRY_SECONDS))
    raise AssertionError("unreachable")


async def request_wikis(session: aiohttp.ClientSession) -> dict[str, str]:
    """:return: the addresses of the wikipedias of all languages, by language code"""

    data: dict[str, Any] = await request(
        session, LANGUAGES_URL, action="sitematrix", smtype="language", smlangprop="code|site", smsiteprop="url|code", smlimit="max"
    )
    languages: list[dict[str, Any]] = [language for key, language in data["sitematrix"].items() if key != "count"]
    return {
        language["code"]: site["url"]
        for language in languages
        for site in language["site"]
        if site["code"] == "wiki" and not site.get("closed") and WIKI_URL.fullmatch(site["url"])
    }


async def find_article(session: aiohttp.ClientSession, wiki_url: str, query: str) -> dict[str, Any] | None:
    """
    The article with the keyword as its title (ignoring the case of the first letter, following redirects), otherwise the
    first one wikipedia's search finds
    :return: the page with `title`, `fullurl` and `extract`, None if there's none
    :raises Disambiguation: if the keyword is ambiguous
    """

    if not query:
        return None
    page: dict[str, Any] | None = await request_page(session, wiki_url, query)
    if page is None and (title := await search(session, wiki_url, query)):
        page = await request_page(session, wiki_url, title)
    if page is not None and "disambiguation" in page.get("pageprops", {}):
        raise Disambiguation(await request_options(session, wiki_url, page["title"]))
    return page


async def request_page(session: aiohttp.ClientSession, wiki_url: str, title: str) -> dict[str, Any] | None:
    """:return: the page of that title with the start of its text, None if it doesn't exist"""

    # separates several titles
    if "|" in title:
        return None
    data: dict[str, Any] = await request(
        session,
        wiki_url,
        action="query",
        titles=title,
        redirects=1,
        prop="extracts|info|pageprops",
        inprop="url",
        ppprop="disambiguation",
        exsentences=SENTENCES,
        explaintext=1,
    )
    # without `pages` for titles of other wikis, e.g. `de:Futurama`
    pages: list[dict[str, Any]] = data.get("query", {}).get("pages", [])
    # `missing` or `invalid` instead of an id, special pages have neither
    return pages[0] if pages and "pageid" in pages[0] else None


async def search(session: aiohttp.ClientSession, wiki_url: str, query: str) -> str | None:
    """:return: the title of the first article found, or of the first one for the spelling wikipedia suggests if there's none"""

    for _ in range(2):
        data: dict[str, Any] = await request(session, wiki_url, action="query", list="search", srsearch=query, srlimit=1, srinfo="suggestion", srprop="")
        if results := data["query"]["search"]:
            return results[0]["title"]
        query = data["query"].get("searchinfo", {}).get("suggestion", "")
        if not query:
            break
    return None


async def request_options(session: aiohttp.ClientSession, wiki_url: str, title: str) -> list[str]:
    """:return: the first articles a disambiguation page lists, in its order"""

    data: dict[str, Any] = await request(session, wiki_url, action="query", titles=title, prop="revisions", rvprop="content", rvslots="main")
    content: str = data["query"]["pages"][0]["revisions"][0]["slots"]["main"]["content"]
    return list(dict.fromkeys(option.strip() for option in OPTION.findall(content)))[:MAX_OPTIONS]
