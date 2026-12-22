__description__ = "Pick a random item from a given list of items. The trigger is 'pick'."
__version__ = "1.0"
__author__ = "Dingo"

import random
import re

from smith_api import CommandContext, Plugin, escape

plugin = Plugin("pick", category="General", description="Plugin to provide a simple, randomized !pick")


@plugin.command()
async def pick(ctx: CommandContext, *items: str):
    """aids you in those really important life decisions"""

    message = " ".join(items)
    message = message.replace(" and say:", ":")
    try:
        pickstring, saystring = re.split(r": ", message, maxsplit=1)
    except ValueError:
        pickstring = message
        saystring = None

    prepicks = [x.strip() for x in pickstring.split(",")]
    picks = []
    re_range = re.compile(r"^(-?\d+)\.\.(-?\d+)(;\d+)?$")
    for pick in prepicks:
        rangecheck = re_range.search(pick)
        if rangecheck:
            try:
                if rangecheck.group(1).startswith("0") or rangecheck.group(1).startswith("-0"):
                    fill_string = "%%0%ii" % len(rangecheck.group(1))
                else:
                    fill_string = "%i"
                start = int(rangecheck.group(1))
                stop = int(rangecheck.group(2))
                if rangecheck.group(3):
                    step = int(rangecheck.group(3)[1:])
                else:
                    step = 1
            except ValueError:
                picks.append(pick)
                continue
            if step == 0 or start > stop or stop - start > 1024 * step:
                picks.append(pick)
            else:
                picks.extend(fill_string % i for i in range(start, stop + 1, step))
        else:
            picks.append(pick)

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
        if any(mark in saystring for mark in ("%s", "%S", "%n", "%N")):
            text = escape(saystring)
        else:
            text = "%s " + escape(saystring)
    else:
        if len(picks) == 1 and picks[0].lower() in (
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
    chosen = random.choice(picks)
    if picks != [""]:
        msg = text
        msg = msg.replace("%u", escape(await ctx.sender.display_name()))
        msg = msg.replace("%c", escape(ctx.room.name))
        # an empty item (e.g. in `, not: the cake is %s a lie`) inserts nothing, markdown would show "****" otherwise
        msg = msg.replace("%S", f"**{escape(chosen.upper())}**" if chosen else "")
        msg = msg.replace("%s", f"**{escape(chosen)}**" if chosen else "")
        msg = msg.replace("%N", escape(chosen.upper()))
        msg = msg.replace("%n", escape(chosen))
        if not chosen:
            msg = re.sub(r" {2,}", " ", msg).strip()
    else:
        return None

    await ctx.reply(msg, delay=200)
