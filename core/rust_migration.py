"""
Moving the bot from matrix-nio to matrix-rust-sdk, on its first start on matrix-rust-sdk, once and without the
admin's help (see "Migration" in docs/RUST_REWRITE.md):

1. matrix-nio syncs the old device one last time, without handling events, to receive the room keys of messages sent
   while the bot was down, and exports all room keys from its store. Skipped with a warning if matrix-nio isn't installed.
2. matrix-rust-sdk logs in as a new device: matrix-nio's encryption state can't be imported.
3. It imports the cross-signing keys (`<store>/cross_signing.json`), signing the new device: users who verified the bot
   keep trusting it. Without them, the bot's encryption setup restores them with the recovery key (core/rust_backend.py).
4. It imports the room keys, so messages from before the switch can still be decrypted.
5. The switch is noted in `<store>/rust/migration.json` with matrix-nio's last sync token, where matrix-rust-sdk's first
   sync continues, and the old device is logged out. matrix-nio's store stays
   untouched, so an earlier version of the bot can still be started, logging in as yet another device.
"""

import json
import logging
import os
import secrets
import time
from typing import Any

from core.errors import ConfigError

logger = logging.getLogger(__name__)

MIGRATION_FILE = "migration.json"
# keys exported from matrix-nio's store, removed once they're imported
EXPORT_FILE = "nio-room-keys.txt"
# matrix-nio's last sync: only to-device messages (the room keys) matter
LAST_SYNC_FILTER: dict = {
    "room": {"timeline": {"limit": 0}, "state": {"lazy_load_members": True}, "ephemeral": {"not_types": ["*"]}},
    "presence": {"not_types": ["*"]},
}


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


def note_moved(rust_store: str, old_device: str | None, new_device: str, token: str | None = None) -> None:
    """
    Note that the bot has moved from matrix-nio, so it doesn't move again. 1.0.0 refuses to start on a matrix-nio store
    without this note

    :param token: matrix-nio's last sync token, see nio_sync_token()
    """

    state: dict = {"migrated_at": int(time.time() * 1000), "old_device": old_device, "new_device": new_device}
    if token:
        state["nio_sync_token"] = token
    descriptor = os.open(os.path.join(rust_store, MIGRATION_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        json.dump(state, file)


def pending(config: Any, rust_store: str) -> bool:
    """Whether the bot has run on matrix-nio, and hasn't moved to matrix-rust-sdk yet"""
    return migrated_at(rust_store) is None and nio_device(config) is not None


async def export_from_nio(config: Any, device: str, path: str, passphrase: str) -> tuple[bool, str | None]:
    """
    Sync matrix-nio's device one last time and export its room keys

    :param device: matrix-nio's device, see nio_device()
    :return: whether they have been exported, and the token of matrix-nio's last sync before this one, where the Rust
             client continues: the last sync skips the rooms' events
    """

    try:
        from nio import AsyncClient, AsyncClientConfig, LoginError, SyncResponse
    except ModuleNotFoundError:
        logger.warning(
            "matrix-nio isn't installed, so the room keys of the bot's matrix-nio session can't be taken over: messages from before the switch "
            "can only be decrypted with the key backup, messages sent while the bot was down can't be decrypted."
        )
        return False, None

    from core.devicestore import DisplayNameStore

    client = AsyncClient(
        config.homeserver_url,
        config.user_id,
        device_id=device,
        store_path=config.store_filepath,
        config=AsyncClientConfig(store=DisplayNameStore, store_sync_tokens=True, encryption_enabled=True),
    )
    try:
        response = await client.login(password=config.user_password, device_name=config.device_name)
        if isinstance(response, LoginError):
            logger.warning(f"Could not log in with the matrix-nio session {device} to take over its room keys: {response.message}")
            return False, None
        token: str | None = client.loaded_sync_token or None
        sync = await client.sync(timeout=0, sync_filter=LAST_SYNC_FILTER)
        if not isinstance(sync, SyncResponse):
            logger.warning(f"The last sync of the matrix-nio session failed, room keys of messages sent while the bot was down may be missing: {sync}")
        await client.export_keys(path, passphrase)
        return True, token
    except Exception as err:
        logger.warning(f"Could not export the room keys of the matrix-nio session {device}: {err!r}")
        return False, None
    finally:
        await client.close()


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
    Move the bot from its matrix-nio device to a new one of matrix-rust-sdk

    :param client: the client of smith_matrix (smith_matrix.Client), not logged in yet
    :raises MatrixRequestError: if the new device couldn't log in, the bot tries again later
    """

    from core.rust_backend import call
    from smith_api.errors import MatrixRequestError

    device: str | None = nio_device(config)
    if device is None:
        raise RuntimeError("There's no matrix-nio store to move from, check pending() first")
    logger.warning(f"Moving the bot from its matrix-nio session {device} to a new session of matrix-rust-sdk. This happens only once.")
    export_path: str = os.path.join(rust_store, EXPORT_FILE)
    passphrase: str = secrets.token_urlsafe(32)
    exported, token = await export_from_nio(config, device, export_path, passphrase) if config.enable_encryption else (False, None)

    await call(client.login(config.user_id, config.user_password, config.device_name))
    logger.info(f"Logged in as the new session {client.device_id}")

    if config.enable_encryption:
        if seeds := cross_signing_seeds(config):
            try:
                await call(client.import_cross_signing(seeds["master"], seeds["self_signing"], seeds["user_signing"]))
                logger.info("Took over the bot's cross-signing keys, its new session is signed with them")
            except MatrixRequestError as err:
                logger.warning(f"Could not take over the bot's cross-signing keys: {err}")
        if exported:
            try:
                imported, total = await call(client.import_room_keys(export_path, passphrase))
                logger.info(f"Took over {imported} of {total} room keys of the matrix-nio session")
            except MatrixRequestError as err:
                logger.warning(f"Could not take over the room keys of the matrix-nio session: {err}")
            finally:
                os.remove(export_path)

    note_moved(rust_store, device, client.device_id, token)

    # senders would keep encrypting for the old device, and a copy of the old store could read new messages
    try:
        await call(client.delete_device(device, config.user_password))
        logger.info(f"Logged out the matrix-nio session {device}")
    except MatrixRequestError as err:
        if err.status == 404:
            logger.info(f"The matrix-nio session {device} has been logged out already")
        else:
            logger.warning(f"Could not log out the matrix-nio session {device}, please log it out with another client: {err}")
