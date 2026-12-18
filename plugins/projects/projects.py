"""
Projects: register projects, collect ideas for them and vote on the ideas. A project can be shared with other rooms and
synced with the open issues of a GitHub or Forgejo repository, whose thumbs-up reactions count as votes too.
"""

import asyncio
import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import quote as url_quote, urlsplit

import aiohttp

from smith_api import CommandContext, Context, EventContext, MatrixRequestError, Plugin, Reaction, Room, TimerContext, UpgradeContext, User, UserError


@dataclass
class Config:
    """projects.yaml"""

    # minutes between automatic pulls of the repositories' issues, at least one
    check_interval: float = 60
    # the power level needed to change a project's owner
    power_level: int = 50
    # tokens for the APIs, optional: public repositories need none
    github_token: str = ""
    forgejo_token: str = ""
    # allow repositories on loopback, private and other non-public addresses
    allow_private_addresses: bool = False


plugin = Plugin("projects", category="General", description="Register projects, collect ideas and vote on them", config=Config)

# time to wait for a repository's server
FETCH_TIMEOUT_SECONDS = 20
# idea messages per room whose reactions are counted as votes
MAX_POSTED = 20
# issues pulled per repository and pull, the first page the APIs return
MAX_ISSUES = 100
# maximum length of a message's markdown, events are limited to 64KiB including the HTML version and encryption
MAX_MESSAGE_LENGTH = 16000
USER_AGENT = "nio-smith projects plugin (+https://code.pack.rocks/alturiak/nio-smith)"

# characters formatting text anywhere in markdown
MARKDOWN_INLINE = re.compile(r"([\\`*_\[\]<>&~|])")


def escape(text: str) -> str:
    """
    Escape text taken from users or issues, so that it's shown as it is instead of being formatted as markdown
    :param text: the text
    :return: the escaped text
    """

    return MARKDOWN_INLINE.sub(r"\\\1", text)


class RepoError(Exception):
    """A repository couldn't be read, the message can be shown to users"""


# --- repositories


def parse_repo(url: str) -> tuple[str, str, str, str]:
    """
    :param url: the url of a GitHub or Forgejo repository, e.g. `https://github.com/owner/repo`
    :return: the kind ("github" or "forgejo"), the base url of its API, the owner and the repository
    :raises RepoError: if the url isn't one of a repository
    """

    parts = urlsplit(url)
    path: list[str] = [part for part in parts.path.split("/") if part]
    if parts.scheme not in ("http", "https") or not parts.hostname or len(path) != 2:
        raise RepoError(f"`{url}` isn't a repository URL, use one like `https://github.com/owner/repo`")
    owner: str = path[0]
    repo: str = path[1].removesuffix(".git")
    if parts.hostname.lower() == "github.com":
        return "github", "https://api.github.com", owner, repo
    port: str = f":{parts.port}" if parts.port else ""
    return "forgejo", f"{parts.scheme}://{parts.hostname}{port}/api/v1", owner, repo


async def check_address(url: str, allow_private: bool) -> None:
    """
    Refuse urls whose host resolves to a loopback, private or otherwise non-public address, unless allow_private is set:
    the repository's content is posted to the rooms, which mustn't reveal services of the bot's network
    :param url: the url
    :param allow_private: whether repositories on non-public addresses are allowed
    :raises RepoError: if the url is refused
    """

    parts = urlsplit(url)
    if not parts.hostname:
        raise RepoError("the url has no host")
    if allow_private:
        return
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, parts.port or (443 if parts.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except (socket.gaierror, UnicodeError) as err:
        raise RepoError(f"can't resolve {parts.hostname}") from err
    for address in addresses:
        ip = ipaddress.ip_address(address[4][0].split("%")[0])
        if not ip.is_global:
            raise RepoError(f"{parts.hostname} is not a public address")


async def issue_votes(session: aiohttp.ClientSession, kind: str, api_base: str, owner: str, repo: str, issue: dict, allow_private: bool) -> int:
    """
    :return: the thumbs-up reactions of an issue, its votes on the repository
    """

    reactions: Any = issue.get("reactions")
    if isinstance(reactions, dict):
        # GitHub carries the reactions in the issue, Forgejo's list may do so too
        if "+1" in reactions:
            return int(reactions["+1"] or 0)
        return int(reactions.get("total_count") or 0)
    if kind != "forgejo":
        return 0
    # Forgejo's issue list doesn't carry the reactions, they're fetched per issue
    url: str = f"{api_base}/repos/{url_quote(owner)}/{url_quote(repo)}/issues/{issue['number']}/reactions"
    try:
        await check_address(url, allow_private)
        async with session.get(url) as response:
            if response.status != 200:
                return 0
            data: Any = await response.json()
    except (TimeoutError, aiohttp.ClientError):
        return 0
    total: int = 0
    for reaction in data if isinstance(data, list) else []:
        if isinstance(reaction, dict) and str(reaction.get("content") or "") in ("+1", "👍"):
            # aggregated reactions carry a count, single ones don't
            total += int(reaction["count"]) if "count" in reaction else 1
    return total


async def fetch_issues(ctx: Context, project: dict, label: str = "") -> list[dict]:
    """
    Fetch the open issues of a project's repository
    :param project: the project, with its repo_url
    :param label: only issues with this label, the project's own if empty
    :return: the issues as dicts with number, title and votes
    :raises RepoError: if the repository couldn't be read
    """

    kind, api_base, owner, repo = parse_repo(project["repo_url"])
    token: str = ctx.config.github_token if kind == "github" else ctx.config.forgejo_token
    headers: dict[str, str] = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}" if kind == "github" else f"token {token}"
    label = label or project.get("label") or ""
    if kind == "github":
        url: str = f"{api_base}/repos/{url_quote(owner)}/{url_quote(repo)}/issues?state=open&per_page={MAX_ISSUES}"
    else:
        url = f"{api_base}/repos/{url_quote(owner)}/{url_quote(repo)}/issues?state=open&limit={MAX_ISSUES}"
    if label:
        url += f"&labels={url_quote(label)}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS), headers=headers) as session:
            await check_address(url, ctx.config.allow_private_addresses)
            async with session.get(url) as response:
                if response.status != 200:
                    raise RepoError(f"HTTP status {response.status}")
                issues: Any = await response.json()
            if not isinstance(issues, list):
                raise RepoError("the API didn't answer with a list of issues")
            result: list[dict] = []
            for issue in issues:
                if not isinstance(issue, dict) or not isinstance(issue.get("number"), int):
                    continue
                if kind == "github" and "pull_request" in issue:
                    # GitHub's issues API lists pull requests too
                    continue
                votes: int = await issue_votes(session, kind, api_base, owner, repo, issue, ctx.config.allow_private_addresses)
                result.append({"number": issue["number"], "title": str(issue.get("title") or ""), "votes": votes})
            return result
    except TimeoutError as err:
        raise RepoError(f"no response within {FETCH_TIMEOUT_SECONDS}s") from err
    except aiohttp.ClientError as err:
        raise RepoError(f"connection failed ({type(err).__name__})") from err


# --- data


def new_store() -> dict:
    """
    :return: an empty store: {"next_project_id", "next_idea_id": the ids to give next, unique across rooms,
             "projects": {project id: project}, "rooms": {room id: {"posted": [{"event_id", "project", "idea"}]}}}
             A project: {"name", "repo_url", "label", "owner", "home_room", "added": {"by", "at"},
                         "shared_with": [room id], "ideas": {idea id: idea}, "error": the last pull's error, only if any}
             An idea: {"text", "issue_id", "added": {"by", "at"}, "votes": [user id], "repo_votes": int}
    """

    return {"next_project_id": 1, "next_idea_id": 1, "projects": {}, "rooms": {}}


async def read_store(ctx: Context) -> dict:
    """:return: the store, see new_store()"""

    return await ctx.data.get("store") or new_store()


async def store_store(ctx: Context, store: dict) -> None:
    await ctx.data.set("store", store)


def visible_projects(store: dict, room_id: str) -> dict[str, dict]:
    """:return: the projects shown in a room, by id: their own and those shared with it"""

    return {
        project_id: project for project_id, project in store["projects"].items() if project["home_room"] == room_id or room_id in project.get("shared_with", [])
    }


def find_project(store: dict, room_id: str, given: str) -> tuple[str, dict]:
    """
    Find a project shown in a room, by its id or its name (ignoring case)
    :raises UserError: if there's none, or several with that name
    """

    projects: dict[str, dict] = visible_projects(store, room_id)
    if given in projects:
        return given, projects[given]
    matches: list[tuple[str, dict]] = [(project_id, project) for project_id, project in projects.items() if project["name"].lower() == given.lower()]
    if not matches:
        raise UserError(f"Project `{given}` not found, see `project_list` for the projects of this room")
    if len(matches) > 1:
        raise UserError(f"Several projects are named `{given}`, use their id: {', '.join(project_id for project_id, _ in matches)}")
    return matches[0]


def home_project(store: dict, ctx: CommandContext, given: str) -> tuple[str, dict]:
    """
    Find a project of the room the command is sent in, not one only shared with it
    :raises UserError: if it's none, or shared by another room
    """

    project_id, project = find_project(store, ctx.room.id, given)
    if project["home_room"] != ctx.room.id:
        raise UserError(f"Project `{project_id}` is shared by {room_name(ctx, project['home_room'])}, it can only be changed there")
    return project_id, project


def remember_posted(store: dict, room_id: str, event_id: str, project_id: str, idea_id: str) -> None:
    """Keep an idea message whose reactions count as votes, the oldest ones drop out"""

    posted: list[dict] = store["rooms"].setdefault(room_id, {}).setdefault("posted", [])
    posted[:0] = [{"event_id": event_id, "project": project_id, "idea": idea_id}]
    del posted[MAX_POSTED:]


# --- formatting


def room_name(ctx: Context, room_id: str) -> str:
    """
    :return: the name of a room the bot is in, followed by its id, or only its id
    """

    room: Room | None = next((room for room in ctx.bot.rooms() if room.id == room_id), None)
    name: str = room.name if room else ""
    return f"{escape(name)} (`{room_id}`)" if name and name != room_id else f"`{room_id}`"


async def user_name(ctx: Context, user_id: str) -> str:
    """:return: the display name of a user, their id if it can't be found"""

    try:
        profile = await ctx.users.profile(user_id)
        if profile.display_name:
            return profile.display_name
    except MatrixRequestError:
        pass
    return user_id


def vote_count(idea: dict) -> int:
    """:return: the votes of an idea: its users' and the repository's"""

    return len(idea.get("votes") or []) + int(idea.get("repo_votes") or 0)


def votes_text(idea: dict) -> str:
    """:return: the votes of an idea as text, with the repository's counted out if there are any"""

    total: int = vote_count(idea)
    repo_votes: int = int(idea.get("repo_votes") or 0)
    counted: str = f"{total} vote{'s' if total != 1 else ''}"
    if repo_votes:
        return f"{counted} ({len(idea.get('votes') or [])} here, {repo_votes} on the repo)"
    return counted


def idea_text(project: dict, idea_id: str, idea: dict) -> str:
    """:return: the text of an idea, as posted to a room"""

    details: list[str] = [votes_text(idea)]
    if idea.get("issue_id") and project.get("repo_url"):
        details.append(f"[issue {idea['issue_id']}]({project['repo_url']}/issues/{idea['issue_id']})")
    return f"**Idea {idea_id} of {escape(project['name'])}:** {escape(idea['text'])}  \n*{' · '.join(details)}*"


def idea_line(project: dict, idea_id: str, idea: dict) -> str:
    """:return: one line of an idea, as idea_list and the pull messages show it"""

    line: str = f"{idea_id}. {escape(idea['text'])} · {votes_text(idea)}"
    if idea.get("issue_id") and project.get("repo_url"):
        line += f" · [issue {idea['issue_id']}]({project['repo_url']}/issues/{idea['issue_id']})"
    return line


# --- commands


@plugin.command("project_add")
async def project_add_command(ctx: CommandContext, *args: str):
    """
    Register a project: `project_add <name> [repo URL] [label]`

    The name is everything before the repo URL, the label everything after it. The sender becomes the project's owner.
    """

    usage: str = f"Usage: `{ctx.bot.command_prefix}project_add <name> [repo URL] [label]`"
    if not args:
        raise UserError(usage)
    # the repo URL is the first argument containing "://", what's before it the name, what's after it the label
    url_index: int = next((index for index, arg in enumerate(args) if "://" in arg), len(args))
    name: str = " ".join(args[:url_index]).strip()
    repo_url: str = args[url_index] if url_index < len(args) else ""
    label: str = " ".join(args[url_index + 1 :]).strip()
    if not name:
        raise UserError(usage)
    if repo_url:
        try:
            parse_repo(repo_url)
        except RepoError as err:
            raise UserError(str(err)) from err

    store: dict = await read_store(ctx)
    project_id: str = str(store["next_project_id"])
    store["next_project_id"] += 1
    store["projects"][project_id] = {
        "name": name,
        "repo_url": repo_url,
        "label": label,
        "owner": ctx.sender.id,
        "home_room": ctx.room.id,
        "added": {"by": ctx.sender.id, "at": time.time()},
        "shared_with": [],
        "ideas": {},
    }
    await store_store(ctx, store)

    message: str = f"Project **{escape(name)}** registered as `{project_id}`, you're its owner."
    if repo_url:
        message += f"\nIts open issues are pulled from {escape(repo_url)}" + (f" with the label `{escape(label)}`" if label else "")
        message += f", run `{ctx.bot.command_prefix}project_pull {project_id}` to import them now."
    message += f"\nAdd ideas with `{ctx.bot.command_prefix}idea_add {project_id} <text>`."
    await ctx.reply(message, link_previews=False)


@plugin.command("project_list")
async def project_list_command(ctx: CommandContext):
    """List the projects of this room and those shared with it"""

    store: dict = await read_store(ctx)
    projects: dict[str, dict] = visible_projects(store, ctx.room.id)
    if not projects:
        await ctx.reply(f"This room has no projects. Register one with `{ctx.bot.command_prefix}project_add <name>`.", link_previews=False)
        return
    lines: list[str] = ["**Projects shown in this room:**  "]
    for project_id, project in sorted(projects.items(), key=lambda item: int(item[0])):
        ideas: int = len(project["ideas"])
        line: str = f"- `{project_id}` **{escape(project['name'])}** · owner: {escape(await user_name(ctx, project['owner']))}"
        line += f" · {ideas} idea{'s' if ideas != 1 else ''}"
        if project.get("repo_url"):
            line += f" · [repository]({project['repo_url']})"
        if project["home_room"] != ctx.room.id:
            line += f" · shared by {room_name(ctx, project['home_room'])}"
        elif project.get("shared_with"):
            line += f" · shared with {', '.join(room_name(ctx, room_id) for room_id in project['shared_with'])}"
        lines.append(line)
        if project.get("error"):
            lines.append(f"  ⚠️ {escape(project['error'])}")
    await ctx.reply("\n".join(lines)[:MAX_MESSAGE_LENGTH], link_previews=False)


@plugin.command("idea_add")
async def idea_add_command(ctx: CommandContext, project: str, *words: str):
    """
    Add an idea to a project: `idea_add <project> <text> [issue id]`

    A trailing number is stored as the id of the repository issue the idea belongs to, if the project has a repository.
    The idea is posted to the room, and reactions to it count as votes.
    """

    usage: str = f"Usage: `{ctx.bot.command_prefix}idea_add <project> <text> [issue id]`"
    if not words:
        raise UserError(usage)
    store: dict = await read_store(ctx)
    project_id, proj = home_project(store, ctx, project)
    issue_id: int | None = None
    if proj.get("repo_url") and len(words) > 1 and words[-1].isdigit():
        issue_id = int(words[-1])
        words = words[:-1]
    text: str = " ".join(words).strip()
    if not text:
        raise UserError(usage)

    idea_id: str = str(store["next_idea_id"])
    store["next_idea_id"] += 1
    idea: dict = {"text": text, "issue_id": issue_id, "added": {"by": ctx.sender.id, "at": time.time()}, "votes": [], "repo_votes": 0}
    proj["ideas"][idea_id] = idea
    await store_store(ctx, store)

    sent = await ctx.reply(idea_text(proj, idea_id, idea), notice=False, mentions=False, link_previews=False)
    await sent.react("👍")
    remember_posted(store, ctx.room.id, sent.id, project_id, idea_id)
    await store_store(ctx, store)


async def list_all_projects(ctx: CommandContext, store: dict) -> None:
    """List all projects shown in the room, each on its own paragraph, with their unresolved ideas nested below them"""

    projects: dict[str, dict] = visible_projects(store, ctx.room.id)
    if not projects:
        await ctx.reply(f"This room has no projects. Register one with `{ctx.bot.command_prefix}project_add <name>`.", link_previews=False)
        return
    lines: list[str] = ["**Projects shown in this room:**"]
    for project_id, proj in sorted(projects.items(), key=lambda item: int(item[0])):
        count: int = len(proj["ideas"])
        header: str = f"**{escape(proj['name'])}** (`{project_id}`) · owner: {escape(await user_name(ctx, proj['owner']))}"
        if count:
            header += f" · {count} idea{'s' if count != 1 else ''}"
        if proj.get("repo_url"):
            header += f" · [repository]({proj['repo_url']})"
        if proj["home_room"] != ctx.room.id:
            header += f" · shared by {room_name(ctx, proj['home_room'])}"
        elif proj.get("shared_with"):
            header += f" · shared with {', '.join(room_name(ctx, room_id) for room_id in proj['shared_with'])}"
        ideas: dict[str, dict] = {idea_id: idea for idea_id, idea in proj["ideas"].items() if not idea.get("resolved")}
        resolved: int = count - len(ideas)
        if not ideas:
            # no unresolved ideas: no idea lines, just a note in the header
            header += f" · all {resolved} idea{'s' if resolved != 1 else ''} resolved" if resolved else " · no ideas"
        lines.append("")
        lines.append(header)
        if proj.get("error"):
            lines.append(f"⚠️ {escape(proj['error'])}")
        for idea_id, idea in sorted(ideas.items(), key=lambda item: int(item[0])):
            lines.append(f"  {idea_line(proj, idea_id, idea)}")
        if resolved and ideas:
            lines.append(f"  *{resolved} resolved idea{'s' if resolved != 1 else ''} not shown*")
    await ctx.reply("\n".join(lines)[:MAX_MESSAGE_LENGTH], link_previews=False)


@plugin.command("idea_list")
async def idea_list_command(ctx: CommandContext, project: str | None = None):
    """List the ideas of a project, or of all projects shown in this room: `idea_list [<project>]`

    Resolved ideas are hidden, their number is noted below the list. Without a project, all projects shown in this
    room are listed, each on its own paragraph, with their unresolved ideas nested below them.
    """

    store: dict = await read_store(ctx)
    if project is None:
        await list_all_projects(ctx, store)
        return
    project_id, proj = find_project(store, ctx.room.id, project)
    ideas: dict[str, dict] = {idea_id: idea for idea_id, idea in proj["ideas"].items() if not idea.get("resolved")}
    resolved: int = len(proj["ideas"]) - len(ideas)
    if not ideas:
        if resolved:
            await ctx.reply(f"All {resolved} idea{'s' if resolved != 1 else ''} of project **{escape(proj['name'])}** are resolved.", link_previews=False)
        else:
            await ctx.reply(
                f"Project **{escape(proj['name'])}** has no ideas. Add one with `{ctx.bot.command_prefix}idea_add {project_id} <text>`.",
                link_previews=False,
            )
        return
    lines: list[str] = [f"**Ideas of {escape(proj['name'])}** (`{project_id}`):  "]
    for idea_id, idea in sorted(ideas.items(), key=lambda item: int(item[0])):
        lines.append(idea_line(proj, idea_id, idea))
    if resolved:
        lines.append(f"*{resolved} resolved idea{'s' if resolved != 1 else ''} not shown*")
    await ctx.reply("\n".join(lines)[:MAX_MESSAGE_LENGTH], link_previews=False)


@plugin.command("vote")
async def vote_command(ctx: CommandContext, project: str, idea: int):
    """Toggle your vote for an idea: `vote <project> <idea>`"""

    store: dict = await read_store(ctx)
    project_id, proj = find_project(store, ctx.room.id, project)
    idea_id: str = str(idea)
    if idea_id not in proj["ideas"]:
        raise UserError(f"Idea {idea_id} not found in project `{project_id}`, see `idea_list {project_id}`")
    idea: dict = proj["ideas"][idea_id]
    if idea.get("resolved"):
        raise UserError(f"Idea {idea_id} is resolved")
    votes: list[str] = idea.setdefault("votes", [])
    if ctx.sender.id in votes:
        votes.remove(ctx.sender.id)
        await store_store(ctx, store)
        await ctx.reply(f"Your vote for idea {idea_id} is removed. {votes_text(idea)}", link_previews=False)
    else:
        votes.append(ctx.sender.id)
        await store_store(ctx, store)
        await ctx.reply(f"Voted for idea {idea_id}. {votes_text(idea)}", link_previews=False)


@plugin.command("idea_resolve")
async def idea_resolve_command(ctx: CommandContext, project: str, idea: int):
    """Resolve an idea: `idea_resolve <project> <idea>`

    Resolved ideas are hidden from `idea_list` and can't be voted on, but keep their votes. Reopen them with
    `idea_reopen`. Only possible in the project's home room.
    """

    store: dict = await read_store(ctx)
    project_id, proj = home_project(store, ctx, project)
    idea_id: str = str(idea)
    if idea_id not in proj["ideas"]:
        raise UserError(f"Idea {idea_id} not found in project `{project_id}`, see `idea_list {project_id}`")
    idea: dict = proj["ideas"][idea_id]
    if idea.get("resolved"):
        raise UserError(f"Idea {idea_id} is resolved already")
    idea["resolved"] = {"by": ctx.sender.id, "at": time.time()}
    await store_store(ctx, store)
    await ctx.reply(f"Idea {idea_id} resolved: {escape(idea['text'])}", link_previews=False)


@plugin.command("idea_reopen")
async def idea_reopen_command(ctx: CommandContext, project: str, idea: int):
    """Reopen a resolved idea: `idea_reopen <project> <idea>`"""

    store: dict = await read_store(ctx)
    project_id, proj = home_project(store, ctx, project)
    idea_id: str = str(idea)
    if idea_id not in proj["ideas"]:
        raise UserError(f"Idea {idea_id} not found in project `{project_id}`, see `idea_list {project_id}`")
    idea: dict = proj["ideas"][idea_id]
    if not idea.get("resolved"):
        raise UserError(f"Idea {idea_id} isn't resolved")
    del idea["resolved"]
    await store_store(ctx, store)
    await ctx.reply(f"Idea {idea_id} reopened: {escape(idea['text'])}", link_previews=False)


@plugin.on(Reaction)
async def idea_reaction(ctx: EventContext[Reaction]):
    """Count a reaction to a posted idea message as a vote, once per user"""

    reaction: Reaction = ctx.event
    if not reaction.relates_to or reaction.sender == ctx.bot.user_id:
        return
    store: dict = await read_store(ctx)
    posted: list[dict] = store["rooms"].get(reaction.room_id, {}).get("posted", [])
    entry: dict | None = next((p for p in posted if p["event_id"] == reaction.relates_to), None)
    if not entry:
        return
    idea: dict | None = store["projects"].get(entry["project"], {}).get("ideas", {}).get(entry["idea"])
    if not idea or idea.get("resolved"):
        return
    votes: list[str] = idea.setdefault("votes", [])
    if reaction.sender not in votes:
        votes.append(reaction.sender)
        await store_store(ctx, store)


@plugin.command("project_share")
async def project_share_command(ctx: CommandContext, project: str, room: Room | None = None):
    """
    Share a project with another room, or list the rooms it's shared with: `project_share <project> [room]`

    The other room shows the project and its ideas, but can't change them. Only the project's owner can share it, and
    the sender and the bot need to be members of the other room.
    """

    store: dict = await read_store(ctx)
    project_id, proj = home_project(store, ctx, project)
    if proj["owner"] != ctx.sender.id:
        raise UserError(f"Only the project's owner ({escape(await user_name(ctx, proj['owner']))}) can share it")
    if room is None:
        shared_with: list[str] = proj.get("shared_with", [])
        if shared_with:
            await ctx.reply(
                f"Project `{project_id}` is shared with:  \n" + "".join(f"- {room_name(ctx, room_id)}  \n" for room_id in shared_with), link_previews=False
            )
        else:
            await ctx.reply(
                f"Project `{project_id}` isn't shared with other rooms.  \nUsage: `{ctx.bot.command_prefix}project_share <project> <room>`, "
                f"`{ctx.bot.command_prefix}project_unshare <project> <room>`",
                link_previews=False,
            )
        return

    other_id: str = room.id
    if other_id == proj["home_room"]:
        raise UserError("Error: the project belongs to this room already")
    if other_id in proj.get("shared_with", []):
        raise UserError(f"Project `{project_id}` is shared with {room_name(ctx, other_id)} already")
    if not ctx.bot.is_in_room(other_id):
        raise UserError(f"Error: I'm not in the room `{other_id}`, project not shared")
    if not await room.member(ctx.sender.id):
        raise UserError(f"Error: you're not in the room `{other_id}`, project not shared")

    proj.setdefault("shared_with", []).append(other_id)
    await store_store(ctx, store)
    await ctx.reply(
        f"Project **{escape(proj['name'])}** is now shared with {room_name(ctx, other_id)}: it's shown there, but can only be changed here.",
        link_previews=False,
    )
    await ctx.send(
        other_id,
        f"This room now shows the project **{escape(proj['name'])}** (`{project_id}`), shared by {escape(ctx.sender.id)}.",
        mentions=False,
        link_previews=False,
    )


@plugin.command("project_unshare")
async def project_unshare_command(ctx: CommandContext, project: str, room: Room):
    """Stop sharing a project with another room: `project_unshare <project> <room>`"""

    store: dict = await read_store(ctx)
    project_id, proj = home_project(store, ctx, project)
    if proj["owner"] != ctx.sender.id:
        raise UserError(f"Only the project's owner ({escape(await user_name(ctx, proj['owner']))}) can change its shares")
    other_id: str = room.id
    if other_id not in proj.get("shared_with", []):
        raise UserError(f"Project `{project_id}` isn't shared with {room_name(ctx, other_id)}")
    proj["shared_with"].remove(other_id)
    await store_store(ctx, store)
    await ctx.reply(f"Project **{escape(proj['name'])}** is no longer shared with {room_name(ctx, other_id)}", link_previews=False)


@plugin.command("project_set_owner", power_level=lambda config: config.power_level)
async def project_set_owner_command(ctx: CommandContext, project: str, user: User):
    """Change a project's owner: `project_set_owner <project> <user>`"""

    store: dict = await read_store(ctx)
    project_id, proj = home_project(store, ctx, project)
    proj["owner"] = user.id
    await store_store(ctx, store)
    await ctx.reply(
        f"The owner of project **{escape(proj['name'])}** (`{project_id}`) is now {escape(await user_name(ctx, user.id))} (`{user.id}`).", link_previews=False
    )


# --- pulling the issues of a repository


async def pull_project(ctx: Context, store: dict, project: dict, label: str = "") -> tuple[list[str], int]:
    """
    Pull the open issues of a project's repository into its ideas: new issues become ideas, the texts and repository
    votes of known ideas are updated from their issues
    :param store: the store, changed by the pull
    :param project: the project
    :param label: a label filter overriding the project's own
    :return: the ids of the new ideas and the number of updated ones
    :raises RepoError: if the repository couldn't be read
    """

    issues: list[dict] = await fetch_issues(ctx, project, label)
    known: dict[str, dict] = {str(idea["issue_id"]): idea for idea in project["ideas"].values() if idea.get("issue_id") is not None}
    new_ids: list[str] = []
    updated: int = 0
    for issue in issues:
        number: str = str(issue["number"])
        if number in known:
            idea: dict = known[number]
            if idea.get("repo_votes") != issue["votes"] or (issue["title"] and idea["text"] != issue["title"]):
                idea["repo_votes"] = issue["votes"]
                if issue["title"]:
                    idea["text"] = issue["title"]
                updated += 1
            continue
        idea_id: str = str(store["next_idea_id"])
        store["next_idea_id"] += 1
        project["ideas"][idea_id] = {
            "text": issue["title"],
            "issue_id": issue["number"],
            "added": {"by": ctx.bot.user_id, "at": time.time()},
            "votes": [],
            "repo_votes": issue["votes"],
        }
        new_ids.append(idea_id)
    return new_ids, updated


def pull_message(project: dict, new_ids: list[str], updated: int) -> str:
    """:return: the message about a pull: the new ideas and the number of updated ones"""

    lines: list[str] = []
    if new_ids:
        lines.append(f"**{len(new_ids)} new idea{'s' if len(new_ids) != 1 else ''} of {escape(project['name'])}:**  ")
        lines += [idea_line(project, idea_id, project["ideas"][idea_id]) for idea_id in new_ids]
    if updated:
        lines.append(f"{updated} idea{'s' if updated != 1 else ''} updated from the repository")
    if not lines:
        lines.append(f"No new issues of {escape(project['name'])}")
    return "  \n".join(lines)


@plugin.command("project_pull")
async def project_pull_command(ctx: CommandContext, project: str, label: str = ""):
    """
    Pull the open issues of a project's repository into its ideas: `project_pull <project> [label]`

    New issues become ideas, the texts and votes of known ideas are updated from their issues' thumbs-up reactions.
    Only the project's owner can pull, and only in its home room.
    """

    store: dict = await read_store(ctx)
    project_id, proj = home_project(store, ctx, project)
    if proj["owner"] != ctx.sender.id:
        raise UserError(f"Only the project's owner ({escape(await user_name(ctx, proj['owner']))}) can pull its issues")
    if not proj.get("repo_url"):
        raise UserError(f"Project `{project_id}` has no repository URL")
    try:
        new_ids, updated = await pull_project(ctx, store, proj, label)
    except RepoError as err:
        proj["error"] = str(err)
        await store_store(ctx, store)
        raise UserError(f"Could not pull {escape(proj['repo_url'])}: {escape(str(err))}") from err
    proj["error"] = None
    await store_store(ctx, store)
    await ctx.reply(pull_message(proj, new_ids, updated)[:MAX_MESSAGE_LENGTH], link_previews=False)


@plugin.every(lambda config: timedelta(minutes=max(float(config.check_interval), 1)))
async def pull_all(ctx: TimerContext):
    """Pull the issues of all projects with a repository and post their new ideas to the projects' home rooms"""

    store: dict = await read_store(ctx)
    changed: bool = False
    for project_id, project in store["projects"].items():
        if not project.get("repo_url") or not ctx.bot.is_in_room(project["home_room"]):
            continue
        try:
            new_ids, updated = await pull_project(ctx, store, project)
        except RepoError as err:
            if project.get("error") != str(err):
                ctx.log.warning(f"Could not pull {project['repo_url']}: {err}")
            project["error"] = str(err)
            changed = True
            continue
        project["error"] = None
        changed = True
        if new_ids or updated:
            try:
                await ctx.send(project["home_room"], pull_message(project, new_ids, updated)[:MAX_MESSAGE_LENGTH], link_previews=False)
            except MatrixRequestError as err:
                ctx.log.warning(f"Could not post the new ideas of project {project_id} to {project['home_room']}: {err}")
    if changed:
        await store_store(ctx, store)


# --- room upgrades


@plugin.on_room_upgrade
async def migrate_room(ctx: UpgradeContext, old_room_id: str, new_room_id: str) -> list[str]:
    """Move the projects of an upgraded room, the shares with it and its posted idea messages to the replacement"""

    store: dict = await read_store(ctx)
    changed: bool = False
    for project in store["projects"].values():
        if project["home_room"] == old_room_id:
            project["home_room"] = new_room_id
            changed = True
        if old_room_id in project.get("shared_with", []):
            project["shared_with"] = [new_room_id if room_id == old_room_id else room_id for room_id in project["shared_with"]]
            changed = True
    if old_room_id in store["rooms"]:
        store["rooms"][new_room_id] = store["rooms"].pop(old_room_id)
        changed = True
    if changed:
        await store_store(ctx, store)
    return []
