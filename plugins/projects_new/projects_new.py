import asyncio
import datetime
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from datetime import timedelta
from urllib.parse import quote, urlsplit

import aiohttp

from smith_api import CommandContext, Context, EventContext, Plugin, Reaction, Room, TimerContext, UpgradeContext, User, UserError


@dataclass
class Config:
    """projects_new.yaml"""

    # minutes between automatic pulls of the projects' repositories, 0 to pull only with project_pull
    check_interval: float = 60
    # power level of moderators, who can change a project's owner and remove projects and ideas
    moderator_level: int = 50
    # most open issues pulled per repository
    max_issues: int = 100
    # access tokens by host name, for private repositories and GitHub's rate limits, e.g. {"github.com": "ghp_..."}
    tokens: dict[str, str] = field(default_factory=dict)
    # allow repositories on loopback, private and other non-public addresses, e.g. in the bot's own network
    allow_private_addresses: bool = False


plugin = Plugin(
    "projects_new",
    category="Organisation",
    description="Register projects, collect ideas for them and vote on the ideas, synced with a repository's issues",
    config=Config,
)

MAX_POSTED: int = 500
"""number of posted idea messages whose reactions count as votes"""

FETCH_TIMEOUT_SECONDS: int = 20
PAGE_SIZE: int = 50
PARALLEL_REQUESTS: int = 5
USER_AGENT: str = "nio-smith projects_new plugin (+https://code.pack.rocks/alturiak/nio-smith)"

VOTE_REACTION: str = "👍"


class RepoError(Exception):
    """A repository that couldn't be pulled, with the reason for the user"""


# --- data


def new_store() -> dict:
    """
    :return: {"next_id": id of the next project, unique across rooms,
              "projects": {id: project},
              "posted": [{"event_id", "room", "project", "idea"}, newest first]: idea messages whose reactions count as votes}
             A project: {"name", "room": its home room, "shared_with": [room ids], "owner": user id, "created": {"by", "at"},
                         "repo": url or "", "label": label filter of pulled issues or "", "next_idea": id of its next idea,
                         "ideas": {id: idea}, "pull": {"at", "error"} after the last pull}
             An idea: {"text", "issue": issue number or None, "by": user id, None if pulled from the repository, "at",
                       "votes": [user ids], "repo_votes": thumbs-up of its issue on the repository}
    """

    return {"next_id": 1, "projects": {}, "posted": []}


async def read_store(ctx: Context) -> dict:
    return await ctx.data.get("store") or new_store()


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
    :return: the projects shown in a room, its own and those shared with it, by id
    """

    return {pid: project for pid, project in store["projects"].items() if project["room"] == room_id or room_id in project["shared_with"]}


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
    raise UserError(f"No project `{escape(reference)}` here, `project_list` lists the projects of this room.")


def find_idea(project: dict, reference: str) -> tuple[str, dict]:
    iid: str = reference.lstrip("#")
    if iid not in project["ideas"]:
        raise UserError(f"{escape(project['name'])} has no idea `{escape(reference)}`.")
    return iid, project["ideas"][iid]


def vote_count(idea: dict) -> int:
    return len(idea["votes"]) + idea.get("repo_votes", 0)


def votes_text(idea: dict) -> str:
    total: int = vote_count(idea)
    text: str = f"{total} vote{'s' if total != 1 else ''}"
    if idea.get("repo_votes"):
        text += f" ({len(idea['votes'])} here, {idea['repo_votes']} on the repo)"
    return text


def sorted_ideas(project: dict) -> list[tuple[str, dict]]:
    """
    :return: the ideas of a project, most votes first, older first if they have as many
    """

    return sorted(project["ideas"].items(), key=lambda item: (-vote_count(item[1]), int(item[0])))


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
        room: str = resolve(project["room"])
        # a project isn't shared with its own room, e.g. if it was shared with the room that replaced its home room
        shared: list[str] = [other for other in dict.fromkeys(resolve(other) for other in project["shared_with"]) if other != room]
        if room != project["room"] or shared != project["shared_with"]:
            project["room"], project["shared_with"] = room, shared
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
    """Move the projects of an upgraded room and its shares to its replacement"""

    store: dict = await read_store(ctx)
    resolve_rooms(store, lambda room_id: new_room_id if room_id == old_room_id else room_id)
    # the old room's idea messages can't be reacted to anymore
    store["posted"] = [posted for posted in store["posted"] if posted["room"] != old_room_id]
    await store_store(ctx, store)
    return []


# --- rooms and users


def bot_room(ctx: Context, room_id: str) -> Room | None:
    return next((room for room in ctx.bot.rooms() if room.id == room_id), None)


def room_name(ctx: Context, room_id: str) -> str:
    room: Room | None = bot_room(ctx, room_id)
    name: str = room.name if room else ""
    return f"{escape(name)} (`{room_id}`)" if name and name != room_id else f"`{room_id}`"


async def user_name(ctx: CommandContext, user_id: str) -> str:
    """
    :return: the display name of a user in the room, the user id if they aren't a member, without mentioning them
    """

    member = await ctx.room.member(user_id)
    return escape(member.display_name if member and member.display_name else user_id)


def require_home(ctx: CommandContext, project: dict, action: str):
    if project["room"] != ctx.room.id:
        raise UserError(f"{escape(project['name'])} is shared by {room_name(ctx, project['room'])}, {action} there.")


def require_owner(ctx: CommandContext, project: dict, action: str):
    require_home(ctx, project, action)
    if ctx.sender.id != project["owner"]:
        raise UserError(f"Only the owner of {escape(project['name'])}, {escape(project['owner'])}, can {action}.")


async def is_moderator(ctx: CommandContext) -> bool:
    return await ctx.room.power_level(ctx.sender.id) >= ctx.config.moderator_level


# --- repositories


def is_url(word: str) -> bool:
    return bool(re.match(r"^https?://", word, re.I))


def parse_repo(url: str) -> tuple[str, str, str, str]:
    """
    :return: the kind of the repository ("github" or "forgejo", also for Gitea), the base url of its host, its owner and name
    :raises UserError: if it isn't the url of a repository
    """

    parts = urlsplit(url)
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


async def get_json(session: aiohttp.ClientSession, url: str, allow_private: bool):
    await check_address(url, allow_private)
    try:
        async with session.get(url, allow_redirects=False) as response:
            if response.status == 404:
                raise RepoError("repository not found")
            if response.status != 200:
                raise RepoError(f"HTTP status {response.status}")
            return await response.json(content_type=None)
    except TimeoutError as err:
        raise RepoError(f"no response within {FETCH_TIMEOUT_SECONDS}s") from err
    except aiohttp.ClientError as err:
        raise RepoError(f"connection failed ({type(err).__name__})") from err
    except ValueError as err:
        raise RepoError("the answer isn't JSON") from err


async def fetch_issues(config: Config, repo: str, label: str) -> dict[int, dict]:
    """
    Fetch the open issues of a repository, without pull requests
    :param label: only issues with this label, all if empty
    :return: {number: {"title", "votes": thumbs-up reactions}}
    :raises RepoError: if they couldn't be fetched
    """

    kind, base, owner, name = parse_repo(repo)
    host: str = urlsplit(base).hostname or ""
    headers: dict[str, str] = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token := config.tokens.get(host):
        headers["Authorization"] = f"token {token}"
    api: str = f"https://api.github.com/repos/{quote(owner)}/{quote(name)}" if kind == "github" else f"{base}/api/v1/repos/{quote(owner)}/{quote(name)}"
    filtered: str = f"&labels={quote(label)}" if label else ""
    issues: dict[int, dict] = {}
    timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        page: int = 1
        while len(issues) < config.max_issues:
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
                async with semaphore:
                    listed = await get_json(session, f"{api}/issues/{number}/reactions", config.allow_private_addresses)
                # one reaction per user and emoji
                issues[number]["votes"] = sum(1 for reaction in listed or [] if isinstance(reaction, dict) and reaction.get("content") in ("+1", VOTE_REACTION))

            await asyncio.gather(*(reactions(number) for number in issues))
    return issues


def apply_issues(project: dict, issues: dict[int, dict]) -> tuple[int, int]:
    """
    Add new issues to a project as ideas, update the text of ideas pulled before and the repository votes of all ideas
    with an issue
    :return: the numbers of new and of changed ideas
    """

    by_issue: dict[int, dict] = {idea["issue"]: idea for idea in project["ideas"].values() if idea.get("issue") is not None}
    added, changed = 0, 0
    for number, issue in sorted(issues.items()):
        votes: int = issue["votes"] or 0
        idea: dict | None = by_issue.get(number)
        if idea is None:
            project["ideas"][str(project["next_idea"])] = {"text": issue["title"], "issue": number, "by": None, "at": now(), "votes": [], "repo_votes": votes}
            project["next_idea"] += 1
            added += 1
            continue
        before: tuple = (idea["text"], idea.get("repo_votes", 0))
        # ideas added by users keep their text, those pulled before follow the issue's title
        if idea["by"] is None and issue["title"]:
            idea["text"] = issue["title"]
        idea["repo_votes"] = votes
        if (idea["text"], idea["repo_votes"]) != before:
            changed += 1
    return added, changed


async def pull_project(ctx: Context, pid: str, label: str | None = None) -> tuple[int, int, int]:
    """
    Pull the open issues of a project's repository
    :param label: the label filter, the project's if None
    :return: the numbers of issues, of new ideas and of changed ones
    :raises RepoError: if the repository couldn't be pulled, also stored with the project
    """

    store: dict = await read_store(ctx)
    project: dict = store["projects"][pid]
    try:
        issues: dict[int, dict] = await fetch_issues(ctx.config, project["repo"], project["label"] if label is None else label)
    except (RepoError, UserError) as err:
        store = await read_store(ctx)
        if pid in store["projects"]:
            store["projects"][pid]["pull"] = {"at": now(), "error": str(err)}
            await store_store(ctx, store)
        raise RepoError(str(err)) from err
    # the store may have changed while fetching
    store = await read_store(ctx)
    if pid not in store["projects"]:
        return len(issues), 0, 0
    project = store["projects"][pid]
    added, changed = apply_issues(project, issues)
    project["pull"] = {"at": now(), "error": None}
    await store_store(ctx, store)
    return len(issues), added, changed


@plugin.every(lambda config: timedelta(minutes=config.check_interval if config.check_interval > 0 else 60))
async def pull_repositories(ctx: TimerContext):
    """Pull the issues of all projects with a repository, silently: new ideas show up in idea_list"""

    if ctx.config.check_interval <= 0:
        return
    store: dict = await read_store(ctx)
    for pid in [pid for pid, project in store["projects"].items() if project["repo"]]:
        try:
            await pull_project(ctx, pid)
        except RepoError as err:
            ctx.log.info(f"projects_new: couldn't pull the repository of project {pid}: {err}")


# --- projects


@plugin.command("project_add")
async def project_add(ctx: CommandContext, *name_and_repository: str):
    """
    Register a project in this room, with an optional GitHub or Forgejo repository whose open issues become ideas,
    optionally only those with a label

    Usage: `project_add <name> [<repository url> [<label>]]`. You're the project's owner.
    """

    words: list[str] = list(name_and_repository)
    at: int = next((index for index, word in enumerate(words) if is_url(word)), len(words))
    name: str = " ".join(words[:at]).strip()
    repo: str = words[at] if at < len(words) else ""
    label: str = " ".join(words[at + 1 :])
    if not name or name.isdigit():
        raise UserError(f"Usage: `{ctx.bot.command_prefix}project_add <name> [<repository url> [<label>]]`, the name can't be a number")
    store: dict = await read_store(ctx)
    if any(project["name"].lower() == name.lower() for project in visible_projects(store, ctx.room.id).values()):
        raise UserError(f"This room has a project named {escape(name)} already.")
    if repo:
        repo = normalized_repo(repo)
    pid: str = str(store["next_id"])
    store["next_id"] += 1
    store["projects"][pid] = {
        "name": name,
        "room": ctx.room.id,
        "shared_with": [],
        "owner": ctx.sender.id,
        "created": {"by": ctx.sender.id, "at": now()},
        "repo": repo,
        "label": label,
        "next_idea": 1,
        "ideas": {},
    }
    await store_store(ctx, store)
    message: str = f"Project **{escape(name)}** registered as `{pid}`, owned by {await user_name(ctx, ctx.sender.id)}."
    if repo:
        try:
            total, added, _ = await pull_project(ctx, pid)
        except RepoError as err:
            message += f"  \n⚠️ Couldn't pull the issues of {escape(repo)}: {escape(str(err))}"
        else:
            message += f"  \nPulled {total} open issue{'s' if total != 1 else ''}{' labelled ' + escape(label) if label else ''} as ideas."
    await ctx.reply(message + f"  \nAdd ideas with `{ctx.bot.command_prefix}idea_add {pid} <idea>`.")


@plugin.command("project_list")
async def project_list(ctx: CommandContext):
    """List the projects of this room and those shared with it"""

    store: dict = await read_store(ctx)
    projects: dict[str, dict] = visible_projects(store, ctx.room.id)
    if not projects:
        raise UserError(f"This room has no projects. Register one with `{ctx.bot.command_prefix}project_add <name> [<repository url> [<label>]]`.")
    lines: list[str] = []
    for pid, project in sorted(projects.items(), key=lambda item: int(item[0])):
        count: int = len(project["ideas"])
        line: str = f"- `{pid}` **{escape(project['name'])}** · {count} idea{'s' if count != 1 else ''} · owner {await user_name(ctx, project['owner'])}"
        if project["repo"]:
            line += f" · [repository]({project['repo']})" + (f" (label {escape(project['label'])})" if project["label"] else "")
        if project["room"] != ctx.room.id:
            line += f" · shared by {room_name(ctx, project['room'])}"
        if (project.get("pull") or {}).get("error"):
            line += f"  \n  ⚠️ last pull failed: {escape(project['pull']['error'])}"
        lines.append(line)
    await ctx.reply("**Projects of this room:**  \n" + "  \n".join(lines))


@plugin.command("project_remove")
async def project_remove(ctx: CommandContext, project: str):
    """Remove a project with its ideas, by its owner or a moderator"""

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    require_home(ctx, found, "remove it")
    if ctx.sender.id != found["owner"] and not await is_moderator(ctx):
        raise UserError(f"Only the owner of {escape(found['name'])} or a moderator can remove it.")
    del store["projects"][pid]
    store["posted"] = [posted for posted in store["posted"] if posted["project"] != pid]
    await store_store(ctx, store)
    await ctx.reply(f"Project **{escape(found['name'])}** (`{pid}`) removed, with its {len(found['ideas'])} ideas.")


@plugin.command("project_owner")
async def project_owner(ctx: CommandContext, project: str, owner: User | None = None):
    """
    Show a project's owner, or make another member of this room its owner (moderators only)
    """

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    if owner is None:
        await ctx.reply(f"**{escape(found['name'])}** is owned by {await user_name(ctx, found['owner'])}.")
        return
    require_home(ctx, found, "change its owner")
    if not await is_moderator(ctx):
        raise UserError(f"Only moderators (power level {ctx.config.moderator_level}) can change the owner of a project.")
    if not await ctx.room.member(owner.id):
        raise UserError(f"{escape(owner.id)} isn't a member of this room.")
    found["owner"] = owner.id
    store["projects"][pid] = found
    await store_store(ctx, store)
    await ctx.reply(f"**{escape(found['name'])}** is now owned by {await user_name(ctx, owner.id)}.")


@plugin.command("project_repo")
async def project_repo(ctx: CommandContext, project: str, repo: str = "", label: str = ""):
    """
    Set the repository of a project and the label of the issues pulled from it, or remove it without a url (owner only)

    Ideas pulled before are kept.
    """

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    require_owner(ctx, found, "change its repository")
    if repo and not is_url(repo):
        raise UserError(f"Usage: `{ctx.bot.command_prefix}project_repo <project> [<repository url> [<label>]]`")
    found["repo"], found["label"] = (normalized_repo(repo), label) if repo else ("", "")
    found.pop("pull", None)
    store["projects"][pid] = found
    await store_store(ctx, store)
    if not repo:
        await ctx.reply(f"**{escape(found['name'])}** has no repository anymore, its ideas are kept.")
        return
    try:
        total, added, changed = await pull_project(ctx, pid)
    except RepoError as err:
        raise UserError(f"Repository of **{escape(found['name'])}** set, but its issues couldn't be pulled: {escape(str(err))}")
    await ctx.reply(f"Repository of **{escape(found['name'])}** set to {escape(found['repo'])}: pulled {total} open issues, {added} new ideas.")


@plugin.command("project_pull")
async def project_pull(ctx: CommandContext, project: str, label: str | None = None):
    """
    Pull the open issues of a project's repository as ideas now, optionally with another label than the project's
    (owner only)

    New issues become ideas, the texts of ideas pulled before and the issues' thumbs-up are updated.
    """

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    require_owner(ctx, found, "pull its issues")
    if not found["repo"]:
        raise UserError(f"**{escape(found['name'])}** has no repository, set one with `{ctx.bot.command_prefix}project_repo {pid} <url>`.")
    try:
        total, added, changed = await pull_project(ctx, pid, label)
    except RepoError as err:
        raise UserError(f"Couldn't pull the issues of **{escape(found['name'])}**: {escape(str(err))}")
    await ctx.reply(
        f"Pulled {total} open issue{'s' if total != 1 else ''} of **{escape(found['name'])}**: "
        f"{added} new idea{'s' if added != 1 else ''}, {changed} updated."
    )


@plugin.command("project_share")
async def project_share(ctx: CommandContext, project: str, room: Room | None = None):
    """
    Share a project with another room, which shows it and can add and vote on ideas, or list the rooms it's shared with
    (owner only)

    You and the bot need to be members of the other room.
    """

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    if room is None:
        if found["shared_with"]:
            shares: str = "".join(f"- {room_name(ctx, other)}  \n" for other in found["shared_with"])
            await ctx.reply(f"**{escape(found['name'])}** is shared with:  \n{shares}")
        else:
            await ctx.reply(f"**{escape(found['name'])}** isn't shared with other rooms.")
        return
    require_owner(ctx, found, "share it")
    other_id: str = room.id
    if other_id == ctx.room.id:
        raise UserError("A project can't be shared with its own room.")
    other: Room | None = bot_room(ctx, other_id)
    if other is None:
        raise UserError(f"I'm not in the room `{escape(other_id)}`, project not shared.")
    if not await other.member(ctx.sender.id):
        raise UserError(f"You're not in the room `{escape(other_id)}`, project not shared.")
    if other_id in found["shared_with"]:
        raise UserError(f"**{escape(found['name'])}** is shared with {room_name(ctx, other_id)} already.")
    if any(p["name"].lower() == found["name"].lower() for p in visible_projects(store, other_id).values()):
        raise UserError(f"{room_name(ctx, other_id)} has a project named {escape(found['name'])} already.")
    found["shared_with"].append(other_id)
    store["projects"][pid] = found
    await store_store(ctx, store)
    await ctx.reply(f"**{escape(found['name'])}** is now shared with {room_name(ctx, other_id)}.")
    await ctx.send(
        other_id,
        f"This room now shows the project **{escape(found['name'])}** (`{pid}`) of {room_name(ctx, ctx.room.id)}, shared by {escape(ctx.sender.id)}: "
        f"`{ctx.bot.command_prefix}idea_list {pid}` lists its ideas.",
        mentions=False,
    )


@plugin.command("project_unshare")
async def project_unshare(ctx: CommandContext, project: str, room: Room):
    """Stop sharing a project with another room (owner only)"""

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    require_owner(ctx, found, "unshare it")
    if room.id not in found["shared_with"]:
        raise UserError(f"**{escape(found['name'])}** isn't shared with {room_name(ctx, room.id)}.")
    found["shared_with"].remove(room.id)
    store["projects"][pid] = found
    store["posted"] = [posted for posted in store["posted"] if not (posted["project"] == pid and posted["room"] == room.id)]
    await store_store(ctx, store)
    await ctx.reply(f"**{escape(found['name'])}** is no longer shared with {room_name(ctx, room.id)}.")


# --- ideas


def idea_text(prefix: str, pid: str, project: dict, iid: str, idea: dict) -> str:
    """
    :return: the message showing an idea, whose thumbs-up reactions count as votes
    """

    issue: str = issue_link(project, idea.get("issue"))
    return (
        f"Idea `{iid}` of **{escape(project['name'])}**: {escape(idea['text'])}{' · ' + issue if issue else ''}  \n"
        f"{votes_text(idea)} · react with {VOTE_REACTION} or send `{prefix}vote {pid} {iid}` to vote."
    )


async def post_idea(ctx: CommandContext, store: dict, pid: str, iid: str, intro: str = ""):
    """
    Post an idea as a message whose reactions count as votes
    """

    project: dict = store["projects"][pid]
    sent = await ctx.reply(intro + idea_text(ctx.bot.command_prefix, pid, project, iid, project["ideas"][iid]))
    store["posted"] = [{"event_id": sent.id, "room": ctx.room.id, "project": pid, "idea": iid}] + store["posted"][: MAX_POSTED - 1]
    await store_store(ctx, store)


@plugin.command("idea_add")
async def idea_add(ctx: CommandContext, project: str, *idea: str):
    """
    Add an idea to a project, optionally referring to an issue of its repository as the last word, e.g. `#42`
    """

    words: list[str] = list(idea)
    issue: int | None = None
    if words and re.fullmatch(r"#\d+", words[-1]):
        issue = int(words.pop()[1:])
    text: str = " ".join(words).strip()
    if not text:
        raise UserError(f"Usage: `{ctx.bot.command_prefix}idea_add <project> <idea> [#<issue>]`")
    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    if issue is not None and (known := next((iid for iid, other in found["ideas"].items() if other.get("issue") == issue), None)):
        raise UserError(f"Issue #{issue} is idea `{known}` of {escape(found['name'])} already.")
    iid: str = str(found["next_idea"])
    found["next_idea"] += 1
    found["ideas"][iid] = {"text": text, "issue": issue, "by": ctx.sender.id, "at": now(), "votes": [], "repo_votes": 0}
    store["projects"][pid] = found
    await store_store(ctx, store)
    await post_idea(ctx, store, pid, iid, "Added. ")


@plugin.command("idea")
async def idea_show(ctx: CommandContext, project: str, idea: str):
    """Show an idea of a project with its votes, to vote on it by reaction"""

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    iid, _ = find_idea(found, idea)
    await post_idea(ctx, store, pid, iid)


@plugin.command("idea_list")
async def idea_list(ctx: CommandContext, project: str | None = None):
    """List the ideas of a project, most votes first, or of all projects of this room without one"""

    store: dict = await read_store(ctx)
    prefix: str = ctx.bot.command_prefix
    if project is None:
        projects: dict[str, dict] = visible_projects(store, ctx.room.id)
        if not projects:
            raise UserError(f"This room has no projects. Register one with `{prefix}project_add <name>`.")
        if len(projects) > 1:
            sections: list[str] = []
            for pid, found in sorted(projects.items(), key=lambda item: int(item[0])):
                ideas = sorted_ideas(found)
                top: str = "".join(f"  \n  {iid}. {escape(idea['text'])} · {votes_text(idea)}" for iid, idea in ideas[:3])
                more: str = f"  \n  … {len(ideas) - 3} more" if len(ideas) > 3 else ""
                sections.append(f"**{escape(found['name'])}** (`{pid}`): {len(ideas)} idea{'s' if len(ideas) != 1 else ''}{top}{more}")
            await ctx.reply("\n\n".join(sections) + f"\n\n`{prefix}idea_list <project>` lists all ideas of a project.")
            return
        project = next(iter(projects))
    pid, found = find_project(store, ctx.room.id, project)
    ideas = sorted_ideas(found)
    if not ideas:
        await ctx.reply(f"**{escape(found['name'])}** (`{pid}`) has no ideas yet. Add one with `{prefix}idea_add {pid} <idea>`.")
        return
    lines: list[str] = []
    for iid, idea in ideas:
        issue: str = issue_link(found, idea.get("issue"))
        lines.append(f"- `{iid}` {escape(idea['text'])} · {votes_text(idea)}{' · ' + issue if issue else ''}")
    await ctx.reply(f"**Ideas for {escape(found['name'])}** (`{pid}`):  \n" + "  \n".join(lines) + f"\n\n`{prefix}vote {pid} <idea>` votes for an idea.")


@plugin.command("idea_remove")
async def idea_remove(ctx: CommandContext, project: str, idea: str):
    """Remove an idea, by whoever added it, the project's owner or a moderator"""

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    iid, removed = find_idea(found, idea)
    allowed: bool = ctx.sender.id in (removed["by"], found["owner"]) or (found["room"] == ctx.room.id and await is_moderator(ctx))
    if not allowed:
        raise UserError(f"Only whoever added idea `{iid}`, the owner of {escape(found['name'])} or a moderator can remove it.")
    del found["ideas"][iid]
    store["projects"][pid] = found
    store["posted"] = [posted for posted in store["posted"] if (posted["project"], posted["idea"]) != (pid, iid)]
    await store_store(ctx, store)
    note: str = " It's pulled again while its issue is open." if removed.get("issue") is not None and found["repo"] and removed["by"] is None else ""
    await ctx.reply(f"Idea `{iid}` of **{escape(found['name'])}** removed.{note}")


@plugin.command("vote")
async def vote(ctx: CommandContext, project: str, idea: str):
    """Vote for an idea of a project, or take your vote back"""

    store: dict = await read_store(ctx)
    pid, found = find_project(store, ctx.room.id, project)
    iid, voted = find_idea(found, idea)
    if ctx.sender.id in voted["votes"]:
        voted["votes"].remove(ctx.sender.id)
        action: str = "Vote taken back"
    else:
        voted["votes"].append(ctx.sender.id)
        action = "Voted"
    store["projects"][pid] = found
    await store_store(ctx, store)
    await ctx.reply(f"{action}: idea `{iid}` of **{escape(found['name'])}** ({escape(voted['text'])}) has {votes_text(voted)}.")


@plugin.on(Reaction)
async def vote_by_reaction(ctx: EventContext[Reaction]):
    """Count a thumbs-up to a posted idea as a vote for it, and show the new count in the message"""

    if not ctx.event.key.startswith(VOTE_REACTION) or ctx.event.sender == ctx.bot.user_id:
        return
    store: dict = await read_store(ctx)
    posted: dict | None = next((posted for posted in store["posted"] if posted["event_id"] == ctx.event.relates_to), None)
    if posted is None or posted["room"] != ctx.event.room_id:
        return
    project: dict | None = store["projects"].get(posted["project"])
    if project is None or posted["idea"] not in project["ideas"] or ctx.event.room_id not in [project["room"], *project["shared_with"]]:
        return
    idea: dict = project["ideas"][posted["idea"]]
    if ctx.event.sender in idea["votes"]:
        return
    idea["votes"].append(ctx.event.sender)
    await store_store(ctx, store)
    await ctx.room.message(posted["event_id"]).edit(idea_text(ctx.bot.command_prefix, posted["project"], project, posted["idea"], idea))
