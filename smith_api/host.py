"""
What the bot offers plugins, implemented by the core. Plugins don't use it directly, but through their contexts and the
types handed to them: it's the boundary that keeps plugins independent of the Matrix client the bot uses.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from smith_api.data import Data


@dataclass(frozen=True, kw_only=True)
class SendOptions:
    """
    How a message is sent

    :param notice: send it as a notice (`m.notice`), which clients don't notify about, instead of a message (`m.text`)
    :param markdown: convert the text from Markdown to HTML
    :param expanded: Markdown only shown after expanding the message, e.g. details below a summary
    :param link_previews: whether clients may show previews of links in the message
    :param mention_room: whether the message mentions the whole room (`@room`), notifying all its members
    :param mentions: whether the users linked in the message are mentioned, notifying them
    :param delay: milliseconds to show the bot as typing before a message (not a notice) is sent, at most 1000
    """

    notice: bool = True
    markdown: bool = True
    expanded: str = ""
    link_previews: bool = True
    mention_room: bool = False
    mentions: bool = True
    delay: int = 0


class Host(ABC):
    """
    The services of the bot, one instance per plugin

    :param plugin_name: the plugin's name
    :param config: the plugin's configuration, an instance of the class it declares, None if it declares none
    :param data: the plugin's data
    """

    def __init__(self, plugin_name: str, config: Any, data: Data):
        self.plugin_name: str = plugin_name
        self.config: Any = config
        self.data: Data = data

    @property
    @abstractmethod
    def user_id(self) -> str:
        """The bot's user id"""

    @property
    @abstractmethod
    def command_prefix(self) -> str:
        """The prefix of commands, e.g. `!`"""

    @abstractmethod
    async def send(self, room_id: str, text: str, options: SendOptions) -> str:
        """
        :return: the event id of the sent message
        :raises MatrixRequestError: if it couldn't be sent
        """

    @abstractmethod
    async def edit(self, room_id: str, event_id: str, text: str, options: SendOptions) -> None:
        """Replace the content of a message of the bot, if it differs"""

    @abstractmethod
    async def redact(self, room_id: str, event_id: str, reason: str = "") -> None:
        """:raises MatrixRequestError: if the event couldn't be redacted"""

    @abstractmethod
    async def react(self, room_id: str, event_id: str, key: str) -> str:
        """
        :return: the event id of the reaction
        :raises MatrixRequestError: if it couldn't be sent
        """

    @abstractmethod
    def room_name(self, room_id: str) -> str:
        """The name of a room as clients show it, its id if the bot doesn't know the room"""

    @abstractmethod
    async def display_name(self, room_id: str | None, user_id: str) -> str:
        """The display name of a user, in a room if given, the user id if there's none"""

    @abstractmethod
    async def power_level(self, room_id: str, user_id: str) -> int:
        """The power level of a user in a room, taking the creators of version 12 rooms into account"""
