import asyncio
import functools
import glob
import importlib
import logging
import operator
import traceback
from collections.abc import Coroutine
from os.path import basename, isdir
from time import time
from types import ModuleType
from typing import Any

from nio import AsyncClient, RoomGetEventResponse

import smith_api
from core import fuzzy, roommap
from core.chat_functions import redact_event, send_text_to_room
from core.compat.legacy import LegacyPlugin
from core.config import Config
from core.loadedplugin import ButtonCall, Call, CommandInfo, EditCall, LoadedPlugin, Origin
from core.plugin import Plugin
from core.powerlevels import get_user_level
from core.smith_data import DataLoadError
from core.smith_runtime import SmithPlugin
from core.timer import Timer
from smith_api.types import Edit, Message, Reaction

logger = logging.getLogger(__name__)

# how long the bot doesn't try to remove the clicks on buttons in a room after it wasn't allowed to
NO_REDACTIONS_RETRY_SECONDS = 3600


class PluginLoader:
    def __init__(self, config: Config, client: AsyncClient, plugins_dir: str = "plugins"):
        """
        Imports plugins and runs them: plugins of the new interface `smith_api` directly (core/smith_runtime.py), those of the old
        one through their adapter (core/compat/legacy.py)
        :param config (Config): Bot configuration parameters
        :param client (AsyncClient): the bot's client instance
        :param plugins_dir: (str) Directory containing the plugins
        """

        self.config: Config = config
        self.__client: AsyncClient = client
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
        # names of timers which have been started and are not done yet
        self.__running_timers: set[str] = set()
        self.__plugins: dict[str, LoadedPlugin] = {}

        if self.config.plugins_allowlist:
            logger.info(f"Plugin allowlist: {self.config.plugins_allowlist}")
        if self.config.plugins_denylist:
            logger.info(f"Plugin denylist: {self.config.plugins_denylist}")

        module_all = glob.glob(f"{plugins_dir}/*")
        module_all.sort()
        module_dirs: list[str] = [basename(d) for d in module_all if isdir(d) and not d.endswith("__pycache__")]
        for module_name in module_dirs:
            if not self.is_allowed_plugin(module_name):
                logger.info(f"Skipping plugin {module_name} as it hasn't been allowed by configuration.")
                continue
            if (module := self.__import(module_name)) and (plugin := self.__load(module_name, module, plugins_dir)):
                if plugin.name in self.__plugins:
                    logger.warning(f"Skipping plugin {module_name}: a plugin named {plugin.name} has been loaded already.")
                else:
                    self.__plugins[plugin.name] = plugin

        for plugin in self.__plugins.values():
            """Display details about the loaded plugins, this does nothing else"""
            logger.info(f"Loaded plugin {plugin.name}:")
            if commands := plugin.commands():
                logger.info(f"  Commands: {', '.join(commands)}")
            if event_types := plugin.event_types():
                logger.info(f"  Hooks:    {', '.join(event_types)}")
            if timers := plugin.timers():
                logger.info(f"  Timers:   {', '.join(f'{timer.name} ({timer.frequency})' for timer in timers)}")

    @staticmethod
    def __import(module_name: str) -> ModuleType | None:
        """
        :param module_name: the name of a plugin's folder
        :return: its module plugins/<name>/<name>.py, None if it couldn't be imported
        """

        try:
            return importlib.import_module(f"plugins.{module_name}.{module_name}")
        except ModuleNotFoundError as err:
            # usually an optional requirement of the plugin that isn't installed
            logger.warning(
                f"Skipping plugin {module_name}, module {err.name} is missing. Its requirements are listed in plugins/{module_name}/requirements.txt."
            )
        except KeyError:
            logger.error(f"Error importing {module_name} due to missing configuration items. Skipping.")
        except smith_api.DeclarationError as err:
            logger.error(f"Skipping plugin {module_name}: {err}")
        except Exception:
            logger.error(f"Error importing {module_name} due to the following error: {traceback.format_exc(limit=1)}.\nSkipping.")
        return None

    def __load(self, module_name: str, module: ModuleType, plugins_dir: str) -> LoadedPlugin | None:
        """
        :param module_name: the name of a plugin's folder
        :param module: its imported module
        :return: the plugin defined by the module, None if it doesn't define one or it couldn't be loaded
        """

        plugin: Any = getattr(module, "plugin", None)
        if isinstance(plugin, Plugin):
            return LegacyPlugin(plugin, self.__client, self.config, self)
        if isinstance(plugin, smith_api.Plugin):
            try:
                return SmithPlugin(plugin, self.__client, self.config.command_prefix, plugins_dir)
            except (smith_api.ConfigError, smith_api.DeclarationError) as err:
                logger.error(f"Skipping plugin {plugin.name}: {err}")
                return None
        logger.warning(f"Skipping plugin {module_name}: plugins/{module_name}/{module_name}.py doesn't define `plugin`.")
        return None

    def __start_task(self, coroutine: Coroutine) -> None:
        """
        Run a coroutine in the background, so that it doesn't delay the processing of further events
        :param coroutine: the coroutine to run
        :return:
        """

        task: asyncio.Task = asyncio.create_task(coroutine)
        self.__tasks.add(task)
        task.add_done_callback(self.__tasks.discard)

    def __get_lock(self, plugin: LoadedPlugin) -> asyncio.Lock:
        """
        :param plugin: a plugin
        :return: its lock
        """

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
            except Exception:
                logger.critical(f"Plugin failed to catch exception caused by {call.what}:", exc_info=True)

    async def __run_timer(self, client, plugin: LoadedPlugin, timer: Timer) -> None:
        """
        Run a timer which is due and save the state of its plugin afterwards
        :param client:
        :param plugin: the timer's plugin
        :param timer:
        :return:
        """

        try:
            async with self.__get_lock(plugin):
                # the timer may have been removed while we've been waiting for the lock
                if timer not in plugin.timers():
                    return

                try:
                    if await timer.trigger(client):
                        logger.debug(f"Timer {timer.name} triggered")
                        plugin.save_state()
                except Exception:
                    logger.critical(f"Plugin failed to catch exception caused by timer {timer.name}:", exc_info=True)
        finally:
            self.__running_timers.discard(timer.name)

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
            for call in plugin.room_upgrade_calls(old_room_id, new_room_id):
                async with self.__get_lock(plugin):
                    try:
                        notes += await call.run() or []
                    except Exception:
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

        if plugin not in self.config.plugins_denylist:
            return not self.config.plugins_allowlist or plugin in self.config.plugins_allowlist

    async def load_plugin_data(self):
        """Read the plugins' data, plugins whose data can't be read are unloaded"""

        for plugin in list(self.__plugins.values()):
            try:
                await plugin.load_data()
            except DataLoadError as err:
                logger.error(f"Unloading plugin {plugin.name}: {err}")
                del self.__plugins[plugin.name]

    async def load_plugin_state(self):
        """
        Load the plugin state (dynamic commands, dynamic hooks, timers)
        :return:
        """

        for plugin in self.__plugins.values():
            plugin.load_state()

    def get_plugins(self) -> dict[str, Any]:
        """
        :return: the loaded plugins by name, as plugins of the old interface know them (core.plugin.Plugin, or
                 core.compat.legacy.PluginView for plugins of the new interface)
        """

        return {name: plugin.view for name, plugin in self.__plugins.items()}

    def get_plugin_by_name(self, name: str) -> Any | None:
        """Try to find a plugin by the name provided and return it, see get_plugins()"""

        plugin: LoadedPlugin | None = self.__plugins.get(name)
        return plugin.view if plugin else None

    def __commands(self) -> dict[str, tuple[LoadedPlugin, CommandInfo]]:
        """
        :return: the commands of all plugins, by name, with their plugins
        """

        return {name: (plugin, command) for plugin in self.__plugins.values() for name, command in plugin.commands().items()}

    async def run_command(self, line: str, message: Message, origin: Origin) -> int:
        """
        Start a command
        :param line: the command line, without the prefix
        :param message: the message containing it
        :param origin: matrix-nio's room and event of the message
        :return:    0 if command was found and started
                    1 if command was not found (or not valid for room)
                    2 if command was found, but required power_level was not met
        """

        logger.debug(f"Running Command {line} with args {line.split()[1:]}")

        commands: dict[str, tuple[LoadedPlugin, CommandInfo]] = self.__commands()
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
        if not command.is_offered_in(message.room_id):
            return 1
        if command.power_level is None:
            logger.error(f"Not running {run_command}: plugin {plugin.name} has no power level for it, its configuration may lack it.")
            return 2

        # check if the user's power_level matches the command's requirement
        user_level: int = origin.room.power_levels.get_user_level(message.sender)
        if user_level < command.power_level:
            # the user may be a creator of the room, which may require a request to the server to find out
            user_level = await get_user_level(self.__client, origin.room, message.sender)

        if user_level >= command.power_level:
            self.__start_task(self.__run_locked(plugin, plugin.command_call(run_command, line, message, origin)))
            return 0
        else:
            await send_text_to_room(
                self.__client,
                message.room_id,
                f"Required power level for command {line} not met",
            )
            return 2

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
        if sender != self.__client.user_id:
            self.__latest_messages[room_id] = event_id
        for plugin in self.__plugins.values():
            plugin.count_message(room_id, event_id)

    async def run_hooks(self, event: Message | Reaction, origin: Origin):
        """
        Run the plugins' handlers of a message without commands or a reaction
        :param event: the event
        :param origin: matrix-nio's room and event
        :return:
        """

        for plugin in self.__plugins.values():
            for call in plugin.event_calls(event, origin):
                self.__start_task(self.__run_locked(plugin, call))

    def run_replace_hooks(self, edit: Edit, origin: Origin, has_commands: bool):
        """
        Run the plugins' handlers of an edit, see the "m.replace"-hooks of Plugin.add_hook(). The edited message is requested
        first, to make sure that the edit is by its sender and to check its age, in the background, so that it doesn't delay
        the processing of further events. Hooks without event ids only receive edits of messages without a context, which
        they haven't handled, if the edited message has been the most recent one in the room when the edit arrived, not
        counting the bot's own. Which one that is isn't known for messages from before the bot's start.
        :param edit: the edit, by someone else than the bot
        :param origin: matrix-nio's room and event
        :param has_commands: whether the new content contains commands, which only hooks for specific event ids receive
        :return:
        """

        calls: list[tuple[LoadedPlugin, EditCall]] = [
            (plugin, call) for plugin in self.__plugins.values() for call in plugin.edit_calls(edit, origin, has_commands)
        ]
        if edit.replaces and calls:
            # before any further messages arrive
            latest: bool = self.__latest_messages.get(edit.room_id) == edit.replaces
            self.__start_task(self.__run_replace_hooks(edit, calls, latest))

    async def __run_replace_hooks(self, edit: Edit, calls: list[tuple[LoadedPlugin, EditCall]], latest: bool):
        """
        Check the edit against the edited message, then start the handlers for which the message isn't too old
        """

        response = await self.__client.room_get_event(edit.room_id, edit.replaces)
        if not isinstance(response, RoomGetEventResponse):
            logger.warning(f"Could not get {edit.replaces} in {edit.room_id} to check its edit {edit.id}: {response}")
            return
        # sender and timestamp aren't encrypted, the original doesn't have to be decrypted
        if response.event.sender != edit.sender:
            logger.info(f"Ignoring edit {edit.id} of {edit.replaces} in {edit.room_id}: {edit.sender} isn't the sender of the edited message")
            return
        age: float = time() - response.event.server_timestamp / 1000
        for plugin, call in calls:
            if age <= call.lifetime:
                self.__start_task(self.__run_locked(plugin, Call(call.what, functools.partial(call.run, latest))))

    async def run_buttons(self, reaction: Reaction, origin: Origin):
        """
        Run the method of the button clicked by a reaction, if the reaction is one, see Plugin.add_buttons()
        :param reaction: the reaction
        :param origin: matrix-nio's room and event
        :return:
        """

        for plugin in self.__plugins.values():
            if button := plugin.button_call(reaction, origin):
                self.__start_task(self.__click_button(plugin, reaction, button))

    async def __click_button(self, plugin: LoadedPlugin, reaction: Reaction, button: ButtonCall):
        """
        Call a button's method, then remove the user's reaction, if the button wants that and the bot may redact it
        """

        await self.__run_locked(plugin, button)
        if not button.remove_clicks or time() - self.__no_redactions.get(reaction.room_id, 0) < NO_REDACTIONS_RETRY_SECONDS:
            return
        # the homeserver decides whether the bot may redact the click: matrix-nio's copy of the room's power levels may
        # be outdated
        response = await redact_event(self.__client, reaction.room_id, reaction.id, log_forbidden=False)
        if getattr(response, "status_code", None) == "M_FORBIDDEN":
            self.__no_redactions[reaction.room_id] = time()
            logger.info(
                f"Not allowed to remove clicks on buttons in {reaction.room_id}, not trying again for {NO_REDACTIONS_RETRY_SECONDS // 60} minutes: "
                f"{getattr(response, 'message', response)}"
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

            for plugin in self.__plugins.values():
                plugin.expire()

            # check all timers for execution
            for plugin in self.__plugins.values():
                for timer in plugin.timers():
                    if timer.name not in self.__running_timers:
                        try:
                            if await timer.should_trigger():
                                self.__running_timers.add(timer.name)
                                self.__start_task(self.__run_timer(client, plugin, timer))
                        except Exception:
                            logger.critical(f"Could not check timer {timer.name}:", exc_info=True)

            return time()
        else:
            return timestamp
