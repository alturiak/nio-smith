"""
Lets users verify the bot by comparing emoji (https://spec.matrix.org/latest/client-server-api/#short-authentication-string-sas-verification),
which matrix-nio only supports for to-device messages, without the request clients send first and without cross-signing.
Verification is only done in a direct chat with the user, where clients send its events as room events.

The bot can't compare the emoji itself, so it posts the ones it calculated, and the user compares them with the ones their
client shows. Accordingly, the bot always confirms the match from its side.
"""

import logging
import time
import uuid
from dataclasses import dataclass, field

import vodozemac
from nio import AsyncClient, Event, MatrixRoom, RoomMessageUnknown, RoomSendResponse, ToDeviceMessage, UnknownEvent, UnknownToDeviceEvent, KeyVerificationStart
from nio.api import Api
from nio.crypto import OlmDevice, Sas
from urllib.parse import quote

from core.chat_functions import room_send, send_text_to_room
from core.crosssigning import CrossSigning, sha256_base64

logger = logging.getLogger(__name__)

PREFIX = "m.key.verification."
SAS_METHOD = "m.sas.v1"
KEY_AGREEMENT = "curve25519-hkdf-sha256"
HASH = "sha256"
# the original method encodes the mac incorrectly, clients still offer it for compatibility
MAC_METHODS = ["hkdf-hmac-sha256.v2", "hkdf-hmac-sha256"]
# requests older than this are ignored, e.g. those in the timeline of a sync after a restart
REQUEST_MAX_AGE_MS = 10 * 60 * 1000
REQUEST_MAX_FUTURE_MS = 5 * 60 * 1000
# a verification is given up when nothing happens for this long
FLOW_TIMEOUT = 10 * 60  # seconds
# sent unencrypted to devices requesting verification which can't read the bot's encrypted answers (MSC4153)
UNREADABLE_NOTICE = (
    "I can't answer your verification request: this session isn't verified with your other sessions, so it can't read my "
    "encrypted messages. Please verify this session first, with another session or your recovery key, then verify me again. "
    "This message isn't encrypted, as your session couldn't read it otherwise."
)
# matrix-nio's list of emoji, with the names of the specification that clients show
EMOJI: list[tuple] = [(symbol, {"Wrench": "Spanner", "Thumbs up": "Thumbs Up", "Airplane": "Aeroplane"}.get(name, name)) for symbol, name in Sas.emoji]


@dataclass
class Flow:
    """A verification in progress, identified by the event id of its request"""

    flow_id: str
    room_id: str
    user_id: str
    device: OlmDevice
    sas: vodozemac.Sas = field(default_factory=vodozemac.Sas)
    state: str = "ready"
    mac_method: str = ""
    established: vodozemac.EstablishedSas | None = None
    last_activity: float = field(default_factory=time.monotonic)

    @property
    def public_key(self) -> str:
        return self.sas.public_key.to_base64()


class Verifier:
    def __init__(self, client: AsyncClient, cross_signing: CrossSigning):
        self.client = client
        self.cross_signing = cross_signing
        # set if devices that aren't cross-signed are excluded (core.devicetrust)
        self.device_trust = None
        self.__flows: dict[str, Flow] = {}

    async def room_event(self, room: MatrixRoom, event: Event):
        """
        Callback for room events whose type matrix-nio doesn't know, which verification events in rooms are
        """

        try:
            await self.__room_event(room, event)
        except Exception:
            # e.g. a lost connection, which must not stop the processing of the sync response
            logger.exception(f"Error processing {event.source.get('type')} in {room.room_id}")

    async def to_device_event(self, event: Event):
        """
        Callback for verifications started with to-device messages, e.g. from a client's list of the bot's devices.
        They're refused, as they're only accepted in a direct chat.
        """

        try:
            await self.__to_device_event(event)
        except Exception:
            logger.exception(f"Error processing to-device {event.source.get('type')} from {event.sender}")

    async def __room_event(self, room: MatrixRoom, event: Event):
        if event.sender == self.client.user_id:
            return
        content: dict = event.source.get("content", {})

        if isinstance(event, RoomMessageUnknown):
            if event.msgtype == PREFIX + "request":
                await self.__request(room, event, content)
            return

        if not isinstance(event, UnknownEvent) or not event.type.startswith(PREFIX):
            return
        flow_id: str | None = content.get("m.relates_to", {}).get("event_id")
        flow: Flow | None = self.__flows.get(flow_id)
        if flow is None or flow.room_id != room.room_id or flow.user_id != event.sender:
            # e.g. verifications of other users with each other, or ones that have been given up
            return
        flow.last_activity = time.monotonic()
        step: str = event.type[len(PREFIX) :]

        try:
            if step == "start":
                await self.__start(flow, content)
            elif step == "key":
                await self.__key(flow, content)
            elif step == "mac":
                await self.__mac(flow, content)
            elif step == "cancel":
                logger.info(f"{flow.user_id} cancelled the verification: {content.get('reason')} ({content.get('code')})")
                self.__flows.pop(flow.flow_id, None)
            elif step not in ["done", "ready", "accept"]:
                await self.__cancel(flow, "m.unknown_method", f"Unknown verification step {event.type}")
        except (KeyError, TypeError, ValueError, vodozemac.KeyException, vodozemac.SasException) as err:
            logger.warning(f"Invalid {event.type} from {flow.user_id}: {err!r}")
            await self.__cancel(flow, "m.invalid_message", "Invalid message")

    async def __to_device_event(self, event: Event):
        if isinstance(event, UnknownToDeviceEvent) and event.type == PREFIX + "request":
            content: dict = event.source.get("content", {})
        elif isinstance(event, KeyVerificationStart):
            content = event.source.get("content", {})
        else:
            return
        device_id: str | None = content.get("from_device")
        if not device_id or "transaction_id" not in content:
            return

        logger.info(f"Refusing verification by {event.sender} outside a direct chat")
        message = ToDeviceMessage(
            PREFIX + "cancel",
            event.sender,
            device_id,
            {"transaction_id": content["transaction_id"], "code": "m.user", "reason": "Please verify me in a direct chat with me."},
        )
        await self.client.to_device(message)

    async def __request(self, room: MatrixRoom, event: RoomMessageUnknown, content: dict):
        if content.get("to") != self.client.user_id:
            return
        age: int = int(time.time() * 1000) - event.server_timestamp
        if age > REQUEST_MAX_AGE_MS or age < -REQUEST_MAX_FUTURE_MS:
            return
        self.__expire()
        logger.info(f"{event.sender} requested verification in {room.room_id}")

        members = set(room.users) | set(room.invited_users)
        if members != {self.client.user_id, event.sender}:
            logger.warning(f"Refusing verification by {event.sender}, {room.room_id} is not a direct chat ({len(members)} members).")
            await self.__send(room.room_id, "cancel", event.event_id, {"code": "m.user", "reason": "Please verify me in a direct chat with me."})
            await send_text_to_room(self.client, room.room_id, "I can only be verified in a direct chat with me.")
            return

        if SAS_METHOD not in content.get("methods", []):
            await self.__send(room.room_id, "cancel", event.event_id, {"code": "m.unknown_method", "reason": "Only emoji are supported."})
            return

        if not self.cross_signing.master_key:
            logger.warning(f"Refusing verification by {event.sender}, the bot has no cross-signing keys (see above).")
            await self.__send(room.room_id, "cancel", event.event_id, {"code": "m.user", "reason": "Verification is not set up."})
            await send_text_to_room(self.client, room.room_id, "I can't be verified yet, my cross-signing keys aren't set up.")
            return

        device: OlmDevice | None = await self.__device(event.sender, content.get("from_device"))
        if device is None:
            logger.warning(f"Refusing verification by {event.sender}, the keys of their device {content.get('from_device')} are unknown.")
            await self.__send(room.room_id, "cancel", event.event_id, {"code": "m.key_mismatch", "reason": "Unknown device"})
            return
        if self.device_trust and room.encrypted and not await self.device_trust.device_is_cross_signed(device):
            # the verification goes on, in case the device is cross-signed in the meantime
            logger.warning(
                f"The device {device.device_id} {event.sender} requested verification with in {room.room_id} isn't cross-signed by them, so it "
                f"doesn't get the keys to read the bot's answers in the encrypted room (MSC4153), and the verification won't finish. They have "
                f"to verify this session with their other ones or their recovery key first."
            )
            await self.__send_unencrypted_notice(room.room_id, UNREADABLE_NOTICE)

        flow = Flow(flow_id=event.event_id, room_id=room.room_id, user_id=event.sender, device=device)
        self.__flows[flow.flow_id] = flow
        if not await self.__send(flow.room_id, "ready", flow.flow_id, {"from_device": self.client.device_id, "methods": [SAS_METHOD]}):
            self.__flows.pop(flow.flow_id, None)
            current_room_id: str = self.__current_direct_chat(flow.room_id, flow.user_id)
            if current_room_id != flow.room_id:
                # e.g. an upgraded room, where the bot's power level is too low to post since the upgrade
                await send_text_to_room(
                    self.client,
                    current_room_id,
                    f"Your client started the verification in the old room {flow.room_id}, where I'm not allowed to post anymore. "
                    f"It probably still lists that room as our direct chat.",
                )

    async def __start(self, flow: Flow, content: dict):
        if flow.state != "ready":
            await self.__cancel(flow, "m.unexpected_message", "Unexpected start")
            return
        if content.get("from_device") != flow.device.device_id:
            await self.__cancel(flow, "m.user", "The verification was started by another device")
            return

        mac_method: str | None = next((method for method in MAC_METHODS if method in content.get("message_authentication_codes", [])), None)
        if (
            content.get("method") != SAS_METHOD
            or KEY_AGREEMENT not in content.get("key_agreement_protocols", [])
            or HASH not in content.get("hashes", [])
            or mac_method is None
            or "emoji" not in content.get("short_authentication_string", [])
        ):
            await self.__cancel(flow, "m.unknown_method", "Only emoji with current methods are supported.")
            return

        flow.mac_method = mac_method
        flow.state = "accepted"
        await self.__send(
            flow.room_id,
            "accept",
            flow.flow_id,
            {
                "key_agreement_protocol": KEY_AGREEMENT,
                "hash": HASH,
                "message_authentication_code": mac_method,
                "short_authentication_string": ["emoji"],
                # the start event as sent, which includes the relation
                "commitment": sha256_base64(flow.public_key + Api.to_canonical_json(content)),
            },
        )

    async def __key(self, flow: Flow, content: dict):
        if flow.state != "accepted":
            await self.__cancel(flow, "m.unexpected_message", "Unexpected key")
            return
        their_key: str = content["key"]
        flow.established = flow.sas.diffie_hellman(vodozemac.Curve25519PublicKey.from_base64(their_key))
        flow.state = "keys"
        await self.__send(flow.room_id, "key", flow.flow_id, {"key": flow.public_key})

        # the user's device started the verification, so it comes first
        info: str = (
            f"MATRIX_KEY_VERIFICATION_SAS|{flow.user_id}|{flow.device.device_id}|{their_key}|"
            f"{self.client.user_id}|{self.client.device_id}|{flow.public_key}|{flow.flow_id}"
        )
        emoji: list[tuple] = [EMOJI[index] for index in flow.established.bytes(info).emoji_indices]
        message: str = "Please compare these emoji with the ones your client shows, and confirm there if they match:  \n" + "  \n".join(
            f"{symbol} {name}" for symbol, name in emoji
        )
        await send_text_to_room(self.client, flow.room_id, message)
        current_room_id: str = self.__current_direct_chat(flow.room_id, flow.user_id)
        if current_room_id != flow.room_id:
            # clients may still consider the old room the direct chat, while the user reads the new one
            logger.info(f"{flow.room_id} has been replaced by {current_room_id}, posting the emoji there too")
            await send_text_to_room(self.client, current_room_id, f"Your client started the verification in the old room {flow.room_id}.  \n" + message)
        await self.__send(flow.room_id, "mac", flow.flow_id, self.__own_mac(flow))

    def __current_direct_chat(self, room_id: str, user_id: str) -> str:
        """
        :return: the newest replacement of the room that is still a direct chat with the user, the given room if there
        is none
        """

        seen: set[str] = {room_id}
        while True:
            replacement_id: str | None = self.client.rooms[room_id].replacement_room if room_id in self.client.rooms else None
            replacement: MatrixRoom | None = self.client.rooms.get(replacement_id) if replacement_id else None
            if replacement is None or replacement_id in seen or set(replacement.users) | set(replacement.invited_users) != {self.client.user_id, user_id}:
                return room_id
            seen.add(replacement_id)
            room_id = replacement_id

    async def __mac(self, flow: Flow, content: dict):
        if flow.state != "keys":
            await self.__cancel(flow, "m.unexpected_message", "Unexpected mac")
            return

        info: str = f"MATRIX_KEY_VERIFICATION_MAC{flow.user_id}{flow.device.device_id}{self.client.user_id}{self.client.device_id}{flow.flow_id}"
        macs: dict[str, str] = content["mac"]
        if not self.__mac_matches(flow, ",".join(sorted(macs)), info + "KEY_IDS", content["keys"]):
            await self.__cancel(flow, "m.key_mismatch", "Key mismatch")
            return

        # the user's device and possibly their master key, other keys can't be checked
        device_key_id: str = f"ed25519:{flow.device.device_id}"
        known_keys: dict[str, str] = {device_key_id: flow.device.ed25519}
        known_keys.update(await self.__master_key(flow.user_id))
        for key_id, mac in macs.items():
            if key_id in known_keys and not self.__mac_matches(flow, known_keys[key_id], info + key_id, mac):
                await self.__cancel(flow, "m.key_mismatch", "Key mismatch")
                return
        if device_key_id not in macs:
            await self.__cancel(flow, "m.key_mismatch", "The device key is missing")
            return

        self.client.verify_device(flow.device)
        await self.__send(flow.room_id, "done", flow.flow_id, {})
        self.__flows.pop(flow.flow_id, None)
        logger.info(f"{flow.user_id} has verified the bot with their device {flow.device.device_id}")

    def __own_mac(self, flow: Flow) -> dict:
        info: str = f"MATRIX_KEY_VERIFICATION_MAC{self.client.user_id}{self.client.device_id}{flow.user_id}{flow.device.device_id}{flow.flow_id}"
        # the master key lets the user's client trust the bot's identity, not just this device
        keys: dict[str, str] = {
            f"ed25519:{self.client.device_id}": self.client.olm.account.identity_keys["ed25519"],
            f"ed25519:{self.cross_signing.master_key}": self.cross_signing.master_key,
        }
        return {
            "mac": {key_id: self.__calculate_mac(flow, key, info + key_id) for key_id, key in keys.items()},
            "keys": self.__calculate_mac(flow, ",".join(sorted(keys)), info + "KEY_IDS"),
        }

    @staticmethod
    def __calculate_mac(flow: Flow, message: str, info: str) -> str:
        if flow.mac_method == "hkdf-hmac-sha256":
            return flow.established.calculate_mac_invalid_base64(message, info)
        return flow.established.calculate_mac(message, info)

    def __mac_matches(self, flow: Flow, message: str, info: str, mac: str) -> bool:
        return isinstance(mac, str) and self.__calculate_mac(flow, message, info) == mac

    async def __device(self, user_id: str, device_id: str | None) -> OlmDevice | None:
        if not device_id:
            return None
        device: OlmDevice | None = self.client.device_store[user_id].get(device_id)
        if device is None:
            # e.g. a device that has just been logged in
            self.client.olm.users_for_key_query.add(user_id)
            await self.client.keys_query()
            device = self.client.device_store[user_id].get(device_id)
        return device

    async def __master_key(self, user_id: str) -> dict[str, str]:
        """The user's master key as {key id: key}, matrix-nio doesn't keep cross-signing keys"""

        status, response = await self.cross_signing.request("POST", "/_matrix/client/v3/keys/query", {"device_keys": {user_id: []}})
        if status != 200:
            return {}
        return response.get("master_keys", {}).get(user_id, {}).get("keys", {})

    async def __cancel(self, flow: Flow, code: str, reason: str):
        logger.warning(f"Cancelling the verification by {flow.user_id}: {reason}")
        self.__flows.pop(flow.flow_id, None)
        await self.__send(flow.room_id, "cancel", flow.flow_id, {"code": code, "reason": reason})

    async def __send_unencrypted_notice(self, room_id: str, message: str):
        """
        Send a notice without encrypting it, even in an encrypted room, for devices which can't read the bot's encrypted
        messages. matrix-nio encrypts everything it sends to an encrypted room, so it's sent without it.
        :param room_id:
        :param message: plain text
        :return:
        """

        path: str = f"/_matrix/client/v3/rooms/{quote(room_id, safe='')}/send/m.room.message/{uuid.uuid4()}"
        status, response = await self.cross_signing.request("PUT", path, {"msgtype": "m.notice", "body": message, "m.mentions": {}})
        if status != 200:
            logger.warning(f"Could not send an unencrypted notice to {room_id}: {status} {response}")

    async def __send(self, room_id: str, step: str, flow_id: str, content: dict) -> bool:
        """
        :return: True, if the event has been sent
        """

        content["m.relates_to"] = {"rel_type": "m.reference", "event_id": flow_id}
        return isinstance(await room_send(self.client, room_id, PREFIX + step, content, ignore_unverified_devices=True), RoomSendResponse)

    def __expire(self):
        now: float = time.monotonic()
        for flow_id in [flow_id for flow_id, flow in self.__flows.items() if now - flow.last_activity > FLOW_TIMEOUT]:
            del self.__flows[flow_id]
