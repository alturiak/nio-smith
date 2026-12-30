import asyncio
import contextlib
import functools
import html
import importlib
import importlib.machinery
import logging
import operator
import os
import sys
import traceback
from collections.abc import Callable, Coroutine
from time import time
from types import ModuleType
from typing import Any

import smith_api
from core import fuzzy, paths, roommap
from core.backend import Backend
from core.messages import send_text
from core.compat import client as compat_client
from core.compat.deprecation import warn_deprecated
from core.compat.legacy import LegacyPlugin
from core.config import Config
from core.loadedplugin import ButtonCall, Call, CommandInfo, EditCall, LoadedPlugin
from core.compat.plugin import Plugin
from core.smith_data import DataLoadError
from core.smith_runtime import SmithPlugin
from core.scheduler import Job, Scheduler
from smith_api.errors import MatrixRequestError
from smith_api.types import Edit, Message, Reaction

logger = logging.getLogger(__name__)

# how long the bot doesn't try to remove the clicks on buttons in a room after it wasn't allowed to
NO_REDACTIONS_RETRY_SECONDS = 3600

# how long running handlers have to finish when the bot stops, before they're cancelled
STOP_GRACE_SECONDS: float = 5

# the folder of the bundled plugins, next to the bot
BUNDLED_PLUGINS: str = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "plugins")

# further plugin folders, separated by ":", if none are given on the command line
PLUGIN_DIRS_VARIABLE: str = "NIO_SMITH_PLUGIN_DIRS"


def plugin_folders(given: list[str], environment: dict[str, str]) -> list[str]:
    """
    The folders plugins are searched in: the bundled plugins first, then the folders given on the command line, or else
    those of NIO_SMITH_PLUGIN_DIRS. A folder given twice is searched once

    :param given: folders given on the command line, in order
    :param environment: the environment variables
    :return: the folders, absolute
    :raises FileNotFoundError: if a given folder doesn't exist
    """

    further: list[str] = given or [folder for folder in environment.get(PLUGIN_DIRS_VARIABLE, "").split(":") if folder]
    folders: dict[str, str] = {}
    for folder in [BUNDLED_PLUGINS] + further:
        if not os.path.isdir(folder):
            raise FileNotFoundError(f"Plugin folder {folder} doesn't exist")
        folders.setdefault(os.path.realpath(folder), os.path.abspath(folder))
    return list(folders.values())


def use_plugin_folders(folders: list[str]) -> None:
    """
    Import plugins from the given folders, whichever they're in, as plugins.<name>.<name>: the namespace package `plugins`
    searches all of them, in order. Plugins importing their own modules (`from plugins.<name> import ...`) keep working
    """

    package: ModuleType = sys.modules.get("plugins") or ModuleType("plugins")
    package.__spec__ = importlib.machinery.ModuleSpec("plugins", None, is_package=True)
    package.__spec__.submodule_search_locations = list(folders)
    package.__path__ = list(folders)
    package.__package__ = "plugins"
    sys.modules["plugins"] = package
    importlib.invalidate_caches()


def find_plugins(folders: list[str]) -> dict[str, str]:
    """
    Find the plugins in the plugin folders: each subfolder containing a file of the same name (`<name>/<name>.py`). A
    second plugin of the same name in a later folder is skipped with a warning, as both would use the same configuration
    and data

    :return: the plugins' names, sorted, with the folder each one is in
    """

    found: dict[str, str] = {}
    for folder in folders:
        for name in sorted(os.listdir(folder)):
            if not os.path.isfile(os.path.join(folder, name, f"{name}.py")):
                continue
            if name in found:
                logger.warning(f"Skipping plugin {name} in {folder}: a plugin of the same name has been found in {found[name]}")
                continue
            found[name] = folder
    return dict(sorted(found.items()))


class PluginLoader:
    def __init__(self, config: Config, backend: Backend, plugin_dirs: list[str] | None = None):
        """
        Imports plugins and runs them: plugins of the new interface `smith_api` directly (core/smith_runtime.py), those of the old
        one through their adapter (core/compat/legacy.py)
        :param config (Config): Bot configuration parameters
        :param backend: the bot's Matrix client
        :param plugin_dirs: the folders plugins are searched in, in this order, see plugin_folders()
        """

        self.config: Config = config
        self.__backend: Backend = backend
        # the most recent message or notice in each room, not counting the bot's own, see run_replace_hooks()
        self.__latest_messages: dict[str, str] = {}
        # set by main.py, see core/roomupgrade.py
        self.room_upgrader = None
        # references to running tasks, without them they might be garbage-collected before they're done
        self.__tasks: set[asyncio.Task] = set()
        # rooms in which the bot isn't allowed to remove the clicks on buttons, and when it has found out
        self.__no_redactions: dict[str, float] = {}
        # one lock per plugin, see __run_locked()
        self.__plugin_locks: dict[str, asyncio.Lock] = {}
        self.__plugins: dict[str, LoadedPlugin] = {}
        # the commands of all plugins, by name, with their plugins, None if it has to be built again, see __commands()
        self.__command_index: dict[str, tuple[LoadedPlugin, CommandInfo]] | None = None
        # commands declared by several plugins which have been warned about, with the plugins that don't get them
        self.__conflicts: set[tuple[str, str]] = set()
        # runs the plugins' timers, started by start_scheduler()
        self.scheduler: Scheduler = Scheduler(self.__jobs, self.__housekeeping)

        self.__folders: list[str] = plugin_dirs if plugin_dirs is not None else [BUNDLED_PLUGINS]
        # set by stop(): events aren't dispatched anymore
        self.__stopping: bool = False

    def load(self) -> None:
        """
        Find and import the plugins, read their declarations and configuration. The first step of the plugins' lifecycle,
        followed by start(), start_scheduler() and finally stop()
        """

        if self.config.plugins_allowlist:
            logger.info(f"Plugin allowlist: {self.config.plugins_allowlist}")
        if self.config.plugins_denylist:
            logger.info(f"Plugin denylist: {self.config.plugins_denylist}")

        # plugins of the old interface may import from matrix-nio, which may not be installed
        compat_client.install()
        folders: list[str] = self.__folders
        use_plugin_folders(folders)
        found: dict[str, str] = find_plugins(folders)
        # plugins' files not found in the configuration and data folders may still be next to their code
        paths.code_folders.update(found)
        for name, folder in found.items():
            if not self.is_allowed_plugin(name):
                logger.info(f"Skipping plugin {name} as it hasn't been allowed by configuration.")
                continue
            if (module := self.__import(name, folder)) and (plugin := self.__load(name, folder, module)):
                if plugin.name in self.__plugins:
                    logger.warning(f"Skipping plugin {name} in {folder}: a plugin named {plugin.name} has been loaded already.")
                else:
                    self.__plugins[plugin.name] = plugin
                    plugin.on_change = self.__commands_changed
                    if isinstance(plugin, SmithPlugin):
                        plugin.plugin_summaries = self.plugin_summaries
                        if plugin.plugin.privileged:
                            logger.info(f"Plugin {plugin.name} is privileged, it may leave rooms and request room upgrades.")
                            plugin.host.room_upgrade = self.__request_room_upgrade

        for plugin in self.__plugins.values():
            """Display details about the loaded plugins, this does nothing else"""
            logger.info(f"Loaded plugin {plugin.name}:")
            if commands := plugin.commands():
                logger.info(f"  Commands: {', '.join(commands)}")
            if event_types := plugin.event_types():
                logger.info(f"  Hooks:    {', '.join(event_types)}")
            if timers := plugin.timer_descriptions():
                logger.info(f"  Timers:   {', '.join(timers)}")

    @staticmethod
    def __import(name: str, folder: str) -> ModuleType | None:
        """
        :param name: the name of a plugin
        :param folder: the plugin folder it's in
        :return: its module <folder>/<name>/<name>.py, imported as plugins.<name>.<name>, None if it couldn't be imported
        """

        try:
            return importlib.import_module(f"plugins.{name}.{name}")
        except ModuleNotFoundError as err:
            # usually an optional requirement of the plugin that isn't installed
            logger.warning(
                f"Skipping plugin {name}, module {err.name} is missing. Its requirements are listed in {os.path.join(folder, name, 'requirements.txt')}."
            )
        except ImportError as err:
            standin: Any = sys.modules.get("nio")
            if getattr(standin, "STANDIN", False) and err.name in ("nio", standin.__name__):
                # e.g. `from nio import RoomMessagesResponse`
                logger.error(
                    f"Skipping plugin {name} in {folder}: it imports {getattr(err, 'name_from', None) or 'a name'} from matrix-nio, which isn't installed. "
                    "The compatibility layer for plugins of the old interface doesn't offer it."
                )
            else:
                logger.error(f"Error importing {name} from {folder} due to the following error: {traceback.format_exc(limit=1)}.\nSkipping.")
        except KeyError:
            logger.error(f"Error importing {name} due to missing configuration items. Skipping.")
        except smith_api.DeclarationError as err:
            logger.error(f"Skipping plugin {name} in {folder}: {err}")
        except (Exception, SystemExit):
            logger.error(f"Error importing {name} from {folder} due to the following error: {traceback.format_exc(limit=1)}.\nSkipping.")
        return None

    def __load(self, name: str, folder: str, module: ModuleType) -> LoadedPlugin | None:
        """
        :param name: the name of a plugin
        :param folder: the plugin folder it's in
        :param module: its imported module
        :return: the plugin defined by the module, None if it doesn't define one or it couldn't be loaded
        """

        plugin: Any = getattr(module, "plugin", None)
        if isinstance(plugin, Plugin):
            warn_deprecated(plugin.name, os.path.join(folder, name))
            return LegacyPlugin(plugin, self.__backend, self.config, self)
        if isinstance(plugin, smith_api.Plugin):
            try:
                return SmithPlugin(plugin, self.__backend, self.config.command_prefix, self.config.timezone)
            except (smith_api.ConfigError, smith_api.DeclarationError) as err:
                logger.error(f"Skipping plugin {plugin.name} in {folder}: {err}")
                return None
            except SystemExit:
                logger.exception(f"Skipping plugin {name} in {folder}, it tried to exit the bot while it was loaded, possibly by its configuration:")
                return None
        logger.warning(f"Skipping plugin {name}: {os.path.join(folder, name, name + '.py')} doesn't define `plugin`.")
        return None

    def __start_task(self, coroutine: Coroutine) -> None:
        """
        Run a coroutine in the background, so that it doesn't delay the processing of further events
        :param coroutine: the coroutine to run
        :return:
        """

        if self.__stopping:
            # the bot is stopping, nothing new is started
            coroutine.close()
            return
        task: asyncio.Task = asyncio.create_task(coroutine)
        self.__tasks.add(task)
        task.add_done_callback(self.__tasks.discard)

    def __get_lock(self, plugin: LoadedPlugin) -> Any:
        """
        :param plugin: a plugin
        :return: its lock, one per plugin whichever modules its handlers are in, none if its handlers may run concurrently
        """

        if plugin.concurrent:
            return contextlib.nullcontext()
        return self.__plugin_locks.setdefault(plugin.name, asyncio.Lock())

    async def __run_locked(self, plugin: LoadedPlugin, call: Call) -> None:
        """
        Run a handler of a plugin. Handlers of different plugins run concurrently, those of the same plugin one after another
        in the order they've been started. This keeps a plugin from overwriting its own changes when it reads, modifies and
        stores data.
        :param plugin: the plugin
        :param call: its handler
        :return:
        """

        async with self.__get_lock(plugin):
            # Make sure, exceptions raised by plugins do not kill the bot
            try:
                await call.run()
            except (Exception, SystemExit):
                logger.critical(f"Plugin failed to catch exception caused by {call.what}:", exc_info=True)
        # the handler may have added or removed timers
        self.scheduler.wake()

    def __jobs(self) -> list[tuple[Job, Any]]:
        """The timers and scheduled calls of all plugins, for the scheduler, with how to run them"""

        jobs: list[tuple[Job, Any]] = []
        for plugin in self.__plugins.values():
            try:
                jobs += [(job, functools.partial(self.__run_job, plugin)) for job in plugin.jobs(self.config.timezone)]
            except (Exception, SystemExit):
                logger.critical(f"Could not collect the timers of plugin {plugin.name}:", exc_info=True)
        return jobs

    async def __run_job(self, plugin: LoadedPlugin, job: Job) -> None:
        """Run a timer or scheduled call of a plugin under its lock"""

        async with self.__get_lock(plugin):
            try:
                await job.run()
            except (Exception, SystemExit):
                logger.critical(f"Plugin failed to catch exception caused by timer {job.name}:", exc_info=True)

    def __housekeeping(self) -> None:
        """Remove what has expired, regularly"""

        for plugin in self.__plugins.values():
            plugin.expire()

    def start_scheduler(self) -> None:
        """Start running the plugins' timers, once the bot is connected"""

        if not self.scheduler.running:
            logger.info("Starting the timers of the plugins")
            self.scheduler.start()

    def get_restricted_power_levels(self, room_id: str) -> set[int]:
        """
        :param room_id: a room
        :return: the power levels required by commands which are restricted to rooms including the given one, empty if there
                 are no such commands
        """

        # the level may be None if it's missing in a plugin's configuration, which isn't a level the upgrade could grant
        return {command.power_level or 0 for plugin, command in self.__commands().values() if command.rooms and room_id in command.rooms}

    def apply_room_map(self):
        """
        Apply all known room upgrades to commands and hooks, e.g. to those loaded from the plugins' state
        :return:
        """

        for plugin in self.__plugins.values():
            for room_id in plugin.room_ids():
                if roommap.resolve(room_id) != room_id:
                    plugin.migrate_room(room_id, roommap.resolve(room_id))
        self.__commands_changed()

    async def migrate_room(self, old_room_id: str, new_room_id: str) -> list[str]:
        """
        Move everything the plugins have tied to a room to another one
        :param old_room_id: the replaced room
        :param new_room_id: its replacement
        :return: messages about things which have to be checked manually
        """

        notes: list[str] = []
        for plugin in self.__plugins.values():
            plugin.migrate_room(old_room_id, new_room_id)
            self.__commands_changed()
            for call in plugin.room_upgrade_calls(old_room_id, new_room_id):
                async with self.__get_lock(plugin):
                    try:
                        notes += await call.run() or []
                    except (Exception, SystemExit):
                        logger.critical(f"Plugin {plugin.name} failed to move its data from {old_room_id} to {new_room_id}:", exc_info=True)
                        notes.append(f"Plugin `{plugin.name}` failed to move its data, see the bot's log.")
        return notes

    def find_config_references(self, room_id: str) -> list[tuple[str, str]]:
        """
        Find the entries in plugin configuration files which refer to a replaced room
        :param room_id: the current room
        :return: list of tuples of the location of the entry and the outdated room id
        """

        def find(value: Any) -> set[str]:
            if isinstance(value, str):
                return {value} if value != room_id and roommap.resolve(value) == room_id else set()
            if isinstance(value, dict):
                return find(list(value.keys()) + list(value.values()))
            if isinstance(value, list):
                return set().union(*(find(item) for item in value))
            return set()

        references: list[tuple[str, str]] = []
        for plugin in self.__plugins.values():
            if isinstance(plugin.configuration, dict):
                for key, value in plugin.configuration.items():
                    references += [(f"`{plugin.config_filename}`, `{key}`", old_room_id) for old_room_id in sorted(find(value))]
        return references

    def is_allowed_plugin(self, plugin: str):
        """
        Check if a given plugin is allowed to be loaded
        :param plugin: (str) Name of the plugin to check
        :return:    True, if plugin may be loaded
                    False, otherwise
        """

        # an example for developers: users could have the bot fetch addresses and more with its commands
        if plugin == "sample" and plugin not in (self.config.plugins_allowlist or []):
            return False
        if plugin not in self.config.plugins_denylist:
            return not self.config.plugins_allowlist or plugin in self.config.plugins_allowlist

    async def start(self) -> None:
        """
        Read the plugins' data and the state of their dynamic registrations, apply known room upgrades and run the plugins'
        start handlers. Plugins whose data can't be read or whose start handlers fail are unloaded. Their timers start with
        start_scheduler(), once the bot is connected
        """

        for plugin in list(self.__plugins.values()):
            try:
                await plugin.load_data()
            except DataLoadError as err:
                logger.error(f"Unloading plugin {plugin.name}: {err}")
                self.__unload(plugin)
                continue
            except SystemExit:
                logger.exception(f"Unloading plugin {plugin.name}, it tried to exit the bot while its data was read:")
                self.__unload(plugin)
                continue
            plugin.load_state()
        self.apply_room_map()
        for plugin in list(self.__plugins.values()):
            for call in plugin.start_calls():
                try:
                    await call.run()
                except (Exception, SystemExit):
                    logger.exception(f"Unloading plugin {plugin.name}, its {call.what} failed:")
                    self.__unload(plugin)
                    break

    def __unload(self, plugin: LoadedPlugin) -> None:
        del self.__plugins[plugin.name]
        self.__commands_changed()

    async def stop(self, grace_period: float = STOP_GRACE_SECONDS) -> None:
        """
        Stop the plugins: stop the timers and dispatching events, give running handlers time to finish and cancel those that
        don't, run the plugins' stop handlers and save the state of their dynamic registrations. Runs before the client
        shuts down
        :param grace_period: seconds running handlers have to finish
        """

        if self.__stopping:
            return
        self.__stopping = True
        logger.info("Stopping the plugins")
        await self.scheduler.stop()
        running: set[asyncio.Task] = self.__tasks | self.scheduler.tasks
        if running:
            done, pending = await asyncio.wait(running, timeout=grace_period)
            if pending:
                logger.warning(f"Cancelling {len(pending)} handlers of plugins still running after {grace_period:g}s")
                for task in pending:
                    task.cancel()
                await asyncio.wait(pending)
        for plugin in self.__plugins.values():
            for call in plugin.stop_calls():
                try:
                    await asyncio.wait_for(call.run(), grace_period)
                except (Exception, SystemExit):
                    logger.exception(f"Plugin {plugin.name}: {call.what} failed:")
            plugin.save_state()

    def get_plugins(self) -> dict[str, Any]:
        """
        :return: the loaded plugins by name, as plugins of the old interface know them (core.plugin.Plugin, or
                 core.compat.legacy.PluginView for plugins of the new interface)
        """

        return {name: plugin.view for name, plugin in self.__plugins.items()}

    async def __request_room_upgrade(self, old_room_id: str, new_room_id: str) -> None:
        if self.room_upgrader is None:
            raise smith_api.MatrixRequestError("Room upgrades aren't available")
        await self.room_upgrader.request(old_room_id, new_room_id)

    def plugin_summaries(self) -> list[smith_api.PluginSummary]:
        """The loaded plugins as help shows them, for plugins of the new interface"""

        summaries: list[smith_api.PluginSummary] = []
        for plugin in self.__plugins.values():
            if isinstance(plugin, SmithPlugin):
                commands: list[smith_api.CommandSummary] = plugin.command_summaries()
            else:
                commands = [smith_api.CommandSummary(name, info.help, name, info.power_level, list(info.rooms)) for name, info in plugin.commands().items()]
            summaries.append(smith_api.PluginSummary(plugin.name, plugin.category, plugin.description, commands, plugin.doc_url))
        return summaries

    def get_plugin_by_name(self, name: str) -> Any | None:
        """Try to find a plugin by the name provided and return it, see get_plugins()"""

        plugin: LoadedPlugin | None = self.__plugins.get(name)
        return plugin.view if plugin else None

    def __commands_changed(self) -> None:
        self.__command_index = None

    def __commands(self) -> dict[str, tuple[LoadedPlugin, CommandInfo]]:
        """
        :return: the commands of all plugins, by name, with their plugins. A command several plugins have belongs to the first
                 one loaded, the others are named in a warning. Built again after plugins have changed their commands
        """

        if self.__command_index is None:
            index: dict[str, tuple[LoadedPlugin, CommandInfo]] = {}
            for plugin in self.__plugins.values():
                for name, command in plugin.commands().items():
                    if name not in index:
                        index[name] = (plugin, command)
                    elif (name, plugin.name) not in self.__conflicts:
                        self.__conflicts.add((name, plugin.name))
                        logger.warning(f"Plugin {plugin.name} has a command {name}, which plugin {index[name][0].name} has already: it's left out")
            self.__command_index = index
        return self.__command_index

    async def run_command(self, line: str, message: Message, tell_refusal: bool = True) -> int:
        """
        Start a command
        :param line: the command line, without the prefix
        :param message: the message containing it
        :param tell_refusal: whether to reply if the user's power level is too low
        :return:    0 if command was found and started
                    1 if command was not found (or not valid for room)
                    2 if command was found, but required power_level was not met
        """

        logger.debug(f"Running Command {line} with args {line.split()[1:]}")

        # only commands offered in the room, so that a close match isn't lost to a better one restricted to other rooms
        commands: dict[str, tuple[LoadedPlugin, CommandInfo]] = {
            name: (plugin, command) for name, (plugin, command) in self.__commands().items() if command.is_offered_in(message.room_id)
        }
        command_start = line.split()[0].lower()
        run_command: str = ""

        if command_start in commands:
            run_command = command_start

        # Command not found, try fuzzy matching, if available
        elif fuzzy.AVAILABLE:
            ratios: dict[str, int] = {}
            for key in commands:
                if (score := fuzzy.ratio(command_start, key)) > 60:
                    ratios[key] = score

            # Sort matching commands by match percentage and get the highest match
            if ratios != {}:
                run_command = sorted(ratios.items(), key=operator.itemgetter(1), reverse=True)[0][0]

        # check if we did actually find a matching command
        if run_command == "":
            return 1
        plugin, command = commands[run_command]
        if command.power_level is None:
            logger.error(f"Not running {run_command}: plugin {plugin.name} has no power level for it, its configuration may lack it.")
            return 2

        # check if the user's power_level matches the command's requirement
        # the user may be a creator of the room, which may require a request to the server to find out
        if await self.__backend.power_level(message.room_id, message.sender) >= command.power_level:
            self.__start_task(self.__run_locked(plugin, plugin.command_call(run_command, line, message)))
            return 0
        if tell_refusal:
            # in the background, as it may have to wait for the homeserver's rate limits
            self.__start_task(self.__refuse(line, message.room_id))
        return 2

    async def __refuse(self, line: str, room_id: str) -> None:
        try:
            await send_text(self.__backend, room_id, f"Required power level for command {html.escape(line)} not met", markdown=False, mention_users=False)
        except MatrixRequestError:
            # logged by the backend
            pass

    def count_message(self, room_id: str, event_id: str, sender: str, is_edit: bool):
        """
        Count a new message or notice towards the plugins' hooks expiring after a number of messages, see Plugin.add_hook().
        Edits don't count. Also remember the most recent message of each room that isn't the bot's own
        :param room_id: the room the message has been posted to
        :param event_id: the message or notice
        :param sender: its sender, anyone including the bot
        :param is_edit: whether it's an edit
        :return:
        """

        if is_edit:
            return
        if sender != self.__backend.user_id:
            self.__latest_messages[room_id] = event_id
        for plugin in self.__plugins.values():
            plugin.count_message(room_id, event_id)

    async def run_hooks(self, event: Message | Reaction):
        """
        Run the plugins' handlers of a message without commands or a reaction
        :param event: the event
        :return:
        """

        for plugin in self.__plugins.values():
            for call in plugin.event_calls(event):
                self.__start_task(self.__run_locked(plugin, call))

    def run_replace_hooks(self, edit: Edit, has_commands: bool):
        """
        Run the plugins' handlers of an edit, see the "m.replace"-hooks of Plugin.add_hook(). The edited message is requested
        first, to make sure that the edit is by its sender and to check its age, in the background, so that it doesn't delay
        the processing of further events. Hooks without event ids only receive edits of messages without a context, which
        they haven't handled, if the edited message has been the most recent one in the room when the edit arrived, not
        counting the bot's own. Which one that is isn't known for messages from before the bot's start.
        :param edit: the edit, by someone else than the bot
        :param has_commands: whether the new content contains commands, which only hooks for specific event ids receive
        :return:
        """

        calls: list[tuple[LoadedPlugin, EditCall]] = [(plugin, call) for plugin in self.__plugins.values() for call in plugin.edit_calls(edit, has_commands)]
        if edit.replaces and calls:
            # before any further messages arrive
            latest: bool = self.__latest_messages.get(edit.room_id) == edit.replaces
            self.__start_task(self.__run_replace_hooks(edit, calls, latest))

    async def __run_replace_hooks(self, edit: Edit, calls: list[tuple[LoadedPlugin, EditCall]], latest: bool):
        """
        Check the edit against the edited message, then start the handlers for which the message isn't too old
        """

        # sender and timestamp aren't encrypted, the original doesn't have to be decrypted
        original: dict | None = await self.__backend.get_event(edit.room_id, edit.replaces, decrypt=False)
        if original is None:
            logger.warning(f"Could not get {edit.replaces} in {edit.room_id} to check its edit {edit.id}")
            return
        if original.get("sender") != edit.sender:
            logger.info(f"Ignoring edit {edit.id} of {edit.replaces} in {edit.room_id}: {edit.sender} isn't the sender of the edited message")
            return
        age: float = time() - original.get("origin_server_ts", 0) / 1000
        for plugin, call in calls:
            if age <= call.lifetime:
                self.__start_task(self.__run_locked(plugin, Call(call.what, functools.partial(call.run, latest))))

    async def run_buttons(self, reaction: Reaction, allowed: Callable[[], bool] = lambda: True):
        """
        Run the method of the button clicked by a reaction, if the reaction is one, see Plugin.add_buttons()
        :param reaction: the reaction
        :param allowed: whether the user may click a button now, asked if the reaction is one
        :return:
        """

        for plugin in self.__plugins.values():
            if (button := plugin.button_call(reaction)) and allowed():
                self.__start_task(self.__click_button(plugin, reaction, button))

    async def __click_button(self, plugin: LoadedPlugin, reaction: Reaction, button: ButtonCall):
        """
        Call a button's method, then remove the user's reaction, if the button wants that and the bot may redact it
        """

        await self.__run_locked(plugin, button)
        if not button.remove_clicks or time() - self.__no_redactions.get(reaction.room_id, 0) < NO_REDACTIONS_RETRY_SECONDS:
            return
        # the homeserver decides whether the bot may redact the click: the client's copy of the room's power levels may
        # be outdated
        try:
            await self.__backend.redact(reaction.room_id, reaction.id, log_forbidden=False)
        except MatrixRequestError as err:
            if err.errcode == "M_FORBIDDEN":
                self.__no_redactions[reaction.room_id] = time()
                logger.info(
                    f"Not allowed to remove clicks on buttons in {reaction.room_id}, not trying again for {NO_REDACTIONS_RETRY_SECONDS // 60} minutes: {err}"
                )
