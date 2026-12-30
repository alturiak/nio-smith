"""
Checks of the quote plugin without a homeserver: when replacing nicknames makes a copy of the plugin's data.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/quote/tests/test_quote.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import json
import os
import sys

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from quote import quote  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402

ROOM = "!nostromo:example"
RIPLEY = "@ripley:example"

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


async def test_replace_nick() -> None:
    bot = FakeBot(quote.plugin, config=quote.Config(), members={ROOM: {RIPLEY: "Ripley"}}, power_levels={RIPLEY: 50})
    await bot.start()

    async def run(command: str) -> str:
        bot.sent.clear()
        await bot.command(command, room_id=ROOM, sender=RIPLEY)
        return "\n".join(sent.text for sent in bot.sent)

    await run("!quote_add <Dallas> Something has attached itself to him")
    added: str = json.dumps(await bot.data.get("store"))
    answer: str = await run("!quote_replace_nick Parker Brett")
    check("replacing a nickname no quote has answers as before", "**0** occurrences" in answer, answer)
    check("and makes no copy of the data", not bot.store.backups, len(bot.store.backups))

    answer = await run("!quote_replace_nick Dallas Kane")
    check("a nickname is replaced", "**1** occurrences" in answer, answer)
    copies = [json.dumps(values.get("store")) for values in bot.store.backups]
    check("after one copy of the data as it was before", copies == [added], copies)

    def full_disk(_) -> str:
        raise OSError(28, "No space left on device")

    bot.store.backup = full_disk
    before: str = json.dumps(await bot.data.get("store"))
    answer = await run("!quote_replace_nick Kane Ash")
    check("nothing is replaced if the copy fails", "nicks not replaced" in answer and json.dumps(await bot.data.get("store")) == before, answer)


asyncio.run(test_replace_nick())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected([Expected(r"\S+ \[WARNING\] quote: could not back up the data before replacing nicks: [^\n]*")])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
