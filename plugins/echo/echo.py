from smith_api import CommandContext, Plugin, escape

plugin = Plugin("echo", category="General", description="A very simple Echo plugin")


@plugin.command()
async def echo(ctx: CommandContext, *words: str):
    """make someone agree with you for once"""
    await ctx.reply(escape(" ".join(words)))
