#!/usr/bin/env python3

import argparse
import logging
import asyncio
import os
from asyncio import sleep
import signal
from nio import (
    AsyncClient,
    AsyncClientConfig,
    RoomMessageNotice,
    RoomMessageText,
    InviteEvent,
    LocalProtocolError,
    LoginError,
    SyncResponse,
    ReactionEvent,
    RoomMessageUnknown,
    UnknownEvent,
    UnknownToDeviceEvent,
    KeyVerificationStart,
)
from core.callbacks import Callbacks
from core.config import Config
from core import fuzzy
from core import niofixes
from core.crosssigning import CrossSigning
from core.keybackup import KeyBackup
from core.verification import Verifier
from core.devicestore import DisplayNameStore
from core.devicetrust import DeviceTrust
from core.roomcache import RoomCache
from core.roomupgrade import RoomUpgrader
from aiohttp.client_exceptions import ServerDisconnectedError, ClientConnectionError, ClientConnectorError

from core import paths, smith_host
from core.pluginloader import PLUGIN_DIRS_VARIABLE, PluginLoader, plugin_folders

logger = logging.getLogger(__name__)
try:
    import uvloop
except ModuleNotFoundError:
    uvloop = None
    logger.info("not using uvloop, falling back to asyncio event loop")

client: AsyncClient
plugin_loader: PluginLoader


async def run_plugins(response):
    """Start the plugins' timers after the first sync, once the bot is connected"""

    global plugin_loader

    plugin_loader.start_scheduler()


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="nio-smith, a modular Matrix bot")
    parser.add_argument("config", nargs="?", help="the configuration file (default: config.yaml in the configuration folder)")
    parser.add_argument("plugins", nargs="?", help="a further folder of plugins, searched after the bundled ones")
    parser.add_argument(
        "--plugin-dir",
        action="append",
        default=[],
        help=f"a further folder of plugins, searched after the bundled ones in the order given; replaces {PLUGIN_DIRS_VARIABLE} (folders separated by :)",
    )
    parser.add_argument(
        "--config-dir",
        help=f"the configuration folder: config.yaml and plugins/<name>/<name>.yaml; replaces {paths.CONFIG_DIR_VARIABLE} (default: the folder of the "
        "configuration file, or the working directory)",
    )
    parser.add_argument(
        "--data-dir",
        help=f"the data folder: the store, the log file and plugins/<name>/ with the plugins' data; replaces {paths.DATA_DIR_VARIABLE} (default: the "
        "working directory)",
    )
    return parser.parse_args()


def request_stop(sig: signal.Signals, main_task: asyncio.Task) -> None:
    """
    Stop the plugins, then the client. A second signal stops the client right away
    """

    if getattr(request_stop, "requested", False):
        logger.info(f"Received {sig.name} again, exiting right away...")
        main_task.cancel()
        return
    request_stop.requested = True
    logger.info(f"Received {sig.name}, stopping the plugins and exiting...")

    async def shutdown():
        try:
            # the signal may arrive before the plugins have been loaded
            if loader := globals().get("plugin_loader"):
                await loader.stop()
        finally:
            main_task.cancel()

    # referenced, so that it isn't garbage-collected before it's done
    request_stop.task = asyncio.create_task(shutdown())


def handle_signals() -> None:
    """SIGINT is sent by CTRL+C, SIGTERM by service managers like systemd or docker when stopping the bot"""

    loop = asyncio.get_running_loop()
    main_task: asyncio.Task = asyncio.current_task()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, request_stop, sig, main_task)
        except NotImplementedError:
            # e.g. on Windows: stop right away
            signal.signal(sig, lambda number, frame: loop.call_soon_threadsafe(main_task.cancel))


async def main():

    # TODO: this really needs to be replaced
    # probably using https://docs.python.org/3.8/library/functools.html#functools.partial
    global client
    global plugin_loader

    niofixes.apply()

    handle_signals()

    arguments = parse_arguments()
    config_dir, data_dir, config_path = paths.folders(arguments.config, arguments.config_dir, arguments.data_dir, dict(os.environ))
    for folder in (config_dir, data_dir):
        if not os.path.isdir(folder):
            logger.fatal(f"Folder {folder} doesn't exist, exiting.")
            exit(1)
    paths.configure(config_dir, data_dir)
    if not os.path.isfile(config_path):
        logger.fatal(f"Configuration file {config_path} doesn't exist, exiting.")
        exit(1)
    try:
        plugin_dirs: list[str] = plugin_folders(([arguments.plugins] if arguments.plugins else []) + arguments.plugin_dir, dict(os.environ))
    except FileNotFoundError as err:
        logger.fatal(f"{err}, exiting.")
        exit(1)

    # Read config file
    config = Config(config_path)
    fuzzy.log_availability()

    # Configuration options for the AsyncClient
    client_config = AsyncClientConfig(
        max_limit_exceeded=0,
        max_timeouts=0,
        store=DisplayNameStore,
        store_sync_tokens=True,
        encryption_enabled=config.enable_encryption,
    )

    # Initialize the matrix client
    client = AsyncClient(
        config.homeserver_url,
        config.user_id,
        device_id=config.device_id,
        store_path=config.store_filepath,
        config=client_config,
    )

    # nio keeps room state in memory only. Restore the state saved by the previous run, so that we don't have to
    # request the complete state of every room (full_state sync) on each startup
    room_cache = RoomCache(client, config.store_filepath)
    room_cache.restore()

    # has to be instantiated before the plugins, as their configuration may refer to rooms which have been upgraded
    room_upgrader = RoomUpgrader(client, config.store_filepath, follow=config.follow_room_upgrades, leave_old_room=config.leave_upgraded_rooms)

    # instantiate the pluginLoader
    plugin_loader = PluginLoader(config, client, plugin_dirs)
    plugin_loader.load()
    await plugin_loader.start()
    plugin_loader.room_upgrader = room_upgrader
    room_upgrader.plugin_loader = plugin_loader

    # Set up event callbacks
    callbacks = Callbacks(client, config, plugin_loader)
    client.add_event_callback(callbacks.message, (RoomMessageText,))
    client.add_event_callback(callbacks.notice, (RoomMessageNotice,))
    client.add_event_callback(callbacks.invite, (InviteEvent,))
    client.add_event_callback(callbacks.reaction, (ReactionEvent,))
    client.add_response_callback(run_plugins)
    client.add_response_callback(room_cache.save, SyncResponse)
    client.add_response_callback(room_upgrader.on_sync, SyncResponse)

    cross_signing: CrossSigning | None = None
    device_trust: DeviceTrust | None = None
    key_backup: KeyBackup | None = None
    if config.enable_encryption:
        # lets users verify the bot in direct chats
        cross_signing = CrossSigning(client, config.store_filepath, config.user_password, replace_keys=config.replace_cross_signing_keys)
        verifier = Verifier(client, cross_signing)
        client.add_event_callback(verifier.room_event, (RoomMessageUnknown, UnknownEvent))
        client.add_to_device_callback(verifier.to_device_event, (UnknownToDeviceEvent, KeyVerificationStart))
        if config.exclude_insecure_devices:
            device_trust = DeviceTrust(client, cross_signing)
            callbacks.device_trust = device_trust
            smith_host.device_trust = device_trust
            verifier.device_trust = device_trust
            client.add_response_callback(device_trust.on_sync, SyncResponse)
        backup = KeyBackup(client, cross_signing, config.store_filepath, recovery_key=config.recovery_key, replace=config.replace_cross_signing_keys)
        # restores the cross-signing keys with the recovery key, e.g. after the store was lost, also without key backup
        cross_signing.restore_keys = backup.stored_cross_signing_keys
        if config.key_backup:
            key_backup = backup
            client.add_response_callback(key_backup.on_sync, SyncResponse)

    # Keep trying to reconnect on failure (with some time in-between)
    error_retries: int = 0
    while True:
        try:
            # Try to login with the configured username/password
            try:
                login_response = await client.login(
                    password=config.user_password,
                    device_name=config.device_name,
                )

                # Check if login failed
                sleep_timer: int = 60
                retries: int = 5
                if isinstance(login_response, LoginError):
                    logger.error(f"Failed to login: {login_response.message}, retrying in {sleep_timer}s... ({error_retries})")
                    # try logging in a few times to work around temporary login errors during homeserver restarts
                    if error_retries < retries:
                        error_retries += 1
                        await sleep(sleep_timer)
                        continue
                    else:
                        return False
                else:
                    error_retries = 0

            except LocalProtocolError as e:
                # There's an edge case here where the user enables encryption but hasn't installed
                # the correct C dependencies. In that case, a LocalProtocolError is raised on login.
                # Warn the user if these conditions are met.
                if config.enable_encryption:
                    logger.fatal(
                        "Failed to login and encryption is enabled. Have you installed the correct dependencies? "
                        "https://github.com/poljar/matrix-nio#installation"
                    )
                    return False
                else:
                    # We don't know why this was raised. Throw it at the user
                    logger.fatal(f"Error logging in: {e}")

            # Login succeeded!

            # Sync encryption keys with the server
            # Required for participating in encrypted rooms
            if client.should_upload_keys:
                await client.keys_upload()
            if cross_signing:
                # needs the device keys on the server
                await cross_signing.setup()
                cross_signing.send_device_keys()
                if key_backup:
                    # needs the cross-signing keys
                    await key_backup.setup()
            if device_trust:
                device_trust.attach()

            # restored encrypted rooms need their members' device keys refreshed (nio only does this for rooms in a sync response)
            room_cache.track_users()

            logger.info(f"Logged in as {config.user_id}")
            # only does something if there was no usable room state snapshot
            await room_cache.sync_full_state()
            await client.sync_forever(timeout=30000)

        except (TimeoutError, ClientConnectionError, ServerDisconnectedError, ClientConnectorError) as err:
            # the traceback is only of interest when debugging, print_exc() would write it to stderr at any log level
            logger.debug(f"Connection error: {err!r}", exc_info=True)
            logger.warning(f"Unable to connect to homeserver, retrying in 15s...")

            # Sleep so we don't bombard the server with login requests
            await sleep(15)
        except AttributeError:
            # caught to keep the bot running, logged with their traceback as they may be bugs, e.g. in the bot itself
            logger.exception("Error while connected to the homeserver, logging in again in 15s")
            await sleep(15)
        finally:
            # Make sure to close the client connection on disconnect
            await client.close()


async def run() -> None:
    """Run the bot until it's stopped by a signal"""

    try:
        await main()
    except asyncio.CancelledError:
        logger.info("Stopped")


# event loop policies, which were used to choose uvloop before, are deprecated since Python 3.14
asyncio.run(run(), loop_factory=uvloop.new_event_loop if uvloop else None)
