"""
Checks of the projects plugin without a homeserver: that lists of very many ideas don't hold up the bot, and how many
ideas and projects there may be.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/projects/tests/test_projects.py

Exits with 1 if any check failed.
"""

import asyncio
import gc
import os
import re
import sys
import time

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import LogWatch  # noqa: E402
from projects import projects  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402

DELOREAN = "!delorean:example"
HILL_VALLEY = "!hillvalley:example"
DOC = "@doc:example"

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool, details: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}{'' if ok else f' {details}'}")
    if not ok:
        failures.append(name)


def made_project(name: str, ideas: int = 0, text: str = "Flux capacitor", resolved: bool = False, rooms: tuple[str, ...] = (DELOREAN,)) -> dict:
    """:return: a project as the plugin stores it, whose ideas have fewer votes the higher their number is"""

    made: dict = {"name": name, "rooms": list(rooms), "owner": DOC, "created": {"by": DOC, "at": projects.now()}, "repo": "", "label": ""}
    made["next_idea"] = ideas + 1
    made["ideas"] = {}
    for number in range(1, ideas + 1):
        idea: dict = {"text": f"{text} {number}", "issue": None, "by": DOC, "at": projects.now(), "votes": [], "repo_votes": ideas - number}
        if resolved:
            idea["resolved"] = {"by": DOC, "at": projects.now(), "as": "done"}
        made["ideas"][str(number)] = idea
    return made


async def started_bot(*made: dict) -> FakeBot:
    members: dict = {DELOREAN: {DOC: "Doc"}, HILL_VALLEY: {DOC: "Doc"}}
    bot = FakeBot(projects.plugin, config=projects.Config(), members=members, power_levels={DOC: 100})
    await bot.start()
    store: dict = projects.new_store() | {"next_id": len(made) + 1, "projects": {str(number): project for number, project in enumerate(made, 1)}}
    await bot.data.set("store", store)
    return bot


async def run(bot: FakeBot, command: str) -> tuple[str, float]:
    """:return: the bot's answer, and how many seconds it took"""

    sent_before: int = len(bot.sent)
    before: float = time.monotonic()
    await bot.command(command, room_id=DELOREAN, sender=DOC)
    return "\n".join(sent.text for sent in bot.sent[sent_before:]), time.monotonic() - before


async def test_long_lists() -> None:
    for resolved in (False, True):
        kind: str = "resolved ideas" if resolved else "ideas"
        bot = await started_bot(made_project("Time machine", 5000, resolved=resolved))
        answer, seconds = await run(bot, "!ideas 1 resolved" if resolved else "!ideas 1")
        shown: list[int] = [int(number) for number in re.findall(r"Flux capacitor (\d+)", answer)]
        check(f"5000 {kind} are listed at once", seconds < 1.5, f"{seconds:.2f} s")
        check(f"as many {kind} as fit into a message are listed", shown == list(range(1, len(shown) + 1)) and len(shown) > 100, len(shown))
        length: int = len(answer)
        check("and not one fewer", projects.MAX_MESSAGE_LENGTH - 200 < length <= projects.MAX_MESSAGE_LENGTH, length)

    bot = await started_bot(made_project("Hoverboard", 5), made_project("Mr. Fusion"), made_project("Almanac", 2))
    answer, _ = await run(bot, "!ideas")
    listed: list[str] = re.findall(r"Flux capacitor \d+", answer)
    check("the overview shows the first ideas of each project", listed == [f"Flux capacitor {n}" for n in (1, 2, 3, 1, 2)], answer)
    check("numbered throughout", [answer.count(projects.number_label(n)) for n in range(6)] == [1, 1, 1, 1, 1, 0], answer)
    answer, _ = await run(bot, "!vote 4")
    check(
        "and a number votes on the idea shown with it",
        "Flux capacitor 1" in answer and (await bot.data.get("store"))["projects"]["3"]["ideas"]["1"]["votes"] == [DOC],
        answer,
    )


async def test_limits() -> None:
    full: dict = made_project("Time machine", projects.MAX_IDEAS - 1)
    bot = await started_bot(full)
    answer, _ = await run(bot, "!idea 1 1.21 gigawatts")
    check("the last idea a project can have is added", answer.startswith("Added to"), answer)
    answer, _ = await run(bot, "!idea 1 Plutonium")
    check("another one is refused", f"has reached {projects.MAX_IDEAS} ideas" in answer and "`!forget <idea>`" in answer, answer)
    await run(bot, "!forget 1 1.21 gigawatts")
    answer, _ = await run(bot, "!idea 1 Plutonium")
    check("until one is deleted", answer.startswith("Added to"), answer)

    known: dict = made_project("Time machine", projects.MAX_IDEAS - 2)
    known["ideas"]["1"] |= {"issue": 1, "by": None}
    issues: dict[int, dict] = {number: {"title": f"Lightning {number}", "votes": 0} for number in range(1, 101)}
    pulled = projects.apply_issues(known, issues)
    numbers: list[int] = [idea["issue"] for idea in known["ideas"].values() if idea["issue"] is not None]
    check("a pull adds issues up to the limit as well", (pulled.added, numbers) == (2, [1, 2, 3]), (pulled.added, numbers))
    check("and still updates those known", known["ideas"]["1"]["text"] == "Lightning 1", known["ideas"]["1"])

    names: list[dict] = [made_project(f"Clock {number}") for number in range(projects.MAX_PROJECTS)]
    bot = await started_bot(*names[1:])
    answer, _ = await run(bot, "!project add Clock tower")
    check("the last project a room can show is added", "registered as" in answer, answer)
    answer, _ = await run(bot, "!project add Twin Pines")
    check("another one is refused", f"already shows {projects.MAX_PROJECTS} projects" in answer, answer)

    bot = await started_bot(*(clock | {"rooms": [HILL_VALLEY]} for clock in names), made_project("Twin Pines"))
    answer, _ = await run(bot, f"!project share {projects.MAX_PROJECTS + 1} {HILL_VALLEY}")
    check("nor can one be shared with a room showing that many", f"already shows {projects.MAX_PROJECTS} projects" in answer, answer)


asyncio.run(test_long_lists())
asyncio.run(test_limits())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected([])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
