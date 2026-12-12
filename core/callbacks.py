import asyncio

from nio import JoinError, MatrixRoom, RoomGetStateResponse, ReactionEvent, InviteEvent, InviteMemberEvent, RoomMessageNotice, RoomMessageText

import logging

from core import smith_host
from core.chat_functions import get_new_content, is_replacement
from core.loadedplugin import Origin
from core.membership import join, leave
from core.pluginloader import PluginLoader
from core.roomsummary import get_joined_member_count

logger = logging.getLogger(__name__)

# time after joining a direct chat until its members are checked again
DIRECT_CHAT_RECHECK_SECONDS = 10


class Callbacks:
    def __init__(self, client, config, plugin_loader):
        """
        Args:
            client (nio.AsyncClient): nio client used to interact with matrix

            config (Config): Bot configuration parameters
        """
        self.client = client
        self.config = config
        self.command_prefix = config.command_prefix
        self.plugin_loader: PluginLoader = plugin_loader
        # set if devices that aren't cross-signed are excluded (core.devicetrust)
        self.device_trust = None
        # references to running tasks, without them they might be garbage-collected before they're done
        self.__tasks: set[asyncio.Task] = set()

    @staticmethod
    def __log_message(room: MatrixRoom, event: RoomMessageText | RoomMessageNotice):
        """Log a message or notice at DEBUG, replacing matrix-nio's line about handling it (see core.config.NioLogFilter)"""
        kind: str = "Notice" if isinstance(event, RoomMessageNotice) else "Message"
        logger.debug(f"{kind} in {room.room_id} ({room.display_name}) from {event.sender}: {event.body}")

    async def notice(self, room: MatrixRoom, event: RoomMessageNotice):
        """Callback for notices, which are only logged and counted for expiring hooks: commands and hooks are only run for messages"""
        self.__log_message(room, event)
        self.plugin_loader.count_message(room.room_id, event.event_id, event.sender, is_replacement(event))

    async def message(self, room: MatrixRoom, event: RoomMessageText):
        """Callback for when a message event is received

        Args:
            room (nio.rooms.MatrixRoom): The room the event came from

            event (nio.events.room_events.RoomMessageText): The event defining the message

        """
        # Extract the message text
        msg: str = event.body
        self.__log_message(room, event)
        # before running the hooks, so that a message doesn't count towards the expiration of hooks it adds itself
        self.plugin_loader.count_message(room.room_id, event.event_id, event.sender, is_replacement(event))

        # Ignore messages from ourselves
        if event.sender == self.client.user:
            return
        if self.device_trust and not await self.device_trust.sender_is_cross_signed(room, event):
            return
        # edits (MSC2676) are only passed to the hooks for them: they would run commands a second time
        if is_replacement(event):
            has_commands: bool = bool(self.__command_lines(get_new_content(event).get("body") or ""))
            self.plugin_loader.run_replace_hooks(smith_host.edit(room.room_id, event), Origin(room, event), has_commands)
            return

        # check if the whole message contains a line with a command
        # if so, run all lines with commands
        # otherwise, pass the message as a whole to the hooks
        command_lines: list[str] = self.__command_lines(msg)
        message = smith_host.message(room.room_id, event)
        origin = Origin(room, event)

        if command_lines:
            # we actually found lines containing commands
            for line in command_lines:
                line = line[len(self.command_prefix) :]
                line = line.lstrip()
                if line != "":
                    await self.plugin_loader.run_command(line, message, origin)

        else:
            # no commands found, pass the message to the hooks
            await self.plugin_loader.run_hooks(message, origin)

    def __command_lines(self, msg: str) -> list[str]:
        """
        :param msg: the body of a message
        :return: its paragraphs starting with the command prefix
        """

        return [line for line in msg.split("\n\n") if line.startswith(self.command_prefix)]

    async def reaction(self, room: MatrixRoom, event: ReactionEvent):
        """
        Callback for when a reaction is received
        :param room: nio.rooms.MatrixRoom: the room the event came from
        :param event: nio.events.room_events.ReactionEvent: the event defining the reaction
        :return:
        """

        # Ignore reactions from ourselves
        if event.sender == self.client.user:
            return
        if self.device_trust and not await self.device_trust.sender_is_cross_signed(room, event):
            return

        reaction = smith_host.reaction(room.room_id, event)
        origin = Origin(room, event)
        await self.plugin_loader.run_hooks(reaction, origin)
        await self.plugin_loader.run_buttons(reaction, origin)

    async def invite(self, room: MatrixRoom, event: InviteEvent):
        """
        Callback for when an invite is received. Decides whether to join the room, which is only done if
        - the room is the replacement of an upgraded room,
        - the inviter is a botmaster or no botmasters are configured, or
        - it is an invite to a direct chat with the inviter.
        Unauthorised invites are rejected without joining the room.
        """

        # an invite consists of several events with different senders, only the invitation of the bot itself matters
        if not isinstance(event, InviteMemberEvent) or event.state_key != self.client.user_id or event.membership != "invite":
            return

        logger.info(f"Got invite to {room.room_id} from {event.sender}.")
        upgrader = self.plugin_loader.room_upgrader

        if upgrader and upgrader.is_replacement(room.room_id):
            # joined and verified by the upgrader
            upgrader.invited(room.room_id)

        # joining and leaving may have to wait for the homeserver's rate limits, which must not delay the processing of the
        # sync response
        elif not self.config.botmasters or event.sender in self.config.botmasters:
            self.__run_in_background(self.join_room(room.room_id))

        elif event.content.get("is_direct") is True:
            # also needs requests to check the room
            self.__run_in_background(self.handle_direct_invite(room.room_id, event.sender))

        else:
            self.__run_in_background(self.reject_invite(room.room_id, event.sender))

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

        member_count: int | None = await get_joined_member_count(self.client, room_id, inviter)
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

        response = await self.client.room_get_state(room_id)
        if not isinstance(response, RoomGetStateResponse):
            logger.warning(f"Leaving {room_id}, as its members couldn't be checked: {response}")
            return await leave(self.client, room_id)

        members: set[str] = {
            event.get("state_key")
            for event in response.events
            if event.get("type") == "m.room.member" and event.get("content", {}).get("membership") in ["join", "invite"]
        }
        if len(members) > 2:
            logger.warning(f"Leaving {room_id} due to unauthorised invite, it is not a direct chat ({len(members)} joined or invited members).")
            return await leave(self.client, room_id)
        return False

    async def join_room(self, room_id: str) -> bool:
        """
        :param room_id: the room to join
        :return: True, if the room has been joined
        """

        if self.plugin_loader.room_upgrader:
            # an earlier invite to the room may have been unauthorised
            self.plugin_loader.room_upgrader.cancel_rejection(room_id)

        result = await join(self.client, room_id)
        if isinstance(result, JoinError):
            logger.error(f"Error joining room {room_id}: {result.message}")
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
            await leave(self.client, room_id)
