"""
The backend (core/backend.py) on the Rust module `smith_matrix` (rust/, on matrix-sdk), the bot's Matrix client.

The module keeps the client's state and keys in an SQLite store in `<store>/rust/`, so the rooms are known right after
a restart. Each sync returns its events with how the bot can trust their senders, which this module decides by
`matrix.exclude_insecure_devices`, and the rooms that changed, which are kept here for the backend's synchronous methods.
Sending, redacting, joining and leaving are retried here while the homeserver rate-limits them. On the first start
after running on matrix-nio, the bot moves from its matrix-nio device to a new one (core/rust_migration.py).

With `matrix.login: device_code`, the bot logs in to homeservers using OAuth 2.0 with the device authorization grant
(MSC4341): it logs a URL and a code, an admin opens the URL in a browser, logs in as the bot's account and approves.
With `matrix.login: browser`, it logs an address to approve the login at instead (the authorization code grant, MSC2964),
and the browser is sent to the bot afterwards (core/loginlistener.py). The access token is short-lived with both, the module
refreshes it and saves the session each time.
"""

import asyncio
import glob
import json
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, TypeVar

from core import events, homeserver, ratelimit, rust_migration, startuplog, storedjson
from core.backend import Backend, EventSink, RoomInfo
from core.loginlistener import LoginListener
from core.errors import ConfigError
from core.messages import text_content
from core.powerlevels import CREATOR_POWER_LEVEL
from core.verification_messages import NOT_DIRECT, NOT_SET_UP, OLD_ROOM, OLD_ROOM_FORBIDDEN, UNREADABLE_NOTICE, emoji_message
from core.version import VERSION
from smith_api.errors import MatrixConnectionError, MatrixRequestError
from smith_api.types import Profile

try:
    import smith_matrix
except ModuleNotFoundError:
    smith_matrix = None

logger = logging.getLogger(__name__)

T = TypeVar("T")

# the folder of matrix-rust-sdk's store, in the bot's store
STORE_FOLDER = "rust"
SYNC_TIMEOUT_MS = 30000
# how long to wait before syncing again after the homeserver couldn't be reached
RECONNECT_SECONDS = 15
# failed logins, e.g. while the homeserver restarts, are tried again this often, this many seconds apart
LOGIN_RETRIES = 5
LOGIN_RETRY_SECONDS = 60
# pauses before asking for the approval of an OAuth 2.0 login again, after the last code or address expired without it:
# growing, so an unattended bot doesn't keep asking every few minutes, the last one repeated
LOGIN_PAUSES: tuple[int, ...] = (0, 60, 300, 900, 3600)  # seconds
# how long to wait for the approval of a login with a browser
BROWSER_LOGIN_SECONDS = 1200
# how long to wait for the approval to replace the cross-signing keys on homeservers using OAuth 2.0, and how often to
# try again meanwhile
CROSS_SIGNING_APPROVAL_SECONDS = 1800
CROSS_SIGNING_APPROVAL_RETRY_SECONDS = 15
# retries of an event as long as the homeserver rate-limits it
SEND_RATELIMIT_RETRIES = 10
# retries of an event after other errors
SEND_ERROR_RETRIES = 3
SEND_ERROR_SECONDS = 3
# how long to wait for the keys of an inviter before joining their room anyway
KEY_QUERY_TIMEOUT = 10  # seconds
# loggers of the SDK whose records are routine for the bot, logged at DEBUG whatever their level:
# - every failed request, also those the bot handles itself (rate limits, rooms without a key backup, ...): the bot logs
#   failures that matter with their context
# - the event cache and the rooms' latest events, which the bot doesn't use: they complain about rooms they don't know yet
#   during the first sync, and about events they can't decrypt yet
ROUTINE_LOGGERS: tuple[str, ...] = ("matrix_sdk.http_client", "matrix_sdk.event_cache", "matrix_sdk.latest_events")
# senders of events the bot accepts with matrix.exclude_insecure_devices: unencrypted events (None) outside encrypted
# rooms, and events from devices cross-signed by their owners, whether the bot has verified the owner or not
TRUSTED: set[str | None] = {None, "verified", "unverified_identity"}
# the users the bot had verified whose identity has changed since: ignored until they verify the bot again (MSC4153)
CHANGED_IDENTITIES_FILE: str = "changed_identities.json"


def available() -> bool:
    """Whether the Rust module is installed"""
    return smith_matrix is not None


def check_version() -> None:
    """Warn if the installed module was built for another version of the bot, as their interface changes together"""

    module_version = getattr(smith_matrix, "__version__", "unknown")
    if module_version != VERSION:
        logger.warning(
            f"The module smith_matrix has version {module_version}, the bot {VERSION}: install the matching one with `pip install -r requirements.txt`, "
            "or build it from rust/ (see docs/SETUP.md)"
        )


def converted(err: Exception) -> MatrixRequestError:
    """A RequestError of the Rust module as MatrixRequestError, MatrixConnectionError if the homeserver couldn't be reached"""

    message, status, errcode, retry_after_ms = (list(err.args) + [None] * 4)[:4]
    cls = MatrixConnectionError if isinstance(err, smith_matrix.ConnectionError) else MatrixRequestError
    error = cls(str(message), status=status, errcode=errcode)
    error.retry_after_ms = retry_after_ms
    return error


async def call(request: Awaitable[T]) -> T:
    """Await a request of the Rust module, raising MatrixRequestError if it fails"""
    try:
        return await request
    except smith_matrix.RequestError as err:
        raise converted(err) from err
    finally:
        # the request refers to its error, and that to this call: without this, both and all they refer to, e.g. an image, stay
        # in memory until Python looks for such circles
        del request


class RustBackend(Backend):
    """The Matrix client of the bot on the Rust module"""

    name: str = "rust"

    def __init__(self, config: Any):
        """
        :param config: the bot's configuration (core.config.Config)
        """

        self.__config: Any = config
        self.store_path: str = os.path.join(config.store_filepath, STORE_FOLDER)
        self.client: Any = None
        # the joined rooms, as returned by the module (see snapshot() in rust/src/client.rs), by room id
        self.__rooms: dict[str, dict] = {}
        self.__sink: EventSink | None = None
        self.__reports_task: asyncio.Task | None = None
        # when the bot logged in again after its session ended (time.monotonic())
        self.__logged_in_again: float | None = None
        # the inviters of rooms the bot has been invited to, whose keys are queried before joining
        self.__inviters: dict[str, str] = {}
        # when the bot moved from matrix-nio (ms): events decrypted with imported keys are only trusted if they're older
        self.__migrated_at: int | None = None
        # senders and devices whose events are ignored, logged once each
        self.__ignored: set[tuple[str, str]] = set()
        self.__changed_identities_path: str = os.path.join(config.store_filepath, CHANGED_IDENTITIES_FILE)
        self.__changed_identities: list[str] = storedjson.read(self.__changed_identities_path, [])
        # the sync after moving from matrix-nio hands over what was sent in between, partly before the switch
        self.__catching_up: bool = False
        # the first sync after logging in as a new device has no token: its timeline holds the rooms' latest events, which
        # have been handled before or are too old, so they aren't handed over
        self.__initial_sync: bool = False
        # whether the encryption has been set up, or trying to has failed for good, and whether it has succeeded
        self.__encryption_ready: bool = False
        self.__encryption_set_up: bool = False
        self.__cross_signed: bool = False
        # references to running tasks, without them they might be garbage-collected before they're done
        self.__tasks: set[asyncio.Task] = set()

    # opening

    async def open(self) -> None:
        smith_matrix.set_log_level(logging.getLogger().getEffectiveLevel())
        self.__run_in_background(self.__forward_logs())
        config = self.__config
        # before opening the client, which sends the session's access token to matrix.homeserver_url
        await homeserver.warn_about_redirects(config.homeserver_url)
        if not os.path.exists(os.path.join(self.store_path, "session.json")):
            homeserver.forget(self.store_path)
        elif session_user := self.__session_user():
            await homeserver.check(self.store_path, session_user, config.user_id, config.homeserver_url, config.store_filepath)
        await self.__open_client()
        self.__migrated_at = rust_migration.migrated_at(self.store_path)
        if not self.client.logged_in and not self.client.previous_device_id:
            # before logging in as a new device: raises ConfigError if there's a matrix-nio store the bot hasn't moved from, or
            # it isn't clear which of matrix-nio's stores to move from
            rust_migration.check(config, self.store_path)
        if self.client.logged_in:
            self.__rooms = await call(self.client.room_snapshots())

    def __session_user(self) -> str | None:
        """The user the session in the store belongs to, None if there's none or it can't be read, which is reported when opening the client"""

        path: str = os.path.join(self.store_path, "session.json")
        try:
            with open(path) as file:
                session: dict = json.load(file)
            if "encrypted" in session:
                # not for others: reading would encrypt them, before it's clear that the passphrase opens the store
                session = json.loads(smith_matrix.read_secret(path, self.__config.store_passphrase))
            meta: dict = session.get("session", session)
            return str(meta.get("user", meta)["user_id"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, smith_matrix.RequestError):
            return None

    async def __open_client(self) -> None:
        config = self.__config
        try:
            self.client = await call(
                smith_matrix.Client.open(
                    config.homeserver_url,
                    self.store_path,
                    config.store_passphrase,
                    config.exclude_insecure_devices,
                    config.login_method,
                    bool(config.key_backup),
                )
            )
        except MatrixRequestError as err:
            if "store cipher" in str(err):
                raise ConfigError(
                    f"storage.store_passphrase isn't the one the store in {self.store_path} was created with, set it to that again. "
                    "It can't be changed for an existing store"
                ) from err
            raise

    async def __forward_logs(self) -> None:
        """Log the records of the module and the SDK, those of ROUTINE_LOGGERS at DEBUG"""
        while True:
            for level, name, message in await smith_matrix.next_logs():
                if name.startswith(ROUTINE_LOGGERS):
                    level = min(level, logging.DEBUG)
                logger_ = logging.getLogger(name)
                if logger_.isEnabledFor(level):
                    logger_.log(level, message)

    def __run_in_background(self, coroutine: Awaitable) -> asyncio.Task:
        task: asyncio.Task = asyncio.ensure_future(coroutine)
        self.__tasks.add(task)
        task.add_done_callback(self.__tasks.discard)
        return task

    @property
    def user_id(self) -> str:
        return (self.client.user_id if self.client is not None and self.client.logged_in else "") or self.__config.user_id

    @property
    def device_id(self) -> str:
        return self.client.device_id if self.client is not None else ""

    @property
    def rate_limited(self) -> bool:
        return ratelimit.is_ratelimited("send")

    # rooms

    def rooms(self) -> list[str]:
        return list(self.__rooms)

    def room(self, room_id: str) -> RoomInfo | None:
        room: dict | None = self.__rooms.get(room_id)
        if room is None:
            return None
        return RoomInfo(
            room_id=room_id,
            name=room["name"],
            version=room["version"],
            encrypted=room["encrypted"],
            member_count=room["member_count"],
            named=room["named"],
            invited={user_id: name for user_id, (membership, name) in room["members"].items() if membership == "invite"},
            replacement_room=room["replacement_room"],
        )

    def room_user_ids(self, room_id: str) -> list[str]:
        room: dict | None = self.__rooms.get(room_id)
        return list(room["members"]) if room else []

    def room_user_name(self, room_id: str, user_id: str) -> str | None:
        room: dict | None = self.__rooms.get(room_id)
        if room is None or user_id not in room["members"]:
            return None
        return room["members"][user_id][1] or user_id

    async def power_level(self, room_id: str, user_id: str) -> int:
        if room_id not in self.__rooms:
            return 0
        try:
            level: int | None = await call(self.client.power_level(room_id, user_id))
        except MatrixRequestError as err:
            logger.warning(f"Could not get the power level of {user_id} in {room_id}: {err}")
            return 0
        return CREATOR_POWER_LEVEL if level is None else level

    # sending

    async def __with_retries(self, request: Callable[[], Awaitable[T]], description: str, kind: str, max_retries: int = ratelimit.MAX_RETRIES) -> T:
        """
        Send a request, repeating it as long as the homeserver rate-limits it, up to max_retries times. Requests of the same
        kind wait for each other (see core/ratelimit.py)
        """

        async with ratelimit.queue(kind):
            retries: int = 0
            while True:
                try:
                    return await call(request())
                except MatrixRequestError as err:
                    if err.errcode != "M_LIMIT_EXCEEDED" or retries >= max_retries:
                        raise
                    retries += 1
                    ratelimit.limited(kind)
                    retry_after_ms: int | None = getattr(err, "retry_after_ms", None)
                    wait: float = ratelimit.wait_seconds(retry_after_ms / 1000 if retry_after_ms is not None else None)
                    source: str = "homeserver" if retry_after_ms is not None else "default"
                    logger.warning(f"Ratelimit hit trying to {description}, trying again in {wait:.1f}s ({source}, retry: {retries}/{max_retries}).")
                    await asyncio.sleep(wait)

    def __cannot_encrypt(self, room_id: str) -> bool:
        """Whether an event mustn't be sent to a room: it's encrypted or unknown, and encryption is disabled"""
        room: dict | None = self.__rooms.get(room_id)
        return not self.__config.enable_encryption and (room is None or room["encrypted"])

    async def send(self, room_id: str, event_type: str, content: dict) -> str:
        if self.__cannot_encrypt(room_id):
            logger.warning(f"Not sending {event_type} to {room_id}: the room is encrypted or unknown, and encryption is disabled (matrix.enable_encryption)")
            raise MatrixRequestError(f"Could not send {event_type} to {room_id}: the room is encrypted or unknown, and encryption is disabled")

        # the same transaction id for all attempts, so that the homeserver doesn't post an event twice if a response got lost
        transaction_id: str = str(uuid.uuid4())
        body: str = json.dumps(content)
        error_retries: int = 0
        while True:
            try:
                return await self.__with_retries(
                    lambda: self.client.send(room_id, event_type, body, transaction_id),
                    f"send {event_type} to {room_id}",
                    "send",
                    max_retries=SEND_RATELIMIT_RETRIES,
                )
            except MatrixRequestError as err:
                if err.errcode == "M_FORBIDDEN":
                    # e.g. the power level is too low, which doesn't change by trying again
                    logger.warning(f"Not allowed to send {event_type} to {room_id}: {err}")
                    raise
                if err.errcode == "M_TOO_LARGE":
                    logger.warning(f"Not sending {event_type} to {room_id}: the event is too large ({len(body.encode())} bytes of content). The event is lost!")
                    raise
                if err.errcode == "M_LIMIT_EXCEEDED" or error_retries >= SEND_ERROR_RETRIES:
                    logger.warning(f"Could not send {event_type} to {room_id}, giving up: {err}. The event is lost!")
                    raise
                error_retries += 1
                logger.warning(
                    f"Error sending {event_type} to {room_id}: {err}. Retrying in {SEND_ERROR_SECONDS}s (Retry: {error_retries}/{SEND_ERROR_RETRIES})."
                )
                await asyncio.sleep(SEND_ERROR_SECONDS)

    async def redact(self, room_id: str, event_id: str, reason: str = "", log_forbidden: bool = True) -> None:
        transaction_id: str = str(uuid.uuid4())
        try:
            # redactions count as messages, so they wait for the events being sent
            await self.__with_retries(lambda: self.client.redact(room_id, event_id, reason, transaction_id), f"redact {event_id} in {room_id}", "send")
        except MatrixRequestError as err:
            if log_forbidden or err.errcode != "M_FORBIDDEN":
                logger.warning(f"Could not redact {event_id} in {room_id}: {err}")
            raise

    async def typing(self, room_id: str, typing: bool, timeout: int = 30000) -> None:
        try:
            await call(self.client.typing(room_id, typing, timeout))
        except MatrixRequestError as err:
            logger.debug(f"Could not set typing in {room_id}: {err}")

    async def upload(self, data: bytes, content_type: str, filename: str, encrypt: bool) -> tuple[str, dict | None]:
        # without encryption, the file would be uploaded unencrypted before sending the event is refused
        if encrypt and not self.__config.enable_encryption:
            raise MatrixRequestError("Not uploading a file for an encrypted room or one that isn't known: encryption is disabled (matrix.enable_encryption)")
        url, keys = await call(self.client.upload(data, content_type, encrypt))
        return url, keys if encrypt else None

    async def refresh_members(self, room_id: str) -> None:
        room: dict | None = self.__rooms.get(room_id)
        if not room or not room["encrypted"]:
            return
        try:
            await call(self.client.sync_members(room_id))
        except MatrixRequestError as err:
            logger.debug(f"Could not refresh the members of {room_id}: {err}")

    # reading

    async def get_event(self, room_id: str, event_id: str, decrypt: bool = True) -> dict | None:
        try:
            result: dict = await call(self.client.get_event(room_id, event_id, decrypt))
        except MatrixRequestError as err:
            logger.warning(f"Could not get {event_id} in {room_id}: {err}")
            return None
        source: dict = result["event"]
        if not decrypt:
            return source
        if result["verification"] == "undecryptable" or source.get("type") == "m.room.encrypted":
            logger.warning(f"Could not decrypt {event_id} in {room_id}: {result.get('utd_reason')}")
            return None
        return source if self.__trusted(room_id, source, result["verification"]) else None

    async def replacements(self, room_id: str, event_id: str) -> AsyncIterator[dict]:
        token: str | None = None
        while True:
            page, token = await call(self.client.replacements(room_id, event_id, token))
            for item in page:
                # an edit from a device which isn't trusted doesn't count, as for messages
                if item["verification"] == "undecryptable" or self.__trusted(room_id, item["event"], item["verification"]):
                    yield item["event"]
            if not token:
                return

    async def room_state(self, room_id: str) -> list[dict]:
        return await call(self.client.room_state(room_id))

    async def joined_members(self, room_id: str) -> dict[str, Profile]:
        members: dict = await call(self.client.joined_members(room_id))
        return {user_id: Profile(user_id, info.get("display_name"), info.get("avatar_url")) for user_id, info in members.items()}

    async def profile(self, user_id: str) -> Profile:
        response: dict = await call(self.client.profile(user_id))
        return Profile(user_id, response.get("displayname"), response.get("avatar_url"))

    async def resolve_alias(self, alias: str) -> str | None:
        return await call(self.client.resolve_alias(alias))

    async def joined_member_count(self, room_id: str, via_user_id: str) -> int | None:
        via: str | None = via_user_id.split(":", 1)[1] if ":" in via_user_id else None
        try:
            return await call(self.client.joined_member_count(room_id, via))
        except MatrixRequestError as err:
            logger.warning(f"Could not get the summary of {room_id}: {err}")
            return None

    # membership

    async def join(self, room_id: str, via: list[str] | None = None) -> None:
        inviter: str | None = self.__inviters.pop(room_id, None)
        if inviter and self.__config.enable_encryption:
            # the SDK ignores verification requests from devices it doesn't know, e.g. sent right after creating a direct chat
            try:
                await asyncio.wait_for(call(self.client.query_keys(inviter)), KEY_QUERY_TIMEOUT)
            except (MatrixRequestError, TimeoutError) as err:
                logger.debug(f"Could not query the keys of {inviter} before joining {room_id}: {err!r}")
        description: str = f"join {room_id}" + (f" via {', '.join(via)}" if via else "")
        await self.__with_retries(lambda: self.client.join(room_id, via or []), description, "join")

    async def leave(self, room_id: str) -> bool:
        try:
            await self.__with_retries(lambda: self.client.leave(room_id), f"leave {room_id}", "leave")
        except MatrixRequestError as err:
            logger.error(f"Could not leave {room_id}: {err}")
            return False
        return True

    async def forget(self, room_id: str) -> None:
        await call(self.client.forget(room_id))

    # events

    def __identity_changed(self, user_id: str) -> None:
        """Ignore a user until they verify the bot again: the new identity may belong to someone else, e.g. their homeserver"""

        if user_id not in self.__changed_identities:
            self.__changed_identities.append(user_id)
            storedjson.write(self.__changed_identities_path, self.__changed_identities)
            logger.warning(
                f"The identity of {user_id}, whom the bot had verified, has changed: they have reset it, or someone else is using their account. "
                f"Their messages in encrypted rooms are ignored until they verify the bot again in a direct chat (MSC4153)."
            )

    async def __withdraw_verification(self, user_id: str) -> None:
        try:
            await call(self.client.withdraw_verification(user_id))
        except MatrixRequestError as err:
            logger.warning(f"Could not withdraw the verification of {user_id}: {err}")

    def __trusted(self, room_id: str, source: dict, verification: str | None, live: bool = False) -> bool:
        """
        Whether the bot trusts the sender of an event, always unless insecure devices are excluded
        :param live: whether a sync brought the event, instead of having been requested
        """

        sender: str = source.get("sender", "")
        if sender == self.user_id or not self.__config.exclude_insecure_devices:
            return True
        room: dict | None = self.__rooms.get(room_id)
        if verification is None:
            if not room or not room["encrypted"]:
                return True
            # sent unencrypted to an encrypted room, which doesn't tell from which device; some clients send reactions that way
            if source.get("type") == "m.reaction" and self.__config.accept_unencrypted_reactions:
                return True
            if (sender, "") not in self.__ignored:
                self.__ignored.add((sender, ""))
                logger.info(f"Ignoring unencrypted events in encrypted rooms like {room_id} from {sender}, as their device can't be checked (MSC4153).")
            else:
                logger.debug(f"Ignoring the unencrypted {source.get('type')} {source.get('event_id')} in {room_id} from {sender} (MSC4153)")
            return False
        if verification == "verification_violation":
            self.__run_in_background(self.__withdraw_verification(sender))
        if verification == "verification_violation" or (sender in self.__changed_identities and verification == "unverified_identity"):
            self.__identity_changed(sender)
            return False
        if verification in TRUSTED:
            return True
        # the time of a message is up to the server, so new ones don't count
        old: bool = not live or self.__catching_up
        if verification == "insecure_source" and old and self.__migrated_at and source.get("origin_server_ts", 0) < self.__migrated_at:
            # decrypted with a key imported from matrix-nio's store or the backup, sent before the switch
            return True
        if (sender, verification) not in self.__ignored:
            self.__ignored.add((sender, verification))
            if verification == "unsigned_device":
                reason = "it isn't cross-signed by its owner (MSC4153). Set matrix: exclude_insecure_devices: false to accept them."
            elif verification == "insecure_source":
                reason = "it was decrypted with a key from a backup or export, which doesn't prove who sent it."
            else:
                reason = f"its device can't be trusted ({verification})."
            logger.info(f"Ignoring events in encrypted rooms like {room_id} from a device of {sender}, as {reason}")
        else:
            logger.debug(f"Ignoring the {source.get('type')} {source.get('event_id')} in {room_id} from a device of {sender} ({verification})")
        return False

    async def __on_event(self, room_id: str, item: dict) -> None:
        source: dict = item["event"]
        verification: str | None = item["verification"]
        if verification == "undecryptable":
            logger.debug(f"Could not decrypt {source.get('event_id')} in {room_id} from {source.get('sender')}: {item.get('utd_reason')}")
            return
        if "state_key" in source or "event_id" not in source or "sender" not in source:
            return
        event_type: str | None = source.get("type")
        if event_type == "m.room.message":
            msgtype: Any = events.content(source).get("msgtype")
            if msgtype not in ("m.text", "m.notice"):
                return
            name: str = self.__rooms.get(room_id, {}).get("name", room_id)
            body: Any = events.content(source).get("body")
            logger.debug(
                f"{'Notice' if msgtype == 'm.notice' else 'Message'} in {room_id} ({name}) from {source['sender']}, {len(body) if isinstance(body, str) else 0} characters"
            )
            if msgtype == "m.notice":
                # notices are only counted, not passed to plugins, so their devices aren't checked
                await self.__sink.on_notice(events.message(room_id, source))
            elif self.__trusted(room_id, source, verification, live=True):
                await self.__sink.on_message(events.message(room_id, source))
        elif event_type == "m.reaction":
            if self.__trusted(room_id, source, verification, live=True) and (reaction := events.reaction(room_id, source)):
                await self.__sink.on_reaction(reaction)

    async def __on_invite(self, room_id: str, state: list[dict]) -> None:
        # an invite consists of several events with different senders, only the invitation of the bot itself matters
        # and is the only one. The other events come from the inviting server unchecked: with a second one, it could pretend
        # that someone else has invited the bot
        invites: list[dict] = [
            event for event in state if isinstance(event, dict) and event.get("type") == "m.room.member" and event.get("state_key") == self.user_id
        ]
        senders: set[str] = {str(event.get("sender", "")) for event in invites}
        if len(senders) > 1:
            logger.warning(f"Rejecting the invite to {room_id}, as it names several senders: {', '.join(sorted(senders))}")
            self.__run_in_background(self.leave(room_id))
            return
        invites = [event for event in invites if events.content(event).get("membership") == "invite"]
        if invites:
            self.__inviters[room_id] = invites[-1].get("sender", "")
            await self.__sink.on_invite(room_id, invites[-1].get("sender", ""), events.content(invites[-1]).get("is_direct") is True)

    async def __sync(self) -> None:
        """Sync once and hand over what the sync brought"""

        since: str | None = rust_migration.nio_sync_token(self.store_path)
        # with the complete state of the rooms, which the new client doesn't have yet
        response: dict = await call(self.client.sync(SYNC_TIMEOUT_MS, since, since is not None))
        if since:
            rust_migration.forget_sync_token(self.store_path)
            logger.info(f"Continued from the last sync of matrix-nio, handing over the {len(response['events'])} events since")
        initial: bool = self.__initial_sync
        self.__initial_sync = False
        self.__catching_up = since is not None
        await self.__on_sync(response, timeline=not initial)

    async def __on_sync(self, response: dict, timeline: bool = True) -> None:
        """
        :param timeline: whether to hand over the events, not the ones of a sync without a token
        """

        # the rooms first, so that the events' handlers see them as they are
        self.__rooms.update(response["rooms"])
        for room_id in response["left"]:
            self.__rooms.pop(room_id, None)
        for item in response["events"] if timeline else []:
            await self.__guarded(self.__on_event(item["room_id"], item), f"event {item['event'].get('event_id')} in {item['room_id']}")
        for invite in response["invites"]:
            await self.__guarded(self.__on_invite(invite["room_id"], invite["events"]), f"invite to {invite['room_id']}")
        await self.__guarded(self.__sink.on_sync(), "end of the sync")

    @staticmethod
    async def __guarded(handling: Awaitable[None], what: str) -> None:
        """
        Handle something a sync brought. Anyone can send events with any content, so one that can't be handled is logged and
        skipped: the exception would end the bot otherwise. An ended session or a lost connection is noticed by the next sync.
        """

        try:
            await handling
        except MatrixRequestError as err:
            logger.error(f"Could not handle {what}, skipping it: {err}")
        except Exception:
            logger.exception(f"Could not handle {what}, skipping it:")

    # the bot's encryption

    def __recovery_key(self) -> str | None:
        """The recovery key: matrix.recovery_key, otherwise the one in the store"""

        if self.__config.recovery_key:
            return self.__config.recovery_key
        try:
            return (self.client.read_secret(os.path.join(self.__config.store_filepath, "recovery_key")) or "").strip() or None
        except smith_matrix.RequestError as err:
            logger.error(f"Could not read the recovery key: {err.args[0]}")
            return None

    def __save_recovery_key(self, key: str) -> None:
        path: str = os.path.join(self.__config.store_filepath, "recovery_key")
        self.client.write_secret(path, key + "\n")
        if self.__config.store_passphrase:
            # it can't be read in the file
            logger.warning(
                f"Created the recovery key of {self.user_id}, encrypted with storage.store_passphrase in {os.path.abspath(path)}: with it, the "
                "bot's keys can be restored if its store is lost. Show it with `main.py --show-recovery-key` and keep a copy outside the store."
            )
            return
        logger.warning(
            f"Created the recovery key of {self.user_id} in {os.path.abspath(path)}: with it, the bot's keys can be restored if its store is "
            "lost. Keep a copy outside the store, it can be set as matrix.recovery_key."
        )

    async def __may_replace(self, what: str) -> bool:
        """
        Whether keys of the account the bot can't read may be replaced: if replace_cross_signing_keys is set or the bot is
        the account's only session, as other sessions would lose their cross-signing or couldn't read the backup anymore
        """

        if self.__config.replace_cross_signing_keys:
            logger.warning(f"Replacing the {what} of {self.user_id}, which the bot can't read, as replace_cross_signing_keys is set.")
            return True
        try:
            devices: list[dict] = await call(self.client.devices())
        except MatrixRequestError as err:
            logger.error(f"Could not list the sessions of {self.user_id}, so its {what} aren't replaced: {err}")
            return False
        others: list[dict] = [device for device in devices if device.get("device_id") != self.device_id]
        if not others:
            logger.warning(f"Replacing the {what} of {self.user_id}, which the bot can't read, as the bot is its only session.")
            return True
        sessions: str = ", ".join(f"{device.get('display_name') or 'unnamed'} ({device.get('device_id')})" for device in others)
        logger.error(
            f"{self.user_id} already has {what} the bot can't read, e.g. because it has been logged in with another client, and the account has "
            f"other sessions: {sessions}. Set its recovery key as matrix.recovery_key, log out the other sessions, or set "
            f"replace_cross_signing_keys to replace them."
        )
        return False

    async def __setup_encryption(self) -> None:
        """Make sure the bot has its cross-signing keys, its device is signed with them, and its keys are backed up"""

        client = self.client
        status: dict = await call(client.encryption_status())
        complete: bool = status["has_master"] and status["has_self_signing"] and status["has_user_signing"]
        recovery_key: str | None = self.__recovery_key()
        if not complete and status["identity_on_server"] and recovery_key:
            # e.g. after the store was lost
            try:
                await call(client.recover(recovery_key))
                status = await call(client.encryption_status())
                complete = status["has_master"] and status["has_self_signing"] and status["has_user_signing"]
                if complete:
                    logger.info("Restored the bot's cross-signing keys from secret storage")
            except MatrixRequestError as err:
                logger.warning(f"Could not restore the bot's cross-signing keys from secret storage: {err}")
        if not complete:
            if status["identity_on_server"] and not await self.__may_replace("cross-signing keys"):
                return
            if not await self.__bootstrap_cross_signing():
                return
            status = await call(client.encryption_status())
            logger.info(f"Uploaded new cross-signing keys, the master key is {status['master_key']}")
        try:
            await call(client.sign_own_device())
            self.__cross_signed = True
        except MatrixRequestError as err:
            logger.error(f"The bot's device {self.device_id} isn't signed with its cross-signing keys: {err}")
        if self.__config.key_backup:
            await self.__setup_backup(recovery_key)

    async def __bootstrap_cross_signing(self) -> bool:
        """
        Upload new cross-signing keys: with the bot's password, or after logging in with a device code, without it if the
        account has none yet, else once an admin approved replacing them in the account's settings (MSC4312)

        :return: whether the keys have been uploaded
        """

        client = self.client
        if not client.oauth_session:
            await call(client.bootstrap_cross_signing(self.__config.user_password))
            return True
        waited: int = 0
        logged_url: str | None = None
        while True:
            url: str | None = await call(client.bootstrap_cross_signing())
            if url is None:
                return True
            if waited >= CROSS_SIGNING_APPROVAL_SECONDS:
                logger.error(f"Replacing the cross-signing keys of {self.user_id} hasn't been approved in time, the bot's device isn't cross-signed")
                return False
            if url != logged_url:
                logged_url = url
                where: str = f"at {url}" if url else "in the account's settings on the homeserver's login page"
                logger.warning(
                    f"Replacing the cross-signing keys of {self.user_id} needs an admin's approval: log in as {self.user_id} {where} and allow "
                    f"resetting the cross-signing keys, the bot tries again every {CROSS_SIGNING_APPROVAL_RETRY_SECONDS}s for "
                    f"{CROSS_SIGNING_APPROVAL_SECONDS // 60} minutes"
                )
            await asyncio.sleep(CROSS_SIGNING_APPROVAL_RETRY_SECONDS)
            waited += CROSS_SIGNING_APPROVAL_RETRY_SECONDS

    async def __setup_backup(self, recovery_key: str | None) -> None:
        """Make sure secret storage holds the bot's keys and its room keys are backed up, with a recovery key"""

        client = self.client
        status: dict = await call(client.encryption_status())
        if status["recovery"] == "Enabled":
            return
        if recovery_key and (status["recovery"] == "Incomplete" or status["backup_on_server"]):
            try:
                await call(client.recover(recovery_key))
                status = await call(client.encryption_status())
                if status["recovery"] == "Enabled":
                    logger.info("Backing up the bot's room keys to the existing key backup")
                    return
            except MatrixRequestError as err:
                logger.warning(
                    f"{'matrix.recovery_key' if self.__config.recovery_key else 'The recovery key'} doesn't open the secret storage of {self.user_id}: {err}"
                )
        if status["recovery"] == "Disabled" and not status["backup_on_server"]:
            if self.__config.recovery_key:
                logger.error(f"Not backing up the bot's keys: matrix.recovery_key is set, but {self.user_id} has no secret storage.")
                return
            self.__save_recovery_key(await call(client.enable_recovery()))
            return
        # secret storage or a backup the bot can't read
        if self.__config.recovery_key:
            logger.error(f"Not backing up the bot's keys: matrix.recovery_key doesn't match the secret storage of {self.user_id}.")
            return
        if await self.__may_replace("secret storage and key backup"):
            self.__save_recovery_key(await call(client.reset_recovery()))

    # verification

    def __current_direct_chat(self, room_id: str, user_id: str) -> str:
        """The newest replacement of a room that is still a direct chat with the user, the room itself if there is none"""

        seen: set[str] = {room_id}
        while True:
            replacement_id: str | None = self.__rooms.get(room_id, {}).get("replacement_room")
            replacement: dict | None = self.__rooms.get(replacement_id) if replacement_id else None
            if replacement is None or replacement_id in seen or set(replacement["members"]) != {self.user_id, user_id}:
                return room_id
            seen.add(replacement_id)
            room_id = replacement_id

    async def __post(self, room_id: str, message: str) -> bool:
        try:
            await self.send(room_id, "m.room.message", text_content(message, notice=True))
            return True
        except MatrixRequestError:
            return False

    async def __on_verification(self, report: dict) -> None:
        kind: str = report["kind"]
        room_id: str = report["room_id"]
        user_id: str = report["user_id"]
        if kind == "refused_to_device":
            logger.info(f"Refusing verification by {user_id} outside a direct chat")
        elif kind == "refused_not_direct":
            logger.warning(f"Refusing verification by {user_id}, {room_id} is not a direct chat ({report.get('members')} members).")
            await self.__post(room_id, NOT_DIRECT)
        elif kind == "refused_not_set_up":
            logger.warning(f"Refusing verification by {user_id}, the bot has no cross-signing keys (see above).")
            await self.__post(room_id, NOT_SET_UP)
        elif kind == "refused_methods":
            logger.info(f"Refusing verification by {user_id}, their client doesn't offer emoji")
        elif kind == "requested":
            logger.info(f"{user_id} requested verification in {room_id}")
            room: dict = self.__rooms.get(room_id, {})
            if self.__config.exclude_insecure_devices and room.get("encrypted") and not report.get("device_cross_signed"):
                # the verification goes on, in case the device is cross-signed in the meantime
                logger.warning(
                    f"The device {report.get('device_id')} {user_id} requested verification with in {room_id} isn't cross-signed by them, so it "
                    f"doesn't get the keys to read the bot's answers in the encrypted room (MSC4153), and the verification won't finish. They have "
                    f"to verify this session with their other ones or their recovery key first."
                )
                try:
                    content: str = json.dumps(text_content(UNREADABLE_NOTICE, notice=True))
                    await call(self.client.send_unencrypted(room_id, "m.room.message", content, str(uuid.uuid4())))
                except MatrixRequestError as err:
                    logger.warning(f"Could not send an unencrypted notice to {room_id}: {err}")
        elif kind == "emoji":
            message: str = emoji_message([(symbol, name) for symbol, name in report["emoji"]])
            await self.__post(room_id, message)
            current_room_id: str = self.__current_direct_chat(room_id, user_id)
            if current_room_id != room_id:
                # clients may still consider the old room the direct chat, while the user reads the new one
                logger.info(f"{room_id} has been replaced by {current_room_id}, posting the emoji there too")
                await self.__post(current_room_id, OLD_ROOM.format(room_id=room_id) + message)
        elif kind == "identity_changed":
            self.__identity_changed(user_id)
        elif kind == "done":
            if user_id in self.__changed_identities:
                self.__changed_identities.remove(user_id)
                storedjson.write(self.__changed_identities_path, self.__changed_identities)
            logger.info(f"{user_id} has verified the bot with their device {report.get('device_id')}")
        elif kind == "cancelled":
            logger.info(f"The verification with {user_id} was cancelled: {report.get('reason')}")
        elif kind == "error":
            logger.warning(f"Verification with {user_id} failed: {report.get('error')}")
            current_room_id = self.__current_direct_chat(room_id, user_id)
            if current_room_id != room_id:
                # e.g. an upgraded room, where the bot's power level is too low to post since the upgrade
                await self.__post(current_room_id, OLD_ROOM_FORBIDDEN.format(room_id=room_id))

    async def __verification_reports(self) -> None:
        while True:
            report: dict | None = await self.client.next_report()
            if report is None:
                return
            try:
                await self.__on_verification(report)
            except Exception:
                logger.exception(f"Error handling the verification report {report}")

    # running

    async def __log_in(self, device_id: str | None = None) -> bool:
        """
        Log in as configured by matrix.login
        :param device_id: log in as this device, keeping its keys, instead of as a new one
        :return: False if the bot can't log in this way, or the login was denied
        """

        config = self.__config
        if config.login_method == "password":
            await call(self.client.login(config.user_id, config.user_password, config.device_name, device_id))
            return True
        return await self.__oauth_login(device_id)

    async def __oauth_login(self, device_id: str | None) -> bool:
        """Log in with OAuth 2.0, see __log_in(): wait for an admin's approval, asking again when the code or address expires"""

        config = self.__config
        browser: bool = config.login_method == "browser"
        if browser and not await call(self.client.browser_login_supported()):
            logger.error(
                f"{config.homeserver_url} doesn't offer logging in with a browser (OAuth 2.0), set matrix.login: password if it accepts the bot's password"
            )
            return False
        if not browser and not await call(self.client.device_login_supported()):
            logger.error(
                f"{config.homeserver_url} doesn't offer logging in with a device code (the OAuth 2.0 device authorization grant), "
                f"set matrix.login: password if it accepts the bot's password, or matrix.login: browser if it uses OAuth 2.0"
            )
            return False
        expired: int = 0
        while True:
            try:
                await (self.__browser_login(device_id) if browser else self.__device_login(device_id))
                break
            except OSError as err:
                logger.error(f"Can't listen on port {config.login_port} of 127.0.0.1 for the login, set another matrix.login_port or leave it out: {err}")
                return False
            except MatrixRequestError as err:
                if err.errcode == "access_denied":
                    logger.error(f"The login of the bot as {config.user_id} has been denied")
                    return False
                if err.errcode == "wrong_account":
                    logger.error(
                        f"{err}, the bot has logged out again: start it again, and log in as {config.user_id} in the browser, e.g. in a private window"
                    )
                    if device_id is None:
                        self.__delete_client_store()
                    return False
                if err.errcode != "expired_token":
                    raise
            pause: int = LOGIN_PAUSES[min(expired, len(LOGIN_PAUSES) - 1)]
            expired += 1
            pause_minutes: int = pause // 60
            later: str = f" in {pause_minutes} minute{'' if pause_minutes == 1 else 's'}" if pause else ""
            logger.warning(f"The {'address' if browser else 'code'} expired without approval, the bot requests a new one{later}")
            await asyncio.sleep(pause)
        try:
            # named after the client registered with the OAuth 2.0 server otherwise
            await call(self.client.set_device_name(self.device_id, config.device_name))
        except MatrixRequestError as err:
            logger.warning(f"Could not rename the bot's device {self.device_id} to {config.device_name}: {err}")
        return True

    async def __device_login(self, device_id: str | None) -> None:
        """Log in with the device authorization grant (MSC4341): log a URL and a code, wait until an admin approved the login"""

        config = self.__config
        codes: dict = await call(self.client.start_device_login(config.device_name, device_id))
        complete: str | None = codes.get("verification_uri_complete")
        minutes: int = max(1, round(codes["expires_in"] / 60))
        logger.warning(
            f"Log in the bot as {config.user_id}: open {codes['verification_uri']} in a browser, log in as {config.user_id} and enter the code "
            f"{codes['user_code']}"
            + (f" (or open {complete}, which includes the code)" if complete else "")
            + f", within {minutes} minute{'' if minutes == 1 else 's'}"
        )
        await call(self.client.finish_device_login(config.user_id))

    async def __browser_login(self, device_id: str | None) -> None:
        """
        Log in with the authorization code grant (MSC2964): log an address, wait until an admin approved the login there and
        the browser has been sent to the bot
        """

        config = self.__config
        async with LoginListener(config.login_port) as listener:
            login: dict = await call(self.client.start_browser_login(config.user_id, config.device_name, listener.port, device_id))
            logger.warning(
                f"Log in the bot as {config.user_id}: open {login['url']} in a browser and log in as {config.user_id}, within "
                f"{BROWSER_LOGIN_SECONDS // 60} minutes. If the browser runs on another machine than the bot, it can't open the last page, at "
                f"http://127.0.0.1:{listener.port}/: copy that page's address and run on the bot's machine: curl '<address>'"
            )
            try:
                query: str = await asyncio.wait_for(listener.wait(login["state"]), BROWSER_LOGIN_SECONDS)
            except TimeoutError:
                await call(self.client.abort_browser_login())
                raise MatrixRequestError("The login wasn't approved in time", errcode="expired_token") from None
            try:
                await call(self.client.finish_browser_login(config.user_id, query))
            except MatrixRequestError as err:
                listener.finish("The login has been denied." if err.errcode == "access_denied" else "The bot could not log in, see its log.")
                raise
            listener.finish(f"The bot is logged in as {config.user_id}. You can close this page.")

    def __delete_client_store(self) -> None:
        """Delete the SDK's store, created for another account than the bot's by a login just now: the bot's couldn't use it"""
        for path in glob.glob(os.path.join(glob.escape(self.store_path), "matrix-sdk-*.sqlite3*")):
            os.remove(path)

    async def __restore_device_keys(self) -> None:
        """After logging in again as the same device: upload its keys again if the homeserver deleted them with the session"""
        try:
            if await call(self.client.restore_device_keys()):
                logger.warning(f"The homeserver had deleted the keys of the bot's device {self.device_id} with its session, uploaded them again")
        except MatrixRequestError as err:
            logger.error(f"Could not check or upload the keys of the bot's device {self.device_id}, others may not be able to encrypt for it: {err}")

    async def __login(self) -> bool:
        """Log in, moving the bot from matrix-nio on the first start: False if it couldn't"""

        config = self.__config
        retries: int = 0
        registered_again: bool = False
        while not self.client.logged_in:
            try:
                # the device of a session which can't go on, e.g. as matrix.login changed: logged in as again, keeping its keys
                previous_device: str | None = self.client.previous_device_id
                if previous_device:
                    logger.warning(f"The bot's session can't go on with matrix.login: {config.login_method}, logging in again as {previous_device}")
                    if not await self.__log_in(previous_device):
                        return False
                    logger.info(f"Logged in as {self.device_id}")
                    await self.__restore_device_keys()
                elif config.login_method != "password":
                    nio_device: str | None = rust_migration.nio_device(config) if rust_migration.pending(config, self.store_path) else None
                    if nio_device:
                        logger.info(
                            "Not moving from matrix-nio's device, which needs a password login: the bot logs in as a new device, its keys come from "
                            "the key backup if there is one"
                        )
                    if not await self.__log_in():
                        return False
                    if nio_device:
                        rust_migration.note_moved(self.store_path, nio_device, self.device_id)
                    logger.info(f"Logged in as a new device {self.device_id}")
                elif rust_migration.pending(config, self.store_path):
                    await rust_migration.migrate(self.client, config, self.store_path)
                    self.__migrated_at = rust_migration.migrated_at(self.store_path)
                else:
                    await call(self.client.login(config.user_id, config.user_password, config.device_name))
                    logger.info(f"Logged in as a new device {self.device_id}")
                # after moving from matrix-nio, the first sync continues from matrix-nio's last one instead, as the same device
                # from the store's last one
                self.__initial_sync = rust_migration.nio_sync_token(self.store_path) is None and not previous_device
            except MatrixConnectionError:
                raise
            except MatrixRequestError as err:
                if err.errcode == "client_refused" and not registered_again:
                    logger.warning(f"{err}, registering the bot again")
                    registered_again = True
                    await self.__open_client()
                    continue
                logger.error(f"Failed to login: {err}, retrying in {LOGIN_RETRY_SECONDS}s... ({retries})")
                # try logging in a few times to work around temporary login errors during homeserver restarts
                if retries >= LOGIN_RETRIES:
                    return False
                retries += 1
                await asyncio.sleep(LOGIN_RETRY_SECONDS)
                if config.login_method != "password":
                    # the SDK can't register a client anew, e.g. after the OAuth 2.0 server refused the one it had
                    await self.__open_client()
        return True

    async def __log_in_again(self, device_id: str) -> bool:
        """
        Log in as the same device after its session ended, trying again as long as the homeserver can't be reached, has an error or
        limits logins, and a few times after other errors
        :return: False if the bot can't log in
        """

        if self.__logged_in_again is not None and (pause := self.__logged_in_again + LOGIN_RETRY_SECONDS - time.monotonic()) > 0:
            # not over and over if the homeserver accepts the login, but not the new session
            logger.warning(f"The session of the last login ended right away, logging in again in {pause:.0f}s")
            await asyncio.sleep(pause)
        retries: int = 0
        while True:
            try:
                if not await self.__log_in(device_id):
                    return False
                self.__logged_in_again = time.monotonic()
                await self.__restore_device_keys()
                return True
            except MatrixRequestError as err:
                if err.errcode == "client_refused":
                    # run() goes on with __login(), as the client opened again has no session, only its device
                    logger.warning(f"{err}, registering the bot again")
                    await self.__open_client()
                    # the new client doesn't answer verification requests yet
                    self.__encryption_set_up = False
                    return True
                if not (isinstance(err, MatrixConnectionError) or err.errcode == "M_LIMIT_EXCEEDED" or (err.status or 0) >= 500):
                    if retries >= LOGIN_RETRIES or err.errcode == "M_USER_DEACTIVATED":
                        outdated: bool = self.__config.login_method == "password" and err.errcode == "M_FORBIDDEN"
                        logger.error(f"Could not log in again: {err}, giving up{'. Is matrix.user_password still the right one?' if outdated else ''}")
                        return False
                    retries += 1
                pause = max(LOGIN_RETRY_SECONDS, (getattr(err, "retry_after_ms", None) or 0) / 1000)
                logger.error(f"Could not log in again: {err}, retrying in {pause:.0f}s...")
                await asyncio.sleep(pause)

    async def run(self, sink: EventSink) -> bool:
        config = self.__config
        self.__sink = sink
        while True:
            try:
                if not await self.__login():
                    return False
                homeserver.note(self.store_path, config.homeserver_url)
                if config.enable_encryption and not self.__encryption_ready:
                    self.__encryption_ready = True
                    await self.__setup_encryption()
                    # lets users verify the bot in direct chats
                    self.client.start_verification()
                    if self.__reports_task:
                        self.__reports_task.cancel()
                    self.__reports_task = self.__run_in_background(self.__verification_reports())
                    self.__encryption_set_up = True
                startuplog.summarize()
                logger.info(f"Logged in as {self.user_id}")
                while True:
                    await self.__sync()

            except MatrixConnectionError as err:
                logger.debug(f"Connection error: {err!r}", exc_info=True)
                logger.warning(f"Unable to connect to homeserver, retrying in {RECONNECT_SECONDS}s...")
                # tried again if it was interrupted
                self.__encryption_ready = self.__encryption_set_up
                await asyncio.sleep(RECONNECT_SECONDS)
            except MatrixRequestError as err:
                if err.errcode == "M_UNKNOWN_TOKEN":
                    # e.g. the session has been logged out by an admin: log in again as the same device, keeping its keys
                    logger.warning(f"The homeserver doesn't accept the bot's access token anymore, logging in again as {self.device_id}: {err}")
                    if not await self.__log_in_again(self.device_id):
                        return False
                    # tried again if it failed as the session had ended while the bot was stopped
                    self.__encryption_ready = self.__encryption_set_up
                    continue
                logger.error(f"Error while connected to the homeserver, trying again in {RECONNECT_SECONDS}s: {err}")
                await asyncio.sleep(RECONNECT_SECONDS)
