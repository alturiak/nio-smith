import asyncio
import copy

from nio import UnknownEvent, RoomMessageText, AsyncClient

from core.chat_functions import send_text_to_room
from core.plugin import Plugin, PluginCommand, PluginHook
from core.timer import Timer
from core.config import Config
from core.powerlevels import get_user_level
from sys import modules
from re import match
from time import time
import operator
from typing import List, Dict, Set, Callable, Coroutine
import glob
from os.path import basename, isfile, isdir
import importlib
from fuzzywuzzy import fuzz
import logging
import traceback

logger = logging.getLogger(__name__)


class PluginLoader:
    def __init__(self, config: Config, client: AsyncClient, plugins_dir: str = "plugins"):
        """
        Handles importing and running plugins
        :param config (Config): Bot configuration parameters
        :param client (AsyncClient): the bot's client instance
        :param plugins_dir: (str) Directory containing the plugins
        """

        self.config: Config = config
        # references to running tasks, without them they might be garbage-collected before they're done
        self.__tasks: Set[asyncio.Task] = set()
        # one lock per plugin module, see __run_locked()
        self.__plugin_locks: Dict[str, asyncio.Lock] = {}
        # names of timers which have been started and are not done yet
        self.__running_timers: Set[str] = set()
        # import all plugins
        module_all = glob.glob(f"{plugins_dir}/*")
        module_all.sort()
        module_dirs: List[str] = [basename(d) for d in module_all if isdir(d) and not d.endswith("__pycache__")]
        module_files: List[str] = [basename(f)[:-3] for f in module_all if isfile(f) and f.endswith(".py") and not f.endswith("__init__.py")]

        if self.config.plugins_allowlist:
            logger.info(f"Plugin allowlist: {self.config.plugins_allowlist}")
        if self.config.plugins_denylist:
            logger.info(f"Plugin denylist: {self.config.plugins_denylist}")

        for module in module_dirs:
            if self.is_allowed_plugin(module):
                try:
                    globals()[module] = importlib.import_module(f"plugins.{module}.{module}")
                except ModuleNotFoundError:
                    logger.error(f"Error importing {module}. Please check requirements: {traceback.format_exc(limit=1)}")
                except KeyError:
                    logger.error(f"Error importing {module} due to missing configuration items. Skipping.")
                except Exception:
                    logger.error(f"Error importing {module} due to the following error: {traceback.format_exc(limit=1)}.\nSkipping.")
            else:
                logger.info(f"Skipping plugin {module} as it hasn't been allowed by configuration.")
        for module in module_files:
            if self.is_allowed_plugin(module):
                try:
                    logger.warning(f"DEPRECATION WARNING: Single-file plugin {module} detected. This will not be loaded from 0.2.0 onwards.")
                    globals()[module] = importlib.import_module(f"plugins.{module}")
                except ModuleNotFoundError:
                    logger.error(f"Error importing {module}. Please check requirements: {traceback.format_exc(limit=1)}")
                except KeyError:
                    logger.error(f"Error importing {module} due to missing configuration items. Skipping.")
                except Exception:
                    logger.error(f"Error importing {module} due to the following error: {traceback.format_exc(limit=1)}.\nSkipping.")
            else:
                logger.info(f"Skipping plugin {module} as it hasn't been allowed by configuration.")

        # get all loaded plugins from sys.modules and make them available as plugin_list
        self.__plugin_list: Dict[str, Plugin] = {}

        for key in modules.keys():
            if match(r"^plugins\.\w*(\.\w*)?", key):
                if hasattr(modules[key], "plugin") and isinstance(modules[key].plugin, Plugin):
                    self.__plugin_list[modules[key].plugin.name] = modules[key].plugin

        for plugin in self.__plugin_list.values():
            """Set the bot's client instance"""
            plugin._set_client(client)

            """Display details about the loaded plugins, this does nothing else"""
            logger.info(f"Loaded plugin {plugin.name}:")
            if plugin._get_commands() != {}:
                logger.info(f"  Commands: {', '.join([*plugin._get_commands().keys()])}")
            if plugin._get_hooks() != {}:
                logger.info(f"  Hooks:    {', '.join([*plugin._get_hooks().keys()])}")
            if plugin._get_timers():
                timers: List[str] = []
                for timer in plugin._get_timers():
                    timers.append(f"{timer.name} ({timer.frequency})")
                logger.info(f"  Timers:   {', '.join(timers)}")

    def __start_task(self, coroutine: Coroutine) -> None:
        """
        Run a coroutine in the background, so that it doesn't delay the processing of further events
        :param coroutine: the coroutine to run
        :return:
        """

        task: asyncio.Task = asyncio.create_task(coroutine)
        self.__tasks.add(task)
        task.add_done_callback(self.__tasks.discard)

    def __get_lock(self, method: Callable) -> asyncio.Lock:
        """
        :param method: a method of a plugin
        :return: the lock of the plugin the method belongs to
        """

        return self.__plugin_locks.setdefault(method.__module__, asyncio.Lock())

    async def __run_locked(self, method: Callable, args: tuple, error_message: str) -> None:
        """
        Run a plugin's method. Methods of different plugins run concurrently, methods of the same plugin one after another
        in the order they've been started. This keeps a plugin from overwriting its own changes when it reads, modifies and
        stores data.
        :param method: the method to run
        :param args: arguments of the method
        :param error_message: message to log if the method raises an exception
        :return:
        """

        async with self.__get_lock(method):
            # Make sure, exceptions raised by plugins do not kill the bot
            try:
                await method(*args)
            except Exception:
                logger.critical(error_message)
                traceback.print_exc()

    async def __run_timer(self, client, timer: Timer) -> None:
        """
        Run a timer which is due and save the state of its plugin afterwards
        :param client:
        :param timer:
        :return:
        """

        try:
            async with self.__get_lock(timer.method):
                # the timer may have been removed while we've been waiting for the lock
                if timer not in self.get_timers():
                    return

                try:
                    if await timer.trigger(client):
                        logger.debug(f"Timer {timer.name} triggered")
                        plugin: Plugin = self.get_plugin_by_name(timer.name.split(".")[0])
                        if plugin:
                            plugin._save_state()
                except Exception:
                    logger.critical(f"Plugin failed to catch exception caused by timer {timer.name}:")
                    traceback.print_exc()
        finally:
            self.__running_timers.discard(timer.name)

    def is_allowed_plugin(self, plugin: str):
        """
        Check if a given plugin is allowed to be loaded
        :param plugin: (str) Name of the plugin to check
        :return:    True, if plugin may be loaded
                    False, otherwise
        """

        if plugin not in self.config.plugins_denylist:
            return not self.config.plugins_allowlist or plugin in self.config.plugins_allowlist

    async def load_plugin_data(self):

        for plugin in self.__plugin_list.values():
            plugin.plugin_data = await plugin._load_data_from_file()

    async def load_plugin_state(self):
        """
        Load the plugin state (dynamic commands, dynamic hooks, timers)
        :return:
        """

        for plugin in self.get_plugins().values():
            plugin._load_state()

    def get_plugins(self) -> Dict[str, Plugin]:

        return self.__plugin_list

    def get_plugin_by_name(self, name: str) -> Plugin or None:
        """Try to find a plugin by the name provided and return it"""

        try:
            return self.get_plugins()[name]
        except KeyError:
            return None

    def get_hooks(self) -> Dict[str, List[PluginHook]]:
        """
        Get all hooks currently registered by all plugins
        :return: Dict of event_type and list of PluginHooks for the event_type
        """

        all_plugin_hooks: Dict[str, List[PluginHook]] = {}
        plugin: Plugin

        for plugin in self.get_plugins().values():
            for event_type, current_plugin_hooks in plugin._get_hooks().items():
                if event_type in all_plugin_hooks.keys():
                    for plugin_hook in current_plugin_hooks:
                        all_plugin_hooks[event_type].append(plugin_hook)
                else:
                    all_plugin_hooks[event_type] = copy.deepcopy(current_plugin_hooks)

        return all_plugin_hooks

    def get_commands(self) -> Dict[str, PluginCommand]:
        """
        Get all commands curently registered by all plugins
        :return: Dict of command-string and the corresponding PluginCommand
        """

        plugin_commands: Dict[str, PluginCommand] = {}
        plugin: Plugin

        for plugin in self.get_plugins().values():
            plugin_commands.update(plugin._get_commands())

        return plugin_commands

    def get_timers(self) -> List[Timer]:
        """
        Return a list of all active timers of all plugins
        :return:
        """

        all_plugin_timers: List[Timer] = []
        plugin: Plugin

        for plugin in self.get_plugins().values():
            all_plugin_timers += plugin._get_timers()

        return all_plugin_timers

    async def run_command(self, command) -> int:
        """

        :param command:
        :return:    0 if command was found and started
                    1 if command was not found (or not valid for room)
                    2 if command was found, but required power_level was not met
        """

        logger.debug(f"Running Command {command.command} with args {command.args}")

        command_start = command.command.split()[0].lower()
        run_command: str = ""

        if command_start in self.get_commands().keys():
            run_command = command_start

        # Command not found, try fuzzy matching
        else:
            ratios: Dict[str, int] = {}
            for key in self.get_commands().keys():
                if fuzz.ratio(command_start, key) > 60:
                    ratios[key] = fuzz.ratio(command_start, key)

            # Sort matching commands by match percentage and get the highest match
            if ratios != {}:
                run_command = sorted(ratios.items(), key=operator.itemgetter(1), reverse=True)[0][0]

        # check if we did actually find a matching command
        if run_command != "":
            if not self.get_commands()[run_command].room_id or command.room.room_id in self.get_commands()[run_command].room_id:

                # check if the user's power_level matches the command's requirement
                required_level: int = self.get_commands()[run_command].power_level
                user_level: int = command.room.power_levels.get_user_level(command.event.sender)
                if user_level < required_level:
                    # the user may be a creator of the room, which may require a request to the server to find out
                    user_level = await get_user_level(command.client, command.room, command.event.sender)

                if user_level >= required_level:

                    method: Callable = self.get_commands()[run_command].method
                    self.__start_task(self.__run_locked(method, (command,), f"Plugin failed to catch exception caused by {command_start}:"))
                    return 0
                else:
                    await send_text_to_room(
                        command.client,
                        command.room.room_id,
                        f"Required power level for command {command.command} not met",
                    )
                    return 2
            else:
                return 1

    async def run_hooks(self, client, event_type: str, room, event: UnknownEvent or RoomMessageText):
        """
        Run all applicable hooks for the event_type
        :param client:
        :param event_type:
        :param room:
        :param event:
        :return:
        """

        if event_type in self.get_hooks().keys():

            plugin_hooks: List[PluginHook] = self.get_hooks()[event_type]
            plugin_hook: PluginHook

            for plugin_hook in plugin_hooks:
                if (not plugin_hook.room_id_list or room.room_id in plugin_hook.room_id_list) and (
                    not plugin_hook.event_ids or event.source["content"]["m.relates_to"]["event_id"] in plugin_hook.event_ids
                ):
                    # plugin_hook is valid for room of the current event and
                    # event relates to a specified event_id

                    self.__start_task(
                        self.__run_locked(
                            plugin_hook.method,
                            (client, room.room_id, event),
                            f"Plugin failed to catch exception caused by hook {plugin_hook.method} on {room} for {event}:",
                        )
                    )

    async def run_timers(self, client, timestamp: float) -> float:
        """
        Checks all timers if their execution is due and starts them. A timer isn't started again while it's still running.
        :param client:
        :param timestamp: timestamp of last execution to make sure we're not running more than once every 30s
        :return:
        """

        """Do not run timers more often than every 30s"""
        if time() >= timestamp + 30:

            timer: Timer

            # check all timers for execution
            for timer in self.get_timers():
                if timer.name not in self.__running_timers:
                    try:
                        if await timer.should_trigger():
                            self.__running_timers.add(timer.name)
                            self.__start_task(self.__run_timer(client, timer))
                    except Exception:
                        logger.critical(f"Could not check timer {timer.name}:")
                        traceback.print_exc()

            return time()
        else:
            return timestamp
