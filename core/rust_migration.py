"""
Moving the bot from matrix-nio to matrix-rust-sdk (see "Migration" in docs/RUST_REWRITE.md). Since 1.0.0, without
matrix-nio, the room keys of its store can't be taken over anymore: the last release with matrix-nio does that, and
1.0.0 refuses to start on a matrix-nio store it hasn't moved from (see check()), unless the admin accepts the loss of
its room keys (`matrix.accept_nio_room_key_loss`). Moving on 1.0.0:

1. matrix-rust-sdk logs in as a new device: matrix-nio's encryption state can't be imported.
2. It imports the cross-signing keys (`<store>/cross_signing.json`), signing the new device: users who verified the bot
   keep trusting it. Without them, the bot's encryption setup restores them with the recovery key (core/rust_backend.py).
3. The switch is noted in `<store>/rust/migration.json`, and the old device is logged out. matrix-nio's store stays
   untouched.

Room keys in the key backup are restored by matrix-rust-sdk, those only in matrix-nio's store are lost. A migration done
by an earlier release may have left matrix-nio's last sync token in `migration.json`, where matrix-rust-sdk's first sync
continues.
"""

import json
import logging
import os
import time
from typing import Any

from core.errors import ConfigError

logger = logging.getLogger(__name__)

MIGRATION_FILE = "migration.json"


def nio_device(config: Any) -> str | None:
    """
    The device of matrix-nio's store to move from: the configured one, or without matrix.device_id (which only matrix-nio
    needs) the only device matrix-nio has a store of

    :return: the device id, None if there is no such store
    :raises ConfigError: if there are stores of several devices and no matrix.device_id telling which one
    """

    if config.device_id:
        path: str = os.path.join(config.store_filepath, f"{config.user_id}_{config.device_id}.db")
        return config.device_id if os.path.isfile(path) else None
    prefix: str = f"{config.user_id}_"
    try:
        devices: list[str] = sorted(
            name.removeprefix(prefix).removesuffix(".db") for name in os.listdir(config.store_filepath) if name.startswith(prefix) and name.endswith(".db")
        )
    except FileNotFoundError:
        return None
    if len(devices) > 1:
        raise ConfigError(
            f"matrix-nio has stores of the devices {', '.join(devices)} in {config.store_filepath}, so the bot doesn't know which one to move to the "
            f"Rust client from: set matrix.device_id to the device it used last"
        )
    return devices[0] if devices else None


def migrated_at(rust_store: str) -> int | None:
    """When the bot moved from matrix-nio (ms since the epoch), None if it hasn't"""

    try:
        with open(os.path.join(rust_store, MIGRATION_FILE)) as file:
            return int(json.load(file)["migrated_at"])
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None


def nio_sync_token(rust_store: str) -> str | None:
    """
    The token of matrix-nio's last sync, where matrix-rust-sdk's first sync continues, so that the messages sent while the
    bot was down are handled once and older ones aren't handled again. Removed with forget_sync_token() once that sync
    succeeded

    :return: the token, None if there is none (anymore)
    """

    try:
        with open(os.path.join(rust_store, MIGRATION_FILE)) as file:
            return json.load(file).get("nio_sync_token")
    except (FileNotFoundError, ValueError, AttributeError):
        return None


def forget_sync_token(rust_store: str) -> None:
    """Remove matrix-nio's sync token after matrix-rust-sdk's first sync"""

    path: str = os.path.join(rust_store, MIGRATION_FILE)
    with open(path) as file:
        state: dict = json.load(file)
    state.pop("nio_sync_token", None)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        json.dump(state, file)


def check(config: Any, rust_store: str) -> None:
    """
    The start-up check of 1.0.0, before the bot logs in as a new device: a matrix-nio store the bot hasn't moved from stops
    the start, as the room keys only in it would be lost, unless matrix.accept_nio_room_key_loss accepts that

    :raises ConfigError: if there's such a store and the loss isn't accepted, or it isn't clear which of several stores to
                         move from (see nio_device())
    """

    if migrated_at(rust_store) is not None:
        return
    device: str | None = nio_device(config)
    if device is None:
        return
    if getattr(config, "accept_nio_room_key_loss", False):
        logger.warning(
            f"Starting with the matrix-nio store of device {device} in {config.store_filepath}, which the bot hasn't moved from "
            "(matrix.accept_nio_room_key_loss): its room keys are lost, only those in the key backup are kept"
        )
        return
    raise ConfigError(
        f"Found the matrix-nio store of device {device} in {config.store_filepath}, which the bot hasn't moved to matrix-rust-sdk from: since 1.0.0 "
        "the room keys in it can't be taken over anymore. Run the last release with matrix-nio (v0.3) once first, which moves the bot, see "
        '"Upgrade paths" in docs/SETUP.md, or set matrix.accept_nio_room_key_loss: true to start anyway, keeping only the room keys in the key backup'
    )


def note_moved(rust_store: str, old_device: str, new_device: str) -> None:
    """Note that the bot has moved from matrix-nio, so it doesn't move again, and check() lets it start"""

    descriptor = os.open(os.path.join(rust_store, MIGRATION_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        json.dump({"migrated_at": int(time.time() * 1000), "old_device": old_device, "new_device": new_device}, file)


def pending(config: Any, rust_store: str) -> bool:
    """Whether the bot has run on matrix-nio, and hasn't moved to matrix-rust-sdk yet"""
    return migrated_at(rust_store) is None and nio_device(config) is not None


def cross_signing_seeds(config: Any) -> dict[str, str] | None:
    """The private cross-signing keys of matrix-nio (core/crosssigning.py), None if there are none"""

    try:
        with open(os.path.join(config.store_filepath, "cross_signing.json")) as file:
            seeds: dict = json.load(file)
        return {usage: seeds[usage] for usage in ("master", "self_signing", "user_signing")}
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError) as err:
        logger.warning(f"Could not read the cross-signing keys of the matrix-nio session: {err!r}")
        return None


async def migrate(client: Any, config: Any, rust_store: str) -> None:
    """
    Move the bot from its matrix-nio device to a new one of matrix-rust-sdk, without the room keys of matrix-nio's store

    :param client: the client of smith_matrix (smith_matrix.Client), not logged in yet
    :raises MatrixRequestError: if the new device couldn't log in, the bot tries again later
    """

    from core.rust_backend import call
    from smith_api.errors import MatrixRequestError

    device: str | None = nio_device(config)
    if device is None:
        raise RuntimeError("There's no matrix-nio store to move from, check pending() first")
    logger.warning(
        f"Moving the bot from its matrix-nio session {device} to a new session of matrix-rust-sdk, without the room keys of matrix-nio's store: "
        "messages from before the switch can only be decrypted with the key backup. This happens only once."
    )

    await call(client.login(config.user_id, config.user_password, config.device_name))
    logger.info(f"Logged in as the new session {client.device_id}")

    if config.enable_encryption:
        if seeds := cross_signing_seeds(config):
            try:
                await call(client.import_cross_signing(seeds["master"], seeds["self_signing"], seeds["user_signing"]))
                logger.info("Took over the bot's cross-signing keys, its new session is signed with them")
            except MatrixRequestError as err:
                logger.warning(f"Could not take over the bot's cross-signing keys: {err}")

    note_moved(rust_store, device, client.device_id)

    # senders would keep encrypting for the old device, and a copy of the old store could read new messages
    try:
        await call(client.delete_device(device, config.user_password))
        logger.info(f"Logged out the matrix-nio session {device}")
    except MatrixRequestError as err:
        if err.status == 404:
            logger.info(f"The matrix-nio session {device} has been logged out already")
        else:
            logger.warning(f"Could not log out the matrix-nio session {device}, please log it out with another client: {err}")
