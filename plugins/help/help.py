from smith_api import CommandContext, CommandSummary, Plugin, PluginSummary

plugin = Plugin("help", category="General", description="Provide helpful help")

# the Matrix clients of ctx.bot.backend, by the names users know them by
CLIENTS: dict[str, str] = {"nio": "matrix-nio", "rust": "matrix-rust-sdk"}


def build_sorted_text_output(headline: str, content: list[tuple[str, str, int | None]], prefix: str = "") -> str:
    """
    Takes a headline and a list of items and their respective descriptions,
    sorts it and returns a nicely readable output
    :param prefix: put in front of each item, e.g. the command prefix for commands
    """

    content.sort(key=lambda item: item[0])
    output: str = f"{headline}  \n\n"
    for item, description, power_level in content:
        if power_level:
            output = f"{output}`{prefix}{item}`: {description} (PL: {power_level})  \n"
        else:
            output = f"{output}`{prefix}{item}`: {description}  \n"

    return output


def is_offered_in(summary: PluginSummary, room_id: str) -> bool:
    """Whether at least one of the plugin's commands is offered in the room, or it has none restricted to rooms"""
    return not any(command.rooms for command in summary.commands) or any(command.is_offered_in(room_id) for command in summary.commands)


@plugin.command()
async def help(ctx: CommandContext, plugin_name: str | None = None):
    """Display list of all available commands"""

    prefix: str = ctx.bot.command_prefix
    plugins: dict[str, PluginSummary] = {summary.name: summary for summary in ctx.bot.plugins() if is_offered_in(summary, ctx.room.id)}

    if plugin_name is None:
        # print loaded plugins
        plugin_texts: list[tuple[str, str, int | None]] = [(summary.name, summary.description, 0) for summary in plugins.values()]
        headline: str = f"**Available Plugins in this room**  \nuse `{prefix}help <pluginname>` to get detailed help"
        build: str = f" {ctx.bot.build}" if ctx.bot.build else ""
        client: str = CLIENTS.get(ctx.bot.backend, ctx.bot.backend)
        help_text: str = build_sorted_text_output(headline, plugin_texts) + f"\n*nio-smith v{ctx.bot.version}{build} on {client}*"

    else:
        # print plugin-specific commands
        requested: PluginSummary | None = plugins.get(plugin_name)
        if requested is None:
            help_text = f"Plugin not active (in this room), try `{prefix}help`"
        else:
            offered: list[CommandSummary] = [command for command in requested.commands if command.is_offered_in(ctx.room.id)]
            command_texts: list[tuple[str, str, int | None]] = [(command.usage, command.help, command.power_level) for command in offered]
            headline = f"**Plugin {requested.name}**"
            if requested.doc_url:
                headline += f" ([Documentation]({requested.doc_url}))"
            help_text = build_sorted_text_output(headline, command_texts, prefix)
            if len(offered) < len(requested.commands):
                help_text += "\nNote: This plugin exposes additional commands which are restricted to other rooms.\n"

    await ctx.reply(help_text)
