import asyncio
import datetime
import html
import logging
import math
import re
import time
from typing import Any

from dataclasses import dataclass

import aiohttp

from smith_api import CommandContext, Context, MatrixRequestError, Plugin, TimerContext, UpgradeContext

# the plugin's logger, as ctx.log, for the functions without a context
logger = logging.getLogger("plugins.uptimerobot")


@dataclass
class Config:
    """uptimerobot.yaml"""

    # minutes between checks of the status pages, at least 0.5
    check_interval: float = 1
    # the power level needed to add, remove and configure status pages
    power_level: int = 50
    # status pages per room at most
    max_dashboards: int = 10
    # status pages of all rooms at most
    max_dashboards_total: int = 50
    # days of uptime shown as bars, none if 0
    bar_days: int = 30
    # the site serving the status pages
    base_url: str = "https://stats.uptimerobot.com"


plugin = Plugin("uptimerobot", category="General", description="Monitor UptimeRobot status pages and post outages and recoveries", config=Config)
# the configuration, for the helpers without a context
settings: Config = Config()


@plugin.on_start
async def read_settings(ctx: Context):
    global settings
    settings = ctx.config


# time to wait for UptimeRobot's response
FETCH_TIMEOUT_SECONDS = 20
# status pages list 30 monitors per page of their API, more pages aren't read
MAX_PAGES = 10
# status pages fetched at the same time
MAX_CONCURRENT_FETCHES = 5
# maximum length of a message's HTML, events are limited to 64KiB including the plain text version and encryption
MAX_MESSAGE_LENGTH = 24000
USER_AGENT = "nio-smith uptimerobot plugin (+https://code.pack.rocks/alturiak/nio-smith)"
# keys of status pages, as in https://stats.uptimerobot.com/5pxvyX9TDZ
KEY_PATTERN = re.compile(r"[A-Za-z0-9]{4,32}")
DOWNTIME_PATTERN = re.compile(r"(\d{1,2}):(\d\d)\s*-\s*(\d{1,2}):(\d\d)")

# colours of UptimeRobot's status pages
UP_COLOR = "#3bd671"
# UptimeRobot shows days with an uptime between 99% and 100% in green at half opacity
UP_PARTIAL_COLOR = "#9debb8"
WARNING_COLOR = "#f29030"
DOWN_COLOR = "#df484a"
GREY_COLOR = "#687790"
DOT = "●"
BAR = "▮"

type Dashboard = dict[str, Any]
type Monitor = dict[str, Any]


def check_interval(config: Config) -> float:
    """
    :return: the minutes between checks of the status pages, at least 0.5
    """

    return max(float(config.check_interval), 0.5)


def interval_text() -> str:
    """
    :return: how often the status pages are checked, e.g. "every minute", "every 30 seconds"
    """

    minutes: float = check_interval(settings)
    if minutes == 1:
        return "every minute"
    if minutes < 1:
        return f"every {round(minutes * 60)} seconds"
    return f"every {minutes:g} minutes"


class StatusPageError(Exception):
    """A status page couldn't be fetched or read, the message can be shown to users"""


# --- status pages


def base_url() -> str:
    return str(settings.base_url).rstrip("/")


def page_url(key: str) -> str:
    return f"{base_url()}/{key}"


def parse_key(text: str) -> str | None:
    """
    Key of a status page
    :param text: the status page's url, e.g. https://stats.uptimerobot.com/5pxvyX9TDZ (or one of its monitors' pages), or
    its key
    :return: the key, None if the text is neither
    """

    if KEY_PATTERN.fullmatch(text):
        return text
    base: str = re.sub(r"^https?://", "", base_url(), flags=re.I).lower()
    path: str = re.sub(r"^https?://", "", text, flags=re.I)
    if not path.lower().startswith(base + "/"):
        return None
    key: str = re.split(r"[/?#]", path[len(base) + 1 :])[0]
    return key if KEY_PATTERN.fullmatch(key) else None


async def fetch_json(session: aiohttp.ClientSession, url: str) -> dict[str, Any]:
    """
    :param session:
    :param url: an url of UptimeRobot's API
    :return: the response
    :raises StatusPageError: if the request failed
    """

    try:
        async with session.get(url) as response:
            try:
                data: Any = await response.json(content_type=None)
            except ValueError:
                data = None
            if response.status == 404:
                raise StatusPageError("status page not found")
            if response.status != 200 or not isinstance(data, dict) or data.get("status") != "ok":
                error: str = data.get("error") if isinstance(data, dict) and isinstance(data.get("error"), str) else f"HTTP status {response.status}"
                raise StatusPageError(error)
            return data
    except TimeoutError as err:
        raise StatusPageError(f"no response within {FETCH_TIMEOUT_SECONDS}s") from err
    except aiohttp.ClientError as err:
        raise StatusPageError(f"connection failed ({type(err).__name__})") from err


def new_session() -> aiohttp.ClientSession:
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS), headers={"User-Agent": USER_AGENT})


async def fetch_monitors(key: str) -> list[Monitor]:
    """
    Fetch the monitors of a status page, of all pages of the API
    :param key: the status page's key
    :return: the monitors as listed by UptimeRobot's API
    :raises StatusPageError: if the status page couldn't be fetched
    """

    monitors: list[Monitor] = []
    async with new_session() as session:
        page: int = 1
        pages: int = 1
        while page <= pages:
            data: dict[str, Any] = await fetch_json(session, f"{base_url()}/api/getMonitorList/{key}?page={page}")
            monitors += [monitor for monitor in data.get("data") or [] if isinstance(monitor, dict) and "monitorId" in monitor]
            psp: dict[str, Any] = data.get("psp") or {}
            try:
                pages = min(math.ceil(int(psp.get("totalMonitors", 0)) / max(int(psp.get("perPage", 30)), 1)), MAX_PAGES)
            except (TypeError, ValueError):
                pages = 1
            page += 1
    # the same monitor is listed twice if one has been added while reading the pages
    return list({str(monitor["monitorId"]): monitor for monitor in monitors}.values())


async def fetch_monitor(key: str, monitor_id: str) -> dict[str, Any] | None:
    """
    Fetch a monitor's details: the status page's title and the monitor's latest events
    :param key: the status page's key
    :param monitor_id:
    :return: the response, None if it couldn't be fetched
    """

    try:
        async with new_session() as session:
            return await fetch_json(session, f"{base_url()}/api/getMonitor/{key}?m={monitor_id}")
    except StatusPageError as err:
        logger.info(f"Could not fetch monitor {monitor_id} of status page {key}: {err}")
        return None


async def fetch_title(key: str, monitors: list[Monitor]) -> str | None:
    """
    The title of a status page, which only the details of its monitors include
    :param key: the status page's key
    :param monitors: its monitors
    :return: the title, None if it's unknown
    """

    if not monitors:
        return None
    details: dict[str, Any] | None = await fetch_monitor(key, str(monitors[0]["monitorId"]))
    return clean(details.get("title")) if details else None


def clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def outage_details(details: dict[str, Any] | None) -> tuple[str, float | None]:
    """
    Reason and start of a monitor's current outage
    :param details: the monitor's details, as returned by fetch_monitor
    :return: the reason, e.g. "503 Service Unavailable" or "Port closed", empty if unknown, and the time the outage
    started, timestamp
    """

    logs: list[dict[str, Any]] = ((details or {}).get("monitor") or {}).get("logs") or []
    for entry in logs:
        if entry.get("class") != "danger":
            continue
        reason: dict[str, Any] = entry.get("reason") or {}
        code: str = clean(reason.get("code"))
        text: str = clean((reason.get("detail") or {}).get("short"))
        if re.fullmatch(r"\d{3}", code) and code not in text:
            text = f"{code} {text}".strip()
        try:
            started: float | None = float(entry["time"])
        except (KeyError, TypeError, ValueError):
            started = None
        return text, started
    return "", None


def last_downtime(monitor: Monitor) -> float | None:
    """
    :param monitor: a monitor as listed by UptimeRobot's API
    :return: the time its last downtime started, timestamp
    """

    try:
        date: str = monitor["lastDowntime"]["date"]
        return datetime.datetime.strptime(date, "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.UTC).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


# --- formatting


def color(text: str, hex_color: str) -> str:
    return f'<font color="{hex_color}" data-mx-color="{hex_color}">{text}</font>'


def link(text: str, url: str) -> str:
    return f'<a href="{html.escape(url)}">{html.escape(text)}</a>'


def ratio_color(ratio: float) -> str:
    """Colour of an uptime ratio, as on UptimeRobot's status pages"""

    if ratio >= 100:
        return UP_COLOR
    if ratio >= 99:
        return UP_PARTIAL_COLOR
    if ratio >= 95:
        return WARNING_COLOR
    return DOWN_COLOR


def format_duration(seconds: float) -> str:
    """Duration in UptimeRobot's style, e.g. "18 h, 12 min" or "5 min" """

    minutes: int = int(seconds // 60)
    if minutes < 1:
        return "less than a minute"
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    parts: list[str] = [f"{days} d"] if days else []
    if hours or days:
        parts.append(f"{hours} h")
    parts.append(f"{minutes} min")
    return ", ".join(parts)


def format_time(timestamp: float) -> str:
    moment: datetime.datetime = datetime.datetime.fromtimestamp(timestamp)
    return moment.strftime("%H:%M") if moment.date() == datetime.date.today() else moment.strftime("%Y-%m-%d %H:%M")


def status_counts(monitors: list[Monitor]) -> tuple[int, int, int]:
    """
    :return: the number of monitors which are up, down and paused or not monitored
    """

    up: int = sum(monitor.get("statusClass") == "success" for monitor in monitors)
    down: int = sum(monitor.get("statusClass") == "danger" for monitor in monitors)
    return up, down, len(monitors) - up - down


def overall_status(monitors: list[Monitor]) -> str:
    """
    The overall status of a status page, as on top of UptimeRobot's status pages
    :param monitors: the status page's monitors
    :return: e.g. "● All systems Operational", HTML
    """

    up, down, paused = status_counts(monitors)
    if not monitors or paused == len(monitors):
        return f"{color(DOT, GREY_COLOR)} All systems {color('Not monitored', GREY_COLOR)}"
    if not down:
        return f"{color(DOT, UP_COLOR)} All systems <b>{color('Operational', UP_COLOR)}</b>"
    if not up and not paused:
        return f"{color(DOT, DOWN_COLOR)} All systems <b>{color('Down', DOWN_COLOR)}</b>"
    return f"{color(DOT, WARNING_COLOR)} <b>{color('Some systems down', WARNING_COLOR)}</b>"


def uptime_bars(monitor: Monitor, days: int) -> str:
    """
    The monitor's uptime of the last days as coloured bars, like the bars of UptimeRobot's status pages
    :param monitor: a monitor as listed by UptimeRobot's API
    :param days: number of days shown
    :return: the bars, HTML, empty if the status page doesn't list daily ratios
    """

    ratios: list[dict[str, Any]] = [entry for entry in monitor.get("dailyRatios") or [] if isinstance(entry, dict)][-days:]
    created: datetime.date | None = None
    try:
        created = datetime.datetime.strptime(str(monitor.get("createdAt")), "%Y-%m-%d %H:%M:%S").date()
    except ValueError:
        pass

    colors: list[str] = []
    for entry in ratios:
        try:
            day: datetime.date | None = datetime.date.fromisoformat(str(entry.get("date")))
            ratio: float = float(entry.get("ratio"))
        except (TypeError, ValueError):
            colors.append(GREY_COLOR)
            continue
        if entry.get("label") == "black" or (created and day and day < created - datetime.timedelta(days=1)):
            colors.append(GREY_COLOR)
        else:
            colors.append(ratio_color(ratio))

    # consecutive bars of the same colour share a tag, which keeps the message short
    runs: list[tuple[str, int]] = []
    for hex_color in colors:
        if runs and runs[-1][0] == hex_color:
            runs[-1] = (hex_color, runs[-1][1] + 1)
        else:
            runs.append((hex_color, 1))
    return "".join(color(BAR * count, hex_color) for hex_color, count in runs)


def monitor_line(monitor: Monitor) -> str:
    """
    A monitor's name, uptime and status, as in the list of UptimeRobot's status pages
    :param monitor: a monitor as listed by UptimeRobot's API
    :return: the line, HTML
    """

    status: str = monitor.get("statusClass") or ""
    if status == "success":
        state: str = f"{color(DOT, UP_COLOR)} <b>{html.escape(clean(monitor.get('name')))}</b>"
        label: str = color("Operational", UP_COLOR)
    elif status == "danger":
        state = f"{color(DOT, DOWN_COLOR)} <b>{html.escape(clean(monitor.get('name')))}</b>"
        label = color("Down", DOWN_COLOR)
        if since := last_downtime(monitor):
            label += f" for {format_duration(time.time() - since)}"
    else:
        state = f"{color(DOT, GREY_COLOR)} <b>{html.escape(clean(monitor.get('name')))}</b>"
        label = color("Paused" if status == "paused" else "Not monitored", GREY_COLOR)

    parts: list[str] = [state]
    try:
        ratio: float = float((monitor.get("ratio") or {}).get("ratio"))
        parts.append(color(f"{ratio:.3f}%", ratio_color(ratio)))
    except (TypeError, ValueError):
        pass
    parts.append(label)
    return " · ".join(parts)


def compose_overview(key: str, title: str | None, monitors: list[Monitor], dashboard: Dashboard | None = None) -> str:
    """
    The status of a status page's monitors, styled like UptimeRobot's status pages: the overall status, each monitor's
    status and uptime, and its uptime of the last days as bars. If the status page has several groups of monitors, they're
    listed by group. Bars are left out of long lists, monitors at the end of very long ones
    :param key: the status page's key
    :param title: its title
    :param monitors: its monitors
    :param dashboard: the room's settings of the status page, if it is monitored
    :return: the message, HTML
    """

    days: int = max(int(settings.bar_days), 0)
    header: list[str] = [f"<b>{link(title or 'UptimeRobot status page', page_url(key))}</b>", overall_status(monitors)]
    up, down, paused = status_counts(monitors)
    footer: list[str] = [f"Up: {up} · Down: {down} · Paused: {paused}"]
    if days and monitors:
        footer.append(f"last {days} days")
    if dashboard and dashboard.get("downtime"):
        footer.append(f"outages aren't posted {dashboard['downtime'].replace('-', '–')}")
    if dashboard and dashboard.get("error"):
        footer.append(f"⚠️ the last check failed: {html.escape(dashboard['error'])}")
    grouped: bool = len({monitor.get("groupName") for monitor in monitors}) > 1

    def compose(shown: list[Monitor], bars: bool) -> str:
        lines: list[str] = list(header)
        group: Any = None
        for monitor in shown:
            if grouped and monitor.get("groupName") != group:
                group = monitor.get("groupName")
                lines.append(f"<b>{html.escape(clean(group))}</b>")
            lines.append(monitor_line(monitor))
            if bars and (monitor_bars := uptime_bars(monitor, days)):
                lines.append(monitor_bars)
        if hidden := len(monitors) - len(shown):
            lines.append(f"<i>{hidden} more monitor{'s' if hidden != 1 else ''} not shown</i>")
        lines.append(f"<i>{' · '.join(footer)}</i>")
        return "<br>\n".join(lines)

    message: str = compose(monitors, bool(days))
    if len(message) > MAX_MESSAGE_LENGTH:
        message = compose(monitors, False)
    shown: list[Monitor] = list(monitors)
    while len(message) > MAX_MESSAGE_LENGTH and shown:
        shown = shown[: len(shown) * 3 // 4]
        message = compose(shown, False)
    return message


def compose_changes(key: str, title: str | None, changes: list[str], monitors: list[Monitor]) -> str:
    """
    A message about outages and recoveries of a status page's monitors, and monitors added to or removed from it
    :param key: the status page's key
    :param title: its title
    :param changes: a line per change, HTML
    :param monitors: the status page's monitors, for its overall status
    :return: the message, HTML
    """

    lines: list[str] = [f"<b>{link(title or 'UptimeRobot status page', page_url(key))}</b>"] + changes + [f"<i>{overall_status(monitors)}</i>"]
    message: str = "<br>\n".join(lines)
    if len(message) > MAX_MESSAGE_LENGTH:
        message = "<br>\n".join(lines[:1] + changes[:50] + [f"<i>{len(changes) - 50} more changes not shown</i>"] + lines[-1:])
    return message


def outage_line(name: str, reason: str, started: float | None) -> str:
    line: str = f"{color(DOT, DOWN_COLOR)} <b>{html.escape(name)}</b> is <b>{color('Down', DOWN_COLOR)}</b>"
    if reason:
        line += f" · {html.escape(reason)}"
    if started:
        line += f" · since {format_time(started)}"
    return line


def recovery_line(name: str, down_since: float | None) -> str:
    line: str = f"{color(DOT, UP_COLOR)} <b>{html.escape(name)}</b> is <b>{color('Up', UP_COLOR)}</b> again"
    if down_since:
        line += f" · down for {format_duration(time.time() - down_since)}"
    return line


def added_line(name: str) -> str:
    return f"➕ <b>{html.escape(name)}</b> added"


def removed_line(name: str) -> str:
    return f"➖ <b>{html.escape(name)}</b> removed"


# --- downtimes


def parse_downtime(text: str) -> str | None:
    """
    :param text: a daily downtime, e.g. 5:15-5:30 or 23:30-01:00
    :return: the downtime as HH:MM-HH:MM, None if the text isn't one
    """

    match = DOWNTIME_PATTERN.fullmatch(text.strip())
    if not match:
        return None
    start_hour, start_minute, end_hour, end_minute = (int(part) for part in match.groups())
    if start_hour > 23 or end_hour > 23 or start_minute > 59 or end_minute > 59 or (start_hour, start_minute) == (end_hour, end_minute):
        return None
    return f"{start_hour:02d}:{start_minute:02d}-{end_hour:02d}:{end_minute:02d}"


def in_downtime(downtime: str | None, now: datetime.datetime | None = None) -> bool:
    """
    :param downtime: a daily downtime as HH:MM-HH:MM, in the bot's time zone, may extend past midnight
    :param now: the time to check, now if None
    :return: True if the time is within the downtime: from its start, until before its end
    """

    if not downtime:
        return False
    start, end = downtime.split("-")
    current: str = (now or datetime.datetime.now()).strftime("%H:%M")
    if start < end:
        return start <= current < end
    return current >= start or current < end


# --- data


async def read_dashboards(ctx: Context) -> dict[str, dict[str, Dashboard]]:
    """
    :return: the monitored status pages by room id and key
    """

    return await ctx.data.get("dashboards") or {}


def monitor_states(monitors: list[Monitor], previous: dict[str, dict[str, Any]] | None = None) -> dict[str, dict[str, Any]]:
    """
    States of a status page's monitors as stored: the status, when an outage started and whether it has been posted
    :param monitors: the monitors as listed by UptimeRobot's API
    :param previous: the states stored before, None when the status page is added: its current outages count as posted
    :return: the states by monitor id
    """

    states: dict[str, dict[str, Any]] = {}
    for monitor in monitors:
        monitor_id: str = str(monitor["monitorId"])
        status: str = monitor.get("statusClass") or ""
        state: dict[str, Any] = {"name": clean(monitor.get("name")), "status": status, "down_since": None, "announced": False}
        old: dict[str, Any] | None = (previous or {}).get(monitor_id)
        if status == "danger":
            if old and old.get("status") == "danger":
                state["down_since"], state["announced"] = old.get("down_since"), old.get("announced", False)
            else:
                state["down_since"], state["announced"] = last_downtime(monitor) or time.time(), previous is None
        states[monitor_id] = state
    return states


def resolve(room_dashboards: dict[str, Dashboard], text: str) -> str | None:
    """
    :param room_dashboards: the room's status pages
    :param text: a status page's number in uptime_list, its url or key
    :return: the key of the room's status page, None if the room doesn't monitor it
    """

    keys: list[str] = list(room_dashboards)
    if text.isdigit() and 1 <= int(text) <= len(keys):
        return keys[int(text) - 1]
    key: str | None = parse_key(text)
    return key if key in room_dashboards else None


def name(dashboard: Dashboard) -> str:
    return dashboard.get("title") or page_url(dashboard["key"])


@plugin.on_room_upgrade
async def migrate_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """Move the status pages of an upgraded room to its replacement"""

    dashboards: dict[str, dict[str, Dashboard]] = await read_dashboards(ctx)
    if old_room_id in dashboards:
        moved: dict[str, Dashboard] = dashboards.pop(old_room_id)
        dashboards[new_room_id] = moved | dashboards.get(new_room_id, {})
        await ctx.data.set("dashboards", dashboards)
    return []


# --- commands


async def reply(ctx: CommandContext, message: str):
    """
    Reply to a command with a notice
    :param message: the reply, HTML
    """

    await ctx.reply(message, markdown=False, link_previews=False)


@plugin.command()
async def uptime(ctx: CommandContext, *args: str):
    """
    `uptime [number or url]` - post the status of the room's (or any) UptimeRobot status pages

    Post the status of the room's status pages, of one of them, or of any status page given by its url
    """

    room_dashboards: dict[str, Dashboard] = (await read_dashboards(ctx)).get(ctx.room.id, {})
    if len(args) > 1:
        await reply(ctx, "Usage: <code>uptime [number or url]</code>")
        return
    if args:
        key: str | None = resolve(room_dashboards, args[0]) or parse_key(args[0])
        if not key:
            await reply(ctx, f"{html.escape(args[0])} is not a status page on {html.escape(base_url())}.")
            return
        keys: list[str] = [key]
    else:
        keys = list(room_dashboards)
    if not keys:
        await reply(ctx, "This room doesn't monitor any status pages. Moderators can add one with <code>uptime_add &lt;url&gt;</code>.")
        return

    results = await asyncio.gather(*(fetch_monitors(key) for key in keys), return_exceptions=True)
    messages: list[str] = []
    for key, result in zip(keys, results):
        dashboard: Dashboard | None = room_dashboards.get(key)
        prefix: str = f"{list(room_dashboards).index(key) + 1}. " if dashboard and len(room_dashboards) > 1 else ""
        if isinstance(result, StatusPageError):
            title: str | None = dashboard.get("title") if dashboard else None
            messages.append(f"{prefix}Could not fetch {link(title or page_url(key), page_url(key))}: {html.escape(str(result))}")
        elif isinstance(result, BaseException):
            raise result
        else:
            title = dashboard.get("title") if dashboard else await fetch_title(key, result)
            messages.append(prefix + compose_overview(key, title, result, dashboard))
    # one message per status page, which keeps each of them below the size limit of events
    for message in messages:
        await reply(ctx, message)


# --- timer


@plugin.command()
async def uptime_list(ctx: CommandContext):
    """
    List the UptimeRobot status pages this room monitors

    List the room's status pages, numbered for uptime_remove and uptime_downtime, with their downtimes and the result
    of their last check
    """

    room_dashboards: dict[str, Dashboard] = (await read_dashboards(ctx)).get(ctx.room.id, {})
    if not room_dashboards:
        await reply(ctx, "This room doesn't monitor any status pages. Moderators can add one with <code>uptime_add &lt;url&gt;</code>.")
        return

    lines: list[str] = [f"<b>Status pages of this room</b> (checked {interval_text()})"]
    for number, dashboard in enumerate(room_dashboards.values(), start=1):
        count: int = len(dashboard.get("monitors") or {})
        line: str = f"{number}. {link(name(dashboard), page_url(dashboard['key']))} · {count} monitor{'s' if count != 1 else ''}"
        if dashboard.get("downtime"):
            line += f" · outages aren't posted {dashboard['downtime'].replace('-', '–')}"
        if dashboard.get("error"):
            line += f" · ⚠️ {html.escape(dashboard['error'])}"
        lines.append(line)
    await reply(ctx, "<br>\n".join(lines))


@plugin.command(power_level=lambda config: config.power_level)
async def uptime_add(ctx: CommandContext, *args: str):
    """
    `uptime_add <url>` - post outages and recoveries of an UptimeRobot status page here

    Monitor a status page in the room and post its status. Its current outages are taken as known, only later outages
    and recoveries are posted by check_dashboards
    """

    if len(args) != 1:
        await reply(ctx, f"Usage: <code>uptime_add &lt;url&gt;</code>, e.g. <code>uptime_add {base_url()}/5pxvyX9TDZ</code>")
        return
    key: str | None = parse_key(args[0])
    if not key:
        await reply(ctx, f"{html.escape(args[0])} is not a status page on {html.escape(base_url())}.")
        return

    room_id: str = ctx.room.id
    dashboards: dict[str, dict[str, Dashboard]] = await read_dashboards(ctx)
    room_dashboards: dict[str, Dashboard] = dashboards.get(room_id, {})
    if key in room_dashboards:
        await reply(ctx, f"This room monitors {html.escape(name(room_dashboards[key]))} already.")
        return
    if len(room_dashboards) >= int(settings.max_dashboards):
        await reply(ctx, f"This room monitors {len(room_dashboards)} status pages, the maximum. Remove one first.")
        return
    if sum(len(others) for others in dashboards.values()) >= int(settings.max_dashboards_total):
        await reply(ctx, "The bot checks as many status pages as it may already (max_dashboards_total).")
        return

    try:
        monitors: list[Monitor] = await fetch_monitors(key)
    except StatusPageError as err:
        await reply(ctx, f"Could not add {html.escape(page_url(key))}: {html.escape(str(err))}")
        return

    dashboard: Dashboard = {
        "key": key,
        "title": await fetch_title(key, monitors),
        "added_by": ctx.event.sender,
        "added": time.time(),
        "downtime": None,
        "error": None,
        "monitors": monitor_states(monitors),
    }
    dashboards.setdefault(room_id, {})[key] = dashboard
    await ctx.data.set("dashboards", dashboards)

    count: int = len(monitors)
    message: str = (
        f"Monitoring <b>{html.escape(name(dashboard))}</b> ({count} monitor{'s' if count != 1 else ''}). Outages and recoveries will be posted here.<br>\n<br>\n"
        + compose_overview(key, dashboard["title"], monitors, dashboard)
    )
    await reply(ctx, message)


@plugin.command(power_level=lambda config: config.power_level)
async def uptime_remove(ctx: CommandContext, *args: str):
    """
    `uptime_remove <number or url>` - stop monitoring a status page

    Stop monitoring a status page, given by its number in uptime_list, its url or key
    """

    if len(args) != 1:
        await reply(ctx, "Usage: <code>uptime_remove &lt;number or url&gt;</code>, see <code>uptime_list</code> for the numbers")
        return
    dashboards: dict[str, dict[str, Dashboard]] = await read_dashboards(ctx)
    room_dashboards: dict[str, Dashboard] = dashboards.get(ctx.room.id, {})
    key: str | None = resolve(room_dashboards, args[0])
    if not key:
        await reply(ctx, f"This room doesn't monitor {html.escape(args[0])}.")
        return

    dashboard: Dashboard = room_dashboards.pop(key)
    if not room_dashboards:
        del dashboards[ctx.room.id]
    await ctx.data.set("dashboards", dashboards)
    await reply(ctx, f"Stopped monitoring {html.escape(name(dashboard))}.")


@plugin.command(power_level=lambda config: config.power_level)
async def uptime_downtime(ctx: CommandContext, *args: str):
    """
    `uptime_downtime [number or url] <HH:MM-HH:MM|off>` - don't post outages during a daily downtime

    Set or remove a status page's daily downtime, in which outages aren't posted. Outages lasting beyond it are posted
    when it ends. The status page may be left out if the room monitors only one
    """

    usage: str = "Usage: <code>uptime_downtime [number or url] &lt;HH:MM-HH:MM|off&gt;</code>, e.g. <code>uptime_downtime 1 05:15-05:30</code>"
    dashboards: dict[str, dict[str, Dashboard]] = await read_dashboards(ctx)
    room_dashboards: dict[str, Dashboard] = dashboards.get(ctx.room.id, {})
    args: list[str] = list(args)
    if len(args) == 1 and len(room_dashboards) == 1:
        args = ["1"] + args
    if len(args) != 2:
        await reply(ctx, usage)
        return

    key: str | None = resolve(room_dashboards, args[0])
    if not key:
        await reply(ctx, f"This room doesn't monitor {html.escape(args[0])}.")
        return
    dashboard: Dashboard = room_dashboards[key]
    if args[1].lower() in ("off", "none", "-"):
        dashboard["downtime"] = None
        await ctx.data.set("dashboards", dashboards)
        await reply(ctx, f"Removed the downtime of {html.escape(name(dashboard))}, all outages will be posted.")
        return

    downtime: str | None = parse_downtime(args[1])
    if not downtime:
        await reply(ctx, usage)
        return
    dashboard["downtime"] = downtime
    await ctx.data.set("dashboards", dashboards)
    start, end = downtime.split("-")
    await reply(
        ctx,
        f"Outages of {html.escape(name(dashboard))} starting between {start} and {end} won't be posted, unless they last beyond {end}.",
    )


@plugin.every(lambda config: datetime.timedelta(minutes=check_interval(config)))
async def check_dashboards(ctx: TimerContext):
    """
    Fetch the monitored status pages and post outages, recoveries and monitors added to or removed from them to the rooms
    monitoring them. Each status page is fetched once, also if several rooms monitor it. Outages starting in a status
    page's downtime are posted when it ends, if they last that long, their recoveries only if the outage has been posted
    """

    dashboards: dict[str, dict[str, Dashboard]] = await read_dashboards(ctx)
    # rooms the bot has left keep their status pages, e.g. if it's invited again, but aren't checked
    subscriptions: list[tuple[str, Dashboard]] = [
        (room_id, dashboard) for room_id, room_dashboards in dashboards.items() if ctx.bot.is_in_room(room_id) for dashboard in room_dashboards.values()
    ]
    if not subscriptions:
        return

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_FETCHES)

    async def fetch(key: str) -> list[Monitor] | StatusPageError:
        async with semaphore:
            try:
                return await fetch_monitors(key)
            except StatusPageError as err:
                return err

    keys: list[str] = list(dict.fromkeys(dashboard["key"] for _, dashboard in subscriptions))
    by_key = dict(zip(keys, await asyncio.gather(*(fetch(key) for key in keys))))
    # details of monitors which went down, fetched once per check
    details: dict[tuple[str, str], dict[str, Any] | None] = {}

    for room_id, dashboard in subscriptions:
        key: str = dashboard["key"]
        result = by_key[key]
        if isinstance(result, StatusPageError):
            if dashboard.get("error") != str(result):
                ctx.log.warning(f"Could not check status page {key} for {room_id}: {result}")
            dashboard["error"] = str(result)
            continue
        dashboard["error"] = None

        previous: dict[str, dict[str, Any]] = dashboard.get("monitors") or {}
        states: dict[str, dict[str, Any]] = monitor_states(result, previous)
        quiet: bool = in_downtime(dashboard.get("downtime"))
        changes: list[str] = []
        for monitor_id, state in states.items():
            old: dict[str, Any] = previous.get(monitor_id) or {}
            if monitor_id not in previous:
                changes.append(added_line(state["name"]))
            if state["status"] == "danger" and not state["announced"] and not quiet:
                if (key, monitor_id) not in details:
                    details[key, monitor_id] = await fetch_monitor(key, monitor_id)
                reason, started = outage_details(details[key, monitor_id])
                if started:
                    state["down_since"] = started
                if title := clean((details[key, monitor_id] or {}).get("title")):
                    dashboard["title"] = title
                state["announced"] = True
                changes.append(outage_line(state["name"], reason, state["down_since"]))
            elif state["status"] == "success" and old.get("status") == "danger" and old.get("announced"):
                changes.append(recovery_line(state["name"], old.get("down_since")))

        for monitor_id, old in previous.items():
            if monitor_id in states:
                continue
            if old.get("missing"):
                changes.append(removed_line(old.get("name") or monitor_id))
            else:
                # posted if the next check doesn't find it either: a monitor may be missing from a single response, e.g. if
                # the list changes while its pages are read
                states[monitor_id] = old | {"missing": True}

        if changes:
            message: str = compose_changes(key, dashboard.get("title"), changes, result)
            try:
                await ctx.send(room_id, message, markdown=False, link_previews=False)
            except MatrixRequestError as err:
                ctx.log.warning(f"Could not post the changes of status page {key} to {room_id}: {err}")
                # the states stay unchanged, so the changes are posted with the next check
                dashboard["error"] = "the latest changes couldn't be posted"
                continue
        dashboard["monitors"] = states

    await ctx.data.set("dashboards", dashboards)
