"""
Checks of the quote plugin without a homeserver: when replacing nicknames makes a copy of the plugin's data,
quotes that are too long aren't added, and those stored by earlier versions are shown shortened,
how many quotes and earlier versions of them are kept, and that searches don't keep the bot from answering,
and how many reactions are stored.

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
import time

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


async def bot_with_quotes(number: int, text: str = "hi", by: str = RIPLEY) -> FakeBot:
    """A bot with `number` quotes, each added by `by`"""

    bot = FakeBot(quote.plugin, config=quote.Config(), members={ROOM: {RIPLEY: "Ripley"}}, power_levels={RIPLEY: 100})
    await bot.start()
    stored = {str(i): {"lines": [message("a", text)], "added": {"by": by, "at": "2020-01-01T00:00:00+00:00"}} for i in range(1, number + 1)}
    await bot.data.set("store", {"version": 3, "next_id": number + 1, "rooms": {ROOM: {"quotes": stored, "settings": {}}}})
    return bot


async def test_amount() -> None:
    """Limits on the number of quotes per user, their total size, and the earlier versions kept"""

    bot = await bot_with_quotes(1000 - 1)
    check("the last quote of a user is added", "added" in await answer(bot, "!quote_add <a> hi"))
    check("one more is refused", "at most 1000 are possible" in await answer(bot, "!quote_add <a> no"))
    await answer(bot, "!quote_del 1")
    check("after deleting one, there's room again", "added" in await answer(bot, "!quote_add <a> ok"))

    bot = await bot_with_quotes(210, text="z" * 60000, by="@other:example")
    check("adding is refused when all quotes are too large", "no room for more quotes" in await answer(bot, "!quote_add <a> no"))
    check("replacing one by a longer one, too", "no room for more quotes" in await answer(bot, "!quote_replace 1 <a> short"))
    check("and replacing nicknames", "no room for more quotes" in await answer(bot, "!quote_replace_nick a b"))
    check("without a copy of the data", not bot.store.backups)
    check("quotes above the limit are kept and posted", "Quote 1" in await answer(bot, "!quote 1"))

    bot = await bot_storing([message("a", "hi")])
    for version in range(10 + 5):
        await answer(bot, f"!quote_replace 1 <a> v{version}")
    history = (await bot.data.get("store"))["rooms"][ROOM]["quotes"]["1"].get("history", [])
    check("at most MAX_HISTORY earlier versions are kept", len(history) == 10, len(history))
    empty = {"lines": [{"type": "annotation", "text": ""}] * 100}
    check("empty lines count, too", quote.quote_characters(empty) == quote.CHARACTERS_PER_QUOTE + 100 * quote.CHARACTERS_PER_LINE)
    check("the quote can still be undone", "Quote 1" in await answer(bot, "!quote_undo 1"))

    # each change keeps the version before it: they must not get past the limit either
    limit, quote.MAX_TOTAL_CHARACTERS = getattr(quote, "MAX_TOTAL_CHARACTERS", 0), 20000
    bot = await bot_storing([message("a", "hi")])
    answers = [await answer(bot, f"!quote_replace 1 <a> {version}{'x' * 4000}") for version in range(8)]
    check("changes are refused at the limit", ["no room for more" in shown for shown in answers] == [False] * 4 + [True] * 4, answers)
    check("deleting still works", "no room" not in await answer(bot, "!quote_del 1"))
    quote.MAX_TOTAL_CHARACTERS = limit


async def test_searches() -> None:
    bot = await bot_storing([message("Ripley", "I came here to drink milk")], [message("Ash", "Übung"), message("Kane", "MILK it")], [message("Kane", "no")])
    check("each term may be in another line or nickname", "2: " in await answer(bot, "!quote_search milk ash ÜBUNG"))
    check("terms aren't found across lines", "No quote found" in await answer(bot, '!quote_search "übung milk"'))
    check("the order is kept", "1: &lt;Ripley&gt; I came here to drink milk  \n2: &lt;Kane&gt; MILK it" in await answer(bot, "!quote_search milk"))
    check("a match by its number", "Match 2 of 2" in await answer(bot, "!quote milk 2"))
    check("a term given again counts once", "**2 quotes match** milk:" in await answer(bot, "!quote_search" + " milk MILK" * 1000))
    check("as many characters as possible", "No quote found" in await answer(bot, "!quote " + "x" * 500))
    for command in ("quote", "quote_search"):
        shown = await answer(bot, f"!{command} " + "x" * (500 + 1))
        check(f"{command}: one more is refused", "too much to search for: 501 characters, at most 500" in shown, shown)

    lines = [message("Ripley", "a" * 4900 + "b")]
    store = await bot.data.get("store")
    store["rooms"][ROOM]["quotes"] = {str(number): {"lines": lines} for number in range(1, 1001)}
    await bot.data.set("store", store)
    turns = 0

    async def others() -> None:
        nonlocal turns
        while True:
            await asyncio.sleep(0.001)
            turns += 1

    task = asyncio.create_task(others())
    words = " ".join("a" * number + "b" for number in range(12, 32))
    check("a search of 1000 long quotes finds them", "1000 quotes match" in await answer(bot, f"!quote_search {words}"))
    task.cancel()
    check("the bot goes on during a search", turns > 5, turns)


async def test_stats() -> None:
    bot = await bot_storing([message("Ripley", "a"), message("Ripley", "b"), message("Ash", "c")], [message("Ripley", "d")])
    shown = await answer(bot, "!quote_stats")
    check("a quote counts once for a nickname", "Ripley: 2 (1, 2)" in shown and "Ash: 1 (1)" in shown, shown)


async def test_reaction_limits() -> None:
    """Reactions are stored up to limits, and those above them removed at the start"""

    attic: str = "!sulaco:example"
    bot = await bot_storing([message("Ripley", "a")])
    await answer(bot, "!quote 1")
    posted: str = bot.sent[-1].event_id

    async def react(*keys: str, sender: str = RIPLEY) -> dict[str, list[str]]:
        for key in keys:
            await bot.react(posted, key, room_id=ROOM, sender=sender)
        return (await bot.data.get("store"))["rooms"][ROOM]["quotes"]["1"].get("reactions", {})

    emoji: list[str] = [chr(0x1F400 + number) for number in range(60)]
    check("a long reaction isn't stored", await react("x" * 101, "👍" * 101, " 1") == {})
    check("one of 100 characters is", list(await react("x" * 100)) == ["x" * 100])
    stored = await react(*emoji[:20])
    check("at most 10 different ones per user", list(stored) == ["x" * 100, *emoji[:9]], stored)
    stored = await react(emoji[0], sender="@ash:example")
    check("others can still react", stored[emoji[0]] == [RIPLEY, "@ash:example"], stored)
    for user in range(8):
        await react(*(f"nonsense {chr(97 + user)}{chr(97 + number)}" for number in range(10)), sender=f"@{user}:example")
    stored = await react("👍", sender="@kane:example")
    check("at most 50 texts, which don't keep out emoji", len(stored) == 60 and stored["👍"] == ["@kane:example"], len(stored))
    for user in range(8):
        await react(*emoji[user * 7 : user * 7 + 7], sender=f"@emoji{user}:example")
    stored = await react(emoji[59], sender="@kane:example")
    check("at most 50 emoji", len(stored) == 100 and emoji[59] not in stored, len(stored))
    stored = await react(emoji[3], "👍", sender="@late:example")
    check("those stored already can be used by anyone", "@late:example" in stored[emoji[3]] and "@late:example" in stored["👍"], stored)

    bot = await bot_storing([message("Ripley", "a")])
    await answer(bot, "!quote 1")
    posted = bot.sent[-1].event_id
    quote.reactions_minute, quote.reactions_seconds = int(time.monotonic() // 60), 9.0
    stored = await react("👍")
    check("reactions are stored while there's time", list(stored) == ["👍"], stored)
    quote.reactions_minute, quote.reactions_seconds = int(time.monotonic() // 60), 10.0
    stored = await react("🎉")
    check("none once they've taken too long", list(stored) == ["👍"] or time.monotonic() % 60 < 1, stored)
    quote.reactions_minute -= 1
    stored = await react("🎉")
    check("again in the next minute", list(stored) == ["👍", "🎉"], stored)

    for name, limit in (("MAX_REACTIONS_BY_USER", 2), ("MAX_REACTION_CHARACTERS", 100)):
        before: int = getattr(quote, name)
        setattr(quote, name, limit)
        check(f"{name}: no more", "😂" not in await react("😂"))
        setattr(quote, name, before)
        check(f"{name}: below it", "😂" in await react("😂"))
        store: dict = await bot.data.get("store")
        store["rooms"][ROOM]["quotes"]["1"]["reactions"].pop("😂")
        await bot.data.set("store", store)

    store = await bot.data.get("store")
    users: list[str] = [RIPLEY, "@ash:example"]
    many: dict = {
        "x" * 101: users,
        **{f"text {chr(0x4E00 + number)}": [RIPLEY] for number in range(70)},
        **{one: [RIPLEY] for one in emoji},
        "🎉": users,
        "a": users,
    }
    store["rooms"][attic] = {"quotes": {"2": {"lines": [message("Ash", "b")], "added": {"by": RIPLEY, "at": None}, "reactions": many}}}
    await bot.data.set("store", store)
    for writable in (False, True):
        backup = bot.store.backup
        if not writable:

            def full(values: dict) -> str:
                raise OSError("No space left on device")

            bot.store.backup = full
        await bot.start()
        bot.store.backup = backup
        stored = (await bot.data.get("store"))["rooms"][attic]["quotes"]["2"]["reactions"]
        if not writable:
            check("nothing is removed without a copy", stored == many, len(stored))
    check("surplus ones are removed at the start", len(stored) == 100 and "x" * 101 not in stored, len(stored))
    check("the most used ones are kept", stored["🎉"] == users and stored["a"] == users, stored)
    check("a copy is kept", len(bot.store.backups) == 1, len(bot.store.backups))
    await bot.start()
    check("only once", len(bot.store.backups) == 1, len(bot.store.backups))


async def main() -> None:
    await test_replace_nick()
    await test_limits()
    await test_stored_long_ones()
    await test_amount()
    await test_searches()
    await test_stats()
    await test_reaction_limits()


asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected(
    [
        Expected(r"\S+ \[WARNING\] quote: no more quotes are stored, all together have more than [^\n]*"),
        Expected(r"\S+ \[WARNING\] quote: no more reactions are stored[^\n]*"),
        Expected(r"\S+ \[WARNING\] quote: \d+ reactions are too long or too many for a quote, but are kept, [^\n]*"),
        Expected(r"\S+ \[WARNING\] quote: removed \d+ reactions which are too long or too many for a quote[^\n]*"),
        Expected(r"\S+ \[WARNING\] quote: could not back up the data before replacing nicks: [^\n]*"),
    ]
)
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
