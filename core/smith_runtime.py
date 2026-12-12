"""
Runs plugins written for the plugin interface `smith_api`: reads their configuration, creates the contexts of their
handlers, parses the arguments of commands and keeps the last runs of their timers. The plugin loader finds what to run,
core/smith_host.py offers the bot's services on matrix-nio.
"""

import datetime
import functools
import json
import logging
import os
import shutil
from collections.abc import Callable
from typing import Any

import yaml
from nio import AsyncClient

from core import roommap
from core.compat.legacy import PluginView
from core.loadedplugin import ButtonCall, Call, CommandInfo, EditCall, LoadedPlugin, Origin
from core.plugin import DEFAULT_REPLACE_LIFETIME, write_file_atomically
from core.smith_data import JsonFileStore, check_migrations
from core.smith_host import NioHost
from core.timer import Timer
from smith_api import config as smith_config
from smith_api.arguments import ArgumentError, parse
from smith_api.data import Data
from smith_api.context import CommandContext, Context, EventContext, RoomContext, TimerContext
from smith_api.errors import ConfigError, DeclarationError, MatrixRequestError, UserError
from smith_api.plugin import CommandDeclaration, EventDeclaration, Plugin, TimerDeclaration, resolve
from smith_api.types import Edit, Event, Message, Reaction

logger = logging.getLogger(__name__)

# the event types of the log line about a loaded plugin
EVENT_TYPES: dict[type[Event], str] = {Message: "m.room.message", Reaction: "m.reaction", Edit: "m.replace"}

# marks the state files written for plugins of this interface, see SmithPlugin.load_state()
STATE_FORMAT: str = "smith_api"
STATE_VERSION: int = 1


def replaced(room_ids: list[str], old_room_id: str, new_room_id: str) -> list[str]:
    """Rooms with one replaced by another. The result contains at least the new room: an empty list would allow all rooms"""
    return list(dict.fromkeys(new_room_id if room_id == old_room_id else room_id for room_id in room_ids))


class SmithPlugin(LoadedPlugin):
    """A plugin written for smith_api, as the plugin loader sees it"""

    def __init__(self, plugin: Plugin, client: AsyncClient, command_prefix: str, plugins_dir: str = "plugins"):
        """
        :raises ConfigError: if the plugin's configuration can't be read or doesn't match what it declares
        :raises DeclarationError: if migrations of its data are missing
        """

        self.plugin: Plugin = plugin
        self.name = plugin.name
        self.category = plugin.category
        self.description = plugin.description
        if missing := check_migrations(plugin):
            raise DeclarationError(f"Plugin {plugin.name} has data version {plugin.data_version}, but no migration from version {', '.join(map(str, missing))}")
        basepath: str = f"{plugins_dir}/{plugin.name}/{plugin.name}"
        self.__config_filename: str = f"{basepath}.yaml"
        self.__state_filename: str = f"{basepath}_state.json"
        self.__configuration: Any = self.__read_configuration()
        self.doc_url = self.__configuration.get("doc_url") if isinstance(self.__configuration, dict) else None
        self.config: Any = None
        if plugin.config_class:
            # configuration files may still refer to rooms which have been upgraded
            values: Any = roommap.translate(self.__configuration) if isinstance(self.__configuration, dict) else self.__configuration
            self.config = smith_config.load(plugin.config_class, values, self.__config_filename)
            if unknown := smith_config.unknown_items(plugin.config_class, values):
                logger.warning(f"{self.__config_filename}: unknown items {', '.join(unknown)}, they're ignored")
        self.__store: JsonFileStore = JsonFileStore(plugin, f"{basepath}.json")
        self.host: NioHost = NioHost(client, command_prefix, plugin.name, self.config, Data(self.__store))

        # the options of the declarations, read from the configuration, rooms moved by room upgrades
        self.__commands: dict[str, tuple[CommandDeclaration, CommandInfo]] = {
            command.name: (
                command,
                CommandInfo(command.name, command.help, resolve(command.power_level, self.config), list(resolve(command.rooms, self.config) or [])),
            )
            for command in plugin.commands
        }
        self.__events: list[tuple[EventDeclaration, list[str]]] = [
            (declaration, list(resolve(declaration.rooms, self.config) or [])) for declaration in plugin.events
        ]
        self.__timers: list[Timer] = [
            Timer(f"{plugin.name}.{timer.handler.__name__}", self.__timer_method(timer), frequency=resolve(timer.frequency, self.config))
            for timer in plugin.timers
        ]

    def __read_configuration(self) -> Any:
        if not os.path.exists(self.__config_filename):
            return None
        try:
            with open(self.__config_filename) as file:
                return yaml.safe_load(file)
        except (OSError, yaml.YAMLError) as err:
            raise ConfigError(f"Could not read {self.__config_filename}: {err}") from err

    @property
    def view(self) -> PluginView:
        return PluginView(self)

    @property
    def configuration(self) -> Any:
        return self.__configuration

    @property
    def config_filename(self) -> str:
        return self.__config_filename

    def commands(self) -> dict[str, CommandInfo]:
        return {name: info for name, (declaration, info) in self.__commands.items()}

    def event_types(self) -> list[str]:
        return list(dict.fromkeys(EVENT_TYPES[declaration.event_type] for declaration, rooms in self.__events))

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

    def command_call(self, name: str, line: str, message: Message, origin: Origin) -> Call:
        return Call(f"command {name}", functools.partial(self.__run_command, self.__commands[name][0], line.split()[1:], message))

    async def __run_command(self, declaration: CommandDeclaration, args: list[str], message: Message) -> None:
        prefix: str = self.host.command_prefix
        ctx = CommandContext(self.host, message, declaration.name, args)
        try:
            values: list[Any] = parse(declaration.parameters, args)
        except ArgumentError as err:
            await self.__notify(ctx, f"{err}  \nUsage: `{prefix}{declaration.usage()}`")
            return
        failure: str = f"Sorry, `{prefix}{declaration.name}` failed, the bot's log has the details."
        await self.__run(ctx, declaration.handler, values, f"command {declaration.name}", failure)

    def __handlers(self, event_type: type[Event], room_id: str) -> list[EventDeclaration]:
        return [declaration for declaration, rooms in self.__events if declaration.event_type is event_type and (not rooms or room_id in rooms)]

    def event_calls(self, event: Message | Reaction, origin: Origin) -> list[Call]:
        return [
            Call(
                f"{type(event).__name__} in {declaration.handler.__qualname__}",
                functools.partial(
                    self.__run,
                    EventContext(self.host, event),
                    declaration.handler,
                    [],
                    f"{type(event).__name__} in {declaration.handler.__qualname__}",
                ),
            )
            for declaration in self.__handlers(type(event), event.room_id)
        ]

    def edit_calls(self, edit: Edit, origin: Origin, has_commands: bool) -> list[EditCall]:
        if has_commands:
            return []
        return [
            EditCall(
                f"Edit in {declaration.handler.__qualname__}", DEFAULT_REPLACE_LIFETIME.total_seconds(), functools.partial(self.__run_edit, declaration, edit)
            )
            for declaration in self.__handlers(Edit, edit.room_id)
        ]

    async def __run_edit(self, declaration: EventDeclaration, edit: Edit, latest: bool) -> None:
        """Run a handler of edits, if the edited message has been the room's latest one when the edit arrived"""

        if not latest:
            logger.debug(f"Not passing edit {edit.id} to {declaration.handler.__qualname__}: {edit.replaces} isn't the most recent message in {edit.room_id}")
            return
        await self.__run(EventContext(self.host, edit), declaration.handler, [], f"Edit in {declaration.handler.__qualname__}")

    def button_call(self, reaction: Reaction, origin: Origin) -> ButtonCall | None:
        return None

    def __timer_method(self, declaration: TimerDeclaration) -> Callable:
        async def run_timer(client: AsyncClient):
            await self.__run(TimerContext(self.host), declaration.handler, [], f"timer {declaration.handler.__qualname__}")

        return run_timer

    def timers(self) -> list[Timer]:
        return self.__timers

    async def load_data(self) -> None:
        """
        Read its data, converting it to the plugin's data_version

        :raises DataLoadError: if it can't be read or converted
        """

        self.host.data._load(await self.__store.load())

    def load_state(self) -> None:
        """Read the last runs of the timers"""

        try:
            with open(self.__state_filename) as file:
                state: Any = json.load(file)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as err:
            logger.error(f"Could not read {self.__state_filename}, the timers of plugin {self.name} start without their last runs: {err}")
            return
        if not isinstance(state, dict) or state.get("format") != STATE_FORMAT:
            # e.g. a plugin rewritten for this interface, whose dynamic registrations of the old one aren't taken over
            backup: str = f"{self.__state_filename}.old"
            logger.warning(
                f"{self.__state_filename} is the state of the old plugin interface, which plugin {self.name} doesn't use anymore. "
                f"Starting without it, it's kept as {backup}."
            )
            try:
                shutil.move(self.__state_filename, backup)
            except OSError as err:
                logger.error(f"Could not move {self.__state_filename} to {backup}: {err}")
            return
        last_runs: dict[str, str] = state.get("timers") or {}
        for timer in self.__timers:
            if last_run := last_runs.get(timer.name):
                try:
                    # Timer compares the server's local time without a time zone
                    timer.last_execution = datetime.datetime.fromisoformat(last_run).astimezone().replace(tzinfo=None)
                except ValueError:
                    logger.warning(f"{self.__state_filename}: ignoring the last run of {timer.name}, {last_run!r} isn't a time")

    def save_state(self) -> None:
        """Save the last runs of the timers"""

        last_runs: dict[str, str] = {timer.name: timer.last_execution.astimezone().isoformat() for timer in self.__timers if timer.last_execution}
        if not last_runs:
            return
        try:
            write_file_atomically(self.__state_filename, json.dumps({"format": STATE_FORMAT, "version": STATE_VERSION, "timers": last_runs}, indent=2))
        except OSError as err:
            logger.error(f"Could not write {self.__state_filename}: {err}")

    def count_message(self, room_id: str, event_id: str) -> None:
        pass

    def expire(self) -> None:
        pass

    def room_ids(self) -> set[str]:
        room_ids: set[str] = set()
        for declaration, info in self.__commands.values():
            room_ids.update(info.rooms)
        for declaration, rooms in self.__events:
            room_ids.update(rooms)
        return room_ids

    def migrate_room(self, old_room_id: str, new_room_id: str) -> None:
        for name, (declaration, info) in self.__commands.items():
            if old_room_id in info.rooms:
                self.__commands[name] = (declaration, CommandInfo(info.name, info.help, info.power_level, replaced(info.rooms, old_room_id, new_room_id)))
        self.__events = [(declaration, replaced(rooms, old_room_id, new_room_id) if old_room_id in rooms else rooms) for declaration, rooms in self.__events]

    def room_upgrade_calls(self, old_room_id: str, new_room_id: str) -> list[Call]:
        return []
