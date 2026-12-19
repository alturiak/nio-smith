Plugin: sample
===
Collection of several sample commands showing the plugin interface `smith_api` (see
[docs/PLUGINS.md](../../docs/PLUGINS.md)), also a template for plugins. The commands enabled by this plugin don't serve
any actual purpose. The release tests use it to check the parts of the interface other plugins don't use yet.

Besides its commands, it shows a timer (every day at 04:00, only logging a line), a handler run when the bot starts, one
for room upgrades, and a migration of its data: the old version of the plugin stored the message of `sample_store` as an
object, which is converted to text when the plugin's data is first loaded.

## Commands

### sample
Usage: `!sample`  
A simple sample command, producing a simple sample output
> This is a sample output

### sample_store (Power Level: 50)
Usage: `!sample_store <message to store>`  
Store a message persistently

Example: `!sample_store So long, and thanks for all the fish`
> Message "So long, and thanks for all the fish" stored successfully

Without a message, the bot answers `No message supplied`.

### sample_read
Usage: `!sample_read`  
Read the stored message
> Message: So long, and thanks for all the fish

### sample_clear
Usage: `!sample_clear`  
Clear the stored message
> Message cleared

If no message was stored: `Could not clear message as no message was stored`

### sample_link_user
Usage: `!sample_link_user <user>`  
Given a user id or the display name of a member of the room, produce a link to the user

Example: `!sample_link_user marty`
> Requested user: @marty:example.org, User Link: [marty](https://matrix.to/#/@marty:example.org)

An unknown name is answered with ``There's no `biff` in this room (`<user>`), try their user id.`` and the usage line.

### sample_profile
Usage: `!sample_profile <user>`  
Show a user's global display name

Example: `!sample_profile @doc:example.org`
> Profile of @doc:example.org: Doc Brown

A user without a profile is answered with `@biff:example.org has no profile`.

### sample_room
Usage: `!sample_room [<room>]`  
Describe a room the bot is in, given by its id or address, this one if none is given
> Room Hill Valley: version 12, encrypted, 4 members, direct chat: no

### sample_bot
Usage: `!sample_bot`  
Show what the bot tells plugins about itself
> I'm @bot:example.org on example.org, version 1.6.0, in 7 rooms, with 27 plugins

### sample_reaction_test
Usage: `!sample_reaction_test`  
Post a message and record reactions to this message
> A reaction to this message will be tracked and posted back to the room.

> Tracking Event ID $Hn2bM4xY7tQ9rL1kP6wZ3cV8sJ5fD0gA

The first reaction to the message, e.g. 👍, is answered with:
> Reaction received to event $Hn2bM4xY7tQ9rL1kP6wZ3cV8sJ5fD0gA received: 👍. Disabling reaction tracking.

### sample_react
Usage: `!sample_react`  
Post reactions to a command
The bot reacts to the command with `Hello` and 👋.

### sample_buttons
Usage: `!sample_buttons`  
Post a message offering two buttons: clicking 🅰️ posts who clicked it, 🅱️ removes both buttons
> Click 🅰️ to say hello, 🅱️ to remove the buttons

The bot reacts to its message with 🅰️ and 🅱️. Reacting with 🅰️ posts
> Button 🅰️ clicked by @marty:example.org

and the bot removes the reaction, if its power level allows, so the button can be clicked again. Reacting with 🅱️
removes the bot's reactions and posts
> Buttons removed

### sample_watch_edits
Usage: `!sample_watch_edits [seconds]`  
Watch edits of the command for the given number of seconds, 60 by default, showing each in the answer

Example: `!sample_watch_edits 30`
> Watching edits of your message for 30 seconds

Editing the command to `!sample_watch_edits 30 Who you gonna call?` edits the answer to
> Edit 1: !sample_watch_edits 30 Who you gonna call?

Edits by others than the sender of the command, and edits after the time is up, are ignored.

### sample_notices
Usage: `!sample_notices [<words> ...]`  
Post a notice per word, except words starting with `_`, and keep them in step with edits of the command for ten minutes

Example: `!sample_notices Marty _Biff Doc`
> Notice for Marty

> Notice for Doc

Editing the command to `!sample_notices Doc Jennifer` edits the notice for Marty to `Notice for Jennifer`, editing it
to `!sample_notices Jennifer` then removes the notice for Doc.

### sample_schedule
Usage: `!sample_schedule <seconds>`  
Post a message after the given number of seconds (at most an hour), also if the bot is restarted meanwhile

Example: `!sample_schedule 88`
> I'll be back in 88 seconds

88 seconds later:
> I'm back, @marty:example.org, after 88 seconds

### sample_replace
Usage: `!sample_replace`  
Post a message and edit it afterwards
> This was a triumph. *(red)*

Three seconds later, the message is edited to
> This was a triumph. I'm making a note here: huge success. *(green)*

### sample_add_command
Usage: `!sample_add_command`  
Add a command `sample_remove_command` and a watch of reactions in the room, which remove both again
> Dynamic command `sample_remove_command` and dynamic hook for reactions activated.  
> Use `sample_remove_command` or a reaction to disable again

### sample_remove_command
Usage: `!sample_remove_command`  
Remove the command added by `sample_add_command`
> Dynamic command `sample_remove_command` and hook for reactions deactivated.

Any reaction in the room does the same while the command is active.

### sample_sleep
Usage: `!sample_sleep`  
Post a message, sleep for five seconds, then post another message. Commands of other plugins are executed meanwhile,
commands of this plugin (including another `sample_sleep`) wait until it's done.

Example: `!sample_sleep`
> ID: 417 - before timer

and five seconds later:
> ID: 417 - after timer

### sample_send_image
Usage: `!sample_send_image`  
Generate a small image and post it
The bot posts a red square of 40×40 pixels, with the caption `A red square`.

### sample_fetch_image
Usage: `!sample_fetch_image [<url>]`  
Fetch an image and post it
The bot posts the image, by default the avatar of a GitHub user, or `Error fetching image` if it can't be fetched.

### sample_list_servers_on_room
Usage: `!sample_list_servers_on_room`  
List servers on current room
> Homeservers in this room: example.org, matrix.org

### sample_count_rooms_for_server

Usage: `!sample_count_rooms_for_server <server_name>`  
Post a count of rooms shared with users on a given server

Example: `!sample_count_rooms_for_server matrix.org`
> I'm sharing 3 rooms with users on matrix.org

### sample_link_users_per_server

Usage: `!sample_link_users_per_server`  
List all users in the room by their homeserver
> Server: example.org  
> [marty](https://matrix.to/#/@marty:example.org), [bot](https://matrix.to/#/@bot:example.org)  
> Server: matrix.org  
> [bob](https://matrix.to/#/@bob:matrix.org)

### sample_markdown

Usage: `!sample_markdown`  
Post a message containing a markdown code block.
> This is a test message header
>
> ```python
> import markdown
> ```
>
> This is a test message footer

### sample_user
Usage: `!sample_user`  
Respond with the mxid, displayname and power level of the user issuing the command
> Command received from marty (@marty:example.org) with power level 100. Userlink: [marty](https://matrix.to/#/@marty:example.org)

### sample_expandable_message
Usage: `!sample_expandable_message`  
Send a message that can be expanded to view its full content
> This part is always visible

Expanded, it additionally shows `This part is only visible when the message is expanded.`

### sample_expandable_notice
Usage: `!sample_expandable_notice`  
Send a notice that can be expanded to view its full content
> This part is always visible

Expanded, it additionally shows `This part is only visible when the message is expanded.`

### sample_read_config
Usage: `!sample_read_config`  
Read the value `default_message` from the plugin configuration
> Configuration value: this is the default message

### sample_test_message_delay
Usage: `!sample_test_message_delay`  
Send 20 notices in quick succession to test the reaction to being rate-limited, marking those sent while the bot is
rate-limited with `(rate-limited)`
> Message #1: 2026-12-01 14:03:51.402117

> Message #2: 2026-12-01 14:03:51.618330

and so on, up to `Message #20`.

## Configuration

Configuration options in `sample.yaml`

- `default_message`: a string to read from the configuration when the `sample_read_config` command is used (default: "this
  is the default message")

## External Requirements

- none

### sample_read_reply
Usage: `!sample_read_reply`, as a reply to a message  
Quote the message the command replies to, read from the room's history. In an encrypted room this needs the room key of
the message, also after the bot's session has changed (e.g. when moving to the Rust client).

Example: as a reply to `Roads? Where we're going, we don't need roads.`
> Replied to: Roads? Where we're going, we don't need roads.

Replying to a message of `sample_ref`, the answer ends with what the plugin attached to it:
> Replied to: Words attached to this message, edited: 1.21 gigawatts · ref: {"words": ["1.21", "gigawatts"]}

Without a reply: `Reply to a message with this command`. If the message can't be read (e.g. not decrypted, or not a
message): `Could not read the message replied to`

### sample_ref
Usage: `!sample_ref <words>`  
Attach the words to a message (`ref=`), and edit it: replying `!sample_read_reply` to it reads them back, from the
message itself instead of the plugin's data. Edits keep them.

Example: `!sample_ref 1.21 gigawatts`
> Words attached to this message, edited: 1.21 gigawatts
