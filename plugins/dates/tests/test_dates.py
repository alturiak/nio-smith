"""
Checks of the dates plugin's reminders without a homeserver: what's read to find those which are due, and dates changed or
removed while others are posted.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/dates/tests/test_dates.py

Exits with 1 if any check failed.
"""

import asyncio
import datetime
import gc
import os
import sys
import time
from collections.abc import Callable

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import LogWatch  # noqa: E402
from dates import dates  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402

ROOM = "!hill-valley:example"
MARTY = "@marty:example"

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


async def bot_with(*names: str) -> FakeBot:
    """A bot with dates of today, whose reminders are due and haven't been posted"""

    bot = FakeBot(dates.plugin, config=dates.Config(reminder_time="00:00"), members={ROOM: {MARTY: "Marty"}})
    await bot.start()
    for name in names:
        await bot.command(f"!date {name} {datetime.date.today()} Great Scott", room_id=ROOM, sender=MARTY)
    # adding a date of today posts its reminder right away
    await bot.data.delete("reminded")
    return bot


async def reminders(bot: FakeBot) -> list[str]:
    """Check for reminders which are due, as the timer does: the names of the dates reminded of"""

    bot.sent.clear()
    await bot.run_timer(dates.check_reminders)
    return [sent.text.split("<b>")[1].split("</b>")[0] for sent in bot.sent if "</b> is today" in sent.text]


def while_posting(bot: FakeBot, change: Callable[[dict[str, dict]], object]) -> None:
    """Change the room's stored dates while the bot posts the next reminder"""

    send = bot.host.send

    async def send_and_change(*args) -> str:
        bot.host.send = send
        event_id: str = await send(*args)
        stored: dict = await bot.data.get("dates")
        change(stored["rooms"][ROOM]["dates"])
        await bot.data.set("dates", stored)
        return event_id

    bot.host.send = send_and_change


async def test_reads() -> None:
    reads: list[None] = []
    read_rooms = dates.read_rooms

    async def counted(ctx):
        reads.append(None)
        return await read_rooms(ctx)

    names: list[str] = [f"clock_tower_{i}" for i in range(20)]
    bot = await bot_with(*names)
    dates.read_rooms = counted
    try:
        posted: list[str] = await reminders(bot)
        check("all reminders are posted", posted == names, posted)
        check("the dates are read again before each reminder", len(reads) == 1 + len(names), len(reads))
        reads.clear()
        posted = await reminders(bot)
        check("reminders are posted once", not posted, posted)
        check("the dates are read once if no reminder is due", len(reads) == 1, len(reads))
    finally:
        dates.read_rooms = read_rooms


async def test_changes() -> None:
    bot = await bot_with("delorean", "hoverboard", "almanac")
    while_posting(bot, lambda stored: stored.pop("hoverboard"))
    posted: list[str] = await reminders(bot)
    check("no reminder of a date removed while another was posted", posted == ["delorean", "almanac"], posted)

    bot = await bot_with("delorean", "hoverboard")
    while_posting(bot, lambda stored: stored["hoverboard"].update(date=str(datetime.date.today() + datetime.timedelta(days=3))))
    posted = await reminders(bot)
    check("no reminder of a date moved while another was posted", posted == ["delorean"], posted)
    posted = await reminders(bot)
    check("nor with the next check", not posted, posted)


async def test_long_texts() -> None:
    bot = await bot_with()
    long: str = "mo,1:1," * 8000
    read: list[int] = []
    get_date_data = dates.DateDataParser.get_date_data

    def reading(self, text: str, *args):
        read.append(len(text))
        return get_date_data(self, text, *args)

    dates.DateDataParser.get_date_data = reading
    try:
        for text in (long, f"{long} a b c d e", f'"{long}"', f"“{long}”"):
            await bot.command(f"!date x {text}", room_id=ROOM, sender=MARTY)
            check("long texts aren't dates", "as a date" in bot.sent[-1].text and not dates.room_entries(await dates.read_rooms(bot)), bot.sent[-1].text[:200])
        await bot.command(f"!date flux_capacitor tomorrow 19:30 {long}", room_id=ROOM, sender=MARTY)
        await bot.command(f"!date_edit flux_capacitor {long}", room_id=ROOM, sender=MARTY)
    finally:
        dates.DateDataParser.get_date_data = get_date_data
    check("dateparser gets no long texts", read and max(read) <= 100, read)
    entries: list = dates.room_entries(await dates.read_rooms(bot))
    check("a long description", len(entries) == 1 and entries[0].has_time and entries[0].description == long, str(entries)[:200])
    longest: str = "Wednesday, 25 September 2030 at 07:30:15 pm UTC+02:00"
    check("a long date", dates.read_date(dates.words_of([f'"{longest}"']), False, None) is not None)


def test_words() -> None:
    for text, expected in (
        ('"launch day" "in 3 days" 42', ["*launch day", "*in 3 days", "42"]),
        ("“launch day” „in 3 days“ „42”", ["*launch day", "*in 3 days", "*42"]),
        ("„flux capacitor", ["flux", "capacitor"]),
        ("Don't „panic” „now", ["Don't", "*panic", "now"]),
        ('"" a"b c" " "x"y', ["*", 'a"b', "c", "* ", 'x"y']),
        ('„a“b „ “ "', ["*a", "b", "* "]),
    ):
        words: list[str] = [f"{'*' if word.quoted else ''}{word.text}" for word in dates.words_of(text.split(" "))]
        check(f"words of {text}", words == expected, words)
    started: float = time.perf_counter()
    dates.words_of(["„"] * 16000)
    check("many quotes that aren't closed are read at once", time.perf_counter() - started < 0.5, time.perf_counter() - started)


async def main() -> None:
    await test_long_texts()
    test_words()
    await test_reads()
    await test_changes()


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected()
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
