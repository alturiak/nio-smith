"""
Projects: register projects, collect ideas for them and vote on the ideas, optionally synced with the issues of a GitHub
or Forgejo repository, whose thumbs-up count as votes too. Projects can be shared with other rooms.
"""

import asyncio
import datetime
import ipaddress
import json
import re
import socket
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp

from smith_api import CommandContext, Context, EventContext, MatrixRequestError, Plugin, Reaction, Room, TimerContext, UpgradeContext, UserError, item


@dataclass
class Config:
    """projects.yaml"""

    # minutes between automatic pulls of the projects' repositories, at least 1, 0 to pull only with `project pull`
    check_interval: float = 60
    # power level of moderators, who can set repositories, change a project's owner and remove projects and ideas
    moderator_level: int = item(default=50, old_names=["power_level"])
    # most open issues pulled per repository
    max_issues: int = 100
    # access tokens by host name, or host:port for other ports than 443, only sent over https, for private repositories and GitHub's rate limits, e.g. {"github.com": "ghp_..."}
    tokens: dict[str, str] = field(default_factory=dict)
    # ids of the rooms the tokens are used for: only for projects whose repository was set in one of them. Everyone is a
    # moderator of their direct chat with the bot, and could have it post the issues of private repositories otherwise.
    token_rooms: list[str] = field(default_factory=list)
    # allow repositories on loopback, private and other non-public addresses, e.g. in the bot's own network
    allow_private_addresses: bool = False


plugin = Plugin(
    "projects",
    category="Organisation",
    description="Register projects, collect ideas for them and vote on the ideas, synced with a repository's issues",
    config=Config,
)


FETCH_TIMEOUT_SECONDS: int = 20
PAGE_SIZE: int = 50
PARALLEL_REQUESTS: int = 5
MAX_RESPONSE_BYTES: int = 10 * 1024 * 1024
MAX_EXTRA_PAGES: int = 20
"""pages of issues read beyond those max_issues needs: GitHub lists pull requests among them, which are left out"""
USER_AGENT: str = "nio-smith projects plugin (+https://code.pack.rocks/alturiak/nio-smith)"

VOTE_REACTION: str = "👍"
NUMBERS: list[str] = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
"""labels of the first ideas of a list, also the reactions voting for them"""
OVERVIEW_IDEAS: int = 3
"""ideas shown per project in the overview of a room's projects"""

MAX_IDEAS: int = 2000
"""most ideas a project keeps, so that its lists render quickly and its data stays small"""

MAX_PROJECTS: int = 100
"""most projects a room shows"""

MAX_MESSAGE_LENGTH: int = 16000
"""maximum length of a message's markdown, events are limited to 64KiB including the HTML version and encryption"""


class RepoError(Exception):
    """A repository that couldn't be pulled, with the reason for the user"""


# --- data


def new_store() -> dict:
    """
    :return: {"next_id": id of the next project, unique across rooms,
              "projects": {id: project},
              "defaults": {room id: id of the room's default project},
              "lists": {room id: {project id: event id of the room's latest list showing the project, "": of its latest
                        list}}: the lists numbers refer to without replying,
              "posted": [{"event_id", "room", "kind", "ideas", ...}, newest first]: messages showing ideas posted before
                        they carried what they show (ref=, see shown_by()), whose reactions still count as votes and which
                        commands can still reply to; not added to anymore}
             A message showing ideas carries {"kind", "ideas": [[project id, idea id]]}: "kind" is "idea" for a message
             showing one idea, "list" for a list, which also has "projects": [ids of the projects listed, also those
             without ideas shown] and "resolved": whether it lists resolved ideas
             A project: {"name", "rooms": [ids of the rooms showing it, which all work with it the same way],
                         "owner": user id, "created": {"by", "at"},
                         "repo": url or "", "repo_room": the room it was set in, if known (token_rooms),
                         "label": label filter of pulled issues or "", "next_idea": id of its next idea,
                         "ideas": {id: idea}, "pull": {"at", "error"} after the last pull}
             An idea: {"text", "issue": issue number or None, "by": user id, None if pulled from the repository, "at",
                       "votes": [user ids], "repo_votes": thumbs-up of its issue on the repository,
                       "resolved": {"by": user id, None if its issue was closed, "at", "as": "done" or "dropped"},
                                   only if it's resolved}
    """

    return {"next_id": 1, "projects": {}, "defaults": {}, "lists": {}, "posted": []}


def timestamp(seconds: float | None) -> str:
    return datetime.datetime.fromtimestamp(seconds or 0).astimezone().isoformat(timespec="seconds")


def migrate_store(old: dict, bot_id: str) -> dict:
    """
    Convert the store of the projects plugin before it was replaced by projects_new, unreleased: idea ids were unique
    across projects and are kept, pulled ideas were added by the bot
    :param old: {"next_project_id", "next_idea_id", "projects": {id: {"name", "repo_url", "label", "owner", "home_room",
                 "added": {"by", "at": seconds}, "shared_with", "ideas": {id: {"text", "issue_id", "added", "votes",
                 "repo_votes", "resolved"}}, "error"}}, "rooms": {room id: {"posted": [{"event_id", "project", "idea"}]}}}
    :param bot_id: the bot's user id
    :return: the store in the current format, see new_store()
    """

    store: dict = new_store()
    store["next_id"] = int(old.get("next_project_id") or 1)
    for pid, project in (old.get("projects") or {}).items():
        ideas: dict[str, dict] = {}
        for iid, idea in (project.get("ideas") or {}).items():
            added: dict = idea.get("added") or {}
            ideas[iid] = {
                "text": idea.get("text") or "",
                "issue": idea.get("issue_id"),
                "by": None if added.get("by") == bot_id else added.get("by"),
                "at": timestamp(added.get("at")),
                "votes": list(idea.get("votes") or []),
                "repo_votes": int(idea.get("repo_votes") or 0),
            }
            if resolved := idea.get("resolved"):
                ideas[iid]["resolved"] = {"by": resolved.get("by"), "at": timestamp(resolved.get("at"))}
        added = project.get("added") or {}
        store["projects"][pid] = {
            "name": project.get("name") or pid,
            "rooms": list(dict.fromkeys([project["home_room"], *(project.get("shared_with") or [])])),
            "owner": project.get("owner") or added.get("by"),
            "created": {"by": added.get("by"), "at": timestamp(added.get("at"))},
            "repo": project.get("repo_url") or "",
            "label": project.get("label") or "",
            "next_idea": max((int(iid) for iid in ideas), default=0) + 1,
            "ideas": ideas,
        }
        if project.get("error"):
            store["projects"][pid]["pull"] = {"at": None, "error": project["error"]}
    for room_id, room in (old.get("rooms") or {}).items():
        store["posted"] += [{**posted, "room": room_id} for posted in room.get("posted") or []]
    return store


def merge_rooms(store: dict) -> bool:
    """
    Merge the home room and the shares of projects stored before projects had no home room anymore into their rooms
    :return: whether any project was changed
    """

    changed: bool = False
    for project in store["projects"].values():
        if "room" in project:
            project["rooms"] = list(dict.fromkeys([project.pop("room"), *project.pop("shared_with", [])]))
            changed = True
    return changed


def update_posted(store: dict) -> bool:
    """
    Convert the posted messages and add the default projects stored before ideas could be listed and replied to, unreleased
    :return: whether anything was changed
    """

    changed: bool = "defaults" not in store
    store.setdefault("defaults", {})
    for posted in store["posted"]:
        if "idea" in posted:
            posted["kind"], posted["ideas"] = "idea", [[posted.pop("project"), posted.pop("idea")]]
            changed = True
    return changed


def add_lists(store: dict) -> bool:
    """
    Add the rooms' latest lists, taken from the posted messages, stored before messages carried what they show
    :return: whether they were added
    """

    if "lists" in store:
        return False
    store["lists"] = {}
    for posted in store["posted"]:
        if posted["kind"] == "list":
            latest: dict[str, str] = store["lists"].setdefault(posted["room"], {})
            for pid in ["", *posted["projects"]]:
                latest.setdefault(pid, posted["event_id"])
    return True


async def read_store(ctx: Context) -> dict:
    store: dict | None = await ctx.data.get("store")
    if store and "next_id" not in store:
        store = migrate_store(store, ctx.bot.user_id)
        await store_store(ctx, store)
    if store and (merge_rooms(store) | update_posted(store) | add_lists(store)):
        await store_store(ctx, store)
    return store or new_store()


async def store_store(ctx: Context, store: dict):
    await ctx.data.set("store", store)


def now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def escape(text: str) -> str:
    """
    :return: text whose HTML and markdown aren't rendered
    """

    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]#|~])", r"\\\1", text)


def visible_projects(store: dict, room_id: str) -> dict[str, dict]:
    """
    :return: the projects shown in a room, by id
    """

    return {pid: project for pid, project in store["projects"].items() if room_id in project["rooms"]}


def find_project(store: dict, room_id: str, reference: str) -> tuple[str, dict]:
    """
    Find a project shown in a room by its id, its name or the beginning of its name, ignoring case
    :raises UserError: if there's none
    """

    projects: dict[str, dict] = visible_projects(store, room_id)
    if reference.lstrip("#") in projects:
        pid: str = reference.lstrip("#")
        return pid, projects[pid]
    # names with several words are found by their beginning, if only one project's name begins with it
    named: list[str] = [pid for pid, project in projects.items() if project["name"].lower() == reference.lower()] or [
        pid for pid, project in projects.items() if project["name"].lower().startswith(reference.lower())
    ]
    if len(named) == 1:
        return named[0], projects[named[0]]
    if named:
        raise UserError(f"Several projects are named {escape(reference)}, use their id: " + ", ".join(f"`{pid}`" for pid in named))
    raise UserError(f"No project `{escape(reference)}` here, `projects` lists the projects of this room.")


def maybe_project(store: dict, room_id: str, reference: str) -> str | None:
    """
    :return: the id of the project shown in a room a word refers to, None if it doesn't refer to exactly one
    """

    try:
        return find_project(store, room_id, reference)[0]
    except UserError:
        return None


def current_project(store: dict, room_id: str) -> str | None:
    """
    :return: the id of the project commands of a room are about if they don't name one: its default project, or its only one
    """

    projects: dict[str, dict] = visible_projects(store, room_id)
    default: str | None = store["defaults"].get(room_id)
    if default in projects:
        return default
    return next(iter(projects)) if len(projects) == 1 else None


def require_current_project(ctx: CommandContext, store: dict, usage: str) -> str:
    """
    :param usage: the command's usage with a project, e.g. `ideas <project>`
    :return: the id of the room's current project
    :raises UserError: if it has none
    """

    pid: str | None = current_project(store, ctx.room.id)
    if pid is not None:
        return pid
    prefix: str = ctx.bot.command_prefix
    if not visible_projects(store, ctx.room.id):
        raise UserError(f"This room has no projects. Register one with `{prefix}project add <name>`.")
    raise UserError(f"This room has several projects: use `{prefix}{usage}`, or set a default one with `{prefix}project default <project>`.")


def is_resolved(idea: dict) -> bool:
    return bool(idea.get("resolved"))


def resolution(idea: dict) -> str:
    """:return: how a resolved idea was resolved, done or dropped"""
    return (idea.get("resolved") or {}).get("as") or "done"


def vote_count(idea: dict) -> int:
    return len(idea["votes"]) + idea.get("repo_votes", 0)


def votes_text(idea: dict) -> str:
    total: int = vote_count(idea)
    text: str = f"{total} vote{'s' if total != 1 else ''}"
    if idea.get("repo_votes"):
        text += f" ({len(idea['votes'])} here, {idea['repo_votes']} on the repo)"
    return text


def sorted_ideas(project: dict, resolved: bool = False) -> list[tuple[str, dict]]:
    """
    :param resolved: the resolved ideas instead of the unresolved ones
    :return: the ideas of a project, most votes first, older first if they have as many
    """

    return sorted(
        ((iid, idea) for iid, idea in project["ideas"].items() if is_resolved(idea) == resolved), key=lambda item: (-vote_count(item[1]), int(item[0]))
    )


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'s' if count != 1 else ''}"


def limited(head: str, parts: list[str], separator: str, tail: str = "") -> str:
    """
    :return: the head, as many of the parts as fit into a message and the tail, with a note on the parts left out
    """

    for shown in range(len(parts), -1, -1):
        more: str = f"{separator}… {len(parts) - shown} more" if shown < len(parts) else ""
        message: str = head + separator.join(parts[:shown]) + more + tail
        if len(message) <= MAX_MESSAGE_LENGTH:
            return message
    return head[:MAX_MESSAGE_LENGTH]


def issue_link(project: dict, issue: int | None) -> str:
    if issue is None:
        return ""
    if project["repo"]:
        return f"[#{issue}]({project['repo']}/issues/{issue})"
    return f"#{issue}"


def resolve_rooms(store: dict, resolve) -> bool:
    """
    Translate the rooms of all projects with a function, e.g. to their replacements after room upgrades
    :return: whether anything changed
    """

    changed: bool = False
    for project in store["projects"].values():
        # once each, e.g. if it was shown in a room and in the room replacing it
        rooms: list[str] = list(dict.fromkeys(resolve(room) for room in project["rooms"]))
        if rooms != project["rooms"]:
            project["rooms"] = rooms
            changed = True
    return changed


@plugin.on_start
async def move_projects(ctx: Context):
    """Move the projects of rooms upgraded while the plugin wasn't loaded to their replacements"""

    store: dict = await read_store(ctx)
    if resolve_rooms(store, ctx.bot.resolve_room):
        await store_store(ctx, store)


@plugin.on_room_upgrade
async def move_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """Move the projects of an upgraded room to its replacement"""

    store: dict = await read_store(ctx)
    resolve_rooms(store, lambda room_id: new_room_id if room_id == old_room_id else room_id)
    if old_room_id in store["defaults"]:
        store["defaults"].setdefault(new_room_id, store["defaults"].pop(old_room_id))
    # the old room's idea messages can't be reacted to anymore
    store["posted"] = [posted for posted in store["posted"] if posted["room"] != old_room_id]
    store["lists"].pop(old_room_id, None)
    await store_store(ctx, store)
    return []


# --- rooms and users


def bot_room(ctx: Context, room_id: str) -> Room | None:
    return next((room for room in ctx.bot.rooms() if room.id == room_id), None)


def room_name(ctx: Context, room_id: str) -> str:
    room: Room | None = bot_room(ctx, room_id)
    name: str = room.name if room else ""
    return f"{escape(name)} (`{room_id}`)" if name and name != room_id else f"`{room_id}`"


async def find_member(ctx: CommandContext, reference: str) -> str:
    """
    :param reference: a user id, a matrix.to link or a display name
    :return: the user id of a member of the room
    :raises UserError: if there's no such member
    """

    text: str = reference.removeprefix("https://matrix.to/#/").split("?", 1)[0]
    if text.startswith("@") and ":" in text:
        if await ctx.room.member(text):
            return text
    elif member := await ctx.users.find(ctx.room.id, text):
        return member.id
    raise UserError(f"{escape(reference)} isn't a member of this room.")


async def user_name(ctx: CommandContext, user_id: str) -> str:
    """
    :return: the display name of a user in the room, the user id if they aren't a member, without mentioning them
    """

    member = await ctx.room.member(user_id)
    return escape(member.display_name if member and member.display_name else user_id)


def require_owner(ctx: CommandContext, project: dict, action: str):
    if ctx.sender.id != project["owner"]:
        raise UserError(f"Only the owner of {escape(project['name'])}, {escape(project['owner'])}, can {action}.")


async def is_moderator(ctx: CommandContext) -> bool:
    return await ctx.room.power_level(ctx.sender.id) >= ctx.config.moderator_level


async def require_moderator_for_repo(ctx: CommandContext):
    """The bot sends requests to the repository's host, possibly with a configured token"""
    if not await is_moderator(ctx):
        raise UserError(f"Only moderators (power level {ctx.config.moderator_level}) can set the repository of a project.")


# --- repositories


def is_url(word: str) -> bool:
    return bool(re.match(r"^https?://", word, re.I))


def parse_repo(url: str) -> tuple[str, str, str, str]:
    """
    :return: the kind of the repository ("github" or "forgejo", also for Gitea), the base url of its host, its owner and name
    :raises UserError: if it isn't the url of a repository
    """

    try:
        parts = urlsplit(url)
        # raises ValueError if it isn't a port number
        parts.port
    except ValueError as err:
        raise UserError(f"{escape(url)} isn't a valid url.") from err
    path: list[str] = [part for part in parts.path.split("/") if part]
    if parts.scheme not in ("http", "https") or not parts.hostname or len(path) != 2:
        raise UserError(f"{escape(url)} isn't the url of a GitHub or Forgejo repository, e.g. `https://github.com/owner/repository`.")
    owner, name = path[0], path[1].removesuffix(".git")
    base: str = f"{parts.scheme}://{parts.netloc}"
    return ("github" if parts.hostname.lower() in ("github.com", "www.github.com") else "forgejo"), base, owner, name


def normalized_repo(url: str) -> str:
    kind, base, owner, name = parse_repo(url)
    return f"{'https://github.com' if kind == 'github' else base}/{owner}/{name}"


async def check_address(url: str, allow_private: bool):
    """
    Refuse hosts on loopback, private or otherwise non-public addresses, unless allow_private_addresses is set: the issues
    are posted to rooms, which mustn't reveal services of the bot's network
    :raises RepoError: if the host is refused
    """

    if allow_private:
        return
    parts = urlsplit(url)
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError) as err:
        raise RepoError(f"can't resolve {parts.hostname}") from err
    for address in addresses:
        if not ipaddress.ip_address(address[4][0].split("%")[0]).is_global:
            raise RepoError(f"{parts.hostname} is not a public address")


class PublicResolver(aiohttp.ThreadedResolver):
    """
    Resolves host names for connections, refusing non-public addresses: check_address() resolves the name separately, a server
    could give it another address than the connection
    """

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> list[Any]:
        results = await super().resolve(host, port, family)
        if not all(ipaddress.ip_address(result["host"].split("%")[0]).is_global for result in results):
            raise OSError(f"{host} is not a public address")
        return results


def connector(allow_private: bool) -> aiohttp.TCPConnector:
    return aiohttp.TCPConnector() if allow_private else aiohttp.TCPConnector(resolver=PublicResolver())


async def get_json(session: aiohttp.ClientSession, url: str, allow_private: bool):
    await check_address(url, allow_private)
    try:
        async with session.get(url, allow_redirects=False) as response:
            if response.status == 404:
                raise RepoError("repository not found")
            if response.status != 200:
                raise RepoError(f"HTTP status {response.status}")
            body: bytearray = bytearray()
            async for chunk in response.content.iter_chunked(64 * 1024):
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise RepoError(f"the answer is larger than {MAX_RESPONSE_BYTES // 1024 // 1024} MiB")
            return json.loads(body)
    except TimeoutError as err:
        raise RepoError(f"no response within {FETCH_TIMEOUT_SECONDS}s") from err
    except aiohttp.ClientError as err:
        raise RepoError(f"connection failed ({type(err).__name__})") from err
    except (ValueError, RecursionError) as err:
        raise RepoError("the answer isn't JSON") from err


def repo_token(config: Config, kind: str, base: str) -> str | None:
    """
    The access token for a repository's host, which users choose: it's only sent encrypted, and to other ports than the
    default one only if it's configured for them ("host:port")
    """

    parts = urlsplit(base)
    host: str = parts.hostname or ""
    if kind == "github":
        # always asked at https://api.github.com
        return config.tokens.get(host)
    if parts.scheme != "https":
        return None
    return config.tokens.get(host if parts.port in (None, 443) else f"{host}:{parts.port}")


def repo_session(config: Config, repo: str) -> tuple[str, str, aiohttp.ClientSession]:
    """
    :return: the kind of the repository, the url of its API and a session for it, with the host's token
    :raises UserError: if it isn't the url of a repository
    """

    kind, base, owner, name = parse_repo(repo)
    headers: dict[str, str] = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token := repo_token(config, kind, base):
        headers["Authorization"] = f"token {token}"
    api: str = f"https://api.github.com/repos/{quote(owner)}/{quote(name)}" if kind == "github" else f"{base}/api/v1/repos/{quote(owner)}/{quote(name)}"
    return (
        kind,
        api,
        aiohttp.ClientSession(connector=connector(config.allow_private_addresses), timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS), headers=headers),
    )


async def fetch_closed(config: Config, repo: str, numbers: list[int]) -> dict[int, str]:
    """
    Find out which of some issues are closed, e.g. those of unresolved ideas that aren't among the open issues anymore
    :return: {number: "done", or "dropped" if it was closed as not planned} for the closed ones, leaving out those that
             couldn't be read
    """

    if not numbers:
        return {}
    _, api, session = repo_session(config, repo)
    closed: dict[int, str] = {}
    semaphore = asyncio.Semaphore(PARALLEL_REQUESTS)

    async def state(number: int):
        try:
            async with semaphore:
                issue = await get_json(session, f"{api}/issues/{number}", config.allow_private_addresses)
        except RepoError:
            return
        if isinstance(issue, dict) and issue.get("state") == "closed":
            # GitHub tells why an issue was closed, Forgejo doesn't
            closed[number] = "dropped" if issue.get("state_reason") == "not_planned" else "done"

    async with session:
        await asyncio.gather(*(state(number) for number in numbers))
    return closed


async def fetch_issues(config: Config, repo: str, label: str) -> dict[int, dict]:
    """
    Fetch the open issues of a repository, without pull requests
    :param label: only issues with this label, all if empty
    :return: {number: {"title", "votes": thumbs-up reactions, None if they couldn't be read}}
    :raises RepoError: if they couldn't be fetched
    """

    kind, api, session = repo_session(config, repo)
    filtered: str = f"&labels={quote(label)}" if label else ""
    issues: dict[int, dict] = {}
    async with session:
        page: int = 1
        while len(issues) < config.max_issues and page <= config.max_issues // PAGE_SIZE + MAX_EXTRA_PAGES:
            if kind == "github":
                url: str = f"{api}/issues?state=open&per_page={PAGE_SIZE}&page={page}{filtered}"
            else:
                url = f"{api}/issues?state=open&type=issues&limit={PAGE_SIZE}&page={page}{filtered}"
            listed = await get_json(session, url, config.allow_private_addresses)
            if not isinstance(listed, list):
                raise RepoError("unexpected answer")
            for issue in listed:
                if not isinstance(issue, dict) or "number" not in issue or "pull_request" in issue and issue["pull_request"]:
                    continue
                # GitHub lists the issues with a summary of their reactions, Forgejo lists them per issue
                votes: int | None = issue.get("reactions", {}).get("+1") if isinstance(issue.get("reactions"), dict) else None
                issues[int(issue["number"])] = {"title": str(issue.get("title", "")).strip(), "votes": votes}
            if len(listed) < PAGE_SIZE:
                break
            page += 1
        issues = dict(list(issues.items())[: config.max_issues])

        if kind != "github":
            semaphore = asyncio.Semaphore(PARALLEL_REQUESTS)

            async def reactions(number: int):
                try:
                    async with semaphore:
                        listed = await get_json(session, f"{api}/issues/{number}/reactions", config.allow_private_addresses)
                except RepoError:
                    # the issue keeps the votes of its last pull
                    return
                if isinstance(listed, list):
                    # one reaction per user and emoji
                    issues[number]["votes"] = sum(1 for reaction in listed if isinstance(reaction, dict) and reaction.get("content") in ("+1", VOTE_REACTION))

            await asyncio.gather(*(reactions(number) for number in issues))
    return issues


@dataclass
class Pulled:
    """What pulling a repository changed"""

    issues: int = 0
    added: int = 0
    changed: int = 0
    closed: int = 0
    reopened: int = 0

    def summary(self) -> str:
        """:return: e.g. `1 new idea, 2 updated, 1 closed`"""
        text: str = f"{plural(self.added, 'new idea')}, {self.changed} updated"
        return text + (f", {self.closed} closed" if self.closed else "") + (f", {self.reopened} reopened" if self.reopened else "")


def open_issues_missing(project: dict, issues: dict[int, dict]) -> list[int]:
    """:return: the issues of the unresolved ideas of a project that aren't among its open issues"""
    return sorted(
        idea["issue"] for idea in project["ideas"].values() if idea.get("issue") is not None and not is_resolved(idea) and idea["issue"] not in issues
    )


def apply_issues(project: dict, issues: dict[int, dict], closed: dict[int, str] | None = None) -> Pulled:
    """
    Add new issues to a project as ideas, update the text of ideas pulled before and the repository votes of all ideas
    with an issue, unless they couldn't be read. Ideas whose issue was closed are resolved, and reopened with their
    issue. Ideas resolved by users stay resolved.
    :param issues: the open issues
    :param closed: how the closed issues of unresolved ideas were closed, see fetch_closed()
    """

    pulled: Pulled = Pulled(issues=len(issues))
    for idea in project["ideas"].values():
        if idea.get("issue") in (closed or {}) and not is_resolved(idea):
            idea["resolved"] = {"by": None, "at": now(), "as": (closed or {})[idea["issue"]]}
            pulled.closed += 1
    by_issue: dict[int, dict] = {idea["issue"]: idea for idea in project["ideas"].values() if idea.get("issue") is not None}
    for number, issue in sorted(issues.items()):
        idea: dict | None = by_issue.get(number)
        if idea is None:
            if len(project["ideas"]) >= MAX_IDEAS:
                continue
            votes: int = issue["votes"] or 0
            project["ideas"][str(project["next_idea"])] = {"text": issue["title"], "issue": number, "by": None, "at": now(), "votes": [], "repo_votes": votes}
            project["next_idea"] += 1
            pulled.added += 1
            continue
        if is_resolved(idea) and idea["resolved"].get("by", "") is None:
            # resolved by closing its issue, which is open again
            del idea["resolved"]
            pulled.reopened += 1
        before: tuple = (idea["text"], idea.get("repo_votes", 0))
        # ideas added by users keep their text, those pulled before follow the issue's title
        if idea["by"] is None and issue["title"]:
            idea["text"] = issue["title"]
        if issue["votes"] is not None:
            idea["repo_votes"] = issue["votes"]
        if (idea["text"], idea["repo_votes"]) != before:
            pulled.changed += 1
    return pulled


def may_use_tokens(ctx: Context, project: dict) -> bool:
    """
    Whether the repository of a project was set in one of the token_rooms. Which room that was isn't known for repositories
    set before v0.3.0: all rooms showing the project have to be among them then.
    """

    allowed: set[str] = {ctx.bot.resolve_room(room_id) for room_id in ctx.config.token_rooms}
    rooms: list[str] = [project["repo_room"]] if project.get("repo_room") else project["rooms"]
    return all(ctx.bot.resolve_room(room_id) in allowed for room_id in rooms)


async def pull_project(ctx: Context, pid: str, label: str | None = None) -> Pulled:
    """
    Pull the open issues of a project's repository, and find out which issues of its unresolved ideas were closed
    :param label: the label filter, the project's if None
    :raises RepoError: if the repository couldn't be pulled, also stored with the project
    """

    store: dict = await read_store(ctx)
    project: dict = store["projects"][pid]
    config: Config = ctx.config if may_use_tokens(ctx, project) else replace(ctx.config, tokens={})
    try:
        issues: dict[int, dict] = await fetch_issues(config, project["repo"], project["label"] if label is None else label)
        # issues missing from the open ones may be closed, or just not have the label (anymore)
        closed: dict[int, str] = await fetch_closed(config, project["repo"], open_issues_missing(project, issues))
    except (RepoError, UserError) as err:
        if ctx.config.tokens and not config.tokens:
            ctx.log.warning(f"Pulled project {pid} without a token, as its repository wasn't set in one of the token_rooms: {err}")
        store = await read_store(ctx)
        if pid in store["projects"]:
            store["projects"][pid]["pull"] = {"at": now(), "error": str(err)}
            await store_store(ctx, store)
        raise RepoError(str(err)) from err
    # the store may have changed while fetching
    store = await read_store(ctx)
    if pid not in store["projects"]:
        return Pulled(issues=len(issues))
    project = store["projects"][pid]
    pulled: Pulled = apply_issues(project, issues, closed)
    project["pull"] = {"at": now(), "error": None}
    await store_store(ctx, store)
    return pulled


@plugin.every(lambda config: timedelta(minutes=max(config.check_interval, 1) if config.check_interval > 0 else 60))
async def pull_repositories(ctx: TimerContext):
    """Pull the issues of the projects with a repository shown in rooms the bot is in, silently: new ideas show up in their lists"""

    if ctx.config.check_interval <= 0:
        return
    store: dict = await read_store(ctx)
    shown = [pid for pid, project in store["projects"].items() if project["repo"] and any(ctx.bot.is_in_room(room) for room in project["rooms"])]
    for pid in shown:
        try:
            await pull_project(ctx, pid)
        except RepoError as err:
            ctx.log.info(f"couldn't pull the repository of project {pid}: {err}")


# --- projects

PROJECT_USAGE: str = (
    "project add <name> [<repository url> [<label>]] · project remove <project> · project owner <project> [<user>] · "
    "project repo <project> [<repository url> [<label>]] · project pull <project> [<label>] · project share <project> [<room>] · "
    "project unshare <project> <room> · project default [<project> | none]"
)


@plugin.command("project")
async def project(ctx: CommandContext, *args: str):
    """
    Manage the projects of this room: `project add`, `remove`, `owner`, `repo`, `pull`, `share`, `unshare` and `default`

    Without arguments, the usage of each.
    """

    actions = {
        "add": project_add,
        "remove": project_remove,
        "owner": project_owner,
        "repo": project_repo,
        "pull": project_pull,
        "share": project_share,
        "unshare": project_unshare,
        "default": project_default,
    }
    if not args or args[0].lower() not in actions:
        prefix: str = ctx.bot.command_prefix
        raise UserError("Usage:  \n" + "  \n".join(f"`{prefix}{usage}`" for usage in PROJECT_USAGE.split(" · ")))
    await actions[args[0].lower()](ctx, list(args[1:]))


def usage_error(ctx: CommandContext, action: str) -> UserError:
    """:return: the error showing the usage of a project action"""
    usage: str = next(usage for usage in PROJECT_USAGE.split(" · ") if usage.startswith(f"project {action} ") or usage == f"project {action}")
    return UserError(f"Usage: `{ctx.bot.command_prefix}{usage}`")


def idea_hint(ctx: CommandContext, store: dict, pid: str) -> str:
    """:return: the beginning of a command adding an idea to a project in this room, e.g. `!idea ` or `!idea 2 `"""
    return f"{ctx.bot.command_prefix}idea " + ("" if current_project(store, ctx.room.id) == pid else f"{pid} ")


async def project_add(ctx: CommandContext, words: list[str]):
    """Register a project in this room, owned by the sender, with an optional repository and label filter"""

    at: int = next((index for index, word in enumerate(words) if is_url(word)), len(words))
    name: str = " ".join(words[:at]).strip()
    repo: str = words[at] if at < len(words) else ""
    label: str = " ".join(words[at + 1 :])
    if not name or name.isdigit():
        raise UserError(f"Usage: `{ctx.bot.command_prefix}project add <name> [<repository url> [<label>]]`, the name can't be a number")
    store: dict = await read_store(ctx)
    if any(found["name"].lower() == name.lower() for found in visible_projects(store, ctx.room.id).values()):
        raise UserError(f"This room has a project named {escape(name)} already.")
    if len(visible_projects(store, ctx.room.id)) >= MAX_PROJECTS:
        raise UserError(f"This room already shows {MAX_PROJECTS} projects, the most it can.")
    if repo:
        await require_moderator_for_repo(ctx)
        repo = normalized_repo(repo)
    pid: str = str(store["next_id"])
    store["next_id"] += 1
    store["projects"][pid] = {
        "name": name,
        "rooms": [ctx.room.id],
        "owner": ctx.sender.id,
        "created": {"by": ctx.sender.id, "at": now()},
        "repo": repo,
        "repo_room": ctx.room.id if repo else None,
        "label": label,
        "next_idea": 1,
        "ideas": {},
    }
    await store_store(ctx, store)
    message: str = f"Project **{escape(name)}** registered as `{pid}`, owned by {await user_name(ctx, ctx.sender.id)}."
    if repo:
        try:
            pulled: Pulled = await pull_project(ctx, pid)
        except RepoError as err:
            message += f"  \n⚠️ Couldn't pull the issues of {escape(repo)}: {escape(str(err))}"
        else:
            message += f"  \nPulled {plural(pulled.issues, 'open issue')}{' labelled ' + escape(label) if label else ''} as ideas."
    await ctx.reply(message + f"  \nAdd ideas with `{idea_hint(ctx, store, pid)}<idea>`.")


@plugin.command("projects")
async def projects(ctx: CommandContext):
    """List the projects shown in this room"""

    store: dict = await read_store(ctx)
    shown: dict[str, dict] = visible_projects(store, ctx.room.id)
    if not shown:
        raise UserError(f"This room has no projects. Register one with `{ctx.bot.command_prefix}project add <name> [<repository url> [<label>]]`.")
    default: str | None = store["defaults"].get(ctx.room.id)
    lines: list[str] = []
    for pid, found in sorted(shown.items(), key=lambda item: int(item[0])):
        count: int = len(found["ideas"])
        line: str = f"- `{pid}` **{escape(found['name'])}** · {plural(count, 'idea')} · owner {await user_name(ctx, found['owner'])}"
        if pid == default:
            line += " · default"
        if found["repo"]:
            line += f" · [repository]({found['repo']})" + (f" (label {escape(found['label'])})" if found["label"] else "")
        if others := [room for room in found["rooms"] if room != ctx.room.id]:
            line += f" · also in {', '.join(room_name(ctx, room) for room in others)}"
        if (found.get("pull") or {}).get("error"):
            line += f"  \n  ⚠️ last pull failed: {escape(found['pull']['error'])}"
        lines.append(line)
    await ctx.reply(limited("**Projects of this room:**  \n", lines, "  \n"))


def forget_project_in(store: dict, pid: str, rooms: list[str]):
    """Drop the posted messages and latest lists of a project in some rooms, and the project as their default"""

    store["posted"] = [posted for posted in store["posted"] if not (posted["room"] in rooms and any(entry[0] == pid for entry in posted["ideas"]))]
    for room in rooms:
        if store["defaults"].get(room) == pid:
            del store["defaults"][room]
        store["lists"].get(room, {}).pop(pid, None)


async def project_remove(ctx: CommandContext, words: list[str]):
    """Remove a project with its ideas from all rooms showing it, by its owner or a moderator"""

    if len(words) != 1:
        raise usage_error(ctx, "remove")
    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, words[0])
    if ctx.sender.id != found["owner"] and not await is_moderator(ctx):
        raise UserError(f"Only the owner of {escape(found['name'])} or a moderator can remove it.")
    del store["projects"][pid]
    forget_project_in(store, pid, found["rooms"])
    await store_store(ctx, store)
    await ctx.reply(f"Project **{escape(found['name'])}** (`{pid}`) removed, with its {plural(len(found['ideas']), 'idea')}.")


async def project_owner(ctx: CommandContext, words: list[str]):
    """Show a project's owner, or make another member of this room its owner (moderators only)"""

    if not words:
        raise usage_error(ctx, "owner")
    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, words[0])
    if len(words) == 1:
        await ctx.reply(f"**{escape(found['name'])}** is owned by {await user_name(ctx, found['owner'])}.")
        return
    if not await is_moderator(ctx):
        raise UserError(f"Only moderators (power level {ctx.config.moderator_level}) can change the owner of a project.")
    owner: str = await find_member(ctx, " ".join(words[1:]))
    found["owner"] = owner
    await store_store(ctx, store)
    await ctx.reply(f"**{escape(found['name'])}** is now owned by {await user_name(ctx, owner)}.")


async def project_repo(ctx: CommandContext, words: list[str]):
    """Set the repository of a project and the label of the issues pulled from it, or remove it without a url (owner only)"""

    if not words or len(words) > 1 and not is_url(words[1]):
        raise usage_error(ctx, "repo")
    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, words[0])
    require_owner(ctx, found, "change its repository")
    repo: str = words[1] if len(words) > 1 else ""
    if repo:
        await require_moderator_for_repo(ctx)
    found["repo"], found["label"] = (normalized_repo(repo), " ".join(words[2:])) if repo else ("", "")
    found["repo_room"] = ctx.room.id if repo else None
    found.pop("pull", None)
    await store_store(ctx, store)
    if not repo:
        await ctx.reply(f"**{escape(found['name'])}** has no repository anymore, its ideas are kept.")
        return
    try:
        pulled: Pulled = await pull_project(ctx, pid)
    except RepoError as err:
        raise UserError(f"Repository of **{escape(found['name'])}** set, but its issues couldn't be pulled: {escape(str(err))}")
    await ctx.reply(
        f"Repository of **{escape(found['name'])}** set to {escape(found['repo'])}: pulled {plural(pulled.issues, 'open issue')}, {pulled.summary()}."
    )


async def project_pull(ctx: CommandContext, words: list[str]):
    """
    Pull the open issues of a project's repository as ideas now, optionally with another label than the project's
    (owner only)
    """

    if not words:
        raise usage_error(ctx, "pull")
    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, words[0])
    require_owner(ctx, found, "pull its issues")
    if not found["repo"]:
        raise UserError(f"**{escape(found['name'])}** has no repository, set one with `{ctx.bot.command_prefix}project repo {pid} <url>`.")
    try:
        pulled: Pulled = await pull_project(ctx, pid, " ".join(words[1:]) if len(words) > 1 else None)
    except RepoError as err:
        raise UserError(f"Couldn't pull the issues of **{escape(found['name'])}**: {escape(str(err))}")
    await ctx.reply(f"Pulled {plural(pulled.issues, 'open issue')} of **{escape(found['name'])}**: {pulled.summary()}.")


async def find_room(ctx: CommandContext, reference: str) -> str:
    room: Room | None = await ctx.bot.find_room(reference)
    if room is None:
        raise UserError(f"{escape(reference)} isn't a room, use its id or address (`#name:server`).")
    return room.id


async def project_share(ctx: CommandContext, words: list[str]):
    """
    Share a project with another room, which works with it the same way as the rooms showing it already, or list the
    rooms showing it (owner only). The owner and the bot need to be members of the other room.
    """

    if len(words) not in (1, 2):
        raise usage_error(ctx, "share")
    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, words[0])
    if len(words) == 1:
        if len(found["rooms"]) > 1:
            rooms: str = "".join(f"- {room_name(ctx, other)}  \n" for other in found["rooms"])
            await ctx.reply(f"**{escape(found['name'])}** is shown in:  \n{rooms}")
        else:
            await ctx.reply(f"**{escape(found['name'])}** is only shown in this room.")
        return
    require_owner(ctx, found, "share it")
    other_id: str = await find_room(ctx, words[1])
    if other_id in found["rooms"]:
        raise UserError(f"**{escape(found['name'])}** is shown in {room_name(ctx, other_id)} already.")
    other: Room | None = bot_room(ctx, other_id)
    if other is None:
        raise UserError(f"I'm not in the room `{escape(other_id)}`, project not shared.")
    if not await other.member(ctx.sender.id):
        raise UserError(f"You're not in the room `{escape(other_id)}`, project not shared.")
    if await other.power_level(ctx.sender.id) < ctx.config.moderator_level:
        raise UserError(
            f"Only moderators (power level {ctx.config.moderator_level}) of `{escape(other_id)}` can have a project shown there, project not shared."
        )
    if any(shown["name"].lower() == found["name"].lower() for shown in visible_projects(store, other_id).values()):
        raise UserError(f"{room_name(ctx, other_id)} has a project named {escape(found['name'])} already.")
    if len(visible_projects(store, other_id)) >= MAX_PROJECTS:
        raise UserError(f"{room_name(ctx, other_id)} already shows {MAX_PROJECTS} projects, the most it can.")
    found["rooms"].append(other_id)
    await store_store(ctx, store)
    await ctx.reply(f"**{escape(found['name'])}** is now shared with {room_name(ctx, other_id)}.")
    await ctx.send(
        other_id,
        f"This room now shows the project **{escape(found['name'])}** (`{pid}`), shared by {escape(ctx.sender.id)} from {room_name(ctx, ctx.room.id)}: "
        f"`{ctx.bot.command_prefix}ideas {pid}` lists its ideas.",
        mentions=False,
    )


async def project_unshare(ctx: CommandContext, words: list[str]):
    """
    Stop showing a project in a room, any room showing it, also this one, unless it's the last (owner only). The room is
    told, unless it's this one.
    """

    if len(words) != 2:
        raise usage_error(ctx, "unshare")
    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, words[0])
    require_owner(ctx, found, "unshare it")
    room_id: str = await find_room(ctx, words[1])
    if room_id not in found["rooms"]:
        raise UserError(f"**{escape(found['name'])}** isn't shown in {room_name(ctx, room_id)}.")
    if found["rooms"] == [room_id]:
        raise UserError(
            f"{room_name(ctx, room_id)} is the only room showing {escape(found['name'])}, `{ctx.bot.command_prefix}project remove {pid}` removes it."
        )
    found["rooms"].remove(room_id)
    forget_project_in(store, pid, [room_id])
    await store_store(ctx, store)
    await ctx.reply(f"**{escape(found['name'])}** is no longer shown in {room_name(ctx, room_id)}.")
    if room_id != ctx.room.id and ctx.bot.is_in_room(room_id):
        await ctx.send(
            room_id,
            f"This room no longer shows the project **{escape(found['name'])}** (`{pid}`), unshared by {escape(ctx.sender.id)} from {room_name(ctx, ctx.room.id)}.",
            mentions=False,
        )


async def project_default(ctx: CommandContext, words: list[str]):
    """
    Show the project commands of this room are about if they don't name one, or set it (its owner or a moderator), `none`
    to have none
    """

    store: dict = await read_store(ctx)
    prefix: str = ctx.bot.command_prefix
    default: str | None = store["defaults"].get(ctx.room.id)
    shown: dict[str, dict] = visible_projects(store, ctx.room.id)
    if not words:
        if default in shown:
            await ctx.reply(f"The default project of this room is **{escape(shown[default]['name'])}** (`{default}`).")
        elif (pid := current_project(store, ctx.room.id)) is not None:
            await ctx.reply(f"This room has no default project, commands are about its only one, **{escape(shown[pid]['name'])}** (`{pid}`).")
        else:
            await ctx.reply(f"This room has no default project, set one with `{prefix}project default <project>`.")
        return
    reference: str = " ".join(words)
    pid = maybe_project(store, ctx.room.id, reference)
    if pid is None and reference.lower() == "none":
        if default not in shown:
            raise UserError("This room has no default project.")
        if ctx.sender.id != shown[default]["owner"] and not await is_moderator(ctx):
            raise UserError(f"Only the owner of {escape(shown[default]['name'])} or a moderator can change the default project.")
        del store["defaults"][ctx.room.id]
        await store_store(ctx, store)
        await ctx.reply("This room has no default project anymore.")
        return
    pid, found = find_project(store, ctx.room.id, reference)
    if ctx.sender.id != found["owner"] and not await is_moderator(ctx):
        raise UserError(f"Only the owner of {escape(found['name'])} or a moderator can make it the default project.")
    store["defaults"][ctx.room.id] = pid
    await store_store(ctx, store)
    await ctx.reply(f"**{escape(found['name'])}** is now the default project of this room: `{prefix}idea <idea>` adds ideas to it.")


# --- ideas


def number_label(position: int) -> str:
    """:return: the label of the idea at a position of a list, counted from 0"""
    return NUMBERS[position] if position < len(NUMBERS) else f"{position + 1}."


def idea_line(project: dict, idea: dict) -> str:
    """:return: an idea as a list shows it, after its number"""
    issue: str = issue_link(project, idea.get("issue"))
    state: str = resolution(idea) if is_resolved(idea) else votes_text(idea)
    return f"{escape(idea['text'])} · {state}{' · ' + issue if issue else ''}"


def idea_name(project: dict, idea: dict) -> str:
    """:return: an idea as messages about it name it, e.g. **Needs 1.21 gigawatts** (Flux Capacitor)"""
    return f"**{escape(idea['text'])}** ({escape(project['name'])})"


def idea_text(prefix: str, project: dict, idea: dict) -> str:
    """
    :return: the message showing an idea, whose thumbs-up reactions count as votes
    """

    issue: str = issue_link(project, idea.get("issue"))
    text: str = f"**{escape(project['name'])}**: {escape(idea['text'])}{' · ' + issue if issue else ''}  \n"
    if is_resolved(idea):
        return f"{text}{votes_text(idea)} · {resolution(idea)}, reply `{prefix}reopen` to reopen it."
    return f"{text}{votes_text(idea)} · react with {VOTE_REACTION} or reply `{prefix}vote` to vote."


def idea_ref(pid: str, iid: str) -> dict:
    """:return: what a message showing an idea carries (ref=), see new_store()"""
    return {"kind": "idea", "ideas": [[pid, iid]]}


async def reply_about(ctx: CommandContext, store: dict, pid: str, iid: str, text: str):
    """Store the store, and reply with a message about an idea, which commands can reply to and whose thumbs-up count as votes"""

    await store_store(ctx, store)
    await ctx.reply(text, ref=idea_ref(pid, iid))


def render_list(prefix: str, store: dict, room_id: str, posted: dict) -> str:
    """
    :param posted: the list, see new_store(): the ideas keep their numbers, their votes are counted anew
    :return: the message showing a list of ideas
    """

    resolved: bool = posted["resolved"]
    overview: bool = len(posted["projects"]) > 1
    sections: list[str] = []
    listed: dict[str, list[tuple[int, str]]] = {}
    for position, (listed_pid, iid) in enumerate(posted["ideas"]):
        listed.setdefault(listed_pid, []).append((position, iid))
    for pid in posted["projects"]:
        found: dict | None = store["projects"].get(pid)
        if found is None:
            continue
        lines: list[str] = []
        for position, iid in listed.get(pid, []):
            idea: dict | None = found["ideas"].get(iid)
            lines.append(f"{number_label(position)} {idea_line(found, idea) if idea else '*removed*'}")
        if overview:
            count: int = len(sorted_ideas(found, resolved))
            others: int = len(found["ideas"]) - count
            counts: str = plural(count, "resolved idea" if resolved else "idea") + ("" if resolved or not others else f", {others} resolved")
            more: str = f"  \n… {count - len(lines)} more" if count > len(lines) else ""
            sections.append(f"**{escape(found['name'])}** (`{pid}`): {counts}" + "".join(f"  \n{line}" for line in lines) + more)
        else:
            head: str = f"**{'Resolved ideas of' if resolved else 'Ideas for'} {escape(found['name'])}** (`{pid}`):"
            sections.append(head + "".join(f"  \n{line}" for line in lines))
            unresolved: int = len(sorted_ideas(found, resolved))
            if unresolved > len(lines):
                sections[-1] += f"  \n… {unresolved - len(lines)} more"
            if not resolved and (others := len(found["ideas"]) - unresolved):
                project_ref: str = "" if current_project(store, room_id) == pid else f"{pid} "
                sections.append(f"*{plural(others, 'resolved idea')} not shown, `{prefix}ideas {project_ref}resolved` lists them*")
    if overview:
        sections.append(f"`{prefix}ideas <project>` lists all ideas of a project.")
    if posted["ideas"]:
        if resolved:
            sections.append(f"Reply `{prefix}reopen <number>` to reopen an idea.")
        else:
            sections.append(f"React with a number or reply `{prefix}vote <number>` to vote.")
    return "\n\n".join(sections)


@plugin.command("ideas")
async def ideas(ctx: CommandContext, *project_and_resolved: str):
    """
    List the unresolved ideas of a project, most votes first, numbered to vote on them, or the resolved ones with `resolved`

    Usage: `ideas [<project>] [resolved]`. Without a project, the room's default or only project, or the ideas with the
    most votes of each project shown in the room.
    """

    words: list[str] = list(project_and_resolved)
    resolved: bool = bool(words) and words[-1].lower() == "resolved"
    if resolved:
        words.pop()
    store: dict = await read_store(ctx)
    prefix: str = ctx.bot.command_prefix
    shown: dict[str, dict] = visible_projects(store, ctx.room.id)
    if not shown:
        raise UserError(f"This room has no projects. Register one with `{prefix}project add <name>`.")
    if words:
        pids: list[str] = [find_project(store, ctx.room.id, " ".join(words))[0]]
    elif (pid := current_project(store, ctx.room.id)) is not None:
        pids = [pid]
    else:
        pids = sorted(shown, key=int)
    if len(pids) == 1 and not sorted_ideas(shown[pids[0]], resolved):
        found: dict = shown[pids[0]]
        if resolved:
            await ctx.reply(f"**{escape(found['name'])}** (`{pids[0]}`) has no resolved ideas.")
        elif found["ideas"]:
            ideas_are: str = "The only idea" if len(found["ideas"]) == 1 else f"All {len(found['ideas'])} ideas"
            await ctx.reply(f"{ideas_are} of **{escape(found['name'])}** (`{pids[0]}`) {'is' if len(found['ideas']) == 1 else 'are'} resolved.")
        else:
            await ctx.reply(f"**{escape(found['name'])}** (`{pids[0]}`) has no ideas yet. Add one with `{idea_hint(ctx, store, pids[0])}<idea>`.")
        return
    per_project: int | None = OVERVIEW_IDEAS if len(pids) > 1 else None
    entries: list[list[str]] = [[pid, iid] for pid in pids for iid, _ in sorted_ideas(shown[pid], resolved)[:per_project]]
    posted: dict = {"kind": "list", "projects": pids, "ideas": entries, "resolved": resolved}
    # as many ideas as fit into a message, no idea takes fewer than 10 characters
    entries = posted["ideas"] = entries[: MAX_MESSAGE_LENGTH // 10]
    fits, over = 0, len(entries) + 1
    while over - fits > 1:
        middle: int = (fits + over) // 2 if over <= len(entries) else len(entries)
        posted["ideas"] = entries[:middle]
        if len(render_list(prefix, store, ctx.room.id, posted)) <= MAX_MESSAGE_LENGTH:
            fits = middle
        else:
            over = middle
    posted["ideas"] = entries[:fits]
    sent = await ctx.reply(render_list(prefix, store, ctx.room.id, posted), ref=posted)
    # the room's latest list, of all its projects and of each project listed
    latest: dict[str, str] = store["lists"].setdefault(ctx.room.id, {})
    for pid in ["", *pids]:
        latest[pid] = sent.id
    await store_store(ctx, store)
    if not resolved:
        for key in NUMBERS[: len(posted["ideas"])]:
            await sent.react(key)


@plugin.command("idea")
async def idea(ctx: CommandContext, *project_and_idea: str):
    """
    Add an idea to a project, optionally referring to an issue of its repository as the last word, e.g. `#42`

    Usage: `idea [<project>] <idea> [#<issue>]`. Without a project, to the room's default or only project.
    """

    words: list[str] = list(project_and_idea)
    issue: int | None = None
    if words and re.fullmatch(r"#\d+", words[-1]):
        issue = int(words.pop()[1:])
    store: dict = await read_store(ctx)
    # the first word names the project if it refers to one shown in the room, and there's more
    pid: str | None = maybe_project(store, ctx.room.id, words[0]) if len(words) > 1 else None
    if pid is not None:
        words = words[1:]
    text: str = " ".join(words).strip()
    if not text:
        raise UserError(f"Usage: `{ctx.bot.command_prefix}idea [<project>] <idea> [#<issue>]`")
    if pid is None:
        pid = require_current_project(ctx, store, "idea <project> <idea>")
    found: dict = store["projects"][pid]
    if len(found["ideas"]) >= MAX_IDEAS:
        raise UserError(
            f"**{escape(found['name'])}** has reached {MAX_IDEAS} ideas, the most it can: delete some with `{ctx.bot.command_prefix}forget <idea>`."
        )
    if issue is not None and (known := next((other for other in found["ideas"].values() if other.get("issue") == issue), None)):
        raise UserError(f"Issue #{issue} is the idea {idea_name(found, known)} already.")
    iid: str = str(found["next_idea"])
    found["next_idea"] += 1
    found["ideas"][iid] = {"text": text, "issue": issue, "by": ctx.sender.id, "at": now(), "votes": [], "repo_votes": 0}
    await store_store(ctx, store)
    sent = await ctx.reply(f"Added to {idea_text(ctx.bot.command_prefix, found, found['ideas'][iid])}", ref=idea_ref(pid, iid))
    await sent.react(VOTE_REACTION)


async def shown_by(ctx: CommandContext | EventContext, store: dict, event_id: str | None) -> dict | None:
    """
    :return: what a message of the room shows, with its "event_id" and "room" (see new_store()): what it carries, or as
             posted before messages carried it. None if it doesn't show ideas
    """

    if not event_id:
        return None
    ref: Any = await ctx.room.ref_of(event_id)
    if isinstance(ref, dict) and ref.get("kind") in ("idea", "list") and isinstance(ref.get("ideas"), list):
        return {**ref, "event_id": event_id, "room": ctx.room.id}
    return next((posted for posted in store["posted"] if posted["event_id"] == event_id and posted["room"] == ctx.room.id), None)


def shown_entries(store: dict, room_id: str, entries: list[list[str]]) -> list[tuple[str, str]]:
    """:return: the [project id, idea id] of a posted message whose ideas still exist and are shown in the room"""
    return [
        (pid, iid) for pid, iid in entries if pid in store["projects"] and room_id in store["projects"][pid]["rooms"] and iid in store["projects"][pid]["ideas"]
    ]


async def find_idea(ctx: CommandContext, store: dict, words: list[str], command: str, resolved: bool) -> tuple[str, str]:
    """
    Find the idea a command is about: the one shown by the message it replies to, the one at a number of the list it
    replies to or of the room's latest list, the one with an issue (`#42`), or the one whose text contains the words.
    The first word may name a project, to look only at its ideas
    :param command: the command, for the hints of errors
    :param resolved: whether the command is about a resolved idea, preferred if the words match several
    :return: the project id and the idea id
    :raises UserError: if there's no such idea, or several
    """

    prefix: str = ctx.bot.command_prefix
    replied: dict | None = await shown_by(ctx, store, ctx.event.reply_to)
    if not words:
        if replied and replied["kind"] == "idea" and (entries := shown_entries(store, ctx.room.id, replied["ideas"])):
            return entries[0]
        if replied:
            raise UserError(f"Which one? Reply `{prefix}{command} <number>`.")
        raise UserError(f"Usage: `{prefix}{command} [<project>] <number | #issue | words of the idea>`, or reply `{prefix}{command}` to a message showing it.")
    pid: str | None = maybe_project(store, ctx.room.id, words[0]) if len(words) > 1 else None
    if pid is not None:
        words = words[1:]
    reference: str = " ".join(words)
    if reference.isdigit():
        # the number of an idea in the list replied to, or in the room's latest list (of the project)
        listed: dict | None = replied or await shown_by(ctx, store, store["lists"].get(ctx.room.id, {}).get(pid or ""))
        if listed is None or listed["kind"] != "list":
            raise UserError(f"There's no list of ideas to take number {reference} from, `{prefix}ideas` lists them.")
        position: int = int(reference) - 1
        if not 0 <= position < len(listed["ideas"]) or pid is not None and listed["ideas"][position][0] != pid:
            raise UserError(f"The list of ideas has no number {reference}.")
        entries = shown_entries(store, ctx.room.id, [listed["ideas"][position]])
        if not entries:
            raise UserError(f"Number {reference} of the list of ideas was removed.")
        return entries[0]
    # ideas of the message replied to, of the project, or of all projects shown in the room
    if replied:
        candidates: list[tuple[str, str]] = shown_entries(store, ctx.room.id, replied["ideas"])
    else:
        candidates = [(project_id, iid) for project_id, found in visible_projects(store, ctx.room.id).items() for iid in found["ideas"]]
    if pid is not None:
        candidates = [entry for entry in candidates if entry[0] == pid]

    def idea_of(entry: tuple[str, str]) -> dict:
        return store["projects"][entry[0]]["ideas"][entry[1]]

    if match := re.fullmatch(r"#(\d+)", reference):
        matching: list[tuple[str, str]] = [entry for entry in candidates if idea_of(entry).get("issue") == int(match[1])]
    else:
        matching = [entry for entry in candidates if idea_of(entry)["text"].lower() == reference.lower()] or [
            entry for entry in candidates if reference.lower() in idea_of(entry)["text"].lower()
        ]
    matching = [entry for entry in matching if is_resolved(idea_of(entry)) == resolved] or matching
    if len(matching) == 1:
        return matching[0]
    if not matching:
        raise UserError(f"No idea matches {escape(reference)}, `{prefix}ideas` lists them.")
    names: str = ", ".join(idea_name(store["projects"][entry[0]], idea_of(entry)) for entry in matching[:5])
    raise UserError(
        f"Several ideas match {escape(reference)}: {names}{' …' if len(matching) > 5 else ''}. Use more words, or reply to a list of ideas with their number."
    )


@plugin.command("vote")
async def vote(ctx: CommandContext, *idea: str):
    """
    Vote for an unresolved idea, or take your vote back

    Usage: `vote [<project>] <number | #issue | words of the idea>`: its number in the list replied to or the room's
    latest list, its issue, or words of its text. Replying to a message showing an idea, just `vote`.
    """

    store: dict = await read_store(ctx)
    pid, iid = await find_idea(ctx, store, list(idea), "vote", resolved=False)
    found: dict = store["projects"][pid]
    voted: dict = found["ideas"][iid]
    if is_resolved(voted):
        await reply_about(ctx, store, pid, iid, f"{idea_name(found, voted)} is {resolution(voted)}, reply `{ctx.bot.command_prefix}reopen` to reopen it.")
        return
    if ctx.sender.id in voted["votes"]:
        voted["votes"].remove(ctx.sender.id)
        action: str = "Vote taken back"
    else:
        voted["votes"].append(ctx.sender.id)
        action = "Voted"
    await reply_about(ctx, store, pid, iid, f"{action}: {idea_name(found, voted)} has {votes_text(voted)}.")


async def require_idea_manager(ctx: CommandContext, project: dict, idea: dict, action: str):
    """
    :raises UserError: unless the sender added the idea, owns the project or is a moderator of the room the command is sent in
    """

    if ctx.sender.id in (idea["by"], project["owner"]) or await is_moderator(ctx):
        return
    raise UserError(f"Only whoever added {idea_name(project, idea)}, the owner of {escape(project['name'])} or a moderator can {action}.")


async def resolve(ctx: CommandContext, words: list[str], command: str, outcome: str):
    """Resolve an idea as done or dropped, see done() and drop()"""

    store: dict = await read_store(ctx)
    pid, iid = await find_idea(ctx, store, words, command, resolved=False)
    found: dict = store["projects"][pid]
    resolved: dict = found["ideas"][iid]
    await require_idea_manager(ctx, found, resolved, "resolve it")
    if is_resolved(resolved):
        raise UserError(f"{idea_name(found, resolved)} is {resolution(resolved)} already.")
    resolved["resolved"] = {"by": ctx.sender.id, "at": now(), "as": outcome}
    await reply_about(ctx, store, pid, iid, f"{outcome.capitalize()}: {idea_name(found, resolved)}")


@plugin.command("done")
async def done(ctx: CommandContext, *idea: str):
    """
    Resolve an idea as done, by whoever added it, the project's owner or a moderator

    Usage: like `vote`. Resolved ideas aren't listed by `ideas` and can't be voted on, but keep their votes.
    """

    await resolve(ctx, list(idea), "done", "done")


@plugin.command("drop")
async def drop(ctx: CommandContext, *idea: str):
    """
    Resolve an idea as dropped, by whoever added it, the project's owner or a moderator

    Usage: like `vote`. Resolved ideas aren't listed by `ideas` and can't be voted on, but keep their votes.
    """

    await resolve(ctx, list(idea), "drop", "dropped")


@plugin.command("reopen")
async def reopen(ctx: CommandContext, *idea: str):
    """
    Reopen a resolved idea, by whoever added it, the project's owner or a moderator

    Usage: like `vote`, with the numbers of `ideas resolved`.
    """

    store: dict = await read_store(ctx)
    pid, iid = await find_idea(ctx, store, list(idea), "reopen", resolved=True)
    found: dict = store["projects"][pid]
    reopened: dict = found["ideas"][iid]
    await require_idea_manager(ctx, found, reopened, "reopen it")
    if not is_resolved(reopened):
        raise UserError(f"{idea_name(found, reopened)} isn't resolved.")
    del reopened["resolved"]
    await reply_about(ctx, store, pid, iid, f"Reopened: {idea_name(found, reopened)}")


@plugin.command("forget")
async def forget(ctx: CommandContext, *idea: str):
    """
    Remove an idea with its votes, by whoever added it, the project's owner or a moderator

    Usage: like `vote`. Ideas pulled from a repository are pulled again while their issue is open, `drop` them instead.
    """

    store: dict = await read_store(ctx)
    pid, iid = await find_idea(ctx, store, list(idea), "forget", resolved=False)
    found: dict = store["projects"][pid]
    removed: dict = found["ideas"][iid]
    await require_idea_manager(ctx, found, removed, "remove it")
    del found["ideas"][iid]
    # lists keep the numbers of their other ideas
    store["posted"] = [posted for posted in store["posted"] if not (posted["kind"] == "idea" and posted["ideas"] == [[pid, iid]])]
    await store_store(ctx, store)
    pulled: bool = removed.get("issue") is not None and bool(found["repo"]) and removed["by"] is None
    note: str = f" It's pulled again while its issue is open, `{ctx.bot.command_prefix}drop` hides it instead." if pulled else ""
    await ctx.reply(f"Forgot {idea_name(found, removed)}.{note}")


@plugin.on(Reaction)
async def vote_by_reaction(ctx: EventContext[Reaction]):
    """
    Count a thumbs-up to a message showing an idea, or a number reacting to a list, as a vote, once per user, and show the
    new count in the message
    """

    if ctx.event.sender == ctx.bot.user_id:
        return
    key: str = ctx.event.key.replace("\ufe0f", "")
    numbers: list[str] = [number.replace("\ufe0f", "") for number in NUMBERS]
    if not key.startswith(VOTE_REACTION) and key not in numbers:
        return
    store: dict = await read_store(ctx)
    posted: dict | None = await shown_by(ctx, store, ctx.event.relates_to)
    if posted is None or posted["kind"] == "list" and posted["resolved"]:
        return
    if posted["kind"] == "idea" and key.startswith(VOTE_REACTION):
        entries: list[list[str]] = posted["ideas"]
    elif posted["kind"] == "list" and key in numbers and numbers.index(key) < len(posted["ideas"]):
        entries = [posted["ideas"][numbers.index(key)]]
    else:
        return
    shown: list[tuple[str, str]] = shown_entries(store, ctx.event.room_id, entries)
    if not shown:
        return
    pid, iid = shown[0]
    project: dict = store["projects"][pid]
    voted: dict = project["ideas"][iid]
    if is_resolved(voted) or ctx.event.sender in voted["votes"]:
        return
    voted["votes"].append(ctx.event.sender)
    await store_store(ctx, store)
    prefix: str = ctx.bot.command_prefix
    text: str = render_list(prefix, store, ctx.event.room_id, posted) if posted["kind"] == "list" else idea_text(prefix, project, voted)
    try:
        await ctx.room.message(posted["event_id"]).edit(text)
    except MatrixRequestError as err:
        # the vote counts anyway, e.g. if the message was redacted
        ctx.log.info(f"couldn't edit the message showing idea {iid} of project {pid}: {err}")
