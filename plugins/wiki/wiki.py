import asyncio
import html
import json
import re
from dataclasses import dataclass
from typing import Any

import requests
import wikipedia
from urllib3.exceptions import NewConnectionError

from smith_api import CommandContext, Plugin, escape


@dataclass
class Config:
    """wiki.yaml"""

    # the language of lookups without one
    default_lang: str = "en"


plugin = Plugin("wiki", category="Lookup", description="Lookup keywords in various online encyclopedias", config=Config)

# the only addresses asked, and those of articles
API_URL = re.compile(r"https://[a-z0-9-]+\.wikipedia\.org/w/api\.php")
ARTICLE_URL = re.compile(r"https://[a-z0-9-]+\.wikipedia\.org/[^\s<>\"]+")
# list items and links of a disambiguation page
TAG = re.compile(r"<(/?(?:li|a))\b([^<>]*)>", re.IGNORECASE)
TIMEOUT_SECONDS: int = 20
# larger answers aren't read
MAX_ANSWER_BYTES: int = 4 * 1024 * 1024
MAX_OPTIONS: int = 10


class UnexpectedAnswer(ValueError):
    """Wikipedia answers with an error, or with something else than expected"""


def check_status(response: requests.Response, **_: Any) -> None:
    """
    Called with the headers of an answer. Has to be a hook, as requests otherwise reads the whole text of a redirect, however
    large, even if it isn't followed
    """

    if response.status_code != 200:
        response.close()
        raise UnexpectedAnswer(f"status {response.status_code}{', redirects are not followed' if response.is_redirect else ''}")


def find_options(page: str) -> list[str]:
    """
    The library's own search builds a tree of the whole page, which takes hundreds of times its size
    :param page: a disambiguation page in HTML
    :return: the text of the first link in each of its list items, except those of the table of contents
    """

    options: list[str] = []
    # list items without a link so far
    items: int = 0
    start: int | None = None
    for tag in TAG.finditer(page):
        name: str = tag[1].lower()
        if name == "li" and "tocsection" not in tag[2]:
            items += 1
        elif name == "/li" and items:
            items -= 1
        elif name == "a" and items and start is None:
            start = tag.end()
        elif name == "/a" and start is not None:
            # an item containing another one shares its first link
            options += [html.unescape(re.sub(r"<[^<>]*>", "", page[start : tag.start()]))] * min(items, MAX_OPTIONS)
            items, start = 0, None
            if len(options) >= MAX_OPTIONS:
                break
    return options[:MAX_OPTIONS]


def wiki_request(params: dict[str, Any]) -> dict[str, Any]:
    """
    Replaces the library's function for all requests, which reads answers of any size and follows redirects, also into the bot's
    network
    :raises requests.exceptions.RequestException: if wikipedia can't be reached
    :raises UnexpectedAnswer: if it answers with an error, a redirect, too much, or not with a JSON object
    :raises wikipedia.exceptions.DisambiguationError: instead of returning the content of a disambiguation page
    """

    # the library only knows http, which wikipedia redirects to https
    url: str = wikipedia.wikipedia.API_URL.replace("http://", "https://", 1)
    if not API_URL.fullmatch(url):
        raise UnexpectedAnswer("the language doesn't belong to an address of wikipedia")
    # the content is only requested for disambiguation pages
    disambiguation: bool = "rvparse" in params
    params = {"format": "json", "action": "query", **params, **({"redirects": ""} if disambiguation else {})}
    headers: dict[str, str] = {"User-Agent": wikipedia.wikipedia.USER_AGENT}

    body: bytearray = bytearray()
    with requests.get(
        url, params=params, headers=headers, timeout=TIMEOUT_SECONDS, allow_redirects=False, stream=True, hooks={"response": check_status}
    ) as response:
        # unpacked bit by bit, so that little data can't become a lot of it
        for part in response.iter_content(16 * 1024):
            body += part
            if len(body) > MAX_ANSWER_BYTES:
                raise UnexpectedAnswer(f"more than {MAX_ANSWER_BYTES} bytes")
    try:
        data: Any = json.loads(body)
    except RecursionError as err:
        raise UnexpectedAnswer("JSON nested too deeply") from err
    if not isinstance(data, dict):
        raise UnexpectedAnswer("no JSON object")

    query: Any = data.get("query")
    if isinstance(query, dict):
        # the page is the one redirected to already. The library would request it again, without an end if it's redirected again
        query.pop("redirects", None)
        if disambiguation:
            page: dict[str, Any] = next(iter(query["pages"].values()))
            raise wikipedia.exceptions.DisambiguationError(params["titles"], find_options(page["revisions"][0]["*"]))
    return data


wikipedia.wikipedia._wiki_request = wiki_request


@plugin.command()
async def wiki(ctx: CommandContext, *keyword: str):
    """Lookup a keyword in wikipedia of any language (default: `default_lang` of the configuration, en if not set), e.g. `wiki fr Futurama`"""

    if len(keyword) > 1 and len(keyword[0]) == 2:
        await lookup_wikipedia(ctx, " ".join(keyword[1:]), keyword[0])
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
    # all requests to wikipedia may fail, e.g. if it refuses them and answers with an error page instead of JSON
    try:
        if lang in await asyncio.to_thread(wikipedia.languages):
            await asyncio.to_thread(wikipedia.set_lang, lang)
        else:
            await asyncio.to_thread(wikipedia.set_lang, default_lang)
            await ctx.reply(f"Warning: invalid language specified, defaulting to {default_lang}.")

        # the page of that title first: the library's suggestions change titles it would find, e.g. Futurama to futural
        try:
            page: wikipedia.WikipediaPage = await asyncio.to_thread(wikipedia.page, query, auto_suggest=False)
        except wikipedia.exceptions.PageError:
            page = await asyncio.to_thread(wikipedia.page, query, auto_suggest=True)
        summary: str = await asyncio.to_thread(wikipedia.summary, page.title, sentences=3, auto_suggest=False)
        if not ARTICLE_URL.fullmatch(page.url):
            raise UnexpectedAnswer("the article's address belongs to another site")
    except wikipedia.exceptions.DisambiguationError as e:
        await ctx.reply(f"Error: Disambiguation. You may want to try {' | '.join(escape(option) for option in e.options[:MAX_OPTIONS])}. ")
        return
    except wikipedia.exceptions.PageError:
        await ctx.reply("Error: No article found.")
        return
    except (
        NewConnectionError,
        ConnectionError,
        requests.exceptions.ConnectionError,
        requests.exceptions.Timeout,
        wikipedia.exceptions.HTTPTimeoutError,
    ) as err:
        ctx.log.warning(f"Could not connect to wikipedia: {err!r}")
        await ctx.reply("Error: Error connecting to wikipedia.")
        return
    except (requests.exceptions.RequestException, ValueError, wikipedia.exceptions.WikipediaException) as err:
        # requests' JSONDecodeError is both a RequestException and a ValueError
        ctx.log.warning(f"Invalid response from wikipedia: {err!r}")
        await ctx.reply("Error: Invalid response from wikipedia, try again later.")
        return

    # brackets could end the link
    url: str = page.url.replace("(", "%28").replace(")", "%29")
    await ctx.reply(f"[{escape(page.title)}]({url}): {escape(summary)}")
