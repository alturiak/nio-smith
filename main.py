#!/usr/bin/env python3

import argparse
import logging
import asyncio
import os
import signal
from core.backend import Backend
from core.callbacks import Callbacks
from core.config import TEST_BACKEND_VARIABLE, Config
from core.errors import ConfigError
from smith_api.errors import MatrixRequestError
from core import fuzzy
from core.roomupgrade import RoomUpgrader

from core import paths
from core.pluginloader import PLUGIN_DIRS_VARIABLE, PluginLoader, plugin_folders

logger = logging.getLogger(__name__)
try:
    import uvloop
except ModuleNotFoundError:
    uvloop = None
    logger.info("not using uvloop, falling back to asyncio event loop")

plugin_loader: PluginLoader


def create_backend(config: Config) -> Backend | None:
    """The Matrix client: matrix-rust-sdk, or matrix-nio for the release tests. None if it isn't available"""

    if config.backend == "rust":
        from core import rust_backend

        if not rust_backend.available():
            logger.fatal('The bot needs the module smith_matrix, which isn\'t installed: see "smith_matrix" in docs/SETUP.md.')
            return None
        rust_backend.check_version()
        return rust_backend.RustBackend(config)
    from core.nio_backend import NioBackend

    logger.warning(f"The bot runs on matrix-nio ({TEST_BACKEND_VARIABLE}), which is only meant for the release tests")
    return NioBackend(config)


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
    parser.add_argument(
        "--show-recovery-key",
        action="store_true",
        help="print the recovery key of the bot's keys, also if it's encrypted with storage.store_passphrase, and exit",
    )
    return parser.parse_args()


def show_recovery_key(config: Config) -> int:
    """Print the recovery key, for keeping a copy. Returns the exit code"""

    import smith_matrix

    try:
        key: str | None = config.recovery_key or smith_matrix.read_secret(os.path.join(config.store_filepath, "recovery_key"), config.store_passphrase)
    except smith_matrix.RequestError as err:
        print(err.args[0])
        return 1
    print(key.strip() if key else "The bot has no recovery key yet.")
    return 0 if key else 1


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

    global plugin_loader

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
    if arguments.show_recovery_key:
        exit(show_recovery_key(config))
    fuzzy.log_availability()

    # restores the room state of the last run, before the plugins are loaded
    backend: Backend | None = create_backend(config)
    if backend is None:
        exit(1)
    try:
        await backend.open()
    except MatrixRequestError as err:
        logger.fatal(f"Could not open the client's store: {err}")
        exit(1)
    except ConfigError as err:
        logger.fatal(f"{err}, exiting.")
        exit(1)

    # has to be instantiated before the plugins, as their configuration may refer to rooms which have been upgraded
    room_upgrader = RoomUpgrader(
        backend, config.store_filepath, follow=config.follow_room_upgrades, leave_old_room=config.leave_upgraded_rooms, botmasters=config.botmasters or []
    )

    plugin_loader = PluginLoader(config, backend, plugin_dirs)
    plugin_loader.load()
    await plugin_loader.start()
    plugin_loader.room_upgrader = room_upgrader
    room_upgrader.plugin_loader = plugin_loader

    return await backend.run(Callbacks(backend, config, plugin_loader))


async def run() -> None:
    """Run the bot until it's stopped by a signal"""

    # everything the bot writes is only for its own user: the plugins' data, the log and the store
    os.umask(0o077)
    try:
        await main()
    except asyncio.CancelledError:
        logger.info("Stopped")


def run_loop() -> None:
    """
    Run the bot. sys.exit() in a task or callback of a plugin leaves the event loop, as asyncio doesn't keep SystemExit in the
    task: go on then, unless the bot itself has exited
    """

    # event loop policies, which were used to choose uvloop before, are deprecated since Python 3.14
    with asyncio.Runner(loop_factory=uvloop.new_event_loop if uvloop else None) as runner:
        main_task: asyncio.Task = runner.get_loop().create_task(run())
        while True:
            try:
                return runner.get_loop().run_until_complete(main_task)
            except SystemExit:
                if main_task.done():
                    raise
                logger.exception("A plugin tried to exit the bot in a task of its own, going on:")


run_loop()
