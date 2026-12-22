Plugin: manage_bot
===
Various commands to manage the bot interactively.

## Commands

### bot_rooms_list
Usage: `!bot_rooms_list`  
Display tables of all rooms the bot is in, with their name, room_id, room version and member count, sorted by member
count, the largest rooms first. Direct chats are posted as a separate table after the group rooms. Unnamed rooms
without an alias with the bot and at most one other member are considered direct chats. For rooms with up to two
members, the members other than the bot are listed by display name and user id. Tables of more than 100 rooms are
posted in parts of 100 rooms each, titled e.g. **Group rooms** (230, part 2/3), as homeservers don't accept larger
messages.

Example: `!bot_rooms_list`
> **Group rooms** (3)
>
> | Name       | Room ID                                     | Version | Members | Other members              |
> |------------|---------------------------------------------|---------|---------|----------------------------|
> | Bag End    | !ST8F91p_kD_RGs5jHVLCYgx6CyHFUP7kCVRjYQZT2S0 | 12      | 14      |                            |
> | Nostromo   | !kocLTZPHogTKLsLryb:example.org             | 11      | 3       |                            |
> | Black Mesa | !Xq3mT0bHk2ZtE9vLpR7aYcJ1sWnD4fGuB6iO8eK5hM | 12      | 2       | marty (@marty:example.org) |

> **Direct chats** (1)
>
> | Name | Room ID                                     | Version | Members | Other members          |
> |------|---------------------------------------------|---------|---------|------------------------|
> | doc  | !Pz7uY2cV9bN4mQ1wE8rT6yU3iO0pA5sD2fG9hJ4kL7 | 12      | 2       | doc (@doc:example.org) |

Invited members are marked `(invited)`.

### bot_rooms_cleanup
Usage: `!bot_rooms_cleanup`  
Make the bot leave all rooms in which it is the only member, and display a table of the rooms and whether they could be
left.  
**Warning**: This might permanently render invite-only rooms inaccessible, as nobody is left within the room to invite 
anyone.

Example: `!bot_rooms_cleanup`
> | Name             | Room ID                         | Result                       |
> |------------------|---------------------------------|------------------------------|
> | Aperture Science | !aBcDeFgHiJkLmNoPqR:example.org | left                         |
> | Hill Valley      | !sTuVwXyZaBcDeFgHiJ:example.org | could not leave, see the log |

If the bot isn't alone in any room, it answers `No rooms to leave.`

### bot_leave_room
Usage: `!bot_leave_room <room>`  
Make the bot leave a specific room, given by its id, address (`#name:server`) or a link to it

Example: `!bot_leave_room !aBcDeFgHiJkLmNoPqR:example.org`
> Left room Aperture Science (!aBcDeFgHiJkLmNoPqR:example.org)

If the bot isn't in the room, it answers `Error: I'm not in room !aBcDeFgHiJkLmNoPqR:example.org`, if leaving fails
`Error: could not leave Aperture Science (!aBcDeFgHiJkLmNoPqR:example.org), see the log`.

### room_migrate
Usage: `!room_migrate <old_room> <new_room>`, the rooms by their id, address or a link to them  
Move the bot's settings (room restrictions, enabled features and plugin data) from one room to another, e.g. if a room has
been replaced without an upgrade or an upgrade has been refused. The bot joins the new room if necessary. It is **not**
verified that the rooms belong together. The result is posted to the new room.

Example: `!room_migrate !aBcDeFgHiJkLmNoPqR:example.org !Xq3mT0bHk2ZtE9vLpR7aYcJ1sWnD4fGuB6iO8eK5hM`
> Moving settings from !aBcDeFgHiJkLmNoPqR:example.org to !Xq3mT0bHk2ZtE9vLpR7aYcJ1sWnD4fGuB6iO8eK5hM, the result will be posted there.

In the new room:
> This room replaces `!aBcDeFgHiJkLmNoPqR:example.org`. I've moved my settings for it here.
>
> No configuration files need to be changed.
>
> I'm leaving the old room.

If room ids in configuration files need to be replaced, they're listed under **Manual changes needed:** instead, and
differences between the rooms, e.g. a missing encryption, under **Please check:**.

## Configuration
This plugin requires configuration in `manage_bot.yaml`:  
- `manage_bot_rooms`: Mandatory list of room-ids the plugin will accept commands on (Default: none)
  The plugin isn't loaded without at least one room: its commands would be offered in direct chats, where everyone is an
  admin.
- `manage_bot_power_level`: Optional minimum power level required to issue commands (Default: 100)

## External Requirements
- none