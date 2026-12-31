"""
Asks HowLongToBeat for gamedetails.py in a process of its own, with limits of time and memory: howlongtobeatpy reads answers of any
size, and searches pages in ways that take very long or very much memory for crafted ones.

stdin: JSON (title, min_similarity, search_url: as returned by the last lookup, or null). stdout: JSON, see look_up(), or an error's
class
"""

import asyncio
import functools
import json
import sys
import time
from types import SimpleNamespace
from typing import Any

import aiohttp

# seconds of CPU time
MAX_CPU_SECONDS = 15
# address space
MAX_MEMORY_BYTES = 512 * 1024 * 1024
# of the address of the site's search, which the bot keeps: it comes from a script of the site
MAX_SEARCH_URL_LENGTH = 200
# the only addresses asked: the site's own pages name others, and redirects could lead into the bot's network
HOSTS: tuple[str, ...] = ("https://howlongtobeat.com", "https://www.howlongtobeat.com")


def limit_resources() -> None:
    """Have the system end this process if it takes too long, and refuse more memory"""

    try:
        import resource
    except ImportError:
        # Windows, gamedetails.py ends it after a while
        return
    for name, value in (("RLIMIT_CPU", MAX_CPU_SECONDS), ("RLIMIT_AS", MAX_MEMORY_BYTES)):
        try:
            resource.setrlimit(getattr(resource, name), (value, value))
        except (AttributeError, ValueError, OSError):
            # not supported, or there's a lower limit already
            pass


async def check_address(request: aiohttp.ClientRequest, handler: aiohttp.ClientHandlerType) -> aiohttp.ClientResponse:
    """Called for each request, also those redirected"""

    if str(request.url.origin()) not in HOSTS:
        raise PermissionError("not an address of HowLongToBeat")
    return await handler(request)


async def look_up(title: str, min_similarity: float, search_url: str | None) -> dict[str, Any]:
    """
    :param title: the game's title
    :param min_similarity: how similar the found game's name has to be, 0 to 1
    :param search_url: where the site's search was found by an earlier lookup, None to look for it
    :return: hours: of the most similar game for the story, with extras and for everything, each may be None, or None if there's no
             such game. search_url: for the next lookup, None if there's none or it's too long
    """

    from howlongtobeatpy import HowLongToBeat, SearchModifiers
    from howlongtobeatpy.HTMLRequests import HTMLRequests

    # the library only takes its sessions from here
    aiohttp.ClientSession = functools.partial(aiohttp.ClientSession, middlewares=(check_address,))
    if search_url:
        HTMLRequests.CACHED_SEARCH_INFO, HTMLRequests.CACHED_SEARCH_INFO_TIME = SimpleNamespace(search_url=search_url), time.time()
    games: list[Any] | None = await HowLongToBeat(min_similarity).async_search(
        title, search_modifiers=SearchModifiers.HIDE_DLC, similarity_case_sensitive=False
    )
    hours: list[float | None] | None = None
    if games:
        game: Any = max(games, key=lambda entry: entry.similarity)
        hours = [None if value is None else float(value) for value in (game.main_story, game.main_extra, game.completionist)]
    found: str | None = getattr(getattr(HTMLRequests, "CACHED_SEARCH_INFO", None), "search_url", None)
    return {"hours": hours, "search_url": found if found and len(found) <= MAX_SEARCH_URL_LENGTH else None}


def main() -> None:
    limit_resources()
    # the library's own messages would get between the result
    stdout, sys.stdout = sys.stdout, sys.stderr
    try:
        output: str = json.dumps(asyncio.run(look_up(**json.loads(sys.stdin.buffer.read()))))
    except Exception as err:
        output = json.dumps({"error": type(err).__name__})
    stdout.write(output)


if __name__ == "__main__":
    main()
