__description__ = "Pick a random item from a given list of items. The trigger is 'pick'."
__version__ = "1.0"
__author__ = "Dingo"

import random
import re

from smith_api import CommandContext, Plugin, UserError, escape

plugin = Plugin("pick", category="General", description="Plugin to provide a simple, randomized !pick")


# longest answer, below the length the core converts from Markdown
MAX_LENGTH: int = 9000
PLACEHOLDER: re.Pattern = re.compile(r"%[sSnNuc]")
# those the picked item is inserted at
ITEM_PLACEHOLDER: re.Pattern = re.compile(r"%[sSnN]")
# numbers of up to 18 digits
RANGE: re.Pattern = re.compile(r"(-?\d{1,18})\.\.(-?\d{1,18})(?:;(\d{1,18}))?")


def numbers(item: str) -> str | tuple[range, int]:
    """:return: the numbers of a range and how many digits they have at least, the item itself if it isn't a range"""

    if not (match := RANGE.fullmatch(item)):
        return item
    start, stop, step = int(match[1]), int(match[2]), int(match[3] or 1)
    first: str = match[1].lstrip("-")
    return (range(start, stop + 1, step), len(first) if first.startswith("0") else 1) if step and start <= stop else item


@plugin.command()
async def pick(ctx: CommandContext, *items: str):
    """aids you in those really important life decisions"""

    message = " ".join(items).replace(" and say:", ":")
    pickstring, _, saystring = message.partition(": ")
    # an empty item is only wanted where a message has a place for it, as in `, not: the cake is %s a lie`
    keep_empty: bool = bool(ITEM_PLACEHOLDER.search(saystring))
    # ranges stay ranges, so that they take no memory, however long they are
    picks: list[str | tuple[range, int]] = [numbers(x.strip()) for x in pickstring.split(",") if x.strip() or keep_empty]
    if not any(picks):
        raise UserError(f"Usage: `{ctx.bot.command_prefix}pick <item>, <item>, ... [: <message>]`")
    # each number of a range is as likely as an item
    chosen = random.choices(picks, weights=[len(x[0]) if isinstance(x, tuple) else 1 for x in picks])[0]
    if isinstance(chosen, tuple):
        number = random.choice(chosen[0])
        chosen = ("-" if number < 0 else "") + str(abs(number)).zfill(chosen[1])

    absurdity = random.randint(1, 100)
    if absurdity > 80:
        texts = (
            "The sources from beyond the grave say: %s",
            "Our computer simulation predicts %s! No warranty expressed or implied.",
            "Don't you worry about %s, let me worry about blank.",
            "%s? %S?? You're not looking at the big picture!",
            "Give me %s or give me death!",
            "Amy! I mean: %s!",
            "Once again, the conservative, sandwich-heavy %s pays off for the hungry investor.",
            "%s: style and comfort for the discriminating crotch.",
            "%s sounds interesting! No, that other word. Tedious!",
            "Good man. Nixon's pro-war and pro-%s.",
            "Doug & Carrie, Doug & Carrie, Doug & Carrie, Doug & Carrie! %s! %s! %s! %s!",
            #        "%u, %s is make-believe, like elves, gremlins, and eskimos.",
            "Weaseling out of %s is important to learn. It's what separates us from the animals ... except the weasel.",
            "Is %s too violent for children? Most people would say, 'No, of course not. Don't be ridiculous.' But one woman says, 'Yes.' %u.",
            "The dark side clouds everything. Impossible to see the future is... But I'm sure %s is in it!",
            "I spent 90% of my money on women and %s. The rest I wasted.",
            "As God once put it: let there be %s!",
            "Deep Thought has computed the answer, after seven and a half million years: %s.",
            #        "%u, today is your day, %s is waiting, so get on your way.",
            "I've got four words for you: I! LOVE! THIS! %S! YEEEEEEEEEEEAAAS!!!",
            "Remember, a Jedi's strength flows from the Force. But beware. Anger, fear, %s. The dark side they are.",
            "Choose %s! Respect my authoritah!!",
            "%s: it's a privilege, not a right.",
            "Fear leads to Anger. Anger leads to Hate. Hate leads to %s.",
            "Drugs are for losers, and %s is for losers with big weird eyebrows.",
            #        "I heard %s makes you stupid. | <%u> No, I'm... doesn't!",
            "%s. Hell, it's about time!",
        )
    else:
        texts = (
            "The computer simulation recommends %s.",
            "Result: %s",
            "The answer is %s.",
            "Optimal choice: %s",
        )
    if saystring:
        if keep_empty:
            text = escape(saystring)
        else:
            text = "%s " + escape(saystring)
    else:
        if len(picks) == 1 and str(picks[0]).lower() in (
            "flower",
            "nose",
            "fight",
            "a fight",
            "pocket",
            "lock",
        ):
            onlypick = picks[0].lower()
            if onlypick == "flower":
                text = "%u picks a flower. As its sweet smell fills the channel, all chatter get +3 for saving throws on net splits."
            elif onlypick == "nose":
                text = "Eeeew! %u, do that somewhere private!"
            elif onlypick in ("fight", "a fight"):
                text = "%u starts a brawl in another channel. Only the quick reaction of fellow %c chatters saves the weakling from a gruesome fate."
            elif onlypick == "pocket":
                text = "Despite being amazingly clumsy, %u manages to pick the pocket of an innocent bystander. A used handkerchief is the reward."
            elif onlypick == "lock":
                text = "Lockpick required."
        else:
            text = random.choice(texts)
    # all at once, so that nothing in an item, name or message is taken for another placeholder
    values: dict[str, str] = {
        "%u": escape(await ctx.sender.display_name()),
        "%c": escape(ctx.room.name),
        # an empty item (e.g. in `, not: the cake is %s a lie`) inserts nothing, markdown would show "****" otherwise
        "%S": f"**{escape(chosen.upper())}**" if chosen else "",
        "%s": f"**{escape(chosen)}**" if chosen else "",
        "%N": escape(chosen.upper()),
        "%n": escape(chosen),
    }
    if len(text) + sum(text.count(mark) * len(value) for mark, value in values.items()) > MAX_LENGTH:
        raise UserError("That's too long, try fewer or shorter words.")
    msg = PLACEHOLDER.sub(lambda match: values[match.group()], text)
    if not chosen:
        msg = re.sub(r" {2,}", " ", msg).strip()
    await ctx.reply(msg)
