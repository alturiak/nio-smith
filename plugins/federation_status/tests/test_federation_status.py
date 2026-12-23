"""
Checks of the federation_status plugin's signature check of server keys (/_matrix/key/v2/server), without a homeserver:
keys signed with a generated Ed25519 key, then changed in the ways a broken or forged answer would be.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/federation_status/tests/test_federation_status.py

Exits with 1 if any check failed.
"""

import base64
import copy
import os
import sys
import time
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import LogWatch  # noqa: E402
from federation_status.federation_status import canonical_json, keys_signed  # noqa: E402

SERVER = "aperture-science.example"
KEY_ID = "ed25519:glados"

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}")
    if not ok:
        failures.append(name)


def unpadded_base64(value: bytes) -> str:
    return base64.b64encode(value).decode().rstrip("=")


def signed_keys(private_key: Ed25519PrivateKey, key_id: str = KEY_ID, server: str = SERVER) -> dict[str, Any]:
    """
    :return: a server's keys as /_matrix/key/v2/server returns them, signed like a homeserver signs them
    """

    public_key: bytes = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    keys: dict[str, Any] = {
        "server_name": server,
        "valid_until_ts": int(time.time() * 1000) + 86_400_000,
        "verify_keys": {key_id: {"key": unpadded_base64(public_key)}},
        "old_verify_keys": {},
    }
    keys["signatures"] = {server: {key_id: unpadded_base64(private_key.sign(canonical_json(keys)))}}
    return keys


def main() -> None:
    private_key = Ed25519PrivateKey.generate()
    keys = signed_keys(private_key)
    check("signed keys are accepted", keys_signed(keys, SERVER))

    with_unsigned = copy.deepcopy(keys)
    with_unsigned["unsigned"] = {"note": "the cake is a lie"}
    check("unsigned is left out of the signed data", keys_signed(with_unsigned, SERVER))

    changed = copy.deepcopy(keys)
    changed["valid_until_ts"] += 1
    check("changed keys are refused", not keys_signed(changed, SERVER))

    other_key = copy.deepcopy(keys)
    other_key["verify_keys"][KEY_ID]["key"] = signed_keys(Ed25519PrivateKey.generate())["verify_keys"][KEY_ID]["key"]
    check("a signature by another key is refused", not keys_signed(other_key, SERVER))

    check("a signature for another server name is refused", not keys_signed(keys, "black-mesa.example"))

    no_signatures = copy.deepcopy(keys)
    del no_signatures["signatures"]
    check("keys without signatures are refused", not keys_signed(no_signatures, SERVER))

    unknown_key = copy.deepcopy(keys)
    unknown_key["signatures"][SERVER] = {"ed25519:caroline": keys["signatures"][SERVER][KEY_ID]}
    check("a signature by a key not in verify_keys is refused", not keys_signed(unknown_key, SERVER))

    other_algorithm = signed_keys(private_key, key_id="curve25519:glados")
    check("keys of other algorithms are ignored", not keys_signed(other_algorithm, SERVER))

    broken_key = copy.deepcopy(keys)
    broken_key["verify_keys"][KEY_ID]["key"] = unpadded_base64(b"too short")
    check("a key of the wrong length is refused", not keys_signed(broken_key, SERVER))

    broken_base64 = copy.deepcopy(keys)
    broken_base64["signatures"][SERVER][KEY_ID] = "not base64!"
    check("a signature that isn't base64 is refused", not keys_signed(broken_base64, SERVER))

    wrong_types = copy.deepcopy(keys)
    wrong_types["signatures"][SERVER][KEY_ID] = 42
    check("a signature that isn't a string is refused", not keys_signed(wrong_types, SERVER))

    second_key = Ed25519PrivateKey.generate()
    two_keys = signed_keys(second_key, key_id="ed25519:wheatley")
    two_keys["signatures"][SERVER][KEY_ID] = "AAAA"
    check("one valid signature among broken ones is enough", keys_signed(two_keys, SERVER))

    unexpected = log.unexpected()
    check("no unexpected errors or warnings", not unexpected)
    print("\n".join(unexpected))
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
