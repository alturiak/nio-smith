from typing import List

from core.bot_commands import Command
from nio import JoinError, MatrixRoom, ReactionEvent, InviteEvent, RoomMessageText

import logging

from core.pluginloader import PluginLoader

logger = logging.getLogger(__name__)


class Callbacks(object):
    def __init__(self, client, store, config, plugin_loader):
        """
        Args:
            client (nio.AsyncClient): nio client used to interact with matrix

            store (Storage): Bot storage

            config (Config): Bot configuration parameters
        """
        self.client = client
        self.store = store
        self.config = config
        self.command_prefix = config.command_prefix
        self.plugin_loader: PluginLoader = plugin_loader

    async def message(self, room: MatrixRoom, event: RoomMessageText):
        """Callback for when a message event is received

        Args:
            room (nio.rooms.MatrixRoom): The room the event came from

            event (nio.events.room_events.RoomMessageText): The event defining the message

        """
        # Extract the message text
        msg: str = event.body

        # Ignore messages from ourselves, ignore edits
        if event.sender == self.client.user or msg.startswith("* "):
            return

        logger.debug(f"Bot message received for room {room.display_name} | " f"{room.user_name(event.sender)}: {msg}")

        # check if the whole message contains a line with a command
        # if so, run all lines with commands
        # otherwise, pass the message as a whole to the hooks

        lines: List[str] = msg.split("\n\n")
        command_lines: List[str] = []
        line: str
        for line in lines:
            has_command_prefix = line.startswith(self.command_prefix)
            if has_command_prefix:
                command_lines.append(line)

        if command_lines:
            # we actually found lines containing commands
            for line in command_lines:
                line = line[len(self.command_prefix) :]
                line = line.lstrip()
                if line != "":
                    command = Command(self.client, self.store, self.config, line, room, event, self.plugin_loader)
                    await self.plugin_loader.run_command(command)

        else:
            # no commands found, pass the message to the hooks
            await self.plugin_loader.run_hooks(self.client, "m.room.message", room, event)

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

        await self.plugin_loader.run_hooks(self.client, "m.reaction", room, event)

    async def invite(self, room: MatrixRoom, event: InviteEvent):
        """Callback for when an invite is received. Join the room specified in the invite"""
        logger.info(f"Got invite to {room.room_id} from {event.sender}.")

        upgrader = self.plugin_loader.room_upgrader
        if upgrader:
            if upgrader.is_replacement(room.room_id):
                # joined and verified by the upgrader
                upgrader.invited(room.room_id)
                return
            if upgrader.is_rejection_pending(room.room_id):
                # this callback is called for every event of an invite, the invite has been found unauthorised already
                return

        # Only join when inviter is botmaster, botmasters are empty or room is DM
        if self.config.botmasters == [] or event.sender in self.config.botmasters or room.is_group:

            result = await self.client.join(room.room_id)
            if type(result) == JoinError:
                logger.error(f"Error joining room {room.room_id}: {result.message}")
            else:
                logger.info(f"Joined {room.room_id}")

            # room.is_group is not reliable before joining, verify:
            if not room.is_group or room.member_count > 2:
                # room is not a DM, check if we have been invited by botmaster or botmasters empty
                if not self.config.botmasters == [] and event.sender not in self.config.botmasters:
                    logger.warning(f"Leaving {room.display_name} ({room.room_id}) due to unauthorised invite.")
                    await self.client.room_leave(room.room_id)

        elif upgrader and upgrader.follow:
            # the room may be the replacement of an upgraded room, which we only know after processing the whole sync
            upgrader.defer_rejection(room.room_id)

        else:
            logger.warning(f"Rejecting invite to {room.display_name} ({room.room_id}) due to unauthorised invite.")
            await self.client.room_leave(room.room_id)
