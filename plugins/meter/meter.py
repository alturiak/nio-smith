import asyncio
import random
import re
from dataclasses import dataclass, field
from urllib.parse import quote

from smith_api import CommandContext, MatrixRequestError, Member, Plugin, UserError, escape


@dataclass
class Config:
    """meter.yaml"""

    # the rooms the command is offered in, all if empty
    room_list: list[str] = field(default_factory=list)
    # the number of edits filling the gauge, 0 posts the result right away
    animation_steps: int = 5
    # targets and conditions that always reach level 11
    special_items: list[list[str]] = field(default_factory=list)


plugin = Plugin("meter", category="General", description="Plugin to provide a simple, randomized !meter", config=Config)

# colours of the gauge's blocks, from green through yellow to red, readable in dark and light themes
LEVEL_COLORS: list[str] = ["#1fbf5a", "#4dbf45", "#7abb30", "#a3b31f", "#c7a612", "#e09600", "#e57f14", "#e86724", "#e64f31", "#e5383b"]
INACTIVE_COLOR: str = "#8a8a8a"
RED: str = LEVEL_COLORS[-1]
# time between the edits of the animation
FRAME_SECONDS: float = 0.5

# comments by level, the text between asterisks is red. Many are quotes of, or references to science fiction, fantasy and
# games, more or less adapted
COMMENTS: dict[int, list[str]] = {
    0: [
        "{nick} is *never* {condition}",
        "{nick} tried to be {condition}. *You shall not pass!*",
        "*Can't let you do that*, {nick}! {condition} is off limits",
        "{nick}'s {condition}ness is bad and {nick} *should feel bad!*",
        "I find {nick}'s *lack* of {condition}ness disturbing",
    ],
    1: [
        "{nick} is just *barely* {condition}",
        "*One does not simply* become {condition}, {nick}",
        "{nick} is barely {condition}. *'Tis but a scratch!*",
        "{nick} calls this {condition}? *I don't want to live on this planet anymore*",
    ],
    2: [
        "{nick} is *kinda* {condition}",
        "Never give up, {nick}. *Trust your instincts*",
        "{nick}, {condition}? *Fool of a Took!*",
        "{nick}'s {condition} gauge is *still charging*",
    ],
    3: [
        "{nick} is a *bit* {condition}",
        "{nick} was about to be {condition}, but *what about second breakfast?*",
        "*It's dangerous to go alone*, {nick}! Take this: a bit of {condition}",
        "{nick}, {condition}? *Why not Zoidberg?*",
    ],
    4: [
        "{nick} is *sorta* {condition}",
        "{nick} is sorta {condition}. *Do a barrel roll!*",
        "{nick} is {condition}, but *mostly harmless*",
        "{nick} is sorta {condition}, but has only found the *Copper Key*",
    ],
    5: [
        "{nick} is *basic average* {condition}",
        "{nick} is half {condition}. *Perfectly balanced*, as all things should be",
        "*Time flows like a river*, and {nick} is still average {condition}",
        "Being {condition}, like going outside, is *highly overrated*. Right, {nick}?",
    ],
    6: [
        "{nick} is {condition}",
        "{nick} is *technically* {condition}. The best kind of {condition}",
        "*Even the smallest person* can be {condition}. Just look at {nick}",
        "{nick} is {condition} enough for *Battle School*",
    ],
    7: [
        "{nick} is *fairly* {condition}",
        "*Good news, everyone!* {nick} is {condition}",
        "*Great Scott!* {nick} is {condition}",
        "{nick} is {condition} enough to fly *Flammie*",
    ],
    8: [
        "{nick} is *pretty darn* {condition}",
        "{nick} is {condition}? *Shut up and take my money!*",
        "People come to {nick} for what they can do, but stay for how *{condition}* they can be",
        "{nick} is {condition} enough to command *Dragon Army*",
    ],
    9: [
        "{nick} is *extremely* {condition}",
        "*The enemy's gate is down*, and {nick} is extremely {condition}",
        "{nick} is {condition}. *Resistance is futile*",
        "{nick} is so {condition} that *Star Wolf* retreated",
    ],
    10: [
        "{nick} is the {condition}est of all! {nick} scores a *perfect* 10 on the {meter}!! I bow to {nick}'s {condition}ness...",
        "{nick}, *you bow to no one*. You are the {condition}est of all",
        "{nick} has drawn the *Mana Sword* of {condition}ness",
        "{nick} has found *Halliday's Easter egg*. It was {condition} all along",
        "{nick} is {condition}. This was a triumph. I'm making a note here: *HUGE SUCCESS*",
    ],
    11: ["{nick} FUCKEN {condition}"],
}


def color(text: str, hex_color: str) -> str:
    return f'<font color="{hex_color}" data-mx-color="{hex_color}">{text}</font>'


def build_gauge(level: int) -> str:
    """
    :param level: 0 to 10, or 11, which exceeds the gauge
    :return: the gauge in monospace, so that it's equally wide at all levels, HTML
    """

    blocks: str = "".join(color("█", LEVEL_COLORS[i]) if i < level else color("░", INACTIVE_COLOR) for i in range(len(LEVEL_COLORS)))
    return f"<code>▕{blocks}▏</code>" + ("💥" if level > len(LEVEL_COLORS) else "")


def red(text: str) -> str:
    return color(text, RED)


def get_comment(level: int, nick: str, condition: str) -> str:
    """
    :param level: the measured level
    :param nick: the target, HTML
    :param condition: the measured condition
    :return: one of the level's comments, picked at random, HTML
    """

    # the colours are added first, so that nothing in the nick or condition is taken for markup or a placeholder
    template: str = re.sub(r"\*(.+?)\*", lambda match: red(match[1]), random.choice(COMMENTS[level]))
    return template.format(nick=nick, condition=condition, meter=f"{condition.replace(' ', '-')}-o-meter")


def display_level(level: int) -> str:

    if level > 0:
        return f"{color(str(level), LEVEL_COLORS[min(level, len(LEVEL_COLORS)) - 1])}/10"
    else:
        return f"{str(level)}/10"


def build_message(condition: str, gauge_level: int, result: str) -> str:
    """
    :param condition: the measured condition
    :param gauge_level: the level shown by the gauge
    :param result: the text following the gauge
    :return: the message, HTML
    """

    return f"{condition.replace(' ', '-')}-o-Meter {build_gauge(gauge_level)} {result}"


def animation_levels(level: int, steps: int) -> list[int]:
    """
    Levels the gauge shows between the empty one and the result, rising evenly
    :param level: the measured level
    :param steps: number of edits, the last of them posts the result
    :return: the levels, without repetitions if there are fewer levels than steps
    """

    # level 11 fills the gauge like level 10, and exceeds it with the result
    target: int = min(level, len(LEVEL_COLORS))
    return sorted({target * step // steps for step in range(1, steps)} - {0, target})


@plugin.command(rooms=lambda config: config.room_list)
async def meter(ctx: CommandContext, *words: str):
    """accurately measure someones somethingness"""

    if len(words) < 2:
        raise UserError(f"Usage: `{ctx.bot.command_prefix}meter <target> <condition>`")
    target: str = words[0]
    condition: str = " ".join(words[1:])

    # special items are compared with the target as given, before it's replaced by a link to the matching user
    if [target, condition] in [list(item) for item in ctx.config.special_items] or random.randint(1, 1000) == 1000:
        level: int = 11
    else:
        level = random.randint(0, 10)

    # link the matching user of the room, if there is one, without mentioning them. Level 11 shouts the name, not the
    # link's user id
    user: Member | None = await ctx.users.find(ctx.room.id, target)
    name: str = user.display_name if user else target
    # while measuring, the message doesn't give away level 11 by shouting
    measuring: tuple[str, str] = (escape(condition), f"measuring {escape(name)}…")
    if level == 11:
        name = name.upper()
        condition = condition.upper()
    name, condition = escape(name), escape(condition)
    nick: str = f'<a href="https://matrix.to/#/{quote(user.id, safe="@:")}">{name}</a>' if user else name
    text: str = build_message(condition, level, f"{display_level(level)} {get_comment(level, nick, condition)}")
    steps: int = max(int(ctx.config.animation_steps or 0), 0)
    # the animation would delay the result, and the bot's other messages
    if not steps or ctx.bot.rate_limited:
        await ctx.reply(text, notice=False, mentions=False)
        return

    sent = await ctx.reply(build_message(measuring[0], 0, measuring[1]), notice=False, mentions=False)
    try:
        for gauge_level in animation_levels(level, steps):
            if ctx.bot.rate_limited:
                break
            await asyncio.sleep(FRAME_SECONDS)
            await sent.edit(build_message(measuring[0], gauge_level, measuring[1]), mentions=False)
        await asyncio.sleep(FRAME_SECONDS)
        await sent.edit(text, mentions=False)
    except MatrixRequestError as err:
        ctx.log.warning(f"Could not edit the measurement in {ctx.room.id}: {err}")
        # don't keep the result from the room
        await ctx.reply(text, notice=False, mentions=False)
