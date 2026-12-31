"""
Checks of the pick plugin without a homeserver: lists, ranges, chances and placeholders.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/pick/tests/test_pick.py

Exits with 1 if any check failed.
"""

import asyncio
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
from pick import pick  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402

ROOM = "!planet-express:example"
FRY = "@fry:example"
SAFE = "@safe:example"
USAGE = "Usage: `!pick <item>, <item>, ... [: <message>]`"

failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


async def answers(command: str, times: int = 1, sender: str = FRY) -> Counter:
    """What the bot answers to a command sent several times, with escaped characters as shown"""

    bot = FakeBot(pick.plugin, members={ROOM: {FRY: "Fry", SAFE: "100%safe %s"}})
    bot.room_names[ROOM] = "50%cool"
    for _ in range(times):
        await bot.command(command, room_id=ROOM, sender=sender)
    return Counter(re.sub(r"&#(\d+);", lambda match: chr(int(match[1])), sent.current) for sent in bot.sent)


async def picked(items: str, times: int = 200) -> Counter:
    return await answers(f"!pick {items}: = %n", times)


async def main() -> None:
    for command in ("!pick", "!pick ,", "!pick , ,", "!pick : is it", "!pick , : %s"):
        check(f"usage for {command}", set(await answers(command)) == {USAGE}, await answers(command))

    texts = await answers("!pick a, b,", 300)
    check("comma at the end", all(re.search(r"\*\*[aAbB]\*\*", text) for text in texts), texts)
    texts = await answers("!pick a,, b: wins", 100)
    check("two commas in a row", set(texts) == {"**a** wins", "**b** wins"}, texts)
    texts = await answers("!pick a, b,: wins, %u", 100)
    check("empty item with a message without a place for it", set(texts) == {"**a** wins, Fry", "**b** wins, Fry"}, texts)
    texts = await answers("!pick , not: the cake is %s a lie", 100)
    check("empty item with a place for it", set(texts) == {"the cake is a lie", "the cake is **not** a lie"}, texts)
    texts = await answers("!pick 10:30, 11:00", 100)
    check("colons in items", all(re.search(r"10:30|11:00", text) for text in texts), texts)

    texts = await answers("!pick 100%natural, 100%natural: %s %S %n %N")
    check("placeholders in items", set(texts) == {"**100%natural** **100%NATURAL** 100%natural 100%NATURAL"}, texts)
    texts = await answers("!pick %u%c%s: %n by %u in %c", sender=SAFE)
    check("placeholders in names", set(texts) == {"%u%c%s by 100%safe %s in 50%cool"}, texts)

    for items, numbers in {
        "1..3": {"1", "2", "3"},
        "3..3": {"3"},
        "-2..1": {"-2", "-1", "0", "1"},
        "01..10;3": {"01", "04", "07", "10"},
        "-01..1": {"-01", "00", "01"},
        "1..9;4": {"1", "5", "9"},
        "1..5;0": {"1..5;0"},
        "5..1": {"5..1"},
        "1.5": {"1.5"},
        "1.." + "9" * 19: {"1.." + "9" * 19},
        "1.." + "9" * 400: {"1.." + "9" * 400},
    }.items():
        texts = await picked(items)
        check(f"range {items[:30]}", set(texts) == {f"= {number}" for number in numbers}, texts)
    for start, stop in ((1, 2000), (0, 10**18 - 1), (1 - 10**18, 10**18 - 1)):
        values = [int(text[2:]) for text in await picked(f"{start}..{stop}")]
        check(f"range {start}..{stop}", len(set(values)) > 100 and all(start <= value <= stop for value in values), values)

    # one in ten: less than 100 or more than 300 of 2000 have a chance below 1 in 10^12
    texts = await picked("1..9, x", 2000)
    check("a range counts as many items", 100 <= texts["= x"] <= 300, texts)

    texts = await answers(f"!pick {'%n' * 400} {'%N' * 400}: {'%s' * 400}")
    check("too long", set(texts) == {"That's too long, try fewer or shorter words."}, str(texts)[:200])


asyncio.run(main())
sys.exit(1 if failures else 0)
