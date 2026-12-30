"""
Running a plugin's handlers against a fake bot, without a homeserver, e.g. in unit tests:

    bot = FakeBot(plugin, members={"!delorean:hill-valley": {"@marty:hill-valley": "Marty"}})
    await bot.command("!echo Great Scott", room_id="!delorean:hill-valley", sender="@marty:hill-valley")
    assert bot.sent[-1].text == "Great Scott"

The fake bot keeps what the plugin sends, its data, registrations and scheduled calls in memory. A UserError a handler
raises is posted as a notice, as by the bot, other exceptions are raised to the test.
"""

import copy
import itertools
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

from smith_api.arguments import ArgumentError, parse, resolve_arguments
from smith_api.context import ButtonContext, CommandContext, Context, EventContext, RoomContext, TimerContext, UpgradeContext
from smith_api.data import Data, DataStore
from smith_api.errors import MatrixRequestError, UserError
from smith_api.oldstate import OldState
from smith_api.host import DynamicCommand, Host, ScheduledCall, SendOptions, Watch, later
from smith_api.plugin import Plugin, resolve
from smith_api.types import CommandSummary, Edit, Event, Message, PluginSummary, Profile, Reaction, SentMessage


@dataclass
class Sent:
    """
    A message, notice or image the plugin sent

    :param text: the text as sent, Markdown unless options.markdown is False; the caption of an image
    :param edits: the texts it has been edited to, in order
    :param reactions: the keys the bot has reacted to it with
    :param ref: what the plugin attached to it (`send(ref=)`), as replaced by edits
    """

    room_id: str
    event_id: str
    text: str
    options: SendOptions
    image: Any = None
    edits: list[str] = field(default_factory=list)
    redacted: bool = False
    reactions: list[str] = field(default_factory=list)
    ref: Any = None

    @property
    def notice(self) -> bool:
        return self.options.notice

    @property
    def current(self) -> str:
        """The text after the last edit"""
        return self.edits[-1] if self.edits else self.text


class MemoryStore(DataStore):
    """Keeps a plugin's data in memory"""

    def __init__(self):
        self.values: dict[str, Any] = {}
        self.backups: list[dict[str, Any]] = []

    def write(self, values: dict[str, Any]) -> None:
        self.values = copy.deepcopy(values)

    def backup(self, values: dict[str, Any]) -> str:
        self.backups.append(copy.deepcopy(values))
        return f"backup {len(self.backups)}"


@dataclass
class Button:
    handler: Callable
    remove_clicks: bool
    context: Any


class FakeHost(Host):
    """The services of the fake bot"""

    def __init__(self, bot: "FakeBot", plugin: Plugin, config: Any, data: Data):
        super().__init__(plugin.name, config, data, plugin.privileged)
        self.__bot: FakeBot = bot

    @property
    def user_id(self) -> str:
        return self.__bot.user_id

    @property
    def command_prefix(self) -> str:
        return self.__bot.command_prefix

    @property
    def timezone(self) -> tzinfo:
        return self.__bot.timezone

    @property
    def server_name(self) -> str:
        return self.__bot.user_id.split(":", 1)[1]

    @property
    def version(self) -> str:
        return "testing"

    @property
    def build(self) -> str:
        return ""

    @property
    def backend(self) -> str:
        return "rust"

    @property
    def rate_limited(self) -> bool:
        return self.__bot.rate_limited

    @property
    def files(self) -> Path:
        return self.__bot.files

    async def send(self, room_id: str, text: str, options: SendOptions) -> str:
        return self.__bot._add(Sent(room_id, self.__bot._event_id(), text, options, ref=options.ref))

    async def send_image(self, room_id: str, image: Any, caption: str, options: SendOptions) -> str:
        return self.__bot._add(Sent(room_id, self.__bot._event_id(), caption, options, image=image))

    async def fetch_image(self, url: str) -> Any:
        return self.__bot.images.get(url)

    async def edit(self, room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        sent: Sent = self.__bot._sent(event_id)
        sent.edits.append(text)
        if options.ref is not None:
            sent.ref = options.ref

    async def redact(self, room_id: str, event_id: str, reason: str = "") -> None:
        if sent := self.__bot._find(event_id):
            sent.redacted = True
        else:
            self.__bot.redacted.append(event_id)

    async def react(self, room_id: str, event_id: str, key: str) -> str:
        if sent := self.__bot._find(event_id):
            sent.reactions.append(key)
        return self.__bot._event_id()

    def room_name(self, room_id: str) -> str:
        return self.__bot.room_names.get(room_id, room_id)

    async def display_name(self, room_id: str | None, user_id: str) -> str:
        return self.__bot.members.get(room_id or "", {}).get(user_id) or user_id

    async def power_level(self, room_id: str, user_id: str) -> int:
        return self.__bot.power_levels.get(user_id, 0)

    async def leave_room(self, room_id: str, forget: bool) -> None:
        self.__bot.left.append(room_id)
        self.__bot.members.pop(room_id, None)

    async def request_room_upgrade(self, old_room_id: str, new_room_id: str) -> None:
        self.__bot.upgrades.append((old_room_id, new_room_id))

    def resolve_room(self, room_id: str) -> str:
        return room_id

    def rooms(self) -> list[str]:
        return list(self.__bot.members)

    def room_details(self, room_id: str) -> dict[str, Any]:
        if room_id not in self.__bot.members:
            return {}
        invited: dict[str, str] = self.__bot.invited.get(room_id, {})
        return {
            "version": "12",
            "encrypted": True,
            "member_count": len(self.__bot.members[room_id]) + len(invited) + 1,
            "named": room_id in self.__bot.room_names,
            "invited": dict(invited),
        }

    def room_user_ids(self, room_id: str) -> list[str]:
        return list(self.__bot.members.get(room_id, {})) + [self.__bot.user_id]

    async def read_message(self, room_id: str, event_id: str) -> Message | None:
        if (message := self.__bot.messages.get(event_id)) and message.room_id == room_id:
            return message
        if (sent := self.__bot._find(event_id)) and sent.room_id == room_id and not sent.redacted and sent.image is None:
            source: dict[str, Any] = {
                "event_id": event_id,
                "room_id": room_id,
                "sender": self.__bot.user_id,
                "origin_server_ts": 0,
                "content": {"msgtype": "m.notice" if sent.notice else "m.text", "body": sent.current},
            }
            return Message(id=event_id, room_id=room_id, sender=self.__bot.user_id, timestamp=0, source=source, body=sent.current, ref=sent.ref)
        return None

    async def resolve_alias(self, alias: str) -> str | None:
        return self.__bot.aliases.get(alias)

    async def members(self, room_id: str) -> dict[str, str]:
        if room_id not in self.__bot.members:
            raise MatrixRequestError(f"The bot isn't in {room_id}", status=403, errcode="M_FORBIDDEN")
        return {user_id: name or user_id for user_id, name in self.__bot.members[room_id].items()}

    async def profile(self, user_id: str) -> Profile:
        if user_id not in self.__bot.profiles:
            raise MatrixRequestError(f"No profile of {user_id}", status=404, errcode="M_NOT_FOUND")
        return self.__bot.profiles[user_id]

    def similarity(self, first: str, second: str) -> int | None:
        return None

    def plugins(self) -> list[PluginSummary]:
        return [self.__bot.summary()]

    def watch(self, watch: Watch) -> None:
        self.unwatch(watch.event_type, watch.handler, watch.of)
        self.__bot.watches.append(watch)

    def unwatch(self, event_type: type | None, handler: Callable | None, of: str | None) -> int:
        ended: list[Watch] = self.watches(event_type, handler, of)
        self.__bot.watches = [watch for watch in self.__bot.watches if watch not in ended]
        return len(ended)

    def watches(self, event_type: type | None, handler: Callable | None, of: str | None) -> list[Watch]:
        return [
            watch
            for watch in self.__bot.watches
            if (event_type is None or watch.event_type is event_type) and (handler is None or watch.handler is handler) and (of is None or watch.of == of)
        ]

    def set_watch_context(self, watch: Watch, context: Any) -> None:
        for index, known in enumerate(self.__bot.watches):
            if known is watch or known == watch:
                self.__bot.watches[index] = Watch(**{**known.__dict__, "context": context})

    async def add_buttons(self, room_id: str, event_id: str, buttons: dict[str, Callable], remove_clicks: bool, context: Any) -> None:
        self.__bot.buttons.setdefault(event_id, {}).update({key: Button(handler, remove_clicks, context) for key, handler in buttons.items()})
        if sent := self.__bot._find(event_id):
            # the bot reacts with each button's key
            sent.reactions += [key for key in buttons if key not in sent.reactions]

    async def remove_buttons(self, event_id: str, keys: list[str] | None) -> None:
        if keys is None:
            self.__bot.buttons.pop(event_id, None)
        else:
            for key in keys:
                self.__bot.buttons.get(event_id, {}).pop(key, None)

    def buttons(self, event_id: str) -> list[str]:
        return list(self.__bot.buttons.get(event_id, {}))

    def add_command(self, command: DynamicCommand) -> None:
        self.__bot.dynamic_commands[command.name] = command

    def remove_command(self, name: str) -> bool:
        return self.__bot.dynamic_commands.pop(name, None) is not None

    def commands(self) -> list[DynamicCommand]:
        return list(self.__bot.dynamic_commands.values())

    def schedule(self, call: ScheduledCall) -> None:
        self.cancel(call.handler, call.key)
        self.__bot.scheduled.append(call)

    def cancel(self, handler: Callable | None, key: str | None) -> int:
        cancelled: list[ScheduledCall] = self.scheduled(handler, key)
        self.__bot.scheduled = [call for call in self.__bot.scheduled if call not in cancelled]
        return len(cancelled)

    def scheduled(self, handler: Callable | None, key: str | None) -> list[ScheduledCall]:
        return [call for call in self.__bot.scheduled if (handler is None or call.handler is handler) and (key is None or call.key == key)]


class FakeBot:
    """
    A fake bot running one plugin

    :param plugin: the plugin
    :param config: its configuration, an instance of the class it declares
    :param data: its data to start with
    :param members: the rooms the bot is in, with their members' display names by user id (None for none)
    :param power_levels: power levels of users, 0 if not given
    :param files: the plugin's folder for files it writes, a new temporary folder if not given
    :param sent: what the plugin has sent, in order
    :param messages: the messages and commands sent to the plugin, by event id, as edited; with what the plugin sent, the
        ones Room.read_message() finds
    """

    def __init__(
        self,
        plugin: Plugin,
        *,
        config: Any = None,
        data: dict[str, Any] | None = None,
        members: dict[str, dict[str, str | None]] | None = None,
        power_levels: dict[str, int] | None = None,
        user_id: str = "@smith:example.org",
        command_prefix: str = "!",
        timezone: tzinfo = UTC,
        files: Path | None = None,
    ):
        self.plugin: Plugin = plugin
        self.user_id: str = user_id
        self.command_prefix: str = command_prefix
        self.timezone: tzinfo = timezone
        self.members: dict[str, dict[str, str | None]] = members if members is not None else {}
        self.power_levels: dict[str, int] = power_levels or {}
        self.room_names: dict[str, str] = {}
        # invited users of rooms, their display names by user id, by room
        self.invited: dict[str, dict[str, str]] = {}
        self.aliases: dict[str, str] = {}
        self.profiles: dict[str, Profile] = {}
        # images fetch_image() returns, by URL
        self.images: dict[str, Any] = {}
        self.rate_limited: bool = False
        self.files: Path = files or Path(tempfile.mkdtemp(prefix=f"{plugin.name}-"))
        self.sent: list[Sent] = []
        self.messages: dict[str, Message] = {}
        # redacted events that weren't sent by the plugin, rooms left, room upgrades requested
        self.redacted: list[str] = []
        self.left: list[str] = []
        self.upgrades: list[tuple[str, str]] = []
        self.watches: list[Watch] = []
        self.buttons: dict[str, dict[str, Button]] = {}
        self.dynamic_commands: dict[str, DynamicCommand] = {}
        self.scheduled: list[ScheduledCall] = []
        self.store: MemoryStore = MemoryStore()
        self.data: Data = Data(self.store, copy.deepcopy(data or {}))
        self.host: FakeHost = FakeHost(self, plugin, config, self.data)
        self.__ids = itertools.count(1)

    def _event_id(self) -> str:
        return f"$event{next(self.__ids)}"

    def _add(self, sent: Sent) -> str:
        self.sent.append(sent)
        return sent.event_id

    def _find(self, event_id: str) -> Sent | None:
        return next((sent for sent in self.sent if sent.event_id == event_id), None)

    def _sent(self, event_id: str) -> Sent:
        if sent := self._find(event_id):
            return sent
        raise MatrixRequestError(f"{event_id} wasn't sent by the plugin", status=403, errcode="M_FORBIDDEN")

    def texts(self, room_id: str | None = None) -> list[str]:
        """The current texts of what the plugin sent, of one room if given, without redacted ones"""
        return [sent.current for sent in self.sent if not sent.redacted and (room_id is None or sent.room_id == room_id)]

    def summary(self) -> PluginSummary:
        commands: list[CommandSummary] = [
            CommandSummary(c.name, c.help, c.usage(), resolve(c.power_level, self.host.config), list(resolve(c.rooms, self.host.config) or []))
            for c in self.plugin.commands
        ]
        return PluginSummary(self.plugin.name, self.plugin.category, self.plugin.description, commands)

    async def __run(self, ctx: Context, handler: Callable, *args: Any) -> None:
        try:
            await handler(ctx, *args)
        except UserError as err:
            if not isinstance(ctx, RoomContext):
                raise
            await ctx.reply(str(err))

    def __event(self, room_id: str, sender: str, content: dict[str, Any]) -> dict[str, Any]:
        return {"event_id": self._event_id(), "room_id": room_id, "sender": sender, "origin_server_ts": int(time.time() * 1000), "content": content}

    async def command(self, text: str, *, room_id: str, sender: str, reply_to: str | None = None) -> Message:
        """
        Send a command, e.g. `!rss_add https://example.org/feed`: runs its handler like the bot, answering wrong arguments
        with their usage line and users without the power level with a notice. Commands aren't run in rooms they aren't
        offered in

        :param reply_to: the event id of a message the command replies to
        :return: the message containing the command
        """

        content: dict[str, Any] = {"msgtype": "m.text", "body": text}
        if reply_to:
            content["m.relates_to"] = {"m.in_reply_to": {"event_id": reply_to}}
        source: dict[str, Any] = self.__event(room_id, sender, content)
        message = Message(id=source["event_id"], room_id=room_id, sender=sender, timestamp=source["origin_server_ts"], source=source, body=text)
        self.messages[message.id] = message
        words: list[str] = text.removeprefix(self.command_prefix).split()
        if not text.startswith(self.command_prefix) or not words:
            raise ValueError(f"{text!r} isn't a command, it has to start with {self.command_prefix!r}")
        name, args = words[0], words[1:]
        declared = next((c for c in self.plugin.commands if c.name == name), None)
        if declared:
            handler, params, power_level, context, usage = (
                declared.handler,
                declared.parameters,
                resolve(declared.power_level, self.host.config),
                None,
                declared.usage(),
            )
            rooms: list[str] = list(resolve(declared.rooms, self.host.config) or [])
        elif dynamic := self.dynamic_commands.get(name):
            from smith_api.arguments import parameters, usage as usage_line

            handler, power_level, context = dynamic.handler, dynamic.power_level, dynamic.context
            rooms = list(dynamic.room_ids or [])
            params = parameters(handler)
            usage = usage_line(name, params)
        else:
            raise ValueError(f"Plugin {self.plugin.name} has no command {name}")
        if rooms and room_id not in rooms:
            # not offered in the room, like a command no plugin has
            return message
        ctx = CommandContext(self.host, message, name, args, context)
        if self.power_levels.get(sender, 0) < (power_level or 0):
            await ctx.reply(f"Required power level for command {text.removeprefix(self.command_prefix).strip()} not met")
            return message
        try:
            values: list[Any] = await resolve_arguments(params, parse(params, args), self.host, room_id)
        except ArgumentError as err:
            await ctx.reply(f"{err}  \nUsage: `{self.command_prefix}{usage}`")
            return message
        await self.__run(ctx, handler, *values)
        return message

    async def message(self, body: str, *, room_id: str, sender: str, relates_to: str | None = None, reply_to: str | None = None) -> Message:
        """
        Send a message, handed to the plugin's handlers of messages and its watches; relates_to e.g. for a reply in a
        thread, reply_to the event id of a message it replies to
        """

        content: dict[str, Any] = {"msgtype": "m.text", "body": body}
        if relates_to:
            content["m.relates_to"] = {"rel_type": "m.thread", "event_id": relates_to}
        if reply_to:
            content.setdefault("m.relates_to", {})["m.in_reply_to"] = {"event_id": reply_to}
        source: dict[str, Any] = self.__event(room_id, sender, content)
        message = Message(id=source["event_id"], room_id=room_id, sender=sender, timestamp=source["origin_server_ts"], source=source, body=body)
        self.messages[message.id] = message
        await self.__dispatch(message, relates_to)
        return message

    async def react(self, event_id: str, key: str, *, room_id: str, sender: str) -> Reaction:
        """React to a message: clicks a button, if it has one with the key, and is handed to handlers of reactions and watches"""

        source: dict[str, Any] = self.__event(room_id, sender, {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}})
        reaction = Reaction(
            id=source["event_id"], room_id=room_id, sender=sender, timestamp=source["origin_server_ts"], source=source, key=key, relates_to=event_id
        )
        if button := self.buttons.get(event_id, {}).get(key):
            message = SentMessage(self.host, room_id, event_id)
            await self.__run(ButtonContext(self.host, message, key, reaction, button.context), button.handler)
            if button.remove_clicks:
                self.redacted.append(reaction.id)
        await self.__dispatch(reaction, event_id)
        return reaction

    async def edit(self, event_id: str, body: str, *, room_id: str, sender: str) -> Edit:
        """Edit a message, handed to handlers of edits and watches"""

        new_content: dict[str, Any] = {"msgtype": "m.text", "body": body}
        content: dict[str, Any] = {
            "msgtype": "m.text",
            "body": f"* {body}",
            "m.new_content": new_content,
            "m.relates_to": {"rel_type": "m.replace", "event_id": event_id},
        }
        source: dict[str, Any] = self.__event(room_id, sender, content)
        edit = Edit(
            id=source["event_id"],
            room_id=room_id,
            sender=sender,
            timestamp=source["origin_server_ts"],
            source=source,
            replaces=event_id,
            new_content=new_content,
        )
        if (original := self.messages.get(event_id)) and original.sender == sender:
            self.messages[event_id] = replace(original, body=body, source=original.source | {"content": original.content | {"body": body}})
        await self.__dispatch(edit, event_id)
        return edit

    async def __dispatch(self, event: Event, related: str | None) -> None:
        for declaration in self.plugin.events:
            rooms: list[str] = list(resolve(declaration.rooms, self.host.config) or [])
            if isinstance(event, declaration.event_type) and (not rooms or event.room_id in rooms):
                await self.__run(EventContext(self.host, event), declaration.handler)
        for watch in list(self.watches):
            if watch.expires is not None and watch.expires < time.time():
                self.watches.remove(watch)
                continue
            if not isinstance(event, watch.event_type) or (watch.room_ids and event.room_id not in watch.room_ids):
                continue
            if watch.of is not None and watch.of != related:
                continue
            await self.__run(EventContext(self.host, event, watch), watch.handler)

    async def run_timer(self, handler: Callable) -> None:
        """Run one of the plugin's timers, by its handler"""

        if not any(timer.handler is handler for timer in self.plugin.timers):
            raise ValueError(f"{handler.__qualname__} isn't a timer of plugin {self.plugin.name}")
        await self.__run(TimerContext(self.host), handler)

    async def run_scheduled(self, now: datetime | None = None) -> int:
        """
        Run the scheduled calls due at a time, e.g. a time in the future to run them before they're due

        :return: how many have been run
        """

        now = now or datetime.now(UTC)
        due: list[ScheduledCall] = [call for call in self.scheduled if call.next_run <= now]
        for call in due:
            self.scheduled.remove(call)
            if call.interval:
                self.scheduled.append(
                    ScheduledCall(
                        handler=call.handler, key=call.key, next_run=later(call.next_run, call.interval), interval=call.interval, context=call.context
                    )
                )
            await self.__run(TimerContext(self.host, call.context), call.handler)
        return len(due)

    async def start(self) -> None:
        for handler in self.plugin.start_handlers:
            await handler(Context(self.host))

    async def old_state(self, state: OldState) -> None:
        """Run the plugin's handlers taking over the dynamic registrations of the old plugin interface"""
        for handler in self.plugin.old_state_handlers:
            await handler(Context(self.host), state)

    async def stop(self) -> None:
        for handler in self.plugin.stop_handlers:
            await handler(Context(self.host))

    async def upgrade_room(self, old_room_id: str, new_room_id: str) -> None:
        """Run the plugin's handlers of room upgrades"""
        for handler in self.plugin.room_upgrade_handlers:
            await handler(UpgradeContext(self.host), old_room_id, new_room_id)
