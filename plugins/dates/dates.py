import html
import random

from nio import AsyncClient, RoomMessageText

from core.plugin import Plugin
import datetime
from shlex import split
import logging
from dateparser import parse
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


def setup():
    plugin.add_command("date", date, "Display the next upcoming date and birthday, or a specific date")
    plugin.add_command("date_add", date_add, "Add a date or birthday")
    plugin.add_command("date_del", date_del, "Delete a date or birthday", power_level=50)
    plugin.add_command("date_list", date_list, "Display a list of all dates and birthdays")
    plugin.add_command("date_next", date_next, "Display the next upcoming date and birthday")
    plugin.add_command("date_show", date_show, "Display a specific date or birthday")
    plugin.add_timer(day_start, frequency="daily")
    plugin.add_room_upgrade_handler(migrate_room)


class StoreDate:
    def __init__(
        self,
        name: str,
        date: datetime.datetime,
        mx_room: str,
        date_type: str = "date",
        description: str = "",
        added_by: str | None = None,
        last_reminded: datetime.datetime | None = None,
    ):
        """
        A date, consisting of a name, a date and the type of date
        :param name: Name of the entry, either arbitrary text or a matrix username
        :param date: The actual date
        :param date_type: the type of date, currently either "date" or "birthday"
        :param description: a description of a date
        :param added_by: name of the person who added the date
        :param last_reminded: date of last posted reminder for the date
        """

        self.name: str = name
        self.date: datetime.datetime = to_local_time(date)
        self.date_type: str = date_type
        self.description: str = description
        self.added_by: str | None = added_by
        self.mx_room: str = mx_room
        self.last_reminded: datetime.datetime | None = last_reminded
        self.id: str = generate_date_id(mx_room, name)

    async def is_today(self) -> bool:
        """
        Check if the date is happening today
        :return:
        """

        if self.date_type == "date":
            today = datetime.date.today()
            midnight = datetime.datetime.combine(today, datetime.datetime.min.time())
            tomorrow = datetime.datetime.combine(today, datetime.datetime.max.time())
            return midnight < self.date < tomorrow

        elif self.date_type == "birthday":
            return self.date.day == datetime.datetime.today().day and self.date.month == datetime.datetime.today().month

    async def is_birthday_person(self, room_id: str, plaintext: str | None = "", formatted: str | None = "") -> bool:
        """
        Checks if a given plaintext or formatted text contain a birthday person
        :param room_id:
        :param plaintext:
        :param formatted:
        :return:
        """

        if await self.is_today() and self.date_type == "birthday" and self.mx_room == room_id:
            return (plaintext and self.description.lower() in plaintext.lower()) or (formatted and self.name.lower() in formatted.lower())
        else:
            return False

    async def needs_reminding(self) -> bool:
        """
        Checks if a reminder for a date still has to be posted today
        :return:    True, if date needs reminding (a reminder hasn't been posted yet)
                    False, if date doesn't need reminding (a reminder has already been posted)
        """

        if hasattr(self, "last_reminded") and self.last_reminded:
            return (self.last_reminded.date() < datetime.date.today()) or (
                self.date_type != "birthday" and datetime.datetime.now() > self.date > self.last_reminded
            )
        else:
            return True

    def next_birthday(self) -> datetime.date:
        """
        :return: the next occurrence of a birthday, today if it's today. Birthdays on February 29 occur in leap years only,
                 as is_today() only finds them then.
        """

        today: datetime.date = datetime.date.today()
        for year in range(today.year, today.year + 9):
            try:
                occurrence: datetime.date = datetime.date(year, self.date.month, self.date.day)
            except ValueError:
                continue
            if occurrence >= today:
                return occurrence
        raise ValueError(f"{self.date} has no next occurrence")

    async def set_reminded(self):
        """
        Set the current timestamp as time of last reminder
        :return:
        """

        self.last_reminded = datetime.datetime.now()

    def __str__(self):

        return f"{self.name} ({self.date_type}, {self.date})"


DATE_EMOJI: str = "📅"
BIRTHDAY_EMOJI: str = "🎂"
REMINDER_EMOJI: str = "⏰"
NOW_EMOJI: str = "🔔"
# past dates, like the paused monitors of the uptimerobot plugin
GREY_COLOR: str = "#687790"
MONTHS: list[str] = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]


def color(text: str, hex_color: str) -> str:
    return f'<font color="{hex_color}" data-mx-color="{hex_color}">{text}</font>'


def plural(number: int, unit: str) -> str:
    return f"{number} {unit}" if number == 1 else f"{number} {unit}s"


def has_time(date: datetime.datetime) -> bool:
    """
    :return: False for dates without a time of day, which are stored at midnight
    """

    return date.time() != datetime.time()


def day_name(day: datetime.date) -> str:
    """
    :return: "today", "tomorrow", "yesterday" or the date as YYYY-MM-DD
    """

    names: dict[int, str] = {0: "today", 1: "tomorrow", -1: "yesterday"}
    return names.get((day - datetime.date.today()).days, day.isoformat())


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


def when(store_date: "StoreDate") -> str:
    """
    :return: when a date is, e.g. "2030-05-25", "today 14:03" or for birthdays without the year "June 12"
    """

    if store_date.date_type == "birthday":
        occurrence: datetime.date = store_date.next_birthday()
        name: str = day_name(occurrence)
        return name if name in ("today", "tomorrow") else f"{MONTHS[occurrence.month - 1]} {occurrence.day}"
    text: str = day_name(store_date.date.date())
    return f"{text} {store_date.date:%H:%M}" if has_time(store_date.date) else text


def relative(store_date: "StoreDate") -> str:
    """
    :return: how long until or since a date, e.g. "in 12 days", "in 2 h" or "3 years ago", empty if when() says it already
             ("today", "tomorrow" or "yesterday")
    """

    now: datetime.datetime = datetime.datetime.now()
    if store_date.date_type != "birthday" and has_time(store_date.date):
        seconds: float = (store_date.date - now).total_seconds()
        if abs(seconds) < 60:
            return "now"
        if abs(seconds) < 3600:
            text: str = f"{round(abs(seconds) / 60)} min"
            return f"in {text}" if seconds > 0 else f"{text} ago"
        if abs(seconds) < 86400:
            text = f"{round(abs(seconds) / 3600)} h"
            return f"in {text}" if seconds > 0 else f"{text} ago"
    day: datetime.date = store_date.next_birthday() if store_date.date_type == "birthday" else store_date.date.date()
    days: int = (day - now.date()).days
    if abs(days) < 2:
        return ""
    return f"in {distance(days)}" if days > 0 else f"{distance(-days)} ago"


def is_past(store_date: "StoreDate") -> bool:
    if store_date.date_type == "birthday":
        return False
    if has_time(store_date.date):
        return store_date.date < datetime.datetime.now()
    return store_date.date.date() < datetime.date.today()


def is_soon(store_date: "StoreDate") -> bool:
    """
    :return: True for dates and birthdays of today, or within the next 24 hours
    """

    if is_past(store_date):
        return False
    if store_date.date_type == "birthday":
        return (store_date.next_birthday() - datetime.date.today()).days <= 1
    if has_time(store_date.date):
        return store_date.date.date() == datetime.date.today() or store_date.date - datetime.datetime.now() <= datetime.timedelta(days=1)
    return (store_date.date.date() - datetime.date.today()).days <= 1


def date_line(store_date: "StoreDate") -> str:
    """
    One line of HTML showing a date or birthday: 📅 **name** · when · how long until it · description. Dates of today or
    within the next 24 hours are in bold, past ones in grey. Birthdays show the display name, not a link, which would notify
    the birthday person.
    """

    birthday: bool = store_date.date_type == "birthday"
    name: str = store_date.description if birthday else store_date.name
    parts: list[str] = [f"<b>{html.escape(name)}</b>", when(store_date), relative(store_date)]
    if not birthday:
        parts.append(html.escape(store_date.description))
    line: str = f"{BIRTHDAY_EMOJI if birthday else DATE_EMOJI} " + " · ".join(part for part in parts if part)
    if is_past(store_date):
        return color(line, GREY_COLOR)
    if is_soon(store_date):
        return f"<b>{line}</b>"
    return line


def generate_date_id(mx_room: str, name: str) -> str:
    """
    Generate a date-id from room-name and date-name
    :param mx_room: matrix room id
    :param name: name of the date
    :return: a combination of room-id and name
    """

    return f"{mx_room}::{name}"


def to_local_time(date: datetime.datetime) -> datetime.datetime:
    """
    Convert a date with a time zone to local time without time zone, as used for all comparisons
    :param date: a date with or without time zone
    :return: the date in local time, without time zone
    """

    if date.tzinfo is not None:
        return date.astimezone().replace(tzinfo=None)
    return date


async def read_dates() -> dict[str, StoreDate]:
    """
    Read all stored dates, converting dates which have been stored with a time zone
    :return: Dict of date-id and date, empty if no dates are stored
    """

    dates: dict[str, StoreDate] = await plugin.read_data("stored_dates") or {}
    for store_date in dates.values():
        store_date.date = to_local_time(store_date.date)
    return dates


async def migrate_room(client: AsyncClient, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Move the dates of an upgraded room to its replacement
    :param client:
    :param old_room_id: the replaced room
    :param new_room_id: its replacement
    :return: messages about dates which couldn't be moved
    """

    dates: dict[str, StoreDate] = await read_dates()
    notes: list[str] = []
    for date_id, store_date in list(dates.items()):
        if store_date.mx_room == old_room_id:
            new_date_id: str = generate_date_id(new_room_id, store_date.name)
            if new_date_id in dates:
                notes.append(f"dates: `{store_date.name}` exists in both rooms, the one of the old room hasn't been moved.")
            else:
                del dates[date_id]
                store_date.mx_room = new_room_id
                store_date.id = new_date_id
                dates[new_date_id] = store_date
    await plugin.store_data("stored_dates", dates)

    last_tada: dict[str, datetime.datetime] = await plugin.read_data("last_tada") or {}
    if old_room_id in last_tada:
        last_tada.setdefault(new_room_id, last_tada.pop(old_room_id))
        await plugin.store_data("last_tada", last_tada)
    return notes


async def reply_usage_message(command) -> str:
    """
    Reply with a detailed usage message
    :param command:
    :return:
    """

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
    Adds a date or a birthday to the database
    :param command: (Command) the command issued to the bot
    :return:
    """

    if len(command.args) < 2:
        await reply_usage_message(command)
        return

    name: str = command.args[0]
    # split remaining args by quoted substrings

    try:
        args: list[str] = split(" ".join(command.args[1:]))
    except Exception:
        await reply_usage_message(command)
        return

    date: datetime.datetime | None = parse(args[0])

    if len(args) > 1:
        description: str = " ".join(args[1:])
    else:
        description: str = ""

    if date is None:
        await plugin.respond_notice(
            command,
            "Invalid date. Usage: `date_add <name or username> <date> [description]`",
        )
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
        return

    dates: dict[str, StoreDate] = await read_dates()
    if dates is None:
        dates: dict[str, StoreDate] = {}

    if await plugin.is_user_in_room(command.client, command.room.room_id, name, strictness="strict"):
        # add a birthday
        store_date: StoreDate = StoreDate(
            await plugin.get_mx_user_id(command.client, command.room.room_id, name),
            date,
            command.room.room_id,
            date_type="birthday",
            description=name,
        )

        if store_date.id in dates.keys():
            await plugin.respond_notice(
                command,
                f"Birthday for {await plugin.get_mx_user_id(command.client, command.room.room_id, name)} already stored as "
                f"{dates[store_date.id].date:%Y-%m-%d}, overwriting.",
            )

        dates[store_date.id] = store_date
        await plugin.store_data("stored_dates", dates)
        # if date is today, start a timer to post a reminder
        if await store_date.is_today() and not plugin.has_timer_for_method(post_reminders):
            plugin.add_timer(post_reminders, timer_type="dynamic")

        plugin.add_hook(
            "m.room.message",
            birthday_tada,
            room_id_list=[command.room.room_id],
            hook_type="dynamic",
        )
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "✅")

    else:
        # add a date
        store_date: StoreDate = StoreDate(name, date, command.room.room_id, description=description)

        if store_date.id in dates.keys():
            await plugin.respond_notice(
                command, f"Error: date {html.escape(name)} already exists:<br>\n{date_line(dates[store_date.id])}", markdown_convert=False
            )
        else:
            dates[store_date.id] = store_date
            await plugin.store_data("stored_dates", dates)
            # if date is today, start a timer to post a reminder
            if store_date.date.date() == datetime.date.today() and not plugin.has_timer_for_method(post_reminders):
                plugin.add_timer(post_reminders, timer_type="dynamic")
            distance_text: str = relative(store_date)
            await plugin.respond_notice(command, f"Date {store_date.name} added for {when(store_date)}{f' ({distance_text})' if distance_text else ''}.")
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

    name: str = command.args[0]
    if await plugin.is_user_in_room(command.client, command.room.room_id, name):
        name = await plugin.get_mx_user_id(command.client, command.room.room_id, name)

    date_id: str = generate_date_id(command.room.room_id, name)

    dates: dict[str, StoreDate] = await read_dates()
    if dates is None:
        dates: dict[str, StoreDate] = {}

    if date_id in dates.keys():
        del dates[date_id]
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "✅")
    else:
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
    await plugin.store_data("stored_dates", dates)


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

    name: str = command.args[0]
    if await plugin.is_user_in_room(command.client, command.room.room_id, name):
        name: str = await plugin.get_mx_user_id(command.client, command.room.room_id, name)

    date_id: str = generate_date_id(command.room.room_id, name)
    dates: dict[str, StoreDate] = await read_dates()

    if dates is None:
        dates: dict[str, StoreDate] = {}

    if date_id in dates.keys():
        await plugin.respond_message(command, date_line(dates[date_id]), markdown_convert=False)
    else:
        await plugin.respond_notice(command, f"Error: date {name} not found.")


async def date_next(command):
    """
    Display the next, upcoming date
    :param command:
    :return:
    """

    if len(command.args) > 0:
        await plugin.respond_notice(command, "Usage: `date_next`")
        return

    dates: dict[str, StoreDate] = await read_dates()
    if not dates:
        await plugin.respond_notice(command, f"No dates stored. Try `date_add`.")
        return

    room_dates: list[StoreDate] = [date for date in dates.values() if date.mx_room == command.room.room_id]
    upcoming: list[StoreDate] = [date for date in room_dates if date.date_type != "birthday" and date.date > datetime.datetime.now()]
    next_date: StoreDate | None = min(upcoming, key=lambda date: date.date, default=None)
    birthdays: list[StoreDate] = [date for date in room_dates if date.date_type == "birthday"]
    next_birthday: StoreDate | None = min(birthdays, key=lambda date: date.next_birthday(), default=None)

    if next_date is None and next_birthday is None:
        await plugin.respond_notice(command, f"No upcoming dates for this room.")
        return
    lines: list[str] = [date_line(next_date) if next_date else color("No upcoming dates for this room.", GREY_COLOR)]
    if next_birthday:
        lines.append(date_line(next_birthday))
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

    dates: dict[str, StoreDate] = await read_dates()
    room_dates: list[StoreDate] = [date for date in dates.values() if date.mx_room == command.room.room_id]
    # dates by their time, birthdays by their next occurrence
    plain: list[StoreDate] = sorted((date for date in room_dates if date.date_type != "birthday"), key=lambda date: date.date)
    birthdays: list[StoreDate] = sorted((date for date in room_dates if date.date_type == "birthday"), key=lambda date: date.next_birthday())

    if not room_dates:
        await plugin.send_reaction(command.client, command.room.room_id, command.event.event_id, "❌")
        return
    summary: list[str] = [plural(len(entries), unit) for entries, unit in ((plain, "date"), (birthdays, "birthday")) if entries]
    lines: list[str] = ["<b>Dates of this room</b>"] + [date_line(date) for date in plain + birthdays] + [f"<i>{' · '.join(summary)}</i>"]
    await plugin.respond_message(command, "<br>\n".join(lines), markdown_convert=False)


async def day_start(client):
    """
    Setup at the start of the day, clearing any expired timers and set up new ones if required
    :param client:
    :return:
    """

    dates: dict[str, StoreDate] = await read_dates()
    if dates is None:
        dates: dict[str, StoreDate] = {}

    await plugin.clear_data("last_tada")
    # remove in_day_reminder if there are no events today
    plugin.del_timer(post_reminders)
    plugin.del_hook("m.room.message", birthday_tada)

    dates_today: bool = False
    birthdays_today: bool = False
    birthday_rooms_today: list[str] = []

    for store_date in dates.values():
        if await store_date.is_today():
            dates_today = True
            if store_date.date_type == "birthday":
                birthdays_today = True
                if store_date.mx_room not in birthday_rooms_today:
                    birthday_rooms_today.append(store_date.mx_room)

    if dates_today:
        if not plugin.has_timer_for_method(post_reminders):
            plugin.add_timer(post_reminders, timer_type="dynamic")

        if birthdays_today:
            plugin.add_hook(
                "m.room.message",
                birthday_tada,
                room_id_list=birthday_rooms_today,
                hook_type="dynamic",
            )


async def post_reminders(client):
    """
    Display dates for the current day at the start of each day
    :param client:
    :return:
    """

    dates: dict[str, StoreDate] = await read_dates()
    if dates is None:
        dates: dict[str, StoreDate] = {}

    store_date: StoreDate
    for store_date in dates.values():
        if await store_date.is_today() and await store_date.needs_reminding():
            message_id: str | None = None
            if store_date.date_type == "birthday":
                user_link: str = await plugin.link_user(client, store_date.mx_room, store_date.description)
                message_id = await plugin.send_message(
                    client,
                    store_date.mx_room,
                    f"🎉 @room, it's {user_link}'s birthday! 🎉  \n",
                    mention_room=True,
                )

                if message_id:
                    # post 3 to 6 random emoji
                    emoji_list: list[str] = random.sample(celebratory_emoji, random.randint(3, 6))
                    emoji: str
                    for emoji in emoji_list:
                        await plugin.send_reaction(client, store_date.mx_room, message_id, emoji)
                    # sleep for 15 seconds to avoid being ratelimited if there's multiple birthdays
                    await sleep(15)

            elif store_date.date_type == "date":
                if datetime.datetime.now() < store_date.date:
                    # date is in the future, post start of day reminder
                    parts: list[str] = [f"{REMINDER_EMOJI} <b>{html.escape(store_date.name)}</b> is today"]
                    if has_time(store_date.date):
                        parts.append(f"{store_date.date:%H:%M}")
                    if store_date.description:
                        parts.append(html.escape(store_date.description))
                    message_id = await plugin.send_message(client, store_date.mx_room, " · ".join(parts), markdown_convert=False)
                else:
                    # date is in the past, post alert
                    parts: list[str] = [f"{NOW_EMOJI} <b>{html.escape(store_date.name)}</b> is now"]
                    if store_date.description:
                        parts.append(html.escape(store_date.description))
                    message_id = await plugin.send_message(client, store_date.mx_room, " · ".join(parts), markdown_convert=False)

            # if the reminder couldn't be posted (e.g. rate-limited for too long), it's tried again the next time the timer runs
            if message_id:
                await store_date.set_reminded()
                await plugin.store_data("stored_dates", dates)


async def birthday_tada(client: AsyncClient, room_id: str, event: RoomMessageText):
    """
    Post a :tada: message when birthday person posts a message
    or someone mentions birthday person, not more than once every hour.
    :param client:
    :param room_id:
    :param event:
    :return:
    """

    # check if at least one hour has passed since last tada in the current room
    last_tada_dict: dict[str, datetime.datetime] | None = await plugin.read_data("last_tada")
    if last_tada_dict is not None:
        last_tada: datetime.datetime | None = last_tada_dict.get(room_id)
        if last_tada is not None and last_tada > datetime.datetime.now() - datetime.timedelta(hours=1):
            return
    else:
        last_tada_dict: dict[str, datetime.datetime] = {}

    # check if there are actual dates stored
    dates: dict[str, StoreDate] = await read_dates()
    if dates is None:
        return

    store_date: StoreDate
    for store_date in dates.values():

        if await store_date.is_birthday_person(room_id, formatted=event.sender) or await store_date.is_birthday_person(
            room_id, plaintext=event.body, formatted=event.formatted_body
        ):
            # sender is birthday person or birthday person is mentioned
            msgtype: str = random.choice(list(CHAT_EFFECTS))
            await plugin.send_message(client, room_id, CHAT_EFFECTS[msgtype], markdown_convert=False, msgtype=msgtype)
            last_tada_dict[room_id] = datetime.datetime.now()
            await plugin.store_data("last_tada", last_tada_dict)
            break


setup()
