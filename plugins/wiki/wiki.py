import asyncio
import logging

import requests
import wikipedia
from urllib3.exceptions import NewConnectionError

from core.bot_commands import Command
from core.plugin import Plugin

logger = logging.getLogger(__name__)
plugin = Plugin("wiki", "Lookup", "Lookup keywords in various online encyclopedias")


def setup():
    """
    This just moves the initial setup-commands to the top for better readability
    :return: -
    """
    plugin.add_config("default_lang", default_value="en", is_required=True)
    plugin.add_command("w", lookup_wikipedia_en, "Lookup `keyword` on en.wikipedia.org. Alias for `wiki en <keyword>`.")
    plugin.add_command("wd", lookup_wikipedia_de, "Lookup `keyword` on de.wikipedia.org. Alias for `wiki de <keyword>`.")
    plugin.add_command(
        "wiki",
        lookup_wikipedia,
        f"Lookup a keyword in wikipedia of any language (default: {plugin.read_config('default_lang')})   \nUsage: `wiki [LANG] <keyword>`",
    )


async def lookup_wikipedia(command: Command, lang: str | None = None):
    """
    Check if an optional language has been provided, lookup the keyword(s) and post the results to the room.
    :param command:
    :param lang: optional language of wikipedia to do the lookup in.
    :return:
    """

    wiki: wikipedia = wikipedia
    if not lang and len(command.args) > 1 and len(command.args[0]) == 2:
        lang: str = command.args[0]
        query: str = " ".join(command.args[1:])
    elif lang:
        query: str = " ".join(command.args)
    else:
        lang: str = plugin.read_config("default_lang")
        query: str = " ".join(command.args)

    # all requests to wikipedia may fail, e.g. if it refuses them and answers with an error page instead of JSON
    try:
        if lang in await asyncio.to_thread(wiki.languages):
            await asyncio.to_thread(wiki.set_lang, lang)
        else:
            await asyncio.to_thread(wiki.set_lang, plugin.read_config("default_lang"))
            await plugin.respond_notice(command, f"Warning: invalid language specified, defaulting to {plugin.read_config('default_lang')}.")

        page: wikipedia.WikipediaPage = await asyncio.to_thread(wiki.page, query)
        summary: str = await asyncio.to_thread(wiki.summary, query, sentences=3)
    except wikipedia.exceptions.DisambiguationError as e:
        await plugin.respond_notice(command, f"Error: Disambiguation. You may want to try {' | '.join(e.options[:10])}. ")
        return
    except wikipedia.exceptions.PageError:
        await plugin.respond_notice(command, "Error: No article found.")
        return
    except (
        NewConnectionError,
        ConnectionError,
        requests.exceptions.ConnectionError,
        requests.exceptions.Timeout,
        wikipedia.exceptions.HTTPTimeoutError,
    ) as err:
        logger.warning(f"Could not connect to wikipedia: {err!r}")
        await plugin.respond_notice(command, "Error: Error connecting to wikipedia.")
        return
    except (requests.exceptions.RequestException, ValueError, wikipedia.exceptions.WikipediaException) as err:
        # requests' JSONDecodeError is both a RequestException and a ValueError
        logger.warning(f"Invalid response from wikipedia: {err!r}")
        await plugin.respond_notice(command, "Error: Invalid response from wikipedia, try again later.")
        return

    await plugin.respond_notice(command, f"[{page.title}]({page.url}): {summary}")


async def lookup_wikipedia_en(command: Command):
    """
    Command to lookup a keyword in Wikipedia en
    :param command:
    :return:
    """

    await lookup_wikipedia(command, lang="en")


async def lookup_wikipedia_de(command: Command):
    """
    Command to lookup a keyword in Wikipedia de
    :param command:
    :return:
    """

    await lookup_wikipedia(command, lang="de")


setup()
