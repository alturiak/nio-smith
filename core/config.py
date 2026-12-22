import logging
import re
import os
import yaml
import sys
from typing import Any
from core import paths, startuplog
from core.errors import ConfigError
from core.scheduler import timezone

logger = logging.getLogger()

# how the bot logs in (matrix.login): with its password, or with OAuth 2.0, by the device authorization grant (MSC4341) or
# the authorization code grant (MSC2964)
LOGIN_METHODS: tuple[str, ...] = ("password", "device_code", "browser")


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

        file_logging_enabled = self._get_cfg(["logging", "file_logging", "enabled"], default=False)
        file_logging_filepath = self._get_cfg(["logging", "file_logging", "filepath"], default="bot.log")
        if file_logging_enabled:
            log_path: str = paths.data_path(file_logging_filepath)
            # what users write to the bot, and errors with details of the system, are only for the bot's user
            os.close(os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
            if os.path.isfile(log_path) and os.stat(log_path).st_mode & 0o077:
                os.chmod(log_path, 0o600)
            handler = logging.FileHandler(log_path)
            handler.setFormatter(formatter)
            logger.addHandler(handler)

        console_logging_enabled = self._get_cfg(["logging", "console_logging", "enabled"], default=True)
        if console_logging_enabled:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(formatter)
            logger.addHandler(handler)
        # it logs the addresses of requests, some with API keys
        logging.getLogger("urllib3").setLevel(max(logging.INFO, logger.level))
        # repeated before the bot logs in, see core/startuplog.py
        startuplog.start()
        if os.stat(filepath).st_mode & 0o007:
            logging.getLogger(__name__).warning(f"{filepath} is accessible for every user of this system, it contains the bot's password: chmod 600 {filepath}")

        # Storage setup
        self.store_filepath = paths.data_path(self._get_cfg(["storage", "store_filepath"], required=True))
        # encrypts matrix-rust-sdk's store
        self.store_passphrase: str | None = self._get_cfg(["storage", "store_passphrase"], default=None, required=False)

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

        # how the bot logs in: with its password, or on homeservers using OAuth 2.0 with a device code (MSC4341) or a browser
        # (MSC2964), where an admin approves the login in a browser
        self.login_method: str = self._get_cfg(["matrix", "login"], default="password", required=False)
        if self.login_method not in LOGIN_METHODS:
            raise ConfigError(f"matrix.login must be one of {', '.join(LOGIN_METHODS)}, not {self.login_method}")
        # with `browser`: the port of 127.0.0.1 the browser is sent to after the approval, any free one if 0
        self.login_port: int = self._get_cfg(["matrix", "login_port"], default=0, required=False)
        if not isinstance(self.login_port, int) or isinstance(self.login_port, bool) or not 0 <= self.login_port <= 65535:
            raise ConfigError(f"matrix.login_port must be a port number, not {self.login_port}")
        self.user_password: str | None = self._get_cfg(["matrix", "user_password"], required=self.login_method == "password")
        self.homeserver_url = self._get_cfg(["matrix", "homeserver_url"], required=True)
        # the Matrix client, which is always the Rust module on matrix-rust-sdk (core/rust_backend.py) since 1.0.0 removed matrix-nio
        self.backend: str = "rust"
        configured_backend: Any = self._get_cfg(["matrix", "backend"], default=None, required=False)
        if configured_backend in ("nio", "rust"):
            # `nio` too: v0.3 ignored it and moved the bot to matrix-rust-sdk. A bot which hasn't moved is stopped by its
            # matrix-nio store instead (core/rust_migration.py, check())
            logging.getLogger(__name__).warning(
                f"matrix.backend: {configured_backend} is ignored, as the bot always runs on matrix-rust-sdk: remove the option from config.yaml"
            )
        elif configured_backend is not None:
            raise ConfigError(f"matrix.backend must be left out, the bot always runs on matrix-rust-sdk since 1.0.0, not {configured_backend}")
        # matrix-nio's device, only read to find its store (core/rust_migration.py). matrix-rust-sdk creates its own device
        self.device_id: str | None = self._get_cfg(["matrix", "device_id"], required=False)
        self.device_name = self._get_cfg(["matrix", "device_name"], default="nio-smith")
        # start on a matrix-nio store the bot hasn't moved from, losing the room keys only in it (core/rust_migration.py)
        self.accept_nio_room_key_loss: bool = self._get_cfg(["matrix", "accept_nio_room_key_loss"], default=False, required=False) is True
        self.enable_encryption = self._get_cfg(["matrix", "enable_encryption"], default=None, required=False)
        if self.enable_encryption is None:
            self.enable_encryption = False
            logging.getLogger(__name__).warning(
                "matrix.enable_encryption isn't set: encryption is off, the bot can't read or post in encrypted rooms. Set it to true or false in config.yaml"
            )
        self.replace_cross_signing_keys = self._get_cfg(["matrix", "replace_cross_signing_keys"], default=False, required=False)
        self.exclude_insecure_devices = self._get_cfg(["matrix", "exclude_insecure_devices"], default=True, required=False)
        # with exclude_insecure_devices: reactions sent unencrypted to encrypted rooms, as some clients do, whose device can't be checked
        self.accept_unencrypted_reactions = self._get_cfg(["matrix", "accept_unencrypted_reactions"], default=True, required=False)
        # backing up the bot's keys on the server, with a recovery key (core/keybackup.py)
        self.key_backup = self._get_cfg(["matrix", "key_backup"], default=True, required=False)
        self.recovery_key: str | None = self._get_cfg(["matrix", "recovery_key"], default=None, required=False)
        self.botmasters = self._get_cfg(["matrix", "botmasters"], required=False, default=[])

        # what a single user can have the bot do (core/limits.py), 0 for no limit
        self.commands_per_minute: int = self.__limit("commands_per_minute", 30)
        self.direct_chats_per_user: int = self.__limit("direct_chats_per_user", 5)
        self.invites_per_hour: int = self.__limit("invites_per_hour", 10)

        self.command_prefix = self._get_cfg(["command_prefix"], default="!")

        # the time zone of timers running at a time of day, the system's if not set
        self.timezone_name: str | None = self._get_cfg(["timezone"], default=None, required=False)
        try:
            self.timezone = timezone(self.timezone_name)
        except ValueError as err:
            raise ConfigError(f"timezone: {err}") from err

        # room upgrades
        self.follow_room_upgrades = self._get_cfg(["room_upgrades", "follow"], default=True, required=False)
        self.leave_upgraded_rooms = self._get_cfg(["room_upgrades", "leave_old_room"], default=True, required=False)

        # plugins
        self.plugins_allowlist = self._get_cfg(["plugins", "allowlist"], required=False, default=[])
        self.plugins_denylist = self._get_cfg(["plugins", "denylist"], required=False, default=[])

    def __limit(self, name: str, default: int) -> int:
        value: Any = self._get_cfg(["limits", name], default=default, required=False)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ConfigError(f"limits.{name} must be a number, 0 for no limit, not {value}")
        return value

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
