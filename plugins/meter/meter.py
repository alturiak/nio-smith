from nio import RoomMember

from core.plugin import Plugin
import random

plugin = Plugin("meter", "General", "Plugin to provide a simple, randomized !meter")
special_items: list[tuple[str, ...]] = []


def setup():
    plugin.add_command("meter", meter, "accurately measure someones somethingness")
    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("special_items", default_value=[], is_required=False)
    special_items_temp: list[list[str]] = plugin.read_config("special_items")
    for items in special_items_temp:
        special_items.append(tuple(items))


def get_level_color(level: int, inactive: bool = False) -> str:

    # active and inactive color values for each value
    colors: dict[int, list[str]] = {
        0: ["", ""],
        1: ["#7FFF00", "#006400"],
        2: ["#7FFF00", "#006400"],
        3: ["#7FFF00", "#006400"],
        4: ["#7FFF00", "#006400"],
        5: ["#FFFF00", "#604000"],
        6: ["#FFFF00", "#604000"],
        7: ["#FFFF00", "#604000"],
        8: ["#FF0000", "#8B0000"],
        9: ["#FF0000", "#8B0000"],
        10: ["#FF0000", "#8B0000"],
        11: ["#FF0000", "#8B0000"],
    }

    # return first value if inactive == false, second value if inactive == true
    return colors[level][inactive]


def build_block(color: str, inactive: bool = False) -> str:

    block: str = ""

    if not inactive:
        block = "&#x2593;"
    else:
        block = "&#x2592;"

    return f'<font color="{color}">{block}</font>'


def build_gauge(level: int) -> str:

    left_frame: str = f'<font color="#A9A9A9">&#x2590;</font>'
    right_frame: str = f'<font color="#A9A9A9">&#x258C;</font>'

    gauge: str = left_frame
    for i in range(1, 11):
        if i <= level:
            # add active block
            gauge = gauge + build_block(get_level_color(i))
        else:
            # add inactive block
            gauge = gauge + build_block(get_level_color(i, True), True)
    gauge += right_frame
    if level == 11:
        gauge += build_block(get_level_color(level))

    return gauge


def get_comment(level: int, nick: str, condition: str) -> str:

    comments: dict[int, str] = {
        0: f'is <font color="red">never</font> {condition}',
        1: f'is just <font color ="red">barely</font> {condition}',
        2: f'is <font color ="red">kinda</font> {condition}',
        3: f'is a <font color="red">bit</font> {condition}',
        4: f'is <font color="red">sorta</font> {condition}',
        5: f'is <font color="red">basic average</font> {condition}',
        6: f"is {condition}",
        7: f'is <font color="red">fairly</font> {condition}',
        8: f'is <font color="red">pretty darn</font> {condition}',
        9: f'is <font color="red">extremely</font> {condition}',
        10: f"is the {condition}est of all! {nick} scores a <font color=\"red\">perfect</font> 10 on the {condition.replace(' ', '-')}-o-meter!! I bow to {nick}'s"
        f" {condition}ness...",
        11: f"FUCKEN {condition}",
    }

    return comments[level]


def display_level(level: int) -> str:

    if level > 0:
        return f'<font color ="{get_level_color(level)}">{str(level)}</font>/10'
    else:
        return f"{str(level)}/10"


async def meter(command):

    try:
        target: str = command.args[0]
        condition: str = " ".join(command.args[1:])

        if not condition:
            raise IndexError
        else:
            # special items are compared with the target as given, before it's replaced by a link to the matching user
            if (target, condition) in special_items or random.randint(1, 1000) == 1000:
                level: int = 11
            else:
                level: int = random.randint(0, 10)

            # link the matching user of the room, if there is one. Level 11 shouts the name, not the link's user id
            user: RoomMember | None = await plugin.is_user_in_room(command.client, command.room.room_id, target)
            name: str = user.display_name if user else target
            if level == 11:
                name = name.upper()
                condition = condition.upper()
            nick: str = f'<a href="https://matrix.to/#/{user.user_id}">{name}</a>' if user else name
            text: str = f"{condition.replace(' ', '-')}-o-Meter {build_gauge(level)} {display_level(level)} {nick} " f"{get_comment(level, nick, condition)}"
            await plugin.respond_message(command, text, delay=200)

    except (ValueError, IndexError):

        await plugin.respond_notice(command, "Usage: `meter <target> <condition>`")


setup()
