Plugin: projects
===
Register projects, collect ideas for them and vote on the ideas.  
A project belongs to the room it was registered in (its home room) and can be shared with other rooms
(`project_share`). It works the same way in every room it is shown in: all commands can be used there, and the
project's owner and the moderators of a room (power level 50) have the same rights everywhere. Project and idea ids
are unique across rooms. When a room is upgraded, its projects, shares and posted idea messages move to the new room.

A project can have the URL of a GitHub or Forgejo repository. Its open issues are pulled into the project's ideas,
manually (`project_pull`) and automatically (every `check_interval` minutes), optionally filtered by a label. The
thumbs-up reactions of an issue count as votes of its idea (`repo_votes`).

## Commands
### project_add
Register a project  
Usage: `!project_add <name> [repo URL] [label]`  

The name is everything before the repo URL, the label everything after it. The sender becomes the project's owner.

Example: `!project_add Heart of Gold https://code.pack.rocks/alturiak/heart good-first-issue`
> Project **Heart of Gold** registered as `1`, you're its owner.  
> Its open issues are pulled from https://code.pack.rocks/alturiak/heart with the label `good-first-issue`, run
> `!project_pull 1` to import them now.  
> Add ideas with `!idea_add 1 <text>`.

### project_list
List the projects of this room and those shared with it  
Usage: `!project_list`  

Shows each project's id, name, owner, number of ideas, repository and shares. A project whose last pull failed shows
the error.

### idea_add
Add an idea to a project  
Usage: `!idea_add <project> <text> [issue id]`  

A trailing number is stored as the id of the repository issue the idea belongs to, if the project has a repository. The idea is posted to the room as a message, and the bot reacts to it
with 👍.

Example: `!idea_add 1 Build a hyperdrive`
> **Idea 1 of Heart of Gold:** Build a hyperdrive  
> *0 votes*

### idea_list
List the ideas of a project, or of all projects shown in this room  
Usage: `!idea_list [<project>]`  

Resolved ideas are hidden, their number is noted below the list. Without a project, all projects shown in this room
are listed, each on its own paragraph, with their unresolved ideas nested below them; projects without unresolved
ideas show only their header.

### vote
Toggle your vote for an idea  
Usage: `!vote <project> <idea>`  

One vote per user and idea. Reactions to a posted idea message count as votes too, once per user; the bot's own
reactions don't count. Votes work in the rooms a project is shared with as well. `idea_list` shows the total, with
the repository's votes counted out.

### idea_resolve / idea_reopen
Resolve an idea, or reopen a resolved one  
Usage: `!idea_resolve <project> <idea>`, `!idea_reopen <project> <idea>`  

Resolved ideas are hidden from `idea_list` and can't be voted on, by command or reaction; their votes are kept, and
they stay resolved when their issue is pulled again.

### project_share / project_unshare
Share a project with another room, or stop sharing it  
Usage: `!project_share <project> [<room>]`, `!project_unshare <project> <room>`  

The project's owner and the moderators of the room (power level 50) can share it. The sender and the bot need to be
members of the other room, which is told about the share. Without a room, `project_share` lists the rooms the project
is shared with. The other room works with the project the same way as the home room.

### project_set_owner
Change a project's owner  
Usage: `!project_set_owner <project> <user>`  

The project's owner and the moderators of the room (power level 50) can change it.

### project_pull
Pull the open issues of a project's repository into its ideas  
Usage: `!project_pull <project> [<label>]`  

The project's owner and the moderators of the room (power level 50) can pull. New issues become ideas, the texts and
repository votes of known ideas are updated from their issues. The label overrides the project's own filter for this
pull. The reply only counts the new and updated ideas; the ideas themselves are listed with `idea_list`. Pulls also
happen automatically every `check_interval` minutes, silently.

## Configuration
See [projects.sample.yaml](projects.sample.yaml): `check_interval` (minutes between automatic pulls), `power_level`
(the power level of moderators, who have the same rights as the project's owner), `github_token` and `forgejo_token`
(optional, public repositories need none) and `allow_private_addresses`.
