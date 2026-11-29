import logging
import re
import os
import yaml
import sys
from typing import Any
from core.errors import ConfigError

logger = logging.getLogger()

# event types whose "handling event" lines of matrix-nio are dropped, see RoomMessageLogFilter
ROOM_MESSAGE_TYPES: tuple[str, ...] = ("RoomMessageText", "RoomMessageNotice")


class RoomMessageLogFilter(logging.Filter):
    """
    matrix-nio logs every room event it handles at INFO, without its content. For messages and notices, core.callbacks
    logs them at DEBUG instead, with their room and text.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return not record.getMessage().endswith(tuple(f"handling event of type {event_type}" for event_type in ROOM_MESSAGE_TYPES))


class Config:
    def __init__(self, filepath):
        """
        Args:
            filepath (str): Path to config file
        """
        if not os.path.isfile(filepath):
            raise ConfigError(f"Config file '{filepath}' does not exist")

        # Load in the config file at the given filepath
        with open(filepath) as file_stream:
            self.config_dict = yaml.safe_load(file_stream.read())

        # Logging setup
        formatter = logging.Formatter("%(asctime)s | %(name)s [%(levelname)s] %(message)s")

        log_level = self._get_cfg(["logging", "level"], default="INFO")
        logger.setLevel(log_level)
        logging.getLogger("nio.rooms").addFilter(RoomMessageLogFilter())

        file_logging_enabled = self._get_cfg(["logging", "file_logging", "enabled"], default=False)
        file_logging_filepath = self._get_cfg(["logging", "file_logging", "filepath"], default="bot.log")
        if file_logging_enabled:
            handler = logging.FileHandler(file_logging_filepath)
            handler.setFormatter(formatter)
            logger.addHandler(handler)

        console_logging_enabled = self._get_cfg(["logging", "console_logging", "enabled"], default=True)
        if console_logging_enabled:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(formatter)
            logger.addHandler(handler)

        # Storage setup
        self.store_filepath = self._get_cfg(["storage", "store_filepath"], required=True)

        # Create the store folder if it doesn't exist
        if not os.path.isdir(self.store_filepath):
            if not os.path.exists(self.store_filepath):
                os.mkdir(self.store_filepath, 0o700)
            else:
                raise ConfigError(f"storage.store_filepath '{self.store_filepath}' is not a directory")
        # it contains the bot's encryption keys, which only the bot's user may read
        if os.stat(self.store_filepath).st_mode & 0o077:
            os.chmod(self.store_filepath, 0o700)
            logger.info(f"Restricted access to {self.store_filepath} to the bot's user, as it contains its encryption keys")

        # Matrix bot account setup
        self.user_id = self._get_cfg(["matrix", "user_id"], required=True)
        if not re.match("@.*:.*", self.user_id):
            raise ConfigError("matrix.user_id must be in the form @name:domain")

        self.user_password = self._get_cfg(["matrix", "user_password"], required=True)
        self.device_id = self._get_cfg(["matrix", "device_id"], required=True)
        self.device_name = self._get_cfg(["matrix", "device_name"], default="nio-template")
        self.homeserver_url = self._get_cfg(["matrix", "homeserver_url"], required=True)
        self.enable_encryption = self._get_cfg(["matrix", "enable_encryption"], default=False)
        self.replace_cross_signing_keys = self._get_cfg(["matrix", "replace_cross_signing_keys"], default=False, required=False)
        self.botmasters = self._get_cfg(["matrix", "botmasters"], required=False, default=[])

        self.command_prefix = self._get_cfg(["command_prefix"], default="!c ")

        # room upgrades
        self.follow_room_upgrades = self._get_cfg(["room_upgrades", "follow"], default=True, required=False)
        self.leave_upgraded_rooms = self._get_cfg(["room_upgrades", "leave_old_room"], default=True, required=False)

        # plugins
        self.plugins_allowlist = self._get_cfg(["plugins", "allowlist"], required=False, default=[])
        self.plugins_denylist = self._get_cfg(["plugins", "denylist"], required=False, default=[])

    def _get_cfg(
        self,
        path: list[str],
        default: Any | None = None,
        required: bool | None = True,
    ) -> Any:
        """Get a config option from a path and option name, specifying whether it is
        required.
        Raises:
            ConfigError: If required is True and the object is not found (and there is
                no default value provided), a ConfigError will be raised.
        """
        # Sift through the the config until we reach our option
        config = self.config_dict
        for name in path:
            config = config.get(name)

            # If at any point we don't get our expected option...
            if config is None:
                # Raise an error if it was required
                if required and default is None:
                    raise ConfigError(f"Config option {'.'.join(path)} is required")

                # or return the default value
                return default

        # We found the option. Return it.
        return config
