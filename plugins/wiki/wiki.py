import asyncio
from dataclasses import dataclass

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
    except wikipedia.exceptions.DisambiguationError as e:
        await ctx.reply(f"Error: Disambiguation. You may want to try {' | '.join(escape(option) for option in e.options[:10])}. ")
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

    await ctx.reply(f"[{escape(page.title)}]({page.url}): {escape(summary)}")
