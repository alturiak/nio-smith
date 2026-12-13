import random

from smith_api import CommandContext, Plugin

plugin = Plugin("wissen", category="Fun", description="Post a random or specific entry of the database of useless knowledge.")


@plugin.command()
async def wissen(ctx: CommandContext, index: int | None = None):
    """Post a random or specific entry of the database of useless knowledge."""

    with plugin.resource("wissen.txt").open() as wissendb:
        entries: list[str] = wissendb.readlines()

    if index is not None and 1 <= index <= len(entries):
        chosen: str = entries[index - 1]
    else:
        chosen = random.choice(entries)
        index = entries.index(chosen) + 1
    await ctx.reply(f"{chosen.strip()} ({index}/{len(entries)})")
