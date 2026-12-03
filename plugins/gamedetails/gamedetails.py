from typing import Any
import asyncio
import html
import json
import re
import time
import requests
from html.parser import HTMLParser

try:
    from howlongtobeatpy import HowLongToBeat, SearchModifiers
except ImportError:  # optional dependency (pip install howlongtobeatpy): without it the HowLongToBeat cells show n/a
    HowLongToBeat = None
    SearchModifiers = None
from core.bot_commands import Command
from core.plugin import Plugin
import logging

logger = logging.getLogger(__name__)

plugin = Plugin("gamedetails", "General", "Displays details from various sources for a given game title")

PCGW_API = "https://www.pcgamingwiki.com/w/api.php"
REQUEST_TIMEOUT = 10  # seconds; a hanging upstream must not block the bot forever
STEAM_APPDETAILS_API = "https://store.steampowered.com/api/appdetails"
# replaces store.steampowered.com/appreviews/<appid>?json=1, which Valve retired on 2026-10-22; no API key needed
STEAM_REVIEWS_API = "https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/"
PRICE_COUNTRY = "DE"  # country code for Steam and ITAD prices
ITAD_SHOP_STEAM = 61
ITAD_SHOP_GOG = 35
HLTB_MIN_SIMILARITY = 0.75  # name similarity (0-1); below this a HowLongToBeat hit is more likely another game than a spelling variant
# Can You Pet the Dog? also runs a Steam curator page; its review list is the only machine-readable source and is keyed by Steam app ID.
# The list comes as JSON (results_html = the entries as HTML), at most 50 entries per request, newest first.
CURATOR_ID = 36690498
CURATOR_LIST_API = f"https://store.steampowered.com/curator/{CURATOR_ID}/ajaxgetcuratorrecommendations/"
PETDOG_PAGE_SIZE = 50  # Steam caps the page size at 50
PETDOG_MAX_PAGES = 100  # safety cap for one crawl (about 1000 entries = 21 pages at the time of writing)
PETDOG_PAGE_DELAY = 0.2  # seconds between two requests of a crawl
PETDOG_REFRESH_SECONDS = 24 * 3600  # the list is crawled again once the cache is this old
PETDOG_RETRY_SECONDS = 15 * 60  # after a failed crawl Steam is left alone for this long
PETDOG_MAX_TEXT = 200  # characters of the curator's blurb shown in the card


def setup():
    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("enable_itad", default_value=False, is_required=True)
    plugin.add_config("itad_api_key", default_value=None, is_required=False)
    # PCGamingWiki only allows Cargo queries for signed-in users (error "permissiondenied" otherwise);
    # use a bot password from Special:BotPasswords here ("<account>@<botname>"), see pcgw_login()
    plugin.add_config("pcgw_username", default_value=None, is_required=True)
    plugin.add_config("pcgw_password", default_value=None, is_required=True)
    plugin.add_command("gd", gamedetails_command, "`gd <game title>` - Displays details from various sources for a given game title")
    plugin.add_command("proton", proton_command, "`proton <game title>` - Displays the Linux release and ProtonDB rating of a given game title")
    plugin.add_command("deal", deal_command, "`deal <game title>` - Displays the prices, best current deal and all-time low of a given game title")


proton_weight: dict[str, int] = {"platinum": 5, "gold": 4, "silver": 3, "bronze": 2, "borked": 1}

proton_emoji: dict[str, str] = {"platinum": "🏆", "gold": "🥇", "silver": "🥈", "bronze": "🥉", "borked": "💩"}


class ProtonRating:
    def __init__(self, rating: str):
        self.rating: str = rating

    def __str__(self):
        # __str__ must return a str; fall back to the raw tier name for tiers not in the table (e.g. "pending")
        return proton_emoji.get(self.rating, self.rating or "n/a")

    def __eq__(self, other):
        return self.rating == other.rating

    def __lt__(self, other):
        return proton_weight.get(self.rating, 0) < proton_weight.get(other.rating, 0)

    def __gt__(self, other):
        return proton_weight.get(self.rating, 0) > proton_weight.get(other.rating, 0)


class Game:
    def __init__(self):
        self.name: str = ""
        self.steamid: int = 0
        self.genre: str = ""
        self.publisher: str = ""
        self.release_windows: str = ""
        self.release_linux: str = ""
        self.release_macos: str = ""
        self.proton_rating: ProtonRating = ProtonRating("")
        self.proton_trend: ProtonRating = ProtonRating("")
        self.proton_native: bool | None = None
        self.currency: str = "EUR"
        self.steam_price: float | None = None
        self.steam_rating: int | None = None  # percent of positive Steam reviews
        self.gog_price: float | None = None
        self.itad_currency: str = "EUR"
        self.itad_historical_low: float | None = None
        self.itad_deal_active: bool | None = None  # True if the cheapest current deal is discounted
        self.itad_deal_store: str = ""
        self.itad_deal_price: float | None = None
        self.itad_deal_cut: int = 0  # discount in percent
        self.hltb_main: float | None = None  # HowLongToBeat, in hours
        self.hltb_extra: float | None = None
        self.hltb_completionist: float | None = None
        self.petdog_text: str | None = None  # blurb of the Can You Pet the Dog? curator for this game, None if not listed


_pcgw_session: requests.Session | None = None


def pcgw_login() -> requests.Session | None:
    """
    Log in to PCGamingWiki with a bot password (MediaWiki action=login) and return the authenticated session,
    or None on failure. Cargo queries are limited to signed-in users there.
    PCGamingWiki's normal login is a PluggableAuth redirect ("Login with PCGamingWiki Account"), which action=clientlogin
    cannot do without a browser, so pcgw_username/pcgw_password must be a bot password created at
    https://www.pcgamingwiki.com/wiki/Special:BotPasswords: username "<account>@<botname>", password as generated there.
    """
    username = plugin.read_config("pcgw_username")
    password = plugin.read_config("pcgw_password")
    if not username or not password:
        logger.error("pcgamingwiki: pcgw_username/pcgw_password are not configured; Cargo queries need a login")
        return None

    session = requests.Session()
    session.headers["User-Agent"] = "nio-smith gamedetails plugin (Matrix bot)"
    try:
        r = session.get(PCGW_API, params={"action": "query", "meta": "tokens", "type": "login", "format": "json"}, timeout=REQUEST_TIMEOUT)
        token = r.json()["query"]["tokens"]["logintoken"]
        r = session.post(
            PCGW_API,
            data={
                "action": "login",
                "lgname": username,
                "lgpassword": password,
                "lgtoken": token,
                "format": "json",
            },
            timeout=REQUEST_TIMEOUT,
        )
        result = r.json().get("login", {})
    except (requests.RequestException, KeyError, ValueError) as e:
        logger.error("pcgamingwiki login failed: %r", e)
        return None

    if result.get("result") != "Success":
        # "Failed" carries a reason; make sure the credentials are a bot password ("<account>@<botname>"), not the account password
        logger.error("pcgamingwiki login did not succeed: %s", result)
        return None
    return session


def get_pcgw_session(force_new: bool = False) -> requests.Session | None:
    global _pcgw_session
    if force_new or _pcgw_session is None:
        _pcgw_session = pcgw_login()
    return _pcgw_session


def fetch_pcgw_infobox(page_name: str) -> dict[str, Any] | None:
    """
    Fetch release dates and Steam AppIDs from the PCGamingWiki "Game" Cargo table (formerly Infobox_game; see Special:CargoTables).
    Returns the row as a dict (keys use spaces, e.g. "Released Windows"), or None if the
    query failed or the page has no infobox row.
    """
    # the title is interpolated into a Cargo where-clause; refuse anything that could break out of the string
    if '"' in page_name or "\\" in page_name:
        logger.warning("pcgamingwiki: refusing page name with quote/backslash: %r", page_name)
        return None

    params = {
        "action": "cargoquery",
        "tables": "Game",
        "fields": "Game.Released_Windows,Game.Released_Linux,Game.Released_Mac_OS,Game.Steam_AppID",
        "where": f'Game._pageName="{page_name}"',
        "format": "json",
    }

    data: dict[str, Any] = {}
    for attempt in (1, 2):
        # on the second attempt log in again: the cached session may have expired
        session = get_pcgw_session(force_new=(attempt == 2))
        if session is None:
            return None

        r = session.get(PCGW_API, params=params, timeout=REQUEST_TIMEOUT)
        if r.status_code != 200:
            logger.error("pcgamingwiki cargoquery HTTP %s for %r", r.status_code, page_name)
            return None

        data = r.json()
        # MediaWiki reports query errors as HTTP 200 with an "error" object and no "cargoquery" key
        error = data.get("error")
        if error and error.get("code") == "permissiondenied" and attempt == 1:
            continue
        break

    if "error" in data:
        logger.error("pcgamingwiki cargoquery error for %r: %s", page_name, data["error"])
        return None

    rows = data.get("cargoquery") or []
    if not rows:
        logger.info("pcgamingwiki: no infobox row for %r", page_name)
        return None
    return rows[0].get("title") or {}


async def fetch_is_there_any_deal(steam_app_id: int):
    api_key = plugin.read_config("itad_api_key")
    lookup_url = "https://api.isthereanydeal.com/games/lookup/v1"
    steam_app_id = int(steam_app_id)
    lookup_response = await asyncio.to_thread(requests.get, lookup_url, params={"key": api_key, "appid": steam_app_id}, timeout=REQUEST_TIMEOUT)
    if lookup_response.status_code == 200:
        lookup_data = lookup_response.json()
    else:
        return None

    # "game" is null when ITAD has no match for the app id
    game_id = (lookup_data.get("game") or {}).get("id")
    if not game_id:
        # no match for steam-id
        return None

    prices_url = "https://api.isthereanydeal.com/games/prices/v3"
    # country decides the currency; all shops are loaded so the cheapest deal can be found
    prices_params = {"key": api_key, "country": PRICE_COUNTRY}
    prices_response = await asyncio.to_thread(requests.post, prices_url, params=prices_params, json=[game_id], timeout=REQUEST_TIMEOUT)
    if prices_response.status_code != 200:
        return None

    return prices_response.json()


def itad_prices_by_shop(itad_data: list[dict[str, Any]] | None) -> dict[int, tuple[float, str]]:
    """
    Reduce an ITAD games/prices/v3 response to {shop id: (lowest current price, currency)}.
    """
    prices: dict[int, tuple[float, str]] = {}
    for entry in itad_data or []:
        for deal in entry.get("deals") or []:
            shop_id = (deal.get("shop") or {}).get("id")
            price = deal.get("price") or {}
            if shop_id is None or price.get("amount") is None:
                continue
            if shop_id not in prices or price["amount"] < prices[shop_id][0]:
                prices[shop_id] = (float(price["amount"]), price.get("currency") or "EUR")
    return prices


def itad_best_deal(itad_data: list[dict[str, Any]] | None) -> tuple[float, str, str, int] | None:
    """
    Cheapest current price over all shops of an ITAD games/prices/v3 response as
    (price, currency, shop name, discount in percent), or None if there is no price.
    """
    best: tuple[float, str, str, int] | None = None
    for entry in itad_data or []:
        for deal in entry.get("deals") or []:
            price = deal.get("price") or {}
            if price.get("amount") is None:
                continue
            candidate = (float(price["amount"]), price.get("currency") or "EUR", (deal.get("shop") or {}).get("name") or "?", int(deal.get("cut") or 0))
            if best is None or candidate[0] < best[0]:
                best = candidate
    return best


def itad_history_low(itad_data: list[dict[str, Any]] | None) -> tuple[float, str] | None:
    """
    All-time lowest price of an ITAD games/prices/v3 response as (price, currency), or None if unknown.
    """
    for entry in itad_data or []:
        low = (entry.get("historyLow") or {}).get("all") or {}
        if low.get("amount") is not None:
            return float(low["amount"]), low.get("currency") or "EUR"
    return None


async def fetch_howlongtobeat(title: str) -> Any:
    """
    Best matching HowLongToBeatEntry (times in hours: main_story, main_extra, completionist) or None.
    HowLongToBeat has no official API; howlongtobeatpy follows its unofficial one, so any failure there is
    logged and swallowed instead of breaking the whole reply.
    """
    if HowLongToBeat is None:
        logger.warning("howlongtobeat: howlongtobeatpy is not installed (pip install howlongtobeatpy)")
        return None
    try:
        results = await HowLongToBeat(HLTB_MIN_SIMILARITY).async_search(title, search_modifiers=SearchModifiers.HIDE_DLC, similarity_case_sensitive=False)
    except Exception as e:
        logger.warning("howlongtobeat lookup failed for %r: %r", title, e)
        return None
    if not results:
        return None
    return max(results, key=lambda entry: entry.similarity)


def _now() -> float:
    return time.time()


_petdog_lock: asyncio.Lock | None = None
_petdog_last_failure: float = 0.0


class _CuratorListParser(HTMLParser):
    """
    Collects {Steam app ID: blurb} from the entries of the curator list:
    <div class="recommendation" data-ds-appid="..."> ... <div class="recommendation_desc">"You can pet the dog in ..."</div>
    Only the first text of the blurb element counts, so a link or label behind the text cannot end up in it.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blurbs: dict[int, str] = {}
        self._app_id: int | None = None
        self._in_blurb = False

    def handle_starttag(self, tag, attrs):
        if tag != "div":
            return
        attributes = dict(attrs)
        classes = (attributes.get("class") or "").split()
        if "recommendation" in classes and (attributes.get("data-ds-appid") or "").isdigit():
            self._app_id, self._in_blurb = int(attributes["data-ds-appid"]), False
            self.blurbs.setdefault(self._app_id, "")  # listed even if the entry should come without text
        elif "recommendation_desc" in classes and self._app_id is not None:
            self._in_blurb = True

    def handle_data(self, data):
        if self._in_blurb and data.strip():
            text = " ".join(data.split())
            if len(text) >= 2 and text[0] == text[-1] == '"':  # Steam puts the blurb in quotation marks
                text = text[1:-1].strip()
            self.blurbs[self._app_id] = text
            self._in_blurb = False


def parse_curator_list(results_html: str) -> dict[int, str]:
    parser = _CuratorListParser()
    parser.feed(results_html)
    parser.close()  # flushes a text at the very end
    return parser.blurbs


def fetch_petdog_list() -> dict[int, str] | None:
    """
    Pages through the whole curator list and returns {Steam app ID: blurb}, or None if anything goes wrong: a request fails, Steam
    reports no success, nothing could be read (markup changed?) or the page cap is hit. A half-read list must not replace a good cache.
    Blocking; run it in a thread.
    """
    entries: dict[int, str] = {}
    start = 0
    pages = 0
    began = time.monotonic()
    logger.info("canyoupetthedog: reading the curator list from Steam, %d entries per page", PETDOG_PAGE_SIZE)
    for page_no in range(PETDOG_MAX_PAGES):
        if page_no:
            time.sleep(PETDOG_PAGE_DELAY)
        params = {
            "query": "",
            "start": start,
            "count": PETDOG_PAGE_SIZE,
            "dynamic_data": "",
            "tagids": "",
            "sort": "recent",
            "app_types": "",
            "curations": "",
            "reset": "false",
        }
        try:
            r = requests.get(CURATOR_LIST_API, params=params, timeout=REQUEST_TIMEOUT)
            if r.status_code != 200:
                logger.warning("canyoupetthedog: Steam answered HTTP %s for the curator list", r.status_code)
                return None
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            logger.warning("canyoupetthedog: curator list request failed: %r", e)
            return None
        if data.get("success") != 1:
            logger.warning("canyoupetthedog: Steam reports no success for the curator list: %r", data.get("success"))
            return None
        page = parse_curator_list(data.get("results_html") or "")
        if not page:
            break  # past the end of the list
        entries.update(page)
        pages += 1
        step = data.get("pagesize") if isinstance(data.get("pagesize"), int) and data["pagesize"] > 0 else len(page)
        start += step
        total = data.get("total_count")
        if isinstance(total, int):
            logger.info(
                "canyoupetthedog: page %d read, %d of %d entries (%d%%)", pages, min(start, total), total, min(start, total) * 100 // total if total else 100
            )
        else:
            logger.info("canyoupetthedog: page %d read, %d entries so far", pages, len(entries))
        if isinstance(total, int) and start >= total:
            break
    else:
        logger.warning("canyoupetthedog: still no end of the curator list after %d pages", PETDOG_MAX_PAGES)
        return None
    if not entries:
        logger.warning("canyoupetthedog: no entries found in the curator list, has Steam changed its markup?")
        return None
    logger.info("canyoupetthedog: curator list complete, %d games from %d pages in %.1f s", len(entries), pages, time.monotonic() - began)
    return entries


async def fetch_canyoupetthedog(steam_app_ids: list[int]) -> str | None:
    """
    The curator's blurb for the game (an empty string if the entry has no text), or None if the curator has not listed it (or there is no Steam app ID).
    The first call crawls the whole list (about 20 requests), the result is cached in the plugin data and crawled again once a day.
    Failures are logged and swallowed; a stale cache is still used.
    """
    global _petdog_lock, _petdog_last_failure
    if not steam_app_ids:
        logger.info("canyoupetthedog: no Steam app ID for this game, skipping the curator lookup")
        return None
    if _petdog_lock is None:
        _petdog_lock = asyncio.Lock()
    try:
        async with _petdog_lock:
            cache = await plugin.read_data("petdog_curator_cache") or {}
            # the plugin data is saved as JSON, which turns the integer keys into text: after a restart the cache holds "264710", not 264710
            entries: dict[int, str] = {int(k): v for k, v in (cache.get("entries") or {}).items() if str(k).isdigit()}
            now = _now()
            if not entries or now - cache.get("updated", 0) > PETDOG_REFRESH_SECONDS:
                if now - _petdog_last_failure <= PETDOG_RETRY_SECONDS:
                    logger.debug("canyoupetthedog: curator list not refreshed, the last try failed %d s ago", now - _petdog_last_failure)
                else:
                    reason = "no cached list yet" if not entries else f"cached list is {(now - cache.get('updated', 0)) / 3600:.0f} h old"
                    logger.info("canyoupetthedog: %s, starting a crawl", reason)
                    fresh = await asyncio.to_thread(fetch_petdog_list)
                    if fresh is None:
                        _petdog_last_failure = now
                        logger.info(
                            "canyoupetthedog: crawl failed, %s, next try in %d min",
                            f"keeping the cached list of {len(entries)} games" if entries else "no list available",
                            PETDOG_RETRY_SECONDS // 60,
                        )
                    else:
                        entries = fresh
                        await plugin.store_data("petdog_curator_cache", {"entries": entries, "updated": now})
                        logger.info("canyoupetthedog: list cached, next refresh in %d h", PETDOG_REFRESH_SECONDS // 3600)
            else:
                age = now - cache.get("updated", 0)
                logger.info(
                    "canyoupetthedog: using the cached curator list, %d games, %.0f h old, next refresh in %.0f h",
                    len(entries),
                    age / 3600,
                    (PETDOG_REFRESH_SECONDS - age) / 3600,
                )
        for app_id in steam_app_ids:
            if app_id in entries:
                logger.info("canyoupetthedog: Steam app %s is listed", app_id)
                return entries[app_id]
        ids = ", ".join(str(app_id) for app_id in steam_app_ids)
        if entries:
            logger.info("canyoupetthedog: Steam app %s is not listed", ids)
        else:
            logger.info("canyoupetthedog: no curator list available, Steam app %s not checked", ids)
        return None
    except Exception as e:
        logger.warning("canyoupetthedog lookup failed for %r: %r", steam_app_ids, e)
        _petdog_last_failure = _now()
        return None


def fetch_steam_price(steam_app_id: int) -> tuple[float, str] | None:
    """
    Current Steam store price for PRICE_COUNTRY as (amount, currency), or None if there is none
    (free, unreleased, not sold in that region, or the request failed).
    """
    try:
        r = requests.get(STEAM_APPDETAILS_API, params={"appids": steam_app_id, "cc": PRICE_COUNTRY, "filters": "price_overview"}, timeout=REQUEST_TIMEOUT)
        if r.status_code != 200:
            logger.warning("steam appdetails HTTP %s for %s", r.status_code, steam_app_id)
            return None
        entry = r.json().get(str(steam_app_id)) or {}
    except (requests.RequestException, ValueError) as e:
        logger.warning("steam appdetails failed for %s: %r", steam_app_id, e)
        return None

    # with filters=price_overview, "data" is an empty list instead of an object when there is no price
    data = entry.get("data")
    overview = data.get("price_overview") if isinstance(data, dict) else None
    if not entry.get("success") or not overview or overview.get("final") is None:
        return None
    return overview["final"] / 100, overview.get("currency") or "EUR"


def fetch_steam_rating(steam_app_id: int) -> int | None:
    """
    Percentage of positive Steam user reviews (all languages, all purchase types), or None if unknown.
    """
    # enums: review_type 0 = All; purchase_type 1 = All. One review per page, we only want the summary.
    input_json = {"appid": int(steam_app_id), "num_per_page": 1, "review_type": 0, "purchase_type": 1, "languages": ["all"]}
    try:
        r = requests.get(STEAM_REVIEWS_API, params={"input_json": json.dumps(input_json)}, timeout=REQUEST_TIMEOUT)
        if r.status_code != 200:
            logger.warning("steam reviews HTTP %s for %s", r.status_code, steam_app_id)
            return None
        payload = r.json()
    except (requests.RequestException, ValueError) as e:
        logger.warning("steam reviews failed for %s: %r", steam_app_id, e)
        return None

    # Steam web API services usually wrap their result in "response"; accept both shapes
    summary = (payload.get("response", payload) or {}).get("query_summary") or {}
    total = summary.get("total_reviews") or 0
    if total <= 0:
        return None
    return round(100 * (summary.get("total_positive") or 0) / total)


def format_release_date(raw: str | None) -> str:
    """
    PCGamingWiki release date as DD.MM.YYYY. The field may hold several comma-separated entries, the first ISO date wins.
    Anything that is not an ISO date is passed through unchanged; empty becomes "n/a".
    """
    if not raw:
        return "n/a"
    match = re.search(r"(\d{4})-(\d{2})-(\d{2})", raw)
    if match:
        year, month, day = match.groups()
        return f"{day}.{month}.{year}"
    return raw.strip() or "n/a"


def format_price(amount: float | None, currency: str = "EUR") -> str:
    """
    German-style price, e.g. "59,99 €"; "n/a" if unknown.
    """
    if amount is None:
        return "n/a"
    formatted = f"{amount:.2f}".replace(".", ",")
    return f"{formatted} €" if currency == "EUR" else f"{formatted} {currency}"


def format_hours(hours: float | None) -> str:
    """
    Playtime like "71 h" or "7,5 h" (one decimal below 10 hours); "n/a" if unknown or zero.
    """
    if not hours:
        return "n/a"
    if round(hours, 1) < 10:
        return f"{hours:.1f}".replace(".", ",") + " h"
    return f"{round(hours)} h"


def shorten_text(text: str, limit: int) -> str:
    """Whitespace collapsed; text longer than limit is cut at a word boundary and ends with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—–-") + "…"


# Colors of the card. Matrix HTML has no CSS: all a client keeps is data-mx-color (#rrggbb) on <span> (Element and Sable both translate it,
# <font> is not even allowed in Sable); a client that ignores it shows plain text. They have to work on light and dark themes, hence mid-tones.
COLOR_TITLE = "#e8512f"
COLOR_MUTED = "#77808f"
COLOR_DEAL = "#d97706"
COLOR_LOW = "#1fa35c"
COLOR_RATING = "#2b95cc"
COLOR_TRACK = "#80868f"
COLOR_HLTB = "#6f8fb0"  # one muted steel blue for the three playtime bars
# ProtonDB tiers as colored text; mid-tones with a contrast of at least 3:1 against both white and near-black
COLOR_PROTON_TIER = {"platinum": "#4a90c8", "gold": "#b58900", "silver": "#868d99", "bronze": "#b87333", "borked": "#d93025"}
COLOR_PROTON_OTHER = "#868d99"
BAR_FULL, BAR_EMPTY = "▰", "▱"  # different glyphs, so a bar also reads right without colors
BAR_WIDTH = 10
NBSP = "\u00a0"  # keeps "22 h" or "87 %" in one piece when a line wraps on a narrow screen


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def span(content: str, color: str | None = None) -> str:
    return f'<span data-mx-color="{color}">{content}</span>' if color else content


def muted(text: str) -> str:
    return span(esc(text), COLOR_MUTED)


def text(value: str, color: str | None = None) -> str:
    """A value of the card: spaces are non-breaking, a missing value ("n/a", empty) is shown muted."""
    if not value or value == "n/a":
        return muted("n/a")
    return span(esc(value).replace(" ", NBSP), color)


def render_bar(filled: int, color: str) -> str:
    """A bar of BAR_WIDTH blocks: `filled` of them in color, the rest as gray track."""
    return (span(BAR_FULL * filled, color) if filled else "") + (span(BAR_EMPTY * (BAR_WIDTH - filled), COLOR_TRACK) if filled < BAR_WIDTH else "")


def line(icon: str, label: str, content: str) -> str:
    """One line of the card: the caption "<icon> <label>:" in bold, a space, then the value."""
    return f"<b>{icon}{NBSP}{esc(label).replace(' ', NBSP)}:</b> {content}"


def block(*lines: str) -> str:
    """Lines under each other (<br> plus a newline, which keeps them apart in the plain-text body)."""
    return "<p>" + "<br>\n".join(lines) + "</p>"


def deal_cell(game: Game) -> str:
    """Cheapest current deal: the price highlighted, shop and discount muted behind it."""
    if game.itad_deal_price is None:
        return text("n/a")
    detail = f"· {game.itad_deal_store}" + (f" (-{game.itad_deal_cut}{NBSP}%)" if game.itad_deal_cut else "")
    return f"{text(format_price(game.itad_deal_price, game.itad_currency), COLOR_DEAL)} {muted(detail)}"


def heading_block(title: str, page_url: str | None) -> str:
    """The game's title, linked to its PCGamingWiki page."""
    heading = span(esc(title), COLOR_TITLE)
    if page_url:
        heading = f'<a href="{html.escape(page_url, quote=True)}">{heading}</a>'
    return block(f"<b>🎮 {heading}</b>")


def linux_cell(game: Game) -> str:
    """Linux: native release date if PCGamingWiki lists one, otherwise "via Proton" unless ProtonDB rates it borked or not at all"""
    tier = game.proton_rating.rating
    if game.release_linux not in ("", "n/a"):
        return text(game.release_linux)
    if tier in proton_weight and tier != "borked":
        return text("via Proton")
    return text("n/a")


def proton_cell(game: Game) -> str:
    """ProtonDB tier as coloured text with its emoji."""
    tier = game.proton_rating.rating
    if tier in COLOR_PROTON_TIER:
        return text(f"{proton_emoji[tier]}{tier.capitalize()}", COLOR_PROTON_TIER[tier])
    if tier:
        return text(tier.capitalize(), COLOR_PROTON_OTHER)
    return text("n/a")


def price_block(game: Game) -> str:
    """Steam and GOG price, best current deal and all-time low."""
    return block(
        line("🎮", "Steam", text(format_price(game.steam_price, game.currency))),
        line("🛍️", "GOG", text(format_price(game.gog_price, game.itad_currency))),
        line("🏷️", "Best deal", deal_cell(game)),
        line("📉", "All-time low", text(format_price(game.itad_historical_low, game.itad_currency), COLOR_LOW)),
    )


def build_game_message(game: Game, title: str, page_url: str | None) -> str:
    """
    Build the HTML for the game card: blocks of "<icon> <label>: <value>" lines with a bold caption, no table (Element X cannot show tables).
    The bot's Markdown converter (commonmark) would not leave it alone either, so it is passed through as HTML.
    Only <p>, <br>, <b>, <a> and colored <span>s are used. Newlines in the source keep the plain-text fallback
    (body = tags stripped) in the same shape: lines under each other, a blank line between the blocks.
    """
    if game.steam_rating is not None:
        # rounded down: a full bar only for 100 %
        steam_rating = f"{text(f'{game.steam_rating} %')}{NBSP}{render_bar(game.steam_rating * BAR_WIDTH // 100, COLOR_RATING)}"
    else:
        steam_rating = text("n/a")

    playtimes = [("📖", "Story", game.hltb_main), ("🧭", "Extras", game.hltb_extra), ("💯", "100 %", game.hltb_completionist)]
    longest = max((hours for _, _, hours in playtimes if hours), default=0)  # the longest playtime fills the bar, the others are scaled to it
    hltb_lines = []
    for icon, label, hours in playtimes:
        content = f"{render_bar(max(1, round(hours / longest * BAR_WIDTH)), COLOR_HLTB)}{NBSP}{text(format_hours(hours))}" if hours else text("n/a")
        hltb_lines.append(line(icon, label, content))

    # the curator's blurb is a sentence, so it gets a plain line of its own
    if game.petdog_text is not None:
        petdog = esc(shorten_text(game.petdog_text, PETDOG_MAX_TEXT)) or "listed, without a comment"
    else:
        petdog = "not listed"

    blocks = [
        heading_block(title, page_url),
        block(line("🪟", "Windows", text(game.release_windows)), line("🐧", "Linux", linux_cell(game))),
        price_block(game),
        block(line("🐧", "ProtonDB", proton_cell(game)), line("⭐", "Steam reviews", steam_rating)),
        block(f"<b>⏱️{NBSP}HowLongToBeat</b>", *hltb_lines),
        block(line("🐕", "Pet the dog", petdog)),
    ]
    return "\n\n".join(blocks)


def build_proton_message(game: Game, title: str, page_url: str | None) -> str:
    """The title, the Linux release and the ProtonDB rating, as in the game card."""
    return "\n\n".join([heading_block(title, page_url), block(line("🐧", "Linux", linux_cell(game)), line("🐧", "ProtonDB", proton_cell(game)))])


def build_deal_message(game: Game, title: str, page_url: str | None) -> str:
    """The title and the prices, as in the game card."""
    return "\n\n".join([heading_block(title, page_url), price_block(game)])


async def find_game(command: Command, name: str) -> tuple[str, str | None, dict[str, Any]] | None:
    """
    Look up the command's game title on PCGamingWiki and fetch its infobox. Answers the command if the title is missing,
    isn't a page name or can't be looked up.
    :param command: the command, its arguments are the title
    :param name: the command's name, for the usage message
    :return: the title, the url of its page and its infobox, or None if the command has been answered
    """
    if len(command.args) == 0:
        await plugin.respond_notice(command, f"Usage: {name} <game title>")
        return None
    searchstring = " ".join(command.args)
    # search for game title on pcgamingwiki.com
    r = await asyncio.to_thread(
        requests.get,
        PCGW_API,
        params={
            "action": "opensearch",
            "search": searchstring,
            "redirects": "resolve",
            "format": "json",
        },
        timeout=REQUEST_TIMEOUT,
    )
    if r.status_code != 200:
        await plugin.respond_notice(command, f"Error searching pcgamingwiki for {searchstring}")
        return None
    data = r.json()
    results = {page: {"description": desc, "url": url} for page, desc, url in zip(data[1], data[2], data[3])}
    if searchstring not in results:
        if results:
            suggestions = "  \n * ".join(results.keys())
            await plugin.respond_notice(command, f"No exact matches. Try one the following:  \n * {suggestions}")
        else:
            await plugin.respond_notice(command, f"No matches found.")
        return None
    # retrieve details from pcgamingwiki
    infobox = await asyncio.to_thread(fetch_pcgw_infobox, searchstring)
    if infobox is None:
        await plugin.respond_notice(command, f"Error fetching details from pcgamingwiki for {searchstring}")
        return None
    return searchstring, results[searchstring].get("url"), infobox


def steam_app_ids(infobox: dict[str, Any]) -> list[str]:
    """The game's Steam app IDs: "Steam AppID" is a comma-separated list and may be missing/empty"""
    return [s.strip() for s in (infobox.get("Steam AppID") or "").split(",") if s.strip().isdigit()]


async def fetch_proton(game: Game, steam_ids: list[str]):
    """
    Fetch the ProtonDB ratings of the game's Steam app IDs and use the one with most reports, which is also used for
    prices and reviews, or the first listed id if ProtonDB knows none of them
    """
    proton_games: dict[str, dict[str, Any]] = {}
    for steam_id in steam_ids:
        r = await asyncio.to_thread(requests.get, f"https://www.protondb.com/api/v1/reports/summaries/{steam_id}.json", timeout=REQUEST_TIMEOUT)
        if r.status_code == 200:
            proton_games[steam_id] = r.json()

    if proton_games:
        best_entry = max(proton_games, key=lambda sid: proton_games[sid].get("total", 0))
        game.steamid = int(best_entry)
        summary = proton_games[best_entry]
        game.proton_rating = ProtonRating(summary.get("tier", ""))
        game.proton_trend = ProtonRating(summary.get("trendingTier", ""))
    elif steam_ids:
        game.steamid = int(steam_ids[0])


async def fetch_prices(game: Game):
    """Prices: Steam from its own store API (ITAD's Steam price as fallback), GOG, best deal and all-time low from ITAD"""
    itad_data = None
    if plugin.read_config("enable_itad") and game.steamid:
        itad_data = await fetch_is_there_any_deal(game.steamid)

    itad_prices = itad_prices_by_shop(itad_data)
    steam_price = await asyncio.to_thread(fetch_steam_price, game.steamid) if game.steamid else None
    if steam_price is None:
        steam_price = itad_prices.get(ITAD_SHOP_STEAM)
    if steam_price is not None:
        game.steam_price, game.currency = steam_price
    if ITAD_SHOP_GOG in itad_prices:
        game.gog_price = itad_prices[ITAD_SHOP_GOG][0]
    best_deal = itad_best_deal(itad_data)
    if best_deal is not None:
        game.itad_deal_price, game.itad_currency, game.itad_deal_store, game.itad_deal_cut = best_deal
        game.itad_deal_active = game.itad_deal_cut > 0
    history_low = itad_history_low(itad_data)
    if history_low is not None:
        game.itad_historical_low, game.itad_currency = history_low


async def respond_card(command: Command, message: str):
    # HTML, not Markdown: commonmark can't render tables (see build_game_message)
    await plugin.respond_message(command, message, markdown_convert=False, link_previews=False)


async def gamedetails_command(command: Command):
    """
    Display details from various sources for a given game title
    :param command:
    :return:
    """
    found = await find_game(command, "gd")
    if found is None:
        return
    title, page_url, infobox = found
    game: Game = Game()
    game.release_windows = format_release_date(infobox.get("Released Windows"))
    game.release_linux = format_release_date(infobox.get("Released Linux"))
    game.release_macos = format_release_date(infobox.get("Released Mac OS"))
    steam_ids = steam_app_ids(infobox)

    hltb = await fetch_howlongtobeat(title)
    if hltb is not None:
        game.hltb_main, game.hltb_extra, game.hltb_completionist = hltb.main_story, hltb.main_extra, hltb.completionist

    game.petdog_text = await fetch_canyoupetthedog([int(s) for s in steam_ids])
    await fetch_proton(game, steam_ids)
    await fetch_prices(game)
    if game.steamid:
        game.steam_rating = await asyncio.to_thread(fetch_steam_rating, game.steamid)

    await respond_card(command, build_game_message(game, title, page_url))


async def proton_command(command: Command):
    """
    Display the Linux release and ProtonDB rating of a given game title
    :param command:
    :return:
    """
    found = await find_game(command, "proton")
    if found is None:
        return
    title, page_url, infobox = found
    game: Game = Game()
    game.release_linux = format_release_date(infobox.get("Released Linux"))
    await fetch_proton(game, steam_app_ids(infobox))
    await respond_card(command, build_proton_message(game, title, page_url))


async def deal_command(command: Command):
    """
    Display the prices, best current deal and all-time low of a given game title
    :param command:
    :return:
    """
    found = await find_game(command, "deal")
    if found is None:
        return
    title, page_url, infobox = found
    game: Game = Game()
    # the Steam app ID with the most ProtonDB reports, as for gd
    await fetch_proton(game, steam_app_ids(infobox))
    await fetch_prices(game)
    await respond_card(command, build_deal_message(game, title, page_url))


setup()
