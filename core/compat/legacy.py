"""
The adapter between the plugin loader and plugins of the old interface (core/compat/plugin.py): runs their commands, hooks,
buttons and timers with the nio-like client, rooms and events of the compatibility layer (core/compat/client.py), built on
the backend. Also shows plugins of the new interface to plugins of
the old one as they know plugins, e.g. to help.
"""

import datetime
import functools
import logging
import time
from typing import Any

from core.backend import Backend
from core.bot_commands import Command
from core.compat.client import CompatClient, CompatRoom, compat_event
from core.loadedplugin import ButtonCall, Call, CommandInfo, EditCall, LoadedPlugin
from core.compat.plugin import Plugin, PluginButton, PluginCommand, PluginHook
from core.scheduler import MAX_SLEEP, Daily, Hourly, Interval, Job, Schedule
from core.timer import Timer
from smith_api.types import Edit, Message, Reaction

logger = logging.getLogger(__name__)


def schedule_of(timer: Timer) -> Schedule:
    """When a timer of the old interface runs: at its interval, daily or weekly at midnight, hourly, or every 30 seconds"""

    if isinstance(timer.frequency, datetime.timedelta):
        return Interval(timer.frequency)
    if timer.frequency == "daily":
        return Daily(datetime.time(0, 0), right_away=True)
    if timer.frequency == "weekly":
        return Daily(datetime.time(0, 0), on=0, right_away=True)
    if timer.frequency == "hourly":
        return Hourly()
    # no frequency: as often as the old interface checked timers
    return Interval(MAX_SLEEP)


def relates_to(event: Message | Reaction | Edit) -> str | None:
    """The event id of the event an event relates to, None if it relates to none"""
    return (event.content.get("m.relates_to") or {}).get("event_id")


class LegacyPlugin(LoadedPlugin):
    """A plugin of the old interface, as the plugin loader sees it"""

    def __init__(self, plugin: Plugin, backend: Backend, config: Any, plugin_loader: Any):
        self.plugin: Plugin = plugin
        self.name = plugin.name
        self.category = plugin.category
        self.description = plugin.description
        self.doc_url = plugin.doc_url
        self.__backend: Backend = backend
        # what the plugin gets instead of matrix-nio's client
        self.__client: CompatClient = CompatClient(backend, plugin.name)
        self.__config: Any = config
        self.__plugin_loader: Any = plugin_loader
        plugin._set_client(self.__client)
        plugin.command_prefix = config.command_prefix
        # when timers which failed are tried again, by name
        self.__retries: dict[str, float] = {}
        plugin._on_change = lambda: self.on_change()

    @property
    def view(self) -> Plugin:
        return self.plugin

    @property
    def configuration(self) -> Any:
        return self.plugin.configuration

    @property
    def config_filename(self) -> str:
        return self.plugin.config_items_filename

    def commands(self) -> dict[str, CommandInfo]:
        return {
            name: CommandInfo(name, command.help_text, command.power_level, list(command.room_id or []))
            for name, command in self.plugin._get_commands().items()
        }

    def event_types(self) -> list[str]:
        return [event_type for event_type, hooks in self.plugin._get_hooks().items() if hooks]

    def command_call(self, name: str, line: str, message: Message) -> Call:
        room: CompatRoom = CompatRoom(self.__backend, message.room_id, self.name)
        command: Command = Command(self.__client, self.__config, line, room, compat_event(message), self.__plugin_loader)
        return Call(line.split()[0].lower(), functools.partial(self.plugin.commands[name].method, command))

    def event_calls(self, event: Message | Reaction) -> list[Call]:
        event_type: str = "m.reaction" if isinstance(event, Reaction) else "m.room.message"
        related: str | None = relates_to(event)
        return [
            Call(f"hook {hook.method} on {event.room_id} for {event.id}", functools.partial(hook.method, self.__client, event.room_id, compat_event(event)))
            for hook in self.plugin._get_hooks().get(event_type, [])
            if (not hook.room_id_list or event.room_id in hook.room_id_list)
            and (not hook.event_ids or (related in hook.event_ids and not hook.is_expired(related)))
        ]

    def edit_calls(self, edit: Edit, has_commands: bool) -> list[EditCall]:
        return [
            EditCall(f"hook {hook.method} on {edit.room_id} for {edit.id}", hook.lifetime(), functools.partial(self.__run_edit_hook, hook, edit))
            for hook in self.plugin._get_hooks().get("m.replace", [])
            if (not hook.room_id_list or edit.room_id in hook.room_id_list)
            and ((edit.replaces in hook.event_ids and not hook.is_expired(edit.replaces)) if hook.event_ids else not has_commands)
        ]

    async def __run_edit_hook(self, hook: PluginHook, edit: Edit, latest: bool) -> None:
        """
        Call the method of an "m.replace"-hook with the context stored for the edited message, see Plugin.set_hook_context().
        Hooks without event ids only receive edits of messages without a context if the edited message has been the room's
        most recent one when the edit arrived
        """

        # the hook may have been removed while waiting for the lock, and the context changed, e.g. by the hook handling the
        # original message
        if hook not in self.plugin._get_hooks().get("m.replace", []):
            return
        context: Any = hook.get_context(edit.replaces)
        if not hook.event_ids and context is None and not latest:
            logger.debug(f"Not passing edit {edit.id} to {hook.method}: {edit.replaces} isn't the most recent message in {edit.room_id}")
            return
        await hook.method(self.__client, edit.room_id, compat_event(edit), context)

    def button_call(self, reaction: Reaction) -> ButtonCall | None:
        button: PluginButton | None = self.plugin._get_button(reaction.room_id, reaction.relates_to, reaction.key)
        if button is None:
            return None
        return ButtonCall(
            f"button {button.key} of {button.event_id} in {reaction.room_id}",
            functools.partial(button.method, self.__client, reaction.room_id, button.event_id, button.key, reaction.sender),
            remove_clicks=button.remove_clicks,
        )

    def jobs(self, tz: datetime.tzinfo) -> list[Job]:
        jobs: list[Job] = []
        for timer in self.plugin._get_timers():
            # the old interface keeps the server's local time, without a time zone
            last_run: datetime.datetime | None = timer.last_execution.astimezone(datetime.UTC) if timer.last_execution else None
            due: datetime.datetime = schedule_of(timer).next_run(last_run, tz)
            if retry := self.__retries.get(timer.name):
                due = max(due, datetime.datetime.fromtimestamp(retry, datetime.UTC))
            jobs.append(Job(f"{self.name}:{timer.name}", due, functools.partial(self.__run_timer, timer)))
        return jobs

    async def __run_timer(self, timer: Timer) -> None:
        """
        Run a timer and save the plugin's state. A timer raising an exception isn't counted as run, and is tried again
        after 30 seconds, as the old interface did
        """

        # the timer may have been removed while waiting for the plugin's lock
        if timer not in self.plugin._get_timers():
            return
        try:
            await timer.method(self.__client)
        except (Exception, SystemExit):
            self.__retries[timer.name] = time.time() + MAX_SLEEP.total_seconds()
            raise
        self.__retries.pop(timer.name, None)
        timer.last_execution = datetime.datetime.now()
        logger.debug(f"Timer {timer.name} triggered")
        self.plugin._save_state()

    def timer_descriptions(self) -> list[str]:
        return [f"{timer.name} ({timer.frequency})" for timer in self.plugin._get_timers()]

    async def load_data(self) -> None:
        self.plugin.plugin_data = await self.plugin._load_data_from_file()

    def load_state(self) -> None:
        self.plugin._load_state()

    def save_state(self) -> None:
        self.plugin._save_state()

    def count_message(self, room_id: str, event_id: str) -> None:
        self.plugin._count_message(room_id, event_id)

    def expire(self) -> None:
        self.plugin._expire_hooks()

    def room_ids(self) -> set[str]:
        room_ids: set[str] = set(self.plugin.rooms)
        for command in self.plugin.commands.values():
            room_ids.update(command.room_id or [])
        for hooks in self.plugin.hooks.values():
            for hook in hooks:
                room_ids.update(hook.room_id_list or [])
        return room_ids

    def migrate_room(self, old_room_id: str, new_room_id: str) -> None:
        self.plugin._migrate_room(old_room_id, new_room_id)

    def start_calls(self) -> list[Call]:
        return []

    def stop_calls(self) -> list[Call]:
        return []

    def room_upgrade_calls(self, old_room_id: str, new_room_id: str) -> list[Call]:
        return [
            Call(f"room upgrade handler {handler}", functools.partial(handler, self.__client, old_room_id, new_room_id))
            for handler in self.plugin.room_upgrade_handlers
        ]


class PluginView:
    """A plugin of the new interface, as plugins of the old one know plugins: what help reads of them"""

    def __init__(self, plugin: LoadedPlugin):
        self.__plugin: LoadedPlugin = plugin
        self.name: str = plugin.name
        self.category: str = plugin.category
        self.description: str = plugin.description
        self.doc_url: str | None = plugin.doc_url

    def _get_commands(self) -> dict[str, PluginCommand]:
        commands: dict[str, PluginCommand] = {}
        usages: dict[str, str] = (
            {summary.name: summary.usage for summary in self.__plugin.command_summaries()} if hasattr(self.__plugin, "command_summaries") else {}
        )
        for name, command in self.__plugin.commands().items():
            commands[name] = PluginCommand(name, None, command.help, command.power_level, command.rooms or None)
            # the usage line help shows instead of the name, e.g. `rss_add <url> [<label>]`
            commands[name].usage = usages.get(name, name)
        return commands

    def _is_valid_for_room(self, room_id: str) -> bool:
        """Whether at least one of the plugin's commands is offered in the room, or it has none restricted to rooms"""
        commands: list[CommandInfo] = list(self.__plugin.commands().values())
        return not any(command.rooms for command in commands) or any(command.is_offered_in(room_id) for command in commands)
