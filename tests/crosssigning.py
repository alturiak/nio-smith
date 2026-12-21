"""
Cross-signing keys (https://spec.matrix.org/latest/client-server-api/#cross-signing) for the release tests' users on
matrix-nio, which doesn't support them, and checking the bot's signatures. Kept from the bot's own implementation on
matrix-nio, removed in 1.0.0. Clients only show a user's device as verified if the user has a master key, which signs the
self-signing key, which in turn signs the device.
"""

import base64
import json
import logging
import os
from collections.abc import Awaitable, Callable
from hashlib import sha256

from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa
from nio import AsyncClient
from nio.api import Api

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 30  # seconds
KEY_USAGES = ["master", "self_signing", "user_signing"]


def encode_base64(data: bytes) -> str:
    """Unpadded base64, as used by matrix"""
    return base64.b64encode(data).decode().rstrip("=")


def decode_base64(data: str) -> bytes:
    return base64.b64decode(data + "=" * (-len(data) % 4))


def sha256_base64(data: str) -> str:
    return encode_base64(sha256(data.encode()).digest())


def unsigned_part(json_object: dict) -> str:
    """The canonical json signed in a signed json object: without its signatures and unsigned data"""
    return Api.to_canonical_json({key: value for key, value in json_object.items() if key not in ["signatures", "unsigned"]})


def verify_signature(public_key: str, json_object: dict, signature: str | None) -> bool:
    """
    :param public_key: the ed25519 key, unpadded base64
    :param json_object: the signed json object
    :param signature: its signature by the key
    :return: True if the signature is valid
    """

    if not signature:
        return False
    try:
        key = eddsa.import_public_key(decode_base64(public_key))
        eddsa.new(key, "rfc8032").verify(unsigned_part(json_object).encode(), decode_base64(signature))
        return True
    except (ValueError, TypeError):
        return False


class SigningKey:
    """An ed25519 key pair, saved as its seed"""

    def __init__(self, seed: bytes | None = None):
        self.__key = ECC.construct(curve="Ed25519", seed=seed) if seed else ECC.generate(curve="Ed25519")
        self.public_key: str = encode_base64(self.__key.public_key().export_key(format="raw"))

    @property
    def seed(self) -> str:
        return encode_base64(self.__key.seed)

    @property
    def key_id(self) -> str:
        return f"ed25519:{self.public_key}"

    def sign(self, json_object: dict) -> str:
        """Sign a json object, without its signatures and unsigned data"""
        return encode_base64(eddsa.new(self.__key, "rfc8032").sign(unsigned_part(json_object).encode()))


class CrossSigning:
    def __init__(self, client: AsyncClient, store_path: str, password: str, replace_keys: bool = False):
        """
        :param client: the bot's client, logged in with encryption enabled
        :param store_path: directory to keep the private keys in
        :param password: the bot's password, needed to upload new keys
        :param replace_keys: replace cross-signing keys on the server whose private keys the bot doesn't have
        """
        self.client = client
        self.password = password
        self.replace_keys = replace_keys
        self.__keys_path = os.path.join(store_path, "cross_signing.json")
        self.__keys: dict[str, SigningKey] = {}
        # public master key, once it's on the server and signs the bot's device
        self.master_key: str | None = None
        # the bot's device keys as on the server, signed by its device and its self-signing key, once they are
        self.device_keys: dict | None = None
        # reads the private keys from secret storage, if they're missing or don't match the server's, before replacing them:
        # returns their seeds by usage, None if there are none
        self.restore_keys: Callable[[], Awaitable[dict[str, str] | None]] | None = None

    async def setup(self) -> bool:
        """
        Make sure the bot has cross-signing keys on the server and its device is signed with them
        :return: True, if the bot's identity can be verified by others
        """

        user_id: str = self.client.user_id
        status, response = await self.request("POST", "/_matrix/client/v3/keys/query", {"device_keys": {user_id: []}})
        if status != 200:
            logger.error(f"Could not query the bot's cross-signing keys: {status} {response}")
            return False

        server_master: str | None = self.__public_key(response.get("master_keys", {}).get(user_id))
        server_self_signing: str | None = self.__public_key(response.get("self_signing_keys", {}).get(user_id))
        self.__load()
        local_matches: bool = (
            bool(self.__keys) and self.__keys["master"].public_key == server_master and self.__keys["self_signing"].public_key == server_self_signing
        )

        if not local_matches and server_master and self.restore_keys:
            local_matches = await self.__restore(server_master, server_self_signing)

        if not local_matches:
            if server_master and not await self.__may_replace_keys():
                return False
            if server_master or not self.__keys:
                # new keys are saved before uploading them, so that they aren't lost if the bot stops in between
                self.__keys = {usage: SigningKey() for usage in KEY_USAGES}
                self.__save()
            if not await self.__upload_keys():
                return False
            logger.info(f"Uploaded new cross-signing keys, the master key is {self.__keys['master'].public_key}")

        device: dict | None = response.get("device_keys", {}).get(user_id, {}).get(self.client.device_id)
        if device is None:
            logger.error(f"The keys of the bot's device {self.client.device_id} aren't on the server yet.")
            return False
        self_signing: SigningKey = self.__keys["self_signing"]
        if not local_matches or self_signing.key_id not in device.get("signatures", {}).get(user_id, {}):
            if not await self.__sign_device(device):
                return False
            logger.info(f"Signed the bot's device {self.client.device_id} with its self-signing key")

        self.master_key = self.__keys["master"].public_key
        device_keys: dict = {key: value for key, value in device.items() if key != "unsigned"}
        device_keys["signatures"] = {user_id: {**device.get("signatures", {}).get(user_id, {}), self_signing.key_id: self_signing.sign(device)}}
        self.device_keys = device_keys
        return True

    def send_device_keys(self):
        """
        Include the bot's device keys in its encrypted to-device messages, e.g. room keys, so that their recipients know
        that the device is cross-signed even if they haven't queried its keys yet (MSC4147). matrix-nio builds the
        message in its Olm machine's _olm_encrypt(), which is replaced by a copy adding them. Check it before upgrading
        matrix-nio. Applied to the client's current Olm machine, so again after it's replaced by a new login.
        :return:
        """

        olm = self.client.olm
        if olm is None or getattr(olm, "_sends_device_keys", False):
            return

        def olm_encrypt(session, recipient_device, message_type, content):
            payload: dict = {
                "sender": olm.user_id,
                "sender_device": olm.device_id,
                "keys": {"ed25519": olm.account.identity_keys["ed25519"]},
                "recipient": recipient_device.user_id,
                "recipient_keys": {"ed25519": recipient_device.ed25519},
                "type": message_type,
                "content": content,
            }
            if self.device_keys:
                payload["sender_device_keys"] = self.device_keys

            olm_message = session.encrypt(Api.to_json(payload))
            olm.store.save_session(recipient_device.curve25519, session)
            olm_type, ciphertext = olm_message.to_parts()
            return {
                "algorithm": olm._olm_algorithm,
                "sender_key": olm.account.identity_keys["curve25519"],
                "ciphertext": {recipient_device.curve25519: {"type": olm_type, "body": encode_base64(ciphertext)}},
            }

        olm._olm_encrypt = olm_encrypt
        olm._sends_device_keys = True

    async def __restore(self, server_master: str, server_self_signing: str | None) -> bool:
        """
        Restore the private keys from secret storage, e.g. after the store was lost
        :return: True, if they match the keys on the server and have been saved
        """

        seeds: dict[str, str] | None = await self.restore_keys()
        if not seeds:
            return False
        try:
            keys: dict[str, SigningKey] = {usage: SigningKey(decode_base64(seeds[usage])) for usage in KEY_USAGES}
        except (KeyError, ValueError, TypeError) as err:
            logger.warning(f"The cross-signing keys in secret storage can't be read, so they aren't restored: {err!r}")
            return False
        if keys["master"].public_key != server_master or keys["self_signing"].public_key != server_self_signing:
            logger.warning("The cross-signing keys in secret storage don't match the bot's keys on the server, so they aren't restored.")
            return False
        self.__keys = keys
        self.__save()
        logger.info(f"Restored the bot's cross-signing keys from secret storage, the master key is {server_master}")
        return True

    async def __may_replace_keys(self) -> bool:
        """
        Check whether the account's cross-signing keys, whose private keys the bot doesn't have, may be replaced. They're
        replaced if replace_cross_signing_keys is set or the bot is the account's only session: other sessions would lose
        their cross-signing, and clients excluding devices that aren't cross-signed (MSC4153) would exclude them.
        :return: True, if the keys may be replaced
        """

        user_id: str = self.client.user_id
        consequences: str = (
            f"Everyone who has verified {user_id} before has to verify it again, and other sessions of {user_id} are no " f"longer cross-signed."
        )
        if self.replace_keys:
            logger.warning(f"Replacing the cross-signing keys of {user_id}, as replace_cross_signing_keys is set. {consequences}")
            return True

        others: list[dict] | None = await self.other_sessions()
        if others is None:
            logger.error(f"Could not list the sessions of {user_id}, so its cross-signing keys aren't replaced.")
            return False
        if not others:
            logger.warning(
                f"Replacing the cross-signing keys of {user_id}, whose private keys the bot doesn't have, as the bot is its "
                f"only session. Everyone who has verified {user_id} before has to verify it again."
            )
            return True

        sessions: str = self.describe_sessions(others)
        logger.error(
            f"{user_id} already has cross-signing keys whose private keys the bot doesn't have, e.g. because it has been "
            f"logged in with another client, and the account has other sessions: {sessions}. Users can't verify the bot, "
            f"and clients excluding devices that aren't cross-signed (MSC4153, announced by Element) won't show its "
            f"messages in encrypted rooms or share their room keys with it. If {user_id} is only used by the bot, log out "
            f"the other sessions, the keys are replaced on the next start. To replace them anyway, set matrix: "
            f"replace_cross_signing_keys: true. {consequences}"
        )
        return False

    async def other_sessions(self) -> list[dict] | None:
        """
        :return: the account's sessions other than the bot's, as listed by the homeserver, None if they couldn't be listed
        """

        status, response = await self.request("GET", "/_matrix/client/v3/devices")
        if status != 200:
            logger.error(f"Could not list the sessions of {self.client.user_id}: {status} {response}")
            return None
        return [device for device in response.get("devices", []) if device.get("device_id") != self.client.device_id]

    @staticmethod
    def describe_sessions(sessions: list[dict]) -> str:
        return ", ".join(f"{device.get('device_id')} ({device.get('display_name') or 'no name'})" for device in sessions)

    @property
    def seeds(self) -> dict[str, str]:
        """The private keys by usage, as unpadded base64 of their seeds, the format of secret storage. Empty before setup()"""
        return {usage: key.seed for usage, key in self.__keys.items()}

    def sign_with_master(self, json_object: dict) -> tuple[str, str]:
        """
        Sign a json object with the master key, without its signatures and unsigned data
        :return: the key id and the signature
        """

        master: SigningKey = self.__keys["master"]
        return master.key_id, master.sign(json_object)

    async def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        """
        Send a request to the homeserver, as matrix-nio doesn't offer the endpoints needed
        :return: http status and the decoded response
        """

        response = await self.client.send(
            method,
            path,
            data=json.dumps(body) if body is not None else None,
            headers={"Authorization": f"Bearer {self.client.access_token}", "Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        async with response:
            try:
                return response.status, await response.json()
            except Exception:
                # not json, e.g. an error page of a proxy
                return response.status, {}

    @staticmethod
    def __public_key(cross_signing_key: dict | None) -> str | None:
        if not cross_signing_key:
            return None
        return next(iter(cross_signing_key.get("keys", {}).values()), None)

    def __load(self):
        try:
            with open(self.__keys_path) as file:
                seeds: dict[str, str] = json.load(file)
            self.__keys = {usage: SigningKey(decode_base64(seeds[usage])) for usage in KEY_USAGES}
        except FileNotFoundError:
            self.__keys = {}
        except (ValueError, KeyError) as err:
            logger.error(f"Could not read {self.__keys_path}: {err!r}")
            self.__keys = {}

    def __save(self):
        # the private keys allow signing in the bot's name, only the bot's user may read them
        descriptor = os.open(self.__keys_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as file:
            json.dump({usage: key.seed for usage, key in self.__keys.items()}, file)

    def __cross_signing_key(self, usage: str) -> dict:
        key: SigningKey = self.__keys[usage]
        return {"user_id": self.client.user_id, "usage": [usage], "keys": {key.key_id: key.public_key}}

    async def __upload_keys(self) -> bool:
        user_id: str = self.client.user_id
        master: SigningKey = self.__keys["master"]

        master_key: dict = self.__cross_signing_key("master")
        # signing the master key with the device isn't required, but lets other devices of the bot's user trust it
        master_key["signatures"] = {user_id: {f"ed25519:{self.client.device_id}": self.client.olm.sign_json(master_key)}}
        body: dict = {"master_key": master_key}
        for usage in ["self_signing", "user_signing"]:
            key: dict = self.__cross_signing_key(usage)
            key["signatures"] = {user_id: {master.key_id: master.sign(key)}}
            body[f"{usage}_key"] = key

        status, response = await self.request("POST", "/_matrix/client/v3/keys/device_signing/upload", body)
        if status == 401 and "session" in response:
            # the first upload may be allowed without, replacing keys requires authentication
            body["auth"] = {
                "type": "m.login.password",
                "identifier": {"type": "m.id.user", "user": user_id},
                "password": self.password,
                "session": response["session"],
            }
            status, response = await self.request("POST", "/_matrix/client/v3/keys/device_signing/upload", body)
        if status != 200:
            logger.error(f"Could not upload the bot's cross-signing keys: {status} {response}")
            return False
        return True

    async def __sign_device(self, device: dict) -> bool:
        self_signing: SigningKey = self.__keys["self_signing"]
        signed: dict = {key: value for key, value in device.items() if key not in ["signatures", "unsigned"]}
        signed["signatures"] = {self.client.user_id: {self_signing.key_id: self_signing.sign(device)}}

        status, response = await self.request("POST", "/_matrix/client/v3/keys/signatures/upload", {self.client.user_id: {self.client.device_id: signed}})
        if status != 200 or response.get("failures"):
            logger.error(f"Could not sign the bot's device: {status} {response}")
            return False
        return True
