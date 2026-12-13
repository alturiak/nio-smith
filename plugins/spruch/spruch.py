import random

from smith_api import CommandContext, Plugin

plugin = Plugin("spruch", category="General", description="Plugin to provide a simple, randomized !spruch")


@plugin.command()
async def spruch(ctx: CommandContext):
    """famous quotes from even more famous people"""

    with plugin.resource("spruchdb.txt").open() as spruchdb:
        sprueche: list[str] = spruchdb.readlines()
    await ctx.reply(random.choice(sprueche), notice=False, delay=200)
