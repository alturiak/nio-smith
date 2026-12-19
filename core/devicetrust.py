"""
Excluding devices that aren't cross-signed by their owner (MSC4153, https://github.com/matrix-org/matrix-spec-proposals/pull/4153):
the bot doesn't share room keys with them, so they can't read its messages in encrypted rooms, and ignores messages and
reactions sent from them in encrypted rooms. matrix-nio doesn't know cross-signing, so the bot queries the users' keys
itself and checks the signatures. Turned off with matrix.exclude_insecure_devices: false. Reactions sent unencrypted, as
some clients do, are accepted with matrix.accept_unencrypted_reactions (core/nio_backend.py).
"""

import asyncio
import logging
from typing import NamedTuple

from nio import AsyncClient, MatrixRoom, SyncResponse
from nio.crypto import OlmDevice

from core.crosssigning import CrossSigning, verify_signature

logger = logging.getLogger(__name__)


class DeviceKeys(NamedTuple):
    ed25519: str
    curve25519: str
    cross_signed: bool  # signed by its owner's self-signing key, which is signed by their master key


def cross_signed_devices(user_id: str, response: dict) -> dict[str, DeviceKeys] | None:
    """
    :param user_id: the user whose devices are checked
    :param response: the homeserver's response to /keys/query including the user
    :return: the keys of each of the user's devices and whether it's cross-signed by them, None if the response doesn't
             contain the user's devices, e.g. because their homeserver couldn't be reached
    """

    devices: dict | None = response.get("device_keys", {}).get(user_id)
    if devices is None:
        return None

    self_signing_key: str | None = None
    master: dict = response.get("master_keys", {}).get(user_id) or {}
    self_signing: dict = response.get("self_signing_keys", {}).get(user_id) or {}
    master_keys: dict[str, str] = master.get("keys", {})
    self_signing_keys: dict[str, str] = self_signing.get("keys", {})
    if (
        len(master_keys) == 1
        and len(self_signing_keys) == 1
        and master.get("user_id") == user_id
        and self_signing.get("user_id") == user_id
        and "master" in master.get("usage", [])
        and "self_signing" in self_signing.get("usage", [])
    ):
        master_id, master_key = next(iter(master_keys.items()))
        if verify_signature(master_key, self_signing, self_signing.get("signatures", {}).get(user_id, {}).get(master_id)):
            self_signing_key = next(iter(self_signing_keys.values()))

    result: dict[str, DeviceKeys] = {}
    for device_id, device in devices.items():
        keys: dict[str, str] = device.get("keys", {})
        ed25519: str | None = keys.get(f"ed25519:{device_id}")
        curve25519: str | None = keys.get(f"curve25519:{device_id}")
        if not ed25519 or not curve25519 or device.get("user_id") != user_id or device.get("device_id") != device_id:
            continue
        signatures: dict[str, str] = device.get("signatures", {}).get(user_id, {})
        cross_signed: bool = self_signing_key is not None and verify_signature(self_signing_key, device, signatures.get(f"ed25519:{self_signing_key}"))
        result[device_id] = DeviceKeys(ed25519, curve25519, cross_signed)
    return result


class DeviceTrust:
    def __init__(self, client: AsyncClient, cross_signing: CrossSigning):
        """
        :param client: the bot's client, with encryption enabled
        :param cross_signing: used to send requests matrix-nio doesn't offer
        """

        self.client: AsyncClient = client
        self.cross_signing: CrossSigning = cross_signing
        # the keys of the users' devices, as far as they've been queried
        self.__devices: dict[str, dict[str, DeviceKeys]] = {}
        # users whose devices or cross-signing keys have changed since they've been queried
        self.__stale: set[str] = set()
        # devices whose messages have been ignored, logged once each
        self.__ignored: set[tuple[str, str]] = set()
        # users whose unknown devices have been queried once, until their devices change
        self.__requeried: set[tuple[str, str]] = set()
        self.__lock: asyncio.Lock = asyncio.Lock()

        # matrix-nio only shares room keys in room_send(), after it has updated the device keys of the room's members
        share_group_session = client.share_group_session

        async def share_after_refresh(room_id: str, ignore_unverified_devices: bool = False):
            room: MatrixRoom | None = client.rooms.get(room_id)
            if room is not None:
                await self.refresh(list(room.users))
            return await share_group_session(room_id, ignore_unverified_devices=ignore_unverified_devices)

        client.share_group_session = share_after_refresh

    def attach(self):
        """
        Make matrix-nio skip devices that aren't cross-signed when sharing room keys: it skips blacklisted ones, so they're
        reported as blacklisted, without changing their trust in nio's store. Applied to the client's current Olm machine,
        so again after it's replaced by a new login. Relies on matrix-nio internals, check it before upgrading.
        :return:
        """

        olm = self.client.olm
        if olm is None or getattr(olm, "_excludes_insecure_devices", False):
            return
        is_device_blacklisted = olm.is_device_blacklisted
        olm.is_device_blacklisted = lambda device: is_device_blacklisted(device) or not self.is_cross_signed(device)
        olm._excludes_insecure_devices = True

    def is_cross_signed(self, device: OlmDevice) -> bool:
        """
        :param device: a device as matrix-nio knows it
        :return: True if the device is cross-signed by its owner, with the keys matrix-nio knows
        """

        keys: DeviceKeys | None = self.__devices.get(device.user_id, {}).get(device.id)
        return keys is not None and keys.cross_signed and keys.ed25519 == device.ed25519 and keys.curve25519 == device.curve25519

    async def device_is_cross_signed(self, device: OlmDevice) -> bool:
        """
        :param device: a device as matrix-nio knows it, whose keys are queried if they aren't known yet
        :return: True if the device is cross-signed by its owner
        """

        await self.refresh([device.user_id])
        if device.id not in self.__devices.get(device.user_id, {}):
            await self.refresh([device.user_id], force=True)
        return self.is_cross_signed(device)

    async def on_sync(self, response: SyncResponse):
        """
        Mark the users whose devices or cross-signing keys have changed, and query those sharing encrypted rooms with the
        bot: room keys are only shared again once the outbound session is replaced
        :param response:
        :return:
        """

        self.__stale.update(response.device_list.changed)
        for user_id in response.device_list.left:
            self.__devices.pop(user_id, None)
            self.__stale.discard(user_id)
        if self.__stale:
            users: set[str] = {user_id for room in self.client.rooms.values() if room.encrypted for user_id in room.users}
            await self.refresh(list(self.__stale & users))

    async def refresh(self, user_ids: list[str], force: bool = False):
        """
        Query the keys of users whose devices aren't known yet or have changed. Outbound sessions of encrypted rooms with
        users whose cross-signed devices have changed are replaced, so that the room key is shared with the devices
        cross-signed now, and no longer with those which aren't anymore.
        :param user_ids:
        :param force: query the users even if their devices are known
        :return:
        """

        async with self.__lock:
            users: list[str] = sorted({user_id for user_id in user_ids if force or user_id in self.__stale or user_id not in self.__devices})
            if not users:
                return
            status, response = await self.cross_signing.request("POST", "/_matrix/client/v3/keys/query", {"device_keys": {user_id: [] for user_id in users}})
            if status != 200:
                logger.warning(f"Could not query the cross-signing keys of {len(users)} users: {status} {response}")
                return

            changed: list[str] = []
            for user_id in users:
                devices: dict[str, DeviceKeys] | None = cross_signed_devices(user_id, response)
                if devices is None:
                    # e.g. their homeserver couldn't be reached, tried again next time
                    continue
                before: set[tuple[str, str]] = {(device_id, keys.ed25519) for device_id, keys in self.__devices.get(user_id, {}).items() if keys.cross_signed}
                after: set[tuple[str, str]] = {(device_id, keys.ed25519) for device_id, keys in devices.items() if keys.cross_signed}
                if before != after:
                    changed.append(user_id)
                if devices != self.__devices.get(user_id):
                    self.__requeried = {entry for entry in self.__requeried if entry[0] != user_id}
                self.__devices[user_id] = devices
                self.__stale.discard(user_id)

            for room in self.client.rooms.values():
                if room.encrypted and any(user_id in room.users for user_id in changed):
                    self.client.invalidate_outbound_session(room.room_id)

    async def sender_is_cross_signed(self, room: MatrixRoom, event) -> bool:
        """
        :param room: the room the event was sent in
        :param event: a decrypted or unencrypted event
        :return: False if the event was sent to an encrypted room unencrypted, or from a device that isn't cross-signed by its
                 sender
        """

        if not getattr(event, "decrypted", False):
            if not room.encrypted:
                return True
            # sent unencrypted to an encrypted room, which doesn't tell from which device
            if (event.sender, "") not in self.__ignored:
                self.__ignored.add((event.sender, ""))
                logger.info(
                    f"Ignoring unencrypted events in encrypted rooms like {room.room_id} from {event.sender}, as their device can't be checked (MSC4153)."
                )
            else:
                logger.debug(f"Ignoring the unencrypted {type(event).__name__} {event.event_id} in {room.room_id} from {event.sender} (MSC4153)")
            return False
        sender_key: str | None = getattr(event, "sender_key", None)
        if not sender_key:
            return False

        await self.refresh([event.sender])
        keys: DeviceKeys | None = self.__sending_device(event.sender, sender_key)
        if keys is None and (event.sender, sender_key) not in self.__requeried:
            # a new device whose keys the bot hasn't seen yet
            self.__requeried.add((event.sender, sender_key))
            await self.refresh([event.sender], force=True)
            keys = self.__sending_device(event.sender, sender_key)

        if keys is not None and keys.cross_signed:
            return True
        if (event.sender, sender_key) not in self.__ignored:
            self.__ignored.add((event.sender, sender_key))
            device: str = next((device_id for device_id, entry in self.__devices.get(event.sender, {}).items() if entry.curve25519 == sender_key), "unknown")
            logger.info(
                f"Ignoring events in encrypted rooms like {room.room_id} from device {device} of {event.sender}, as it isn't cross-signed by its "
                f"owner (MSC4153). Set matrix: exclude_insecure_devices: false to accept them."
            )
        else:
            logger.debug(f"Ignoring the {type(event).__name__} {event.event_id} in {room.room_id} from an insecure device of {event.sender} (MSC4153)")
        return False

    def __sending_device(self, user_id: str, sender_key: str) -> DeviceKeys | None:
        return next((keys for keys in self.__devices.get(user_id, {}).values() if keys.curve25519 == sender_key), None)
