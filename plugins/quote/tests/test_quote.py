"""
Checks of the quote plugin without a homeserver: when replacing nicknames makes a copy of the plugin's data,
quotes that are too long aren't added, and those stored by earlier versions are shown shortened.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/quote/tests/test_quote.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import html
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


async def answer(bot: FakeBot, command: str) -> str:
    """The bot's answer to a command"""

    bot.sent.clear()
    await bot.command(command, room_id=ROOM, sender=RIPLEY)
    sent = bot.sent[-1]
    return sent.text + (sent.options.expanded or "")


def message_bytes(shown: str) -> int:
    """Messages have their text twice, as HTML and as plain text"""

    return len(json.dumps([shown.replace('"', "&quot;"), html.unescape(shown)], ensure_ascii=False).encode())


def message(nick: str, text: str) -> dict:
    return {"type": "message", "nick": nick, "text": text}


async def bot_storing(*lines: list[dict]) -> FakeBot:
    """A bot with quotes stored by an earlier version"""

    bot = FakeBot(quote.plugin, config=quote.Config(), members={ROOM: {RIPLEY: "Ripley"}}, power_levels={RIPLEY: 100})
    await bot.start()
    stored: dict = {str(number): {"lines": quote_lines} for number, quote_lines in enumerate(lines, start=1)}
    await bot.data.set("store", {"version": 3, "next_id": len(lines) + 1, "rooms": {ROOM: {"quotes": stored, "settings": {}}}})
    return bot


async def test_limits() -> None:
    bot = await bot_storing([message("Ripley", "Hello crew")])
    too_long: str = "That's too long for a quote"
    check("5001 characters aren't added", too_long in await answer(bot, "!quote_add <Ripley> " + "x" * 4995))
    check("101 lines aren't added", too_long in await answer(bot, "!quote_add " + " | ".join(["<Ripley> x"] * 101)))
    check("a nickname counts", too_long in await answer(bot, "!quote_add " + "x" * 5000 + " y"))
    check("5001 characters don't replace a quote", too_long in await answer(bot, "!quote_replace 1 <Ripley> " + "x" * 4995))
    check("nothing has been stored", list((await bot.data.get("store"))["rooms"][ROOM]["quotes"]) == ["1"] and "Hello crew" in await answer(bot, "!quote 1"))
    check("5000 characters are added", "Quote 2 added" in await answer(bot, "!quote_add <Ripley> " + "x" * 4994))
    check("they're shown in full", "x" * 4994 + "  \n" in await answer(bot, "!quote 2"))
    check("100 lines are added", "Quote 3 added" in await answer(bot, "!quote_add " + " | ".join(["<Ripley> x"] * 100)))
    shown: str = await answer(bot, "!quote 3")
    check("they're shown in full", shown.count("Ripley") == 100 and "more lines" not in shown, shown[-100:])


async def test_stored_long_ones() -> None:
    for name, character in (("letters", "x"), ("umlauts", "ü"), ("emoji", "🎉"), ("ampersands", "&"), ("quotation marks", '"'), ("asterisks", "*")):
        bot = await bot_storing([message("Ripley", character * 60000), message("Ash", "end")], [message(character * 60000, "x")])
        for command in (
            "!quote 1",
            "!quote 2",
            "!quote_del_annotations 1",
            "!quote_replace 1 <Ash> short",
            "!quote_undo 1",
            "!quote_stats",
            "!quote_stats full",
        ):
            shown = await answer(bot, command)
            check(f"{name}: {command} fits into a message", message_bytes(shown) < 65000, len(shown))
        check(f"{name}: what's missing is said", "… and 1 more line  " in await answer(bot, "!quote 1"))
    bot = await bot_storing([message("Ripley", f"line {number}") for number in range(120)])
    shown = await answer(bot, "!quote 1")
    check("the first 100 lines are shown", "line 99 " in shown and "line 100" not in shown and "… and 20 more lines" in shown)
    bot = await bot_storing(*[[message(f"nick {number} {line}", "x") for line in range(100)] for number in range(30)])
    shown = await answer(bot, "!quote_stats full")
    check("quote_stats full lists as many as fit", len(shown) < 31000 and " more  \n" in shown, len(shown))


async def main() -> None:
    await test_replace_nick()
    await test_limits()
    await test_stored_long_ones()


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected([Expected(r"\S+ \[WARNING\] quote: could not back up the data before replacing nicks: [^\n]*")])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
