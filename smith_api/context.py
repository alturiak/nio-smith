"""The contexts handed to the handlers of plugins"""

import logging
from typing import Any

from smith_api.host import Host, SendOptions
from smith_api.types import Event, Message, Room, SentMessage, User


class Bot:
    """What plugins may know about the bot"""

    def __init__(self, host: Host):
        self.__host: Host = host

    @property
    def user_id(self) -> str:
        return self.__host.user_id

    @property
    def command_prefix(self) -> str:
        return self.__host.command_prefix


class Context:
    """
    What every handler gets

    :param config: the plugin's configuration, an instance of the class it declares, None if it declares none
    :param bot: the bot's user id and command prefix
    :param log: the plugin's logger
    """

    def __init__(self, host: Host, plugin_name: str, config: Any):
        self._host: Host = host
        self.config: Any = config
        self.bot: Bot = Bot(host)
        self.log: logging.Logger = logging.getLogger(f"plugins.{plugin_name}")

    async def send(
        self,
        room_id: str,
        text: str,
        *,
        notice: bool = True,
        markdown: bool = True,
        expanded: str = "",
        link_previews: bool = True,
        mention_room: bool = False,
        mentions: bool = True,
        delay: int = 0,
    ) -> SentMessage:
        """
        Send a message or notice to a room

        :param room_id: the room
        :param text: Markdown, unless markdown is False
        :param notice: send a notice (default), which clients don't notify about, or a message
        :param markdown: convert the text from Markdown to HTML
        :param expanded: Markdown only shown after expanding the message, e.g. details below a summary
        :param link_previews: whether clients may show previews of links in the message
        :param mention_room: whether the message mentions the whole room (`@room`), notifying all its members
        :param mentions: whether the users linked in the message are mentioned, notifying them
        :param delay: milliseconds to show the bot as typing before a message (not a notice) is sent, at most 1000
        :return: the sent message, e.g. to edit it later
        :raises MatrixRequestError: if it couldn't be sent
        """

        options = SendOptions(
            notice=notice, markdown=markdown, expanded=expanded, link_previews=link_previews, mention_room=mention_room, mentions=mentions, delay=delay
        )
        event_id: str = await self._host.send(room_id, text, options)
        return SentMessage(self._host, room_id, event_id, notice=notice)


class RoomContext(Context):
    """
    What handlers of commands and events get

    :param room: the room of the command or event
    :param sender: who sent it
    """

    def __init__(self, host: Host, plugin_name: str, config: Any, room_id: str, sender: str):
        super().__init__(host, plugin_name, config)
        self.room: Room = Room(host, room_id)
        self.sender: User = User(host, sender, room_id)

    async def reply(
        self,
        text: str,
        *,
        notice: bool = True,
        markdown: bool = True,
        expanded: str = "",
        link_previews: bool = True,
        mention_room: bool = False,
        mentions: bool = True,
        delay: int = 0,
    ) -> SentMessage:
        """Send a message or notice to the room of the command or event, see send()"""

        return await self.send(
            self.room.id,
            text,
            notice=notice,
            markdown=markdown,
            expanded=expanded,
            link_previews=link_previews,
            mention_room=mention_room,
            mentions=mentions,
            delay=delay,
        )


class CommandContext(RoomContext):
    """
    What handlers of commands get

    :param event: the message containing the command
    :param command: the name of the command, as declared
    :param args: the arguments as given, split at whitespace, also passed to the handler converted to its parameters
    """

    def __init__(self, host: Host, plugin_name: str, config: Any, event: Message, command: str, args: list[str]):
        super().__init__(host, plugin_name, config, event.room_id, event.sender)
        self.event: Message = event
        self.command: str = command
        self.args: list[str] = args


class EventContext[E: Event](RoomContext):
    """
    What handlers of events get

    :param event: the event
    :param context: the context stored for the event the event relates to, e.g. the notices posted about a message for its
                    edits, None if there's none
    """

    def __init__(self, host: Host, plugin_name: str, config: Any, event: E, context: Any = None):
        super().__init__(host, plugin_name, config, event.room_id, event.sender)
        self.event: E = event
        self.context: Any = context


class TimerContext(Context):
    """What handlers of timers get"""
