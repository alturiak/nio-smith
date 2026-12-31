"""
Checks of the dates plugin without a homeserver: what's read to find reminders which are due, dates changed or removed
while others are posted, long lists, and long names and descriptions.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/dates/tests/test_dates.py

Exits with 1 if any check failed.
"""

import asyncio
import datetime
import gc
import json
import os
import sys
import time
from collections.abc import Callable

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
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
        await bot.command(f"!date flux_capacitor tomorrow 19:30 {long[:980]}", room_id=ROOM, sender=MARTY)
        await bot.command(f"!date_edit flux_capacitor {long}", room_id=ROOM, sender=MARTY)
    finally:
        dates.DateDataParser.get_date_data = get_date_data
    check("dateparser gets no long texts", read and max(read) <= 100, read)
    entries: list = dates.room_entries(await dates.read_rooms(bot))
    check("a long description", len(entries) == 1 and entries[0].has_time and entries[0].description == long[:980].strip(), str(entries)[:200])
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
    for quotes in ('"' * 30000, '"a"' * 12000, "„“" * 10000, '""' * 10000 + "a" * 20000):
        started = time.perf_counter()
        words = dates.words_of([quotes])
        check(f"so are many without a space: {quotes[:3]}", time.perf_counter() - started < 0.2, time.perf_counter() - started)


async def test_long_names() -> None:
    """Very long names, stored before there was a limit, are read once for a reply to the list, not for each date it shows"""

    bot: FakeBot = await bot_with("towel")
    entries: dict[str, dict] = {f"{number:03}" + "x" * 60000: {} for number in range(150)}
    keys: list[str] = list(entries)
    check("names carried as a hash are found", [dates.stored_key(entries, dates.carried_key(key)) for key in keys[-2:]] == keys[-2:])
    check("others aren't", dates.stored_key(entries, "towel") is None and dates.stored_key(entries, "sha256:0") is None)
    data: dict = await bot.data.get("dates")
    date: dict = data["rooms"][ROOM]["dates"].pop("towel")
    # the last ones are the next ones, and listed
    data["rooms"][ROOM]["dates"] = {key: date | {"date": day(200 - number)} for number, key in enumerate(keys)}
    await bot.data.set("dates", data)
    await bot.command("!dates", room_id=ROOM, sender=MARTY)
    started: float = time.process_time()
    await bot.command("!date_del nonsense", room_id=ROOM, sender=MARTY, reply_to=bot.sent[-1].event_id)
    check("replies to a list of very long names are read at once", time.process_time() - started < 0.4, time.process_time() - started)


def day(days: int) -> str:
    return str(datetime.date.today() + datetime.timedelta(days=days))


async def bot_storing(entries: dict[str, dict], birthdays: dict[str, dict] | None = None, name: str = "Marty") -> FakeBot:
    """A bot with stored dates, as earlier versions may have stored them"""

    rooms: dict = {ROOM: {"dates": entries, "birthdays": birthdays or {}}}
    data: dict = {"dates": {"version": dates.STORAGE_VERSION, "rooms": rooms}}
    bot = FakeBot(dates.plugin, config=dates.Config(reminder_time="00:00"), data=data, members={ROOM: {MARTY: name}}, power_levels={MARTY: 50})
    await bot.start()
    return bot


async def answer(bot: FakeBot, command: str) -> str:
    before: int = len(bot.sent)
    await bot.command(command, room_id=ROOM, sender=MARTY)
    return "\n".join(sent.text for sent in bot.sent[before:])


async def names_left(bot: FakeBot) -> list[str]:
    stored: dict = (await bot.data.get("dates"))["rooms"].get(ROOM, {})
    return [*stored.get("dates", {}), *stored.get("birthdays", {})]


async def test_long_lists() -> None:
    """Lists too long for a message: the next dates, then the latest past ones, whose numbers work"""

    few: dict[str, dict] = {f"date {number}": {"date": day(number - 50)} for number in range(100)}
    text: str = await answer(await bot_storing(few), "!dates")
    check("a list that fits shows all dates", all(f"<b>{name}</b>" in text for name in few) and "not shown" not in text, text[-200:])

    # 900 past dates, 100 to come, and a birthday, which is the last to come
    birthday: dict[str, dict] = {MARTY: {"date": f"--{day(-1)[5:]}"}}
    for kind, description in (("short", "Great Scott"), ("long", "🎉" * 1000), ("quotes", '"&<\\' * 250)):
        many: dict[str, dict] = {f"d{number:03}": {"date": day(number - 900), "description": description} for number in range(1000)}
        bot = await bot_storing(many, birthday)
        text = await answer(bot, "!dates")
        shown: list[str] = [line.split("<b>")[-1].split("</b>")[0] for line in text.split("\n")[1:-1]]
        size: int = len(json.dumps([text, text], ensure_ascii=False).encode())
        check(f"{kind} descriptions: the list fits into a message", 20000 < len(json.dumps(text, ensure_ascii=False).encode()) < 60000, size)
        check(f"{kind} descriptions: tomorrow's date is listed", "d901" in shown, shown[:3])
        if kind == "short":
            check("dates to come are listed before past ones", shown[-1] == "Marty" and "d999" in shown and "d899" in shown, shown[-3:])
            missing: int = 1001 - len(shown)
            check("the oldest past dates are missing", shown[0] == f"d{missing:03}" and f"not shown: {missing} past</i>" in text, text[-100:])
            await answer(bot, "!date_del 1")
            await answer(bot, f"!date_del {len(shown) - 1}")
            left: list[str] = await names_left(bot)
            check("numbers of the list work", len(left) == 999 and shown[0] not in left and "d999" not in left, len(left))
        else:
            check(f"{kind} descriptions: what's missing is named", " later, 900 past</i>" in text, text[-100:])


async def test_limits() -> None:
    """Names and descriptions too long for the list aren't stored"""

    bot = await bot_storing({})
    for command in (f"!date {'n' * 101} 1.1.2099", f"!date n 1.1.2099 {'d' * 1001}", f"!date_add n 1.1.2099 {'d' * 1001}"):
        text: str = await answer(bot, command)
        check(f"refused: {command[:12]}, {len(command)} characters", "can have at most" in text and not await names_left(bot), text[:200])
    await answer(bot, f"!date {'n' * 100} 1.1.2099 {'d' * 1000}")
    check("the longest name and description are stored", await names_left(bot) == ["n" * 100])
    text = await answer(bot, f"!date_edit n - {'e' * 1001}")
    stored: dict = (await bot.data.get("dates"))["rooms"][ROOM]["dates"]["n" * 100]
    check("date_edit refuses a long description", "can have at most" in text and stored["description"] == "d" * 1000, text[:200])
    # a member's name isn't stored
    long_name: str = "Marty " + "McFly" * 30
    bot = await bot_storing({}, name=long_name)
    await answer(bot, f'!date "{long_name}" 12.06.1968')
    check("birthdays of members with long names", await names_left(bot) == [MARTY])
    check("their names are shortened", len(await answer(bot, "!dates")) < 300)


async def test_stored_long_ones() -> None:
    """Long names and descriptions stored by earlier versions are shown shortened, and can be changed and deleted"""

    twins: dict[str, dict] = {"n" * 30000 + end: {"date": day(1), "repeat": "weekly"} for end in "12"}
    bot = await bot_storing(twins | {"x": {"date": day(2), "description": "d" * 60000}, "y": {"date": day(0), "description": "d" * 60000}})
    await bot.run_timer(dates.check_reminders)
    check("the reminder of a long description is short", len(bot.sent) == 1 and len(bot.sent[0].text) < 1100, [len(sent.text) for sent in bot.sent])
    for command in ("!date", "!date n", "!date x", "!date_del n"):
        text: str = await answer(bot, command)
        check(f"{command} is answered shortened", 0 < len(text) < 1300, len(text))
    check("a hint names the way to delete them", "`!dates` numbers them" in text, text)
    text = await answer(bot, "!dates")
    check("all are listed", text.count("\n") == 5 and len(text) < 1500, len(text))
    check("the list carries no long names", len(json.dumps(bot.sent[-1].ref)) < 500)
    text = await answer(bot, "!date_edit 3 - Great Scott")
    check("they can be changed by number", "changed to" in text and len(text) < 300, text[:300])
    await answer(bot, "!date_del 3")
    check("they can be deleted by number", await names_left(bot) == ["n" * 30000 + "2", "x", "y"])


async def test_amount() -> None:
    """Limits per user and for all dates, which keep what's stored"""

    mine: dict[str, dict] = {f"d{number}": {"date": "2099-01-01", "added_by": MARTY} for number in range(dates.MAX_DATES_PER_USER - 1)}
    bot = await bot_storing(mine | {"older": {"date": "2099-01-01"}})
    await answer(bot, "!date last 1.1.2099")
    check("the last date of a user is stored", "last" in await names_left(bot))
    text: str = await answer(bot, "!date more 1.1.2099")
    check("one more is refused", "You have added 1000 dates" in text and "more" not in await names_left(bot), text)
    await bot.command("!date others 1.1.2099", room_id=ROOM, sender="@doc:example.org")
    check("others still can add dates", "others" in await names_left(bot))
    await answer(bot, "!date_edit d1 - Great Scott")
    check("dates can be changed at the limit", (await bot.data.get("dates"))["rooms"][ROOM]["dates"]["d1"].get("description") == "Great Scott")
    await answer(bot, "!date_del d1")
    await answer(bot, "!date more 1.1.2099")
    check("after deleting one, there's room again", "more" in await names_left(bot))

    # stored by an earlier version, above the limit
    large: dict[str, dict] = {f"d{number}": {"date": "2099-01-01", "description": "x" * 60000} for number in range(170)}
    bot = await bot_storing(large)
    for command in ("!date more 1.1.2099", "!date again 1.1.2099"):
        text = await answer(bot, command)
        check(f"{command}: refused if all dates have too many characters", "no room for more" in text and len(await names_left(bot)) == 170, text)
    full: list[str] = [entry for entry in log.logged if "no more dates are stored" in entry]
    check("which is logged once, with the room", len(full) == 1 and ROOM in full[0], full)
    await answer(bot, "!date_edit d1 - Great Scott")
    check("dates can be shortened", (await bot.data.get("dates"))["rooms"][ROOM]["dates"]["d1"]["description"] == "Great Scott")
    for number in range(2, 9):
        await answer(bot, f"!date_del d{number}")
    await answer(bot, "!date more 1.1.2099")
    check("and deleted, which makes room", "more" in await names_left(bot), len(await names_left(bot)))


async def main() -> None:
    await test_long_texts()
    test_words()
    await test_long_names()
    await test_reads()
    await test_changes()
    await test_long_lists()
    await test_limits()
    await test_stored_long_ones()
    await test_amount()


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected([Expected(r"\S+ \[WARNING\] dates: no more dates are stored, [^\n]*")])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
