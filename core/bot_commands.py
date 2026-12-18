from typing import Any


class Command:
    def __init__(self, client, config, command, room, event, plugin_loader):
        """A command made by a user, for plugins of the old interface

        Args:
            client (core.compat.client.CompatClient): the client plugins of the old interface get, nio-like

            config (Config): Bot configuration parameters

            command (str): The command and arguments

            room (core.compat.client.CompatRoom): The room the command was sent in, nio-like

            event (nio.RoomMessageText): The event describing the command, matrix-nio's class or its stand-in
        """
        self.client: Any = client
        self.config = config
        self.command = command
        self.room: Any = room
        self.event: Any = event
        self.args = self.command.split()[1:]
        self.plugin_loader = plugin_loader
