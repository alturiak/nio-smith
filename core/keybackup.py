"""
Backs up the bot's keys on its homeserver, which matrix-nio doesn't support:
- a recovery key, created on the first start and kept in <store>/recovery_key, or set as matrix.recovery_key
- secret storage (https://spec.matrix.org/latest/client-server-api/#secret-storage), m.secret_storage.v1.aes-hmac-sha2:
  the cross-signing private keys and the backup key, encrypted with the recovery key in the bot's account data
- a server-side key backup (https://spec.matrix.org/latest/client-server-api/#server-side-key-backups),
  m.megolm_backup.v1.curve25519-aes-sha2: every room key the bot receives, uploaded after the sync that brought it

With the recovery key, a bot whose store is lost keeps its identity and can read its encrypted history again, and the bot
can move to another client library (e.g. matrix-rust-sdk) by restoring from it. The bot only uploads, restoring is left
to other clients.
"""

import asyncio
import base64
import hmac
import json
import logging
import os
import secrets
import string
from hashlib import sha256
from urllib.parse import quote

import vodozemac
from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import HKDF
from nio import AsyncClient, SyncResponse
from nio.crypto import InboundGroupSession

from core.crosssigning import CrossSigning, KEY_USAGES, decode_base64, encode_base64, verify_signature

logger = logging.getLogger(__name__)

SECRET_STORAGE_ALGORITHM = "m.secret_storage.v1.aes-hmac-sha2"
BACKUP_ALGORITHM = "m.megolm_backup.v1.curve25519-aes-sha2"
MEGOLM_ALGORITHM = "m.megolm.v1.aes-sha2"
DEFAULT_KEY = "m.secret_storage.default_key"
BACKUP_SECRET = "m.megolm_backup.v1"
CROSS_SIGNING_SECRETS: dict[str, str] = {usage: f"m.cross_signing.{usage}" for usage in KEY_USAGES}
# recovery keys start with these bytes and end with a parity byte, so that typos are noticed
RECOVERY_KEY_PREFIX = bytes([0x8B, 0x01])
BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
# sessions uploaded with one request
UPLOAD_BATCH = 200


class RecoveryKeyError(ValueError):
    pass


def base58_encode(data: bytes) -> str:
    number: int = int.from_bytes(data, "big")
    encoded: str = ""
    while number:
        number, digit = divmod(number, 58)
        encoded = BASE58_ALPHABET[digit] + encoded
    # leading zero bytes are kept as leading "1"s
    return BASE58_ALPHABET[0] * (len(data) - len(data.lstrip(b"\0"))) + encoded


def base58_decode(text: str) -> bytes:
    number: int = 0
    for char in text:
        if char not in BASE58_ALPHABET:
            raise RecoveryKeyError(f"invalid character {char!r}")
        number = number * 58 + BASE58_ALPHABET.index(char)
    leading_zeros: int = len(text) - len(text.lstrip(BASE58_ALPHABET[0]))
    return b"\0" * leading_zeros + (number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b"")


def encode_recovery_key(key: bytes) -> str:
    """The recovery key as shown to users: base58 in groups of 4 characters, as Element shows it"""

    data: bytes = RECOVERY_KEY_PREFIX + key
    parity: int = 0
    for byte in data:
        parity ^= byte
    encoded: str = base58_encode(data + bytes([parity]))
    return " ".join(encoded[i : i + 4] for i in range(0, len(encoded), 4))


def decode_recovery_key(recovery_key: str) -> bytes:
    """
    :return: the 32 bytes of a recovery key, whitespace ignored
    :raises RecoveryKeyError: if it isn't a valid recovery key
    """

    data: bytes = base58_decode("".join(recovery_key.split()))
    if len(data) != len(RECOVERY_KEY_PREFIX) + 32 + 1 or not data.startswith(RECOVERY_KEY_PREFIX):
        raise RecoveryKeyError("not a recovery key")
    parity: int = 0
    for byte in data:
        parity ^= byte
    if parity:
        raise RecoveryKeyError("its parity doesn't match, check it for typos")
    return data[len(RECOVERY_KEY_PREFIX) : -1]


def padded_base64(data: bytes) -> str:
    """Base64 with padding, as Element writes it in secret storage"""
    return base64.b64encode(data).decode()


def secret_keys(key: bytes, name: str) -> tuple[bytes, bytes]:
    """The AES and the HMAC key encrypting a secret of the given name"""

    derived: bytes = HKDF(key, 64, b"\0" * 32, SHA256, context=name.encode())
    return derived[:32], derived[32:]


def encrypt_secret(key: bytes, name: str, secret: str, iv: bytes | None = None) -> dict:
    """
    Encrypt a secret with a secret storage key (m.secret_storage.v1.aes-hmac-sha2)
    :return: iv, ciphertext and mac, base64
    """

    aes_key, mac_key = secret_keys(key, name)
    if iv is None:
        iv = bytearray(os.urandom(16))
        # bit 63 is cleared, so that the counter can't wrap around within a message (as other clients do)
        iv[8] &= 0x7F
        iv = bytes(iv)
    ciphertext: bytes = AES.new(aes_key, AES.MODE_CTR, nonce=b"", initial_value=iv).encrypt(secret.encode())
    mac: bytes = hmac.new(mac_key, ciphertext, sha256).digest()
    return {"iv": padded_base64(iv), "ciphertext": padded_base64(ciphertext), "mac": padded_base64(mac)}


def decrypt_secret(key: bytes, name: str, encrypted: dict) -> str | None:
    """
    :return: the secret, None if the key doesn't match or the data is malformed
    """

    try:
        aes_key, mac_key = secret_keys(key, name)
        ciphertext: bytes = decode_base64(encrypted["ciphertext"].rstrip("="))
        mac: bytes = decode_base64(encrypted["mac"].rstrip("="))
        if not hmac.compare_digest(hmac.new(mac_key, ciphertext, sha256).digest(), mac):
            return None
        iv: bytes = decode_base64(encrypted["iv"].rstrip("="))
        return AES.new(aes_key, AES.MODE_CTR, nonce=b"", initial_value=iv).decrypt(ciphertext).decode()
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def key_description(key: bytes) -> dict:
    """The description of a secret storage key in account data: lets clients check whether a recovery key is the right one"""

    check: dict = encrypt_secret(key, "", "\0" * 32)
    return {"algorithm": SECRET_STORAGE_ALGORITHM, "iv": check["iv"], "mac": check["mac"]}


def matches_description(key: bytes, description: dict) -> bool:
    if description.get("algorithm") != SECRET_STORAGE_ALGORITHM or "iv" not in description or "mac" not in description:
        return False
    try:
        iv: bytes = decode_base64(description["iv"].rstrip("="))
        expected: bytes = decode_base64(description["mac"].rstrip("="))
    except (TypeError, ValueError, AttributeError):
        return False
    actual: bytes = decode_base64(encrypt_secret(key, "", "\0" * 32, iv)["mac"].rstrip("="))
    return hmac.compare_digest(actual, expected)


def backup_public_key(private_key: str) -> str | None:
    """The public key of a backup key (unpadded base64), None if it's malformed"""

    try:
        return vodozemac.Curve25519SecretKey.from_base64(private_key).public_key().to_base64()
    except Exception:
        return None


def encrypt_session(public_key: str, session: InboundGroupSession) -> dict:
    """A room key as uploaded to the backup (m.megolm_backup.v1.curve25519-aes-sha2)"""

    session_data: dict = {
        "algorithm": MEGOLM_ALGORITHM,
        "forwarding_curve25519_key_chain": session.forwarding_chain,
        "sender_claimed_keys": {"ed25519": session.ed25519},
        "sender_key": session.sender_key,
        "session_key": session.export_session(session.first_known_index),
    }
    message = vodozemac.PkEncryption.from_key(vodozemac.Curve25519PublicKey.from_base64(public_key)).encrypt(json.dumps(session_data).encode())
    return {
        "first_message_index": session.first_known_index,
        "forwarded_count": len(session.forwarding_chain),
        # whether the sender's device was verified when the key was received, which matrix-nio doesn't track for room keys
        "is_verified": False,
        "session_data": {
            "ephemeral": encode_base64(message.ephemeral_key),
            "ciphertext": encode_base64(message.ciphertext),
            "mac": encode_base64(message.mac),
        },
    }


def decrypt_session(private_key: str, session_data: dict) -> dict:
    """Decrypt a room key of the backup, used by the release tests"""

    decryption = vodozemac.PkDecryption.from_key(vodozemac.Curve25519SecretKey.from_base64(private_key))
    message = vodozemac.Message(decode_base64(session_data["ciphertext"]), decode_base64(session_data["mac"]), decode_base64(session_data["ephemeral"]))
    return json.loads(decryption.decrypt(message))


class KeyBackup:
    def __init__(self, client: AsyncClient, cross_signing: CrossSigning, store_path: str, recovery_key: str | None = None, replace: bool = False):
        """
        :param client: the bot's client, logged in with encryption enabled
        :param cross_signing: the bot's cross-signing, set up before setup() is called
        :param store_path: directory to keep the recovery key and the state of the backup in
        :param recovery_key: the configured recovery key (matrix.recovery_key), taking precedence over the one in the store
        :param replace: replace secret storage and backups on the server the bot can't read (replace_cross_signing_keys)
        """

        self.client = client
        self.cross_signing = cross_signing
        self.configured_key: str | None = recovery_key
        self.replace: bool = replace
        self.__key_path: str = os.path.join(store_path, "recovery_key")
        self.__state_path: str = os.path.join(store_path, "key_backup.json")
        # the secret storage key: its id and its bytes
        self.__key_id: str | None = None
        self.__key: bytes | None = None
        # the backup version uploaded to, and its public key
        self.version: str | None = None
        self.public_key: str | None = None
        # first known index of each uploaded session, by session id
        self.__uploaded: dict[str, int] = {}
        self.__upload_lock = asyncio.Lock()
        self.__upload_task: asyncio.Task | None = None

    async def setup(self) -> bool:
        """
        Make sure secret storage holds the bot's current keys and the backup can be uploaded to, then upload the room keys
        not backed up yet in the background
        :return: True, if the backup is ready
        """

        self.version = None
        if not self.cross_signing.master_key:
            logger.warning("Not backing up the bot's keys, as its cross-signing isn't set up.")
            return False
        try:
            if not await self.__setup_secret_storage():
                return False
            if not await self.__store_cross_signing_keys():
                return False
            if not await self.__setup_backup():
                return False
        except RecoveryKeyError as err:
            logger.error(f"Not backing up the bot's keys: {err}")
            return False
        self.schedule_upload()
        return True

    async def on_sync(self, response: SyncResponse):
        """Upload the room keys the sync brought"""
        self.schedule_upload()

    def schedule_upload(self):
        """Upload new room keys in the background, so that a large first upload doesn't hold up the sync"""

        if self.version and (self.__upload_task is None or self.__upload_task.done()):
            self.__upload_task = asyncio.create_task(self.upload())

    async def upload(self) -> int:
        """
        Upload the room keys that aren't backed up yet, or only from a later message index
        :return: the number of keys uploaded
        """

        async with self.__upload_lock:
            olm = self.client.olm
            if not self.version or not self.public_key or olm is None:
                return 0
            pending: list[InboundGroupSession] = [
                session for session in olm.inbound_group_store if self.__uploaded.get(session.id, session.first_known_index + 1) > session.first_known_index
            ]
            uploaded: int = 0
            for start in range(0, len(pending), UPLOAD_BATCH):
                batch: list[InboundGroupSession] = pending[start : start + UPLOAD_BATCH]
                rooms: dict = {}
                for session in batch:
                    try:
                        rooms.setdefault(session.room_id, {"sessions": {}})["sessions"][session.id] = encrypt_session(self.public_key, session)
                    except Exception as err:
                        # counted as uploaded below, so that it isn't tried again after every sync
                        logger.warning(f"Could not back up the room key {session.id} of {session.room_id}: {err!r}")
                status, response = await self.cross_signing.request("PUT", f"/_matrix/client/v3/room_keys/keys?version={quote(self.version)}", {"rooms": rooms})
                if status != 200:
                    if response.get("errcode") == "M_WRONG_ROOM_KEYS_VERSION":
                        logger.error(
                            f"The key backup {self.version} has been replaced by another session of {self.client.user_id}, the bot doesn't back up "
                            f"its keys until it's restarted."
                        )
                        self.version = None
                    else:
                        logger.warning(f"Could not upload {len(batch)} room keys to the key backup, trying again after the next sync: {status} {response}")
                    break
                for session in batch:
                    self.__uploaded[session.id] = session.first_known_index
                uploaded += len(batch)
                self.__save_state()
            if uploaded:
                logger.debug(f"Uploaded {uploaded} room keys to the key backup {self.version}")
            return uploaded

    async def stored_cross_signing_keys(self) -> dict[str, str] | None:
        """
        Read the cross-signing private keys from secret storage with the recovery key, without changing anything, e.g. to
        restore them after the store was lost (CrossSigning.restore_keys)
        :return: their seeds by usage, None without a matching recovery key or if one of them is missing
        """

        try:
            key: bytes | None = self.__recovery_key()
            if key is None:
                return None
            key_id: str | None = await self.__matching_key_id(key)
            if key_id is None:
                logger.warning(
                    f"The recovery key doesn't match the secret storage of {self.client.user_id}, so the bot's cross-signing keys can't be restored."
                )
                return None
            self.__key_id, self.__key = key_id, key
            seeds: dict[str, str | None] = {usage: await self.__read_secret(name) for usage, name in CROSS_SIGNING_SECRETS.items()}
        except RecoveryKeyError as err:
            logger.warning(f"Could not restore the bot's cross-signing keys from secret storage: {err}")
            return None
        if not all(seeds.values()):
            logger.warning(f"The secret storage of {self.client.user_id} doesn't hold all of the bot's cross-signing keys, so they can't be restored.")
            return None
        return seeds

    def __recovery_key(self) -> bytes | None:
        """:return: the configured recovery key, or the one in the store, None if there's none"""

        if self.configured_key:
            try:
                return decode_recovery_key(self.configured_key)
            except RecoveryKeyError as err:
                raise RecoveryKeyError(f"matrix.recovery_key is invalid, {err}.")
        return self.__load_key()

    async def __matching_key_id(self, key: bytes) -> str | None:
        """:return: the id of the default secret storage key, if it's the given key"""

        default: dict | None = await self.__account_data(DEFAULT_KEY)
        key_id: str | None = default.get("key") if default else None
        if not key_id:
            return None
        description: dict | None = await self.__account_data(f"m.secret_storage.key.{key_id}")
        return key_id if description and matches_description(key, description) else None

    async def __setup_secret_storage(self) -> bool:
        """Find or create the secret storage key, and make it the default"""

        from_config: bool = bool(self.configured_key)
        key: bytes | None = self.__recovery_key()
        default: dict | None = await self.__account_data(DEFAULT_KEY)
        key_id: str | None = default.get("key") if default else None
        if key_id:
            if key and await self.__matching_key_id(key) == key_id:
                self.__key_id, self.__key = key_id, key
                return True
            if from_config:
                raise RecoveryKeyError(f"matrix.recovery_key doesn't match the secret storage of {self.client.user_id}.")
            if not await self.__may_replace("secret storage"):
                return False

        if key is None:
            key = os.urandom(32)
            # saved before uploading, so that it isn't lost if the bot stops in between
            self.__save_key(key)
            logger.warning(
                f"Created the recovery key of {self.client.user_id}: {encode_recovery_key(key)} - with it, the bot's keys can be restored "
                f"from its key backup, keeping its identity and its encrypted history if its store is lost. Keep a copy outside the store, e.g. in a password manager. It's saved "
                f"in {os.path.abspath(self.__key_path)}, and can be set as matrix.recovery_key."
            )
        key_id = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32))
        if not await self.__put_account_data(f"m.secret_storage.key.{key_id}", key_description(key)):
            return False
        if not await self.__put_account_data(DEFAULT_KEY, {"key": key_id}):
            return False
        logger.info(f"Set up secret storage for {self.client.user_id} with the key {key_id}")
        self.__key_id, self.__key = key_id, key
        return True

    async def __store_cross_signing_keys(self) -> bool:
        """Store the cross-signing private keys in secret storage, unless they're there already"""

        stored: list[str] = []
        for usage, seed in self.cross_signing.seeds.items():
            name: str = CROSS_SIGNING_SECRETS[usage]
            if await self.__read_secret(name) == seed:
                continue
            if not await self.__write_secret(name, seed):
                return False
            stored.append(usage)
        if stored:
            logger.info(f"Stored the bot's cross-signing keys in secret storage: {', '.join(stored)}")
        return True

    async def __setup_backup(self) -> bool:
        """Find or create the backup version, with its key in secret storage"""

        private_key: str | None = await self.__read_secret(BACKUP_SECRET)
        public_key: str | None = backup_public_key(private_key) if private_key else None
        status, current = await self.cross_signing.request("GET", "/_matrix/client/v3/room_keys/version")
        if status == 404:
            current = None
        elif status != 200:
            logger.error(f"Could not get the key backup of {self.client.user_id}: {status} {current}")
            return False

        if current and current.get("algorithm") == BACKUP_ALGORITHM and public_key and current.get("auth_data", {}).get("public_key") == public_key:
            if not await self.__sign_backup(current):
                return False
            self.__use_version(current["version"], public_key)
            return True

        if current and not await self.__may_replace(f"key backup {current.get('version')}"):
            return False
        if not public_key:
            private_key = vodozemac.Curve25519SecretKey().to_base64()
            public_key = backup_public_key(private_key)
            # stored before creating the backup, so that it isn't lost if the bot stops in between
            if not await self.__write_secret(BACKUP_SECRET, private_key):
                return False
        auth_data: dict = {"public_key": public_key}
        auth_data["signatures"] = self.__signatures(auth_data)
        status, response = await self.cross_signing.request(
            "POST", "/_matrix/client/v3/room_keys/version", {"algorithm": BACKUP_ALGORITHM, "auth_data": auth_data}
        )
        if status != 200 or "version" not in response:
            logger.error(f"Could not create a key backup for {self.client.user_id}: {status} {response}")
            return False
        logger.info(f"Created the key backup {response['version']} of {self.client.user_id}, all room keys of the bot are uploaded to it")
        self.__use_version(response["version"], public_key)
        return True

    def __signatures(self, auth_data: dict) -> dict:
        """The signatures of a backup's auth data by the bot's device and master key"""

        user_id: str = self.client.user_id
        unsigned: dict = {key: value for key, value in auth_data.items() if key not in ["signatures", "unsigned"]}
        master_key_id, master_signature = self.cross_signing.sign_with_master(unsigned)
        return {user_id: {f"ed25519:{self.client.device_id}": self.client.olm.sign_json(unsigned), master_key_id: master_signature}}

    async def __sign_backup(self, version: dict) -> bool:
        """Sign the backup with the bot's current device and master key, so that other sessions of the bot trust it"""

        user_id: str = self.client.user_id
        auth_data: dict = version["auth_data"]
        signatures: dict = auth_data.get("signatures", {}).get(user_id, {})
        master_key_id: str = f"ed25519:{self.cross_signing.master_key}"
        device_key_id: str = f"ed25519:{self.client.device_id}"
        device_key: str = self.client.olm.account.identity_keys["ed25519"]
        if verify_signature(self.cross_signing.master_key, auth_data, signatures.get(master_key_id)) and verify_signature(
            device_key, auth_data, signatures.get(device_key_id)
        ):
            return True
        signed: dict = {**auth_data, "signatures": {user_id: {**signatures, **self.__signatures(auth_data)[user_id]}}}
        status, response = await self.cross_signing.request(
            "PUT",
            f"/_matrix/client/v3/room_keys/version/{quote(version['version'])}",
            {"algorithm": BACKUP_ALGORITHM, "auth_data": signed, "version": version["version"]},
        )
        if status != 200:
            logger.error(f"Could not sign the key backup {version['version']} of {self.client.user_id}: {status} {response}")
            return False
        logger.info(f"Signed the key backup {version['version']} with the bot's device and master key")
        return True

    def __use_version(self, version: str, public_key: str):
        self.version, self.public_key = version, public_key
        state: dict = self.__load_state()
        # the sessions uploaded to another version have to be uploaded again
        self.__uploaded = state.get("sessions", {}) if state.get("version") == version and state.get("public_key") == public_key else {}
        self.__save_state()

    async def __may_replace(self, what: str) -> bool:
        """
        Check whether secret storage or a key backup on the server, which the bot can't read, may be replaced: with
        replace_cross_signing_keys set, or if the bot is the account's only session, as for cross-signing keys
        """

        user_id: str = self.client.user_id
        if self.replace:
            logger.warning(f"Replacing the {what} of {user_id}, which the bot can't read, as replace_cross_signing_keys is set.")
            return True
        others: list[dict] | None = await self.cross_signing.other_sessions()
        if others is None:
            logger.error(f"Not backing up the bot's keys, as the sessions of {user_id} couldn't be listed to decide whether its {what} may be replaced.")
            return False
        if not others:
            logger.warning(f"Replacing the {what} of {user_id}, which the bot can't read, as the bot is its only session.")
            return True
        logger.error(
            f"Not backing up the bot's keys: {user_id} already has a {what} the bot can't read, e.g. set up by another client, and the "
            f"account has other sessions: {self.cross_signing.describe_sessions(others)}. Set its recovery key as matrix.recovery_key, "
            f"or, if {user_id} is only used by the bot, log out the other sessions, it's replaced on the next start. To replace it "
            f"anyway, set matrix: replace_cross_signing_keys: true."
        )
        return False

    async def __read_secret(self, name: str) -> str | None:
        """:return: a secret encrypted with the bot's secret storage key, None if there's none or it can't be decrypted"""

        data: dict | None = await self.__account_data(name)
        encrypted: dict | None = (data or {}).get("encrypted", {}).get(self.__key_id)
        return decrypt_secret(self.__key, name, encrypted) if isinstance(encrypted, dict) else None

    async def __write_secret(self, name: str, secret: str) -> bool:
        return await self.__put_account_data(name, {"encrypted": {self.__key_id: encrypt_secret(self.__key, name, secret)}})

    def __account_data_path(self, event_type: str) -> str:
        return f"/_matrix/client/v3/user/{quote(self.client.user_id, safe='')}/account_data/{quote(event_type, safe='')}"

    async def __account_data(self, event_type: str) -> dict | None:
        status, response = await self.cross_signing.request("GET", self.__account_data_path(event_type))
        if status == 404:
            return None
        if status != 200:
            raise RecoveryKeyError(f"could not read {event_type} from the account data of {self.client.user_id}: {status} {response}")
        return response

    async def __put_account_data(self, event_type: str, content: dict) -> bool:
        status, response = await self.cross_signing.request("PUT", self.__account_data_path(event_type), content)
        if status != 200:
            logger.error(f"Could not write {event_type} to the account data of {self.client.user_id}: {status} {response}")
            return False
        return True

    def __load_key(self) -> bytes | None:
        try:
            with open(self.__key_path) as file:
                return decode_recovery_key(file.read())
        except FileNotFoundError:
            return None
        except RecoveryKeyError as err:
            raise RecoveryKeyError(f"{self.__key_path} doesn't hold a valid recovery key, {err}.")

    def __save_key(self, key: bytes):
        # the recovery key decrypts the bot's keys, only the bot's user may read it
        descriptor = os.open(self.__key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as file:
            file.write(encode_recovery_key(key) + "\n")

    def __load_state(self) -> dict:
        try:
            with open(self.__state_path) as file:
                return json.load(file)
        except FileNotFoundError:
            return {}
        except ValueError as err:
            logger.warning(f"Could not read {self.__state_path}, uploading all room keys again: {err!r}")
            return {}

    def __save_state(self):
        temporary: str = f"{self.__state_path}.tmp"
        with open(temporary, "w") as file:
            json.dump({"version": self.version, "public_key": self.public_key, "sessions": self.__uploaded}, file)
        os.replace(temporary, self.__state_path)
