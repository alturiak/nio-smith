"""
smith_api, the plugin interface of nio-smith

A plugin declares its commands, event handlers and timers with the decorators of its `Plugin` object. Handlers get a
context offering what they may use: the room, the sender, the event, replying, and the plugin's configuration.

    from smith_api import Plugin, CommandContext

    plugin = Plugin("echo", category="General", description="A very simple Echo plugin")


    @plugin.command()
    async def echo(ctx: CommandContext, *words: str):
        \"\"\"make someone agree with you for once\"\"\"
        await ctx.reply(" ".join(words), notice=False)
"""

from smith_api.context import (
    Bot,
    ButtonContext,
    CommandContext,
    Commands,
    Context,
    EventContext,
    Federation,
    RoomContext,
    Schedule,
    TimerContext,
    UpgradeContext,
    Users,
)
from smith_api.config import item
from smith_api.data import Data
from smith_api.errors import ConfigError, DeclarationError, MatrixConnectionError, MatrixRequestError, PrivilegeError, UserError
from smith_api.oldstate import OldCommand, OldHook, OldState, OldTimer
from smith_api.plugin import API_VERSION, Plugin
from smith_api.types import (
    CommandSummary,
    Edit,
    Event,
    Member,
    NoticeSet,
    Message,
    PluginSummary,
    Profile,
    Reaction,
    Room,
    SentMessage,
    User,
    code,
    escape,
    user_link,
)

__all__ = [
    "API_VERSION",
    "Bot",
    "ButtonContext",
    "CommandContext",
    "CommandSummary",
    "Commands",
    "ConfigError",
    "Context",
    "Data",
    "DeclarationError",
    "Edit",
    "Event",
    "EventContext",
    "Federation",
    "MatrixConnectionError",
    "MatrixRequestError",
    "Member",
    "Message",
    "NoticeSet",
    "OldCommand",
    "OldHook",
    "OldState",
    "OldTimer",
    "Plugin",
    "PluginSummary",
    "PrivilegeError",
    "Profile",
    "Reaction",
    "Room",
    "RoomContext",
    "Schedule",
    "SentMessage",
    "TimerContext",
    "UpgradeContext",
    "User",
    "UserError",
    "Users",
    "code",
    "escape",
    "item",
    "user_link",
]
