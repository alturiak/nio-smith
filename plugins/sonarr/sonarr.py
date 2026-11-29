from __future__ import annotations
from typing import Any
import asyncio
import datetime
from dateutil.parser import isoparse
import logging
import requests
from humanize import naturalsize
from nio import AsyncClient

from core.bot_commands import Command
from core.plugin import Plugin

logger = logging.getLogger(__name__)
plugin = Plugin("sonarr", "TV-Shows", "Provides commands to query sonarr's API")

suppressed_series_attributes: list[str] = [
    "lastAired",
    "lastInfoSync",
    "previousAiring",
    "nextAiring",
    "episodeCount",
    "episodeFileCount",
    "sizeOnDisk",
    "runtime",
    "tag_ids",
    "qualityprofile_id",
    "images",
    "genres",
    "totalEpisodeCount",
    "releaseGroups",
    "certification",
    "ratings",
]
suppressed_season_attributes: list[str] = ["percentOfEpisodes", "episodeFileCount", "totalEpisodeCount", "nextAiring", "releaseGroups"]
debug: bool = False


def setup():
    """
    This just moves the initial setup-commands to the top for better readability
    :return: -
    """

    plugin.add_config("api_base", is_required=True)
    plugin.add_config("api_key", is_required=True)
    plugin.add_config("room_id", is_required=True)
    plugin.add_config("series_tracking", is_required=False, default_value=True)
    plugin.add_config("tls_verify", is_required=False, default_value=True)

    # sonarr's data is confidential: refuse to load, instead of guessing, if the room isn't configured unambiguously
    if not isinstance(configured_room(), str):
        err_str: str = f'Configuration item room_id for plugin {plugin.name} has to be a single room id, e.g. "!abc:example.org"'
        logger.error(err_str)
        raise KeyError(err_str)

    plugin.add_command(
        "series",
        print_series,
        "Get a list of currently tracked series",
        room_id=[configured_room()],
    )
    plugin.add_command(
        "episodes",
        current_episodes,
        "Post a new message that is tracking episodes",
        room_id=[configured_room()],
    )

    # initially post current episodes at the start of the week
    plugin.add_timer(current_episodes, frequency="weekly")
    # check for updates to the episodes' status and update the message accordingly
    plugin.add_timer(update_current_episodes, frequency=datetime.timedelta(minutes=5))
    # check for changes to currently tracked series
    if plugin.read_config("series_tracking"):
        plugin.add_timer(check_series_changes, frequency="daily")


def configured_room() -> str | None:
    """
    The room the plugin is restricted to. Earlier sample configurations listed it as a list with one room id.
    :return: the room id, None if room_id isn't a single room id
    """

    room_id: str | list | None = plugin.read_config("room_id")
    if isinstance(room_id, list) and len(room_id) == 1:
        room_id = room_id[0]
    if isinstance(room_id, str) and room_id.startswith("!"):
        return room_id
    return None


def api_headers() -> dict[str, str]:
    """
    The API key is sent as a header, not as a query parameter: URLs end up in error messages and logs
    :return: headers for requests to sonarr's API
    """

    return {"X-Api-Key": plugin.read_config("api_key")}


class QualityProfile:
    def __init__(self, qualityprofile_id: int, name: str):
        self.qualityprofile_id: int = qualityprofile_id
        self.name: str = name

    def __str__(self):
        return self.name

    def __ne__(self, other: QualityProfile) -> bool:
        return self.qualityprofile_id != other.qualityprofile_id


class Tag:
    def __init__(self, tag_id: int, label: str):
        self.tag_id: int = tag_id
        self.label: str = label

    def __str__(self):
        return self.label

    def __ne__(self, other: Tag) -> bool:
        return self.tag_id != other.tag_id


class Season:
    def __init__(self, season_dict: dict):
        self.seasonNumber: int = season_dict.get("seasonNumber")
        self.monitored: bool = season_dict.get("monitored")
        self.previousAiring: datetime.datetime | None = None
        if season_dict.get("statistics").get("nextAiring"):
            self.nextAiring = isoparse(season_dict.get("statistics").get("nextAiring"))
        self.previousAiring: datetime.datetime | None = None
        if season_dict.get("statistics").get("previousAiring"):
            self.nextAiring = isoparse(season_dict.get("statistics").get("previousAiring"))
        self.episodeFileCount: int = season_dict.get("statistics").get("episodeFileCount")
        self.episodeCount: int = season_dict.get("statistics").get("episodeCount")
        self.totalEpisodeCount: int = season_dict.get("statistics").get("totalEpisodeCount")
        self.sizeOnDisk: int = season_dict.get("statistics").get("sizeOnDisk")
        self.releaseGroups: list[str] = season_dict.get("statistics").get("releaseGroups")
        self.percentOfEpisodes: float = season_dict.get("statistics").get("percentOfEpisodes")
        self.images: list[str] = season_dict.get("images")

    def __str__(self):
        return f"{self.seasonNumber}"

    def __ne__(self, other_season) -> bool:
        if self.list_diffs(other_season):
            return True
        else:
            return False

    async def get(self, attribute: str) -> Any:
        """
        Get the current value of an attribute
        :param attribute:
        :return:
        """

        if attribute in self.__dict__.keys():
            return self.__dict__.get(attribute)
        else:
            return None

    def list_diffs(self, new_season: Season) -> list[str]:
        """
        Compare two seasons for differences in relevant attributes. Returns a list of attributes in which the compared seasons differ
        :param new_season:
        :return:
        """

        changed_attributes: list[str] = []

        for key in self.__dict__.keys():
            if key not in suppressed_season_attributes:
                if self.__dict__.get(key) != new_season.__dict__.get(key):
                    changed_attributes.append(key)

        return changed_attributes

    async def print_diff(self, new_season: Season) -> str:
        """

        :param new_season:
        :return:
        """

        change_message: str = ""
        changed_season_attributes: list[str] = self.list_diffs(new_season)
        for changed_season_attribute in changed_season_attributes:
            change_message += await print_diff(
                changed_season_attribute,
                await self.get(changed_season_attribute),
                await new_season.get(changed_season_attribute),
            )

        return change_message


class Series:
    def __init__(self, series_dict: dict, tags: dict[int, Tag], qualityprofiles: dict[int, QualityProfile]):
        self.id: int = series_dict.get("id")
        self.title: str = series_dict.get("title")
        self.alternateTitles: list[dict] | None = series_dict.get("alternateTitles")
        self.sortTitle: str | None = series_dict.get("sortTitle")
        self.status: str = series_dict.get("status")
        self.ended: bool = series_dict.get("ended")
        self.profileName: str = series_dict.get("profileName")
        self.overview: str = series_dict.get("overview")
        self.nextAiring: datetime.datetime | None
        if series_dict.get("nextAiring"):
            self.nextAiring = isoparse(series_dict.get("nextAiring"))
        self.previousAiring: datetime.datetime | None = None
        if series_dict.get("previousAiring"):
            self.previousAiring = isoparse(series_dict.get("previousAiring"))
        self.network: str = series_dict.get("network")
        self.airTime: str | None = series_dict.get("airTime")
        self.images: list[dict] = series_dict.get("images")
        self.originalLanguage = series_dict.get("originalLanguage")
        self.remotePoster = series_dict.get("remotePoster")
        self.seasons: list[Season] = [Season(x) for x in series_dict["seasons"]]
        self.year: datetime.date.year = series_dict.get("year")
        self.path: str = series_dict.get("path")
        self.qualityprofile_id = series_dict.get("qualityProfileId")
        self.qualityProfile: QualityProfile = qualityprofiles[self.qualityprofile_id]
        self.seasonFolder: bool = series_dict.get("seasonFolder")
        self.monitored: bool = series_dict.get("monitored")
        self.monitorNewItems: str = series_dict.get("monitorNewItems")
        self.useSceneNumbering: bool = series_dict.get("useSceneNumbering")
        self.runtime: int = series_dict.get("runtime")
        self.tvdbId: int = series_dict.get("tvdbId")
        self.tvRageId: int = series_dict.get("tvRageId")
        self.tvMazeId: int = series_dict.get("tvMazeId")
        self.firstAired: datetime.datetime | None = None
        if series_dict.get("firstAired"):
            self.firstAired = isoparse(series_dict.get("firstAired"))
        self.lastAired: datetime.datetime | None = None
        if series_dict.get("lastAired"):
            self.lastAired = isoparse(series_dict.get("lastAired"))
        self.seriesType: str = series_dict.get("seriesType")
        self.cleanTitle: str = series_dict.get("cleanTitle")
        self.imdbId: str = series_dict.get("imdbId")
        self.titleSlug: str = series_dict.get("titleSlug")
        self.rootFolderPath: str = series_dict.get("rootFolderPath")
        self.folder: str = series_dict.get("folder")
        self.certification: str | None = series_dict.get("certification")
        self.genres: list[str] = series_dict.get("genres")
        self.tag_ids: list[int] = series_dict["tags"]
        self.tags: list[Tag] = []
        for tag_id in self.tag_ids:
            self.tags.append(tags[tag_id])
        self.added: datetime.datetime = isoparse(series_dict.get("added"))
        self.addOptions: list[Any] | None = series_dict.get("addOptions")
        self.ratings: dict[str, Any] = series_dict.get("ratings")
        try:
            self.seasonCount: int = series_dict.get("statistics").get("seasonCount")
            self.episodeFileCount: int = series_dict.get("statistics").get("episodeFileCount")
            self.episodeCount: int = series_dict.get("statistics").get("episodeCount")
            self.totalEpisodeCount: int = series_dict.get("statistics").get("totalEpisodeCount")
            self.sizeOnDisk: int = series_dict.get("statistics").get("sizeOnDisk")
            self.releaseGroups: list[str] = series_dict.get("statistics").get("releaseGroups")
        except AttributeError:
            pass

    def __str__(self):
        return self.title

    async def get(self, attribute: str) -> Any:
        """
        Get the current value of an attribute
        :param attribute:
        :return:
        """

        if attribute in self.__dict__.keys():
            return self.__dict__.get(attribute)
        else:
            return None

    async def list_diffs(self, new_series: Series) -> list[str]:
        """
        Compare two series for differences in relevant attributes. Returns a list of attributes in which the compared seasons differ
        :param new_series:
        :return:
        """

        changed_attributes: list[str] = []

        for key in self.__dict__.keys():
            if key not in suppressed_series_attributes and key not in changed_attributes:
                if isinstance(self.__dict__.get(key), list) and key in [
                    "seasons",
                    "tags",
                ]:
                    if len(self.__dict__.get(key)) != len(new_series.__dict__.get(key)):
                        changed_attributes.append(key)
                    else:
                        i = 0
                        while i < len(self.__dict__.get(key)):
                            if self.__dict__.get(key)[i] != new_series.__dict__.get(key)[i]:
                                changed_attributes.append(key)
                                break
                            i += 1

                elif self.__dict__.get(key) != new_series.__dict__.get(key):
                    changed_attributes.append(key)

        return changed_attributes

    async def print_diff(self, new_series: Series) -> str:
        """

        :param new_series:
        :return:
        """

        change_message: str = ""
        changed_attributes: list[str] | None = await self.list_diffs(new_series)
        if changed_attributes:
            # change to existing series detected
            changed_attribute: str
            for changed_attribute in changed_attributes:
                if changed_attribute == "seasons":
                    i: int = 0
                    while i < len(self.seasons) and i < len(new_series.seasons):
                        season_change: str = await self.seasons[i].print_diff(new_series.seasons[i])
                        if season_change:
                            change_message += f"<li>Season {new_series.seasons[i]}:<ul>{season_change}</ul></li>"
                        i += 1

                elif changed_attribute == "tags":
                    old_tags: list[str] = [x.label for x in self.tags]
                    new_tags: list[str] = [x.label for x in new_series.tags]
                    change_message += await print_diff("Tags", old_tags, new_tags)

                # list changed series attributes
                else:
                    change_message += await print_diff(
                        changed_attribute,
                        await self.get(changed_attribute),
                        await new_series.get(changed_attribute),
                    )
        return change_message


class SeriesList:
    def __init__(
        self,
        series_json: list[dict[str, Any]],
        tags_json: list[dict[str, Any]],
        qualityprofiles_json: list[dict[str, Any]],
    ):
        """

        :param series_json:
        """

        self.series: dict[int, Series] = {}
        tags: dict[int, Tag] = {}
        tag_json: dict[str, Any]
        for tag_json in tags_json:
            tags[tag_json.get("id")] = Tag(tag_json.get("id"), tag_json.get("label"))

        qualityprofiles: dict[int, QualityProfile] = {}
        qualityprofile_json: dict[str, Any]
        for qualityprofile_json in qualityprofiles_json:
            qualityprofiles[qualityprofile_json.get("id")] = QualityProfile(qualityprofile_json.get("id"), qualityprofile_json.get("name"))

        series: Series
        for show_json in series_json:
            series = Series(show_json, tags, qualityprofiles)
            self.series[series.id] = series

    def find_series_by_titleslug(self, titleSlug: str) -> Series | None:
        """

        :param titleSlug:
        :return:
        """

        show: Series
        for show in self.series.values():
            if show.titleSlug == titleSlug:
                return show
        else:
            return None

    def find_series_by_seriesId(self, seriesId: int) -> Series | None:
        """

        :param seriesId:
        :return:
        """

        try:
            return self.series[seriesId]
        except KeyError:
            return None

    async def list_diffs(self, new_series_list: SeriesList) -> tuple[list[Series], list[Series], list[Series]] | None:
        """

        :param new_series_list:
        :return:
        """

        added_series: list[Series] = []
        removed_series: list[Series] = []
        changed_series: list[Series] = []

        series: Series
        for series in new_series_list.series.values():
            if series.id not in self.series.keys():
                added_series.append(series)

        for series in self.series.values():
            if series.id not in new_series_list.series.keys():
                removed_series.append(series)
            elif await series.list_diffs(new_series_list.series.get(series.id)):
                changed_series.append(series)

        if added_series or removed_series or changed_series:
            return (added_series, removed_series, changed_series)
        else:
            return None

    async def print_diff(self, new_series_list: SeriesList) -> str:
        """

        :param new_series_list:
        :return:
        """

        change_message: str = ""

        if await self.list_diffs(new_series_list):
            added_series: list[Series]
            removed_series: list[Series]
            changed_series: list[Series]
            added_series, removed_series, changed_series = await self.list_diffs(new_series_list)

            series: Series
            for series in added_series:
                change_message += f'<li>Added <a href="https://www.imdb.com/title/{series.imdbId}">{series.title}</a></li>'

            for series in removed_series:
                change_message += f'<li>Removed <a href="https://www.imdb.com/title/{series.imdbId}">{series.title}</a></li>'

            for series in changed_series:
                change_message += f'<li>Changed <a href="https://www.imdb.com/title/{series.imdbId}">{series.title}</a>:<ul>'
                change_message += await series.print_diff(new_series_list.series.get(series.id))
                change_message += "</ul></li>"
            change_message = f"<ul>{change_message}</ul>"

        return change_message

    async def print_html_table(self) -> str:
        """

        :return:
        """
        pass

    async def find_most_recently_aired_series(self) -> Series:

        pass


async def print_diff(name: str, old_value: int | str, new_value: int | str) -> str:
    """

    :param name:
    :param old_value:
    :param new_value:
    :return:
    """

    sign: str = "➡"
    # make sure, old_value and new_value are not bool and are int or float
    if not (isinstance(old_value, bool) or isinstance(new_value, bool)) and (isinstance(old_value, (int, float)) and isinstance(new_value, (int, float))):
        if new_value > old_value:
            sign: str = "📈"
        elif old_value > new_value:
            sign: str = "📉"

    if name == "sizeOnDisk":
        old_value = naturalsize(old_value, binary=True)
        new_value = naturalsize(new_value, binary=True)

    return f"<li>{name}: {old_value} {sign} {new_value}</li>"


async def fetch_sonarr_api(api_path: str) -> list[str] | None:
    """

    :param api_path:
    :return:
    """
    try:
        response: requests.Response = await asyncio.to_thread(
            requests.get, plugin.read_config("api_base") + f"/{api_path}", headers=api_headers(), verify=plugin.read_config("tls_verify"), timeout=30
        )
    except requests.exceptions.RequestException as err:
        logger.warning(f"Connection to sonarr failed: {err}")
        return None

    if response.status_code == 200:
        return response.json()
    else:
        return None


async def fetch_sonarr_data() -> dict[str, list[dict[str, Any]]] | None:
    """
    Retrieve currently tracked series and other required data from sonarr
    :return:    dict of the sorted JSON of currently tracked series, tags and quality profiles,
                None if any of them couldn't be retrieved
    """

    series_json: list[dict[str, Any]] | None = await fetch_sonarr_api("series")
    tags_json: list[dict[str, Any]] | None = await fetch_sonarr_api("tag")
    qualityprofiles_json: list[dict[str, Any]] | None = await fetch_sonarr_api("qualityprofile")

    # empty lists are valid, e.g. if no tags have been defined
    if series_json is None or tags_json is None or qualityprofiles_json is None:
        return None

    return {
        "series_json": sorted(series_json, key=lambda i: i["sortTitle"]),
        "tags_json": tags_json,
        "qualityprofiles_json": qualityprofiles_json,
    }


async def check_series_changes(client):
    """

    :param client:
    :return:
    """

    stored_series_json: list[dict[str, Any]] = await plugin.read_data("stored_shows")
    stored_tags_json: list[dict[str, Any]] = await plugin.read_data("stored_tags")
    stored_qualityprofiles_json: list[dict[str, Any]] = await plugin.read_data("stored_qualityprofiles")
    tracked_data: dict[str, list[dict[str, Any]]] | None = await fetch_sonarr_data()

    if not tracked_data:
        # sonarr isn't available, check again next time
        return

    if not stored_series_json or not stored_qualityprofiles_json:
        await plugin.store_data("stored_shows", tracked_data.get("series_json"))
        await plugin.store_data("stored_tags", tracked_data.get("tags_json"))
        await plugin.store_data("stored_qualityprofiles", tracked_data.get("qualityprofiles_json"))

    else:
        tracked_series: SeriesList = SeriesList(
            tracked_data.get("series_json"),
            tracked_data.get("tags_json"),
            tracked_data.get("qualityprofiles_json"),
        )
        stored_series: SeriesList = SeriesList(stored_series_json, stored_tags_json, stored_qualityprofiles_json)

        if await stored_series.list_diffs(tracked_series):
            change_message: str = f"{await stored_series.print_diff(tracked_series)}"
            if not debug:
                await plugin.send_notice(client, configured_room(), change_message)
            else:
                print(change_message)

            await plugin.store_data("stored_shows", tracked_data.get("series_json"))
            await plugin.store_data("stored_tags", tracked_data.get("tags_json"))
            await plugin.store_data("stored_qualityprofiles", tracked_data.get("qualityprofiles_json"))


async def print_series(command):
    """
    Retrieves all currently tracked series from sonarr and puts out a table with the following details:
    Title, Seasons, Episodes on Disk, Size, Status, Rating
    :param command: Command-object
    :return:
    """

    tracked_data: dict[str, list[dict[str, Any]]] | None = await fetch_sonarr_data()

    if tracked_data and (shows := tracked_data["series_json"]):
        message = "<table><tr>"
        cols = ["Title", "Seasons", "Episodes on Disk", "Size", "Status", "Rating"]
        for col in cols:
            message = message + f"<td><b>{col}</b></td>"
        message = message + "</tr>"
        for show in shows:
            cols = [
                f"<a href=\"https://www.imdb.com/title/{show['imdbId']}\">{show['title']}</a>",
                f"{str(show['seasonCount'])}",
                f"{str(show['episodeCount'])}",
                f"{str(naturalsize(show['sizeOnDisk'], binary=True))}",
                f"{str(show['status'])}",
                f"{str(show['ratings']['value'])}",
            ]
            message = message + "<tr>"
            for col in cols:
                message = message + "<td>" + col + "</td>"
            message = message + "</tr>"
        message = message + "</table>"
        await plugin.respond_message(command, message)

    else:
        await plugin.respond_notice(command, f"Error retrieving series.")


async def current_week_dates() -> (str, str):
    """
    Return start date of current week and start date of next week to allow for retrieving episodes for the current week
    :return: start date and end date of the current week
    """

    weekday: int = datetime.date.today().weekday()
    week_start: str = datetime.date.isoformat(datetime.date.today() - datetime.timedelta(days=weekday))
    week_end: str = datetime.date.isoformat(datetime.date.today() + datetime.timedelta(days=7 - weekday))

    return week_start, week_end


async def get_calendar_episodes(start_date: str, end_date: str) -> list | None:
    """
    Get a list of episodes from the calendar between start_date and end_date
    :param start_date: start_date to get episodes for in datetime.date.isoformat
    :param end_date: end_date to get episodes for in datetime.date.isoformat
    :return: list of episodes (https://github.com/Sonarr/Sonarr/wiki/Calendar), sorted by airdate
    """

    api_path = "/calendar"
    api_parameters = {
        "start": start_date,
        "end": end_date,
    }
    try:
        response: requests.Response = await asyncio.to_thread(
            requests.get,
            plugin.read_config("api_base") + api_path,
            params=api_parameters,
            headers=api_headers(),
            verify=plugin.read_config("tls_verify"),
            timeout=30,
        )
    except requests.exceptions.RequestException as err:
        logger.warning(f"Connection to sonarr failed: {err}")
        return None

    if response.status_code == 200:
        return sorted(response.json(), key=lambda i: i["airDateUtc"])
    else:
        return None


async def compose_upcoming(start_date: str, end_date: str) -> str:
    """
    Get the list of episodes between start_date and end_date and format them as a list, grouped by day, highlighting current day and file-status of episodes
    :param start_date: start_date to get episodes for in datetime.date.isoformat
    :param end_date: end_date to get episodes for in datetime.date.isoformat
    :return: formatted message, empty if sonarr isn't available, so that the current message isn't replaced
    """

    message: str = "#### Episodes expected this week  \n"

    episodes: list | None = await get_calendar_episodes(start_date, end_date)
    tracked_data: dict[str, list[dict[str, Any]]] | None = await fetch_sonarr_data()
    if episodes is None or tracked_data is None:
        return ""

    if episodes:
        tracked_series: SeriesList = SeriesList(tracked_data.get("series_json"), tracked_data.get("tags_json"), tracked_data.get("qualityprofiles_json"))

        episodes_by_day: dict[str, list[Any]] = {}

        for episode in episodes:

            day: str = datetime.datetime.fromisoformat(episode["airDateUtc"].rstrip("Z")).strftime("%A")
            if day not in episodes_by_day.keys():
                episodes_by_day[day] = [episode]
            else:
                episodes_by_day.get(day).append(episode)

        for day, episode_list in episodes_by_day.items():
            if day == datetime.datetime.today().strftime("%A"):
                message += f'**<font color="orange">{day}</font>**  \n'
            else:
                message += f"**{day}**  \n"

            for episode in episode_list:

                format_begin: str = ""
                format_end: str = ""

                if episode["hasFile"]:
                    format_begin = '<font color="green">✅ '
                    format_end = "</font>"
                elif datetime.datetime.fromisoformat(episode["airDateUtc"].rstrip("Z")) < datetime.datetime.now():
                    # airdate is in the past, mark file missing
                    format_begin = '<font color="red">❌ '
                    format_end = "</font>"
                else:
                    format_begin = "⌛️"

                message += (
                    f"{format_begin}{str(tracked_series.find_series_by_seriesId(episode['seriesId']))} "
                    f"S{str(episode['seasonNumber']).zfill(2)}E{str(episode['episodeNumber']).zfill(2)} "
                    f"{str(episode['title'])}{format_end}  \n"
                )
    else:
        message += f"such empty, much nothing.  \nvery sad."
    return message


async def current_episodes(command_client: Command | AsyncClient):
    """
    Get the list of episodes for the current week and post them to the configured room
    :param command_client: Command or AsyncClient, depending on whether the method has been called by a command or a timer
    :return: -
    """

    if isinstance(command_client, AsyncClient):
        client = command_client
    else:
        client = command_client.client

    week_start, week_end = await current_week_dates()
    message: str = await compose_upcoming(week_start, week_end)

    if message != "":
        # store event_id for later editing
        event_id = await plugin.send_notice(client, configured_room(), message)
        await plugin.store_data("today_message", event_id)
        await plugin.store_data("today_message_text", message)
    elif isinstance(command_client, Command):
        await plugin.respond_notice(command_client, "Error retrieving episodes.")


async def update_current_episodes(client):
    """
    update the message posted by current_episodes to reflect current status of episodes
    :param client: nio.AsyncClient
    :return:
    """

    week_start, week_end = await current_week_dates()
    message: str = await compose_upcoming(week_start, week_end)

    if message != "" and message != await plugin.read_data("today_message_text"):
        message_id: str | None = await plugin.replace_notice(
            client,
            configured_room(),
            await plugin.read_data("today_message"),
            message,
        )
        if not message_id:
            await current_episodes(client)
        else:
            await plugin.store_data("today_message_text", message)


setup()
