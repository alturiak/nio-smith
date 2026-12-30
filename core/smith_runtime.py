"""
Runs plugins written for the plugin interface `smith_api`: reads their configuration, creates the contexts of their
handlers, parses the arguments of commands, and keeps the last runs of their timers and their dynamic registrations
(core/smith_registry.py), offering their timers and scheduled calls to the scheduler (core/scheduler.py). The plugin loader finds what to run, core/smith_host.py offers the bot's services, built on the backend.
"""

import datetime
import functools
import inspect
import json
import logging
import os
import shutil
from collections.abc import Callable
from typing import Any

import yaml

from core import paths, roommap
from core.oldstate import holds_dynamic_registrations, read_old_state
from core.loadedplugin import DEFAULT_REPLACE_LIFETIME, ButtonCall, Call, CommandInfo, EditCall, LoadedPlugin
from core.files import preserve_damaged_file, write_file_atomically
from core.smith_data import JsonFileStore, check_migrations
from core.backend import Backend
from core.smith_host import BackendHost
from core.smith_registry import EVENT_TYPES as REGISTRY_EVENT_TYPES
from core.smith_registry import ButtonRecord, CommandRecord, Registry, ScheduledRecord, WatchRecord, replaced
from core.scheduler import Daily, Interval, Job, Schedule, time_of_day, weekday
from smith_api import config as smith_config
from smith_api.arguments import ArgumentError, parameters, parse, resolve_arguments
from smith_api.context import ButtonContext, CommandContext, Context, EventContext, RoomContext, TimerContext, UpgradeContext
from smith_api.data import Data
from smith_api.errors import ConfigError, DeclarationError, MatrixRequestError, UserError
from smith_api.host import DynamicCommand, ScheduledCall, Watch
from smith_api.oldstate import OldState
from smith_api.plugin import COMMAND_NAME, CommandDeclaration, EventDeclaration, Plugin, TimerDeclaration, resolve
from smith_api.types import CommandSummary, Edit, Event, Message, PluginSummary, Reaction, SentMessage

logger = logging.getLogger(__name__)

# the event types of the log line about a loaded plugin
EVENT_TYPES: dict[type[Event], str] = {Message: "m.room.message", Reaction: "m.reaction", Edit: "m.replace"}

# marks the state files written for plugins of this interface, see SmithPlugin.load_state()
STATE_FORMAT: str = "smith_api"
STATE_VERSION: int = 1


class PluginHost(BackendHost):
    """The services of the bot for one plugin, with its dynamic registrations"""

    def __init__(self, runtime: "SmithPlugin", backend: Backend, command_prefix: str, config: Any, data: Data, tz: datetime.tzinfo):
        super().__init__(backend, command_prefix, runtime.name, config, data, tz, runtime.plugin.privileged)
        self.__runtime: SmithPlugin = runtime
        self.__registry: Registry = runtime.registry

    def __handler_name(self, handler: Callable | None) -> str | None:
        return None if handler is None else self.__runtime.plugin.handler_name(handler)

    def plugins(self) -> list[PluginSummary]:
        return self.__runtime.plugin_summaries()

    def watch_of(self, record: WatchRecord) -> Watch:
        """A watch as plugins see it"""
        return Watch(
            event_type=REGISTRY_EVENT_TYPES[record.event_type],
            handler=self.__runtime.plugin.handlers[record.handler],
            of=record.of,
            room_ids=list(record.room_ids),
            expires=record.expires,
            max_messages=record.messages_left,
            context=record.context,
        )

    def watch(self, watch: Watch) -> None:
        self.__registry.add_watch(
            WatchRecord(
                event_type=watch.event_type.__name__,
                handler=self.__handler_name(watch.handler),
                of=watch.of,
                room_ids=list(watch.room_ids),
                expires=watch.expires,
                messages_left=watch.max_messages,
                context=watch.context,
            )
        )

    def unwatch(self, event_type: type | None, handler: Callable | None, of: str | None) -> int:
        return self.__registry.remove_watches(event_type.__name__ if event_type else None, self.__handler_name(handler), of)

    def watches(self, event_type: type | None, handler: Callable | None, of: str | None) -> list[Watch]:
        return [self.watch_of(record) for record in self.__registry.find_watches(event_type.__name__ if event_type else None, self.__handler_name(handler), of)]

    def set_watch_context(self, watch: Watch, context: Any) -> None:
        key: tuple = (watch.event_type.__name__, self.__handler_name(watch.handler), watch.of, tuple(watch.room_ids))
        self.__registry.set_watch_context(key, context)

    async def add_buttons(self, room_id: str, event_id: str, buttons: dict[str, Callable], remove_clicks: bool, context: Any) -> None:
        names: dict[str, str] = {key: self.__handler_name(handler) for key, handler in buttons.items()}
        failed: list[str] = []
        for key, name in names.items():
            if existing := self.__registry.button(room_id, event_id, key):
                existing.handler, existing.remove_clicks, existing.context = name, remove_clicks, context
                continue
            reaction_id: str | None = None
            try:
                reaction_id = await self.react(room_id, event_id, key)
            except MatrixRequestError:
                failed.append(key)
            self.__registry.buttons.append(ButtonRecord(room_id, event_id, key, name, reaction_id, remove_clicks, context))
        self.__registry.changed()
        if failed:
            raise MatrixRequestError(f"Could not offer the buttons {', '.join(failed)} on {event_id} in {room_id}")

    async def remove_buttons(self, event_id: str, keys: list[str] | None) -> None:
        removed: list[ButtonRecord] = [button for button in self.__registry.buttons_of(event_id) if keys is None or button.key in keys]
        if not removed:
            return
        self.__registry.buttons = [button for button in self.__registry.buttons if button not in removed]
        self.__registry.changed()
        for button in removed:
            if button.reaction_id:
                try:
                    await self.redact(button.room_id, button.reaction_id)
                except MatrixRequestError as err:
                    logger.warning(f"Plugin {self.plugin_name}: could not remove the reaction offering button {button.key}: {err}")

    def buttons(self, event_id: str) -> list[str]:
        return [button.key for button in self.__registry.buttons_of(event_id)]

    def add_command(self, command: DynamicCommand) -> None:
        if not COMMAND_NAME.match(command.name):
            raise ValueError(f"Command {command.name!r}: names consist of letters, digits and underscores")
        if any(declaration.name == command.name for declaration in self.__runtime.plugin.commands):
            raise ValueError(f"Plugin {self.plugin_name} declares a command {command.name} already")
        name: str = self.__handler_name(command.handler)
        # checks that the handler takes arguments as commands do
        parameters(command.handler)
        self.__registry.commands[command.name] = CommandRecord(
            command.name, name, command.help or help_of(command.handler), command.power_level, list(command.room_ids), command.context
        )
        self.__registry.changed()

    def remove_command(self, name: str) -> bool:
        if self.__registry.commands.pop(name, None) is None:
            return False
        self.__registry.changed()
        return True

    def commands(self) -> list[DynamicCommand]:
        return [
            DynamicCommand(
                name=record.name,
                handler=self.__runtime.plugin.handlers[record.handler],
                help=record.help,
                power_level=record.power_level,
                room_ids=list(record.room_ids),
                context=record.context,
            )
            for record in self.__registry.commands.values()
        ]

    def schedule(self, call: ScheduledCall) -> None:
        self.__registry.add_scheduled(
            ScheduledRecord(
                self.__handler_name(call.handler),
                call.key,
                call.next_run.astimezone(datetime.UTC).isoformat(),
                call.interval.total_seconds() if call.interval else None,
                call.context,
            )
        )

    def cancel(self, handler: Callable | None, key: str | None) -> int:
        return self.__registry.cancel(self.__handler_name(handler), key)

    def scheduled(self, handler: Callable | None, key: str | None) -> list[ScheduledCall]:
        return [
            ScheduledCall(
                handler=self.__runtime.plugin.handlers[record.handler],
                key=record.key,
                next_run=record.due(),
                interval=datetime.timedelta(seconds=record.interval) if record.interval else None,
                context=record.context,
            )
            for record in self.__registry.find_scheduled(self.__handler_name(handler), key)
        ]


def help_of(handler: Callable) -> str:
    """The first paragraph of a handler's docstring, in one line"""
    return (inspect.getdoc(handler) or "").split("\n\n")[0].replace("\n", " ")


class SmithPlugin(LoadedPlugin):
    """A plugin written for smith_api, as the plugin loader sees it"""

    def __init__(self, plugin: Plugin, backend: Backend, command_prefix: str, tz: datetime.tzinfo = datetime.UTC):
        """
        :param tz: the bot's time zone
        :raises ConfigError: if the plugin's configuration can't be read or doesn't match what it declares, e.g. a time of
                             day of a timer
        :raises DeclarationError: if migrations of its data are missing
        """

        self.plugin: Plugin = plugin
        self.name = plugin.name
        self.category = plugin.category
        self.description = plugin.description
        if missing := check_migrations(plugin):
            raise DeclarationError(f"Plugin {plugin.name} has data version {plugin.data_version}, but no migration from version {', '.join(map(str, missing))}")
        basepath: str = paths.plugin_data(plugin.name, plugin.name)
        self.__config_filename: str = paths.plugin_config(plugin.name)
        self.__state_filename: str = f"{basepath}_state.json"
        self.__configuration: Any = self.__read_configuration()
        self.doc_url = self.__configuration.get("doc_url") if isinstance(self.__configuration, dict) else None
        self.config: Any = None
        if plugin.config_class:
            # configuration files may still refer to rooms which have been upgraded
            values: Any = roommap.translate(self.__configuration) if isinstance(self.__configuration, dict) else self.__configuration
            self.config = smith_config.load(plugin.config_class, values, self.__config_filename)
            self.__config_values: Any = values
            if unknown := smith_config.unknown_items(plugin.config_class, values):
                logger.warning(f"{self.__config_filename}: unknown items {', '.join(unknown)}, they're ignored")
            for old_name, name in smith_config.renamed_items(plugin.config_class, values):
                logger.warning(f"{self.__config_filename}: `{old_name}` has been renamed to `{name}`, rename it, the old name is going to be ignored")
        self.__store: JsonFileStore = JsonFileStore(plugin, f"{basepath}.json")
        # the state isn't saved before it has been loaded, so that it isn't overwritten
        self.__state_loaded: bool = False
        # the state of the old plugin interface and where it was read, until the plugin's handlers have taken it over
        self.__old_state: tuple[OldState, str] | None = None
        self.concurrent = plugin.concurrent
        self.registry: Registry = Registry(plugin, self.__registrations_changed)
        # the loaded plugins as help shows them, set by the plugin loader
        self.plugin_summaries: Callable[[], list[PluginSummary]] = lambda: []
        self.host: PluginHost = PluginHost(self, backend, command_prefix, self.config, Data(self.__store), tz)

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
        # the timers by name, with when they run, and their last runs
        self.__timers: dict[str, tuple[TimerDeclaration, Schedule]] = {}
        for timer in plugin.timers:
            name: str = f"{plugin.name}.{timer.handler.__name__}"
            if name in self.__timers:
                raise DeclarationError(f"Plugin {plugin.name} declares {timer.handler.__name__} as a timer twice")
            self.__timers[name] = (timer, self.__schedule(timer))
        self.__last_runs: dict[str, datetime.datetime] = {}
        self.__loaded: datetime.datetime = datetime.datetime.now(datetime.UTC)

    def __schedule(self, timer: TimerDeclaration) -> Schedule:
        """
        :raises ConfigError: if the interval, the time of day or the day of the week read from the configuration isn't one
        """

        try:
            if timer.interval is not None:
                interval: Any = resolve(timer.interval, self.config)
                if not isinstance(interval, datetime.timedelta) or interval <= datetime.timedelta(0):
                    raise ValueError(f"the interval has to be a positive timedelta, not {interval!r}")
                return Interval(interval)
            on: Any = resolve(timer.on, self.config)
            return Daily(time_of_day(resolve(timer.at, self.config)), on=weekday(on) if on is not None else None)
        except ValueError as err:
            raise ConfigError(f"Timer {timer.handler.__qualname__} of plugin {self.name}: {err}") from err

    def __registrations_changed(self) -> None:
        self.save_state()
        self.on_change()

    def __read_configuration(self) -> Any:
        filename: str = paths.existing(self.__config_filename, self.name)
        if not os.path.exists(filename):
            return None
        try:
            with open(filename) as file:
                return yaml.safe_load(file)
        except (OSError, yaml.YAMLError) as err:
            raise ConfigError(f"Could not read {filename}: {err}") from err

    @property
    def configuration(self) -> Any:
        return self.__configuration

    @property
    def config_filename(self) -> str:
        return self.__config_filename

    def commands(self) -> dict[str, CommandInfo]:
        commands: dict[str, CommandInfo] = {
            record.name: CommandInfo(record.name, record.help, record.power_level, list(record.room_ids)) for record in self.registry.commands.values()
        }
        return commands | {name: info for name, (declaration, info) in self.__commands.items()}

    def command_summaries(self) -> list[CommandSummary]:
        """Its commands with their usage lines, as help shows them"""

        summaries: list[CommandSummary] = []
        for name, info in self.commands().items():
            if name in self.__commands:
                usage: str = self.__commands[name][0].usage()
            else:
                handler: Callable = self.plugin.handlers[self.registry.commands[name].handler]
                usage = CommandDeclaration(name, handler, parameters(handler), info.help, 0, None).usage()
            summaries.append(CommandSummary(name, info.help, usage, info.power_level, list(info.rooms)))
        return summaries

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
        except (Exception, SystemExit):
            logger.exception(f"Plugin {self.name} failed to handle {what}:")
            if failure_notice and isinstance(ctx, RoomContext):
                await self.__notify(ctx, failure_notice)

    @staticmethod
    async def __notify(ctx: RoomContext, text: str) -> None:
        try:
            await ctx.reply(text)
        except MatrixRequestError as err:
            logger.warning(f"Could not tell {ctx.sender.id} in {ctx.room.id}: {err}")

    def command_call(self, name: str, line: str, message: Message) -> Call:
        return Call(f"command {name}", functools.partial(self.__run_command, name, line.split()[1:], message))

    async def __run_command(self, name: str, args: list[str], message: Message) -> None:
        prefix: str = self.host.command_prefix
        if name in self.__commands:
            declaration: CommandDeclaration = self.__commands[name][0]
            handler, params, usage, context = declaration.handler, declaration.parameters, declaration.usage(), None
        elif record := self.registry.commands.get(name):
            handler = self.plugin.handlers[record.handler]
            params = parameters(handler)
            usage = CommandDeclaration(name, handler, params, record.help, 0, None).usage()
            context = record.context
        else:
            # removed while waiting for the plugin's lock
            return
        ctx = CommandContext(self.host, message, name, args, context)
        try:
            values: list[Any] = await resolve_arguments(params, parse(params, args), self.host, message.room_id)
        except ArgumentError as err:
            await self.__notify(ctx, f"{err}  \nUsage: `{prefix}{usage}`")
            return
        failure: str = f"Sorry, `{prefix}{name}` failed, the bot's log has the details."
        await self.__run(ctx, handler, values, f"command {name}", failure)

    def __handlers(self, event_type: type[Event], room_id: str) -> list[EventDeclaration]:
        return [declaration for declaration, rooms in self.__events if declaration.event_type is event_type and (not rooms or room_id in rooms)]

    def __watch_call(self, watch: WatchRecord, event: Event) -> Call:
        what: str = f"{type(event).__name__} in watch by {watch.handler}"
        return Call(what, functools.partial(self.__run_watch, watch, event, what))

    async def __run_watch(self, watch: WatchRecord, event: Event, what: str) -> None:
        # the watch may have ended while waiting for the plugin's lock
        if watch not in self.registry.watches or watch.is_expired():
            return
        await self.__run(EventContext(self.host, event, self.host.watch_of(watch)), self.plugin.handlers[watch.handler], [], what)

    def event_calls(self, event: Message | Reaction) -> list[Call]:
        calls: list[Call] = [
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
        return calls + [self.__watch_call(watch, event) for watch in self.registry.watches if watch.matches(event)]

    def edit_calls(self, edit: Edit, has_commands: bool) -> list[EditCall]:
        calls: list[EditCall] = []
        for watch in self.registry.watches:
            if not watch.matches(edit):
                continue
            what: str = f"Edit in watch by {watch.handler}"
            if watch.of is not None:
                # edits of a specific message: also those containing commands, as long as the watch lasts
                calls.append(EditCall(what, float("inf"), functools.partial(self.__run_watched_edit, watch, edit, what)))
            elif not has_commands:
                calls.append(EditCall(what, DEFAULT_REPLACE_LIFETIME.total_seconds(), functools.partial(self.__run_watched_edit, watch, edit, what)))
        if has_commands:
            return calls
        return calls + [
            EditCall(
                f"Edit in {declaration.handler.__qualname__}", DEFAULT_REPLACE_LIFETIME.total_seconds(), functools.partial(self.__run_edit, declaration, edit)
            )
            for declaration in self.__handlers(Edit, edit.room_id)
        ]

    async def __run_watched_edit(self, watch: WatchRecord, edit: Edit, what: str, latest: bool) -> None:
        if watch.of is None and not latest:
            logger.debug(f"Not passing edit {edit.id} to watch by {watch.handler}: {edit.replaces} isn't the most recent message in {edit.room_id}")
            return
        await self.__run_watch(watch, edit, what)

    async def __run_edit(self, declaration: EventDeclaration, edit: Edit, latest: bool) -> None:
        """Run a handler of edits, if the edited message has been the room's latest one when the edit arrived"""

        if not latest:
            logger.debug(f"Not passing edit {edit.id} to {declaration.handler.__qualname__}: {edit.replaces} isn't the most recent message in {edit.room_id}")
            return
        await self.__run(EventContext(self.host, edit), declaration.handler, [], f"Edit in {declaration.handler.__qualname__}")

    def button_call(self, reaction: Reaction) -> ButtonCall | None:
        button: ButtonRecord | None = self.registry.button(reaction.room_id, reaction.relates_to, reaction.key)
        if button is None or reaction.id == button.reaction_id:
            return None
        what: str = f"button {button.key} of {button.event_id} in {button.room_id}"
        return ButtonCall(what, functools.partial(self.__run_button, button, reaction, what), remove_clicks=button.remove_clicks)

    async def __run_button(self, button: ButtonRecord, reaction: Reaction, what: str) -> None:
        # the button may have been removed while waiting for the plugin's lock
        if button not in self.registry.buttons:
            return
        message: SentMessage = SentMessage(self.host, button.room_id, button.event_id)
        await self.__run(ButtonContext(self.host, message, button.key, reaction, button.context), self.plugin.handlers[button.handler], [], what)

    def jobs(self, tz: datetime.tzinfo) -> list[Job]:
        jobs: list[Job] = [
            Job(name, schedule.next_run(self.__last_run(name, schedule), tz), functools.partial(self.__run_timer, name))
            for name, (timer, schedule) in self.__timers.items()
        ]
        for call in self.registry.scheduled:
            jobs.append(Job(f"{self.name}.schedule.{call.handler}.{call.key}", call.due(), functools.partial(self.__run_scheduled, call)))
        return jobs

    def __last_run(self, name: str, schedule: Schedule) -> datetime.datetime | None:
        """
        :return: when a timer has run last, None if it never has. For one at a time of day, that's when the plugin was loaded:
                 counted from the current time, its next run would be the next day's as soon as it's due, so it'd never run
        """

        if name not in self.__last_runs and isinstance(schedule, Daily) and not schedule.right_away:
            return self.__loaded
        return self.__last_runs.get(name)

    async def __run_timer(self, name: str) -> None:
        """Run a timer, recording the start of the run as its last run, also if it fails"""

        timer: TimerDeclaration = self.__timers[name][0]
        self.__last_runs[name] = datetime.datetime.now(datetime.UTC)
        self.save_state()
        await self.__run(TimerContext(self.host), timer.handler, [], f"timer {timer.handler.__qualname__}")

    async def __run_scheduled(self, call: ScheduledRecord) -> None:
        """Run a scheduled call: one run once is removed before, one repeated is scheduled again"""

        # it may have been cancelled or replaced while waiting for the plugin's lock
        if call not in self.registry.scheduled:
            return
        if call.interval:
            call.next_run = (datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=call.interval)).isoformat()
            self.registry.changed()
        else:
            self.registry.scheduled.remove(call)
            self.registry.changed()
        what: str = f"scheduled call of {call.handler}" + (f" ({call.key})" if call.key else "")
        await self.__run(TimerContext(self.host, call.context), self.plugin.handlers[call.handler], [], what)

    def timer_descriptions(self) -> list[str]:
        return [f"{name} ({schedule})" for name, (timer, schedule) in self.__timers.items()]

    async def load_data(self) -> None:
        """
        Read its data, converting it to the plugin's data_version

        :raises DataLoadError: if it can't be read or converted
        """

        self.host.data._load(await self.__store.load())

    def load_state(self) -> None:
        """Read the last runs of the timers and the dynamic registrations"""

        try:
            self.__load_state()
        finally:
            self.__state_loaded = True

    def __load_state(self) -> None:
        source: str = paths.existing(self.__state_filename, self.name)
        try:
            with open(source) as file:
                state: Any = json.load(file)
        except FileNotFoundError:
            return
        except (OSError, ValueError) as err:
            logger.error(f"Could not read {source}, plugin {self.name} starts without its timers' last runs and dynamic registrations: {err}")
            preserve_damaged_file(source)
            return
        if not isinstance(state, dict) or state.get("format") != STATE_FORMAT:
            # e.g. a plugin rewritten for this interface: its handlers of the old state take over its dynamic registrations
            # at the start, see start_calls(), the state is set aside afterwards
            if self.plugin.old_state_handlers:
                try:
                    with open(source) as file:
                        self.__old_state = (read_old_state(file.read()), source)
                    return
                except (OSError, ValueError) as err:
                    logger.error(f"Could not read the dynamic registrations of the old plugin interface in {source} for plugin {self.name}: {err}")
                self.__set_aside_old_state(source)
                return
            try:
                with open(source) as file:
                    dynamic: bool = holds_dynamic_registrations(file.read())
            except (OSError, ValueError):
                dynamic = True
            self.__set_aside_old_state(source, timers_only=not dynamic)
            return
        last_runs: dict[str, str] = state.get("timers") or {}
        for name in self.__timers:
            if last_run := last_runs.get(name):
                try:
                    self.__last_runs[name] = datetime.datetime.fromisoformat(last_run).astimezone(datetime.UTC)
                except ValueError:
                    logger.warning(f"{self.__state_filename}: ignoring the last run of {name}, {last_run!r} isn't a time")
        self.registry.load(state, self.__state_filename)

    def __set_aside_old_state(self, source: str, taken_over: bool = False, timers_only: bool = False) -> None:
        """
        Keep the state of the old plugin interface as `<name>_state.json.old`, as this interface doesn't read it
        :param taken_over: whether the plugin's handlers have taken over its dynamic registrations
        :param timers_only: whether it holds nothing but the last runs of the plugin's static timers, which start over
        """

        backup: str = f"{self.__state_filename}.old"
        if taken_over:
            logger.info(f"Plugin {self.name} has taken over the dynamic registrations of the old plugin interface in {source}, it's kept as {backup}.")
        elif timers_only:
            logger.info(
                f"Plugin {self.name} doesn't use the state of the old plugin interface in {source} anymore, which only held the last runs of its "
                f"timers: they start over. It's kept as {backup}."
            )
        else:
            logger.warning(
                f"{source} is the state of the old plugin interface, which plugin {self.name} doesn't use anymore. Starting without it, it's kept as {backup}."
            )
        try:
            os.makedirs(os.path.dirname(backup) or ".", exist_ok=True)
            shutil.copy2(source, backup)
            if source == self.__state_filename:
                os.remove(source)
        except OSError as err:
            logger.error(f"Could not move {source} to {backup}: {err}")

    async def __take_over_old_state(self) -> None:
        """Run the handlers of the old state, then set it aside: if one fails, the plugin is unloaded and it's kept"""

        if self.__old_state is None:
            return
        old_state, source = self.__old_state
        for handler in self.plugin.old_state_handlers:
            await handler(Context(self.host), old_state)
        self.__old_state = None
        self.__set_aside_old_state(source, taken_over=True)
        self.save_state()

    def save_state(self) -> None:
        """Save the last runs of the timers and the dynamic registrations"""

        # not before the old state has been taken over, which would overwrite it
        if not self.__state_loaded or self.__old_state is not None:
            return
        last_runs: dict[str, str] = {name: last_run.isoformat() for name, last_run in self.__last_runs.items()}
        registrations: dict[str, Any] = self.registry.to_json()
        if not last_runs and not any(registrations.values()) and not os.path.exists(self.__state_filename):
            return
        try:
            os.makedirs(os.path.dirname(self.__state_filename) or ".", exist_ok=True)
            write_file_atomically(
                self.__state_filename,
                json.dumps({"format": STATE_FORMAT, "version": STATE_VERSION, "timers": last_runs} | registrations, indent=2, ensure_ascii=False),
            )
        except OSError as err:
            logger.error(f"Could not write {self.__state_filename}: {err}")

    def count_message(self, room_id: str, event_id: str) -> None:
        self.registry.count_message(room_id, event_id)

    def expire(self) -> None:
        self.registry.expire()

    def room_ids(self) -> set[str]:
        room_ids: set[str] = self.registry.room_ids()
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
        self.registry.migrate_room(old_room_id, new_room_id)
        self.__translate_config()

    def __translate_config(self) -> None:
        """Replace upgraded rooms in the configuration handlers get as ctx.config from now on, if it refers to any"""

        if self.config is None or not isinstance(self.__configuration, dict):
            return
        values: Any = roommap.translate(self.__configuration)
        if values == self.__config_values:
            return
        try:
            self.config = smith_config.load(self.plugin.config_class, values, self.__config_filename)
        except (Exception, SystemExit):
            # the plugin keeps working in its other rooms
            logger.exception(f"Plugin {self.name}: could not replace upgraded rooms in its configuration:")
            return
        self.__config_values = values
        self.host.config = self.config

    def start_calls(self) -> list[Call]:
        calls: list[Call] = [Call("handlers of the old state", self.__take_over_old_state)] if self.__old_state is not None else []
        return calls + [Call(f"start handler {handler.__qualname__}", functools.partial(handler, Context(self.host))) for handler in self.plugin.start_handlers]

    def stop_calls(self) -> list[Call]:
        return [
            Call(f"stop handler {handler.__qualname__}", functools.partial(self.__run, Context(self.host), handler, [], f"stop handler {handler.__qualname__}"))
            for handler in self.plugin.stop_handlers
        ]

    def room_upgrade_calls(self, old_room_id: str, new_room_id: str) -> list[Call]:
        return [
            Call(f"room upgrade handler {handler.__qualname__}", functools.partial(handler, UpgradeContext(self.host), old_room_id, new_room_id))
            for handler in self.plugin.room_upgrade_handlers
        ]
