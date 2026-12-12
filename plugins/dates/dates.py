import calendar
import html
import random
import re
from dataclasses import dataclass, field
from urllib.parse import quote

from nio import AsyncClient, RoomMessageText

from core.plugin import Plugin
import datetime
from shlex import split
import logging
from dateparser.date import DateDataParser

logger = logging.getLogger(__name__)
plugin = Plugin("dates", "General", "Stores dates and birthdays, posts reminders")

celebratory_emoji: list[str] = [
    "🎉",
    "🎈",
    "🍺",
    "🎂",
    "🍾",
    "🍻",
    "🥂",
    "🍸",
    "🎊",
    "🧁",
    "🥳",
    "🎇",
    "🎆",
    "🍰",
    "🍹",
    "🍷",
    "👯",
    "🎁",
    "💐",
]


# the chat effects Element (Web and Desktop) implements: a message of its type, or containing its emoji, shows the effect
# to everyone who has the room open (https://github.com/element-hq/element-web/blob/develop/apps/web/src/effects/index.ts).
# Other clients show the emoji.
CHAT_EFFECTS: dict[str, str] = {
    "nic.custom.confetti": "🎉",
    "nic.custom.fireworks": "🎆",
    "io.element.effect.rainfall": "🌧️",
    "io.element.effect.snowfall": "❄️",
    "io.element.effects.space_invaders": "👾",
    "io.element.effect.hearts": "💝",
}

# version of the stored data, see README.md ("Storage")
STORAGE_VERSION: int = 2
# year of the dates of yearly entries without a known year: a leap year, so that February 29 is a valid date
NO_YEAR: int = 2000
# how dates can recur
REPEATS: list[str] = ["yearly", "monthly", "weekly"]
# options of date_add and date_edit: how a date recurs, "once" for a single date. Phones often replace -- with a dash
OPTION: re.Pattern = re.compile(r"^(?:--|—|–)(yearly|monthly|weekly|once)$")
# where yearly entries on February 29 occur in other years, by the value of the configuration item leap_day
LEAP_DAY_OPTIONS: dict[str, tuple[int, int] | None] = {"february_28": (2, 28), "march_1": (3, 1), "leap_years_only": None}

DATE_EMOJI: str = "📅"
REPEAT_EMOJI: str = "🔁"
BIRTHDAY_EMOJI: str = "🎂"
REMINDER_EMOJI: str = "⏰"
NOW_EMOJI: str = "🔔"
# past dates, like the paused monitors of the uptimerobot plugin
GREY_COLOR: str = "#687790"
MONTHS: list[str] = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]

# time of the last chat effect posted for a birthday, by room
last_tada: dict[str, datetime.datetime] = {}


def setup():
    plugin.add_command("date", date, "Display the next upcoming date and birthday, or a specific date")
    plugin.add_command("date_add", date_add, "Add a date or birthday, optionally recurring yearly, monthly or weekly")
    plugin.add_command("date_del", date_del, "Delete a date or birthday")
    plugin.add_command("date_edit", date_edit, "Change a date or birthday")
    plugin.add_command("date_list", date_list, "Display a list of all dates and birthdays")
    plugin.add_command("date_next", date_next, "Display the next upcoming date and birthday")
    plugin.add_command("date_show", date_show, "Display a specific date or birthday")
    plugin.add_config("reminder_time", default_value="08:00")
    plugin.add_config("leap_day", default_value="february_28")
    plugin.add_config("power_level", default_value=50)
    plugin.add_config("celebration_interval", default_value=60)
    plugin.add_timer(day_start, frequency="daily")
    plugin.add_room_upgrade_handler(migrate_room)
    # log invalid values once, when loading the plugin
    reminder_time(warn=True)
    leap_day(warn=True)


def reminder_time(warn: bool = False) -> datetime.time:
    """
    :param warn: whether to log an invalid value
    :return: the time of day of the reminders at the start of the day, from the configuration item reminder_time
    """

    value = plugin.read_config("reminder_time")
    if isinstance(value, int):
        # YAML 1.1 reads unquoted times without a leading zero, like 18:30, as numbers in base 60
        value = f"{value // 60}:{value % 60:02d}"
    try:
        return datetime.datetime.strptime(str(value), "%H:%M").time()
    except ValueError:
        if warn:
            logger.warning(f"dates: invalid reminder_time {value!r}, using 08:00")
        return datetime.time(8)


def leap_day(warn: bool = False) -> tuple[int, int] | None:
    """
    :param warn: whether to log an invalid value
    :return: month and day yearly entries on February 29 occur on in years without one, None if they don't occur in them
    """

    value = plugin.read_config("leap_day")
    if value not in LEAP_DAY_OPTIONS:
        if warn:
            logger.warning(f"dates: invalid leap_day {value!r}, using february_28 (valid: {', '.join(LEAP_DAY_OPTIONS)})")
        value = "february_28"
    return LEAP_DAY_OPTIONS[value]


@dataclass
class Entry:
    """
    A date or birthday of a room.
    :param room: the room's id
    :param key: the name of a date, the user id of a birthday person
    :param date: a datetime with time zone for dates with a time of day, a date otherwise. Birthdays have no time of day.
                 The date of a recurring date is its first occurrence.
    :param kind: "dates" or "birthdays", the section of the room's data the entry is stored in
    :param repeat: how a date recurs: "yearly", "monthly" or "weekly", None for single dates. Birthdays recur yearly.
    :param year_known: False for yearly entries added without a year, their date is in the year NO_YEAR
    :param description: the description of a date
    :param added_by: the user id of the user who added the entry
    :param added: when the entry was added
    """

    room: str
    key: str
    date: datetime.date | datetime.datetime
    kind: str = "dates"
    repeat: str | None = None
    year_known: bool = True
    description: str = ""
    added_by: str | None = None
    added: datetime.datetime | None = field(default=None, compare=False)

    @property
    def birthday(self) -> bool:
        return self.kind == "birthdays"

    @property
    def has_time(self) -> bool:
        return isinstance(self.date, datetime.datetime)

    def occurrence(self, from_day: datetime.date | None = None) -> datetime.date | datetime.datetime:
        """
        :param from_day: the first day to look at, today by default
        :return: the date of a single date, or the first occurrence of a recurring one on or after from_day, in local time:
                 today's if it's today, even if its time has passed. Recurring dates don't occur before their first date,
                 monthly ones on days a month doesn't have occur on its last day, yearly ones on February 29 as configured
                 with leap_day.
        """

        if not self.repeat:
            return self.date.astimezone() if self.has_time else self.date
        from_day = from_day or datetime.date.today()
        # recurring dates with a time of day recur at the same local time
        local: datetime.date | datetime.datetime = self.date.astimezone().replace(tzinfo=None) if self.has_time else self.date
        first: datetime.date = day_of(local)
        if self.year_known and first >= from_day:
            day: datetime.date = first
        elif self.repeat == "weekly":
            day = from_day + datetime.timedelta(days=(first.weekday() - from_day.weekday()) % 7)
        elif self.repeat == "monthly":
            year, month = from_day.year, from_day.month
            while (day := datetime.date(year, month, min(first.day, calendar.monthrange(year, month)[1]))) < from_day:
                year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        else:
            day = self.yearly_day(first, from_day)
        if isinstance(local, datetime.datetime):
            return datetime.datetime.combine(day, local.time()).astimezone()
        return day

    @staticmethod
    def yearly_day(first: datetime.date, from_day: datetime.date) -> datetime.date:
        """
        :return: the first day on or after from_day with the month and day of first, February 29 as configured with leap_day
        """

        for year in range(from_day.year, from_day.year + 9):
            month_and_day: tuple[int, int] | None = (first.month, first.day)
            if month_and_day == (2, 29) and not calendar.isleap(year):
                month_and_day = leap_day()
                if month_and_day is None:
                    continue
            day: datetime.date = datetime.date(year, *month_and_day)
            if day >= from_day:
                return day
        raise ValueError(f"{first} has no next occurrence")

    def upcoming(self) -> datetime.date | datetime.datetime:
        """
        :return: the occurrence to show: the next one of a recurring date whose time has passed today, occurrence() otherwise
        """

        occurrence: datetime.date | datetime.datetime = self.occurrence()
        if self.repeat and isinstance(occurrence, datetime.datetime) and occurrence < now():
            return self.occurrence(datetime.date.today() + datetime.timedelta(days=1))
        return occurrence

    def is_today(self) -> bool:
        return day_of(self.occurrence()) == datetime.date.today()

    def is_past(self) -> bool:
        """
        :return: True for single dates which have passed. Recurring dates are never past, they recur
        """

        if self.repeat:
            return False
        if self.has_time:
            return self.occurrence() < now()
        return day_of(self.occurrence()) < datetime.date.today()

    def is_soon(self) -> bool:
        """
        :return: True for entries of today, or within the next 24 hours
        """

        if self.is_past():
            return False
        upcoming: datetime.date | datetime.datetime = self.upcoming()
        if isinstance(upcoming, datetime.datetime):
            return upcoming.date() == datetime.date.today() or upcoming - now() <= datetime.timedelta(days=1)
        return (upcoming - datetime.date.today()).days <= 1

    def sort_key(self) -> datetime.datetime:
        """
        :return: the upcoming occurrence as a datetime with time zone, entries without a time of day at the start of their day
        """

        upcoming: datetime.date | datetime.datetime = self.upcoming()
        if isinstance(upcoming, datetime.datetime):
            return upcoming
        return datetime.datetime.combine(upcoming, datetime.time()).astimezone()

    def years(self, occurrence: datetime.date | datetime.datetime) -> int | None:
        """
        :return: the age of a birthday person, or the anniversary of a yearly date, at an occurrence. None if the year
                 isn't known, or for the first occurrence
        """

        if self.repeat != "yearly" or not self.year_known:
            return None
        years: int = day_of(occurrence).year - day_of(self.date).year
        return years if years > 0 else None

    def to_dict(self) -> dict:
        data: dict = {"date": encode_date(self.date, self.year_known)}
        if self.repeat and not self.birthday:
            data["repeat"] = self.repeat
        if self.description:
            data["description"] = self.description
        if self.added_by:
            data["added_by"] = self.added_by
        if self.added:
            data["added"] = self.added.isoformat(timespec="seconds")
        return data

    @classmethod
    def from_dict(cls, room: str, kind: str, key: str, data: dict) -> "Entry":
        date, year_known = decode_date(data["date"])
        repeat: str | None = "yearly" if kind == "birthdays" else data.get("repeat")
        return cls(
            room,
            key,
            date,
            kind=kind,
            repeat=repeat,
            year_known=year_known,
            description=data.get("description", ""),
            added_by=data.get("added_by"),
            added=datetime.datetime.fromisoformat(data["added"]) if data.get("added") else None,
        )


class StoreDate:
    """
    A date or birthday as stored by versions before STORAGE_VERSION 2, as jsonpickle objects. Only kept so that jsonpickle
    can restore them to be migrated by migrate_stored_dates().
    """

    name: str
    date: datetime.datetime
    mx_room: str
    date_type: str
    description: str
    added_by: str | None
    last_reminded: datetime.datetime | None


def now() -> datetime.datetime:
    """
    :return: the current local time, with time zone
    """

    return datetime.datetime.now().astimezone()


def day_of(date: datetime.date | datetime.datetime) -> datetime.date:
    return date.date() if isinstance(date, datetime.datetime) else date


def encode_date(date: datetime.date | datetime.datetime, year_known: bool = True) -> str:
    """
    :return: a date as stored: "2030-05-25", "--05-25" without a year, or "2030-05-25T14:03:00+02:00" with a time of day
    """

    if isinstance(date, datetime.datetime):
        return date.isoformat(timespec="seconds")
    if not year_known:
        return f"--{date:%m-%d}"
    return date.isoformat()


def decode_date(text: str) -> tuple[datetime.date | datetime.datetime, bool]:
    """
    :return: the date stored as text by encode_date(), and whether its year is known
    """

    if text.startswith("--"):
        month, day = text[2:].split("-")
        return datetime.date(NO_YEAR, int(month), int(day)), False
    if len(text) == 10:
        return datetime.date.fromisoformat(text), True
    return datetime.datetime.fromisoformat(text), True


def parse_date(text: str, prefer_future: bool = True) -> datetime.date | datetime.datetime | None:
    """
    Parse a date as entered by users
    :param text: the date, in any format dateparser understands
    :param prefer_future: whether to choose the next occurrence of dates without a year, e.g. "June 12"
    :return: a date for dates without a time of day, a datetime with time zone otherwise: entered without one in local
             time. None if the text isn't a date.
    """

    settings: dict = {"RETURN_TIME_AS_PERIOD": True}
    if prefer_future:
        settings["PREFER_DATES_FROM"] = "future"
    data = DateDataParser(settings=settings).get_date_data(text)
    parsed: datetime.datetime | None = data.date_obj
    if parsed is None:
        return None
    # dates entered without a time of day ("2030-05-25", "next friday") are parsed as midnight, relative ones ("tomorrow",
    # "in 88 days") at the current time of day
    if data.period != "time" and parsed.time() == datetime.time() and parsed.tzinfo is None:
        return parsed.date()
    return parsed.replace(microsecond=0).astimezone()


def entry_date(text: str, birthday: bool, repeat: str | None) -> tuple[datetime.date | datetime.datetime, bool] | None:
    """
    :return: the date of an entry as entered, and whether its year is known: birthdays have no time of day, yearly entries
             without a time of day only keep their year if it has been given. None if the text isn't a date.
    """

    parsed: datetime.date | datetime.datetime | None = parse_date(text, prefer_future=not (birthday or repeat))
    if parsed is None:
        return None
    if birthday:
        parsed = day_of(parsed)
    if repeat == "yearly" and not isinstance(parsed, datetime.datetime) and str(parsed.year) not in text:
        return parsed.replace(year=NO_YEAR), False
    return parsed, True


def take_options(args: list[str]) -> tuple[list[str], list[str]]:
    """
    :return: the arguments without the options (--yearly, --monthly, --weekly, --once), and the options without their dashes
    """

    options: list[str] = [match.group(1) for arg in args if (match := OPTION.match(arg))]
    return [arg for arg in args if not OPTION.match(arg)], options


def color(text: str, hex_color: str) -> str:
    return f'<font color="{hex_color}" data-mx-color="{hex_color}">{text}</font>'


def plural(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"


def ordinal(number: int) -> str:
    """
    :return: 1st, 2nd, 3rd, 4th, ..., 11th, 12th, 13th, ..., 21st, ...
    """

    suffix: str = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


def localpart(user_id: str) -> str:
    return user_id[1:].split(":")[0]


def day_name(day: datetime.date) -> str:
    """
    :return: "today", "tomorrow", "yesterday" or the date as YYYY-MM-DD
    """

    names: dict[int, str] = {0: "today", 1: "tomorrow", -1: "yesterday"}
    return names.get((day - datetime.date.today()).days, day.isoformat())


def month_day(day: datetime.date) -> str:
    return f"{MONTHS[day.month - 1]} {day.day}"


def stored_date(entry: Entry) -> str:
    """
    :return: the date of an entry as entered: "1968-06-12", "June 12" without a year, "2030-05-25 11:00" with a time of day
    """

    if entry.has_time:
        return f"{entry.date.astimezone():%Y-%m-%d %H:%M}"
    return entry.date.isoformat() if entry.year_known else month_day(entry.date)


def distance(days: int) -> str:
    """
    :param days: number of days, at least 2
    :return: the number of days, months or years, roughly
    """

    if days < 60:
        return plural(days, "day")
    if days < 730:
        return plural(days // 30, "month")
    return plural(days // 365, "year")


def when(entry: Entry, occurrence: datetime.date | datetime.datetime) -> str:
    """
    :return: when an occurrence of an entry is, e.g. "2030-05-25", "today 14:03", for yearly ones without the year "June 12"
    """

    text: str = day_name(day_of(occurrence))
    if entry.repeat == "yearly" and text not in ("today", "tomorrow"):
        text = month_day(day_of(occurrence))
    return f"{text} {occurrence:%H:%M}" if entry.has_time else text


def relative(occurrence: datetime.date | datetime.datetime) -> str:
    """
    :return: how long until or since an occurrence, e.g. "in 12 days", "in 2 h" or "3 years ago", empty if when() says it
             already ("today", "tomorrow" or "yesterday")
    """

    if isinstance(occurrence, datetime.datetime):
        seconds: float = (occurrence - now()).total_seconds()
        if abs(seconds) < 60:
            return "now"
        if abs(seconds) < 3600:
            text: str = f"{round(abs(seconds) / 60)} min"
            return f"in {text}" if seconds > 0 else f"{text} ago"
        if abs(seconds) < 86400:
            text = f"{round(abs(seconds) / 3600)} h"
            return f"in {text}" if seconds > 0 else f"{text} ago"
    days: int = (day_of(occurrence) - datetime.date.today()).days
    if abs(days) < 2:
        return ""
    return f"in {distance(days)}" if days > 0 else f"{distance(-days)} ago"


def years_text(entry: Entry, occurrence: datetime.date | datetime.datetime) -> str:
    """
    :return: the age of a birthday person ("turns 59") or the anniversary of a yearly date ("41st anniversary") at an
             occurrence, empty if it isn't known
    """

    years: int | None = entry.years(occurrence)
    if years is None:
        return ""
    return f"turns {years}" if entry.birthday else f"{ordinal(years)} anniversary"


def entry_name(entry: Entry, names: dict[str, str]) -> str:
    """
    :param names: display names by user id
    :return: the name of a date, the display name of a birthday person
    """

    return (names.get(entry.key) or localpart(entry.key)) if entry.birthday else entry.key


def date_line(entry: Entry, names: dict[str, str]) -> str:
    """
    One line of HTML showing an entry: 📅 **name** · when · how long until it · recurrence · age or anniversary ·
    description. Entries of today or within the next 24 hours are in bold, past ones in grey. Birthdays show the display
    name, not a link, which would notify the birthday person.
    :param names: display names by user id, for birthdays
    """

    upcoming: datetime.date | datetime.datetime = entry.upcoming()
    parts: list[str] = [
        f"<b>{html.escape(entry_name(entry, names))}</b>",
        when(entry, upcoming),
        relative(upcoming),
        "" if entry.birthday else entry.repeat or "",
        years_text(entry, upcoming),
        html.escape(entry.description),
    ]
    emoji: str = BIRTHDAY_EMOJI if entry.birthday else REPEAT_EMOJI if entry.repeat else DATE_EMOJI
    line: str = f"{emoji} " + " · ".join(part for part in parts if part)
    if entry.is_past():
        return color(line, GREY_COLOR)
    if entry.is_soon():
        return f"<b>{line}</b>"
    return line


def summary(entry: Entry, names: dict[str, str]) -> str:
    """
    :return: when an entry is next, for confirmations: "2030-05-25 (in 3 years)", "today (turns 59)"
    """

    upcoming: datetime.date | datetime.datetime = entry.upcoming()
    details: str = ", ".join(part for part in (relative(upcoming), years_text(entry, upcoming)) if part)
    return f"{when(entry, upcoming)}{f' ({details})' if details else ''}"


async def display_names(client: AsyncClient, room_id: str) -> dict[str, str]:
    """
    :return: the display names of the room's members by user id
    """

    response = await client.joined_members(room_id)
    return {member.user_id: member.display_name or localpart(member.user_id) for member in getattr(response, "members", [])}


async def read_rooms() -> dict[str, dict[str, dict[str, dict]]]:
    """
    Read the entries of all rooms, migrating data stored by earlier versions first.
    Changes are stored with store_rooms() right after reading, without awaiting anything else in between, so that changes
    made in the meantime aren't overwritten.
    :return: the rooms' data by room id: {"dates": {name: date}, "birthdays": {user id: birthday}}
    """

    legacy: dict[str, StoreDate] | None = await plugin.read_data("stored_dates")
    if legacy is not None:
        await migrate_stored_dates(legacy)
    data: dict | None = await plugin.read_data("dates")
    return data["rooms"] if data else {}


async def store_rooms(rooms: dict[str, dict[str, dict[str, dict]]]):
    # rooms without entries aren't kept
    rooms = {room_id: {kind: entries for kind, entries in room.items() if entries} for room_id, room in rooms.items()}
    await plugin.store_data("dates", {"version": STORAGE_VERSION, "rooms": {room_id: room for room_id, room in rooms.items() if room}})


async def store_entry(entry: Entry):
    """
    Store an entry, replacing one of the same key
    """

    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms()
    rooms.setdefault(entry.room, {}).setdefault(entry.kind, {})[entry.key] = entry.to_dict()
    await store_rooms(rooms)


def room_entries(rooms: dict[str, dict[str, dict[str, dict]]], room_id: str | None = None) -> list[Entry]:
    """
    :return: the entries of a room, of all rooms without room_id
    """

    return [
        Entry.from_dict(current_room, kind, key, data)
        for current_room, room in rooms.items()
        if room_id is None or current_room == room_id
        for kind, entries in room.items()
        for key, data in entries.items()
    ]


async def find_entry(command, name: str) -> Entry | None:
    """
    :return: the entry of the room a command has been sent to: the birthday of a member given by display name or user id, or
             the date of the given name
    """

    member = await plugin.is_user_in_room(command.client, command.room.room_id, name)
    room: dict[str, dict[str, dict]] = (await read_rooms()).get(command.room.room_id, {})
    for kind, key in (("birthdays", member.user_id if member else None), ("dates", name), ("birthdays", name)):
        if key in room.get(kind, {}):
            return Entry.from_dict(command.room.room_id, kind, key, room[kind][key])
    return None


async def may_change(command, entry: Entry) -> bool:
    """
    Check whether the sender of a command may change or delete an entry: the user who added it, the birthday person and
    users with the configured power level may. Answers the command if not.
    :return: True if the sender may change the entry
    """

    sender: str = command.event.sender
    power_level: int = plugin.read_config("power_level")
    if sender in (entry.added_by, entry.key if entry.birthday else None):
        return True
    if await plugin.get_user_power_level(command.client, command.room, sender) >= power_level:
        return True
    names: dict[str, str] = await display_names(command.client, entry.room)
    added_by: str = f", added by {names.get(entry.added_by) or localpart(entry.added_by)}," if entry.added_by else ""
    await plugin.respond_notice(command, f"Changing {entry_name(entry, names)}{added_by} requires power level {power_level}.")
    await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
    return False


def schedule_reminders(entry: Entry):
    """
    Start posting reminders and celebrating birthdays for an entry which has been added or changed, if it is today
    """

    if not entry.is_today():
        return
    if not plugin.has_timer_for_method(post_reminders):
        plugin.add_timer(post_reminders, timer_type="dynamic")
    if entry.birthday:
        plugin.add_hook("m.room.message", birthday_tada, room_id_list=[entry.room], hook_type="dynamic")


async def migrate_stored_dates(legacy: dict[str, StoreDate]):
    """
    Convert the dates stored by versions before STORAGE_VERSION 2, keeping a backup of the old data
    :param legacy: the old dates by "room id::name"
    """

    await plugin.backup_data()
    data: dict = await plugin.read_data("dates") or {"version": STORAGE_VERSION, "rooms": {}}
    reminded: dict = await plugin.read_data("reminded") or {}
    today: datetime.date = datetime.date.today()
    migrated: int = 0
    for store_date in legacy.values():
        # dates were stored in local time without time zone, those without a time of day at midnight
        date: datetime.datetime = store_date.date.astimezone()
        kind: str = "birthdays" if store_date.date_type == "birthday" else "dates"
        if kind == "birthdays":
            # the display name the birthday was added with, now looked up when shown
            entry: Entry = Entry(store_date.mx_room, store_date.name, date.date(), kind=kind, repeat="yearly")
        else:
            entry = Entry(store_date.mx_room, store_date.name, date.date() if date.time() == datetime.time() else date)
            entry.description = getattr(store_date, "description", "")
        entry.added_by = getattr(store_date, "added_by", None)
        entries: dict[str, dict] = data["rooms"].setdefault(entry.room, {}).setdefault(kind, {})
        if entry.key in entries:
            continue
        entries[entry.key] = entry.to_dict()
        migrated += 1
        # today's reminders which have been posted already aren't posted again
        last_reminded: datetime.datetime | None = getattr(store_date, "last_reminded", None)
        if last_reminded and last_reminded.date() == today and entry.is_today():
            stage: str = "now" if entry.has_time and last_reminded.astimezone() >= entry.occurrence() else "day"
            reminded.setdefault(entry.room, {}).setdefault(kind, {})[entry.key] = {"occurrence": encode_date(entry.occurrence()), "stage": stage}
    await plugin.store_data("dates", data)
    await plugin.store_data("reminded", reminded)
    await plugin.clear_data("stored_dates")
    await plugin.clear_data("last_tada")
    logger.info(f"dates: migrated {migrated} of {len(legacy)} dates and birthdays to the storage format of version {STORAGE_VERSION}")


async def migrate_room(client: AsyncClient, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Move the entries of an upgraded room to its replacement
    :param client:
    :param old_room_id: the replaced room
    :param new_room_id: its replacement
    :return: messages about entries which couldn't be moved
    """

    notes: list[str] = []
    for name in ("dates", "reminded"):
        data: dict = (await read_rooms()) if name == "dates" else (await plugin.read_data("reminded") or {})
        old_room: dict[str, dict] = data.get(old_room_id, {})
        new_room: dict[str, dict] = data.setdefault(new_room_id, {})
        for kind, entries in old_room.items():
            for key in list(entries):
                if key in new_room.get(kind, {}):
                    if name == "dates":
                        notes.append(f"dates: `{key}` exists in both rooms, the one of the old room hasn't been moved.")
                else:
                    new_room.setdefault(kind, {})[key] = entries.pop(key)
        # what couldn't be moved stays with the old room
        if not any(old_room.values()):
            data.pop(old_room_id, None)
        if name == "dates":
            await store_rooms(data)
        else:
            await plugin.store_data("reminded", data)
    if old_room_id in last_tada:
        last_tada.setdefault(new_room_id, last_tada.pop(old_room_id))
    return notes


async def reply_usage_message(command) -> str:
    """
    Reply with a detailed usage message
    :param command:
    :return:
    """

    return await plugin.respond_notice(
        command,
        "Usage: `date_add <name or username> <date in most common formats> [description] [--yearly|--monthly|--weekly]`  \n"
        "Example: `date_add second_breakfast tomorrow`  \n"
        'Example: `date_add flux_capacitor "in 88 days" "Great Scott!"`  \n'
        'Example: `date_add towel_day 2030-05-25 "Don\'t forget your towel"`  \n'
        'Example: `date_add start_of_unixtime "01.01.1970 00:00:00" The dawn of time`  \n'
        'Example: `date_add hobbit_day "September 22" "Happy birthday, Bilbo and Frodo!" --yearly`  \n'
        "Dates consisting of multiple words must be enclosed in quotes.",
    )


async def date(command):
    """
    Display the next or a specific date
    :param command:
    :return:
    """

    if len(command.args) == 0:
        await date_next(command)

    elif len(command.args) == 1:
        await date_show(command)

    else:
        await plugin.respond_notice(command, "Usage: `date [name or username]`")


async def date_add(command):
    """
    Add a date, optionally recurring, or, if the name is a member of the room, a birthday
    :param command: (Command) the command issued to the bot
    :return:
    """

    if len(command.args) < 2:
        await reply_usage_message(command)
        return

    name: str = command.args[0]
    room_id: str = command.room.room_id
    # split remaining args by quoted substrings
    try:
        args, options = take_options(split(" ".join(command.args[1:])))
    except ValueError:
        await reply_usage_message(command)
        return
    if not args or len(options) > 1:
        await reply_usage_message(command)
        return
    repeat: str | None = options[0] if options and options[0] != "once" else None

    member = await plugin.is_user_in_room(command.client, room_id, name, strictness="strict")
    if member and repeat not in (None, "yearly"):
        await plugin.respond_notice(command, f"{html.escape(name)} is a member of this room: birthdays recur yearly.")
        await plugin.send_reaction(command.client, room_id, command.event.event_id, "❌")
        return

    parsed: tuple[datetime.date | datetime.datetime, bool] | None = entry_date(args[0], member is not None, "yearly" if member else repeat)
    if parsed is None:
        await plugin.respond_notice(command, "Invalid date. Usage: `date_add <name or username> <date> [description] [--yearly|--monthly|--weekly]`")
        await plugin.send_reaction(command.client, room_id, command.event.event_id, "❌")
        return

    if member:
        entry: Entry = Entry(room_id, member.user_id, parsed[0], kind="birthdays", repeat="yearly", year_known=parsed[1])
    else:
        entry = Entry(room_id, name, parsed[0], repeat=repeat, year_known=parsed[1], description=" ".join(args[1:]))
    entry.added_by, entry.added = command.event.sender, now()

    existing: Entry | None = next(
        (stored for stored in room_entries(await read_rooms(), room_id) if (stored.kind, stored.key) == (entry.kind, entry.key)), None
    )
    if existing and not entry.birthday:
        await plugin.respond_notice(command, f"Error: date {html.escape(name)} already exists:<br>\n{date_line(existing, {})}", markdown_convert=False)
        return
    await store_entry(entry)
    schedule_reminders(entry)

    if entry.birthday:
        names: dict[str, str] = {member.user_id: member.display_name}
        if existing:
            message: str = f"Birthday of {entry_name(entry, names)} changed from {stored_date(existing)} to {summary(entry, names)}."
        else:
            message = f"Birthday of {entry_name(entry, names)} added for {summary(entry, names)}."
    else:
        kind: str = f"{entry.repeat.capitalize()} date" if entry.repeat else "Date"
        message = f"{kind} {entry.key} added for {summary(entry, {})}."
    await plugin.respond_notice(command, message)
    await plugin.send_reaction(command.client, room_id, command.event.event_id, "✅")


async def date_edit(command):
    """
    Change the date, description or recurrence of an entry
    :param command:
    :return:
    """

    usage: str = "Usage: `date_edit <name or username> <date or -> [description] [--yearly|--monthly|--weekly|--once]`"
    try:
        args, options = take_options(split(" ".join(command.args[1:])))
    except ValueError:
        args, options = [], ["invalid"]
    if not command.args or len(options) > 1 or not (args or options):
        await plugin.respond_notice(command, usage)
        return

    entry: Entry | None = await find_entry(command, command.args[0])
    if entry is None:
        await plugin.respond_notice(command, f"Error: date {html.escape(command.args[0])} not found.")
        return
    if entry.birthday and (options or len(args) > 1):
        await plugin.respond_notice(command, "Birthdays recur yearly and have no description. Usage: `date_edit <username> <date>`")
        return
    if not await may_change(command, entry):
        return

    # the next occurrence as the entry recurs so far, for a yearly date without a year that doesn't recur yearly anymore
    upcoming: datetime.date | datetime.datetime = entry.upcoming()
    if options:
        entry.repeat = None if options[0] == "once" else options[0]
    if args and args[0] != "-":
        parsed: tuple[datetime.date | datetime.datetime, bool] | None = entry_date(args[0], entry.birthday, entry.repeat)
        if parsed is None:
            await plugin.respond_notice(command, f"Invalid date. {usage}")
            await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
            return
        entry.date, entry.year_known = parsed
    elif not entry.year_known and entry.repeat != "yearly":
        # a yearly date without a year that doesn't recur yearly anymore starts with its next occurrence
        entry.date, entry.year_known = upcoming, True
    if len(args) > 1:
        entry.description = " ".join(args[1:])

    await store_entry(entry)
    schedule_reminders(entry)
    names: dict[str, str] = await display_names(command.client, entry.room) if entry.birthday else {}
    kind: str = (
        f"Birthday of {entry_name(entry, names)}"
        if entry.birthday
        else f"{entry.repeat.capitalize()} date {entry.key}" if entry.repeat else f"Date {entry.key}"
    )
    await plugin.respond_notice(command, f"{kind} changed to {summary(entry, names)}.")
    await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "✅")


async def date_del(command):
    """
    Delete a date
    :param command:
    :return:
    """

    if len(command.args) != 1:
        await plugin.respond_notice(command, "Usage: `date_del <name or username>`")
        return

    entry: Entry | None = await find_entry(command, command.args[0])
    if entry is None:
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
        return
    if not await may_change(command, entry):
        return

    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms()
    rooms.get(entry.room, {}).get(entry.kind, {}).pop(entry.key, None)
    await store_rooms(rooms)
    # a date added again under the same name gets its reminders again
    reminded: dict = await plugin.read_data("reminded") or {}
    if reminded.get(entry.room, {}).get(entry.kind, {}).pop(entry.key, None):
        await plugin.store_data("reminded", reminded)
    await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "✅")


async def date_show(command):
    """
    Display a specific date
    :param command:
    :return:
    """

    if len(command.args) != 1:
        await plugin.respond_notice(command, "Usage: `date_show <name or username>`")
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
        return

    entry: Entry | None = await find_entry(command, command.args[0])
    if entry:
        await plugin.respond_message(command, date_line(entry, await display_names(command.client, entry.room)), markdown_convert=False)
    else:
        await plugin.respond_notice(command, f"Error: date {command.args[0]} not found.")


async def date_next(command):
    """
    Display the next, upcoming date
    :param command:
    :return:
    """

    if len(command.args) > 0:
        await plugin.respond_notice(command, "Usage: `date_next`")
        return

    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms()
    if not rooms:
        await plugin.respond_notice(command, f"No dates stored. Try `date_add`.")
        return

    entries: list[Entry] = room_entries(rooms, command.room.room_id)
    upcoming: list[Entry] = [entry for entry in entries if not entry.birthday and not entry.is_past()]
    next_date: Entry | None = min(upcoming, key=Entry.sort_key, default=None)
    next_birthday: Entry | None = min((entry for entry in entries if entry.birthday), key=Entry.sort_key, default=None)

    if next_date is None and next_birthday is None:
        await plugin.respond_notice(command, f"No upcoming dates for this room.")
        return
    names: dict[str, str] = await display_names(command.client, command.room.room_id) if next_birthday else {}
    lines: list[str] = [date_line(next_date, names) if next_date else color("No upcoming dates for this room.", GREY_COLOR)]
    if next_birthday:
        lines.append(date_line(next_birthday, names))
    await plugin.respond_message(command, "<br>\n".join(lines), markdown_convert=False)


async def date_list(command):
    """
    Display a list of all dates
    :param command:
    :return:
    """

    if len(command.args) > 0:
        await plugin.respond_notice(command, "Usage: `date_list`")
        return

    entries: list[Entry] = room_entries(await read_rooms(), command.room.room_id)
    if not entries:
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
        return

    # single dates by their time, followed by recurring dates and birthdays by their next occurrence
    single: list[Entry] = sorted((entry for entry in entries if not entry.repeat), key=Entry.sort_key)
    recurring: list[Entry] = sorted((entry for entry in entries if entry.repeat), key=Entry.sort_key)
    counts: tuple = (
        (single, "date"),
        ([entry for entry in recurring if not entry.birthday], "recurring date"),
        ([entry for entry in recurring if entry.birthday], "birthday"),
    )
    totals: list[str] = [plural(len(kind), unit) for kind, unit in counts if kind]
    names: dict[str, str] = await display_names(command.client, command.room.room_id) if counts[2][0] else {}
    lines: list[str] = ["<b>Dates of this room</b>"] + [date_line(entry, names) for entry in single + recurring] + [f"<i>{' · '.join(totals)}</i>"]
    await plugin.respond_message(command, "<br>\n".join(lines), markdown_convert=False)


async def day_start(client):
    """
    Setup at the start of the day: set up the reminders and birthday hooks for today's entries, forget past reminders
    :param client:
    :return:
    """

    last_tada.clear()
    plugin.del_timer(post_reminders)
    plugin.del_hook("m.room.message", birthday_tada)

    today_entries: list[Entry] = [entry for entry in room_entries(await read_rooms()) if entry.is_today()]

    # reminders of past occurrences aren't needed anymore
    reminded: dict = await plugin.read_data("reminded") or {}
    yesterday: datetime.date = datetime.date.today() - datetime.timedelta(days=1)
    for room in reminded.values():
        for entries in room.values():
            for key in [key for key, state in entries.items() if datetime.date.fromisoformat(state["occurrence"][:10]) < yesterday]:
                del entries[key]
    await plugin.store_data("reminded", {room_id: room for room_id, room in reminded.items() if any(room.values())})

    if today_entries:
        if not plugin.has_timer_for_method(post_reminders):
            plugin.add_timer(post_reminders, timer_type="dynamic")
        birthday_rooms: list[str] = sorted({entry.room for entry in today_entries if entry.birthday})
        if birthday_rooms:
            plugin.add_hook("m.room.message", birthday_tada, room_id_list=birthday_rooms, hook_type="dynamic")


def due_reminder(entry: Entry, reminded: dict) -> str | None:
    """
    :param reminded: the reminders posted, by room, kind and key: the occurrence they've been posted for and their stage
    :return: the reminder an entry of today needs: "day" from the configured reminder_time on, "now" at its time of day,
             None if it has been posted already or it's too early
    """

    occurrence: datetime.date | datetime.datetime = entry.occurrence()
    current: datetime.datetime = now()
    if isinstance(occurrence, datetime.datetime) and occurrence <= current:
        stage: str = "now"
    elif current.time() >= reminder_time():
        stage = "day"
    else:
        return None
    state: dict | None = reminded.get(entry.room, {}).get(entry.kind, {}).get(entry.key)
    if state and state["occurrence"] == encode_date(occurrence) and stage in (state["stage"], "day"):
        return None
    return stage


async def set_reminded(entry: Entry, stage: str):
    """
    Remember that a reminder has been posted for the current occurrence of an entry
    """

    reminded: dict = await plugin.read_data("reminded") or {}
    reminded.setdefault(entry.room, {}).setdefault(entry.kind, {})[entry.key] = {"occurrence": encode_date(entry.occurrence()), "stage": stage}
    await plugin.store_data("reminded", reminded)


async def post_reminders(client):
    """
    Post the reminders of today's entries: from the configured reminder_time on, and at the time of dates with a time of day
    :param client:
    :return:
    """

    for entry in room_entries(await read_rooms()):
        if not entry.is_today():
            continue
        # the entries might have been changed or reminded of while posting the previous reminder
        if entry not in room_entries(await read_rooms(), entry.room):
            continue
        stage: str | None = due_reminder(entry, await plugin.read_data("reminded") or {})
        if stage is None:
            continue

        message_id: str | None
        years: int | None = entry.years(entry.occurrence())
        if entry.birthday:
            user_link: str = await plugin.link_user_by_id(client, entry.room, entry.key)
            birthday: str = f"{ordinal(years)} birthday" if years else "birthday"
            message_id = await plugin.send_message(client, entry.room, f"🎉 @room, it's {user_link}'s {birthday}! 🎉  \n", mention_room=True)
            if message_id:
                # post 3 to 6 random emoji
                for emoji in random.sample(celebratory_emoji, random.randint(3, 6)):
                    await plugin.send_reaction(client, entry.room, message_id, emoji)

        else:
            if stage == "day":
                parts: list[str] = [f"{REMINDER_EMOJI} <b>{html.escape(entry.key)}</b> is today"]
                if entry.has_time:
                    parts.append(f"{entry.occurrence():%H:%M}")
            else:
                parts = [f"{NOW_EMOJI} <b>{html.escape(entry.key)}</b> is now"]
            parts.append(years_text(entry, entry.occurrence()))
            parts.append(html.escape(entry.description))
            message_id = await plugin.send_message(client, entry.room, " · ".join(part for part in parts if part), markdown_convert=False)

        # if the reminder couldn't be posted (e.g. rate-limited for too long), it's tried again the next time the timer runs
        if message_id:
            await set_reminded(entry, stage)


def mentions(event: RoomMessageText, user_id: str) -> bool:
    """
    :return: True if a message has been sent by a user, or mentions them: in its m.mentions or by a link to them
    """

    if event.sender == user_id:
        return True
    content: dict = event.source.get("content", {})
    if user_id in (content.get("m.mentions") or {}).get("user_ids", []):
        return True
    formatted: str = event.formatted_body or ""
    return any(f"matrix.to/#/{user}" in formatted for user in (user_id, quote(user_id)))


def names(text: str, display_name: str) -> bool:
    """
    :return: True if a text contains a display name as a word of its own, in any case: "al", "Al!" or "al," for "al", but
             not "verbal"
    """

    return bool(display_name) and re.search(rf"(?<!\w){re.escape(display_name)}(?!\w)", text, re.IGNORECASE) is not None


async def birthday_tada(client: AsyncClient, room_id: str, event: RoomMessageText):
    """
    Post a chat effect when a birthday person posts a message, someone mentions them or writes their current display name,
    not more often than every celebration_interval minutes per room
    :param client:
    :param room_id:
    :param event:
    :return:
    """

    interval: datetime.timedelta = datetime.timedelta(minutes=plugin.read_config("celebration_interval"))
    if room_id in last_tada and last_tada[room_id] > now() - interval:
        return

    birthdays: list[Entry] = [entry for entry in room_entries(await read_rooms(), room_id) if entry.birthday and entry.is_today()]
    if not birthdays:
        return
    celebrated: bool = any(mentions(event, entry.key) for entry in birthdays)
    if not celebrated:
        # the display names they have now, which may have changed since their birthdays were added
        display_name: dict[str, str] = await display_names(client, room_id)
        celebrated = any(names(event.body or "", display_name.get(entry.key, "")) for entry in birthdays)
    if celebrated:
        msgtype: str = random.choice(list(CHAT_EFFECTS))
        await plugin.send_message(client, room_id, CHAT_EFFECTS[msgtype], markdown_convert=False, msgtype=msgtype)
        last_tada[room_id] = now()


setup()
