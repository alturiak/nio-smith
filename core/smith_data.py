"""
The data of plugins written for the plugin interface `smith_api`, kept as JSON in `<name>.json`: reading it, converting it
with the plugin's migrations, writing it and keeping backups. Data stored by the old plugin interface (jsonpickle, without
a version) is read as version 1.
"""

import copy
import datetime
import inspect
import json
import logging
import os
import shutil
from typing import Any

import jsonpickle

from core import paths
from core.files import preserve_damaged_file, write_file_atomically
from smith_api.data import DataStore
from smith_api.plugin import Plugin

logger = logging.getLogger(__name__)

# marks the data files written for plugins of the new interface
DATA_FORMAT: str = "smith_api"


class DataLoadError(Exception):
    """A plugin's data can't be loaded, the plugin isn't started"""


class JsonFileStore(DataStore):
    """
    A plugin's data in a JSON file

    :param plugin: the plugin
    :param filename: its data file, `<name>.json`
    """

    def __init__(self, plugin: Plugin, filename: str):
        self.__plugin: Plugin = plugin
        self.filename: str = filename

    def __content(self, values: dict[str, Any]) -> str:
        return json.dumps({"format": DATA_FORMAT, "version": self.__plugin.data_version, "data": values}, indent=2, ensure_ascii=False)

    def write(self, values: dict[str, Any]) -> None:
        if not values and not os.path.exists(self.filename):
            return
        os.makedirs(os.path.dirname(self.filename) or ".", exist_ok=True)
        try:
            write_file_atomically(self.filename, self.__content(values))
        except OSError as err:
            logger.critical(f"Could not write the data of plugin {self.__plugin.name} to {self.filename}: {err}")
            raise

    def backup(self, values: dict[str, Any]) -> str:
        backup: str = f"{self.filename}.bak.{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        write_file_atomically(backup, self.__content(values))
        return backup

    async def load(self) -> dict[str, Any]:
        """
        Read the plugin's data and convert it to its data_version, keeping a copy of the file before converting it

        :return: the data, empty if there's none
        :raises DataLoadError: if it's from a newer version of the plugin, or a migration failed
        """

        # data not found in the data folder may still be where the plugin kept it before
        source: str = paths.existing(self.filename, self.__plugin.name)
        try:
            with open(source) as file:
                content: str = file.read()
        except FileNotFoundError:
            return {}
        except OSError as err:
            raise DataLoadError(f"Could not read {source}: {err}") from err

        try:
            stored: Any = json.loads(content)
        except ValueError as err:
            preserve_damaged_file(source)
            raise DataLoadError(f"Could not read {source}, it isn't JSON: {err}") from err

        if isinstance(stored, dict) and stored.get("format") == DATA_FORMAT:
            version: Any = stored.get("version")
            values: Any = stored.get("data")
            if not isinstance(version, int) or not isinstance(values, dict):
                preserve_damaged_file(source)
                raise DataLoadError(f"{source} lacks the version or the data")
        else:
            # stored by the old interface, possibly with objects in it. Only for files of the bot's own data directory:
            # jsonpickle isn't safe for data from elsewhere
            try:
                values = jsonpickle.decode(content, keys=False)
            except Exception as err:
                preserve_damaged_file(source)
                raise DataLoadError(f"Could not read {source}: {err}") from err
            if not isinstance(values, dict):
                raise DataLoadError(f"{source} doesn't contain data stored under keys")
            version = 1
            logger.info(f"Plugin {self.__plugin.name}: reading {source}, stored by the old plugin interface, as version 1 of its data")

        if version > self.__plugin.data_version:
            raise DataLoadError(
                f"{source} has been stored by a newer version of plugin {self.__plugin.name} (data version {version}, "
                f"this one reads up to {self.__plugin.data_version}). Update the plugin, or restore a backup of the file."
            )
        if version == self.__plugin.data_version and isinstance(stored, dict) and stored.get("format") == DATA_FORMAT and source == self.filename:
            return values

        if version < self.__plugin.data_version:
            # in the data folder, the old place may be read-only
            backup: str = f"{self.filename}.bak.v{version}.{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
            try:
                os.makedirs(os.path.dirname(backup) or ".", exist_ok=True)
                shutil.copy2(source, backup)
            except OSError as err:
                raise DataLoadError(f"Could not keep a copy of {source} before converting it: {err}") from err
            for from_version in range(version, self.__plugin.data_version):
                migration = self.__plugin.migrations[from_version]
                try:
                    result: Any = migration.handler(copy.deepcopy(values))
                    if inspect.isawaitable(result):
                        result = await result
                except Exception as err:
                    logger.exception(f"Migration {migration.handler.__qualname__} of plugin {self.__plugin.name} failed:")
                    raise DataLoadError(
                        f"Could not convert the data of plugin {self.__plugin.name} from version {from_version}: {err!r}. {source} is unchanged."
                    ) from err
                if not isinstance(result, dict):
                    raise DataLoadError(f"Migration {migration.handler.__qualname__} of plugin {self.__plugin.name} didn't return a dictionary")
                values = result
            logger.warning(
                f"Converted the data of plugin {self.__plugin.name} from version {version} to {self.__plugin.data_version}, "
                f"the previous version is kept as {backup}"
            )

        try:
            json.dumps(values)
        except (TypeError, ValueError) as err:
            raise DataLoadError(
                f"The data of plugin {self.__plugin.name} can't be stored as JSON, its migrations have to convert objects stored by the old "
                f"plugin interface: {err}"
            ) from err
        try:
            self.write(values)
        except OSError as err:
            raise DataLoadError(f"Could not write {self.filename}: {err}") from err
        return values


def check_migrations(plugin: Plugin) -> list[int]:
    """:return: the versions of the plugin's data no migration converts from"""
    return [version for version in range(1, plugin.data_version) if version not in plugin.migrations]
