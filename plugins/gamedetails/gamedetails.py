from typing import List, Dict, Any, Union
import requests
from nio import AsyncClient, RoomMessageText
from core.bot_commands import Command
from core.plugin import Plugin
import logging


logger = logging.getLogger(__name__)

plugin = Plugin("gamedetails", "General", "Displays details from various sources for a given game title")


def setup():
    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("enable_itad", default_value=False, is_required=True)
    plugin.add_config("itad_api_key", default_value=None, is_required=False)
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
        return proton_emoji.get(self.rating)

    def __eq__(self, other):
        return self.rating == other.rating

    def __lt__(self, other):
        return proton_weight.get(self.rating) < proton_weight.get(other.rating)

    def __gt__(self, other):
        return proton_weight.get(self.rating) > proton_weight.get(other.rating)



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
        self.steam_price: float = 0.0
        self.itad_historical_low: float=0.0
        self.itad_deal_active: Union[bool, None] = None
        self.itad_deal_store: str = ""
        self.itad_deal_price: float = 0.0


async def fetch_is_there_any_deal(steam_app_id: int):
    api_key = plugin.read_config("itad_api_key")
    lookup_url = "https://api.isthereanydeal.com/games/lookup/v1"
    steam_app_id = int(steam_app_id)
    lookup_response = requests.get(lookup_url, params={"key": api_key, "appid": steam_app_id})
    if lookup_response.status_code == 200:
         lookup_data = lookup_response.json()
    else:
        return None

    game_id = lookup_data.get('game').get('id')
    if not game_id:
        # no match for steam-id
        return None

    prices_url = "https://api.isthereanydeal.com/games/prices/v3"
    prices_response = requests.post(prices_url, params={"key": api_key}, json=[game_id])
    if prices_response.status_code == 200:
        print(prices_response.json())

    return prices_response.json()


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
        r = requests.get(f"https://www.pcgamingwiki.com/w/api.php?action=opensearch&search={searchstring}&redirects=resolve&format=json")
        if r.status_code == 200:
            json = r.json()
            results = {
                name: {"description": desc, "url": url}
                for name, desc, url in zip(json[1], json[2], json[3])
            }
            del json, r
            if searchstring in results.keys():
                # retrieve details from pcgamingwiki
                r = requests.get(f"https://www.pcgamingwiki.com/w/api.php?action=cargoquery&tables=Infobox_game&fields=Infobox_game.Released_Windows,Infobox_game.Released_Windows,Infobox_game.Released_MacOS,Infobox_game.Steam_AppID&where=Infobox_game._pageName%3D\"{searchstring}\"&format=json")
                if r.status_code == 200:
                    json = r.json()
                    game.release_windows = json.get("cargoquery")[0].get("title").get("Released Windows")
                    game.release_linux = json.get("cargoquery")[0].get("title").get("Released Linux")
                    game.release_macos = json.get("cargoquery")[0].get("title").get("Released MacOS")
                    steam_ids: List[int] = json.get("cargoquery")[0].get("title").get("Steam AppID").split(",")

                    del json, r
                    # TODO: retrieve details from howlongtobeat
                    # TODO: retrieve details from canyoupetthedog

                    proton_games: Dict[int,Dict[str, Any]] = {}
                    for steam_id in steam_ids:
                        r = requests.get(f"https://www.protondb.com/api/v1/reports/summaries/{steam_id}.json")
                        if r.status_code == 200:
                            proton_games[steam_id] = r.json()

                    # find steamid with most reviews
                    game.steamid = max(proton_games, key=lambda steam_id: proton_games[steam_id]["total"])

                    # fetch itad-data
                    if plugin.read_config("enable_itad"):
                        itad_data = await fetch_is_there_any_deal(game.steamid)

                    message: str = (f"**[{searchstring}]({results[searchstring].get("url")})**  \n"
                                    f"(Release: Windows: **{game.release_windows}**, Linux: {release_lin})  \n")
                    if game.steamid:
                        message += f"ProtonDB Tier: {proton_tiers.get(proton_games.get(best_entry).get("tier"))} (Trend: {proton_tiers.get(proton_games.get(best_entry).get("trendingTier"))}, Confidence: {proton_games.get(best_entry).get("confidence")}, Reviews: {proton_games.get(best_entry).get("total")})  \n"

                    if plugin.read_config("enable_itad"):
                        if itad_data:
                            message += f"Is there any Deal: probably  \n"
                        else:
                            message += f"Is there any Deal: Error  \n"

                    await plugin.respond_message(command, message)
                else:
                    await plugin.respond_notice(command, f"Error fetching details from pcgamingwiki for {searchstring}")
            elif results:
                await plugin.respond_notice(command, f"No exact matches. Try one the following:  \n * {"  \n * ".join(results.keys())}")
            else:
                await plugin.respond_notice(command, f"No matches found.")
        else:
            await plugin.respond_notice(command, f"Error searching pcgamingwiki for {searchstring}")


setup()
