"""
What the core sees of the Matrix client: one instance for the bot, implemented with matrix-nio (core/nio_backend.py) and
with the Rust module (core/rust_backend.py), which the bot always runs on since v0.3.0. The plugin loader, the callbacks,
room upgrades and the services of plugins (core/smith_host.py) are built on it, none of them talks to the client directly.

Events cross the boundary once, converted to the types of `smith_api` (core/events.py), and are handed to an `EventSink`.
Failed requests raise `smith_api.errors.MatrixRequestError`, with the homeserver's error code if it sent one.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from smith_api.types import Message, Profile, Reaction


@dataclass(frozen=True)
class RoomInfo:
    """
    A room the bot is in, as of the last sync

    :param room_id: its id
    :param name: its name as clients show it, computed from its members if it has none
    :param version: its room version
    :param encrypted: whether it's encrypted
    :param member_count: the number of its members, joined and invited, as smith_api's Room.member_count
    :param named: whether it has a name or an address
    :param invited: its invited users' display names, the user id if there's none, by user id
    :param replacement_room: the room replacing it after a room upgrade (its tombstone), None if it hasn't been upgraded
    """

    room_id: str
    name: str
    version: str
    encrypted: bool
    member_count: int
    named: bool
    invited: dict[str, str] = field(default_factory=dict)
    replacement_room: str | None = None


class EventSink(ABC):
    """
    What the backend hands events to, implemented by core.callbacks.Callbacks. Events of the bot itself are handed over
    as well, messages and reactions the bot doesn't trust (see `matrix.exclude_insecure_devices`) aren't.
    """

    @abstractmethod
    async def on_message(self, message: Message) -> None:
        """A text message (`m.room.message` with msgtype `m.text`), also an edit"""

    @abstractmethod
    async def on_notice(self, notice: Message) -> None:
        """A notice (msgtype `m.notice`), also an edit"""

    @abstractmethod
    async def on_reaction(self, reaction: Reaction) -> None:
        """A reaction"""

    @abstractmethod
    async def on_invite(self, room_id: str, inviter: str, is_direct: bool) -> None:
        """
        An invite of the bot to a room, which it decides to join or reject

        :param is_direct: whether the inviter marked it as a direct chat
        """

    @abstractmethod
    async def on_sync(self) -> None:
        """Called after each sync, once its events have been handed over"""


class Backend(ABC):
    """The Matrix client of the bot"""

    # the client's name, rust, or nio in the release tests
    name: str

    @property
    @abstractmethod
    def user_id(self) -> str:
        """The bot's user id"""

    @property
    @abstractmethod
    def device_id(self) -> str:
        """The bot's device id"""

    @property
    def server_name(self) -> str:
        """The bot's homeserver, e.g. `aperturescience.com`"""
        return self.user_id.split(":", 1)[1]

    @property
    @abstractmethod
    def rate_limited(self) -> bool:
        """Whether the homeserver has rate-limited the bot's messages within the last minute"""

    # rooms, as of the last sync

    @abstractmethod
    def rooms(self) -> list[str]:
        """The rooms the bot has joined"""

    @abstractmethod
    def room(self, room_id: str) -> RoomInfo | None:
        """A room the bot has joined, None if it hasn't"""

    @abstractmethod
    def room_user_ids(self, room_id: str) -> list[str]:
        """The members of a room, joined and invited, empty if the bot hasn't joined it"""

    @abstractmethod
    def room_user_name(self, room_id: str, user_id: str) -> str | None:
        """The display name of a member of a room as clients show it there, None if the user isn't a member"""

    @abstractmethod
    async def power_level(self, room_id: str, user_id: str) -> int:
        """The power level of a user in a room, taking the creators of version 12 rooms into account, 0 for unknown rooms"""

    # sending

    @abstractmethod
    async def send(self, room_id: str, event_type: str, content: dict) -> str:
        """
        Send an event, encrypted in encrypted rooms, trying again as long as the homeserver rate-limits it. Events are sent
        one after another

        :return: its event id
        :raises MatrixRequestError: if it couldn't be sent, e.g. because the room is encrypted and encryption is disabled
        """

    @abstractmethod
    async def redact(self, room_id: str, event_id: str, reason: str = "", log_forbidden: bool = True) -> None:
        """
        Redact an event, trying again as long as the homeserver rate-limits it. Failures are logged

        :param log_forbidden: False if the caller logs it when the bot isn't allowed to redact the event (`M_FORBIDDEN`)
        :raises MatrixRequestError: if it couldn't be redacted
        """

    @abstractmethod
    async def typing(self, room_id: str, typing: bool, timeout: int = 30000) -> None:
        """Show the bot as typing in a room for up to timeout milliseconds, or stop showing it"""

    @abstractmethod
    async def upload(self, data: bytes, content_type: str, filename: str, encrypt: bool) -> tuple[str, dict | None]:
        """
        Upload a file

        :param encrypt: upload it encrypted, for an encrypted room
        :return: its `mxc://` address, and the keys to decrypt it (the `file` of an event without `url`) if it's encrypted
        :raises MatrixRequestError: if it couldn't be uploaded
        """

    @abstractmethod
    async def refresh_members(self, room_id: str) -> None:
        """Make sure the bot knows a room's current members and their devices, e.g. before posting to a room it has just joined"""

    # reading

    @abstractmethod
    async def get_event(self, room_id: str, event_id: str, decrypt: bool = True) -> dict | None:
        """
        An event of a room, as JSON

        :param decrypt: decrypt an encrypted event, and only return it if the bot trusts its sender's device. Without, it's
                        returned as received, enough for its sender and timestamp
        :return: the event, None if it couldn't be fetched or decrypted, or isn't trusted (logged)
        """

    @abstractmethod
    def replacements(self, room_id: str, event_id: str) -> AsyncIterator[dict]:
        """
        The edits of a message, newest first, decrypted if they could be, otherwise as received (`m.room.encrypted`),
        requested page by page as they're iterated

        :raises MatrixRequestError: if they couldn't be requested
        """

    @abstractmethod
    async def room_state(self, room_id: str) -> list[dict]:
        """
        The current state events of a room, requested from the homeserver

        :raises MatrixRequestError: if it couldn't be requested
        """

    @abstractmethod
    async def joined_members(self, room_id: str) -> dict[str, Profile]:
        """
        The joined members of a room, requested from the homeserver, with their display names and avatars in the room

        :raises MatrixRequestError: if they couldn't be requested
        """

    @abstractmethod
    async def profile(self, user_id: str) -> Profile:
        """
        A user's global profile

        :raises MatrixRequestError: if it couldn't be requested, with the HTTP status as `status`, e.g. 404 for a user without one
        """

    @abstractmethod
    async def resolve_alias(self, alias: str) -> str | None:
        """The room id of a room address (`#name:server`), None if there's no such room"""

    @abstractmethod
    async def joined_member_count(self, room_id: str, via_user_id: str) -> int | None:
        """
        The number of joined members of a room the bot hasn't joined, from its summary

        :param via_user_id: a member of the room, whose homeserver can be asked about it
        :return: the number, None if the homeserver couldn't tell
        """

    # membership

    @abstractmethod
    async def join(self, room_id: str, via: list[str] | None = None) -> None:
        """
        Join a room, trying again as long as the homeserver rate-limits it

        :param via: servers to ask about the room, if the bot's homeserver doesn't know it
        :raises MatrixRequestError: if it couldn't be joined
        """

    @abstractmethod
    async def leave(self, room_id: str) -> bool:
        """
        Leave a room, or reject an invite to it, trying again as long as the homeserver rate-limits it. A failure is logged
        as an error, as the bot stays in a room it should have left

        :return: True if it has been left
        """

    @abstractmethod
    async def forget(self, room_id: str) -> None:
        """
        Forget a room the bot has left: its copy of the room's history

        :raises MatrixRequestError: if it couldn't be forgotten
        """

    # running

    async def open(self) -> None:
        """
        Restore the client's state of the last run, e.g. the rooms, before the plugins are loaded

        :raises MatrixRequestError: if the client's store can't be opened
        :raises ConfigError: if the configuration doesn't fit the store, e.g. it isn't clear which of matrix-nio's stores to move
                             to matrix-rust-sdk from
        """

    @abstractmethod
    async def run(self, sink: EventSink) -> bool:
        """
        Log in and sync until the task is cancelled, logging in again after connection errors

        :param sink: receives the events
        :return: False if the bot couldn't log in
        """
