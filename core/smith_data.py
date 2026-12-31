"""
The data of plugins written for the plugin interface `smith_api`, kept as JSON in `<name>.json`: reading it, converting it
with the plugin's migrations, writing it and keeping backups. Data stored by the old plugin interface (jsonpickle, without
a version) is read as version 1.
"""

import contextlib
import copy
import datetime
import inspect
import json
import logging
import os
import re
import shutil
from typing import Any


from core import legacydata, paths
from core.files import preserve_damaged_file, read_text, write_file_atomically
from smith_api.data import DataStore, stored_form
from smith_api.plugin import Plugin

logger = logging.getLogger(__name__)

# marks the data files written for plugins of the new interface
DATA_FORMAT: str = "smith_api"
# characters of a plugin's data from which on its size is logged, and again each time it has doubled
LARGE_DATA: int = 10_000_000

# copies made by backup() which are kept: the newest ones, and the first one of each of the last days with any, so
# that nobody can push out all useful ones by having many made in a row
KEPT_BACKUPS: int = 5
KEPT_DAYS: int = 5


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
        self.__log_size: int = LARGE_DATA

    def __content(self, values: dict[str, Any]) -> str:
        return json.dumps({"format": DATA_FORMAT, "version": self.__plugin.data_version, "data": values}, indent=2, ensure_ascii=False)

    def __check_size(self, size: int) -> None:
        """Log that the plugin has much data, as nothing else tells why the bot gets slow or runs out of memory"""

        if size < self.__log_size:
            return
        logger.warning(
            f"Plugin {self.__plugin.name} has {size / 1_000_000:.0f} MB of data ({self.filename}). All of it is kept in memory and written "
            f"with each change, which may take several times as much memory and hold up the bot. Check whether it's all needed."
        )
        while self.__log_size <= size:
            self.__log_size *= 2

    def write(self, values: dict[str, Any]) -> None:
        if not values and not os.path.exists(self.filename):
            return
        os.makedirs(os.path.dirname(self.filename) or ".", exist_ok=True)
        content: str = self.__content(values)
        self.__check_size(len(content))
        try:
            write_file_atomically(self.filename, content)
        except OSError as err:
            logger.critical(f"Could not write the data of plugin {self.__plugin.name} to {self.filename}: {err}")
            raise

    def backup(self, values: dict[str, Any]) -> str:
        backup: str = f"{self.filename}.bak.{datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
        try:
            write_file_atomically(backup, self.__content(values))
        except (OSError, ValueError):  # ValueError: text that can't be written as UTF-8
            # each copy has a name of its own, so an incomplete one would never be overwritten
            with contextlib.suppress(OSError):
                os.remove(f"{backup}.tmp")
            raise
        self.__remove_old_backups(backup)
        return backup

    def __remove_old_backups(self, newest: str) -> None:
        """
        Remove all but some copies made by backup(). Not those of versions up to 1.0.0, whose names lack the microseconds:
        they may be the only way back to an earlier version, nor those made by load()

        :param newest: the copy just made, kept even if the clock has been set back
        """

        folder: str = os.path.dirname(self.filename) or "."
        prefix: str = f"{os.path.basename(self.filename)}.bak."
        names: list[str] = sorted(name for name in os.listdir(folder) if re.fullmatch(re.escape(prefix) + r"\d{8}-\d{6}-\d{6}", name))
        first_of_day: dict[str, str] = {}
        for name in names:
            first_of_day.setdefault(name[len(prefix) : len(prefix) + 8], name)
        keep: set[str] = {os.path.basename(newest), *names[-KEPT_BACKUPS:], *list(first_of_day.values())[-KEPT_DAYS:]}
        for name in names:
            if name in keep:
                continue
            try:
                os.remove(os.path.join(folder, name))
            except OSError as err:
                logger.warning(f"Could not remove the old copy {name} of plugin {self.__plugin.name}'s data: {err}")

    async def load(self) -> dict[str, Any]:
        """
        Read the plugin's data and convert it to its data_version, keeping a copy of the file before converting it

        :return: the data, empty if there's none
        :raises DataLoadError: if it's from a newer version of the plugin, or a migration failed
        """

        # data not found in the data folder may still be where the plugin kept it before
        source: str = paths.existing(self.filename, self.__plugin.name)
        try:
            content: str = read_text(source)
        except FileNotFoundError:
            return {}
        except OSError as err:
            raise DataLoadError(f"Could not read {source}: {err}") from err

        self.__check_size(len(content))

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
            # stored by the old interface, possibly with objects in it
            try:
                values = legacydata.decode(content)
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
            if "\\ud" in content.lower():
                # half of a character, as the bot doesn't write it, but other programs do, e.g. `jq -a`. Too deep for it: as it is
                with contextlib.suppress(TypeError):
                    return stored_form(self.__plugin.name, values)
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
                except (Exception, SystemExit) as err:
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
            values = stored_form(self.__plugin.name, values)
        except TypeError as err:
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
