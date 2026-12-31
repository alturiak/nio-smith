from typing import Any
import asyncio
import html
import json
import os
import re
import sys
import time
import requests
from html.parser import HTMLParser
from pathlib import Path

from dataclasses import dataclass, field
import logging

from smith_api import CommandContext, Context, Plugin, UserError, escape

# the plugin's logger, as ctx.log, for the functions without a context
logger = logging.getLogger("plugins.gamedetails")


@dataclass
class Config:
    """gamedetails.yaml"""

    # PCGamingWiki only allows Cargo queries for signed-in users (error "permissiondenied" otherwise);
    # use a bot password from Special:BotPasswords here ("<account>@<botname>"), see pcgw_login()
    pcgw_username: str
    pcgw_password: str
    # the rooms the commands are offered in, all if empty
    room_list: list[str] = field(default_factory=list)
    # show prices, deals and all-time lows from IsThereAnyDeal, needs itad_api_key
    enable_itad: bool = False
    itad_api_key: str = ""


plugin = Plugin("gamedetails", category="General", description="Displays details from various sources for a given game title", config=Config)

PCGW_API = "https://www.pcgamingwiki.com/w/api.php"
REQUEST_TIMEOUT = 10  # seconds; a hanging upstream must not block the bot forever
MAX_ANSWER_BYTES = 1024 * 1024  # larger answers aren't read, the services' have up to about 200 kB
STEAM_APPDETAILS_API = "https://store.steampowered.com/api/appdetails"
# replaces store.steampowered.com/appreviews/<appid>?json=1, which Valve retired on 2026-10-22; no API key needed
STEAM_REVIEWS_API = "https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/"
PRICE_COUNTRY = "DE"  # country code for Steam and ITAD prices
ITAD_SHOP_STEAM = 61
ITAD_SHOP_GOG = 35
HLTB_MIN_SIMILARITY = 0.75  # name similarity (0-1); below this a HowLongToBeat hit is more likely another game than a spelling variant
HLTB_LOOKUP = Path(__file__).with_name("playtimes.py")  # asks HowLongToBeat, in a process of its own
HLTB_TIMEOUT = 60  # seconds for the whole lookup
HLTB_SEARCH_SECONDS = 3600  # how long the address of HowLongToBeat's search is kept, to be found it takes several requests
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
PETDOG_MAX_ENTRIES = PETDOG_PAGE_SIZE * PETDOG_MAX_PAGES  # a longer list isn't stored
PETDOG_MAX_STORED = 1000  # characters of a blurb stored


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


class UnexpectedAnswer(requests.RequestException):
    """A service answers with an error, or with something else than expected"""


def check_status(response: requests.Response, **_: Any) -> None:
    """
    Called with the headers of an answer. Has to be a hook, as requests otherwise reads the whole text of a redirect, however
    large, even if it isn't followed
    """

    if response.status_code != 200:
        response.close()
        raise UnexpectedAnswer(f"status {response.status_code}{', redirects are not followed' if response.is_redirect else ''}")


def fetch_json(url: str, request: Any = None, kind: type = dict, **kwargs: Any) -> Any:
    """
    Ask a service, in a thread, as large answers take a while to read. Redirects aren't followed: they could lead into the bot's
    network, and take the password for PCGamingWiki to another host
    :param request: the function sending the request, requests.get if None
    :param kind: the type of the JSON expected
    :raises requests.RequestException: if it can't be reached, UnexpectedAnswer if it answers with an error or a redirect, with too
                                       much, or not with such JSON
    """

    body: bytearray = bytearray()
    options: dict[str, Any] = {"timeout": REQUEST_TIMEOUT, "allow_redirects": False, "stream": True, "hooks": {"response": check_status}}
    with (request or requests.get)(url, **options, **kwargs) as response:
        # unpacked bit by bit, so that little data can't become a lot of it
        for part in response.iter_content(16 * 1024):
            body += part
            if len(body) > MAX_ANSWER_BYTES:
                raise UnexpectedAnswer(f"more than {MAX_ANSWER_BYTES} bytes")
    try:
        data: Any = json.loads(body)
    except (ValueError, RecursionError) as err:
        raise UnexpectedAnswer("no JSON, or nested too deeply") from err
    if not isinstance(data, kind):
        raise UnexpectedAnswer("other JSON than expected")
    return data


_pcgw_session: requests.Session | None = None


def pcgw_login(username: str, password: str) -> requests.Session | None:
    """
    Log in to PCGamingWiki with a bot password (MediaWiki action=login) and return the authenticated session,
    or None on failure. Cargo queries are limited to signed-in users there.
    PCGamingWiki's normal login is a PluggableAuth redirect ("Login with PCGamingWiki Account"), which action=clientlogin
    cannot do without a browser, so pcgw_username/pcgw_password must be a bot password created at
    https://www.pcgamingwiki.com/wiki/Special:BotPasswords: username "<account>@<botname>", password as generated there.
    """
    if not username or not password:
        logger.error("pcgamingwiki: pcgw_username/pcgw_password are not configured; Cargo queries need a login")
        return None

    session = requests.Session()
    session.headers["User-Agent"] = "nio-smith gamedetails plugin (Matrix bot)"
    try:
        answer = fetch_json(PCGW_API, session.get, params={"action": "query", "meta": "tokens", "type": "login", "format": "json"})
        token = answer["query"]["tokens"]["logintoken"]
        answer = fetch_json(
            PCGW_API,
            session.post,
            data={
                "action": "login",
                "lgname": username,
                "lgpassword": password,
                "lgtoken": token,
                "format": "json",
            },
        )
        result = answer.get("login", {})
    except (requests.RequestException, KeyError, ValueError) as e:
        logger.error("pcgamingwiki login failed: %r", e)
        return None

    if result.get("result") != "Success":
        # "Failed" carries a reason; make sure the credentials are a bot password ("<account>@<botname>"), not the account password
        logger.error("pcgamingwiki login did not succeed: %s", result)
        return None
    return session


def get_pcgw_session(config: Config, force_new: bool = False) -> requests.Session | None:
    global _pcgw_session
    if force_new or _pcgw_session is None:
        _pcgw_session = pcgw_login(config.pcgw_username, config.pcgw_password)
    return _pcgw_session


def fetch_pcgw_infobox(config: Config, page_name: str) -> dict[str, Any] | None:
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
        session = get_pcgw_session(config, force_new=(attempt == 2))
        if session is None:
            return None

        try:
            data = fetch_json(PCGW_API, session.get, params=params)
        except UnexpectedAnswer as e:
            logger.error("pcgamingwiki cargoquery failed for %r: %s", page_name, e)
            return None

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


async def request_is_there_any_deal(api_key: str, steam_app_id: int):
    lookup_url = "https://api.isthereanydeal.com/games/lookup/v1"
    steam_app_id = int(steam_app_id)
    lookup_data = await asyncio.to_thread(fetch_json, lookup_url, params={"key": api_key, "appid": steam_app_id})

    # "game" is null when ITAD has no match for the app id
    game_id = (lookup_data.get("game") or {}).get("id")
    if not game_id:
        # no match for steam-id
        return None

    prices_url = "https://api.isthereanydeal.com/games/prices/v3"
    # country decides the currency; all shops are loaded so the cheapest deal can be found
    prices_params = {"key": api_key, "country": PRICE_COUNTRY}
    return await asyncio.to_thread(fetch_json, prices_url, requests.post, list, params=prices_params, json=[game_id])


async def fetch_is_there_any_deal(api_key: str, steam_app_id: int):
    """The prices of a game on IsThereAnyDeal, None if it has none or can't be reached"""

    try:
        return await request_is_there_any_deal(api_key, steam_app_id)
    except UnexpectedAnswer as err:
        logger.warning(f"Could not get prices from IsThereAnyDeal: {err}")
        return None
    except requests.RequestException as err:
        # the message of the error contains the address with the key
        logger.warning(f"Could not get prices from IsThereAnyDeal: {type(err).__name__}")
        return None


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


# the address of HowLongToBeat's search and when it was found, None if it has to be looked for
_hltb_search: tuple[str, float] | None = None
# lookups at the same time, each may take the memory playtimes.py allows
_hltb_lookups = asyncio.Semaphore(2)


async def fetch_howlongtobeat(title: str) -> tuple[float | None, float | None, float | None] | None:
    """
    Hours HowLongToBeat gives for the story, with extras and for everything, of the best matching game, or None.
    HowLongToBeat has no official API; howlongtobeatpy follows its unofficial one, so any failure there is
    logged and swallowed instead of breaking the whole reply.
    """
    global _hltb_search
    search_url = _hltb_search[0] if _hltb_search and _now() - _hltb_search[1] < HLTB_SEARCH_SECONDS else None
    request = json.dumps({"title": title, "min_similarity": HLTB_MIN_SIMILARITY, "search_url": search_url}).encode()
    try:
        async with _hltb_lookups:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-B",
                "-P",
                str(HLTB_LOOKUP),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                # the modules the bot uses, wherever they're installed
                env={**os.environ, "PYTHONPATH": os.pathsep.join(path for path in sys.path if path)},
            )
            try:
                async with asyncio.timeout(HLTB_TIMEOUT):
                    output, _ = await process.communicate(request)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        # without output, the system has ended it
        result = json.loads(output) if output else {"error": "it takes too long"}
    except Exception as e:
        result = {"error": repr(e)}
    if result.get("error") == "ModuleNotFoundError":
        logger.warning("howlongtobeat: howlongtobeatpy is not installed (pip install howlongtobeatpy)")
        return None
    if result.get("error"):
        _hltb_search = None
        logger.warning("howlongtobeat lookup failed for %r: %s", title, result["error"])
        return None
    if result["search_url"] != search_url:
        _hltb_search = (result["search_url"], _now()) if result["search_url"] else None
    return tuple(result["hours"]) if result["hours"] else None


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
            self.blurbs[self._app_id] = text[:PETDOG_MAX_STORED]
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
            data = fetch_json(CURATOR_LIST_API, params=params)
        except requests.RequestException as e:
            logger.warning("canyoupetthedog: curator list request failed: %r", e)
            return None
        if data.get("success") != 1:
            logger.warning("canyoupetthedog: Steam reports no success for the curator list: %r", data.get("success"))
            return None
        page = parse_curator_list(data.get("results_html") or "")
        if not page:
            break  # past the end of the list
        entries.update(page)
        if len(entries) > PETDOG_MAX_ENTRIES:
            logger.warning("canyoupetthedog: the curator list has more than %d entries", PETDOG_MAX_ENTRIES)
            return None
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


async def fetch_canyoupetthedog(ctx: Context, steam_app_ids: list[int]) -> str | None:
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
            cache = await ctx.data.get("petdog_curator_cache") or {}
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
                        await ctx.data.set("petdog_curator_cache", {"entries": entries, "updated": now})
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
        answer = fetch_json(STEAM_APPDETAILS_API, params={"appids": steam_app_id, "cc": PRICE_COUNTRY, "filters": "price_overview"})
        entry = answer.get(str(steam_app_id)) or {}
    except requests.RequestException as e:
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
        payload = fetch_json(STEAM_REVIEWS_API, params={"input_json": json.dumps(input_json)})
    except requests.RequestException as e:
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
    The bot's Markdown converter (markdown-it-py) would not leave it alone either, so it is passed through as HTML.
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


async def find_game(ctx: CommandContext, name: str, words: tuple[str, ...]) -> tuple[str, str | None, dict[str, Any]]:
    """
    Look up the command's game title on PCGamingWiki and fetch its infobox
    :param name: the command's name, for the usage message
    :param words: the command's arguments, the title
    :return: the title, the url of its page and its infobox
    :raises UserError: if the title is missing, isn't a page name or can't be looked up
    """
    if len(words) == 0:
        raise UserError(f"Usage: {name} <game title>")
    searchstring = " ".join(words)
    # search for game title on pcgamingwiki.com
    params = {"action": "opensearch", "search": searchstring, "redirects": "resolve", "format": "json"}
    try:
        data = await asyncio.to_thread(fetch_json, PCGW_API, kind=list, params=params)
    except UnexpectedAnswer as err:
        logger.warning("pcgamingwiki search failed for %r: %s", searchstring, err)
        raise UserError(f"Error searching pcgamingwiki for {escape(searchstring)}")
    results = {page: {"description": desc, "url": url} for page, desc, url in zip(data[1], data[2], data[3])}
    if searchstring not in results:
        if results:
            suggestions = "  \n * ".join(escape(title) for title in results)
            raise UserError(f"No exact matches. Try one the following:  \n * {suggestions}")
        raise UserError("No matches found.")
    # retrieve details from pcgamingwiki
    infobox = await asyncio.to_thread(fetch_pcgw_infobox, ctx.config, searchstring)
    if infobox is None:
        raise UserError(f"Error fetching details from pcgamingwiki for {escape(searchstring)}")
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
        try:
            proton_games[steam_id] = await asyncio.to_thread(fetch_json, f"https://www.protondb.com/api/v1/reports/summaries/{steam_id}.json")
        except UnexpectedAnswer as err:
            # status 404 for games it doesn't know
            logger.info("protondb: no rating for %s: %s", steam_id, err)

    if proton_games:
        best_entry = max(proton_games, key=lambda sid: proton_games[sid].get("total", 0))
        game.steamid = int(best_entry)
        summary = proton_games[best_entry]
        game.proton_rating = ProtonRating(summary.get("tier", ""))
        game.proton_trend = ProtonRating(summary.get("trendingTier", ""))
    elif steam_ids:
        game.steamid = int(steam_ids[0])


async def fetch_prices(config: Config, game: Game):
    """Prices: Steam from its own store API (ITAD's Steam price as fallback), GOG, best deal and all-time low from ITAD"""
    itad_data = None
    if config.enable_itad and game.steamid:
        itad_data = await fetch_is_there_any_deal(config.itad_api_key, game.steamid)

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


async def respond_card(ctx: CommandContext, message: str):
    # HTML, not Markdown: the bot's converter doesn't render tables (see build_game_message)
    await ctx.reply(message, notice=False, markdown=False, link_previews=False)


@plugin.command(rooms=lambda config: config.room_list)
async def gd(ctx: CommandContext, *title: str):
    """`gd <game title>` - Displays details from various sources for a given game title"""

    title, page_url, infobox = await find_game(ctx, "gd", title)
    game: Game = Game()
    game.release_windows = format_release_date(infobox.get("Released Windows"))
    game.release_linux = format_release_date(infobox.get("Released Linux"))
    game.release_macos = format_release_date(infobox.get("Released Mac OS"))
    steam_ids = steam_app_ids(infobox)

    hltb = await fetch_howlongtobeat(title)
    if hltb is not None:
        game.hltb_main, game.hltb_extra, game.hltb_completionist = hltb

    game.petdog_text = await fetch_canyoupetthedog(ctx, [int(s) for s in steam_ids])
    await fetch_proton(game, steam_ids)
    await fetch_prices(ctx.config, game)
    if game.steamid:
        game.steam_rating = await asyncio.to_thread(fetch_steam_rating, game.steamid)

    await respond_card(ctx, build_game_message(game, title, page_url))


@plugin.command(rooms=lambda config: config.room_list)
async def proton(ctx: CommandContext, *title: str):
    """`proton <game title>` - Displays the Linux release and ProtonDB rating of a given game title"""

    title, page_url, infobox = await find_game(ctx, "proton", title)
    game: Game = Game()
    game.release_linux = format_release_date(infobox.get("Released Linux"))
    await fetch_proton(game, steam_app_ids(infobox))
    await respond_card(ctx, build_proton_message(game, title, page_url))


@plugin.command(rooms=lambda config: config.room_list)
async def deal(ctx: CommandContext, *title: str):
    """`deal <game title>` - Displays the prices, best current deal and all-time low of a given game title"""

    title, page_url, infobox = await find_game(ctx, "deal", title)
    game: Game = Game()
    # the Steam app ID with the most ProtonDB reports, as for gd
    await fetch_proton(game, steam_app_ids(infobox))
    await fetch_prices(ctx.config, game)
    await respond_card(ctx, build_deal_message(game, title, page_url))
