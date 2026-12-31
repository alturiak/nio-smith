Plugin: projects
===
Register projects, collect ideas for them and vote on the ideas, optionally synced with the issues of a GitHub or
Forgejo repository.

- Projects are shown in the room they're registered in, and in the rooms they're shared with. All these rooms work with
  a project the same way: every command can be used in each of them, and moderators (power level 50) of each of them
  have the same rights. The project's owner, by default whoever registered it, shares it with more rooms and unshares
  it from any of them, also from the one it was registered in, as long as one room is left. Moderators can make another
  member the owner.
- Commands take a project by its id, its name, or the beginning of its name if only one project shown in the room has a
  name beginning like that. Commands about ideas don't need a project if the room has a default project
  (`!project default`) or only one.
- Commands about an idea (`!vote`, `!done`, `!drop`, `!reopen`, `!forget`) find it:
  - by replying to a message showing it, e.g. the answer to `!idea`, with just the command: `!vote`
  - by its number in a list of ideas, replying to the list (`!vote 2`), or in the room's latest list without replying
  - by its issue: `!vote #42`
  - by words of its text: `!vote gigawatts`

  The first word may name a project, to look only at its ideas: `!vote flux 2`, `!vote flux gigawatts`.
- Everyone can vote for an idea, once: with `!vote`, which takes the vote back when sent again, with a 👍 reaction to a
  message showing the idea, or with a number reacting to a list (1️⃣ for its first idea). The bot puts the reactions to
  click on below its messages, and edits them to show the new counts. Lists keep their numbers when they're edited.
- Ideas that are done or dropped are resolved: not listed by `!ideas` and closed for votes, but kept with their votes
  and reopened when needed. `!ideas resolved` lists them.
- A project with a repository has its open issues as ideas, optionally only those with a label. The bot pulls them when
  the repository is set, with `!project pull` and every hour: new issues become ideas, ideas pulled before follow their
  issue's title, and the issues' 👍 count as votes, shown separately ("5 votes (2 here, 3 on the repo)"). Ideas whose
  issue was closed are resolved, as dropped if GitHub says it was closed as not planned, as done otherwise, and reopened
  when their issue is reopened. Ideas resolved in the room stay resolved.
- The bot limits its requests to the servers of repositories. It waits if a server refuses more, as GitHub does after 60
  per hour without an access token. Half of the limit is kept for the hourly pulls, which take the projects of all owners
  in turns. A repository pulled three times by commands within five minutes isn't asked again, but the last pull is used.
- Issues without a usable number or title in the server's answer are skipped, `!project pull` and `!projects` tell how many.
  Titles are cut off after 1000 characters. A project whose repository can't be read doesn't affect the others.
- When a room is upgraded, its projects move to the new room.

## Commands

### idea
Usage: `!idea [<project>] <idea> [#<issue>]`  
Add an idea to a project, optionally referring to an issue of its repository with `#<number>` as the last word. The
first word names the project if it refers to one shown in the room, otherwise the idea goes to the room's default or
only project.

Example: `!idea Needs 1.21 gigawatts #42`
> Added to **Flux Capacitor**: Needs 1.21 gigawatts · #42  
> 0 votes · react with 👍 or reply `!vote` to vote.

### ideas
Usage: `!ideas [<project>] [resolved]`  
List the unresolved ideas of a project, most votes first, numbered to vote on them, or its resolved ideas with
`resolved`. Without a project, the room's default or only project, or the three ideas with the most votes of each
project shown in the room. Lists too long for a message are cut short (`… 12 more`). A project can have 2000 ideas,
resolved ones included, further issues of its repository aren't pulled then. A room can show 100 projects.

Example: `!ideas heart`
> **Ideas for Heart of Gold** (`2`):  
> 1️⃣ Find the Heart of Gold · 5 votes (2 here, 3 on the repo) · [#42](https://code.example.org/zaphod/heart/issues/42)  
> 2️⃣ Don't panic · 1 vote
>
> *1 resolved idea not shown, `!ideas 2 resolved` lists them*
>
> React with a number or reply `!vote <number>` to vote.

### vote
Usage: `!vote [<project>] <number | #issue | words of the idea>`, or `!vote` replying to a message showing an idea  
Vote for an unresolved idea, or take your vote back.

> Voted: **Don't panic** (Heart of Gold) has 2 votes.

### done
Usage: like `vote`  
Resolve an idea as done, by whoever added it, the project's owner, or a moderator: it's not listed by `!ideas` and
can't be voted on, but keeps its votes.

Example: replying `!done 2` to a list
> Done: **Plutonium from the Libyans** (Flux Capacitor)

### drop
Usage: like `vote`  
Resolve an idea as dropped, by the same people.

### reopen
Usage: like `vote`, with the numbers of `!ideas resolved`  
Reopen a resolved idea, by the same people.

### forget
Usage: like `vote`  
Remove an idea with its votes, by whoever added it, the project's owner, or a moderator. Pulled ideas are pulled again
while their issue is open, drop them instead.

### projects
Usage: `!projects`  
List the projects shown in this room, with their default one and the other rooms showing them.

> **Projects of this room:**  
> - `1` **Flux Capacitor** · 2 ideas · owner Marty · default  
> - `2` **Heart of Gold** · 3 ideas · owner Zaphod · [repository](https://code.example.org/zaphod/heart) (label good-first-issue)  
>   ⚠️ last pull failed: HTTP status 503  
> - `3` **Black Mesa** · 1 idea · owner Gordon · also in Lambda (`!lambda:example.org`)

### project
Usage: `!project <action> ...`  
Manage the projects of this room, with the actions below. Without one, the usage of each.

#### project add
Usage: `!project add <name> [<repository url> [<label>]]`  
Register a project in this room, owned by you, optionally (moderators only) with a repository whose open issues (with the label) are
pulled as ideas.

Example: `!project add Flux Capacitor`
> Project **Flux Capacitor** registered as `1`, owned by Marty.  
> Add ideas with `!idea <idea>`.

Example: `!project add Heart of Gold https://code.example.org/zaphod/heart good-first-issue`
> Project **Heart of Gold** registered as `2`, owned by Zaphod.  
> Pulled 2 open issues labelled good-first-issue as ideas.  
> Add ideas with `!idea 2 <idea>`.

A repository that can't be pulled is noted (`⚠️ Couldn't pull the issues of https://code.example.org/zaphod/heart:
repository not found`), the project is registered anyway. Names can't be numbers, and can't be those of another project
shown in the room.

#### project default
Usage: `!project default [<project> | none]`  
Show the room's default project, which commands about ideas are about if they don't name a project, or make a project
the default one, by its owner or a moderator. `none` removes the default, by the same people.

Example: `!project default flux`
> **Flux Capacitor** is now the default project of this room: `!idea <idea>` adds ideas to it.

#### project remove
Usage: `!project remove <project>`  
Remove a project with its ideas from all rooms showing it, by its owner or a moderator.

#### project owner
Usage: `!project owner <project> [<user>]`  
Show the owner of a project, or make another member of this room its owner (moderators), given by their user id or
display name.

Example: `!project owner flux Doc`
> **Flux Capacitor** is now owned by Doc.

#### project repo
Usage: `!project repo <project> [<repository url> [<label>]]`  
Set the repository of a project and the label of the issues pulled from it, and pull them; without a url, remove the
repository (owner only, who has to be a moderator to set one). Ideas pulled before are kept.

#### project pull
Usage: `!project pull <project> [<label>]`  
Pull the open issues of a project's repository now, optionally those with another label than the project's (owner
only), and resolve the ideas whose issue was closed.

> Pulled 3 open issues of **Heart of Gold**: 1 new idea, 1 updated, 1 closed.

#### project share
Usage: `!project share <project> [<room>]`  
Share a project with another room, given by its id or address, or list the rooms showing it (owner only). The owner and
the bot have to be members of the other room, where the bot announces the share and the owner has to be a moderator.

Example: `!project share flux #hill-valley:example.org`
> **Flux Capacitor** is now shared with Hill Valley (`!hillvalley:example.org`).

#### project unshare
Usage: `!project unshare <project> <room>`  
Stop showing a project in a room, any room showing it including this one, unless it's the last one (owner only). The
bot tells the other room.

Example: `!project unshare flux #lambda:example.org`
> **Flux Capacitor** is no longer shown in Lambda (`!lambda:example.org`).

## Configuration
`projects.yaml`, all items are optional:
- `check_interval`: minutes between automatic pulls of the repositories, at least 1, 0 to pull only with `project pull`
  (default: 60). Only projects shown in rooms the bot is in are pulled.
- `moderator_level`: power level of moderators, who change owners and remove any project or idea (default: 50)
- `max_issues`: most open issues pulled per repository (default: 100)
- `tokens`: access tokens by host name, for private repositories and GitHub's rate limits, e.g.
  `{"github.com": "ghp_..."}`. They're only sent over https, to other ports than 443 only with `host:port` as the name, and
  only used for the rooms in `token_rooms`.
- `token_rooms`: ids of the rooms the tokens are used for (default: none). A project's repository has to be set in one of
  them; a project from before v0.3.0 may only be shown in these rooms, or its repository has to be set again. The moderators
  of these rooms can have the bot post the issues of any repository a token gives access to.
- `allow_private_addresses`: allow repositories on loopback, private and other non-public addresses (default: false).
  The issues are posted to rooms, so by default the bot refuses urls that would let users read services in its own
  network.

## External Requirements
- [aiohttp](https://pypi.org/project/aiohttp/) to query the repositories' APIs

## Tests
`plugins/projects/tests/test_projects.py` checks lists of very many ideas, the limits and the
requests to a repository's server, without a homeserver:
```
.venv/bin/python plugins/projects/tests/test_projects.py
```
