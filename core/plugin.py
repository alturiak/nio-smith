import asyncio
import io
import os.path
from os import remove, path
import shutil
from typing import Any
from collections.abc import Awaitable, Callable, Hashable
import datetime
import math
import time

import requests
import yaml
from core import membership, paths, roommap
from core.chat_functions import (
    send_text_to_room,
    send_reaction,
    redact_event,
    send_replace,
    send_image,
    expandable_body,
)
from asyncio import sleep
import logging
from nio import (
    AsyncClient,
    JoinedMembersResponse,
    RoomMember,
    RoomSendResponse,
    RoomSendError,
    RoomRedactResponse,
    MatrixRoom,
)
from core.powerlevels import get_user_level
from core.timer import Timer
from core import fuzzy
import copy
import jsonpickle
from PIL import Image

logger = logging.getLogger(__name__)

# how old messages may be at most for "m.replace"-hooks to handle their edits, unless the hook sets another lifetime
DEFAULT_REPLACE_LIFETIME: datetime.timedelta = datetime.timedelta(minutes=60)


def write_file_atomically(filename: str, content: str):
    """
    Replace the content of a file in one step, so that an interrupted write can't leave a partial file behind
    :param filename: the file to write
    :param content: the new content of the file
    :return:
    """

    target: str = os.path.realpath(filename)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temp_filename: str = f"{target}.tmp"
    with open(temp_filename, "w") as file:
        file.write(content)
        file.flush()
        os.fsync(file.fileno())
    if os.path.isfile(target):
        shutil.copymode(target, temp_filename)
    os.replace(temp_filename, target)


def preserve_damaged_file(filename: str):
    """
    Keep a copy of a file that could not be read, as it will be overwritten by the next write
    :param filename: the unreadable file
    :return:
    """

    copy_filename: str = f"{filename}.damaged.{datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    try:
        shutil.copy2(filename, copy_filename)
        logger.critical(f"A copy of the unreadable file {filename} has been saved as {copy_filename}")
    except OSError as err:
        logger.critical(f"Could not save a copy of the unreadable file {filename}: {err}")


class Plugin:
    def __init__(self, name: str, category: str, description: str):
        """
        commands (list[tuple]): list of commands in the form of (trigger: str, method: str, helptext: str)

        """
        self.category: str = category
        self.name: str = name
        self.description: str = description
        self.commands: dict[str, PluginCommand] = {}
        self.help_texts: dict[str, str] = {}
        self.hooks: dict[str, list[PluginHook]] = {}
        self.timers: list[Timer] = []
        # buttons offered on events, by event_id and reaction key, see add_buttons()
        self.buttons: dict[str, dict[str, PluginButton]] = {}
        self.room_upgrade_handlers: list[Callable] = []
        self.rooms: list[str] = []
        # called when commands are added or removed, set by the plugin loader to update its index of commands
        self._on_change: Callable[[], None] = lambda: None
        self.client: AsyncClient | None = None
        # the bot's command prefix, e.g. for hints about commands in messages. Set when the plugins have been loaded, so not
        # yet available while the plugin is being set up
        self.command_prefix: str = "!"
        # the plugin's files, in the configuration and data folders (core/paths.py)
        self.basepath: str = paths.plugin_data(self.name, self.name)

        self.plugin_dataj_filename: str = f"{self.basepath}.json"
        self.plugin_state_filename: str = f"{self.basepath}_state.json"
        self.config_items_filename: str = paths.plugin_config(self.name)

        self.plugin_data: dict[str, Any] = {}
        self.config_items: dict[str, Any] = {}
        self.configuration: dict[Hashable, Any] | list | None = self.__load_config()
        # only the names of the items, their values may be secrets like API keys
        logger.debug(f"{self.name}: Configuration loaded from file: {list(self.configuration or [])}")

        self.add_config("doc_url", is_required=False)
        self.doc_url: str = self.read_config("doc_url")

    def _is_valid_for_room(self, room_id: str) -> bool:
        """
        Determine if at least one of the plugin's commands is allowed to be used in the given room
        :param room_id: room_id to check for
        :return:    True, if the plugin is allowed for the room
                    False, otherwise
        """

        if not self.rooms:
            return True
        else:
            command: PluginCommand
            for command in self.commands.values():
                if not command.room_id or command.room_id and room_id in command.room_id:
                    return True
            return False

    def add_command(self, command: str, method: Callable, help_text: str, room_id: list[str] = None, power_level: int = 0, command_type: str = "static"):
        """
        Adds a new command
        :param command: the actual name of the command, e.g. !help
        :param method: the method to be called when the command is received
        :param help_text: the command's helptext, e.g. as displayed by !help
        :param power_level: an optional matrix room power_level needed for users to be able to execute the command (defaults to 0, all users may execute the command)
        :param room_id: an optional room_id-list the command will be added on (defaults to none, command will be active on all rooms)
        :param command_type: the optional type of the command, currently "static" (default) or "dynamic"
        :return:
        """

        plugin_command = PluginCommand(command, method, help_text, power_level=power_level, room_id=room_id, command_type=command_type)
        if command not in self.commands.keys():
            self.commands[command] = plugin_command
            self.help_texts[command] = help_text
            # Add rooms from command to the rooms the plugin is valid for
            if room_id:
                for room in room_id:
                    if room not in self.rooms:
                        self.rooms.append(room)
            logger.debug(f"Added command {command} to rooms {room_id}")
            self._on_change()

            if command_type == "dynamic":
                self._save_state()
        else:
            logger.error(f"Error adding command {command} - command already exists")

    def del_command(self, command: str) -> bool:
        """
        Removes an active command if it's of type dynamic
        :param command: the actual name of the command
        :return:    True, if the command has been found and removed,
                    False, otherwise
        """

        command: str
        if command in self.commands.keys():
            if self.commands.get(command).command_type == "dynamic":
                del self.commands[command]
                self._on_change()
                self._save_state()
                return True
            else:
                logger.warning(f"Plugin {self.name} tried to remove static command {command}.")

        else:
            return False

    def _get_commands(self):
        """
        Extract called methods from commands

        :return:
        dict: {command: method}
        """

        return self.commands

    def add_hook(
        self,
        event_type: str,
        method: Callable,
        room_id_list: list[str] | None = None,
        event_ids: list[str] | None = None,
        hook_type: str = "static",
        expires_after: datetime.timedelta | None = None,
        expires_after_messages: int | None = None,
    ):
        """
        Hook into events defined by event_type with `method`. If the method is hooked into event_type already, the given rooms
        and event ids are added to the existing hook. A restriction the existing hook doesn't have isn't added, and an
        existing one isn't lifted: remove the hook first for that, see del_hook()
        :param event_type: event-type to hook into, currently "m.reaction", "m.room.message" and "m.replace": edits of
                           messages, by their sender, which are passed to the method as
                           (client, room_id, edit, context), see set_hook_context() for the context and get_new_content()
                           and get_replaced_event_id() of core.chat_functions for the edit. Edits of messages older than
                           expires_after, by default DEFAULT_REPLACE_LIFETIME, are ignored. Like "m.room.message"-hooks,
                           hooks without event ids don't receive edits to messages containing commands, nor edits of
                           messages they haven't stored a context for, unless it's the room's most recent message
        :param method: method to be called when an event is received
        :param room_id_list: optional list of room_ids the hook is active on
        :param event_ids: optional list of event-ids, the hook is applicable for: reactions to these events, or their edits
        :param hook_type: the optional type of the hook, currently "static" (default) or "dynamic"
        :param expires_after: optional time after which the given event_ids are removed from the hook again, and the hook with
                              the last of them. Only for dynamic hooks with event_ids. Adding an event id again replaces its
                              expiration, without expires_after it doesn't expire anymore. For "m.replace"-hooks, the age of
                              messages up to which their edits are handled, DEFAULT_REPLACE_LIFETIME if not given, which is
                              also when the event ids of dynamic hooks expire
        :param expires_after_messages: optional number of new messages or notices posted to the rooms in room_id_list, by anyone
                                       including the bot, after which the given event_ids are removed from the hook again, like
                                       with expires_after. Edits and the given events themselves don't count. Only for dynamic
                                       hooks with event_ids and room_id_list, combinable with expires_after: whichever comes first
        :return:
        """

        max_age: float | None = None
        if event_type == "m.replace":
            if expires_after is None:
                expires_after = DEFAULT_REPLACE_LIFETIME
            max_age = expires_after.total_seconds()
            if not event_ids or hook_type != "dynamic":
                # the age of the edited messages is checked anyway, only the event ids of dynamic hooks expire
                expires_after = None
        if (expires_after is not None or expires_after_messages is not None) and (not event_ids or hook_type != "dynamic"):
            logger.warning(f"Plugin {self.name} tried to add an expiring hook for {event_type} that isn't dynamic or has no event ids, it won't expire.")
            expires_after = expires_after_messages = None
        if expires_after_messages is not None and not room_id_list:
            logger.warning(
                f"Plugin {self.name} tried to add a hook for {event_type} expiring after messages without rooms to count them in, it won't expire by messages."
            )
            expires_after_messages = None

        hooks: list[PluginHook] = self.hooks.setdefault(event_type, [])
        hook: PluginHook | None = next((hook for hook in hooks if hook.method == method), None)
        if hook is None:
            # copies, as rooms and event ids may be added or removed later
            hook = PluginHook(event_type, method, room_id_list=copy.deepcopy(room_id_list), event_ids=copy.deepcopy(event_ids), hook_type=hook_type)
            hook.set_expiry(event_ids or [], expires_after, expires_after_messages, room_id_list)
            hook.max_age = max_age
            hooks.append(hook)

        else:
            # without rooms or event ids, the hook is valid for all of them already
            new_rooms: list[str] = [x for x in room_id_list or [] if x not in hook.room_id_list] if hook.room_id_list else []
            new_event_ids: list[str] = [x for x in event_ids or [] if x not in hook.event_ids] if hook.event_ids else []
            # an expiration of event ids the hook isn't restricted to has no meaning
            expiry_changed: bool = hook.set_expiry(event_ids or [], expires_after, expires_after_messages, room_id_list) if hook.event_ids else False
            if max_age is not None and hook.max_age != max_age:
                hook.max_age = max_age
                expiry_changed = True
            if not new_rooms and not new_event_ids and not expiry_changed:
                return
            if new_rooms:
                hook.room_id_list.extend(new_rooms)
            if new_event_ids:
                hook.event_ids.extend(new_event_ids)

        if hook_type == "dynamic":
            self._save_state()
        logger.debug(f"Added hook for event {event_type}, method {method} to rooms {room_id_list}")

    def _get_hooks(self):

        return self.hooks

    def del_hook(self, event_type: str, method: Callable, room_id_list: list[str] | None = None, event_ids: list[str] | None = None) -> bool:
        """
        Remove an active hook for the given event_type and method, or only some of its rooms or event ids. The hook is removed
        completely with the last of them
        :param event_type: event-type to hook into, currently "m.reaction", "m.room.message" and "m.replace"
        :param method: method to be called when an event is received
        :param room_id_list: list of room_ids to remove the hook from
        :param event_ids: list of event-ids to remove from the hook, its rooms stay as they are then
        :return:    True, if hook for given event_type and method has been found and removed
                    False, otherwise
        """

        if self.has_hook(event_type, method, room_id_list=room_id_list):
            # there actually is a matching hook

            hook_removed: bool = False
            hooks = self.hooks
            hook: PluginHook
            for hook in hooks.get(event_type):
                if hook.method == method:
                    # hook exists for same event_type and method, adjust rooms if required
                    if hook.hook_type == "dynamic":
                        if event_ids is not None:
                            if not hook.event_ids:
                                # hook is valid for all events, we can not remove specific ones
                                logger.error(f"Plugin {self.name} tried to remove event ids from a hook for all events - this is not possible")
                            elif remaining := [x for x in hook.event_ids if x not in event_ids]:
                                hook_removed = len(remaining) < len(hook.event_ids)
                                hook.event_ids = remaining
                                hook.set_expiry(event_ids)
                            else:
                                # completely remove the hook, without event ids it would be valid for all events
                                self.hooks[event_type].remove(hook)
                                hook_removed = True

                        elif not room_id_list or all(elem in room_id_list for elem in hook.room_id_list):
                            # completely remove the hook as no rooms have been supplied or all room_ids of the hook are to be removed
                            self.hooks[event_type].remove(hook)
                            hook_removed = True
                        else:
                            if not hook.room_id_list:
                                # hook is valid for all rooms, we can not remove a specific room
                                logger.error(f"Plugin {self.name} tried to remove a global hook for a specific room - this is not possible")
                            else:
                                # hook is valid for specific rooms, remove the given rooms from the hook
                                for room_id in room_id_list:
                                    if room_id in hook.room_id_list:
                                        hook.room_id_list.remove(room_id)

                                hook_removed = True

                    else:
                        logger.warning(f"Plugin {self.name} tried to remove static hook for {event_type}.")

            if hook_removed:
                self._save_state()
                logger.debug(f"Removed hook for event {event_type}, method {method}")
                return True

        else:
            return False

    def _expire_hooks(self) -> bool:
        """
        Remove expired event ids from the hooks, and hooks with their last event id: without any, they'd be valid for all events.
        Remove expired contexts, see set_hook_context()
        :return: True if anything has been removed, and the state saved
        """

        changed: bool = False
        for event_type, hooks in self.hooks.items():
            for hook in list(hooks):
                expiring: set[str] = set(hook.event_expiry or {}) | set(hook.event_messages or {})
                if expired := [event_id for event_id in expiring if hook.is_expired(event_id)]:
                    changed = True
                    hook.event_ids = [event_id for event_id in hook.event_ids if event_id not in expired]
                    hook.set_expiry(expired)
                    if not hook.event_ids:
                        hooks.remove(hook)
                    logger.debug(f"Removed expired event ids from hook for event {event_type}, method {hook.method}")
                # also the contexts of the event ids removed above
                changed = hook.expire_contexts() or changed
        if changed:
            self._save_state()
        return changed

    def _count_message(self, room_id: str, event_id: str):
        """
        Count a new message or notice towards the hooks expiring after a number of messages, and remove the expired event ids
        :param room_id: the room the message has been posted to
        :param event_id: the message's event id
        :return:
        """

        changed: bool = False
        for hooks in self.hooks.values():
            for hook in hooks:
                changed = hook.count_message(room_id, event_id) or changed
        if changed and not self._expire_hooks():
            self._save_state()

    def has_hook(self, event_type: str, method: Callable, room_id_list: list[str] | None = None, event_ids: list[str] | None = None) -> bool:
        """
        Check a hook exists for a given event_type, method and ALL given room_ids and event_ids
        :param event_type: event-type to hook into, currently "m.reaction", "m.room.message" and "m.replace"
        :param method: method to be called when an event is received
        :param room_id_list: list of room_ids the hook has to be valid for
        :param event_ids: list of event-ids the hook has to be valid for
        :return:    True, if there is such a hook
                    False, otherwise
        """

        plugin_hooks = self._get_hooks()
        plugin_hook: PluginHook

        if event_type in plugin_hooks.keys():
            for plugin_hook in plugin_hooks.get(event_type):
                if plugin_hook.method == method:
                    # found matching method, check event ids. Without any, the hook is valid for all events
                    if event_ids and plugin_hook.event_ids and not all(elem in plugin_hook.event_ids for elem in event_ids):
                        return False
                    # check rooms
                    if not plugin_hook.room_id_list:
                        # hook is valid for all rooms, we don't need to check supplied rooms
                        return True
                    else:
                        # hook has specified rooms, check if all of given room_id_list are contained
                        if not room_id_list or all(elem in plugin_hook.room_id_list for elem in room_id_list):
                            return True
                        else:
                            # hook is not valid for all given room-ids
                            return False
        else:
            return False

    def set_hook_context(self, event_type: str, method: Callable, event_id: str, context: Any) -> bool:
        """
        Store data about an event for an "m.replace"-hook, which is passed to its method with each edit of the event, e.g. the
        id of the bot's answer to the message, to edit it along with the message. It is kept until the hook's lifetime
        (expires_after of add_hook()) has passed since it has been stored first, or until the event id is removed from the
        hook, the data of dynamic hooks across restarts.
        :param event_type: currently only "m.replace"
        :param method: the hook's method
        :param event_id: the event, e.g. an edited message
        :param context: the data, anything jsonpickle can store, None to remove it
        :return: True if it has been stored, False if there's no hook for the event
        """

        hook: PluginHook | None = next((hook for hook in self.hooks.get(event_type, []) if hook.method == method), None)
        if event_type != "m.replace" or hook is None or (hook.event_ids and event_id not in hook.event_ids):
            logger.warning(f"Plugin {self.name} tried to store a context for {event_id} without a matching {event_type}-hook for {method}.")
            return False
        hook.set_context(event_id, context)
        if hook.hook_type == "dynamic":
            self._save_state()
        return True

    def add_room_upgrade_handler(self, method: Callable):
        """
        Register a method which moves a plugin's data to a new room after a room upgrade. Commands, hooks and configuration
        values are handled by the bot already.
        :param method: async method(client, old_room_id, new_room_id), may return a list of messages about things which have
                        to be checked manually. It may be called again for the same rooms.
        :return:
        """

        self.room_upgrade_handlers.append(method)

    def _migrate_room(self, old_room_id: str, new_room_id: str):
        """
        Move the room restrictions of commands and hooks from one room to another
        :param old_room_id: the replaced room
        :param new_room_id: its replacement
        :return:
        """

        def replaced(room_ids: list[str]) -> list[str]:
            # the result contains at least the new room, it must never become empty as that would allow all rooms
            return list(dict.fromkeys(new_room_id if room_id == old_room_id else room_id for room_id in room_ids))

        changed: bool = False
        command: PluginCommand
        for command in self.commands.values():
            if command.room_id and old_room_id in command.room_id:
                command.room_id = replaced(command.room_id)
                changed = True

        hooks: list[PluginHook]
        for hooks in self.hooks.values():
            for hook in hooks:
                if hook.room_id_list and old_room_id in hook.room_id_list:
                    hook.room_id_list = replaced(hook.room_id_list)
                    changed = True

        if old_room_id in self.rooms:
            self.rooms = replaced(self.rooms)

        if changed:
            self._save_state()

    def add_timer(
        self,
        method: Callable,
        frequency: str | datetime.timedelta | None = None,
        timer_type: str = "static",
    ):
        """

        :param method: the method to be called when the timer trigger
        :param frequency: frequency in which the timer should trigger
                can be:
                - datetime.timedelta: to specify timeperiods between triggers or
                - str:
                    - "weekly": run once a week roughly at Monday, 00:00
                    - "daily": run once a day roughly at midnight
                    - "hourly": run once an hour roughly at :00
                - None: triggers about every thirty seconds
        :param timer_type:
        :return:
        """

        self.timers.append(
            Timer(
                f"{self.name}.{method.__name__}",
                method,
                frequency=frequency,
                timer_type=timer_type,
            )
        )
        if timer_type == "dynamic":
            self._save_state()

    def _get_timers(self) -> list[Timer]:

        return self.timers

    def has_timer_for_method(self, method: Callable) -> bool:
        """
        Check if timers exist for a given method
        :param method: Callable to check for
        :return:    True, if there are any timers for the given method
                    False, otherwise
        """

        timer: Timer
        timers = self._get_timers()
        for timer in timers:
            if timer.method == method:
                return True
        return False

    def del_timer(self, method: Callable) -> bool:
        """
        Remove an existing timer, if it is of timer_type dynamic
        :param method:
        :return:
        """

        timer: Timer
        timers = self._get_timers()
        for timer in timers:
            if timer.method == method:
                if timer.timer_type == "dynamic":
                    self._get_timers().remove(timer)
                    self._save_state()
                    return True
                else:
                    logger.warning(f"Plugin {self.name} tried to remove static timer {timer.name}.")

        return False

    async def store_data(self, name: str, data: Any) -> bool:
        """
        Store data in plugins/<pluginname>/<pluginname>.json
        :param name: Name of the data to store, used as a reference to retrieve it later
        :param data: data to be stored
        :return:    True, if data was successfully stored
                    False, if data could not be stored
        """

        if data != self.plugin_data.get(name):
            self.plugin_data[name] = data
            return await self.__save_data_to_file()
        else:
            return True

    async def read_data(self, name: str) -> Any:
        """
        Read data from self.plugin_data
        :param name: Name of the data to be retrieved
        :return: the previously stored data
        """

        if name in self.plugin_data:
            return copy.deepcopy(self.plugin_data[name])
        else:
            return None

    async def clear_data(self, name: str) -> bool:
        """
        Clear a specific field in self.plugin_data
        :param name: name of the field to be cleared
        :return:    True, if successfully cleared
                    False, if name not contained in self.plugin_data or data could not be saved to disk
        """

        if name in self.plugin_data:
            del self.plugin_data[name]
            return await self.__save_data_to_file()
        else:
            return False

    async def backup_data(self) -> bool:
        """
        Create a backup file of the data currently stored by the plugin. This is not executed automatically and needs to be called by the plugin,
        preferably before executing potentially destructive operations
        :return:    True, if backup file was created successfully
                    False, otherwise
        """

        if self.plugin_data != {}:
            return await self.__save_data_to_json_file(
                self.plugin_data,
                f"{self.plugin_dataj_filename}.bak.{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}",
            )
        else:
            return False

    async def _load_data_from_file(self) -> dict[str, Any]:
        """
        Load plugin_data from file
        :return: Data read from file to be loaded into self.plugin_data
        """

        filename: str = paths.existing(self.plugin_dataj_filename, self.name)
        if not os.path.isfile(filename):
            return {}

        try:
            with open(filename) as file:
                return jsonpickle.decode(file.read(), keys=False)
        except Exception as err:
            logger.critical(f"Could not load plugin_data for {self.name}: {err}")
            preserve_damaged_file(filename)
            return {}

    async def __save_data_to_json_file(self, data: dict[str, Any], filename: str):
        """
        Save data to a json file
        :param data: data to save
        :param filename: filename to save the data to
        :return:    True, if data stored successfully
                    False, otherwise
        """

        try:
            write_file_atomically(filename, jsonpickle.encode(data, keys=False))
            return True
        except Exception as err:
            logger.critical(f"Could not write plugin_data to {filename}: {err}")
            return False

    async def __save_data_to_file(self) -> bool:
        """
        Save modified plugin_data to disk
        :return:    True, if data stored successfully
                    False, otherwise
        """

        if self.plugin_data != {}:
            """there is actual data to save"""
            return await self.__save_data_to_json_file(self.plugin_data, self.plugin_dataj_filename)

        else:
            logger.debug("No data to save, remove datafiles")
            """no data to save, remove file"""
            if os.path.isfile(self.plugin_dataj_filename):
                try:
                    remove(self.plugin_dataj_filename)
                    return True
                except Exception as err:
                    logger.critical(f"Could not remove file {self.plugin_dataj_filename}: {err}")
                    return False

    async def __expandable_message_body(self, header: str, body: str) -> str:
        """
        Generate HTML-code for an expandable message body, used e.g. by
        - send_expandable_message
        - respond_expandable_message
        - send_expandable_notice
        - respond_expandable_notice
        :param header: the part of the message that is always displayed
        :param body: the part of the message that is only displayed after expanding it
        :return: expandable message
        """

        return expandable_body(header, body)

    async def send_message(
        self,
        client,
        room_id,
        message: str,
        expanded_message: str = "",
        delay: int = 0,
        markdown_convert: bool = True,
        link_previews: bool = True,
        mention_room: bool = False,
        msgtype: str = "",
        mention_users: bool = True,
    ) -> str | None:
        """
        Send a message to a room, usually utilized by plugins to respond to commands
        :param client: AsyncClient used to send the message
        :param room_id: room_id to send to message to
        :param message: the actual message
        :param expanded_message: an optional part of the message only visible after expanding the message (at least on Element Web)
        :param delay: optional delay with typing notification, 1..1000ms
        :param markdown_convert: optional flag if content should be converted to markdown, defaults to True
        :param link_previews: optional flag if clients may show previews of links in the message, defaults to True
        :param mention_room: optional flag if the message mentions the whole room ("@room"), notifying all its members.
                             Users linked in the message, e.g. with link_user(), are mentioned anyway, see mention_users.
        :param mention_users: optional flag if the users linked in the message, e.g. with link_user(), are mentioned,
                              defaults to True. Without, the links don't notify anyone.
        :param msgtype: optional custom message type instead of m.text, e.g. a chat effect like "nic.custom.confetti".
                        Clients which don't know it show the message as text.
        :return: the event_id of the sent message or None in case of an error
        """

        if delay > 0:
            if delay > 1000:
                delay = 1000

            await client.room_typing(room_id, timeout=delay)
            await sleep(float(delay / 1000))
            await client.room_typing(room_id, typing_state=False)

        if expanded_message:
            message = await self.__expandable_message_body(message, expanded_message)
        event_response: RoomSendResponse | RoomSendError = await send_text_to_room(
            client,
            room_id,
            message,
            notice=False,
            markdown_convert=markdown_convert,
            link_previews=link_previews,
            mention_room=mention_room,
            msgtype=msgtype,
            mention_users=mention_users,
        )

        if isinstance(event_response, RoomSendResponse):
            return event_response.event_id
        else:
            # not the message itself, it may contain confidential data
            logger.warning(f"Error sending a message to {room_id}: {event_response}")
            return None

    async def respond_message(
        self,
        command,
        message: str,
        expanded_message: str = "",
        delay: int = 0,
        markdown_convert: bool = True,
        link_previews: bool = True,
        mention_room: bool = False,
        mention_users: bool = True,
    ) -> str | None:
        """
        Simplified version of self.send_message() to reply to commands
        :param command: the command object passed by the message we're responding to
        :param message: the actual message
        :param expanded_message: an optional part of the message only visible after expanding the message (at least on Element Web)
        :param delay: optional delay with typing notification, 1..1000ms
        :param markdown_convert: optional flag if content should be converted to markdown, defaults to True
        :param link_previews: optional flag if clients may show previews of links in the message, defaults to True
        :param mention_room: optional flag if the message mentions the whole room ("@room"), notifying all its members.
                             Users linked in the message, e.g. with link_user(), are mentioned anyway, see mention_users.
        :param mention_users: optional flag if the users linked in the message, e.g. with link_user(), are mentioned,
                              defaults to True. Without, the links don't notify anyone.
        :return: the event_id of the sent message or None in case of an error
        """

        return await self.send_message(
            command.client,
            command.room.room_id,
            message,
            expanded_message=expanded_message,
            delay=delay,
            markdown_convert=markdown_convert,
            link_previews=link_previews,
            mention_room=mention_room,
            mention_users=mention_users,
        )

    async def send_notice(
        self,
        client,
        room_id: str,
        message: str,
        expanded_message: str = "",
        markdown_convert: bool = True,
        link_previews: bool = True,
        mention_room: bool = False,
        mention_users: bool = True,
    ) -> str | None:
        """
        Send a notice to a room, usually utilized by plugins to post errors, help texts or other messages not warranting pinging users
        :param client: AsyncClient used to send the message
        :param room_id: room_id to send to message to
        :param message: the actual message
        :param expanded_message: an optional part of the message only visible after expanding the message (at least on Element Web)
        :param markdown_convert: optional flag if content should be converted to markdown, defaults to True
        :param link_previews: optional flag if clients may show previews of links in the message, defaults to True
        :param mention_room: optional flag if the message mentions the whole room ("@room"), notifying all its members.
                             Users linked in the message, e.g. with link_user(), are mentioned anyway, see mention_users.
        :param mention_users: optional flag if the users linked in the message, e.g. with link_user(), are mentioned,
                              defaults to True. Without, the links don't notify anyone.
        :return: the event_id of the sent message or None in case of an error
        """

        if expanded_message:
            message = await self.__expandable_message_body(message, expanded_message)
        event_response: RoomSendResponse | RoomSendError = await send_text_to_room(
            client,
            room_id,
            message,
            notice=True,
            markdown_convert=markdown_convert,
            link_previews=link_previews,
            mention_room=mention_room,
            mention_users=mention_users,
        )

        if isinstance(event_response, RoomSendResponse):
            return event_response.event_id
        else:
            # not the message itself, it may contain confidential data
            logger.warning(f"Error sending a message to {room_id}: {event_response}")
            return None

    async def respond_notice(
        self,
        command,
        message: str,
        expanded_message: str = "",
        markdown_convert: bool = True,
        link_previews: bool = True,
        mention_room: bool = False,
        mention_users: bool = True,
    ) -> str | None:
        """
        Simplified version of self.send_notice() to reply to commands
        :param command: the command object passed by the message we're responding to
        :param message: the actual message
        :param expanded_message: an optional part of the message only visible after expanding the message (at least on Element Web)
        :param markdown_convert: optional flag if content should be converted to markdown, defaults to True
        :param link_previews: optional flag if clients may show previews of links in the message, defaults to True
        :param mention_room: optional flag if the message mentions the whole room ("@room"), notifying all its members.
                             Users linked in the message, e.g. with link_user(), are mentioned anyway, see mention_users.
        :param mention_users: optional flag if the users linked in the message, e.g. with link_user(), are mentioned,
                              defaults to True. Without, the links don't notify anyone.
        :return: the event_id of the sent message or None in case of an error
        """

        return await self.send_notice(
            command.client,
            command.room.room_id,
            message,
            expanded_message=expanded_message,
            markdown_convert=markdown_convert,
            link_previews=link_previews,
            mention_room=mention_room,
            mention_users=mention_users,
        )

    def is_ratelimited(self) -> bool:
        """
        Check whether the homeserver has recently rate-limited the bot's messages, e.g. to leave out optional edits: all further
        messages of the bot, including those of other plugins, are delayed then
        :return: True if a message, edit, reaction or redaction has been rate-limited within the last minute
        """

        return membership.is_ratelimited("send")

    async def replace_notice(
        self,
        client: AsyncClient,
        room_id: str,
        event_id: str,
        message: str,
        expanded_message: str = "",
        link_previews: bool = True,
        mention_room: bool = False,
        mention_users: bool = True,
    ) -> str | None:
        """
        Edits an event. send_replace() will check if the new content actually differs before really sending the replacement
        :param client: (nio.AsyncClient) The client to communicate to matrix with
        :param room_id: (str) room_id of the original event
        :param event_id: (str) event_id to edit
        :param message: (str) the new message
        :param expanded_message: an optional part of the message only visible after expanding the message (at least on Element Web)
        :param link_previews: optional flag if clients may show previews of links in the new message, defaults to True
        :param mention_room: optional flag if the new message mentions the whole room ("@room")
        :param mention_users: optional flag if the users linked in the new message are mentioned, defaults to True
        :return:    (str) the event-id of the new room-event, if the original event has been replaced or
                    None, if the event has not been edited
        """

        if expanded_message:
            message = await self.__expandable_message_body(message, expanded_message)
        return await send_replace(
            client, room_id, event_id, message, message_type="m.notice", link_previews=link_previews, mention_room=mention_room, mention_users=mention_users
        )

    async def update_notices(
        self,
        client: AsyncClient,
        room_id: str,
        notices: dict[str, str],
        keys: list[str],
        message: Callable[[str], Awaitable[str | None]],
        link_previews: bool = True,
    ) -> dict[str, str]:
        """
        Post one notice per key, e.g. per link in a message, and keep them in line with the keys when the message is edited,
        see the "m.replace"-hooks of add_hook(): notices of keys that are still there stay as they are, notices of keys that
        are gone are edited to show the new keys, and redacted if there are fewer new keys than before.
        :param client: (nio.AsyncClient) The client to communicate to matrix with
        :param room_id: the room of the notices
        :param notices: the notices posted so far, by key, empty for a new message
        :param keys: the current keys, in order, duplicates are ignored
        :param message: returns the notice (markdown) for a key, None if there's none, e.g. if a lookup has failed
        :param link_previews: optional flag if clients may show previews of links in the notices, defaults to True
        :return: the notices posted now, by key, e.g. to be stored with set_hook_context()
        """

        current: dict[str, str] = {}
        reusable: list[str] = [event_id for key, event_id in notices.items() if key not in keys]
        for key in dict.fromkeys(keys):
            if key in notices:
                current[key] = notices[key]
                continue
            text: str | None = await message(key)
            if text is None:
                continue
            if reusable:
                event_id: str = reusable.pop(0)
                await self.replace_notice(client, room_id, event_id, text, link_previews=link_previews)
                current[key] = event_id
            elif new_id := await self.send_notice(client, room_id, text, link_previews=link_previews):
                current[key] = new_id
        for event_id in reusable:
            await self.redact_message(client, room_id, event_id)
        return current

    async def send_reaction(self, client, room_id: str, event_id: str, reaction: str) -> str | None:
        """
        React to a specific event
        :param client: (nio.AsyncClient) The client to communicate to matrix with
        :param room_id: (str) room_id to send the reaction to (is this actually being used?)
        :param event_id: (str) event_id to react to
        :param reaction: (str) the reaction to send
        :return: the event_id of the reaction, or None if it couldn't be sent
        """

        return await send_reaction(client, room_id, event_id, reaction)

    async def add_buttons(self, client: AsyncClient, room_id: str, event_id: str, buttons: dict[str, Callable], remove_clicks: bool = True) -> bool:
        """
        Offer buttons on an event: the bot reacts to the event with each button's key, and when a user reacts with the same
        key in the same room, the button's method is called with (client, room_id, event_id, key, sender).
        Buttons are kept across restarts until they're removed with del_buttons(). Adding a key the event already has
        replaces its method, without reacting again.
        :param client: (nio.AsyncClient) The client to communicate to matrix with
        :param room_id: the room of the event, clicks in other rooms are ignored
        :param event_id: the event offering the buttons, usually one sent by the plugin
        :param buttons: the buttons' reaction keys, e.g. "⏸", and their methods
        :param remove_clicks: redact the users' reactions after calling the method, so that the button can be clicked again.
                              Needs a power level allowing to redact other users' events, see PluginLoader.run_buttons()
        :return: True if all reactions have been sent
        """

        ok: bool = True
        event_buttons: dict[str, PluginButton] = self.buttons.setdefault(event_id, {})
        for key, method in buttons.items():
            if key in event_buttons:
                event_buttons[key].method = method
                event_buttons[key].remove_clicks = remove_clicks
                continue
            reaction_id: str | None = await self.send_reaction(client, room_id, event_id, key)
            ok = ok and reaction_id is not None
            event_buttons[key] = PluginButton(room_id, event_id, key, method, reaction_id, remove_clicks)
        self._save_state()
        return ok

    async def del_buttons(self, client: AsyncClient, event_id: str, keys: list[str] | None = None):
        """
        Remove buttons from an event, redacting the bot's reactions offering them
        :param client: (nio.AsyncClient) The client to communicate to matrix with
        :param event_id: the event offering the buttons
        :param keys: the buttons to remove, all of the event's buttons if None
        :return:
        """

        event_buttons: dict[str, PluginButton] = self.buttons.get(event_id, {})
        for key in list(event_buttons) if keys is None else keys:
            if button := event_buttons.pop(key, None):
                if button.reaction_id:
                    await self.redact_message(client, button.room_id, button.reaction_id)
        if not event_buttons:
            self.buttons.pop(event_id, None)
        self._save_state()

    def get_buttons(self, event_id: str) -> list[str]:
        """
        :param event_id: an event
        :return: the keys of the buttons offered on the event
        """

        return list(self.buttons.get(event_id, {}))

    def _get_button(self, room_id: str, event_id: str, key: str) -> PluginButton | None:
        """
        :return: the button clicked by reacting with key to event_id in room_id, or None if there's none
        """

        button: PluginButton | None = self.buttons.get(event_id, {}).get(key)
        return button if button and button.room_id == room_id else None

    async def replace_message(
        self,
        client: AsyncClient,
        room_id: str,
        event_id: str,
        message: str,
        expanded_message: str = "",
        link_previews: bool = True,
        mention_room: bool = False,
        mention_users: bool = True,
    ) -> str | None:
        """
        Edits an event. send_replace() will check if the new content actualy differs before really sending the replacement
        :param client: (nio.AsyncClient) The client to communicate to matrix with
        :param room_id: (str) room_id of the original event
        :param event_id: (str) event_id to edit
        :param message: (str) the new message
        :param expanded_message: an optional part of the message only visible after expanding the message (at least on Element Web)
        :param link_previews: optional flag if clients may show previews of links in the new message, defaults to True
        :param mention_room: optional flag if the new message mentions the whole room ("@room")
        :param mention_users: optional flag if the users linked in the new message are mentioned, defaults to True
        :return:    (str) the event-id of the new room-event, if the original event has been replaced or
                    None, if the event has not been edited
        """

        if expanded_message:
            message = await self.__expandable_message_body(message, expanded_message)
        return await send_replace(
            client, room_id, event_id, message, message_type="m.text", link_previews=link_previews, mention_room=mention_room, mention_users=mention_users
        )

    async def redact_message(self, client: AsyncClient, room_id: str, event_id: str, reason: str = "") -> bool:
        """
        Redact an event, trying again if the homeserver rate-limits it
        :param client: (nio.AsyncClient) The client to communicate to matrix with
        :param room_id: (str) room_id to send the redaction to
        :param event_id: (str) event_id to redact
        :param reason: (str) optional reason for the redaction
        :return: True if the event has been redacted, failures are logged
        """

        return isinstance(await redact_event(client, room_id, event_id, reason), RoomRedactResponse)

    async def send_image(
        self, client: AsyncClient, room_id: str, image: Image.Image, caption: str = "", markdown_convert: bool = True, link_previews: bool = True
    ) -> str | None:
        """
        Posts an image to the given room
        :param client:
        :param room_id:
        :param image:
        :param caption: optional caption shown with the image, in markdown
        :param markdown_convert: optional flag if the caption should be converted from markdown, or is html already, defaults to True
        :param link_previews: optional flag if clients may show previews of links in the caption, defaults to True
        :return: the event_id of the sent image or None in case of an error
        """

        if image is not None:
            event_response: RoomSendResponse | RoomSendError | None = await send_image(
                client, room_id, image, caption=caption, markdown_convert=markdown_convert, link_previews=link_previews
            )

            if isinstance(event_response, RoomSendResponse):
                return event_response.event_id
            else:
                return None
        else:
            logger.warning(f"send_image called without valid image")
            return None

    async def is_user_in_room(
        self,
        client: AsyncClient,
        room_id: str,
        display_name: str,
        strictness: str = "loose",
        fuzziness: int = 75,
    ) -> RoomMember | None:
        """
        Try to determine if a diven displayname is currently a member of the room
        :param client: AsyncClient
        :param room_id: id of the room to check for a user
        :param display_name: displayname of the user
        :param strictness: how strict to match the nickname
                            strict: exact match
                            loose: case-insensitive match (default)
                            fuzzy: fuzzy matching, loose matching if fuzzywuzzy isn't installed
        :param fuzziness: if strictness == fuzzy, fuzziness determines the required percentage for a match
        :return:    RoomMember matching the displayname if found,
                    None otherwise
        """

        room_members: JoinedMembersResponse = await client.joined_members(room_id)
        room_member: RoomMember

        if strictness == "fuzzy" and not fuzzy.AVAILABLE:
            strictness = "loose"

        if strictness == "strict" or strictness == "loose":
            for room_member in room_members.members:

                if strictness == "strict":
                    if room_member.display_name == display_name:
                        return room_member

                else:
                    """loose matching"""
                    if room_member.display_name.lower() == display_name.lower():
                        return room_member
            else:
                return None

        else:
            """attempt fuzzy matching"""
            ratios: dict[int, RoomMember] = {}
            for room_member in room_members.members:
                score: int = 0
                if room_member.display_name and (score := fuzzy.ratio(display_name.lower(), room_member.display_name.lower())) >= fuzziness:
                    ratios[score] = room_member

            if ratios != {}:
                return ratios[max(ratios.keys())]
            else:
                return None

    async def is_user_id_in_room(self, client: AsyncClient, room_id: str, user_id: str) -> RoomMember | None:
        """
        Try to determine if a diven displayname is currently a member of the room
        :param client: AsyncClient
        :param room_id: id of the room to check for a user
        :param user_id: id of the user to check for
        :return:    RoomMember matching the user_id if found,
                    None otherwise
        """

        room_members: JoinedMembersResponse = await client.joined_members(room_id)
        room_member: RoomMember

        for room_member in room_members.members:
            if room_member.user_id == user_id:
                return room_member

        return None

    async def get_user_power_level(self, client: AsyncClient, room: MatrixRoom, user_id: str) -> int:
        """
        Get the power level of a user in a room. Use this instead of room.power_levels, which doesn't know about the
        creators of version 12 rooms.
        :param client:
        :param room:
        :param user_id:
        :return: the power level of the user
        """

        return await get_user_level(client, room, user_id)

    async def link_user(
        self,
        client: AsyncClient,
        room_id: str,
        display_name: str,
        strictness: str = "loose",
        fuzziness: int = 75,
    ) -> str:
        """
        Given a displayname and a command, returns a userlink
        :param client: AsyncClient
        :param room_id: id of the room
        :param display_name: displayname of the user
        :param strictness: how strict to match the nickname
                            strict: exact match
                            loose: case-insensitive match (default)
                            fuzzy: fuzzy matching, loose matching if fuzzywuzzy isn't installed
        :param fuzziness: if strictness == fuzzy, fuzziness determines the required percentage for a match
        :return:    string with the userlink-html-code if found,
                    given display_name otherwise
        """

        user: RoomMember
        if user := await self.is_user_in_room(client, room_id, display_name, strictness=strictness, fuzziness=fuzziness):
            return f'<a href="https://matrix.to/#/{user.user_id}">{user.display_name}</a>'
        else:
            return display_name

    async def link_user_by_id(self, client: AsyncClient, room_id: str, user_id: str) -> str:
        """
        Given a user_id, returns a userlink if the user has been found. Returns the unchanged user_id otherwise.
        :param client:
        :param room_id:
        :param user_id:
        :return:
        """

        user: RoomMember
        if user := await self.is_user_id_in_room(client, room_id, user_id):
            return f'<a href="https://matrix.to/#/{user.user_id}">{user.display_name}</a>'
        else:
            return user_id

    async def get_mx_user_id(
        self,
        client: AsyncClient,
        room_id: str,
        display_name: str,
        strictness="loose",
        fuzziness: int = 75,
    ) -> str | None:
        """
        Given a displayname and a command, returns a mx user id
        :param client:
        :param room_id:
        :param display_name: displayname of the user
        :param strictness: how strict to match the nickname
                            strict: exact match
                            loose: case-insensitive match (default)
                            fuzzy: fuzzy matching, loose matching if fuzzywuzzy isn't installed
        :param fuzziness: if strictness == fuzzy, fuzziness determines the required percentage for a match
        :return:    string with the user_id if found
                    None otherwise
        """

        user: RoomMember
        if user := await self.is_user_in_room(client, room_id, display_name, strictness=strictness, fuzziness=fuzziness):
            return user.user_id
        else:
            return None

    def add_config(self, config_item: str, default_value: Any = None, is_required: bool = False) -> bool:
        """
        Add a config value to be searched for in the plugin-specific configuration file upon loading, raise KeyError exception if required config_item can't be
        found
        :param config_item: the name of the configuration Item
        :param default_value: The value to use if the item is not specified in the configuration
        :param is_required: specify whether the configuration has to be present in the config-file for successful loading
        :return:    True, if the config_item is stored and not a duplicate
                    False, if the config_item already exists
        """

        if config_item in self.config_items.keys():
            logger.warning(f"{self.name}: Configuration item {config_item} has been defined already, new value not loaded.")
            return False
        else:
            # check for the value in configuration file and apply it if found
            if self.configuration and config_item in self.configuration.keys():
                logger.debug(f"{self.name}: add_config: Applying {config_item} from config-file.")
                self.config_items[config_item] = self.configuration.get(config_item)
            # otherwise, apply default
            elif default_value is not None:
                logger.debug(f"{self.name}: add_config: {config_item} not found, setting to default-value {default_value}")
                self.config_items[config_item] = default_value

            # if no value and no default, but item is not required, set it to None
            elif not is_required:
                logger.debug(f"{self.name}: add_config: {config_item} not found, no default and not required, setting to None.")
                self.config_items[config_item] = None

            # no value, no default, and item is required
            else:
                err_str: str = f"Required configuration item {config_item} for plugin {self.name} could not be found"
                logger.warning(err_str)
                raise KeyError(err_str)

        return True

    def read_config(self, config_item: str) -> Any:
        """
        Read and return a specific value from the configuration
        If the actual value hasn't been read from the configuration, return the default value
        :param config_item: the name of the configuration item to look for
        :return:    The value of the requested config_item
                    None, if the value could not be found or does not have a default value defined
        """

        try:
            # configuration files may still refer to rooms which have been upgraded
            return roommap.translate(copy.deepcopy(self.config_items[config_item]))
        except KeyError:
            return None

    def __load_config(self) -> dict[Hashable, Any] | list | None | None:
        """
        Load the plugins configuration from a .yaml-file. The filename needs to match the plugins name
        e.g. the configuration for sample has to be provided in sample.yaml
        :return:    result of yaml.safe_load, if the config file has been successfully read
                    None, if there was an error reading the configuration
        """

        filename: str = paths.existing(self.config_items_filename, self.name)
        if path.exists(filename):
            try:
                with open(filename) as file_stream:
                    return yaml.safe_load(file_stream.read())
            except OSError as err:
                logger.info(f"Error loading {filename}: {format(err)}")
                return None
        else:
            return None

    def _save_state(self) -> bool:
        """
        Save dynamic commands, dynamic hooks, all timers and buttons to state file
        :return:
        """

        dynamic_commands: dict[str, PluginCommand] = {}
        dynamic_hooks: dict[str, list[PluginHook]] = {}

        command: PluginCommand
        for name, command in self._get_commands().items():
            if command.command_type == "dynamic":
                dynamic_commands[name] = command

        hooks_list: list[PluginHook]
        for event_type, hooks_list in self._get_hooks().items():
            hook: PluginHook
            for hook in hooks_list:
                if hook.hook_type == "dynamic":
                    if event_type in dynamic_hooks.keys():
                        dynamic_hooks.get(event_type).append(hook)
                    else:
                        dynamic_hooks[event_type] = [hook]

        plugin_state: tuple[dict, dict, list, dict] = (
            dynamic_commands,
            dynamic_hooks,
            self._get_timers(),
            self.buttons,
        )

        if plugin_state != ({}, {}, [], {}):
            # we have an actual state to save
            try:
                write_file_atomically(self.plugin_state_filename, jsonpickle.encode(plugin_state, keys=False))
                return True
            except Exception as err:
                logger.critical(f"Could not write plugin_state to {self.plugin_state_filename}: {err}")
                return False
        else:
            # state is empty, remove file if it exists
            if os.path.isfile(self.plugin_state_filename):
                try:
                    remove(self.plugin_state_filename)
                    return True
                except Exception as err:
                    logger.critical(f"Could not remove file {self.plugin_state_filename}: {err}")
                    return False

    def _load_state(self):
        """
        Load dynamic commands, dynamic hooks, all timers and buttons from state file
        :return:
        """

        filename: str = paths.existing(self.plugin_state_filename, self.name)
        try:
            with open(filename) as file:
                json_data: str = file.read()
        except Exception as err:
            logger.debug(f"Could not load plugin_state from {filename}: {err}")
            return

        dynamic_commands: dict[str, PluginCommand]
        dynamic_hooks: dict[str, PluginHook]
        timers: list[Timer]
        buttons: dict[str, dict[str, PluginButton]] = {}
        try:
            state: tuple = jsonpickle.decode(json_data, keys=False)
            # state files of earlier versions have no buttons
            dynamic_commands, dynamic_hooks, timers = state[:3]
            if len(state) > 3:
                buttons = state[3]
        except Exception as err:
            logger.critical(f"Could not load plugin_state for {self.name}, starting without it: {err}")
            preserve_damaged_file(filename)
            return

        # add dynamic commands
        self.commands.update(dynamic_commands)
        self._on_change()

        # add dynamic hooks
        event: str
        hooks_list: list[PluginHook]
        for event, hooks_list in dynamic_hooks.items():
            if self.hooks.get(event):
                self._get_hooks()[event] += hooks_list
            else:
                self.hooks[event] = hooks_list

        self.buttons.update(buttons)

        # add last execution for static timers and all dynamic timers
        state_timer: Timer
        static_timer: Timer
        for state_timer in timers:
            for static_timer in self._get_timers():
                if static_timer.name == state_timer.name:
                    # update last execution from state, keep everything else
                    static_timer.last_execution = state_timer.last_execution
                    break

            else:
                # state_timer not found in static_timers, add if dynamic and its method still exists: jsonpickle restores a
                # method the plugin doesn't define anymore as None
                if state_timer.timer_type == "dynamic" and callable(state_timer.method):
                    self.timers.append(state_timer)
                elif state_timer.timer_type == "dynamic":
                    logger.warning(f"Dropping dynamic timer {state_timer.name} of plugin {self.name}: its method doesn't exist anymore")

    async def fetch_image_from_url(self, url: str) -> Image.Image | None:
        """
        Try to get an image from the given url
        :param url: a url to an image
        :return:    Image-Object if successfully retrieved,
                    None otherwise
        """

        try:
            response = await asyncio.to_thread(requests.get, url, timeout=30)
            response.raise_for_status()
            image_bytes = io.BytesIO(response.content)
            return Image.open(image_bytes)
        except Exception:
            return None

    async def get_rooms_for_server(self, client: AsyncClient, server_name: str) -> list[str]:
        """
        Get a list of rooms the bot shares with users of the given server
        :param client:
        :param server_name:
        :return:
        """

        room_list: dict[str, MatrixRoom] = client.rooms
        shared_rooms: list[str] = []

        room: MatrixRoom
        for room in room_list.values():
            user_id: str
            for user_id in room.users:
                if server_name == user_id.split(":", 1)[1] and room.room_id not in shared_rooms:
                    shared_rooms.append(room.room_id)

        return shared_rooms

    async def get_connected_servers(self, client: AsyncClient, room_id_list: list[str]) -> list[str]:
        """
        Get a list of connected servers for a list of rooms. Returns all connected servers if room_id_list is empty.
        :param room_id_list:
        :param client:
        :return:
        """

        connected_servers: list[str] = []

        if not room_id_list:
            room_id_list = list(client.rooms.keys())

        room_id: str
        for room_id in room_id_list:
            user_id: str
            for user_id in client.rooms[room_id].users:
                server_name: str = user_id.split(":", 1)[1]
                if server_name not in connected_servers:
                    connected_servers.append(server_name)

        connected_servers.sort()
        return connected_servers

    async def get_users_on_servers(self, client: AsyncClient, home_servers: list[str], room_id_list: list[str]) -> dict[str, list[str]]:
        """
        Get a list of users on a specific homeserver in a list of rooms. Returns all known users if room_id_list is empty.
        :param home_servers: the homeservers to test for
        :param client:
        :param room_id_list: List of rooms to check users in.
        :return:
        """

        home_server_users: dict[str, list[str]] = {}
        if not room_id_list:
            room_id_list = list(client.rooms.keys())

        room_id: str
        for room_id in room_id_list:
            user_id: str
            for user_id in client.rooms[room_id].users:
                user_server_name: str = user_id.split(":", 1)[1]
                if user_server_name in home_servers:
                    if user_server_name in home_server_users.keys():
                        if user_id not in home_server_users[user_server_name]:
                            home_server_users[user_server_name].append(user_id)
                    else:
                        home_server_users[user_server_name] = [user_id]

        return home_server_users

    def _set_client(self, client) -> None:
        """
        Set the bot's client instance
        :param client:
        :return:
        """
        self.client = client

    async def get_client(self) -> AsyncClient:
        """
        Get the bot's client instance
        :return:
        """

        return self.client


class PluginCommand:
    def __init__(
        self,
        command: str,
        method: Callable,
        help_text: str,
        power_level,
        room_id: list[str],
        command_type: str = "static",
    ):
        """
        Initialise a PluginCommand
        :param command: the actual command used to call the Command, e.g. "help"
        :param method: the method that's being called by the command
        :param help_text: the help_text displayed for the command
        :param power_level: an optional required power_level to execute the command
        :param room_id: an optional list of room_ids the command will be active on
        :param command_type: the optional type of the command, currently "static" (default) or "dynamic"
        """

        self.command: str = command
        self.method: Callable = method
        self.help_text: str = help_text
        self.power_level: int = power_level
        self.room_id: list[str] = room_id
        self.command_type: str = command_type

    def _is_valid_from_room(self, room_id: str) -> bool:
        """
        Check whether the command is valid for the given room
        :param room_id: room_id to check for
        :return:    True, if the command is allowed on the given room,
                    False, otherwise
        """

        return not self.room_id or room_id in self.room_id


class PluginButton:
    def __init__(self, room_id: str, event_id: str, key: str, method: Callable, reaction_id: str | None, remove_clicks: bool = True):
        """
        A button offered on an event by reacting to it, see Plugin.add_buttons()
        :param room_id: the room of the event
        :param event_id: the event offering the button
        :param key: the reaction's key
        :param method: called with (client, room_id, event_id, key, sender) when a user reacts with key
        :param reaction_id: the event_id of the bot's reaction offering the button, None if it couldn't be sent
        :param remove_clicks: redact the users' reactions after calling the method
        """

        self.room_id: str = room_id
        self.event_id: str = event_id
        self.key: str = key
        self.method: Callable = method
        self.reaction_id: str | None = reaction_id
        self.remove_clicks: bool = remove_clicks


class PluginHook:
    # when event ids expire (timestamp), by event id. Hooks restored from the state of earlier versions don't have their own
    event_expiry: dict[str, float] | None = None
    # how many more messages event ids expire after, and the rooms the messages are counted in, by event id. Hooks restored
    # from the state of earlier versions don't have their own
    event_messages: dict[str, tuple[list[str], int]] | None = None
    # the age in seconds up to which edits of messages are handled by "m.replace"-hooks, DEFAULT_REPLACE_LIFETIME if None.
    # Hooks restored from the state of earlier versions don't have their own
    max_age: float | None = None
    # data stored by the plugin and when it expires (timestamp), by event id, see Plugin.set_hook_context(). Hooks restored
    # from the state of earlier versions don't have their own
    event_context: dict[str, Any] | None = None
    context_expiry: dict[str, float] | None = None

    def __init__(
        self,
        event_type: str,
        method: Callable,
        room_id_list: list[str] = [],
        event_ids: list[str] = [],
        hook_type: str = "static",
    ):
        """
        Initialise a PluginHook
        :param event_type: the event_type the hook is being executed for
        :param method: the method that's being called when the hook is called
        :param room_id_list: an optional list of room_ids the hook should be active for
        :param event_ids: optional list of event-ids, the hook is applicable for, e.g. reactions to them or their edits
        :param hook_type: the optional type of the hook, currently "static" (default) or "dynamic"
        """
        self.event_type: str = event_type
        self.method: Callable = method
        self.room_id_list: list[str] = room_id_list
        self.event_ids: list[str] = event_ids
        self.hook_type: str = hook_type
        self.event_expiry = {}
        self.event_messages = {}
        self.max_age = None
        self.event_context = {}
        self.context_expiry = {}

    def set_expiry(
        self,
        event_ids: list[str],
        expires_after: datetime.timedelta | None = None,
        expires_after_messages: int | None = None,
        room_ids: list[str] | None = None,
    ) -> bool:
        """
        Set when event ids expire, replacing their earlier expiration. Without expires_after and expires_after_messages, they
        don't expire anymore
        :param event_ids: the event ids
        :param expires_after: the time from now after which they expire, None if they don't
        :param expires_after_messages: the number of new messages in room_ids after which they expire, None if they don't
        :param room_ids: the rooms the messages are counted in
        :return: True if this changed anything
        """

        expiry: dict[str, float] = {event_id: expires for event_id, expires in (self.event_expiry or {}).items() if event_id not in event_ids}
        if expires_after is not None:
            expiry |= {event_id: time.time() + expires_after.total_seconds() for event_id in event_ids}
        messages: dict[str, tuple[list[str], int]] = {
            event_id: remaining for event_id, remaining in (self.event_messages or {}).items() if event_id not in event_ids
        }
        if expires_after_messages is not None and room_ids:
            messages |= {event_id: (list(room_ids), expires_after_messages) for event_id in event_ids}
        changed: bool = expiry != (self.event_expiry or {}) or messages != (self.event_messages or {})
        self.event_expiry = expiry
        self.event_messages = messages
        return changed

    def count_message(self, room_id: str, event_id: str) -> bool:
        """
        Count a new message towards the event ids expiring after a number of messages in its room
        :param room_id: the room the message has been posted to
        :param event_id: the message's event id, which doesn't count towards its own expiration
        :return: True if this changed anything
        """

        changed: bool = False
        for hooked_id, (room_ids, remaining) in list((self.event_messages or {}).items()):
            if hooked_id != event_id and room_id in room_ids and remaining > 0:
                self.event_messages[hooked_id] = (room_ids, remaining - 1)
                changed = True
        return changed

    def is_expired(self, event_id: str) -> bool:
        """
        :param event_id: one of the hook's event ids
        :return: True if it has expired, even if it hasn't been removed from the hook yet
        """

        if (self.event_messages or {}).get(event_id, ([], 1))[1] <= 0:
            return True
        return time.time() >= (self.event_expiry or {}).get(event_id, math.inf)

    def lifetime(self) -> float:
        """
        :return: the age in seconds up to which edits of messages are handled by an "m.replace"-hook
        """

        return self.max_age if self.max_age is not None else DEFAULT_REPLACE_LIFETIME.total_seconds()

    def set_context(self, event_id: str, context: Any):
        """
        Store data about an event, see Plugin.set_hook_context(). Replacing it keeps its expiration
        :param event_id: the event
        :param context: the data, None to remove it
        """

        self.event_context = self.event_context or {}
        self.context_expiry = self.context_expiry or {}
        if context is None:
            self.event_context.pop(event_id, None)
            self.context_expiry.pop(event_id, None)
        else:
            self.event_context[event_id] = context
            self.context_expiry.setdefault(event_id, time.time() + self.lifetime())

    def get_context(self, event_id: str) -> Any:
        """
        :param event_id: an event
        :return: the data stored about the event, None if there is none, it has expired or the event id has been removed
        """

        if self.event_ids and event_id not in self.event_ids:
            return None
        if time.time() >= (self.context_expiry or {}).get(event_id, math.inf):
            return None
        return (self.event_context or {}).get(event_id)

    def expire_contexts(self) -> bool:
        """
        Remove expired data, and that of event ids removed from the hook
        :return: True if anything has been removed
        """

        expired: list[str] = [event_id for event_id in self.event_context or {} if self.get_context(event_id) is None]
        for event_id in expired:
            self.set_context(event_id, None)
        return bool(expired)
