import asyncio
import html
import logging
import math
import re
import time
from collections.abc import Awaitable
from typing import NamedTuple

from dataclasses import dataclass, field
from datetime import timedelta

import aiohttp
from urlextract import URLExtract
from yarl import URL

from smith_api import CommandContext, Context, Edit, EventContext, Message, OldState, Plugin, Reaction, SentMessage, UpgradeContext

# the plugin's logger, as ctx.log, for the functions without a context
logger = logging.getLogger("plugins.friendly_frontends")


@dataclass
class Config:
    """friendly_frontends.yaml"""

    # the rooms the command is offered in, all if empty
    room_list: list[str] = field(default_factory=list)
    # domains and their service, extending or overriding DEFAULT_DOMAINS
    allowed_domains: dict[str, str] = field(default_factory=dict)
    # the settings of services differing from DEFAULT_FRONTENDS
    frontends: dict[str, dict] = field(default_factory=dict)


plugin = Plugin(
    "friendly_frontends",
    category="General",
    description="Posts a link to a more (privacy) friendly frontend, if a link to a supported service is detected",
    config=Config,
)

# Domains and the service they belong to. Subdomains listed in IGNORED_SUBDOMAINS don't have to be listed separately.
DEFAULT_DOMAINS: dict[str, str] = {
    "x.com": "twitter",
    "twitter.com": "twitter",
    "youtube.com": "youtube",
    "music.youtube.com": "youtube",
    "youtu.be": "youtube",
    "instagram.com": "instagram",
    "reddit.com": "reddit",
    "redd.it": "reddit",
    "medium.com": "medium",
    "imgur.com": "imgur",
    "i.imgur.com": "imgur",
    "facebook.com": "facebook",
    "fb.watch": "facebook",
    "linkedin.com": "linkedin",
    "tiktok.com": "tiktok",
}

# The frontends used for each service, a hostname (or base url) or a list of up to MAX_FRONTENDS of them. Public instances
# come and go, override them in friendly_frontends.yaml if they stop working.
# An empty frontend disables the service: there is no known working public instance for it.
# The marker is text each page of the frontends' software contains, e.g. its name. Frontends answering with a page
# without it, e.g. a tarpit for bots serving generated text, count as down. An empty marker turns this check off.
DEFAULT_FRONTENDS: dict[str, dict[str, str | list[str]]] = {
    # Nitter
    "twitter": {"service_name": "X (Twitter)", "frontend": ["nitter.tiekoetter.is", "nitter.click", "nitter.mie.foundation"], "marker": "Nitter"},
    # Invidious
    "youtube": {"service_name": "YouTube", "frontend": ["invidious.tiekoetter.com", "yewtu.be", "inv.nadeko.net"], "marker": "Invidious"},
    # Kittygram
    "instagram": {
        "service_name": "Instagram",
        "frontend": ["kg.meowing.de", "kittygram.pussthecat.org", "kittygram.nadeko.net"],
        "marker": "Kittygram",
    },
    # Redlib
    "reddit": {"service_name": "Reddit", "frontend": ["redlib.hbubli.cc", "redlib.zanity.net", "redlib.utilibre.org"], "marker": "Redlib"},
    # Scribe, whose pages don't contain its name, but use Turbolinks
    "medium": {"service_name": "Medium", "frontend": ["scribe.rawbit.ninja", "scribe.r4fo.com"], "marker": "turbolinks"},
    # rimgo
    "imgur": {"service_name": "Imgur", "frontend": ["rimgo.aketawi.space", "anaimg.starbeamrainbowlabs.com", "r.opnxng.com"], "marker": "rimgo"},
    "facebook": {"service_name": "Facebook", "frontend": ""},
    "linkedin": {"service_name": "LinkedIn", "frontend": ""},
    "tiktok": {"service_name": "TikTok", "frontend": ""},
}

# frontends linked per service, further configured ones are ignored
MAX_FRONTENDS: int = 3
# frontends taking longer to respond are shown as slow until they do. Latencies below are shown in milliseconds with three
# digits, so this can't be more than a second.
SLOW_SECONDS: int = 1
# frontends not responding within this time are shown as down
CHECK_TIMEOUT_SECONDS: int = 10
# Frontends that have been shut down may answer with a notice instead of an error. Only the title and the description of
# their start page are searched for this, as its text may contain posts about something else being down.
# In all patterns for tags, [^<>]* and the lookahead keep the time in proportion to the length of the page, whatever a
# frontend sends: the event loop, and so the whole bot, waits for it.
OFFLINE_NOTICE: re.Pattern = re.compile(
    r"\b(?:is|are) (?:(?:now|currently|temporarily|permanently) )?(?:offline|down|unavailable|discontinued|suspended)\b"
    r"|\b(?:has|have) (?:been )?(?:shut down|discontinued|suspended)\b"
    r"|\bunder maintenance\b",
    re.IGNORECASE,
)
PAGE_DESCRIPTION: re.Pattern = re.compile(r"""<title\b[^<>]*>[^<]*|<meta\b(?=[^<>]*\bname=["']?description\b)[^<>]*>""", re.IGNORECASE)
# how much of a start page is read at most to find its title and description
MAX_HEAD_BYTES: int = 16384
# Frontends that can't show the shared content may answer with an error page, e.g. redlib's "Reddit blocked this request
# (403 Forbidden)". Its markup is searched for, as the title of a page showing the content is the content's own.
ERROR_PAGE: re.Pattern = re.compile(r"""<div\b[^<>]*\bid=["']?error\b""", re.IGNORECASE)
# Bot checks answer instead of the frontend, which people can still use in their browser, so they don't count as down even
# without the frontend's marker. Searched in the page's title.
BOT_CHECK: re.Pattern = re.compile(
    r"\bnot a (?:ro)?bot\b|\bprove you(?:'|’)?re (?:a )?human\b|\b(?:verifying|checking) (?:your )?browser\b|\bjust a moment\b",
    re.IGNORECASE,
)
PAGE_TITLE: re.Pattern = re.compile(r"<title\b[^<>]*>([^<]*)", re.IGNORECASE)
# how much of a content page is read at most to find an error or the frontend's marker
MAX_PAGE_BYTES: int = 65536
# answers to the request of the content meaning that the frontend doesn't have it
MISSING_STATUSES: list[int] = [404, 410]
# shown behind each frontend until its latency is measured. All latencies have the same width, so that the links don't move
# when the message is edited.
LATENCY_PLACEHOLDER: str = "xxx ms"
LATENCY_SLOW: str = " SLOW "
LATENCY_DOWN: str = " DOWN "
# reactions to the plugin's messages are answered with an explanation until this many messages have been posted after them
REACTION_MESSAGES: int = 1
# how long edits of a message are followed after its frontend links have been posted, as the old plugin interface did
EDITS_FOLLOWED: timedelta = timedelta(minutes=60)
# linked in the explanation if no doc_url is configured
DEFAULT_DOC_URL: str = "https://code.pack.rocks/alturiak/nio-smith/src/branch/master/plugins/friendly_frontends/README.md"
USER_AGENT: str = "nio-smith friendly_frontends plugin (+https://code.pack.rocks/alturiak/nio-smith)"

IGNORED_SUBDOMAINS: list[str] = ["www.", "m.", "mobile.", "old.", "new.", "np."]

# query parameters only used to track who shared a link, removed from the posted links
TRACKING_PARAMETERS: list[str] = ["fbclid", "gclid", "igsh", "igshid", "si", "feature", "share_id", "ref_src", "ref_url"]
# parameters that are only tracking parameters on a specific service ("t" is the start time on YouTube, for example)
SERVICE_TRACKING_PARAMETERS: dict[str, list[str]] = {"twitter": ["s", "t"]}

extractor: URLExtract | None = None


class FrontendLink(NamedTuple):
    name: str  # the name the frontend is shown with
    base: URL  # base url of the frontend
    url: URL  # link to the content on the frontend
    marker: str = ""  # text each page of the frontend contains, empty if it isn't checked


def get_domains(config: Config) -> dict[str, str]:
    """
    :return: the default domains, extended or overridden by the configured allowed_domains
    """

    return {**DEFAULT_DOMAINS, **(config.allowed_domains or {})}


def get_frontends(config: Config) -> dict[str, dict[str, str | list[str]]]:
    """
    :return: the default frontends. Configured entries only have to contain the settings that differ from the default.
    """

    frontends: dict[str, dict[str, str | list[str]]] = {service: dict(settings) for service, settings in DEFAULT_FRONTENDS.items()}
    for service, settings in (config.frontends or {}).items():
        frontends.setdefault(service, {}).update(settings or {})
    return frontends


def find_service(host: str, domains: dict[str, str]) -> str | None:
    """
    Find the service a hostname belongs to
    :param host: hostname of a link
    :param domains: Dict of domains and their service
    :return: the name of the service, None if the host is not supported
    """

    if host in domains:
        return domains[host]

    for subdomain in IGNORED_SUBDOMAINS:
        if host.startswith(subdomain):
            return domains.get(host[len(subdomain) :])

    return None


def frontend_list(frontend: str | list[str] | None) -> list[str]:
    """
    :param frontend: the configured frontend setting of a service: a hostname (or base url), a list of them or empty
    :return: the first MAX_FRONTENDS non-empty frontends
    """

    frontends: list[str] = [frontend] if isinstance(frontend, str) else list(frontend or [])
    return [str(entry) for entry in frontends if entry][:MAX_FRONTENDS]


def frontend_base(frontend: str) -> URL:
    """
    :param frontend: hostname (or base url) of a frontend
    :return: the base url of the frontend
    """

    return URL(frontend if "://" in frontend else f"https://{frontend}")


def frontend_name(frontend: str) -> str:
    """
    :param frontend: hostname (or base url) of a frontend
    :return: the name the frontend is shown with: its hostname, followed by the path of a base url
    """

    base: URL = frontend_base(frontend)
    return f"{base.host}{base.path.rstrip('/')}"


def build_frontend_url(url: URL, service: str, frontend: str) -> URL | None:
    """
    Build the link to the same content on the frontend
    :param url: the original link
    :param service: name of the service the link belongs to
    :param frontend: hostname (or base url) of the frontend
    :return: the new link, None if the original link doesn't point to any specific content
    """

    base: URL = frontend_base(frontend)
    path: str = url.path
    query: dict[str, str] = dict(url.query)
    segments: list[str] = [segment for segment in path.split("/") if segment]

    if service == "youtube":
        if url.host == "youtu.be" and segments:
            path, query = "/watch", {"v": segments[0], **query}
        elif len(segments) == 2 and segments[0] in ["shorts", "live", "embed"]:
            path, query = "/watch", {"v": segments[1], **query}

    elif service == "twitter" and segments[:3] == ["i", "web", "status"]:
        path = "/".join(["", "i", "status", *segments[3:]])

    elif service == "instagram" and segments:
        # "share"-links contain an opaque token only Instagram can resolve
        if segments[0] == "share":
            return None
        if segments[0] == "tv":
            path = path.replace("/tv/", "/p/", 1)

    elif service == "reddit" and url.host == "redd.it" and len(segments) == 1:
        path = f"/comments/{segments[0]}"

    # don't post links to the frontpage of a service
    if path in ["", "/"] and not query:
        return None

    ignored: list[str] = TRACKING_PARAMETERS + SERVICE_TRACKING_PARAMETERS.get(service, [])
    query = {key: value for key, value in query.items() if key not in ignored and not key.startswith("utm_")}

    return base.with_path(base.path.rstrip("/") + path).with_query(query).with_fragment(url.fragment)


def convert_url(config: Config, link: str) -> tuple[str, list[FrontendLink]] | None:
    """
    Convert a link to a supported service into links to the configured frontends
    :param config: the plugin's configuration
    :param link: the original link
    :return: the name of the service and the links to each frontend, None if the link can't or doesn't need
             to be converted
    """

    try:
        url: URL = URL(link)
        if url.scheme not in ["http", "https"] or not url.host:
            return None

        service: str | None = find_service(url.host.lower().rstrip("."), get_domains(config))
        if not service:
            return None

        settings: dict[str, str | list[str]] = get_frontends(config).get(service, {})
        frontend_links: list[FrontendLink] = []
        for frontend in frontend_list(settings.get("frontend")):
            frontend_url: URL | None = build_frontend_url(url, service, frontend)
            if frontend_url is None:
                # the link doesn't point to any specific content, which doesn't depend on the frontend
                return None
            marker: str = str(settings.get("marker") or "")
            frontend_links.append(FrontendLink(frontend_name(frontend), frontend_base(frontend), frontend_url, marker))
    except ValueError as err:
        logger.warning(f"Could not convert link {link}: {err}")
        return None

    if not frontend_links:
        return None

    return str(settings.get("service_name", service)), frontend_links


def format_latency(latency: float | None) -> str:
    """
    :param latency: latency of a frontend in seconds, None if it's down, infinite if it hasn't responded yet
    :return: the latency in milliseconds, or in seconds from SLOW_SECONDS, or that the frontend is slow or down, as wide as
             LATENCY_PLACEHOLDER
    """

    if latency is None:
        return LATENCY_DOWN
    if latency == math.inf:
        return LATENCY_SLOW
    if latency >= SLOW_SECONDS:
        return f"{latency:4.1f} s"
    # latencies just below a second would be rounded up to 1000 ms
    return f"{min(round(latency * 1000), 999):3d} ms"


def format_frontend_links(frontend_links: list[FrontendLink], latencies: dict[str, float | None]) -> str:
    """
    :param frontend_links: the links to the content on each frontend
    :param latencies: latency of each link by its url (None if it's down), links not contained get a placeholder
    :return: HTML linking each frontend's name, followed by its latency
    """

    entries: list[str] = []
    for link in frontend_links:
        latency: str = format_latency(latencies[str(link.url)]) if str(link.url) in latencies else LATENCY_PLACEHOLDER
        # clients may collapse regular spaces or break lines at them, which would change the width
        latency = latency.replace(" ", "\N{NO-BREAK SPACE}")
        entries.append(f'<a href="{html.escape(str(link.url))}">{html.escape(link.name)}</a> <code>{latency}</code>')
    return " · ".join(entries)


def format_message(conversions: list[tuple[str, list[FrontendLink]]], latencies: dict[str, float | None]) -> str:
    """
    :param conversions: service name and frontend links of each converted link
    :param latencies: latency of each link by its url (None if it's down), empty if they aren't measured yet
    :return: HTML of the message listing the frontends, one line per link if there are several
    """

    if len(conversions) == 1:
        return f"🥷 {format_frontend_links(conversions[0][1], latencies)}"

    lines: list[str] = [f"{html.escape(service_name)}: {format_frontend_links(links, latencies)}" for service_name, links in conversions]
    return "<br>\n".join(["🥷", *lines])


async def read_page(response: aiohttp.ClientResponse, max_bytes: int, done: re.Pattern) -> str | None:
    """
    :param response: a frontend's response
    :param max_bytes: how much of the page is read at most
    :param done: the page is read until this is found in a complete tag, must not match across the end of one
    :return: the beginning of the page, None if it isn't html
    """

    if response.content_type != "text/html":
        return None

    page: bytearray = bytearray()
    searched: int = 0
    async for chunk in response.content.iter_any():
        page += chunk
        if len(page) >= max_bytes:
            break
        # every tag once, when it's complete, however small the pieces are the page arrives in
        if b">" in chunk:
            end: int = page.rindex(b">") + 1
            if done.search(page[searched:end].decode("utf-8", errors="replace")):
                break
            searched = end
    return page[:max_bytes].decode("utf-8", errors="replace")


async def shows_offline_notice(response: aiohttp.ClientResponse) -> bool:
    """
    :param response: a frontend's response to the request of its start page, its body is read up to the end of the head
    :return: True if the title or the description of the page says that the frontend is offline
    """

    page: str | None = await read_page(response, MAX_HEAD_BYTES, re.compile(r"</head", re.IGNORECASE))
    return page is not None and any(OFFLINE_NOTICE.search(html.unescape(element)) for element in PAGE_DESCRIPTION.findall(page))


async def shows_error_page(response: aiohttp.ClientResponse, marker: str) -> bool:
    """
    :param response: a frontend's response to the request of the shared content, its body is read up to an error
    :param marker: text the frontend's pages contain, not checked if it's empty
    :return: True if the page is an error page instead of the content, or a successful answer without the marker, unless
             it's a bot check
    """

    page: str | None = await read_page(response, MAX_PAGE_BYTES, ERROR_PAGE)
    if page is None:
        return False
    if ERROR_PAGE.search(page):
        return True
    if not marker or response.status >= 300 or marker in page:
        return False
    title: re.Match | None = PAGE_TITLE.search(page)
    return not (title and BOT_CHECK.search(html.unescape(title.group(1))))


def is_down(response: aiohttp.ClientResponse) -> bool:
    """
    Bot checks and rate limits don't count as down, as people can still use the frontend in their browser.
    :param response: a frontend's response
    :return: True for server errors and status 451 (unavailable for legal reasons)
    """

    return response.status >= 500 or response.status == 451


async def start_page_up(session: aiohttp.ClientSession, url: URL) -> bool:
    """
    Check that a frontend's start page doesn't say that it's offline. Only the title and description of the start page
    are searched for this, as a page showing the shared content has the content's own.
    :param session:
    :param url: base url of the frontend
    :return: False if the frontend didn't answer, or answered with an error or a notice that it's offline
    """

    try:
        async with session.get(url) as response:
            return not is_down(response) and not await shows_offline_notice(response)
    except (TimeoutError, aiohttp.ClientError) as err:
        logger.debug(f"Frontend {url} is not reachable: {type(err).__name__} {err}")
        return False


async def measure_latency(session: aiohttp.ClientSession, link: FrontendLink, start_page: Awaitable[bool]) -> float | None:
    """
    Measure the time a frontend takes to answer the request of the shared content, including the connection setup.
    :param session:
    :param link: the link to the content on the frontend
    :param start_page: whether the frontend's start page is up, checked at the same time
    :return: latency in seconds, None if the frontend didn't answer, or answered with an error, an error page, the
             content missing or a page without the frontend's marker, or if its start page isn't up
    """

    url: URL = link.url

    start: float = time.perf_counter()
    latency: float | None = None
    try:
        async with session.get(url) as response:
            latency = time.perf_counter() - start
            if is_down(response) or response.status in MISSING_STATUSES or await shows_error_page(response, link.marker):
                latency = None
    except (TimeoutError, aiohttp.ClientError) as err:
        logger.debug(f"Frontend {url.origin()} is not reachable: {type(err).__name__} {err}")
    return latency if await start_page else None


async def post_latencies(message: SentMessage, conversions: list[tuple[str, list[FrontendLink]]]):
    """
    Measure the latencies of all links at the same time and add them to the message linking them. It is edited after
    SLOW_SECONDS at the latest, showing frontends that haven't responded yet as slow, and once more when all of these
    have responded or turned out to be down.
    :param message: the message linking the frontends
    :param conversions: service name and frontend links of each converted link
    """

    # each link once, even if it's posted several times, and each frontend's start page once
    links: dict[str, FrontendLink] = {str(link.url): link for _, frontend_links in conversions for link in frontend_links}
    timeout: aiohttp.ClientTimeout = aiohttp.ClientTimeout(total=CHECK_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": USER_AGENT}) as session:
        bases: dict[str, URL] = {str(link.base): link.base for link in links.values()}
        start_pages: dict[str, asyncio.Task] = {key: asyncio.create_task(start_page_up(session, base)) for key, base in bases.items()}
        tasks: dict[str, asyncio.Task] = {url: asyncio.create_task(measure_latency(session, link, start_pages[str(link.base)])) for url, link in links.items()}
        _, pending = await asyncio.wait(tasks.values(), timeout=SLOW_SECONDS)
        latencies: dict[str, float | None] = {url: math.inf if task in pending else task.result() for url, task in tasks.items()}
        await message.edit(format_message(conversions, latencies), link_previews=False)
        if pending:
            latencies = {url: await task for url, task in tasks.items()}
            await message.edit(format_message(conversions, latencies), link_previews=False)


@plugin.handler
async def explain(ctx: EventContext[Reaction]):
    """Answer the first reaction to one of the plugin's messages with a brief explanation"""

    if not ctx.unwatch(Reaction, handler=explain, of=ctx.event.relates_to):
        return
    configured: str | None = next((summary.doc_url for summary in ctx.bot.plugins() if summary.name == plugin.name), None)
    doc_url: str = html.escape(configured or DEFAULT_DOC_URL)
    await ctx.reply(
        f'🥷 The same content on privacy-friendly frontends, with their response times. <a href="{doc_url}">More information</a>',
        markdown=False,
        link_previews=False,
    )


@plugin.on_old_state
async def enabled_rooms(ctx: Context, state: OldState):
    """Take over the rooms friendly frontends were turned on in, kept as dynamic hooks by the old plugin interface"""

    rooms: list[str] = await ctx.data.get("rooms", [])
    await ctx.data.set("rooms", list(dict.fromkeys(rooms + state.hook_rooms("m.room.message", "frontends_message"))))


@plugin.on_room_upgrade
async def move_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    rooms: list[str] = await ctx.data.get("rooms", [])
    if old_room_id in rooms:
        await ctx.data.set("rooms", list(dict.fromkeys(new_room_id if room == old_room_id else room for room in rooms)))
    return []


async def is_enabled(ctx: Context, room_id: str) -> bool:
    return room_id in await ctx.data.get("rooms", [])


@plugin.command("friendly_frontends", rooms=lambda config: config.room_list, power_level=50)
async def frontends_command(ctx: CommandContext):
    """Enable/disable automatic links to privacy-friendly frontends (disabled by default)"""

    rooms: list[str] = await ctx.data.get("rooms", [])
    if ctx.room.id in rooms:
        rooms.remove(ctx.room.id)
        await ctx.data.set("rooms", rooms)
        await ctx.reply("Friendly frontends disabled.")
    else:
        await ctx.data.set("rooms", rooms + [ctx.room.id])
        await ctx.reply("Friendly frontends enabled.")


def find_conversions(config: Config, body: str) -> list[tuple[str, list[FrontendLink]]]:
    """
    :param config: the plugin's configuration
    :param body: the body of a message
    :return: service name and frontend links of each link to a supported service the message contains, except in the
             text of a replied-to message
    """

    global extractor
    if extractor is None:
        extractor = URLExtract()

    # strip body of replied-to text from the message
    message: str = "\n".join([line for line in body.split("\n") if not line.startswith("> ")])

    conversions: list[tuple[str, list[FrontendLink]]] = []
    for url in extractor.find_urls(message):
        conversion: tuple[str, list[FrontendLink]] | None = convert_url(config, url)
        if conversion and conversion not in conversions:
            conversions.append(conversion)
    return conversions


def link_urls(conversions: list[tuple[str, list[FrontendLink]]]) -> list[str]:
    """
    :param conversions: service name and frontend links of each converted link
    :return: the frontend links, to find out whether an edit has changed them
    """

    return [str(link.url) for _, frontend_links in conversions for link in frontend_links]


@plugin.on(Message)
async def frontends_message(ctx: EventContext[Message]):
    """
    Post links to privacy-friendly frontends for all links to supported services contained in a message, then measure the
    frontends' latencies and add them by editing the posted message
    """

    if await is_enabled(ctx, ctx.room.id) and (conversions := find_conversions(ctx.config, ctx.event.body)):
        await post_links(ctx, ctx.event.id, conversions)


async def post_links(ctx: EventContext, message_id: str, conversions: list[tuple[str, list[FrontendLink]]]):
    """
    Post the frontend links for a message, then measure the frontends' latencies and add them by editing the posted message
    :param ctx:
    :param message_id: the message containing the links to the services
    :param conversions: service name and frontend links of each converted link
    """

    # the links lead to the same content as the original message's, which clients may have previewed already
    # converted like the edit below, which always is, so that both have the same layout
    sent: SentMessage = await ctx.reply(format_message(conversions, {}), link_previews=False)
    # before measuring the latencies, so that reactions in the meantime are answered, too
    ctx.watch(Reaction, of=sent, handler=explain, max_messages=REACTION_MESSAGES)
    # to edit the links along with the message
    ctx.watch(Edit, of=message_id, handler=frontends_edited, expires=EDITS_FOLLOWED, context={"notice": sent.id, "links": link_urls(conversions)})
    await post_latencies(sent, conversions)


@plugin.on(Edit)
async def frontends_edit(ctx: EventContext[Edit]):
    """Post frontend links for links added by editing the room's latest message, if it has none yet"""

    if ctx.watching(Edit, handler=frontends_edited, of=ctx.event.replaces) or not await is_enabled(ctx, ctx.room.id):
        return
    if conversions := find_conversions(ctx.config, ctx.event.body):
        await post_links(ctx, ctx.event.replaces, conversions)


@plugin.handler
async def frontends_edited(ctx: EventContext[Edit]):
    """
    Follow the edit of a message with frontend links: edit them if its links have changed and measure the latencies again,
    or redact them if it doesn't contain any anymore
    """

    if not await is_enabled(ctx, ctx.room.id):
        return
    conversions: list[tuple[str, list[FrontendLink]]] = find_conversions(ctx.config, ctx.event.body)
    notice: SentMessage = ctx.room.message(ctx.context["notice"], notice=True)
    if not conversions:
        ctx.unwatch(Edit, handler=frontends_edited, of=ctx.event.replaces)
        await notice.redact()
    elif link_urls(conversions) != ctx.context["links"]:
        ctx.set_context({**ctx.context, "links": link_urls(conversions)})
        await notice.edit(format_message(conversions, {}), link_previews=False)
        await post_latencies(notice, conversions)
