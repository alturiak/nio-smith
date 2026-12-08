import html
import random
from dataclasses import dataclass, field
from urllib.parse import quote

from nio import AsyncClient, RoomMessageText

from core.plugin import Plugin
import datetime
from shlex import split
import logging
from dateparser.date import DateDataParser
from asyncio import sleep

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

DATE_EMOJI: str = "📅"
YEARLY_EMOJI: str = "🔁"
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
    plugin.add_command("date_add", date_add, "Add a date or birthday")
    plugin.add_command("date_add_yearly", date_add_yearly, "Add a date that recurs every year")
    plugin.add_command("date_del", date_del, "Delete a date or birthday", power_level=50)
    plugin.add_command("date_list", date_list, "Display a list of all dates and birthdays")
    plugin.add_command("date_next", date_next, "Display the next upcoming date and birthday")
    plugin.add_command("date_show", date_show, "Display a specific date or birthday")
    plugin.add_timer(day_start, frequency="daily")
    plugin.add_room_upgrade_handler(migrate_room)


@dataclass
class Entry:
    """
    A date or birthday of a room.
    :param room: the room's id
    :param key: the name of a date, the user id of a birthday person
    :param date: a datetime with time zone for dates with a time of day, a date otherwise. Birthdays have no time of day
    :param kind: "dates" or "birthdays", the section of the room's data the entry is stored in
    :param yearly: True for dates which recur every year, always for birthdays
    :param year_known: False for yearly entries added without a year, their date is in the year NO_YEAR
    :param description: the description of a date
    :param added_by: the user id of the user who added the entry
    :param added: when the entry was added
    """

    room: str
    key: str
    date: datetime.date | datetime.datetime
    kind: str = "dates"
    yearly: bool = False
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

    def occurrence(self) -> datetime.date | datetime.datetime:
        """
        :return: the date of a single date, or the next occurrence of a yearly one in local time, today's if it's today, even
                 if its time has passed. Yearly entries on February 29 occur in leap years only.
        """

        if not self.yearly:
            return self.date.astimezone() if self.has_time else self.date
        today: datetime.date = datetime.date.today()
        # yearly dates with a time of day recur at the same local time
        local: datetime.date | datetime.datetime = self.date.astimezone().replace(tzinfo=None) if self.has_time else self.date
        for year in range(today.year, today.year + 9):
            try:
                occurrence: datetime.date | datetime.datetime = local.replace(year=year)
            except ValueError:
                continue
            if day_of(occurrence) >= today:
                return occurrence.astimezone() if isinstance(occurrence, datetime.datetime) else occurrence
        raise ValueError(f"{self.date} has no next occurrence")

    def day(self) -> datetime.date:
        """
        :return: the local day of the (next) occurrence
        """

        return day_of(self.occurrence())

    def is_today(self) -> bool:
        return self.day() == datetime.date.today()

    def is_past(self) -> bool:
        """
        :return: True for single dates which have passed, and yearly dates of today whose time of day has passed
        """

        if self.has_time:
            return self.occurrence() < now()
        return self.day() < datetime.date.today()

    def is_soon(self) -> bool:
        """
        :return: True for entries of today, or within the next 24 hours
        """

        if self.is_past():
            return False
        if self.has_time:
            return self.is_today() or self.occurrence() - now() <= datetime.timedelta(days=1)
        return (self.day() - datetime.date.today()).days <= 1

    def sort_key(self) -> datetime.datetime:
        """
        :return: the (next) occurrence as a datetime with time zone, entries without a time of day at the start of their day
        """

        occurrence: datetime.date | datetime.datetime = self.occurrence()
        if isinstance(occurrence, datetime.datetime):
            return occurrence
        return datetime.datetime.combine(occurrence, datetime.time()).astimezone()

    def to_dict(self) -> dict:
        data: dict = {"date": encode_date(self.date, self.year_known)}
        if self.yearly and not self.birthday:
            data["yearly"] = True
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
        return cls(
            room,
            key,
            date,
            kind=kind,
            yearly=kind == "birthdays" or data.get("yearly", False),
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


def color(text: str, hex_color: str) -> str:
    return f'<font color="{hex_color}" data-mx-color="{hex_color}">{text}</font>'


def plural(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"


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


def when(entry: Entry) -> str:
    """
    :return: when an entry is, e.g. "2030-05-25", "today 14:03", for yearly ones without the year "June 12"
    """

    occurrence: datetime.date | datetime.datetime = entry.occurrence()
    text: str = day_name(day_of(occurrence))
    if entry.yearly and text not in ("today", "tomorrow"):
        text = month_day(day_of(occurrence))
    return f"{text} {occurrence:%H:%M}" if entry.has_time else text


def relative(entry: Entry) -> str:
    """
    :return: how long until or since an entry, e.g. "in 12 days", "in 2 h" or "3 years ago", empty if when() says it already
             ("today", "tomorrow" or "yesterday")
    """

    if entry.has_time:
        seconds: float = (entry.occurrence() - now()).total_seconds()
        if abs(seconds) < 60:
            return "now"
        if abs(seconds) < 3600:
            text: str = f"{round(abs(seconds) / 60)} min"
            return f"in {text}" if seconds > 0 else f"{text} ago"
        if abs(seconds) < 86400:
            text = f"{round(abs(seconds) / 3600)} h"
            return f"in {text}" if seconds > 0 else f"{text} ago"
    days: int = (entry.day() - datetime.date.today()).days
    if abs(days) < 2:
        return ""
    return f"in {distance(days)}" if days > 0 else f"{distance(-days)} ago"


def date_line(entry: Entry, names: dict[str, str]) -> str:
    """
    One line of HTML showing an entry: 📅 **name** · when · how long until it · description. Entries of today or within the
    next 24 hours are in bold, past ones in grey. Birthdays show the display name, not a link, which would notify the
    birthday person.
    :param names: display names by user id, for birthdays
    """

    name: str = (names.get(entry.key) or localpart(entry.key)) if entry.birthday else entry.key
    parts: list[str] = [f"<b>{html.escape(name)}</b>", when(entry), relative(entry), html.escape(entry.description)]
    emoji: str = BIRTHDAY_EMOJI if entry.birthday else YEARLY_EMOJI if entry.yearly else DATE_EMOJI
    line: str = f"{emoji} " + " · ".join(part for part in parts if part)
    if entry.is_past():
        return color(line, GREY_COLOR)
    if entry.is_soon():
        return f"<b>{line}</b>"
    return line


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
            entry: Entry = Entry(store_date.mx_room, store_date.name, date.date(), kind=kind, yearly=True)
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


async def reply_usage_message(command, yearly: bool = False) -> str:
    """
    Reply with a detailed usage message
    :param command:
    :param yearly: whether to explain date_add_yearly instead of date_add
    :return:
    """

    if yearly:
        return await plugin.respond_notice(
            command,
            "Usage: `date_add_yearly <name> <date in most common formats> [description]`  \n"
            'Example: `date_add_yearly hobbit_day "September 22" "Happy birthday, Bilbo and Frodo!"`  \n'
            'Example: `date_add_yearly back_to_the_future_day "1985-10-26 01:21" "Doc meets Marty at Twin Pines Mall"`  \n'
            "Dates consisting of multiple words must be enclosed in quotes.",
        )
    return await plugin.respond_notice(
        command,
        "Usage: `date_add <name or username> <date in most common formats> [description]`  \n"
        "Example: `date_add second_breakfast tomorrow`  \n"
        'Example: `date_add flux_capacitor "in 88 days" "Great Scott!"`  \n'
        'Example: `date_add towel_day 2030-05-25 "Don\'t forget your towel"`  \n'
        'Example: `date_add start_of_unixtime "01.01.1970 00:00:00" The dawn of time`  \n'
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
    Adds a date or a birthday
    :param command: (Command) the command issued to the bot
    :return:
    """

    await add_entry(command, yearly=False)


async def date_add_yearly(command):
    """
    Adds a date which recurs every year
    :param command: (Command) the command issued to the bot
    :return:
    """

    await add_entry(command, yearly=True)


async def add_entry(command, yearly: bool):
    """
    Add a date, a yearly date or, if the name is a member of the room, a birthday
    :param command:
    :param yearly: whether the date recurs every year
    :return:
    """

    if len(command.args) < 2:
        await reply_usage_message(command, yearly)
        return

    name: str = command.args[0]
    # split remaining args by quoted substrings
    try:
        args: list[str] = split(" ".join(command.args[1:]))
    except ValueError:
        await reply_usage_message(command, yearly)
        return
    if not args:
        await reply_usage_message(command, yearly)
        return

    member = await plugin.is_user_in_room(command.client, command.room.room_id, name, strictness="strict")
    room_id: str = command.room.room_id
    parsed: datetime.date | datetime.datetime | None = parse_date(args[0], prefer_future=not (member or yearly))
    if parsed is None:
        await plugin.respond_notice(
            command,
            f"Invalid date. Usage: `{'date_add_yearly <name>' if yearly else 'date_add <name or username>'} <date> [description]`",
        )
        await plugin.send_reaction(command.client, room_id, command.event.event_id, "❌")
        return

    if member:
        # birthdays have no time of day, their year is only kept if it has been given
        entry: Entry = Entry(room_id, member.user_id, day_of(parsed), kind="birthdays", yearly=True, added_by=command.event.sender, added=now())
    else:
        entry = Entry(room_id, name, parsed, yearly=yearly, description=" ".join(args[1:]), added_by=command.event.sender, added=now())
    if entry.yearly and not entry.has_time and str(parsed.year) not in args[0]:
        entry.date = entry.date.replace(year=NO_YEAR)
        entry.year_known = False

    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms()
    entries: dict[str, dict] = rooms.setdefault(room_id, {}).setdefault(entry.kind, {})
    existing: Entry | None = Entry.from_dict(room_id, entry.kind, entry.key, entries[entry.key]) if entry.key in entries else None
    if existing and not entry.birthday:
        await plugin.respond_notice(command, f"Error: date {html.escape(name)} already exists:<br>\n{date_line(existing, {})}", markdown_convert=False)
        return
    entries[entry.key] = entry.to_dict()
    await store_rooms(rooms)

    # if the entry is today, start a timer to post its reminder
    if entry.is_today() and not plugin.has_timer_for_method(post_reminders):
        plugin.add_timer(post_reminders, timer_type="dynamic")

    if entry.birthday:
        if entry.is_today():
            plugin.add_hook("m.room.message", birthday_tada, room_id_list=[room_id], hook_type="dynamic")
        if existing:
            stored: str = existing.date.isoformat() if existing.year_known else month_day(existing.date)
            await plugin.respond_notice(command, f"Birthday for {entry.key} already stored as {stored}, overwriting.")
    else:
        distance_text: str = relative(entry)
        await plugin.respond_notice(
            command, f"{'Yearly date' if entry.yearly else 'Date'} {entry.key} added for {when(entry)}{f' ({distance_text})' if distance_text else ''}."
        )
    await plugin.send_reaction(command.client, room_id, command.event.event_id, "✅")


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

    # single dates by their time, followed by yearly dates and birthdays by their next occurrence
    single: list[Entry] = sorted((entry for entry in entries if not entry.yearly), key=Entry.sort_key)
    yearly: list[Entry] = sorted((entry for entry in entries if entry.yearly), key=Entry.sort_key)
    counts: tuple = (
        (single, "date"),
        ([entry for entry in yearly if not entry.birthday], "yearly date"),
        ([entry for entry in yearly if entry.birthday], "birthday"),
    )
    summary: list[str] = [plural(len(kind), unit) for kind, unit in counts if kind]
    names: dict[str, str] = await display_names(command.client, command.room.room_id) if counts[2][0] else {}
    lines: list[str] = ["<b>Dates of this room</b>"] + [date_line(entry, names) for entry in single + yearly] + [f"<i>{' · '.join(summary)}</i>"]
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
    :return: the reminder an entry of today needs: "day" at the start of the day, "now" at its time of day, None if it has
             been posted already
    """

    stage: str = "now" if entry.has_time and entry.occurrence() <= now() else "day"
    state: dict | None = reminded.get(entry.room, {}).get(entry.kind, {}).get(entry.key)
    if state and state["occurrence"] == encode_date(entry.occurrence()) and stage in (state["stage"], "day"):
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
    Post the reminders of today's entries: at the start of the day, and at the time of dates with a time of day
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
        if entry.birthday:
            user_link: str = await plugin.link_user_by_id(client, entry.room, entry.key)
            message_id = await plugin.send_message(client, entry.room, f"🎉 @room, it's {user_link}'s birthday! 🎉  \n", mention_room=True)
            if message_id:
                # post 3 to 6 random emoji
                for emoji in random.sample(celebratory_emoji, random.randint(3, 6)):
                    await plugin.send_reaction(client, entry.room, message_id, emoji)
                # sleep for 15 seconds to avoid being ratelimited if there's multiple birthdays
                await sleep(15)

        else:
            if stage == "day":
                parts: list[str] = [f"{REMINDER_EMOJI} <b>{html.escape(entry.key)}</b> is today"]
                if entry.has_time:
                    parts.append(f"{entry.occurrence():%H:%M}")
            else:
                parts = [f"{NOW_EMOJI} <b>{html.escape(entry.key)}</b> is now"]
            if entry.description:
                parts.append(html.escape(entry.description))
            message_id = await plugin.send_message(client, entry.room, " · ".join(parts), markdown_convert=False)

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


async def birthday_tada(client: AsyncClient, room_id: str, event: RoomMessageText):
    """
    Post a chat effect when a birthday person posts a message or someone mentions them, not more than once an hour per room
    :param client:
    :param room_id:
    :param event:
    :return:
    """

    if room_id in last_tada and last_tada[room_id] > now() - datetime.timedelta(hours=1):
        return

    for entry in room_entries(await read_rooms(), room_id):
        if entry.birthday and entry.is_today() and mentions(event, entry.key):
            msgtype: str = random.choice(list(CHAT_EFFECTS))
            await plugin.send_message(client, room_id, CHAT_EFFECTS[msgtype], markdown_convert=False, msgtype=msgtype)
            last_tada[room_id] = now()
            break


setup()
