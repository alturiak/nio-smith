"""
Cross-signing keys of the bot (https://spec.matrix.org/latest/client-server-api/#cross-signing), which matrix-nio doesn't
support. Clients only show the bot as verified if it has a master key, which signs the self-signing key, which in turn
signs the bot's device. Users verifying the bot sign its master key.
"""

import base64
import json
import logging
import os
from hashlib import sha256
from typing import Dict, Optional, Tuple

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


class SigningKey:
    """An ed25519 key pair, saved as its seed"""

    def __init__(self, seed: Optional[bytes] = None):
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
        signed = {key: value for key, value in json_object.items() if key not in ["signatures", "unsigned"]}
        return encode_base64(eddsa.new(self.__key, "rfc8032").sign(Api.to_canonical_json(signed).encode()))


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
        self.__keys: Dict[str, SigningKey] = {}
        # public master key, once it's on the server and signs the bot's device
        self.master_key: Optional[str] = None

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

        server_master: Optional[str] = self.__public_key(response.get("master_keys", {}).get(user_id))
        server_self_signing: Optional[str] = self.__public_key(response.get("self_signing_keys", {}).get(user_id))
        self.__load()
        local_matches: bool = bool(self.__keys) and self.__keys["master"].public_key == server_master and self.__keys["self_signing"].public_key == server_self_signing

        if not local_matches:
            if server_master and not self.replace_keys:
                logger.error(
                    f"{user_id} already has cross-signing keys whose private keys the bot doesn't have, e.g. because it has "
                    f"been logged in with another client. Users can't verify the bot until they're replaced, which is done "
                    f"by setting matrix: replace_cross_signing_keys: true. Everyone who has verified {user_id} before has "
                    f"to verify it again then."
                )
                return False
            if server_master or not self.__keys:
                # new keys are saved before uploading them, so that they aren't lost if the bot stops in between
                self.__keys = {usage: SigningKey() for usage in KEY_USAGES}
                self.__save()
            if not await self.__upload_keys():
                return False
            logger.info(f"Uploaded new cross-signing keys, the master key is {self.__keys['master'].public_key}")

        device: Optional[dict] = response.get("device_keys", {}).get(user_id, {}).get(self.client.device_id)
        if device is None:
            logger.error(f"The keys of the bot's device {self.client.device_id} aren't on the server yet.")
            return False
        self_signing: SigningKey = self.__keys["self_signing"]
        if not local_matches or self_signing.key_id not in device.get("signatures", {}).get(user_id, {}):
            if not await self.__sign_device(device):
                return False
            logger.info(f"Signed the bot's device {self.client.device_id} with its self-signing key")

        self.master_key = self.__keys["master"].public_key
        return True

    async def request(self, method: str, path: str, body: Optional[dict] = None) -> Tuple[int, dict]:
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
    def __public_key(cross_signing_key: Optional[dict]) -> Optional[str]:
        if not cross_signing_key:
            return None
        return next(iter(cross_signing_key.get("keys", {}).values()), None)

    def __load(self):
        try:
            with open(self.__keys_path) as file:
                seeds: Dict[str, str] = json.load(file)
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
