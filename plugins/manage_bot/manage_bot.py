from html import escape

from nio import AsyncClient, MatrixRoom
from core.membership import leave
from core.plugin import Plugin

plugin = Plugin("manage_bot", "General", "Provide functions to manage the bot from an admin-room")


def setup():
    plugin.add_config("manage_bot_rooms", is_required=True)
    plugin.add_config("manage_bot_power_level", is_required=False, default_value=100)
    plugin.add_command(
        "bot_rooms_list",
        bot_rooms_list,
        "Displays a list of rooms the bot is in",
        plugin.read_config("manage_bot_rooms"),
        plugin.read_config("manage_bot_power_level"),
    )
    plugin.add_command(
        "bot_rooms_cleanup",
        bot_rooms_cleanup,
        "Leave rooms the bot is alone in",
        plugin.read_config("manage_bot_rooms"),
        plugin.read_config("manage_bot_power_level"),
    )
    plugin.add_command(
        "bot_leave_room",
        bot_leave_room,
        "Make the bot leave a specific room",
        plugin.read_config("manage_bot_rooms"),
        plugin.read_config("manage_bot_power_level"),
    )
    plugin.add_command(
        "room_migrate",
        room_migrate,
        "Move the bot's settings from a room to its replacement",
        plugin.read_config("manage_bot_rooms"),
        plugin.read_config("manage_bot_power_level"),
    )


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


def is_direct_chat(room: MatrixRoom) -> bool:
    """
    Tell whether a room is a direct chat: an unnamed room without alias, with the bot and at most one other member
    :param room: the room
    :return: True, if the room is a direct chat
    """

    return room.is_group and room.member_count <= 2


def member_name(room: MatrixRoom, user_id: str) -> str:
    """
    Describe a member by display name and user id
    :param room: the member's room
    :param user_id: the member's user id
    :return: e.g. "Marty (@marty:example.org)", or just the user id if there's no display name, followed by "(invited)"
    for invited members
    """

    name: str | None = room.user_name(user_id)
    description: str = f"{name} ({user_id})" if name and name != user_id else user_id
    return f"{description} (invited)" if user_id in room.invited_users else description


async def bot_rooms_list(command):
    """
    Display name, room_id, version and member count of all rooms the bot is in, sorted by member count, the largest
    rooms first. Group rooms and direct chats are posted as separate tables.
    Display the other members of rooms with up to two members (e.g. DMs with the bot)
    :param command:
    :return:
    """

    client: AsyncClient = command.client
    groups: list[list[str]] = []
    direct_chats: list[list[str]] = []
    room: MatrixRoom
    for room in sorted(client.rooms.values(), key=lambda r: (-r.member_count, r.display_name.lower())):
        others: list[str] = []
        if room.member_count <= 2:
            others = [member_name(room, user_id) for user_id in room.users if user_id != client.user_id]
        row: list[str] = [room.display_name, room.room_id, room.room_version, str(room.member_count), ", ".join(others)]
        (direct_chats if is_direct_chat(room) else groups).append(row)

    if not groups and not direct_chats:
        await plugin.respond_notice(command, "I'm not in any room.")
        return

    header: list[str] = ["Name", "Room ID", "Version", "Members", "Other members"]
    for title, rows in (("Group rooms", groups), ("Direct chats", direct_chats)):
        if rows:
            message: str = f"<p><b>{title}</b> ({len(rows)})</p>\n" + html_table(header, rows)
            await plugin.respond_notice(command, message, markdown_convert=False)


async def bot_rooms_cleanup(command):
    """
    Make the bot leave all rooms that the bot is the only user in
    :param command:
    :return:
    """

    client: AsyncClient = command.client
    rows: list[list[str]] = []
    room: MatrixRoom
    # iterate over a copy, as rooms are removed from client.rooms while we're leaving them
    for room in list(client.rooms.values()):
        if room.member_count < 2:
            # the name isn't known anymore once the room has been left
            name: str = room.display_name
            result: str = "left" if await leave(client, room.room_id) else "could not leave, see the log"
            rows.append([name, room.room_id, result])

    if rows:
        await plugin.respond_notice(command, html_table(["Name", "Room ID", "Result"], rows), markdown_convert=False)
    else:
        await plugin.respond_notice(command, "No rooms to leave.")


async def bot_leave_room(command):
    """
    Make the bot leave a specific room
    :param command:
    :return:
    """

    client: AsyncClient = command.client
    if len(command.args) == 1:
        leave_room: MatrixRoom = command.args[0]
        room: MatrixRoom
        for room in client.rooms.values():
            if room.room_id == leave_room:
                # the name isn't known anymore once the room has been left
                name: str = room.display_name
                if await leave(client, room.room_id):
                    await client.room_forget(room.room_id)
                    await plugin.respond_notice(command, f"Left room {name} ({leave_room})")
                else:
                    await plugin.respond_notice(command, f"Error: could not leave {name} ({leave_room}), see the log")
                break
        else:
            await plugin.respond_notice(command, f"Error: I'm not in room {leave_room}")

    else:
        await plugin.respond_notice(command, f"Usage: `bot_leave_room <room_id>`")


async def room_migrate(command):
    """
    Manually move everything tied to a room to another one, e.g. if a room has been replaced without an upgrade
    :param command:
    :return:
    """

    if len(command.args) != 2 or not all(room_id.startswith("!") for room_id in command.args) or command.args[0] == command.args[1]:
        await plugin.respond_notice(command, "Usage: `room_migrate <old_room_id> <new_room_id>`")
        return

    old_room_id, new_room_id = command.args
    await plugin.respond_notice(command, f"Moving settings from {old_room_id} to {new_room_id}, the result will be posted there.")
    await command.plugin_loader.room_upgrader.request(old_room_id, new_room_id)


setup()
