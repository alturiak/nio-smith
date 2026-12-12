"""
Where the bot and its plugins keep their files: the configuration folder (the bot's `config.yaml` and
`plugins/<name>/<name>.yaml`, never written to) and the data folder (the store, the log file, and `plugins/<name>/` with
each plugin's data, state and other files). Both default to the working directory, today's layout. Plugins' code may be
in any plugin folder, see core/pluginloader.py.

Files of plugins not found in their new place are read from where they were before, `plugins/<name>/` in the working
directory or next to the plugin's code, with a warning naming where they belong.
"""

import logging
import os

logger = logging.getLogger(__name__)

CONFIG_DIR_VARIABLE: str = "NIO_SMITH_CONFIG_DIR"
DATA_DIR_VARIABLE: str = "NIO_SMITH_DATA_DIR"

# set by main.py with configure(), before plugins are imported, None for the working directory
config_dir: str | None = None
data_dir: str | None = None
# the plugin folder each plugin's code is in, by name, set by the plugin loader before importing them
code_folders: dict[str, str] = {}
# files already warned about, see existing()
_warned: set[str] = set()


def configure(config: str | None, data: str | None) -> None:
    """
    :param config: the configuration folder, the working directory if None
    :param data: the data folder, the working directory if None
    """

    global config_dir, data_dir
    config_dir = os.path.abspath(config) if config else None
    data_dir = os.path.abspath(data) if data else None


def __base(folder: str | None) -> str:
    """A folder to build paths on: relative paths stay relative if it's the working directory, as messages show them"""
    return "" if folder is None or folder == os.path.abspath(".") else folder


def folders(config_file: str | None, config: str | None, data: str | None, environment: dict[str, str]) -> tuple[str, str, str]:
    """
    The configuration folder, the data folder and the bot's configuration file, from the command line and the environment

    :param config_file: the configuration file given as the first argument, None if none is given
    :param config: --config-dir, None if not given
    :param data: --data-dir, None if not given
    :return: the configuration folder: --config-dir, NIO_SMITH_CONFIG_DIR, the folder of the given configuration file or the
             working directory; the data folder: --data-dir, NIO_SMITH_DATA_DIR or the working directory; the configuration
             file: the given one or config.yaml in the configuration folder
    """

    config = config or environment.get(CONFIG_DIR_VARIABLE) or (os.path.dirname(os.path.abspath(config_file)) if config_file else None) or "."
    data = data or environment.get(DATA_DIR_VARIABLE) or "."
    config, data = os.path.abspath(config), os.path.abspath(data)
    return config, data, config_file or os.path.join(__base(config), "config.yaml")


def data_path(path: str) -> str:
    """A path from the bot's configuration, relative ones resolved against the data folder, unchanged if it's the working directory"""

    return os.path.join(__base(data_dir), os.path.expanduser(path))


def plugin_config(name: str, filename: str | None = None) -> str:
    """Where a plugin's configuration file belongs: `<config>/plugins/<name>/<name>.yaml`"""
    return os.path.join(__base(config_dir), "plugins", name, filename or f"{name}.yaml")


def plugin_data(name: str, filename: str | None = None) -> str:
    """Where a plugin's files belong: `<data>/plugins/<name>/`, or a file in it"""
    folder: str = os.path.join(__base(data_dir), "plugins", name)
    return os.path.join(folder, filename) if filename else folder


def old_places(name: str, filename: str) -> list[str]:
    """Where a plugin's file has been kept before: `plugins/<name>/` in the working directory, and next to its code"""

    places: list[str] = [os.path.join("plugins", name, filename)]
    if folder := code_folders.get(name):
        places.append(os.path.join(folder, name, filename))
    return list(dict.fromkeys(places))


def existing(path: str, name: str) -> str:
    """
    The file to read for one that belongs at path: path itself, or the first old place it's found in, with a warning

    :param path: where the file belongs, see plugin_config() and plugin_data()
    :param name: the plugin's name
    :return: path, if it exists or the file isn't found in an old place either
    """

    if os.path.exists(path):
        return path
    for old in old_places(name, os.path.basename(path)):
        if os.path.abspath(old) != os.path.abspath(path) and os.path.exists(old):
            if old not in _warned:
                _warned.add(old)
                logger.warning(f"Plugin {name}: reading {old}, which belongs in {path}. Move it there.")
            return old
    return path
