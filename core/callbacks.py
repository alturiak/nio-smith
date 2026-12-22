import asyncio
import logging
from typing import Any
from core import events
from core.backend import Backend, EventSink
from core.pluginloader import PluginLoader
from smith_api.errors import MatrixRequestError
from smith_api.types import Message, Reaction

logger = logging.getLogger(__name__)

# time after joining a direct chat until its members are checked again
DIRECT_CHAT_RECHECK_SECONDS = 10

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

    async def on_sync(self) -> None:
        # the plugins' timers start after the first sync, once the bot is connected
        self.plugin_loader.start_scheduler()
        if self.plugin_loader.room_upgrader:
            await self.plugin_loader.room_upgrader.on_sync()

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
        await self.plugin_loader.run_buttons(reaction)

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

        if authorised and upgrader and upgrader.is_replacement(room_id):
            # joined and verified by the upgrader
            upgrader.invited(room_id, authorised=True)

        # joining and leaving may have to wait for the homeserver's rate limits, which must not delay the processing of the
        # sync response
        elif authorised:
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

        member_count: int | None = await self.backend.joined_member_count(room_id, inviter)
        if member_count is not None and member_count != 1:
            logger.warning(f"{room_id} is not a direct chat, it has {member_count} members.")
            await self.reject_invite(room_id, inviter)
            return

        if member_count is None:
            logger.info(f"Could not get the summary of {room_id}, joining to verify that it is a direct chat.")
        if await self.join_room(room_id) and await self.leave_if_not_direct(room_id) is False:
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
