__description__ = "Roll one or more dice. The trigger is 'roll'."
__version__ = "1.1"
__author__ = "Dingo"

import random

from smith_api import CommandContext, Plugin, UserError

plugin = Plugin("roll", category="General", description="Plugin to provide a simple, randomized !roll of dice")


def shown(number: int) -> str:
    """:raises UserError: if it has more digits than Python converts to text"""

    try:
        return str(number)
    except ValueError as err:
        raise UserError("Number of sides or modifier too large! Try a more reasonable number.") from err


@plugin.command()
async def roll(ctx: CommandContext, dice: str, *comment: str):
    """the dice giveth and the dice taketh away"""

    try:
        number, rest = dice.lower().split("d", 1)
        if number.strip() == "":
            number = 1
        else:
            number = abs(int(number.strip()))

        if rest.strip().startswith("0"):
            lowest_value = 0
        else:
            lowest_value = 1

        if "+" in rest:
            sides, modifier = rest.split("+", 1)
            if sides.strip() == "":
                sides = 6
            else:
                sides = abs(int(sides.strip()))
            modifier = int(modifier.strip())
        elif "-" in rest:
            sides, modifier = rest.split("-", 1)
            if sides.strip() == "":
                sides = 6
            else:
                sides = abs(int(sides.strip()))
            modifier = -int(modifier.strip())
        else:
            if rest.strip() == "":
                sides = 6
            else:
                sides = abs(int(rest.strip()))
            modifier = 0

    except ValueError:
        raise UserError("Malformed argument! Use 1d6, 3d10 etc.")
    if number == 0 or sides == 0:
        raise UserError("Number of dice or sides per die are zero! Please use only nonzero numbers.")
    random.seed()
    roll_list = []
    if number > 100000:
        raise UserError("Number of dice too large! Try a more reasonable number. (5 digits are fine)")
    for _ in range(number):
        roll_list.append(random.randint(lowest_value, sides))
    if len(roll_list) > 50:
        result_list = "  <detailed list too large>"
    else:
        result_list = "  (" + " + ".join(shown(x) for x in roll_list) + ")"
    if len(result_list) > 200:
        result_list = "  <detailed list too large>"
    if len(roll_list) == 1:
        result_list = ""

    await ctx.reply("**Result:** " + shown(sum(roll_list) + modifier) + result_list, notice=False, delay=200)
