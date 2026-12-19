Plugin: projects
===
Register projects, collect ideas for them and vote on the ideas, optionally synced with the open issues of a GitHub or
Forgejo repository.

- Projects are shown in the room they're registered in, and in the rooms they're shared with. All these rooms work with
  a project the same way: every command can be used in each of them, and moderators (power level 50) of each of them
  have the same rights. The project's owner, by default whoever registered it, shares it with more rooms and unshares
  it from any of them, also from the one it was registered in, as long as one room is left. Moderators can make another
  member the owner.
- Project ids are unique across rooms, idea ids per project. Commands take a project by its id, its name, or the
  beginning of its name if only one project shown in the room has a name beginning like that.
- Everyone can vote for an idea, once: with `!vote`, or with a 👍 reaction to the message showing the idea (the answer
  to `!idea_add` and `!idea`), where the bot puts the first 👍 to click on. The bot edits the message to show the new
  count.
- Ideas that are done or dropped are resolved: hidden from `!idea_list`, closed for votes, but kept with their votes and
  reopened when needed.
- A project with a repository has its open issues as ideas, optionally only those with a label. The bot pulls them when
  the repository is set, with `!project_pull` and every hour: new issues become ideas, ideas pulled before follow their
  issue's title, and the issues' 👍 count as votes, shown separately ("5 votes (2 here, 3 on the repo)"). Pulled ideas
  stay when their issue is closed, and resolved ones stay resolved.
- When a room is upgraded, its projects move to the new room.

## Commands

### project_add
Usage: `!project_add <name> [<repository url> [<label>]]`  
Register a project in this room, owned by you, optionally with a repository whose open issues (with the label) are
pulled as ideas.

Example: `!project_add Flux Capacitor`
> Project **Flux Capacitor** registered as `1`, owned by Marty.  
> Add ideas with `!idea_add 1 <idea>`.

Example: `!project_add Heart of Gold https://code.example.org/zaphod/heart good-first-issue`
> Project **Heart of Gold** registered as `2`, owned by Zaphod.  
> Pulled 2 open issues labelled good-first-issue as ideas.  
> Add ideas with `!idea_add 2 <idea>`.

A repository that can't be pulled is noted (`⚠️ Couldn't pull the issues of https://code.example.org/zaphod/heart:
repository not found`), the project is registered anyway. Names can't be numbers, and can't be those of another project
shown in the room.

### project_list
Usage: `!project_list`  
List the projects shown in this room, with the other rooms showing them.

> **Projects of this room:**  
> - `1` **Flux Capacitor** · 2 ideas · owner Marty  
> - `2` **Heart of Gold** · 3 ideas · owner Zaphod · [repository](https://code.example.org/zaphod/heart) (label good-first-issue)  
>   ⚠️ last pull failed: HTTP status 503  
> - `3` **Black Mesa** · 1 idea · owner Gordon · also in Lambda (`!lambda:example.org`)

### project_remove
Usage: `!project_remove <project>`  
Remove a project with its ideas from all rooms showing it, by its owner or a moderator.

### project_owner
Usage: `!project_owner <project> [<owner>]`  
Show the owner of a project, or make another member of this room its owner (moderators).

Example: `!project_owner flux doc`
> **Flux Capacitor** is now owned by Doc.

### project_repo
Usage: `!project_repo <project> [<url>] [<label>]`  
Set the repository of a project and the label of the issues pulled from it, and pull them; without a url, remove the
repository (owner only). Ideas pulled before are kept.

### project_pull
Usage: `!project_pull <project> [<label>]`  
Pull the open issues of a project's repository now, optionally those with another label than the project's (owner
only).

> Pulled 3 open issues of **Heart of Gold**: 1 new idea, 1 updated.

### project_share
Usage: `!project_share <project> [<room>]`  
Share a project with another room, or list the rooms showing it (owner only). The owner and the bot have to be members
of the other room, where the bot announces the share.

Example: `!project_share flux #hill-valley:example.org`
> **Flux Capacitor** is now shared with Hill Valley (`!hillvalley:example.org`).

### project_unshare
Usage: `!project_unshare <project> <room>`  
Stop showing a project in a room, any room showing it including this one, unless it's the last one (owner only). The
bot tells the other room.

Example: `!project_unshare flux #lambda:example.org`
> **Flux Capacitor** is no longer shown in Lambda (`!lambda:example.org`).

### idea_add
Usage: `!idea_add <project> [<idea> ...]`  
Add an idea to a project, optionally referring to an issue of its repository with `#<number>` as the last word.

Example: `!idea_add flux Needs 1.21 gigawatts #42`
> Added. Idea `1` of **Flux Capacitor**: Needs 1.21 gigawatts · #42  
> 0 votes · react with 👍 or send `!vote 1 1` to vote.

### idea
Usage: `!idea <project> <idea>`  
Show an idea with its votes, to vote on it with a reaction.

### idea_list
Usage: `!idea_list [<project>]`  
List the unresolved ideas of a project, most votes first, noting how many are resolved. Without a project, the room's
only project, or the three ideas with the most votes of each project shown in the room. Lists too long for a message
are cut short (`… 12 more`).

Example: `!idea_list heart`
> **Ideas for Heart of Gold** (`2`):  
> - `1` Find the Heart of Gold · 5 votes (2 here, 3 on the repo) · [#42](https://code.example.org/zaphod/heart/issues/42)  
> - `3` Don't panic · 1 vote  
>
> `!vote 2 <idea>` votes for an idea.

### idea_remove
Usage: `!idea_remove <project> <idea>`  
Remove an idea, by whoever added it, the project's owner, or a moderator. Pulled ideas are pulled
again while their issue is open, resolve them instead.

### idea_resolve
Usage: `!idea_resolve <project> <idea>`  
Resolve an idea, by whoever added it, the project's owner, or a moderator: it's hidden from
`!idea_list` and can't be voted on, but keeps its votes.

> Idea `2` of **Flux Capacitor** resolved: Plutonium from the Libyans

### idea_reopen
Usage: `!idea_reopen <project> <idea>`  
Reopen a resolved idea, by the same people.

### vote
Usage: `!vote <project> <idea>`  
Vote for an unresolved idea, or take your vote back.

> Voted: idea `3` of **Heart of Gold** (Don't panic) has 2 votes.

## Configuration
`projects.yaml`, all items are optional:
- `check_interval`: minutes between automatic pulls of the repositories, at least 1, 0 to pull only with `project_pull`
  (default: 60). Only projects shown in rooms the bot is in are pulled.
- `moderator_level`: power level of moderators, who change owners and remove any project or idea (default: 50)
- `max_issues`: most open issues pulled per repository (default: 100)
- `tokens`: access tokens by host name, for private repositories and GitHub's rate limits, e.g.
  `{"github.com": "ghp_..."}`
- `allow_private_addresses`: allow repositories on loopback, private and other non-public addresses (default: false).
  The issues are posted to rooms, so by default the bot refuses urls that would let users read services in its own
  network.

## External Requirements
- [aiohttp](https://pypi.org/project/aiohttp/) to query the repositories' APIs
