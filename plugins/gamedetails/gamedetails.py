from typing import List, Dict, Any, Tuple, Union
import html
import json
import re
import requests
from nio import AsyncClient, RoomMessageText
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


def setup():
    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("enable_itad", default_value=False, is_required=True)
    plugin.add_config("itad_api_key", default_value=None, is_required=False)
    # PCGamingWiki only allows Cargo queries for signed-in users (error "permissiondenied" otherwise);
    # use a bot password from Special:BotPasswords here ("<account>@<botname>"), see pcgw_login()
    plugin.add_config("pcgw_username", default_value=None, is_required=True)
    plugin.add_config("pcgw_password", default_value=None, is_required=True)
    plugin.add_command("gd", gamedetails_command, "`gd <game title> - Displays details from various sources for a given game title")

proton_weight: Dict[str, int] = {
    "platinum": 5,
    "gold": 4,
    "silver": 3,
    "bronze": 2,
    "borked": 1
}

proton_emoji: Dict[str, str] = {
    "platinum": "💎",
    "gold": "🥇",
    "silver": "🥈",
    "bronze": "🥉",
    "borked": "💩"
}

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
        self.proton_native: Union[bool, None] = None
        self.currency: str = "EUR"
        self.steam_price: Union[float, None] = None
        self.steam_rating: Union[int, None] = None  # percent of positive Steam reviews
        self.gog_price: Union[float, None] = None
        self.itad_historical_low: float=0.0
        self.itad_deal_active: Union[bool, None] = None
        self.itad_deal_store: str = ""
        self.itad_deal_price: float = 0.0


_pcgw_session: Union[requests.Session, None] = None


def pcgw_login() -> Union[requests.Session, None]:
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
        r = session.get(PCGW_API, params={"action": "query", "meta": "tokens", "type": "login", "format": "json"},
                        timeout=REQUEST_TIMEOUT)
        token = r.json()["query"]["tokens"]["logintoken"]
        r = session.post(PCGW_API, data={
            "action": "login",
            "lgname": username,
            "lgpassword": password,
            "lgtoken": token,
            "format": "json",
        }, timeout=REQUEST_TIMEOUT)
        result = r.json().get("login", {})
    except (requests.RequestException, KeyError, ValueError) as e:
        logger.error("pcgamingwiki login failed: %r", e)
        return None

    if result.get("result") != "Success":
        # "Failed" carries a reason; make sure the credentials are a bot password ("<account>@<botname>"), not the account password
        logger.error("pcgamingwiki login did not succeed: %s", result)
        return None
    return session


def get_pcgw_session(force_new: bool = False) -> Union[requests.Session, None]:
    global _pcgw_session
    if force_new or _pcgw_session is None:
        _pcgw_session = pcgw_login()
    return _pcgw_session


def fetch_pcgw_infobox(page_name: str) -> Union[Dict[str, Any], None]:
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

    data: Dict[str, Any] = {}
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
    lookup_response = requests.get(lookup_url, params={"key": api_key, "appid": steam_app_id}, timeout=REQUEST_TIMEOUT)
    if lookup_response.status_code == 200:
         lookup_data = lookup_response.json()
    else:
        return None

    # "game" is null when ITAD has no match for the app id
    game_id = (lookup_data.get('game') or {}).get('id')
    if not game_id:
        # no match for steam-id
        return None

    prices_url = "https://api.isthereanydeal.com/games/prices/v3"
    # country decides the currency; shops limits the response to Steam and GOG
    prices_params = {"key": api_key, "country": PRICE_COUNTRY, "shops": f"{ITAD_SHOP_STEAM},{ITAD_SHOP_GOG}"}
    prices_response = requests.post(prices_url, params=prices_params, json=[game_id], timeout=REQUEST_TIMEOUT)
    if prices_response.status_code != 200:
        return None

    return prices_response.json()


def itad_prices_by_shop(itad_data: Union[List[Dict[str, Any]], None]) -> Dict[int, Tuple[float, str]]:
    """
    Reduce an ITAD games/prices/v3 response to {shop id: (lowest current price, currency)}.
    """
    prices: Dict[int, Tuple[float, str]] = {}
    for entry in itad_data or []:
        for deal in entry.get("deals") or []:
            shop_id = (deal.get("shop") or {}).get("id")
            price = deal.get("price") or {}
            if shop_id is None or price.get("amount") is None:
                continue
            if shop_id not in prices or price["amount"] < prices[shop_id][0]:
                prices[shop_id] = (float(price["amount"]), price.get("currency") or "EUR")
    return prices


def fetch_steam_price(steam_app_id: int) -> Union[Tuple[float, str], None]:
    """
    Current Steam store price for PRICE_COUNTRY as (amount, currency), or None if there is none
    (free, unreleased, not sold in that region, or the request failed).
    """
    try:
        r = requests.get(STEAM_APPDETAILS_API, params={"appids": steam_app_id, "cc": PRICE_COUNTRY, "filters": "price_overview"},
                         timeout=REQUEST_TIMEOUT)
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


def fetch_steam_rating(steam_app_id: int) -> Union[int, None]:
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


def format_release_date(raw: Union[str, None]) -> str:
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


def format_price(amount: Union[float, None], currency: str = "EUR") -> str:
    """
    German-style price, e.g. "59,99 €"; "n/a" if unknown.
    """
    if amount is None:
        return "n/a"
    formatted = f"{amount:.2f}".replace(".", ",")
    return f"{formatted} €" if currency == "EUR" else f"{formatted} {currency}"


def build_game_message(game: Game, title: str, page_url: Union[str, None]) -> str:
    """
    Build the HTML for the game card. The bot's Markdown converter (commonmark) has no table support,
    so the table is written as HTML, which is passed through as-is. Newlines/spaces between the elements
    keep the plain-text fallback (body = tags stripped) readable in clients that don't render tables.
    """
    # Linux: native release date if PCGamingWiki lists one, otherwise "via Proton" unless ProtonDB rates it borked or not at all
    tier = game.proton_rating.rating
    if game.release_linux != "n/a":
        linux = game.release_linux
    elif tier in proton_weight and tier != "borked":
        linux = "via Proton"
    else:
        linux = "n/a"

    heading = html.escape(title)
    if page_url:
        heading = f'<a href="{html.escape(page_url, quote=True)}">{heading}</a>'

    rows = [
        ("🪟", "Windows", game.release_windows, "🐧", "Linux", linux),
        ("💶", "Steam", format_price(game.steam_price, game.currency), "🛒", "GOG", format_price(game.gog_price, game.currency)),
        ("🐧", "ProtonDB", tier.capitalize() if tier else "n/a", "⭐", "Steam", f"{game.steam_rating} %" if game.steam_rating is not None else "n/a"),
    ]
    lines = [f"<p><strong>🎮 {heading}</strong></p>", "<table>"]
    for icon_a, label_a, value_a, icon_b, label_b, value_b in rows:
        lines.append(f"<tr><td>{icon_a} <b>{label_a}</b></td> <td>{html.escape(value_a)}</td> "
                     f"<td>{icon_b} <b>{label_b}</b></td> <td>{html.escape(value_b)}</td></tr>")
    lines.append("</table>")
    return "\n".join(lines)


async def gamedetails_command(command: Command):
    """
    Display details from various sources for a given game title
    :param command:
    :return:
    """
    if len(command.args) == 0:
        await plugin.respond_notice(command, "Usage: gd <game title>")
    else:
        game: Game = Game()
        searchstring = " ".join(command.args)
        # search for game title on pcgamingwiki.com
        r = requests.get(PCGW_API, params={
            "action": "opensearch",
            "search": searchstring,
            "redirects": "resolve",
            "format": "json",
        }, timeout=REQUEST_TIMEOUT)
        if r.status_code == 200:
            data = r.json()
            results = {
                name: {"description": desc, "url": url}
                for name, desc, url in zip(data[1], data[2], data[3])
            }
            del data, r
            if searchstring in results.keys():
                # retrieve details from pcgamingwiki
                infobox = fetch_pcgw_infobox(searchstring)
                if infobox is not None:
                    game.release_windows = format_release_date(infobox.get("Released Windows"))
                    game.release_linux = format_release_date(infobox.get("Released Linux"))
                    game.release_macos = format_release_date(infobox.get("Released Mac OS"))
                    # "Steam AppID" is a comma-separated list and may be missing/empty
                    steam_ids: List[str] = [
                        s.strip() for s in (infobox.get("Steam AppID") or "").split(",")
                        if s.strip().isdigit()
                    ]

                    # TODO: retrieve details from howlongtobeat
                    # TODO: retrieve details from canyoupetthedog

                    proton_games: Dict[str, Dict[str, Any]] = {}
                    for steam_id in steam_ids:
                        r = requests.get(f"https://www.protondb.com/api/v1/reports/summaries/{steam_id}.json", timeout=REQUEST_TIMEOUT)
                        if r.status_code == 200:
                            proton_games[steam_id] = r.json()

                    # find steamid with most reviews; fall back to the first listed id if ProtonDB knows none of them
                    best_entry: Union[str, None] = None
                    if proton_games:
                        best_entry = max(proton_games, key=lambda sid: proton_games[sid].get("total", 0))
                        game.steamid = int(best_entry)
                    elif steam_ids:
                        game.steamid = int(steam_ids[0])

                    # fetch itad-data
                    itad_data = None
                    if plugin.read_config("enable_itad") and game.steamid:
                        itad_data = await fetch_is_there_any_deal(game.steamid)

                    if best_entry:
                        summary = proton_games[best_entry]
                        game.proton_rating = ProtonRating(summary.get("tier", ""))
                        game.proton_trend = ProtonRating(summary.get("trendingTier", ""))

                    # prices: Steam from its own store API (ITAD's Steam price as fallback), GOG from ITAD
                    itad_prices = itad_prices_by_shop(itad_data)
                    steam_price = fetch_steam_price(game.steamid) if game.steamid else None
                    if steam_price is None:
                        steam_price = itad_prices.get(ITAD_SHOP_STEAM)
                    if steam_price is not None:
                        game.steam_price, game.currency = steam_price
                    if ITAD_SHOP_GOG in itad_prices:
                        game.gog_price = itad_prices[ITAD_SHOP_GOG][0]

                    if game.steamid:
                        game.steam_rating = fetch_steam_rating(game.steamid)

                    page_url = results[searchstring].get("url")
                    # HTML, not Markdown: commonmark can't render tables (see build_game_message)
                    await plugin.respond_message(command, build_game_message(game, searchstring, page_url), markdown_convert=False)
                else:
                    await plugin.respond_notice(command, f"Error fetching details from pcgamingwiki for {searchstring}")
            elif results:
                suggestions = "  \n * ".join(results.keys())
                await plugin.respond_notice(command, f"No exact matches. Try one the following:  \n * {suggestions}")
            else:
                await plugin.respond_notice(command, f"No matches found.")
        else:
            await plugin.respond_notice(command, f"Error searching pcgamingwiki for {searchstring}")


setup()
