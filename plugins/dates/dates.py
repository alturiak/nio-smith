import calendar
import hashlib
import html
import json
import random
import re
from dataclasses import dataclass, field
from urllib.parse import quote

import datetime
import logging
from typing import Any

from dateparser.date import DateDataParser

from smith_api import (
    CommandContext,
    Context,
    EventContext,
    MatrixRequestError,
    Message,
    OldState,
    Plugin,
    Room,
    TimerContext,
    UpgradeContext,
    UserError,
    escape,
)

# the plugin's logger, as ctx.log, for the functions without a context
logger = logging.getLogger("plugins.dates")


@dataclass
class Config:
    """dates.yaml"""

    # the time of day of the reminders at the start of the day, HH:MM
    reminder_time: str | int = "08:00"
    # where yearly dates on February 29 occur in other years: february_28, march_1 or leap_years_only
    leap_day: str = "february_28"
    # the power level needed to change or delete dates and birthdays others have added
    power_level: int = 50
    # minutes between two chat effects celebrating birthdays in a room at least
    celebration_interval: float = 60
    # the order of day, month and year in numeric dates like 10.01.2027: DMY, MDY or YMD
    date_order: str = "DMY"
    # the languages dates are entered in, as codes dateparser knows: de, en, fr, ...
    languages: list[str] = field(default_factory=lambda: ["de", "en"])


plugin = Plugin("dates", category="General", description="Stores dates and birthdays, posts reminders", config=Config, data_version=2)
# the configuration, for the helpers without a context
settings: Config = Config()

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
# options of date and date_edit: how a date recurs, "once" for a single date. Phones often replace -- with a dash
OPTION: re.Pattern = re.compile(r"^(?:--|—|–)(yearly|monthly|weekly|once)$")
# a word of a command, or text in double quotes, also as phones and German keyboards write them
WORD: re.Pattern = re.compile(r"\S+")
WORD_START: re.Pattern = re.compile(r"\S")
# the quotes text with spaces may be enclosed in, and those that end it
QUOTES: dict[str, str] = {'"': '"', "“": "”", "„": "“”"}
# the most words read as a date: "nächsten Freitag um 19:30 Uhr"
MAX_DATE_WORDS: int = 6
# the most characters read as a date. The bot does nothing else while dateparser reads one, for seconds with long texts
MAX_DATE_LENGTH: int = 100
# most characters of the name and the description of a date, as anyone in a room can add dates to its list. Longer ones stored
# before are shown shortened
MAX_NAME_LENGTH: int = 100
MAX_DESCRIPTION_LENGTH: int = 1000
# most dates and birthdays a user can have added, in all rooms together: one per room wouldn't limit anything, as anyone can
# invite the bot to any number of rooms, and would let a member use up the room of all others
MAX_DATES_PER_USER: int = 1000
# most characters of all entries together, as they're all in memory: up to 300 MB with this many. Enough for about 40000
# ordinary dates, or 8 users with 1000 of the longest ones
MAX_CHARACTERS: int = 10_000_000
# what an entry counts in addition to its name and description
CHARACTERS_PER_ENTRY: int = 200
# most characters of a description in the list of dates
LISTED_DESCRIPTION_LENGTH: int = 200
# most bytes of the list of dates: homeservers refuse events of more than 64 KiB, and encrypted ones take a third more
MAX_LIST_BYTES: int = 62000
MAX_ENCRYPTED_LIST_BYTES: int = 46000
# longer names, from before there was a limit, are carried by messages as a hash. User ids have at most 255 characters
MAX_CARRIED_LENGTH: int = 255
# names of months in English and German, and their abbreviations: the words a day of the month may follow ("September 22")
MONTH_WORDS: set[str] = {
    name
    for month in (
        "january january jan januar jän",
        "february february feb februar",
        "march march mar märz mär maerz",
        "april april apr",
        "may may mai",
        "june june jun juni",
        "july july jul juli",
        "august august aug",
        "september september sep sept",
        "october october oct oktober okt",
        "november november nov",
        "december december dec dezember dez",
    )
    for name in month.split()
}
# words after a time that belong to it without changing it
TIME_WORDS: set[str] = {"uhr", "h", "o'clock", "oclock"}
# the bot's wording naming the entries a message shows, for messages from before they carried them (ref=): confirmations,
# and the lines showing entries
SHOWN_NAMES: list[re.Pattern] = [
    re.compile(r"^(?:Yearly |Monthly |Weekly )?Date (.+?) (?:added for|changed to) "),
    re.compile(r"^Birthday of (.+?) (?:added for|changed (?:from|to)) "),
    re.compile(r"^Error: date (.+?) already exists"),
    re.compile(r"^(?:\d+\. )?(?:📅|🔁|🎂) (.+?)(?: · |$)", re.MULTILINE),
]
# the usage of adding and changing entries
ADD_USAGE: str = "date <name or username> <date> [description] [--yearly|--monthly|--weekly]"
EDIT_USAGE: str = "date_edit [<name or number>] <date or -> [description] [--yearly|--monthly|--weekly|--once]"
# where yearly entries on February 29 occur in other years, by the value of the configuration item leap_day
LEAP_DAY_OPTIONS: dict[str, tuple[int, int] | None] = {"february_28": (2, 28), "march_1": (3, 1), "leap_years_only": None}

DATE_EMOJI: str = "📅"
REPEAT_EMOJI: str = "🔁"
BIRTHDAY_EMOJI: str = "🎂"
REMINDER_EMOJI: str = "⏰"
NOW_EMOJI: str = "🔔"
# past dates, like the paused monitors of the uptimerobot plugin
GREY_COLOR: str = "#687790"
# weekdays as shown with dates, Monday first
WEEKDAYS: list[str] = ["Mo.", "Di.", "Mi.", "Do.", "Fr.", "Sa.", "So."]
# the orders of day, month and year numeric dates can be read in, by the value of the configuration item date_order
DATE_ORDERS: list[str] = ["DMY", "MDY", "YMD"]
# a numeric date: 10.01.2027, 10.1., 10/01/27, 2027-01-10. Without a year, dates separated by dots need the dot after the
# month, so that times like 10.30 aren't read as dates, and dates separated by slashes or dashes aren't read at all
# the languages of dates if the configuration item languages isn't valid
DEFAULT_LANGUAGES: list[str] = ["de", "en"]
# the languages of dates by the value of the configuration item languages, once checked
checked_languages: dict[tuple[str, ...], list[str]] = {}
# examples of dates, by the value of date_order, for the hints of commands
DATE_EXAMPLES: dict[str, str] = {
    "DMY": "`10.01.2027 19:30`, `10.1.`, `morgen 19 Uhr`, `in 3 days` or `next friday 8pm`",
    "MDY": "`01/10/2027 7:30pm`, `January 10`, `tomorrow 7pm`, `in 3 days` or `next friday 8pm`",
    "YMD": "`2027-01-10 19:30`, `January 10`, `tomorrow 7pm`, `in 3 days` or `next friday 8pm`",
}
# German weekdays, to be read after "nächsten" or "kommenden" as dateparser reads "next friday", which it doesn't read in
# German, by their English names
GERMAN_WEEKDAYS: dict[str, str] = {
    "montag": "monday",
    "dienstag": "tuesday",
    "mittwoch": "wednesday",
    "donnerstag": "thursday",
    "freitag": "friday",
    "samstag": "saturday",
    "sonnabend": "saturday",
    "sonntag": "sunday",
}
# words of dates dateparser doesn't understand, and what they are replaced with: "19 Uhr", "19.30 Uhr", "19h" (dateparser
# reads "in 2 h" itself), "um 19", "nächsten Freitag", and "am" or "um" before a date or time, but not "am" after a time
PHRASES: list[tuple[re.Pattern, Any]] = [
    (re.compile(r"(?<![\d:.])(\d{1,2})(?:[:.](\d{2}))?(?:\s*uhr\b|h\b)", re.IGNORECASE), lambda m: f"{m[1]}:{m[2] or '00'}"),
    (re.compile(r"\bum\s+(\d{1,2})(?![\d:.])", re.IGNORECASE), lambda m: f"{m[1]}:00"),
    (
        re.compile(rf"\b(?:nächste[nr]?|naechste[nr]?|kommende[nr]?)\s+({'|'.join(GERMAN_WEEKDAYS)})\b", re.IGNORECASE),
        lambda m: f"next {GERMAN_WEEKDAYS[m[1].lower()]}",
    ),
    (re.compile(r"\b(?:diese[nr]?|this)\s+(?=\w)", re.IGNORECASE), ""),
    (re.compile(r"(?<!\d )(?<!\d)\bam\s+|\bum\s+|\bat\s+(?=\d)", re.IGNORECASE), ""),
]
NUMERIC_DATE: re.Pattern = re.compile(r"(?<![\w.:/-])(\d{1,4})([./-])(\d{1,2})(?:\2(\d{2,4})?)?(?![\w:/-]|\.\d)")

# time of the last chat effect posted for a birthday, by room
last_tada: dict[str, datetime.datetime] = {}
# the day it has last been logged that there's no room for more dates
full_logged: datetime.date | None = None
# how often the reminders of today's dates are checked
REMINDER_CHECK: datetime.timedelta = datetime.timedelta(seconds=30)


@plugin.on_start
async def read_settings(ctx: Context):
    """Read the configuration, logging invalid values once"""

    global settings
    settings = ctx.config
    reminder_time(warn=True)
    leap_day(warn=True)
    date_order(warn=True)
    languages(warn=True)
    # the messages showing entries, as remembered before they carried them themselves (ref=), unreleased
    await ctx.data.delete("posted")


def reminder_time(warn: bool = False) -> datetime.time:
    """
    :param warn: whether to log an invalid value
    :return: the time of day of the reminders at the start of the day, from the configuration item reminder_time
    """

    value = settings.reminder_time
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

    value = settings.leap_day
    if value not in LEAP_DAY_OPTIONS:
        if warn:
            logger.warning(f"dates: invalid leap_day {value!r}, using february_28 (valid: {', '.join(LEAP_DAY_OPTIONS)})")
        value = "february_28"
    return LEAP_DAY_OPTIONS[value]


def date_order(warn: bool = False) -> str:
    """
    :param warn: whether to log an invalid value
    :return: the order of day, month and year in numeric dates, from the configuration item date_order
    """

    value = str(settings.date_order).upper()
    if value not in DATE_ORDERS:
        if warn:
            logger.warning(f"dates: invalid date_order {settings.date_order!r}, using DMY (valid: {', '.join(DATE_ORDERS)})")
        value = "DMY"
    return value


def languages(warn: bool = False) -> list[str]:
    """
    :param warn: whether to log an invalid value
    :return: the languages dates are entered in, from the configuration item languages
    """

    value: Any = settings.languages
    configured: tuple[str, ...] = (value,) if isinstance(value, str) else tuple(value) if isinstance(value, (list, tuple)) else ()
    if configured not in checked_languages:
        try:
            # dateparser checks the languages when it parses
            DateDataParser(languages=list(configured)).get_date_data("2000-01-01")
            checked_languages[configured] = list(configured)
        except (TypeError, ValueError) as err:
            if warn:
                logger.warning(f"dates: invalid languages {value!r} ({err}), using {', '.join(DEFAULT_LANGUAGES)}")
            checked_languages[configured] = DEFAULT_LANGUAGES
    return checked_languages[configured]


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


def next_valid(year: int, month: int, day: int) -> datetime.date | None:
    """
    :return: the date in the year, or in the next one having it (February 29), None if no year has it
    """

    for candidate in range(year, year + 9):
        try:
            return datetime.date(candidate, month, day)
        except ValueError:
            if not 1 <= month <= 12 or not 1 <= day <= 31:
                return None
    return None


def numeric_date(match: re.Match, prefer_future: bool) -> datetime.date | None:
    """
    Read a numeric date in the configured order (date_order), 4 digits first always as year-month-day
    :param match: a match of NUMERIC_DATE
    :param prefer_future: whether to choose the next occurrence of a date without a year, this year's otherwise
    :return: the date, None if it isn't one
    """

    first, separator, second, third = match.group(1), match.group(2), match.group(3), match.group(4)
    if len(first) == 4:
        if third is None or len(third) > 2:
            return None
        year_text, month, day = first, int(second), int(third)
    elif len(first) > 2 or (third is None and (separator != "." or not match.group(0).endswith("."))):
        return None
    elif date_order() == "YMD" and third is not None:
        year_text, month, day = first, int(second), int(third)
    elif date_order() == "MDY":
        year_text, month, day = third, int(first), int(second)
    else:
        year_text, month, day = third, int(second), int(first)

    if year_text is None:
        today: datetime.date = datetime.date.today()
        found: datetime.date | None = next_valid(today.year, month, day)
        if found is not None and prefer_future and found < today:
            found = next_valid(today.year + 1, month, day)
        return found
    year: int = int(year_text)
    if len(year_text) <= 2:
        # 27 is 2027, 68 is 1968: two-digit years are at most 20 years ahead
        year += 2000 if 2000 + year <= datetime.date.today().year + 20 else 1900
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def parse_date(text: str, prefer_future: bool = True) -> tuple[datetime.date | datetime.datetime, bool] | None:
    """
    Parse a date as entered by users
    :param text: the date: numeric in the configured order (date_order) or in any format dateparser understands
    :param prefer_future: whether to choose the next occurrence of dates without a year, e.g. "June 12"
    :return: a date for dates without a time of day, a datetime with time zone otherwise: entered without one in local
             time; and whether the year has been given. None if the text isn't a date, or longer than MAX_DATE_LENGTH.
    """

    if len(text) > MAX_DATE_LENGTH:
        return None
    year_given: bool | None = None
    for pattern, replacement in PHRASES:
        text = pattern.sub(replacement, text)
    text = " ".join(text.split())
    if match := NUMERIC_DATE.search(text):
        day: datetime.date | None = numeric_date(match, prefer_future)
        if day is None:
            return None
        year_given = match.group(4) is not None or len(match.group(1)) == 4
        # dateparser reads the rest, e.g. the time of day, with the date as year-month-day
        text = f"{text[:match.start()]}{day.isoformat()}{text[match.end():]}"

    settings: dict = {"RETURN_TIME_AS_PERIOD": True, "DATE_ORDER": date_order()}
    if prefer_future:
        settings["PREFER_DATES_FROM"] = "future"
    data = DateDataParser(languages=languages(), settings=settings).get_date_data(text)
    parsed: datetime.datetime | None = data.date_obj
    if parsed is None:
        return None
    if year_given is None:
        year_given = re.search(rf"(?<!\d){parsed.year}(?!\d)", text) is not None
    # dates entered without a time of day are days: "2030-05-25" and "next friday" are parsed as midnight, relative ones
    # like "tomorrow" or "in 88 days" at the current time of day
    if data.period != "time":
        return parsed.date(), year_given
    return parsed.replace(microsecond=0).astimezone(), year_given


def entry_date(text: str, birthday: bool, repeat: str | None) -> tuple[datetime.date | datetime.datetime, bool] | None:
    """
    :return: the date of an entry as entered, and whether its year is known: birthdays have no time of day, yearly entries
             without a time of day only keep their year if it has been given. None if the text isn't a date.
    """

    result: tuple[datetime.date | datetime.datetime, bool] | None = parse_date(text, prefer_future=not (birthday or repeat))
    if result is None:
        return None
    parsed, year_given = result
    if birthday:
        parsed = day_of(parsed)
    if repeat == "yearly" and not isinstance(parsed, datetime.datetime) and not year_given:
        return parsed.replace(year=NO_YEAR), False
    return parsed, True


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


def full_date(day: datetime.date) -> str:
    """
    :return: a date with its weekday, e.g. "Sa., 25.05.2030"
    """
    return f"{WEEKDAYS[day.weekday()]}, {day:%d.%m.%Y}"


def month_day(day: datetime.date) -> str:
    """
    :return: the day and month of a date with its weekday, e.g. "Di., 22.09."
    """
    return f"{WEEKDAYS[day.weekday()]}, {day:%d.%m.}"


def day_name(day: datetime.date) -> str:
    """
    :return: "today", "tomorrow", "yesterday" or the date with its weekday, e.g. "Sa., 25.05.2030"
    """

    names: dict[int, str] = {0: "today", 1: "tomorrow", -1: "yesterday"}
    return names.get((day - datetime.date.today()).days, full_date(day))


def stored_date(entry: Entry) -> str:
    """
    :return: the date of an entry as entered: "12.06.1968", "12.06." without a year, "25.05.2030, 11:00" with a time of day
    """

    if entry.has_time:
        return f"{entry.date.astimezone():%d.%m.%Y, %H:%M}"
    return f"{entry.date:%d.%m.%Y}" if entry.year_known else f"{entry.date:%d.%m.}"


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
    :return: when an occurrence of an entry is, e.g. "Sa., 25.05.2030", "Sa., 25.05.2030, 11:00", "today 14:03", for yearly
             ones without the year "Di., 22.09."
    """

    day: datetime.date = day_of(occurrence)
    text: str = day_name(day)
    named: bool = text in ("today", "tomorrow", "yesterday")
    if entry.repeat == "yearly" and not named:
        text = month_day(day)
    if not entry.has_time:
        return text
    return f"{text} {occurrence:%H:%M}" if named else f"{text}, {occurrence:%H:%M}"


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


def shorten(text: str, length: int = 100) -> str:
    """:return: a text from users on one line, with at most length characters. To be called before escaping it"""

    text = " ".join(text.split())
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def shown_name(entry: Entry, names: dict[str, str]) -> str:
    """:return: entry_name() as messages show it, not too long"""
    return shorten(entry_name(entry, names), MAX_NAME_LENGTH)


def date_line(entry: Entry, names: dict[str, str], description_length: int = MAX_DESCRIPTION_LENGTH) -> str:
    """
    One line of HTML showing an entry: 📅 **name** · when · how long until it · recurrence · age or anniversary ·
    description. Entries of today or within the next 24 hours are in bold, past ones in grey. Birthdays show the display
    name, not a link, which would notify the birthday person.
    :param names: display names by user id, for birthdays
    :param description_length: the most characters of the description to show
    """

    upcoming: datetime.date | datetime.datetime = entry.upcoming()
    parts: list[str] = [
        f"<b>{html.escape(shown_name(entry, names))}</b>",
        when(entry, upcoming),
        relative(upcoming),
        "" if entry.birthday else entry.repeat or "",
        years_text(entry, upcoming),
        html.escape(shorten(entry.description, description_length)),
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
    :return: when an entry is next, for confirmations: "Sa., 25.05.2030 (in 3 years)", "today (turns 59)"
    """

    upcoming: datetime.date | datetime.datetime = entry.upcoming()
    details: str = ", ".join(part for part in (relative(upcoming), years_text(entry, upcoming)) if part)
    return f"{when(entry, upcoming)}{f' ({details})' if details else ''}"


async def display_names(room: Room | None) -> dict[str, str]:
    """
    :return: the display names of the room's members by user id
    """

    if room is None:
        return {}
    return {member.id: member.display_name if member.display_name != member.id else localpart(member.id) for member in await room.members()}


def room_of(ctx: Context, room_id: str) -> Room | None:
    """:return: a room the bot is in, None if it isn't"""

    return next((room for room in ctx.bot.rooms() if room.id == room_id), None)


async def react(ctx: CommandContext, key: str):
    """React to the command"""

    await ctx.room.message(ctx.event.id).react(key)


async def read_rooms(ctx: Context) -> dict[str, dict[str, dict[str, dict]]]:
    """
    Read the entries of all rooms
    :return: the rooms' data by room id: {"dates": {name: date}, "birthdays": {user id: birthday}}
    """

    data: dict | None = await ctx.data.get("dates")
    return data["rooms"] if data else {}


async def store_rooms(ctx: Context, rooms: dict[str, dict[str, dict[str, dict]]]):
    # rooms without entries aren't kept
    rooms = {room_id: {kind: entries for kind, entries in room.items() if entries} for room_id, room in rooms.items()}
    await ctx.data.set("dates", {"version": STORAGE_VERSION, "rooms": {room_id: room for room_id, room in rooms.items() if room}})


def characters(room: dict[str, dict[str, dict]]) -> int:
    """:return: how much a room's entries count towards MAX_CHARACTERS"""
    return sum(CHARACTERS_PER_ENTRY + len(key) + len(data.get("description") or "") for entries in room.values() for key, data in entries.items())


async def store_entry(ctx: CommandContext, entry: Entry) -> bool:
    """
    Store an entry, replacing one of the same key, unless its user has added too many or there are too many altogether. What's
    stored already is kept in any case, and can be changed and deleted

    :return: whether it has been stored. If not, the command has been answered
    """

    global full_logged
    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms(ctx)
    before: int = sum(characters(room) for room in rooms.values())
    entries: dict[str, dict] = rooms.setdefault(entry.room, {}).setdefault(entry.kind, {})
    new: bool = entry.key not in entries
    entries[entry.key] = entry.to_dict()

    refusal: str = ""
    if new and entry.added_by:
        added: int = sum(data.get("added_by") == entry.added_by for room in rooms.values() for kind in room.values() for data in kind.values())
        if added > MAX_DATES_PER_USER:
            refusal = (
                f"You have added {added - 1} dates in all rooms, at most {MAX_DATES_PER_USER} are possible. "
                f"Delete some you don't need with `{ctx.bot.command_prefix}date_del`."
            )
    after: int = sum(characters(room) for room in rooms.values())
    if not refusal and after > max(before, MAX_CHARACTERS):
        refusal = "There's no room for more dates in the bot's memory. Its admin finds more about it in the log."
        # once a day, not for each command
        if full_logged != now().date():
            full_logged = now().date()
            largest: list[str] = sorted(rooms, key=lambda room_id: characters(rooms[room_id]), reverse=True)[:5]
            ctx.log.warning(
                f"dates: no more dates are stored, all together have more than {MAX_CHARACTERS} characters. The rooms with the most: "
                + ", ".join(f"{room_id} ({characters(rooms[room_id])})" for room_id in largest)
                + '. See "Limits" in the plugin\'s README'
            )
    if refusal:
        await ctx.reply(refusal)
        await react(ctx, "❌")
        return False
    await store_rooms(ctx, rooms)
    return True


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


async def may_mention_room(ctx: Context, room: Room, entry: Entry) -> bool:
    """:return: whether a birthday is announced to everyone: if the birthday person or a user with the configured power level added it"""

    if not entry.added_by:
        return False
    return entry.added_by == entry.key or await room.power_level(entry.added_by) >= ctx.config.power_level


async def may_change(ctx: CommandContext, entry: Entry) -> bool:
    """
    Check whether the sender of a command may change or delete an entry: the user who added it, the birthday person and
    users with the configured power level may. Answers the command if not.
    :return: True if the sender may change the entry
    """

    sender: str = ctx.event.sender
    power_level: int = ctx.config.power_level
    if sender in (entry.added_by, entry.key if entry.birthday else None):
        return True
    if await ctx.room.power_level(sender) >= power_level:
        return True
    names: dict[str, str] = await display_names(ctx.room)
    added_by: str = f", added by {escape(names.get(entry.added_by) or localpart(entry.added_by))}," if entry.added_by else ""
    await ctx.reply(f"Changing {escape(shown_name(entry, names))}{added_by} requires power level {power_level}.")
    await react(ctx, "❌")
    return False


def attribute(old: Any, name: str, default: Any = None) -> Any:
    """
    :return: an attribute of an object stored by an earlier version: restored by jsonpickle, or a dictionary if its class
             couldn't be imported
    """

    if isinstance(old, dict):
        return old.get(name, default)
    return getattr(old, name, default)


@plugin.migration(from_version=1)
def migrate_stored_dates(data: dict) -> dict:
    """
    Data of the old plugin interface: convert the dates stored by versions before STORAGE_VERSION 2 under "stored_dates",
    jsonpickle objects of StoreDate, by "room id::name"
    """

    legacy: dict[str, Any] = data.pop("stored_dates", None) or {}
    data.pop("last_tada", None)
    if not legacy:
        return data
    dates: dict = data.get("dates") or {"version": STORAGE_VERSION, "rooms": {}}
    reminded: dict = data.get("reminded") or {}
    today: datetime.date = datetime.date.today()
    migrated: int = 0
    for store_date in legacy.values():
        stored: Any = attribute(store_date, "date")
        if not isinstance(stored, datetime.datetime):
            logger.warning(f"dates: can't migrate {attribute(store_date, 'id')}, its date isn't readable")
            continue
        # dates were stored in local time without time zone, those without a time of day at midnight
        date: datetime.datetime = stored.astimezone()
        kind: str = "birthdays" if attribute(store_date, "date_type") == "birthday" else "dates"
        if kind == "birthdays":
            # the display name the birthday was added with, now looked up when shown
            entry: Entry = Entry(attribute(store_date, "mx_room"), attribute(store_date, "name"), date.date(), kind=kind, repeat="yearly")
        else:
            entry = Entry(attribute(store_date, "mx_room"), attribute(store_date, "name"), date.date() if date.time() == datetime.time() else date)
            entry.description = attribute(store_date, "description", "") or ""
        entry.added_by = attribute(store_date, "added_by")
        entries: dict[str, dict] = dates["rooms"].setdefault(entry.room, {}).setdefault(kind, {})
        if entry.key in entries:
            continue
        entries[entry.key] = entry.to_dict()
        migrated += 1
        # today's reminders which have been posted already aren't posted again
        last_reminded: Any = attribute(store_date, "last_reminded")
        if isinstance(last_reminded, datetime.datetime) and last_reminded.date() == today and entry.is_today():
            stage: str = "now" if entry.has_time and last_reminded.astimezone() >= entry.occurrence() else "day"
            reminded.setdefault(entry.room, {}).setdefault(kind, {})[entry.key] = {"occurrence": encode_date(entry.occurrence()), "stage": stage}
    logger.info(f"dates: migrated {migrated} of {len(legacy)} dates and birthdays to the storage format of version {STORAGE_VERSION}")
    return {**data, "dates": dates, "reminded": reminded}


@plugin.on_old_state
async def old_registrations(ctx: Context, state: OldState):
    """
    The old plugin interface kept a dynamic timer posting today's reminders and hooks celebrating birthdays: both follow
    from the plugin's data now
    """


@plugin.on_room_upgrade
async def migrate_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """
    Move the entries of an upgraded room to its replacement
    :return: messages about entries which couldn't be moved
    """

    notes: list[str] = []
    for name in ("dates", "reminded"):
        data: dict = (await read_rooms(ctx)) if name == "dates" else (await ctx.data.get("reminded") or {})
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
            await store_rooms(ctx, data)
        else:
            await ctx.data.set("reminded", {room_id: room for room_id, room in data.items() if room})
    if old_room_id in last_tada:
        last_tada.setdefault(new_room_id, last_tada.pop(old_room_id))
    # the old room's latest list can't be replied to in the new one
    lists: dict[str, str] = await ctx.data.get("lists") or {}
    if lists.pop(old_room_id, None):
        await ctx.data.set("lists", lists)
    return notes


@dataclass
class Word:
    """A word of a command, or text in quotes"""

    text: str
    quoted: bool = False


def words_of(args: tuple[str, ...] | list[str]) -> list[Word]:
    """
    :return: the words of a command's arguments, text in quotes ("…", “…”, „…“) as one, e.g. a name or a date with spaces.
             Single quotes are apostrophes, as in "Don't".
    """

    text: str = " ".join(args)
    # where a quote can still be closed: looking for the end of each one that isn't would take seconds for long texts
    last_end: dict[str, int] = {quote: max(text.rfind(end) for end in ends) for quote, ends in QUOTES.items()}
    words: list[Word] = []
    position: int = 0
    while word_start := WORD_START.search(text, position):
        start: int = word_start.start()
        quote: str = text[start]
        if last_end.get(quote, -1) > start:
            end: int = next(index for index in range(start + 1, len(text)) if text[index] in QUOTES[quote])
            words.append(Word(text[start + 1 : end], True))
            position = end + 1
        else:
            # only now: text without spaces is one word up to its end, and would be read again after each quote in it
            word: str = WORD.match(text, start).group()
            words.append(Word(word.strip('"“”„')))
            position = start + len(word)
    return [word for word in words if word.text or word.quoted]


def take_word_options(words: list[Word]) -> tuple[list[Word], list[str]]:
    """
    :return: the words without the options (--yearly, --monthly, --weekly, --once), and the options without their dashes
    """

    options: list[str] = [match.group(1) for word in words if not word.quoted and (match := OPTION.match(word.text))]
    return [word for word in words if word.quoted or not OPTION.match(word.text)], options


def read_date(words: list[Word], birthday: bool, repeat: str | None) -> tuple[tuple[datetime.date | datetime.datetime, bool], int] | None:
    """
    Read the date at the start of words, so that it needn't be quoted: the most words that still change the date read, at
    most MAX_DATE_WORDS. Words that don't change it belong to the description: "tomorrow 0118 999" is tomorrow, as
    dateparser ignores the numbers, "10.01.2027 19:30" is read with the time. A date doesn't end with a number of one or
    two digits, unless it follows the name of a month.
    :return: the date and whether its year is known (see entry_date()), and the number of words it takes. None if the
             words don't start with a date
    """

    if not words:
        return None
    if words[0].quoted:
        quoted: tuple[datetime.date | datetime.datetime, bool] | None = entry_date(words[0].text, birthday, repeat)
        return (quoted, 1) if quoted else None
    best: tuple[tuple[datetime.date | datetime.datetime, bool], int] | None = None
    for count in range(1, min(len(words), MAX_DATE_WORDS) + 1):
        last: str = words[count - 1].text.lower()
        if words[count - 1].quoted:
            break
        # a number of the description: dateparser would read "Freitag 2" as the 2nd and "morgen 19 Uhr 5" as tomorrow,
        # but a day of the month follows its name
        if re.fullmatch(r"\d{1,2}", last) and (count == 1 or words[count - 2].text.lower().rstrip(".") not in MONTH_WORDS):
            continue
        parsed: tuple[datetime.date | datetime.datetime, bool] | None = entry_date(" ".join(word.text for word in words[:count]), birthday, repeat)
        # words that belong to the date without changing it: "Uhr" after a time, the day after a month on the same day
        # ("December 19" on December 19), the year after a day or month that is the next one anyway ("Jan 10 2027")
        after_month: bool = count > 1 and words[count - 2].text.lower().rstrip(".") in MONTH_WORDS
        belongs: bool = (
            last in TIME_WORDS
            or (after_month and re.fullmatch(r"\d{1,2}", last) is not None)
            or (
                count > 1
                and re.fullmatch(r"\d{4}", last) is not None
                and (re.fullmatch(r"\d{1,2}\.?", words[count - 2].text) is not None or words[count - 2].text.lower().rstrip(".") in MONTH_WORDS)
            )
        )
        if parsed is not None and (best is None or parsed != best[0] or belongs):
            best = (parsed, count)
    return best


def code(text: str) -> str:
    """:return: text as inline code in Markdown"""
    return f"`{text.replace('`', '')}`"


def carried_key(key: str) -> str:
    """:return: the key of an entry as messages showing it carry it: very long names as a hash, for the message not to get too large"""
    return key if len(key) <= MAX_CARRIED_LENGTH else f"sha256:{hashlib.sha256(key.encode(errors='replace')).hexdigest()}"


def stored_key(entries: dict[str, dict], key: str | None) -> str | None:
    """:return: the key of the stored entry a message carries as key (see carried_key()), None if there's none"""

    if key is None or key in entries:
        return key
    return long_keys(entries).get(key) if key.startswith("sha256:") else None


def long_keys(entries: dict[str, dict]) -> dict[str, str]:
    """:return: the very long keys of the stored entries, by what messages carry for them (see carried_key())"""
    return {carried_key(stored): stored for stored in entries if len(stored) > MAX_CARRIED_LENGTH}


def entries_ref(entries: list[Entry], numbered: bool = False) -> dict:
    """
    :param numbered: whether the message is a list whose numbers commands can refer to
    :return: what a message showing entries carries (ref=), for commands replying to it
    """
    return {"entries": [[entry.kind, carried_key(entry.key)] for entry in entries], "numbered": numbered}


async def replied_message(ctx: CommandContext) -> tuple[dict | None, list[Entry]]:
    """
    :return: what the message showing entries a command replies to carries (see entries_ref()), None if it doesn't reply
             to one, and the entries it shows that still exist. Messages from before they carried it are read by the
             bot's wording, not numbered.
    """

    if not ctx.event.reply_to:
        return None, []
    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms(ctx)
    room: dict[str, dict[str, dict]] = rooms.get(ctx.room.id, {})
    ref: Any = await ctx.room.ref_of(ctx.event.reply_to)
    if isinstance(ref, dict) and isinstance(ref.get("entries"), list):
        # once for all entries the message shows, as it takes a while with many very long names
        long: dict[str, dict[str, str]] = {kind: long_keys(entries) for kind, entries in room.items()}
        carried: list[tuple[str, str | None]] = [
            (kind, key if key in room.get(kind, {}) else long.get(kind, {}).get(key)) for kind, key in ref["entries"]
        ]
        shown: list[Entry] = [Entry.from_dict(ctx.room.id, kind, key, room[kind][key]) for kind, key in carried if key in room.get(kind, {})]
        return ref, shown

    message: Message | None = await ctx.room.read_message(ctx.event.reply_to)
    if message is None or message.sender != ctx.bot.user_id:
        return None, []
    named: set[str] = {name for pattern in SHOWN_NAMES for name in pattern.findall(message.body)}
    names: dict[str, str] = await display_names(ctx.room)
    shown = [entry for entry in room_entries(rooms, ctx.room.id) if entry.key in named or entry_name(entry, names) in named]
    return (entries_ref(shown) if shown else None), shown


async def find_entry(ctx: CommandContext, reference: str | None) -> Entry:
    """
    Find the entry of the room a command is about: the one shown by the message it replies to without a reference;
    otherwise the birthday of a member given by display name or user id, the date of the name (also in another case),
    the entry at a number of the list replied to or of the room's latest list, or the one whose name begins with the
    reference, among those of the message replied to first
    :raises UserError: if there's no such entry, or several
    """

    prefix: str = ctx.bot.command_prefix
    replied, shown = await replied_message(ctx)
    if not reference:
        if len(shown) == 1:
            return shown[0]
        if shown:
            raise UserError("Which one? Add its name" + (" or number." if replied and replied.get("numbered") else "."))
        if ctx.event.reply_to:
            raise UserError(f"I can't tell which date that message shows. Add its name, `{prefix}dates` lists them.")
        raise UserError(f"Which date? Give its name, or reply to a message showing it. `{prefix}dates` lists them.")

    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms(ctx)
    room: dict[str, dict[str, dict]] = rooms.get(ctx.room.id, {})

    def stored(kind: str, key: str | None) -> Entry | None:
        key = stored_key(room.get(kind, {}), key)
        return Entry.from_dict(ctx.room.id, kind, key, room[kind][key]) if key in room.get(kind, {}) else None

    member = await ctx.users.find(ctx.room.id, reference)
    for kind, key in (("birthdays", member.id if member else None), ("dates", reference), ("birthdays", reference)):
        if found := stored(kind, key):
            return found
    entries: list[Entry] = room_entries(rooms, ctx.room.id)
    if found := next((entry for entry in entries if not entry.birthday and entry.key.lower() == reference.lower()), None):
        return found

    if reference.isdigit():
        # the number of an entry in the list replied to, or in the room's latest list
        listed: Any = replied
        if not ctx.event.reply_to:
            listed = await ctx.room.ref_of((await ctx.data.get("lists") or {}).get(ctx.room.id))
        if not isinstance(listed, dict) or not listed.get("numbered"):
            raise UserError(f"There's no list of dates to take number {reference} from, `{prefix}dates` lists them.")
        position: int = int(reference) - 1
        if not 0 <= position < len(listed["entries"]):
            raise UserError(f"The list of dates has no number {reference}.")
        if found := stored(*listed["entries"][position]):
            return found
        raise UserError(f"Number {reference} of the list of dates has been deleted.")

    names: dict[str, str] = await display_names(ctx.room)
    matching: list[Entry] = []
    for candidates in (shown, entries):
        matching = [entry for entry in candidates if entry_name(entry, names).lower().startswith(reference.lower())]
        if matching:
            break
    if len(matching) == 1:
        return matching[0]
    if matching:
        listed_names: str = ", ".join(code(shown_name(entry, names)) for entry in sorted(matching, key=Entry.sort_key)[:5])
        # shortened names may look the same
        numbers: str = f" `{prefix}dates` numbers them." if any(len(entry_name(entry, names)) > MAX_NAME_LENGTH for entry in matching) else ""
        raise UserError(f"Several dates begin with {code(shorten(reference))}: {listed_names}{' …' if len(matching) > 5 else ''}.{numbers}")
    raise UserError(f"No date {code(shorten(reference))} in this room, `{prefix}dates` lists them.")


async def target(ctx: CommandContext, reference: str | None) -> Entry | None:
    """:return: the entry a command is about (see find_entry()), None after answering why there's none"""

    try:
        return await find_entry(ctx, reference)
    except UserError as err:
        await ctx.reply(str(err))
        await react(ctx, "❌")
        return None


async def reply_invalid_date(ctx: CommandContext, text: str):
    """Answer a command with a date that can't be read, with examples of dates in the configured order"""

    await ctx.reply(f"Couldn't read {code(shorten(text))} as a date. Dates look like {DATE_EXAMPLES[date_order()]}.")
    await react(ctx, "❌")


async def too_long(ctx: CommandContext, name: str, description: str) -> bool:
    """:return: whether the name or description of a date is too long to be stored, after answering so"""

    for what, text, length in (("name", name, MAX_NAME_LENGTH), ("description", description, MAX_DESCRIPTION_LENGTH)):
        if len(text) > length:
            await ctx.reply(f"The {what} of a date can have at most {length} characters, this one has {len(text)}.")
            await react(ctx, "❌")
            return True
    return False


def past_note(entry: Entry) -> str:
    """:return: a note for confirmations of a single date that has passed, which is kept but not reminded of"""
    return " It's in the past, there won't be a reminder." if entry.is_past() else ""


async def skip_past_reminders(ctx: Context, entry: Entry):
    """Keep the reminders of a date added or changed to a time of today that has passed from being posted"""

    if entry.is_past() and entry.is_today():
        await set_reminded(ctx, entry, "now")


async def reply_usage_message(ctx: CommandContext):
    """
    Reply with a detailed usage message
    """

    await ctx.reply(
        f"Usage: `{ADD_USAGE}`  \n"
        "Example: `date second_breakfast tomorrow`  \n"
        "Example: `date flux_capacitor in 88 days Great Scott!`  \n"
        "Example: `date towel_day 25.05.2030 Don't forget your towel`  \n"
        "Example: `date elevenses morgen 11 Uhr`  \n"
        "Example: `date hobbit_day 22.9. Happy birthday, Bilbo and Frodo! --yearly`  \n"
        'Names with spaces are enclosed in quotes, as are dates followed by a description the date would take words of: `date launch "in 3 days" 42 rockets`.',
    )


async def add_entry(ctx: CommandContext, words: list[Word]):
    """Add a date or birthday: a name, a date and a description, and an option how it recurs"""

    name: str = words[0].text
    room_id: str = ctx.room.id
    args, options = take_word_options(words[1:])
    if not args or len(options) > 1:
        await reply_usage_message(ctx)
        return
    repeat: str | None = options[0] if options and options[0] != "once" else None

    member = await ctx.users.find(room_id, name, strictness="strict")
    if member and repeat not in (None, "yearly"):
        await ctx.reply(f"{escape(name)} is a member of this room: birthdays recur yearly.")
        await react(ctx, "❌")
        return

    read: tuple[tuple[datetime.date | datetime.datetime, bool], int] | None = read_date(args, member is not None, "yearly" if member else repeat)
    if read is None:
        await reply_invalid_date(ctx, " ".join(word.text for word in args[:MAX_DATE_WORDS]))
        return
    (day, year_known), count = read

    if member:
        entry: Entry = Entry(room_id, member.id, day, kind="birthdays", repeat="yearly", year_known=year_known)
    else:
        entry = Entry(room_id, name, day, repeat=repeat, year_known=year_known, description=" ".join(word.text for word in args[count:]))
        if await too_long(ctx, name, entry.description):
            return
    entry.added_by, entry.added = ctx.event.sender, now()

    existing: Entry | None = next(
        (stored for stored in room_entries(await read_rooms(ctx), room_id) if (stored.kind, stored.key) == (entry.kind, entry.key)), None
    )
    if existing and not entry.birthday:
        await ctx.reply(f"Error: date {html.escape(name)} already exists:<br>\n{date_line(existing, {})}", markdown=False, ref=entries_ref([existing]))
        return
    # adding a birthday again changes it
    if existing and not await may_change(ctx, existing):
        return
    if not await store_entry(ctx, entry):
        return

    if entry.birthday:
        names: dict[str, str] = {member.id: member.display_name}
        if existing:
            message: str = f"Birthday of {escape(shown_name(entry, names))} changed from {stored_date(existing)} to {summary(entry, names)}."
        else:
            message = f"Birthday of {escape(shown_name(entry, names))} added for {summary(entry, names)}."
    else:
        kind: str = f"{entry.repeat.capitalize()} date" if entry.repeat else "Date"
        message = f"{kind} {escape(entry.key)} added for {summary(entry, {})}.{past_note(entry)}"
    await skip_past_reminders(ctx, entry)
    await ctx.reply(message, ref=entries_ref([entry]))
    await react(ctx, "✅")
    # a date of today is reminded of right away
    await post_reminders(ctx)


async def show_entry(ctx: CommandContext, reference: str):
    """Show an entry by its name, number or the beginning of its name"""

    entry: Entry | None = await target(ctx, reference)
    if entry:
        await ctx.reply(date_line(entry, await display_names(ctx.room)), notice=False, markdown=False, ref=entries_ref([entry]))


async def show_next(ctx: CommandContext):
    """Show the next upcoming date and the next birthday"""

    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms(ctx)
    if not rooms:
        await ctx.reply(f"No dates stored. Try `{ctx.bot.command_prefix}date <name> <date>`.")
        return

    entries: list[Entry] = room_entries(rooms, ctx.room.id)
    upcoming: list[Entry] = [entry for entry in entries if not entry.birthday and not entry.is_past()]
    next_date: Entry | None = min(upcoming, key=Entry.sort_key, default=None)
    next_birthday: Entry | None = min((entry for entry in entries if entry.birthday), key=Entry.sort_key, default=None)

    if next_date is None and next_birthday is None:
        await ctx.reply("No upcoming dates for this room.")
        return
    names: dict[str, str] = await display_names(ctx.room) if next_birthday else {}
    lines: list[str] = [date_line(next_date, names) if next_date else color("No upcoming dates for this room.", GREY_COLOR)]
    if next_birthday:
        lines.append(date_line(next_birthday, names))
    await ctx.reply("<br>\n".join(lines), notice=False, markdown=False, ref=entries_ref([entry for entry in (next_date, next_birthday) if entry]))


@plugin.command()
async def date(ctx: CommandContext, *args: str):
    """Display the next date and birthday or a date, or add a date or birthday: `date <name> <date> [description]`"""

    words: list[Word] = words_of(args)
    if not words:
        await show_next(ctx)
    elif len(words) == 1:
        await show_entry(ctx, words[0].text)
    else:
        await add_entry(ctx, words)


def content_bytes(content: str | list) -> int:
    """:return: how many bytes a part of a message takes as homeservers count, characters of other alphabets and emoji up to 4"""
    return len(json.dumps(content, ensure_ascii=False).encode(errors="replace"))


def fitting_lines(entries: list[Entry], names: dict[str, str], max_bytes: int) -> dict[tuple[str, str], str]:
    """
    :param entries: the entries of a room, those to be listed first at the start
    :return: the lines of as many of them as fit into a message, by the entry's kind and key
    """

    lines: dict[tuple[str, str], str] = {}
    size: int = 500  # the first and the last line, and what else the message consists of
    for entry in entries:
        line: str = date_line(entry, names, LISTED_DESCRIPTION_LENGTH)
        # a message has its text twice, as HTML and without, and carries the entries. 20: the numbers and line breaks
        plain: str = html.unescape(re.sub(r"<[^>]*>", "", line))
        size += content_bytes(line) + content_bytes(plain) + content_bytes([entry.kind, carried_key(entry.key)]) + 20
        if size > max_bytes:
            break
        lines[entry.kind, entry.key] = line
    return lines


@plugin.command()
async def dates(ctx: CommandContext, *args: str):
    """List the dates and birthdays of this room, numbered for the other commands"""

    if len(args) > 0:
        await ctx.reply("Usage: `dates`")
        return

    entries: list[Entry] = room_entries(await read_rooms(ctx), ctx.room.id)
    if not entries:
        await react(ctx, "❌")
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
    names: dict[str, str] = await display_names(ctx.room) if counts[2][0] else {}
    # if there are too many for a message, the next ones and then the latest past ones are listed
    past: list[Entry] = []
    upcoming: list[Entry] = recurring[:]
    for entry in single:
        (past if entry.is_past() else upcoming).append(entry)
    upcoming.sort(key=Entry.sort_key)
    fitting: dict[tuple[str, str], str] = fitting_lines(upcoming + past[::-1], names, MAX_ENCRYPTED_LIST_BYTES if ctx.room.encrypted else MAX_LIST_BYTES)
    listed: list[Entry] = [entry for entry in single + recurring if (entry.kind, entry.key) in fitting]
    if len(listed) < len(entries):
        later: int = max(len(upcoming) - len(listed), 0)
        older: int = len(entries) - len(listed) - later
        totals.append("not shown: " + ", ".join(f"{number} {which}" for number, which in ((later, "later"), (older, "past")) if number))
    lines: list[str] = ["<b>Dates of this room</b>"]
    lines += [f"{number}. {fitting[entry.kind, entry.key]}" for number, entry in enumerate(listed, 1)]
    lines.append(f"<i>{' · '.join(totals)}</i>")
    sent = await ctx.reply("<br>\n".join(lines), notice=False, markdown=False, ref=entries_ref(listed, numbered=True))
    # the room's latest list, whose numbers commands refer to without replying
    lists: dict[str, str] = await ctx.data.get("lists") or {}
    await ctx.data.set("lists", lists | {ctx.room.id: sent.id})


@plugin.command()
async def date_edit(ctx: CommandContext, *args: str):
    """Change the date, description or recurrence of a date, or the date of a birthday"""

    usage: str = f"Usage: `{EDIT_USAGE}`, without the name replying to a message showing the date"
    words, options = take_word_options(words_of(args))
    if len(options) > 1 or not (words or options):
        await ctx.reply(usage)
        return

    # the entry of the message replied to, unless the first word names another one
    replied, shown = await replied_message(ctx)
    entry: Entry | None = shown[0] if len(shown) == 1 else None
    if entry is not None and words and not words[0].quoted:
        names: dict[str, str] = await display_names(ctx.room) if entry.birthday else {}
        if words[0].text.lower() in (entry.key.lower(), entry_name(entry, names).lower()):
            words = words[1:]
    if entry is None:
        if not words:
            await ctx.reply(usage)
            return
        if ctx.event.reply_to and not shown:
            # replying to a message that shows no date: the first word may still name one, but probably is the date
            try:
                entry = await find_entry(ctx, words[0].text)
            except UserError:
                given: str = " ".join(word.text for word in words) + "".join(f" --{option}" for option in options)
                await ctx.reply(f"I can't tell which date that message shows. Add its name: `{ctx.bot.command_prefix}date_edit <name> {given}`")
                await react(ctx, "❌")
                return
        else:
            entry = await target(ctx, words[0].text)
            if entry is None:
                return
        words = words[1:]
    if not (words or options):
        await ctx.reply(usage)
        return
    if entry.birthday and options:
        await ctx.reply(f"Birthdays recur yearly and have no description. Usage: `{ctx.bot.command_prefix}date_edit <username> <date>`")
        return
    if not await may_change(ctx, entry):
        return

    # the next occurrence as the entry recurs so far, for a yearly date without a year that doesn't recur yearly anymore
    upcoming: datetime.date | datetime.datetime = entry.upcoming()
    if options:
        entry.repeat = None if options[0] == "once" else options[0]
    description: list[Word] = []
    if words and words[0].text == "-" and not words[0].quoted:
        description = words[1:]
        if not entry.year_known and entry.repeat != "yearly":
            # a yearly date without a year that doesn't recur yearly anymore starts with its next occurrence
            entry.date, entry.year_known = upcoming, True
    elif words:
        read: tuple[tuple[datetime.date | datetime.datetime, bool], int] | None = read_date(words, entry.birthday, entry.repeat)
        if read is None:
            await reply_invalid_date(ctx, " ".join(word.text for word in words[:MAX_DATE_WORDS]))
            return
        (entry.date, entry.year_known), count = read
        description = words[read[1] :]
    elif not entry.year_known and entry.repeat != "yearly":
        entry.date, entry.year_known = upcoming, True
    if description and entry.birthday:
        await ctx.reply(f"Birthdays recur yearly and have no description. Usage: `{ctx.bot.command_prefix}date_edit <username> <date>`")
        return
    if description:
        entry.description = " ".join(word.text for word in description)
        if await too_long(ctx, "", entry.description):
            return

    if not await store_entry(ctx, entry):
        return
    names = await display_names(ctx.room) if entry.birthday else {}
    kind: str = (
        f"Birthday of {escape(shown_name(entry, names))}"
        if entry.birthday
        else f"{entry.repeat.capitalize()} date {escape(shown_name(entry, names))}" if entry.repeat else f"Date {escape(shown_name(entry, names))}"
    )
    await skip_past_reminders(ctx, entry)
    await ctx.reply(f"{kind} changed to {summary(entry, names)}.{past_note(entry)}", ref=entries_ref([entry]))
    await react(ctx, "✅")
    # a date changed to today is reminded of right away
    await post_reminders(ctx)


@plugin.command()
async def date_del(ctx: CommandContext, *args: str):
    """Delete a date or birthday, by its name or number, or replying to a message showing it"""

    words: list[Word] = words_of(args)
    if len(words) > 1:
        await ctx.reply(f"Usage: `{ctx.bot.command_prefix}date_del [<name or number>]`, without the name replying to a message showing the date")
        return

    entry: Entry | None = await target(ctx, words[0].text if words else None)
    if entry is None:
        return
    if not await may_change(ctx, entry):
        return

    rooms: dict[str, dict[str, dict[str, dict]]] = await read_rooms(ctx)
    rooms.get(entry.room, {}).get(entry.kind, {}).pop(entry.key, None)
    await store_rooms(ctx, rooms)
    # a date added again under the same name gets its reminders again
    reminded: dict = await ctx.data.get("reminded") or {}
    if reminded.get(entry.room, {}).get(entry.kind, {}).pop(entry.key, None):
        await ctx.data.set("reminded", reminded)
    await react(ctx, "✅")


@plugin.command()
async def date_add(ctx: CommandContext, *args: str):
    """Deprecated, use `date <name> <date> [description]`"""

    words: list[Word] = words_of(args)
    if len(words) < 2:
        await reply_usage_message(ctx)
        return
    await add_entry(ctx, words)


@plugin.command()
async def date_list(ctx: CommandContext, *args: str):
    """Deprecated, use `dates`"""

    await dates(ctx, *args)


@plugin.command()
async def date_next(ctx: CommandContext, *args: str):
    """Deprecated, use `date`"""

    if len(args) > 0:
        await ctx.reply("Usage: `date`")
        return
    await show_next(ctx)


@plugin.command()
async def date_show(ctx: CommandContext, *args: str):
    """Deprecated, use `date <name>`"""

    words: list[Word] = words_of(args)
    if len(words) != 1:
        await ctx.reply("Usage: `date <name>`")
        return
    await show_entry(ctx, words[0].text)


@plugin.daily("00:00")
async def day_start(ctx: TimerContext):
    """At the start of the day: forget the reminders of past occurrences and when birthdays have been celebrated"""

    last_tada.clear()
    reminded: dict = await ctx.data.get("reminded") or {}
    yesterday: datetime.date = datetime.date.today() - datetime.timedelta(days=1)
    for room in reminded.values():
        for entries in room.values():
            for key in [key for key, state in entries.items() if datetime.date.fromisoformat(state["occurrence"][:10]) < yesterday]:
                del entries[key]
    await ctx.data.set("reminded", {room_id: room for room_id, room in reminded.items() if any(room.values())})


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


async def set_reminded(ctx: Context, entry: Entry, stage: str):
    """
    Remember that a reminder has been posted for the current occurrence of an entry
    """

    reminded: dict = await ctx.data.get("reminded") or {}
    reminded.setdefault(entry.room, {}).setdefault(entry.kind, {})[entry.key] = {"occurrence": encode_date(entry.occurrence()), "stage": stage}
    await ctx.data.set("reminded", reminded)


@plugin.every(REMINDER_CHECK)
async def check_reminders(ctx: TimerContext):
    """Post the reminders of today's entries which are due"""

    await post_reminders(ctx)


async def post_reminders(ctx: Context):
    """
    Post the reminders of today's entries: from the configured reminder_time on, and at the time of dates with a time of day
    """

    entries: list[Entry] = room_entries(await read_rooms(ctx))
    reminded: dict = await ctx.data.get("reminded") or {}
    for entry in entries:
        if not entry.is_today() or not ctx.bot.is_in_room(entry.room) or due_reminder(entry, reminded) is None:
            continue
        # only read again for the few that are due: they might have been changed or reminded of while posting the previous reminder
        if entry not in room_entries(await read_rooms(ctx), entry.room):
            continue
        stage: str | None = due_reminder(entry, await ctx.data.get("reminded") or {})
        if stage is None:
            continue

        years: int | None = entry.years(entry.occurrence())
        try:
            if entry.birthday:
                room: Room | None = room_of(ctx, entry.room)
                member = await room.member(entry.key) if room else None
                user_link: str = member.link() if member else escape(entry.key)
                birthday: str = f"{ordinal(years)} birthday" if years else "birthday"
                # not for birthdays anyone in the room has added for someone else
                everyone: bool = room is not None and await may_mention_room(ctx, room, entry)
                sent = await ctx.send(
                    entry.room, f"🎉 {'@room, it' if everyone else 'It'}'s {user_link}'s {birthday}! 🎉  \n", notice=False, mention_room=everyone
                )
                # post 3 to 6 random emoji
                for emoji in random.sample(celebratory_emoji, random.randint(3, 6)):
                    await sent.react(emoji)
            else:
                if stage == "day":
                    parts: list[str] = [f"{REMINDER_EMOJI} <b>{html.escape(shown_name(entry, {}))}</b> is today"]
                    if entry.has_time:
                        parts.append(f"{entry.occurrence():%H:%M}")
                else:
                    parts = [f"{NOW_EMOJI} <b>{html.escape(shown_name(entry, {}))}</b> is now"]
                parts.append(years_text(entry, entry.occurrence()))
                parts.append(html.escape(shorten(entry.description, MAX_DESCRIPTION_LENGTH)))
                await ctx.send(entry.room, " · ".join(part for part in parts if part), notice=False, markdown=False)
        except MatrixRequestError as err:
            # e.g. rate-limited for too long: it's tried again the next time
            ctx.log.warning(f"dates: could not post the reminder of {entry.key} to {entry.room}: {err}")
            continue
        await set_reminded(ctx, entry, stage)


def mentions(event: Message, user_id: str) -> bool:
    """
    :return: True if a message has been sent by a user, or mentions them: in its m.mentions or by a link to them
    """

    if event.sender == user_id:
        return True
    if user_id in (event.content.get("m.mentions") or {}).get("user_ids", []):
        return True
    formatted: str = event.formatted_body or ""
    return any(f"matrix.to/#/{user}" in formatted for user in (user_id, quote(user_id)))


def names(text: str, display_name: str) -> bool:
    """
    :return: True if a text contains a display name as a word of its own, in any case: "al", "Al!" or "al," for "al", but
             not "verbal"
    """

    return bool(display_name) and re.search(rf"(?<!\w){re.escape(display_name)}(?!\w)", text, re.IGNORECASE) is not None


@plugin.on(Message)
async def birthday_tada(ctx: EventContext[Message]):
    """
    Post a chat effect when a birthday person posts a message, someone mentions them or writes their current display name,
    not more often than every celebration_interval minutes per room
    """

    room_id: str = ctx.room.id
    interval: datetime.timedelta = datetime.timedelta(minutes=ctx.config.celebration_interval)
    if room_id in last_tada and last_tada[room_id] > now() - interval:
        return

    birthdays: list[Entry] = [entry for entry in room_entries(await read_rooms(ctx), room_id) if entry.birthday and entry.is_today()]
    if not birthdays:
        return
    celebrated: bool = any(mentions(ctx.event, entry.key) for entry in birthdays)
    if not celebrated:
        # the display names they have now, which may have changed since their birthdays were added
        display_name: dict[str, str] = await display_names(ctx.room)
        celebrated = any(names(ctx.event.body or "", display_name.get(entry.key, "")) for entry in birthdays)
    if celebrated:
        msgtype: str = random.choice(list(CHAT_EFFECTS))
        await ctx.reply(CHAT_EFFECTS[msgtype], notice=False, markdown=False, msgtype=msgtype)
        last_tada[room_id] = now()
