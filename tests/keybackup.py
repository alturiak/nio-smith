"""
Reading the bot's secret storage and key backup with its recovery key, for the release tests: the recovery key, secrets
encrypted with it (m.secret_storage.v1.aes-hmac-sha2) and room keys of the backup (m.megolm_backup.v1.curve25519-aes-sha2).
Kept from the bot's own implementation on matrix-nio, removed in 1.0.0 (matrix-rust-sdk backs up the bot's keys now).
"""

import base64
import hmac
import json
import os
import secrets
from hashlib import sha256

import vodozemac
from Crypto.Cipher import AES
from Crypto.Hash import SHA256
from Crypto.Protocol.KDF import HKDF

from crosssigning import KEY_USAGES, decode_base64, encode_base64

SECRET_STORAGE_ALGORITHM = "m.secret_storage.v1.aes-hmac-sha2"
BACKUP_ALGORITHM = "m.megolm_backup.v1.curve25519-aes-sha2"
MEGOLM_ALGORITHM = "m.megolm.v1.aes-sha2"
# recovery keys start with these bytes and end with a parity byte, so that typos are noticed
RECOVERY_KEY_PREFIX = bytes([0x8B, 0x01])
BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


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


def decrypt_session(private_key: str, session_data: dict) -> dict:
    """Decrypt a room key of the backup"""

    decryption = vodozemac.PkDecryption.from_key(vodozemac.Curve25519SecretKey.from_base64(private_key))
    message = vodozemac.Message(decode_base64(session_data["ciphertext"]), decode_base64(session_data["mac"]), decode_base64(session_data["ephemeral"]))
    return json.loads(decryption.decrypt(message))
