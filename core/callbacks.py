import asyncio
import contextlib
import logging
import os
from typing import Any
from core import events, roommap, storedjson
from core.backend import Backend, EventSink, RoomInfo
from core.limits import Limiter
from core.messages import send_text
from core.pluginloader import PluginLoader
from smith_api.errors import MatrixRequestError
from smith_api.types import Message, Reaction

logger = logging.getLogger(__name__)

# time after joining a direct chat until its members are checked again
DIRECT_CHAT_RECHECK_SECONDS = 10

# the direct chats joined although their inviter isn't a botmaster, left once they aren't direct chats anymore
DIRECT_CHATS_FILE = "direct_chats.json"

# commands run per message: a single one could keep the bot busy for hours otherwise, waiting for the homeserver's rate limits
MAX_COMMANDS_PER_MESSAGE = 10


class Callbacks(EventSink):
    """Receives the events from the backend and dispatches them to the plugin loader, decides about invites"""

    def __init__(self, backend: Backend, config, plugin_loader: PluginLoader):
        """
        :param backend: the bot's Matrix client
        :param config: the bot's configuration (core.config.Config)
        """
        self.backend: Backend = backend
        self.config = config
        self.command_prefix = config.command_prefix
        self.plugin_loader: PluginLoader = plugin_loader
        # references to running tasks, without them they might be garbage-collected before they're done
        self.__tasks: set[asyncio.Task] = set()
        self.__direct_chats_path: str = os.path.join(config.store_filepath, DIRECT_CHATS_FILE)
        # their inviters, by room, "" for the replacement of an upgraded one a botmaster has invited the bot to
        self.__direct_chats: dict[str, str] = storedjson.read(self.__direct_chats_path, {})
        self.__commands: Limiter = Limiter(config.commands_per_minute, 60)
        self.__invites: Limiter = Limiter(config.invites_per_hour, 3600)
        # who has been told about the limit of commands, once until they may run the next one
        self.__told: set[str] = set()
        # those being checked, or which just turned out to have too many members
        self.__checking: set[str] = set()

    async def on_sync(self) -> None:
        # the plugins' timers start after the first sync, once the bot is connected
        self.plugin_loader.start_scheduler()
        if self.plugin_loader.room_upgrader:
            await self.plugin_loader.room_upgrader.on_sync()
        self.__check_direct_chats()

    def __check_direct_chats(self) -> None:
        """Leave direct chats others have been invited to since, as only botmasters may have the bot join other rooms"""

        if not self.config.botmasters:
            return
        for chat_id, inviter in list(self.__direct_chats.items()):
            if not inviter:
                continue
            # an upgraded chat's replacement is one as well, unless a botmaster has invited the bot there
            room_id: str = roommap.resolve(chat_id)
            if self.__direct_chats.get(room_id) == "":
                self.__set_direct_chat(chat_id, None)
                continue
            room: RoomInfo | None = self.backend.room(room_id)
            if room and room.member_count > 2 and room_id not in self.__checking:
                self.__checking.add(room_id)
                self.__run_in_background(self.__leave_former_direct_chat(chat_id, room_id))

    async def __leave_former_direct_chat(self, chat_id: str, room_id: str) -> None:
        try:
            if await self.leave_if_not_direct(room_id):
                self.__set_direct_chat(chat_id, None)
        finally:
            self.__checking.discard(room_id)

    def __set_direct_chat(self, room_id: str, inviter: str | None) -> None:
        if self.__direct_chats.get(room_id) == inviter:
            return
        if inviter is not None:
            self.__direct_chats[room_id] = inviter
        else:
            del self.__direct_chats[room_id]
        storedjson.write(self.__direct_chats_path, self.__direct_chats)

    async def on_notice(self, notice: Message) -> None:
        """Notices are only counted for expiring hooks: commands and hooks are only run for messages"""
        self.plugin_loader.count_message(notice.room_id, notice.id, notice.sender, events.is_replacement(notice.source))

    async def on_message(self, message: Message) -> None:
        # before running the hooks, so that a message doesn't count towards the expiration of hooks it adds itself
        is_edit: bool = events.is_replacement(message.source)
        self.plugin_loader.count_message(message.room_id, message.id, message.sender, is_edit)

        # Ignore messages from ourselves
        if message.sender == self.backend.user_id:
            return
        # edits (MSC2676) are only passed to the hooks for them: they would run commands a second time
        if is_edit:
            body: Any = events.new_content(message.source).get("body")
            has_commands: bool = bool(self.__command_lines(body if isinstance(body, str) else ""))
            self.plugin_loader.run_replace_hooks(events.edit(message.room_id, message.source), has_commands)
            return

        # check if the whole message contains a line with a command
        # if so, run all lines with commands
        # otherwise, pass the message as a whole to the hooks
        command_lines: list[str] = self.__command_lines(message.body)
        if command_lines:
            # we actually found lines containing commands
            if len(command_lines) > MAX_COMMANDS_PER_MESSAGE:
                logger.warning(f"Running only {MAX_COMMANDS_PER_MESSAGE} of {len(command_lines)} commands of {message.sender} in {message.room_id}")
            # the user is only told once that their power level is too low
            refused: bool = False
            for line in command_lines[:MAX_COMMANDS_PER_MESSAGE]:
                if not self.__allowed(message.sender, self.__commands):
                    if message.sender not in self.__told:
                        self.__told.add(message.sender)
                        logger.warning(
                            f"Ignoring commands of {message.sender}: more than {self.config.commands_per_minute} per minute (limits.commands_per_minute)"
                        )
                        self.__run_in_background(self.__tell_limit(message))
                    break
                self.__told.discard(message.sender)
                line = line[len(self.command_prefix) :]
                line = line.lstrip()
                if line != "":
                    refused = await self.plugin_loader.run_command(line, message, tell_refusal=not refused) == 2 or refused

        else:
            # no commands found, pass the message to the hooks
            await self.plugin_loader.run_hooks(message)

    def __command_lines(self, msg: str) -> list[str]:
        """
        :param msg: the body of a message
        :return: its paragraphs starting with the command prefix
        """

        return [line for line in msg.split("\n\n") if line.startswith(self.command_prefix)]

    async def on_reaction(self, reaction: Reaction) -> None:
        # Ignore reactions from ourselves
        if reaction.sender == self.backend.user_id:
            return
        await self.plugin_loader.run_hooks(reaction)
        await self.plugin_loader.run_buttons(reaction, lambda: self.__allowed(reaction.sender, self.__commands))

    def __allowed(self, user_id: str, limiter: Limiter) -> bool:
        return user_id in (self.config.botmasters or []) or limiter.allow(user_id)

    async def __tell_limit(self, message: Message) -> None:
        seconds: int = self.__commands.wait_seconds(message.sender)
        with contextlib.suppress(MatrixRequestError):
            # logged by the backend
            await send_text(self.backend, message.room_id, f"That's too many commands at once, please wait {seconds}s.")

    async def on_invite(self, room_id: str, inviter: str, is_direct: bool) -> None:
        """
        Decides whether to join the room, which is only done if
        - the inviter is a botmaster or no botmasters are configured,
        - it is an invite to a direct chat with the inviter, or
        - the room is the replacement of a room upgraded by a botmaster.
        Unauthorised invites are rejected without joining the room.
        """

        logger.info(f"Got invite to {room_id} from {inviter}.")
        upgrader = self.plugin_loader.room_upgrader
        authorised: bool = not self.config.botmasters or inviter in self.config.botmasters
        if not self.__allowed(inviter, self.__invites):
            logger.warning(f"Rejecting invite to {room_id} from {inviter}: more than {self.config.invites_per_hour} per hour (limits.invites_per_hour)")
            self.__run_in_background(self.backend.leave(room_id))
            return

        if authorised and upgrader and upgrader.is_replacement(room_id):
            # joined and verified by the upgrader. Which room it replaces is only known once it has been joined
            self.__set_direct_chat(room_id, "")
            upgrader.invited(room_id, authorised=True)

        # joining and leaving may have to wait for the homeserver's rate limits, which must not delay the processing of the
        # sync response
        elif authorised:
            # invited again by a botmaster, e.g. after leaving it
            self.__set_direct_chat(room_id, None)
            self.__run_in_background(self.join_room(room_id))

        elif is_direct:
            # also needs requests to check the room
            self.__run_in_background(self.handle_direct_invite(room_id, inviter))

        else:
            self.__run_in_background(self.reject_invite(room_id, inviter))

    def __run_in_background(self, coroutine):
        task: asyncio.Task = asyncio.create_task(coroutine)
        self.__tasks.add(task)
        task.add_done_callback(self.__tasks.discard)

    async def handle_direct_invite(self, room_id: str, inviter: str):
        """
        Join a direct chat. Whether an invite is marked as direct is up to the inviter, so the room is only joined if the
        inviter is its only member, which is checked using the room summary. The summary doesn't tell about invited
        members, e.g. if a DM has been started with several people at once, so they're checked after joining and again a few
        seconds later, and the room
        is left again if it isn't a direct chat. If the summary isn't available, e.g. because the homeserver doesn't support
        it or can't get it for rooms on other servers, only the check after joining is done.
        :param room_id: the room the bot has been invited to
        :param inviter: sender of the invite
        :return:
        """

        limit: int = self.config.direct_chats_per_user
        joined: list[str] = self.backend.rooms()
        chats: int = sum(1 for chat_id, user_id in self.__direct_chats.items() if user_id == inviter and roommap.resolve(chat_id) in joined)
        if limit and chats >= limit:
            logger.warning(f"Rejecting invite to {room_id} from {inviter}: they have {chats} direct chats with the bot (limits.direct_chats_per_user)")
            await self.reject_invite(room_id, inviter)
            return

        member_count: int | None = await self.backend.joined_member_count(room_id, inviter)
        if member_count is not None and member_count != 1:
            logger.warning(f"{room_id} is not a direct chat, it has {member_count} members.")
            await self.reject_invite(room_id, inviter)
            return

        if member_count is None:
            logger.info(f"Could not get the summary of {room_id}, joining to verify that it is a direct chat.")
        if not await self.join_room(room_id):
            return
        self.__set_direct_chat(room_id, inviter)
        if await self.leave_if_not_direct(room_id) is False:
            # the server sends the invites of a new room one after another, the bot's may have been the first
            await asyncio.sleep(DIRECT_CHAT_RECHECK_SECONDS)
            await self.leave_if_not_direct(room_id)

    async def leave_if_not_direct(self, room_id: str) -> bool:
        """
        Leave a room which has been joined as a direct chat, unless the bot and the inviter are its only members, counting
        both joined and invited members
        :param room_id: the joined room
        :return: True, if the room has been left. False if it is a direct chat or couldn't be left, so that it's checked
        again later
        """

        try:
            state: list[dict] = await self.backend.room_state(room_id)
        except MatrixRequestError as err:
            logger.warning(f"Leaving {room_id}, as its members couldn't be checked: {err}")
            return await self.backend.leave(room_id)

        members: set[str] = {
            event.get("state_key")
            for event in state
            if event.get("type") == "m.room.member" and event.get("content", {}).get("membership") in ["join", "invite"]
        }
        if len(members) > 2:
            logger.warning(f"Leaving {room_id} due to unauthorised invite, it is not a direct chat ({len(members)} joined or invited members).")
            return await self.backend.leave(room_id)
        return False

    async def join_room(self, room_id: str) -> bool:
        """
        :param room_id: the room to join
        :return: True, if the room has been joined
        """

        if self.plugin_loader.room_upgrader:
            # an earlier invite to the room may have been unauthorised
            self.plugin_loader.room_upgrader.cancel_rejection(room_id)

        try:
            await self.backend.join(room_id)
        except MatrixRequestError as err:
            logger.error(f"Error joining room {room_id}: {err}")
            return False
        logger.info(f"Joined {room_id}")
        return True

    async def reject_invite(self, room_id: str, inviter: str):
        upgrader = self.plugin_loader.room_upgrader
        if upgrader and upgrader.follow:
            # the room may be the replacement of an upgraded room, which we only know after processing the whole sync
            upgrader.defer_rejection(room_id)
        else:
            logger.warning(f"Rejecting invite to {room_id} from {inviter} due to unauthorised invite.")
            await self.backend.leave(room_id)
