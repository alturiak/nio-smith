"""
The backend (core/backend.py) on matrix-nio: the client, its workarounds and the bot's encryption (cross-signing, emoji
verification, excluding insecure devices, key backup), converting nio's events to the types of `smith_api` once.
"""

import asyncio
import io
import logging
from collections.abc import AsyncIterator
from typing import Any

from aiohttp.client_exceptions import ClientConnectionError, ClientConnectorError, ServerDisconnectedError
from nio import (
    AsyncClient,
    AsyncClientConfig,
    EncryptionError,
    InviteEvent,
    InviteMemberEvent,
    JoinedMembersResponse,
    JoinResponse,
    KeyVerificationStart,
    LocalProtocolError,
    LoginError,
    MatrixRoom,
    MegolmEvent,
    ProfileGetResponse,
    ReactionEvent,
    RoomForgetResponse,
    RoomGetEventResponse,
    RoomGetStateResponse,
    RoomMessageNotice,
    RoomMessageText,
    RoomMessageUnknown,
    RoomRedactResponse,
    RoomResolveAliasResponse,
    RoomSendResponse,
    SendRetryError,
    SyncResponse,
    UnknownEvent,
    UnknownToDeviceEvent,
    UploadResponse,
)
from nio.api import Api, RelationshipType

from core import events, membership, niofixes, startuplog
from core.backend import Backend, EventSink, RoomInfo
from core.niosend import redact_event, room_send
from core.crosssigning import CrossSigning
from core.devicestore import DisplayNameStore
from core.devicetrust import DeviceTrust
from core.keybackup import KeyBackup
from core.powerlevels import get_user_level
from core.roomcache import RoomCache
from core.roomsummary import get_joined_member_count
from core.verification import Verifier
from smith_api.errors import MatrixRequestError
from smith_api.types import Profile

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 60  # seconds, of joins via other servers
# how long to wait before logging in again after the homeserver couldn't be reached
RECONNECT_SECONDS = 15
# failed logins, e.g. while the homeserver restarts, are tried again this often, this many seconds apart
LOGIN_RETRIES = 5
LOGIN_RETRY_SECONDS = 60


def request_error(message: str, response: object) -> MatrixRequestError:
    """A MatrixRequestError for a failed request, with the homeserver's error code and the HTTP status if there are any"""

    transport = getattr(response, "transport_response", None)
    return MatrixRequestError(f"{message}: {response}", status=getattr(transport, "status", None), errcode=getattr(response, "status_code", None))


def event_source(event: Any) -> dict:
    """The JSON of an event of matrix-nio, decrypted, with its id, sender and timestamp"""
    return dict(event.source) | {"event_id": event.event_id, "sender": event.sender, "origin_server_ts": event.server_timestamp}


class NioBackend(Backend):
    """The Matrix client of the bot on matrix-nio"""

    name: str = "nio"

    def __init__(self, config: Any):
        """
        Creates the client and restores the room state of the last run, before the plugins are loaded

        :param config: the bot's configuration (core.config.Config)
        """

        niofixes.apply()
        self.__config: Any = config
        self.client: AsyncClient = AsyncClient(
            config.homeserver_url,
            config.user_id,
            device_id=config.device_id,
            store_path=config.store_filepath,
            config=AsyncClientConfig(
                max_limit_exceeded=0,
                max_timeouts=0,
                store=DisplayNameStore,
                store_sync_tokens=True,
                encryption_enabled=config.enable_encryption,
            ),
        )
        # nio keeps room state in memory only. Restore the state saved by the previous run, so that we don't have to
        # request the complete state of every room (full_state sync) on each startup
        self.__room_cache: RoomCache = RoomCache(self.client, config.store_filepath)
        self.__room_cache.restore()
        # set if devices that aren't cross-signed are excluded
        self.__device_trust: DeviceTrust | None = None
        self.__sink: EventSink | None = None

    @property
    def user_id(self) -> str:
        return self.client.user_id

    @property
    def device_id(self) -> str:
        return self.client.device_id

    @property
    def rate_limited(self) -> bool:
        return membership.is_ratelimited("send")

    # rooms

    def rooms(self) -> list[str]:
        return list(self.client.rooms)

    def room(self, room_id: str) -> RoomInfo | None:
        room: MatrixRoom | None = self.client.rooms.get(room_id)
        if room is None:
            return None
        return RoomInfo(
            room_id=room_id,
            name=room.display_name,
            version=room.room_version,
            encrypted=room.encrypted,
            member_count=room.member_count,
            named=bool(room.name or room.canonical_alias),
            invited={user_id: room.user_name(user_id) or user_id for user_id in room.invited_users},
            replacement_room=room.replacement_room,
        )

    def room_user_ids(self, room_id: str) -> list[str]:
        room: MatrixRoom | None = self.client.rooms.get(room_id)
        return list(room.users) if room else []

    def room_user_name(self, room_id: str, user_id: str) -> str | None:
        room: MatrixRoom | None = self.client.rooms.get(room_id)
        if room is None or user_id not in room.users:
            return None
        return room.user_name(user_id) or user_id

    async def power_level(self, room_id: str, user_id: str) -> int:
        room: MatrixRoom | None = self.client.rooms.get(room_id)
        return await get_user_level(self.client, room, user_id) if room else 0

    # sending

    async def send(self, room_id: str, event_type: str, content: dict) -> str:
        try:
            response = await room_send(self.client, room_id, event_type, content, ignore_unverified_devices=True)
        except SendRetryError as err:
            logger.warning(f"Unable to send {event_type} to {room_id}: {err}")
            raise MatrixRequestError(f"Could not send {event_type} to {room_id}: {err}") from err
        if not isinstance(response, RoomSendResponse):
            raise request_error(f"Could not send {event_type} to {room_id}", response)
        return response.event_id

    async def redact(self, room_id: str, event_id: str, reason: str = "", log_forbidden: bool = True) -> None:
        response = await redact_event(self.client, room_id, event_id, reason, log_forbidden=log_forbidden)
        if not isinstance(response, RoomRedactResponse):
            raise request_error(f"Could not redact {event_id} in {room_id}", response)

    async def typing(self, room_id: str, typing: bool, timeout: int = 30000) -> None:
        await self.client.room_typing(room_id, typing_state=typing, timeout=timeout)

    async def upload(self, data: bytes, content_type: str, filename: str, encrypt: bool) -> tuple[str, dict | None]:
        # without encryption, the file would be uploaded unencrypted before sending the event is refused
        if encrypt and not self.client.olm:
            raise MatrixRequestError("Not uploading a file for an encrypted room or one that isn't known: encryption is disabled (matrix.enable_encryption)")
        response, keys = await self.client.upload(io.BytesIO(data), content_type=content_type, filename=filename, encrypt=encrypt, filesize=len(data))
        if not isinstance(response, UploadResponse):
            raise request_error(f"Could not upload {filename}", response)
        return response.content_uri, keys if encrypt else None

    async def refresh_members(self, room_id: str) -> None:
        room: MatrixRoom | None = self.client.rooms.get(room_id)
        if not room or not room.encrypted or not self.client.olm:
            return
        await self.client.joined_members(room_id)
        if self.client.should_query_keys:
            try:
                await self.client.keys_query()
            except Exception as err:
                logger.debug(f"Key query for {room_id} failed: {err!r}")

    # reading

    async def get_event(self, room_id: str, event_id: str, decrypt: bool = True) -> dict | None:
        response = await self.client.room_get_event(room_id, event_id)
        if not isinstance(response, RoomGetEventResponse):
            logger.warning(f"Could not get {event_id} in {room_id}: {response}")
            return None
        event = response.event
        if not decrypt:
            return event_source(event)
        if isinstance(event, MegolmEvent):
            event.room_id = room_id
            try:
                event = self.client.decrypt_event(event)
            except EncryptionError as err:
                logger.warning(f"Could not decrypt {event_id} in {room_id}: {err}")
                return None
        if self.__device_trust:
            room: MatrixRoom | None = self.client.rooms.get(room_id)
            if room is None or not await self.__trusted(room, event):
                return None
        return event_source(event)

    async def replacements(self, room_id: str, event_id: str) -> AsyncIterator[dict]:
        try:
            async for event in self.client.room_get_event_relations(room_id, event_id, rel_type=RelationshipType.replacement):
                if isinstance(event, MegolmEvent):
                    event.room_id = room_id
                    try:
                        event = self.client.decrypt_event(event)
                    except EncryptionError as err:
                        logger.debug(f"Could not decrypt edit {event.event_id} of {event_id}: {err}")
                yield event_source(event)
        except MatrixRequestError:
            raise
        except Exception as err:
            # matrix-nio's iterator fails on an error response
            raise MatrixRequestError(f"Could not get the edits of {event_id} in {room_id}: {err!r}") from err

    async def room_state(self, room_id: str) -> list[dict]:
        response = await self.client.room_get_state(room_id)
        if not isinstance(response, RoomGetStateResponse):
            raise request_error(f"Could not get the state of {room_id}", response)
        return response.events

    async def joined_members(self, room_id: str) -> dict[str, Profile]:
        response = await self.client.joined_members(room_id)
        if not isinstance(response, JoinedMembersResponse):
            raise request_error(f"Could not get the members of {room_id}", response)
        return {member.user_id: Profile(member.user_id, member.display_name, member.avatar_url) for member in response.members}

    async def profile(self, user_id: str) -> Profile:
        response = await self.client.get_profile(user_id)
        if not isinstance(response, ProfileGetResponse):
            raise request_error(f"Could not get the profile of {user_id}", response)
        return Profile(user_id, response.displayname, response.avatar_url)

    async def resolve_alias(self, alias: str) -> str | None:
        response = await self.client.room_resolve_alias(alias)
        return response.room_id if isinstance(response, RoomResolveAliasResponse) else None

    async def joined_member_count(self, room_id: str, via_user_id: str) -> int | None:
        return await get_joined_member_count(self.client, room_id, via_user_id)

    # membership

    async def join(self, room_id: str, via: list[str] | None = None) -> None:
        if not via:
            response = await membership.join(self.client, room_id)
        else:
            # matrix-nio's join() doesn't take servers to ask, so the request is built here
            path: str = Api._build_path(["join", room_id], {"access_token": self.client.access_token, "via": via, "server_name": via})
            response = await membership.with_retries(
                lambda: asyncio.wait_for(self.client._send(JoinResponse, "POST", path, "{}"), REQUEST_TIMEOUT),
                f"join {room_id} via {', '.join(via)}",
                "join",
            )
        if not isinstance(response, JoinResponse):
            raise request_error(f"Could not join {room_id}", response)

    async def leave(self, room_id: str) -> bool:
        return await membership.leave(self.client, room_id)

    async def forget(self, room_id: str) -> None:
        response = await self.client.room_forget(room_id)
        if not isinstance(response, RoomForgetResponse):
            raise request_error(f"Could not forget {room_id}", response)

    # events

    def __log_message(self, room: MatrixRoom, event: RoomMessageText | RoomMessageNotice):
        """Log a message or notice at DEBUG, replacing matrix-nio's line about handling it (see core.config.NioLogFilter)"""
        kind: str = "Notice" if isinstance(event, RoomMessageNotice) else "Message"
        logger.debug(f"{kind} in {room.room_id} ({room.display_name}) from {event.sender}: {event.body}")

    async def __trusted(self, room: MatrixRoom, event: Any) -> bool:
        """Whether the bot trusts the device an event has been sent from, always unless insecure devices are excluded"""
        return event.sender == self.client.user_id or not self.__device_trust or await self.__device_trust.sender_is_cross_signed(room, event)

    async def __on_message(self, room: MatrixRoom, event: RoomMessageText):
        self.__log_message(room, event)
        if await self.__trusted(room, event):
            await self.__sink.on_message(events.message(room.room_id, event_source(event)))

    async def __on_notice(self, room: MatrixRoom, event: RoomMessageNotice):
        # notices are only counted, not passed to plugins, so their devices aren't checked
        self.__log_message(room, event)
        await self.__sink.on_notice(events.message(room.room_id, event_source(event)))

    async def __on_reaction(self, room: MatrixRoom, event: ReactionEvent):
        # some clients send reactions unencrypted to encrypted rooms, which doesn't tell from which device
        unencrypted_accepted: bool = self.__config.accept_unencrypted_reactions and not event.decrypted
        if not unencrypted_accepted and not await self.__trusted(room, event):
            return
        if reaction := events.reaction(room.room_id, event_source(event)):
            await self.__sink.on_reaction(reaction)

    async def __on_invite(self, room: MatrixRoom, event: InviteEvent):
        # an invite consists of several events with different senders, only the invitation of the bot itself matters
        if not isinstance(event, InviteMemberEvent) or event.state_key != self.client.user_id or event.membership != "invite":
            return
        await self.__sink.on_invite(room.room_id, event.sender, event.content.get("is_direct") is True)

    async def __on_sync(self, response: SyncResponse):
        await self.__sink.on_sync()

    # running

    async def run(self, sink: EventSink) -> bool:
        config: Any = self.__config
        client: AsyncClient = self.client
        self.__sink = sink
        client.add_event_callback(self.__on_message, (RoomMessageText,))
        client.add_event_callback(self.__on_notice, (RoomMessageNotice,))
        client.add_event_callback(self.__on_invite, (InviteEvent,))
        client.add_event_callback(self.__on_reaction, (ReactionEvent,))
        client.add_response_callback(self.__on_sync, SyncResponse)
        client.add_response_callback(self.__room_cache.save, SyncResponse)

        cross_signing: CrossSigning | None = None
        key_backup: KeyBackup | None = None
        if config.enable_encryption:
            # lets users verify the bot in direct chats
            cross_signing = CrossSigning(client, config.store_filepath, config.user_password, replace_keys=config.replace_cross_signing_keys)
            verifier = Verifier(client, cross_signing)
            client.add_event_callback(verifier.room_event, (RoomMessageUnknown, UnknownEvent))
            client.add_to_device_callback(verifier.to_device_event, (UnknownToDeviceEvent, KeyVerificationStart))
            if config.exclude_insecure_devices:
                self.__device_trust = DeviceTrust(client, cross_signing)
                verifier.device_trust = self.__device_trust
                client.add_response_callback(self.__device_trust.on_sync, SyncResponse)
            backup = KeyBackup(client, cross_signing, config.store_filepath, recovery_key=config.recovery_key, replace=config.replace_cross_signing_keys)
            # restores the cross-signing keys with the recovery key, e.g. after the store was lost, also without key backup
            cross_signing.restore_keys = backup.stored_cross_signing_keys
            if config.key_backup:
                key_backup = backup
                client.add_response_callback(key_backup.on_sync, SyncResponse)

        # keep trying to reconnect on failure (with some time in-between)
        error_retries: int = 0
        while True:
            try:
                try:
                    login_response = await client.login(password=config.user_password, device_name=config.device_name)
                    if isinstance(login_response, LoginError):
                        logger.error(f"Failed to login: {login_response.message}, retrying in {LOGIN_RETRY_SECONDS}s... ({error_retries})")
                        # try logging in a few times to work around temporary login errors during homeserver restarts
                        if error_retries < LOGIN_RETRIES:
                            error_retries += 1
                            await asyncio.sleep(LOGIN_RETRY_SECONDS)
                            continue
                        return False
                    error_retries = 0

                except LocalProtocolError as e:
                    # There's an edge case here where the user enables encryption but hasn't installed
                    # the correct C dependencies. In that case, a LocalProtocolError is raised on login.
                    if config.enable_encryption:
                        logger.fatal(
                            "Failed to login and encryption is enabled. Have you installed the correct dependencies? "
                            "https://github.com/poljar/matrix-nio#installation"
                        )
                        return False
                    # We don't know why this was raised. Throw it at the user
                    logger.fatal(f"Error logging in: {e}")

                # sync encryption keys with the server, required for participating in encrypted rooms
                if client.should_upload_keys:
                    await client.keys_upload()
                if cross_signing:
                    # needs the device keys on the server
                    await cross_signing.setup()
                    cross_signing.send_device_keys()
                    if key_backup:
                        # needs the cross-signing keys
                        await key_backup.setup()
                if self.__device_trust:
                    self.__device_trust.attach()

                # restored encrypted rooms need their members' device keys refreshed (nio only does this for rooms in a sync response)
                self.__room_cache.track_users()

                startuplog.summarize()
                logger.info(f"Logged in as {config.user_id}")
                # only does something if there was no usable room state snapshot
                await self.__room_cache.sync_full_state()
                await client.sync_forever(timeout=30000)

            except (TimeoutError, ClientConnectionError, ServerDisconnectedError, ClientConnectorError) as err:
                # the traceback is only of interest when debugging, print_exc() would write it to stderr at any log level
                logger.debug(f"Connection error: {err!r}", exc_info=True)
                logger.warning(f"Unable to connect to homeserver, retrying in {RECONNECT_SECONDS}s...")
                # so that we don't bombard the server with login requests
                await asyncio.sleep(RECONNECT_SECONDS)
            except AttributeError:
                # caught to keep the bot running, logged with their traceback as they may be bugs, e.g. in the bot itself
                logger.exception(f"Error while connected to the homeserver, logging in again in {RECONNECT_SECONDS}s")
                await asyncio.sleep(RECONNECT_SECONDS)
            finally:
                # make sure to close the client connection on disconnect
                await client.close()
