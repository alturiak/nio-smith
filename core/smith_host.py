"""
Runs plugins written for the plugin interface `smith` on matrix-nio. Each one is registered with the plugin loader as a
plugin of the current interface (core.plugin.Plugin), whose commands, hooks and timers create the contexts and call the
plugin's handlers, so both kinds of plugins share how commands are found, power levels checked, rooms upgraded and handlers
of one plugin run one after another.
"""

import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from nio import AsyncClient, MatrixRoom, ProfileGetResponse, ReactionEvent, RoomMessageText

from core import roommap
from core.bot_commands import Command
from core.chat_functions import get_new_content, get_replaced_event_id
from core.plugin import Plugin as LegacyPlugin
from core.powerlevels import get_user_level
from smith import config as smith_config
from smith.arguments import ArgumentError, parse
from smith.context import CommandContext, Context, EventContext, RoomContext, TimerContext
from smith.errors import MatrixRequestError, UserError
from smith.host import Host, SendOptions
from smith.plugin import CommandDeclaration, EventDeclaration, Plugin, TimerDeclaration, resolve
from smith.types import Edit, Message, Reaction

logger = logging.getLogger(__name__)

# the hook of the current interface for each event type
HOOK_TYPES: dict[type, str] = {Message: "m.room.message", Reaction: "m.reaction", Edit: "m.replace"}


class NioHost(Host):
    """The services of the bot for one plugin, on matrix-nio"""

    def __init__(self, client: AsyncClient, command_prefix: str, legacy: LegacyPlugin):
        self.__client: AsyncClient = client
        self.__command_prefix: str = command_prefix
        # sends, edits and redacts as plugins of the current interface do
        self.__legacy: LegacyPlugin = legacy

    @property
    def user_id(self) -> str:
        return self.__client.user_id

    @property
    def command_prefix(self) -> str:
        return self.__command_prefix

    async def send(self, room_id: str, text: str, options: SendOptions) -> str:
        if options.notice:
            event_id: str | None = await self.__legacy.send_notice(
                self.__client,
                room_id,
                text,
                expanded_message=options.expanded,
                markdown_convert=options.markdown,
                link_previews=options.link_previews,
                mention_room=options.mention_room,
                mention_users=options.mentions,
            )
        else:
            event_id = await self.__legacy.send_message(
                self.__client,
                room_id,
                text,
                expanded_message=options.expanded,
                delay=options.delay,
                markdown_convert=options.markdown,
                link_previews=options.link_previews,
                mention_room=options.mention_room,
                mention_users=options.mentions,
            )
        if event_id is None:
            # the reason has been logged already
            raise MatrixRequestError(f"Could not send a message to {room_id}")
        return event_id

    async def edit(self, room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        replace: Callable[..., Awaitable[str | None]] = self.__legacy.replace_notice if options.notice else self.__legacy.replace_message
        await replace(
            self.__client,
            room_id,
            event_id,
            text,
            expanded_message=options.expanded,
            link_previews=options.link_previews,
            mention_room=options.mention_room,
            mention_users=options.mentions,
        )

    async def redact(self, room_id: str, event_id: str, reason: str = "") -> None:
        if not await self.__legacy.redact_message(self.__client, room_id, event_id, reason):
            raise MatrixRequestError(f"Could not redact {event_id} in {room_id}")

    async def react(self, room_id: str, event_id: str, key: str) -> str:
        reaction_id: str | None = await self.__legacy.send_reaction(self.__client, room_id, event_id, key)
        if reaction_id is None:
            raise MatrixRequestError(f"Could not react to {event_id} in {room_id}")
        return reaction_id

    def room_name(self, room_id: str) -> str:
        room: MatrixRoom | None = self.__client.rooms.get(room_id)
        return room.display_name if room else room_id

    async def display_name(self, room_id: str | None, user_id: str) -> str:
        room: MatrixRoom | None = self.__client.rooms.get(room_id) if room_id else None
        if room and user_id in room.users:
            return room.user_name(user_id) or user_id
        response = await self.__client.get_profile(user_id)
        if isinstance(response, ProfileGetResponse) and response.displayname:
            return response.displayname
        return user_id

    async def power_level(self, room_id: str, user_id: str) -> int:
        room: MatrixRoom | None = self.__client.rooms.get(room_id)
        return await get_user_level(self.__client, room, user_id) if room else 0


def message(room_id: str, event: RoomMessageText) -> Message:
    return Message(
        id=event.event_id,
        room_id=room_id,
        sender=event.sender,
        timestamp=event.server_timestamp,
        source=event.source,
        body=event.body,
        formatted_body=event.formatted_body,
    )


def reaction(room_id: str, event: ReactionEvent) -> Reaction:
    return Reaction(
        id=event.event_id,
        room_id=room_id,
        sender=event.sender,
        timestamp=event.server_timestamp,
        source=event.source,
        key=event.key,
        relates_to=event.reacts_to,
    )


def edit(room_id: str, event: RoomMessageText) -> Edit:
    return Edit(
        id=event.event_id,
        room_id=room_id,
        sender=event.sender,
        timestamp=event.server_timestamp,
        source=event.source,
        replaces=get_replaced_event_id(event) or "",
        new_content=get_new_content(event),
    )


class SmithPlugin(LegacyPlugin):
    """A plugin written for smith, as the plugin loader sees it"""

    def __init__(self, plugin: Plugin, client: AsyncClient, command_prefix: str):
        """
        :raises ConfigError: if the plugin's configuration doesn't match what it declares
        """

        super().__init__(plugin.name, plugin.category, plugin.description)
        self.smith_plugin: Plugin = plugin
        self.host: NioHost = NioHost(client, command_prefix, self)
        self.config: Any = None
        if plugin.config_class:
            # configuration files may still refer to rooms which have been upgraded
            values: Any = roommap.translate(self.configuration) if isinstance(self.configuration, dict) else self.configuration
            self.config = smith_config.load(plugin.config_class, values, self.config_items_filename)
            if unknown := smith_config.unknown_items(plugin.config_class, values):
                logger.warning(f"{self.config_items_filename}: unknown items {', '.join(unknown)}, they're ignored")
        for command in plugin.commands:
            self.add_command(
                command.name,
                self.__command_method(command),
                command.help,
                room_id=resolve(command.rooms, self.config),
                power_level=resolve(command.power_level, self.config),
            )
        for declaration in plugin.events:
            self.add_hook(HOOK_TYPES[declaration.event_type], self.__event_method(declaration), room_id_list=resolve(declaration.rooms, self.config))
        for timer in plugin.timers:
            self.add_timer(self.__timer_method(timer), frequency=resolve(timer.frequency, self.config))

    async def __run(self, ctx: Context, handler: Callable, args: list[Any], what: str, failure_notice: str | None = None) -> None:
        """
        Run a handler: a UserError it raises is posted to the room of the command or event, other exceptions are logged and
        answered with failure_notice, if given
        """

        try:
            await handler(ctx, *args)
        except UserError as err:
            if isinstance(ctx, RoomContext):
                await self.__notify(ctx, str(err))
            else:
                logger.warning(f"Plugin {self.name}, {what}: {err}")
        except Exception:
            logger.exception(f"Plugin {self.name} failed to handle {what}:")
            if failure_notice and isinstance(ctx, RoomContext):
                await self.__notify(ctx, failure_notice)

    @staticmethod
    async def __notify(ctx: RoomContext, text: str) -> None:
        try:
            await ctx.reply(text)
        except MatrixRequestError as err:
            logger.warning(f"Could not tell {ctx.sender.id} in {ctx.room.id}: {err}")

    def __command_method(self, declaration: CommandDeclaration) -> Callable:
        prefix: str = self.host.command_prefix

        @functools.wraps(declaration.handler)
        async def run_command(command: Command):
            event: Message = message(command.room.room_id, command.event)
            ctx = CommandContext(self.host, self.name, self.config, event, declaration.name, command.args)
            try:
                values: list[Any] = parse(declaration.parameters, command.args)
            except ArgumentError as err:
                await self.__notify(ctx, f"{err}  \nUsage: `{prefix}{declaration.usage()}`")
                return
            failure: str = f"Sorry, `{prefix}{declaration.name}` failed, the bot's log has the details."
            await self.__run(ctx, declaration.handler, values, f"command {declaration.name}", failure)

        return run_command

    def __event_method(self, declaration: EventDeclaration) -> Callable:
        what: str = f"{declaration.event_type.__name__} in {declaration.handler.__qualname__}"
        if declaration.event_type is Edit:

            @functools.wraps(declaration.handler)
            async def run_edit_hook(client: AsyncClient, room_id: str, event: RoomMessageText, context: Any):
                await self.__run(EventContext(self.host, self.name, self.config, edit(room_id, event), context), declaration.handler, [], what)

            return run_edit_hook

        convert: Callable = reaction if declaration.event_type is Reaction else message

        @functools.wraps(declaration.handler)
        async def run_hook(client: AsyncClient, room_id: str, event: Any):
            await self.__run(EventContext(self.host, self.name, self.config, convert(room_id, event)), declaration.handler, [], what)

        return run_hook

    def __timer_method(self, declaration: TimerDeclaration) -> Callable:
        @functools.wraps(declaration.handler)
        async def run_timer(client: AsyncClient):
            await self.__run(TimerContext(self.host, self.name, self.config), declaration.handler, [], f"timer {declaration.handler.__qualname__}")

        return run_timer
