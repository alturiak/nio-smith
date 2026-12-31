"""
Checks of the xkcd plugin's search with a made-up archive, without a homeserver and without asking xkcd.com.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/xkcd/tests/test_xkcd.py

Exits with 1 if any check failed.
"""

import asyncio
import os
import sys
import time

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import LogWatch  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from xkcd import xkcd  # noqa: E402

ROOM = "!heart-of-gold:example"
ARTHUR = "@arthur:example"
TITLES: list[str] = ["Python", "Space Typography", "Spacetime Soccer", "Rejected Space Mission Profiles", "Compiling"]

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


async def main() -> None:
    # as many as there are, the first ones are found
    xkcd.archive = list(enumerate(TITLES + [f"Science of the stars, part {number}" for number in range(3300)], 1))
    xkcd.archive_time = time.monotonic()

    async def found(text: str) -> list[int]:
        return [number for number, _ in await xkcd.search_comics(text.split()) or []]

    for text, numbers in {
        "space": [2, 3, 4],
        "space mission": [4],
        "mission space": [4],
        "space space": [2, 3, 4],
        "PYTHON": [1],
        "pyth": [1],
        "zyzzyva": [],
    }.items():
        check(f"search for {text}", await found(text) == numbers, await found(text))

    # in the event loop, whatever anybody writes
    for name, text in {"one word": "s " * 30000, "many words": " ".join(f"s{number}" for number in range(10000)), "a long word": "s" * 60000}.items():
        begin: float = time.monotonic()
        numbers = await found(text)
        check(
            f"60000 characters, {name}: answered at once", time.monotonic() - begin < 0.5 and not numbers, (f"{time.monotonic() - begin:.1f} s", len(numbers))
        )

    bot = FakeBot(xkcd.plugin, config=xkcd.Config(), members={ROOM: {ARTHUR: "Arthur"}}, power_levels={ARTHUR: 0})
    await bot.command("!xkcd " + "s " * 1000, room_id=ROOM, sender=ARTHUR)
    check("long search: no comic found", len(bot.sent) == 1 and bot.sent[0].text.startswith("No comic found for"), bot.texts())


asyncio.run(main())
unexpected: list[str] = log.unexpected()
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
