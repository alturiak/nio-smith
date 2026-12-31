"""
Checks of the projects plugin without a homeserver: that lists of very many ideas don't hold up the bot, how many
ideas and projects there may be, and how many requests a local server answering like Forgejo gets.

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
from typing import Any

from aiohttp import web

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


async def started_bot(*made: dict, **options: Any) -> FakeBot:
    members: dict = {DELOREAN: {DOC: "Doc"}, HILL_VALLEY: {DOC: "Doc"}}
    bot = FakeBot(projects.plugin, config=projects.Config(**options), members=members, power_levels={DOC: 100})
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


class Forgejo:
    """Answers like Forgejo's API for any repository, all with the same issues"""

    def __init__(self) -> None:
        self.states: dict[int, str] = {}
        self.asked: list[str] = []
        self.status: int = 200
        self.headers: dict[str, str] = {}
        self.more: int = 0
        """entries sent beyond those asked for"""

    async def __aenter__(self) -> "Forgejo":
        app = web.Application()
        app.router.add_get("/api/v1/repos/doc/{repo}/issues", self.issues)
        app.router.add_get("/api/v1/repos/doc/{repo}/issues/{number}", self.issue)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url: str = f"http://127.0.0.1:{self.runner.addresses[0][1]}"
        for kept in ("HOSTS", "SHARED", "PULLS"):
            getattr(projects, kept, {}).clear()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.runner.cleanup()

    def entry(self, number: int) -> dict:
        return {"number": number, "title": f"Issue {number}", "state": self.states[number], "reactions": {"+1": 0}, "body": ["Great Scott"] * 50}

    def answer(self, content: Any) -> web.Response:
        return web.json_response(content if self.status == 200 else {}, status=self.status, headers=self.headers)

    async def issues(self, request: web.Request) -> web.Response:
        state: str = request.query.get("state", "open")
        self.asked.append(state)
        page, size = int(request.query.get("page", 1)), int(request.query.get("limit", 50))
        found: list[int] = [number for number in sorted(self.states) if state in ("all", self.states[number])]
        return self.answer([self.entry(number) for number in found[(page - 1) * size : page * size + self.more]])

    async def issue(self, request: web.Request) -> web.Response:
        number = int(request.match_info["number"])
        self.asked.append(f"#{number}")
        return self.answer(self.entry(number)) if number in self.states else web.json_response({}, status=404)

    def requests(self) -> tuple[int, int, int]:
        """:return: how often open issues, all changed ones and single ones were asked for since the last call"""
        asked, self.asked = self.asked, []
        return asked.count("open"), asked.count("all"), sum(1 for what in asked if what.startswith("#"))


async def pulling_bot(*made: dict) -> FakeBot:
    return await started_bot(*made, allow_private_addresses=True)


def with_issues(name: str, url: str, numbers: range) -> dict:
    """:return: a project with ideas naming some issues"""
    made: dict = made_project(name, len(numbers)) | {"repo": url}
    for idea, number in zip(made["ideas"].values(), numbers):
        idea |= {"issue": number, "by": None}
    return made


async def test_requests() -> None:
    async with Forgejo() as forgejo:
        forgejo.states = {number: "open" for number in range(1, 41)}
        bot = await pulling_bot(with_issues("Time machine", f"{forgejo.url}/doc/delorean", range(1, 41)))
        await run(bot, "!project pull 1")
        forgejo.requests()
        for number in range(1, 31):
            forgejo.states[number] = "closed"
        answer, _ = await run(bot, "!project pull 1")
        check("closed issues are noticed", "30 closed" in answer, answer)
        asked = forgejo.requests()
        check("with one request for all of them", asked == (1, 1, 0), asked)
        for _ in range(8):
            answer, _ = await run(bot, "!project pull 1")
        asked = forgejo.requests()
        check("many pulls by commands send few requests", asked[0] <= 1 and sum(asked) <= 2, asked)
        check("and tell from when their answer is", re.search(r"0 updated, as of \d\d:\d\d\.$", answer) is not None, answer)

    async with Forgejo() as forgejo:
        bot = await pulling_bot(with_issues("Time machine", f"{forgejo.url}/doc/delorean", range(5000, 5030)))
        counts: list[int] = []
        for _ in range(3):
            await run(bot, "!project pull 1")
            counts.append(forgejo.requests()[2])
        check("issues that don't exist are asked for once, some with each pull", counts == [projects.MAX_ASKED, 30 - projects.MAX_ASKED, 0], counts)

        made: list[dict] = [with_issues(f"Clock {number}", f"{forgejo.url}/doc/clock", range(0)) for number in range(4)]
        bot = await pulling_bot(*made)
        await bot.run_timer(projects.pull_repositories)
        asked = forgejo.requests()
        check("projects with the same repository share an automatic pull", asked == (1, 0, 0), asked)

    async with Forgejo() as forgejo:
        forgejo.states = {number: "closed" for number in range(1, 51)}
        forgejo.more = 1000
        for number in range(51, 1000):
            forgejo.states[number] = "open"
        made = with_issues("Time machine", f"{forgejo.url}/doc/delorean", range(2000, 2003))
        made["pull"] = {"at": projects.now(), "error": None, "since": int(time.time()), "open": [2000, 2001, 2002]}
        bot = await pulling_bot(made)
        await run(bot, "!project pull 1")
        kept: list[dict] = [fetched.issues for key, fetched in projects.SHARED.items() if isinstance(key[2], int)]
        ok: bool = len(kept) == 1 and len(kept[0]) <= projects.PAGE_SIZE * projects.MAX_CHANGED_PAGES and set(kept[0].values()) <= {"done", None}
        check("only what's needed of changed issues stays in memory", ok, [len(issues) for issues in kept])


async def test_refusals() -> None:
    async with Forgejo() as forgejo:
        made: list[dict] = [with_issues(f"Clock {number}", f"{forgejo.url}/doc/clock{number}", range(0)) for number in range(5)]
        bot = await pulling_bot(*made)
        forgejo.status, forgejo.headers = 429, {"Retry-After": "600"}
        answer, _ = await run(bot, "!project pull 1")
        check(
            "a server refusing more requests is named, with the time to wait",
            re.search(r"the limit of 127\.0\.0\.1 is reached until \d\d:\d\d", answer) is not None,
            answer,
        )
        await run(bot, "!project pull 2")
        await bot.run_timer(projects.pull_repositories)
        asked = forgejo.requests()
        check("and isn't asked again until then", sum(asked) == 1, asked)
        next(iter(projects.HOSTS.values())).paused = time.time() - 1
        next(iter(projects.HOSTS.values())).reset = time.time() - 1
        forgejo.status, forgejo.headers = 200, {}
        answer, _ = await run(bot, "!project pull 2")
        check("then it is", answer.startswith("Pulled 0 open issues"), answer)

    async with Forgejo() as forgejo:
        bot = await pulling_bot(*made)
        store: dict = await bot.data.get("store")
        for number, project in store["projects"].items():
            project["repo"] = f"{forgejo.url}/doc/clock{number}"
        await bot.data.set("store", store)
        forgejo.headers = {"X-RateLimit-Limit": "60", "X-RateLimit-Remaining": "30", "X-RateLimit-Reset": str(int(time.time()) + 1800)}
        await run(bot, "!project pull 1")
        answer, _ = await run(bot, "!project pull 2")
        asked = forgejo.requests()
        check("commands leave half of a server's limit", "kept for the automatic pulls" in answer and sum(asked) == 1, (asked, answer))
        await bot.run_timer(projects.pull_repositories)
        asked = forgejo.requests()
        check("to the automatic pulls", asked[0] >= 4, asked)

    owned: dict[str, dict] = {str(number): {"owner": "@biff:example", "pull": {"since": number}} for number in range(1, 5)} | {
        "9": {"owner": DOC, "pull": {"since": 9}}
    }
    order: list[str] = projects.in_turns(owned, list(owned))
    check("projects of all owners are pulled in turns", order == ["1", "9", "2", "3", "4"], order)


asyncio.run(test_long_lists())
asyncio.run(test_limits())
asyncio.run(test_requests())
asyncio.run(test_refusals())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected([])
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
sys.exit(1 if failures else 0)
