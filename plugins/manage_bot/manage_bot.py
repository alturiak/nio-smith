from dataclasses import dataclass, field
from html import escape

from smith_api import CommandContext, ConfigError, Context, MatrixRequestError, Plugin, Room, UserError
from smith_api import escape as escape_text


@dataclass
class Config:
    """manage_bot.yaml"""

    # the rooms the commands are offered in
    manage_bot_rooms: list[str]
    # the power level needed in them
    manage_bot_power_level: int = 100


# rows per message of bot_rooms_list: a homeserver accepts events of up to 64 KiB, including the encryption's overhead and
# the plain text version, which a table of about 300 rooms exceeds
ROWS_PER_MESSAGE = 100

plugin = Plugin("manage_bot", category="General", description="Provide functions to manage the bot from an admin-room", config=Config, privileged=True)


@plugin.on_start
async def check_rooms(ctx: Context):
    """Commands without rooms are offered everywhere, also in direct chats, where everyone is an admin"""

    if not ctx.config.manage_bot_rooms:
        raise ConfigError("manage_bot_rooms is empty: list the rooms the bot is managed from")


def rooms(config: Config) -> list[str]:
    return config.manage_bot_rooms


def power_level(config: Config) -> int:
    return config.manage_bot_power_level


def html_table(header: list[str], rows: list[list[str]]) -> str:
    """
    Build an HTML table. Cells are separated by tabs and rows by newlines, which is all that remains of the table in the
    plain text version of the message
    :param header: the column headings
    :param rows: the rows' cells, as plain text
    :return: the table
    """

    def row(cells: list[str], tag: str) -> str:
        return "<tr>" + "\t".join(f"<{tag}>{escape(cell)}</{tag}>" for cell in cells) + "</tr>\n"

    return "<table>\n" + row(header, "th") + "".join(row(cells, "td") for cells in rows) + "</table>"


def is_direct_chat(room: Room) -> bool:
    """
    Tell whether a room is a direct chat: an unnamed room without alias, with the bot and at most one other member
    :param room: the room
    :return: True, if the room is a direct chat
    """

    return not room.has_name and room.member_count <= 2


async def other_members(ctx: CommandContext, room: Room) -> list[str]:
    """
    Describe the members of a room besides the bot by display name and user id
    :return: e.g. "Marty (@marty:example.org)", or just the user id if there's no display name, followed by "(invited)"
             for invited members
    """

    def description(user_id: str, name: str) -> str:
        return f"{name} ({user_id})" if name and name != user_id else user_id

    try:
        joined: list[str] = [description(member.id, member.display_name) for member in await room.members() if member.id != ctx.bot.user_id]
    except MatrixRequestError as err:
        ctx.log.warning(f"Could not get the members of {room.id}: {err}")
        joined = []
    return joined + [f"{description(member.id, member.display_name)} (invited)" for member in room.invited if member.id != ctx.bot.user_id]


@plugin.command(rooms=rooms, power_level=power_level)
async def bot_rooms_list(ctx: CommandContext):
    """
    Displays a list of rooms the bot is in

    Name, room id, version and member count of all rooms, sorted by member count, the largest rooms first. Group rooms and
    direct chats are posted as separate tables, the other members of rooms with up to two members are listed. Tables of
    more than ROWS_PER_MESSAGE rooms are posted in parts, as the homeserver doesn't accept larger messages.
    """

    groups: list[list[str]] = []
    direct_chats: list[list[str]] = []
    for room in sorted(ctx.bot.rooms(), key=lambda r: (-r.member_count, r.name.lower())):
        others: list[str] = await other_members(ctx, room) if room.member_count <= 2 else []
        row: list[str] = [room.name, room.id, room.version or "", str(room.member_count), ", ".join(others)]
        (direct_chats if is_direct_chat(room) else groups).append(row)

    if not groups and not direct_chats:
        raise UserError("I'm not in any room.")

    header: list[str] = ["Name", "Room ID", "Version", "Members", "Other members"]
    for title, rows in (("Group rooms", groups), ("Direct chats", direct_chats)):
        parts: list[list[list[str]]] = [rows[start : start + ROWS_PER_MESSAGE] for start in range(0, len(rows), ROWS_PER_MESSAGE)]
        for number, part in enumerate(parts, 1):
            count: str = f"{len(rows)}, part {number}/{len(parts)}" if len(parts) > 1 else str(len(rows))
            await ctx.reply(f"<p><b>{title}</b> ({count})</p>\n" + html_table(header, part), markdown=False)


@plugin.command(rooms=rooms, power_level=power_level)
async def bot_rooms_cleanup(ctx: CommandContext):
    """Leave rooms the bot is alone in"""

    rows: list[list[str]] = []
    for room in ctx.bot.rooms():
        if room.member_count < 2:
            # the name isn't known anymore once the room has been left
            name: str = room.name
            try:
                await ctx.leave_room(room.id)
                result: str = "left"
            except MatrixRequestError as err:
                ctx.log.warning(f"Could not leave {room.id}: {err}")
                result = "could not leave, see the log"
            rows.append([name, room.id, result])

    if not rows:
        raise UserError("No rooms to leave.")
    await ctx.reply(html_table(["Name", "Room ID", "Result"], rows), markdown=False)


@plugin.command(rooms=rooms, power_level=power_level)
async def bot_leave_room(ctx: CommandContext, room: Room):
    """Make the bot leave a specific room"""

    if not ctx.bot.is_in_room(room.id):
        raise UserError(f"Error: I'm not in room {room.id}")
    # the name isn't known anymore once the room has been left
    name: str = room.name
    try:
        await ctx.leave_room(room.id, forget=True)
    except MatrixRequestError as err:
        ctx.log.warning(f"Could not leave {room.id}: {err}")
        raise UserError(f"Error: could not leave {escape_text(name)} ({room.id}), see the log") from err
    await ctx.reply(f"Left room {escape_text(name)} ({room.id})")


@plugin.command(rooms=rooms, power_level=power_level)
async def room_migrate(ctx: CommandContext, old_room: Room, new_room: Room):
    """Move the bot's settings from a room to its replacement"""

    if old_room.id == new_room.id:
        raise UserError(f"Usage: `{ctx.bot.command_prefix}room_migrate <old_room> <new_room>`, two different rooms")
    await ctx.reply(f"Moving settings from {old_room.id} to {new_room.id}, the result will be posted there.")
    await ctx.request_room_upgrade(old_room.id, new_room.id)
