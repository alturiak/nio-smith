# -*- coding: utf8 -*-
import html
import logging
from typing import Dict, List, Optional

from nio import AsyncClient, RoomMessageText
from urlextract import URLExtract
from yarl import URL

from core.bot_commands import Command
from core.plugin import Plugin

logger = logging.getLogger(__name__)
plugin = Plugin(
    "friendly_frontends",
    "General",
    "Posts a link to a more (privacy) friendly frontend, if a link to a supported service is detected",
)

# Domains and the service they belong to. Subdomains listed in IGNORED_SUBDOMAINS don't have to be listed separately.
DEFAULT_DOMAINS: Dict[str, str] = {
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

# The frontend used for each service. Public instances come and go, override them in friendly_frontends.yaml if they stop working.
# An empty frontend disables the service: there is no known working public instance for it.
DEFAULT_FRONTENDS: Dict[str, Dict[str, str]] = {
    "twitter": {"service_name": "X (Twitter)", "frontend": "nitter.mie.foundation"},
    "youtube": {"service_name": "YouTube", "frontend": "invidious.tiekoetter.com"},
    "instagram": {"service_name": "Instagram", "frontend": "kg.meowing.de"},
    "reddit": {"service_name": "Reddit", "frontend": "redlib.zanity.net"},
    "medium": {"service_name": "Medium", "frontend": "scribe.rawbit.ninja"},
    "imgur": {"service_name": "Imgur", "frontend": "imgur.nerdvpn.de"},
    "facebook": {"service_name": "Facebook", "frontend": ""},
    "linkedin": {"service_name": "LinkedIn", "frontend": ""},
    "tiktok": {"service_name": "TikTok", "frontend": ""},
}

IGNORED_SUBDOMAINS: List[str] = ["www.", "m.", "mobile.", "old.", "new.", "np."]

# query parameters only used to track who shared a link, removed from the posted links
TRACKING_PARAMETERS: List[str] = ["fbclid", "gclid", "igsh", "igshid", "si", "feature", "share_id", "ref_src", "ref_url"]
# parameters that are only tracking parameters on a specific service ("t" is the start time on YouTube, for example)
SERVICE_TRACKING_PARAMETERS: Dict[str, List[str]] = {"twitter": ["s", "t"]}

extractor: Optional[URLExtract] = None


def setup():
    """
    This just moves the initial setup-commands to the top for better readability
    :return: -
    """

    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("allowed_domains", default_value={}, is_required=False)
    plugin.add_config("frontends", default_value={}, is_required=False)
    plugin.add_command(
        "friendly_frontends",
        frontends_command,
        "Enable/disable automatic links to privacy-friendly frontends (disabled by default)",
        room_id=plugin.read_config("room_list"),
        power_level=50,
    )


def get_domains() -> Dict[str, str]:
    """
    :return: the default domains, extended or overridden by the configured allowed_domains
    """

    return {**DEFAULT_DOMAINS, **(plugin.read_config("allowed_domains") or {})}


def get_frontends() -> Dict[str, Dict[str, str]]:
    """
    :return: the default frontends. Configured entries only have to contain the settings that differ from the default.
    """

    frontends: Dict[str, Dict[str, str]] = {service: dict(settings) for service, settings in DEFAULT_FRONTENDS.items()}
    for service, settings in (plugin.read_config("frontends") or {}).items():
        frontends.setdefault(service, {}).update(settings or {})
    return frontends


def find_service(host: str, domains: Dict[str, str]) -> Optional[str]:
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


def build_frontend_url(url: URL, service: str, frontend: str) -> Optional[URL]:
    """
    Build the link to the same content on the frontend
    :param url: the original link
    :param service: name of the service the link belongs to
    :param frontend: hostname (or base url) of the frontend
    :return: the new link, None if the original link doesn't point to any specific content
    """

    base: URL = URL(frontend if "://" in frontend else f"https://{frontend}")
    path: str = url.path
    query: Dict[str, str] = dict(url.query)
    segments: List[str] = [segment for segment in path.split("/") if segment]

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

    ignored: List[str] = TRACKING_PARAMETERS + SERVICE_TRACKING_PARAMETERS.get(service, [])
    query = {key: value for key, value in query.items() if key not in ignored and not key.startswith("utm_")}

    return base.with_path(base.path.rstrip("/") + path).with_query(query).with_fragment(url.fragment)


def convert_url(link: str) -> Optional[str]:
    """
    Convert a link to a supported service into a link to the configured frontend
    :param link: the original link
    :return: HTML for the new link, None if the link can't or doesn't need to be converted
    """

    try:
        url: URL = URL(link)
        if url.scheme not in ["http", "https"] or not url.host:
            return None

        service: Optional[str] = find_service(url.host.lower().rstrip("."), get_domains())
        if not service:
            return None

        settings: Dict[str, str] = get_frontends().get(service, {})
        if not settings.get("frontend"):
            return None

        frontend_url: Optional[URL] = build_frontend_url(url, service, settings["frontend"])
    except ValueError as err:
        logger.warning(f"Could not convert link {link}: {err}")
        return None

    if frontend_url is None:
        return None

    service_name: str = html.escape(settings.get("service_name", service))
    link_html: str = html.escape(str(frontend_url))
    return f'Privacy-friendly {service_name} alternative: <a href="{link_html}">{link_html}</a>'


async def frontends_command(command: Command):
    """
    Turn automatic frontend links on or off for the current room
    :param command:
    :return:
    """

    if command.args:
        await plugin.respond_notice(command, "Usage: `friendly_frontends`")

    elif plugin.has_hook("m.room.message", frontends_message, room_id_list=[command.room.room_id]):
        # disable frontends
        plugin.del_hook("m.room.message", frontends_message, room_id_list=[command.room.room_id])
        await plugin.respond_notice(command, "Friendly frontends disabled.")

    else:
        # enable frontends
        plugin.add_hook("m.room.message", frontends_message, room_id_list=[command.room.room_id], hook_type="dynamic")
        await plugin.respond_notice(command, "Friendly frontends enabled.")


async def frontends_message(client: AsyncClient, room_id: str, event: RoomMessageText):
    """
    Post links to privacy-friendly frontends for all links to supported services contained in a message
    :param client:
    :param room_id:
    :param event:
    :return:
    """

    global extractor
    if extractor is None:
        extractor = URLExtract()

    # strip body of replied-to text from the message
    message: str = "\n".join([line for line in event.body.split("\n") if not line.startswith("> ")])

    links: List[str] = []
    for url in extractor.find_urls(message):
        link: Optional[str] = convert_url(url)
        if link and link not in links:
            links.append(link)

    if links:
        # the links lead to the same content as the original message's, which clients may have previewed already
        await plugin.send_notice(client, room_id, "<br>\n".join(links), markdown_convert=False, link_previews=False)


setup()
