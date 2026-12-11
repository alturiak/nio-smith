import asyncio
import copy

from nio import UnknownEvent, RoomMessageText, RoomMessageNotice, AsyncClient, ReactionEvent, RoomGetEventResponse

from core.chat_functions import get_replaced_event_id, is_replacement, redact_event, send_text_to_room
from core.plugin import Plugin, PluginButton, PluginCommand, PluginHook
from core.smith_host import SmithPlugin
import smith
from core.timer import Timer
from core import roommap
from core.config import Config
from core.powerlevels import get_user_level
from sys import modules
from re import match
from time import time
import operator
from typing import Any
from collections.abc import Callable, Coroutine
import glob
from os.path import basename, isdir
import importlib
from core import fuzzy
import logging
import traceback

logger = logging.getLogger(__name__)

# how long the bot doesn't try to remove the clicks on buttons in a room after it wasn't allowed to
NO_REDACTIONS_RETRY_SECONDS = 3600


class PluginLoader:
    def __init__(self, config: Config, client: AsyncClient, plugins_dir: str = "plugins"):
        """
        Handles importing and running plugins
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
        # one lock per plugin module, see __run_locked()
        self.__plugin_locks: dict[str, asyncio.Lock] = {}
        # names of timers which have been started and are not done yet
        self.__running_timers: set[str] = set()
        # import all plugins
        module_all = glob.glob(f"{plugins_dir}/*")
        module_all.sort()
        module_dirs: list[str] = [basename(d) for d in module_all if isdir(d) and not d.endswith("__pycache__")]

        if self.config.plugins_allowlist:
            logger.info(f"Plugin allowlist: {self.config.plugins_allowlist}")
        if self.config.plugins_denylist:
            logger.info(f"Plugin denylist: {self.config.plugins_denylist}")

        for module in module_dirs:
            if self.is_allowed_plugin(module):
                try:
                    globals()[module] = importlib.import_module(f"plugins.{module}.{module}")
                except ModuleNotFoundError as err:
                    # usually an optional requirement of the plugin that isn't installed
                    logger.warning(f"Skipping plugin {module}, module {err.name} is missing. Its requirements are listed in plugins/{module}/requirements.txt.")
                except KeyError:
                    logger.error(f"Error importing {module} due to missing configuration items. Skipping.")
                except Exception:
                    logger.error(f"Error importing {module} due to the following error: {traceback.format_exc(limit=1)}.\nSkipping.")
            else:
                logger.info(f"Skipping plugin {module} as it hasn't been allowed by configuration.")

        # get all loaded plugins from sys.modules and make them available as plugin_list
        self.__plugin_list: dict[str, Plugin] = {}

        for key in list(modules.keys()):
            if match(r"^plugins\.\w*(\.\w*)?", key):
                if hasattr(modules[key], "plugin") and isinstance(modules[key].plugin, Plugin):
                    self.__plugin_list[modules[key].plugin.name] = modules[key].plugin
                elif hasattr(modules[key], "plugin") and isinstance(modules[key].plugin, smith.Plugin):
                    try:
                        self.__plugin_list[modules[key].plugin.name] = SmithPlugin(modules[key].plugin, client, self.config.command_prefix)
                    except smith.ConfigError as err:
                        logger.error(f"Skipping plugin {modules[key].plugin.name}: {err}")

        for plugin in self.__plugin_list.values():
            """Set the bot's client instance"""
            plugin._set_client(client)
            plugin.command_prefix = self.config.command_prefix

            """Display details about the loaded plugins, this does nothing else"""
            logger.info(f"Loaded plugin {plugin.name}:")
            if plugin._get_commands() != {}:
                logger.info(f"  Commands: {', '.join([*plugin._get_commands().keys()])}")
            if plugin._get_hooks() != {}:
                logger.info(f"  Hooks:    {', '.join([*plugin._get_hooks().keys()])}")
            if plugin._get_timers():
                timers: list[str] = []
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

    def get_restricted_power_levels(self, room_id: str) -> set[int]:
        """
        :param room_id: a room
        :return: the power levels required by commands which are restricted to rooms including the given one, empty if there
                 are no such commands
        """

        # the level may be None if it's missing in a plugin's configuration, which isn't a level the upgrade could grant
        return {command.power_level or 0 for command in self.get_commands().values() if command.room_id and room_id in command.room_id}

    def apply_room_map(self):
        """
        Apply all known room upgrades to commands and hooks, e.g. to those loaded from the plugins' state
        :return:
        """

        for plugin in self.get_plugins().values():
            room_ids: set[str] = set(plugin.rooms)
            for command in plugin.commands.values():
                room_ids.update(command.room_id or [])
            for hooks in plugin.hooks.values():
                for hook in hooks:
                    room_ids.update(hook.room_id_list or [])
            for room_id in room_ids:
                if roommap.resolve(room_id) != room_id:
                    plugin._migrate_room(room_id, roommap.resolve(room_id))

    async def migrate_room(self, old_room_id: str, new_room_id: str) -> list[str]:
        """
        Move everything the plugins have tied to a room to another one
        :param old_room_id: the replaced room
        :param new_room_id: its replacement
        :return: messages about things which have to be checked manually
        """

        notes: list[str] = []
        for plugin in self.get_plugins().values():
            plugin._migrate_room(old_room_id, new_room_id)
            for handler in plugin.room_upgrade_handlers:
                async with self.__get_lock(handler):
                    try:
                        notes += await handler(plugin.client, old_room_id, new_room_id) or []
                    except Exception:
                        logger.critical(f"Plugin {plugin.name} failed to move its data from {old_room_id} to {new_room_id}:")
                        traceback.print_exc()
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
        for plugin in self.get_plugins().values():
            if isinstance(plugin.configuration, dict):
                for key, value in plugin.configuration.items():
                    references += [(f"`{plugin.config_items_filename}`, `{key}`", old_room_id) for old_room_id in sorted(find(value))]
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

        for plugin in self.__plugin_list.values():
            plugin.plugin_data = await plugin._load_data_from_file()

    async def load_plugin_state(self):
        """
        Load the plugin state (dynamic commands, dynamic hooks, timers)
        :return:
        """

        for plugin in self.get_plugins().values():
            plugin._load_state()

    def get_plugins(self) -> dict[str, Plugin]:

        return self.__plugin_list

    def get_plugin_by_name(self, name: str) -> Plugin | None:
        """Try to find a plugin by the name provided and return it"""

        try:
            return self.get_plugins()[name]
        except KeyError:
            return None

    def get_hooks(self) -> dict[str, list[PluginHook]]:
        """
        Get all hooks currently registered by all plugins
        :return: Dict of event_type and list of PluginHooks for the event_type
        """

        all_plugin_hooks: dict[str, list[PluginHook]] = {}
        plugin: Plugin

        for plugin in self.get_plugins().values():
            for event_type, current_plugin_hooks in plugin._get_hooks().items():
                if event_type in all_plugin_hooks.keys():
                    for plugin_hook in current_plugin_hooks:
                        all_plugin_hooks[event_type].append(plugin_hook)
                else:
                    all_plugin_hooks[event_type] = copy.deepcopy(current_plugin_hooks)

        return all_plugin_hooks

    def get_commands(self) -> dict[str, PluginCommand]:
        """
        Get all commands curently registered by all plugins
        :return: Dict of command-string and the corresponding PluginCommand
        """

        plugin_commands: dict[str, PluginCommand] = {}
        plugin: Plugin

        for plugin in self.get_plugins().values():
            plugin_commands.update(plugin._get_commands())

        return plugin_commands

    def get_timers(self) -> list[Timer]:
        """
        Return a list of all active timers of all plugins
        :return:
        """

        all_plugin_timers: list[Timer] = []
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

        # Command not found, try fuzzy matching, if available
        elif fuzzy.AVAILABLE:
            ratios: dict[str, int] = {}
            for key in self.get_commands().keys():
                if (score := fuzzy.ratio(command_start, key)) > 60:
                    ratios[key] = score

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

    def count_message(self, room_id: str, event: RoomMessageText | RoomMessageNotice):
        """
        Count a new message or notice towards the plugins' hooks expiring after a number of messages, see Plugin.add_hook().
        Edits don't count. Also remember the most recent message of each room that isn't the bot's own
        :param room_id: the room the message has been posted to
        :param event: the message or notice, by anyone including the bot
        :return:
        """

        if is_replacement(event):
            return
        if event.sender != self.__client.user_id:
            self.__latest_messages[room_id] = event.event_id
        for plugin in self.get_plugins().values():
            plugin._count_message(room_id, event.event_id)

    async def run_hooks(self, client, event_type: str, room, event: UnknownEvent | RoomMessageText):
        """
        Run all applicable hooks for the event_type
        :param client:
        :param event_type:
        :param room:
        :param event:
        :return:
        """

        if event_type in self.get_hooks().keys():

            plugin_hooks: list[PluginHook] = self.get_hooks()[event_type]
            plugin_hook: PluginHook

            for plugin_hook in plugin_hooks:
                if (not plugin_hook.room_id_list or room.room_id in plugin_hook.room_id_list) and (
                    not plugin_hook.event_ids
                    or ((event_id := event.source["content"]["m.relates_to"]["event_id"]) in plugin_hook.event_ids and not plugin_hook.is_expired(event_id))
                ):
                    # plugin_hook is valid for room of the current event and
                    # event relates to a specified event_id, which hasn't expired

                    self.__start_task(
                        self.__run_locked(
                            plugin_hook.method,
                            (client, room.room_id, event),
                            f"Plugin failed to catch exception caused by hook {plugin_hook.method} on {room} for {event}:",
                        )
                    )

    def run_replace_hooks(self, client: AsyncClient, room, event: RoomMessageText, has_commands: bool):
        """
        Run the "m.replace"-hooks applicable to an edit, see Plugin.add_hook(). The edited message is requested first, to make
        sure that the edit is by its sender and to check its age, in the background, so that it doesn't delay the processing
        of further events. Hooks without event ids only receive edits of messages without a context, which they haven't
        handled, if the edited message has been the most recent one in the room when the edit arrived, not counting the
        bot's own. Which one that is isn't known for messages from before the bot's start.
        :param client:
        :param room: the room of the edit
        :param event: the edit, by someone else than the bot
        :param has_commands: whether the new content contains commands, which only hooks for specific event ids receive
        :return:
        """

        original_id: str | None = get_replaced_event_id(event)
        hooks: list[tuple[Plugin, PluginHook]] = [
            (plugin, hook)
            for plugin in self.get_plugins().values()
            for hook in plugin.hooks.get("m.replace", [])
            if (not hook.room_id_list or room.room_id in hook.room_id_list)
            and ((original_id in hook.event_ids and not hook.is_expired(original_id)) if hook.event_ids else not has_commands)
        ]
        if original_id and hooks:
            # before any further messages arrive
            latest: bool = self.__latest_messages.get(room.room_id) == original_id
            self.__start_task(self.__run_replace_hooks(client, room.room_id, event, original_id, hooks, latest))

    async def __run_replace_hooks(
        self, client: AsyncClient, room_id: str, event: RoomMessageText, original_id: str, hooks: list[tuple[Plugin, PluginHook]], latest: bool
    ):
        """
        Check the edit against the edited message, then start the hooks for which the message isn't too old
        """

        response = await client.room_get_event(room_id, original_id)
        if not isinstance(response, RoomGetEventResponse):
            logger.warning(f"Could not get {original_id} in {room_id} to check its edit {event.event_id}: {response}")
            return
        # sender and timestamp aren't encrypted, the original doesn't have to be decrypted
        if response.event.sender != event.sender:
            logger.info(f"Ignoring edit {event.event_id} of {original_id} in {room_id}: {event.sender} isn't the sender of the edited message")
            return
        age: float = time() - response.event.server_timestamp / 1000
        for plugin, hook in hooks:
            if age <= hook.lifetime():
                self.__start_task(self.__run_replace_hook(client, room_id, event, original_id, plugin, hook, latest))

    async def __run_replace_hook(
        self, client: AsyncClient, room_id: str, event: RoomMessageText, original_id: str, plugin: Plugin, hook: PluginHook, latest: bool
    ):
        """
        Call the method of an "m.replace"-hook with the context stored for the edited message, see Plugin.set_hook_context()
        """

        async with self.__get_lock(hook.method):
            # the hook may have been removed while waiting for the lock, and the context changed, e.g. by the hook handling
            # the original message
            if hook not in plugin.hooks.get("m.replace", []):
                return
            context: Any = hook.get_context(original_id)
            if not hook.event_ids and context is None and not latest:
                logger.debug(f"Not passing edit {event.event_id} to {hook.method}: {original_id} isn't the most recent message in {room_id}")
                return
            try:
                await hook.method(client, room_id, event, context)
            except Exception:
                logger.critical(f"Plugin failed to catch exception caused by hook {hook.method} on {room_id} for {event}:")
                traceback.print_exc()

    async def run_buttons(self, client: AsyncClient, room, event: ReactionEvent):
        """
        Run the method of the button clicked by a reaction, if the reaction is one, see Plugin.add_buttons()
        :param client:
        :param room: the room of the reaction
        :param event: the reaction
        :return:
        """

        for plugin in self.get_plugins().values():
            if button := plugin._get_button(room.room_id, event.reacts_to, event.key):
                self.__start_task(self.__click_button(client, room, event, button))

    async def __click_button(self, client: AsyncClient, room, event: ReactionEvent, button: PluginButton):
        """
        Call a button's method, then remove the user's reaction, if the button wants that and the bot may redact it
        """

        await self.__run_locked(
            button.method,
            (client, room.room_id, button.event_id, button.key, event.sender),
            f"Plugin failed to catch exception caused by button {button.key} of {button.event_id} in {room.room_id}:",
        )
        if not button.remove_clicks or time() - self.__no_redactions.get(room.room_id, 0) < NO_REDACTIONS_RETRY_SECONDS:
            return
        # the homeserver decides whether the bot may redact the click: matrix-nio's copy of the room's power levels may
        # be outdated
        response = await redact_event(client, room.room_id, event.event_id, log_forbidden=False)
        if getattr(response, "status_code", None) == "M_FORBIDDEN":
            self.__no_redactions[room.room_id] = time()
            logger.info(
                f"Not allowed to remove clicks on buttons in {room.room_id}, not trying again for {NO_REDACTIONS_RETRY_SECONDS // 60} minutes: "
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

            timer: Timer

            for plugin in self.get_plugins().values():
                plugin._expire_hooks()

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
