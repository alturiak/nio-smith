"""Small JSON values the bot keeps next to its store, e.g. which direct chats it has joined without a botmaster"""

import json
import logging
import os
from typing import Any

from core.files import preserve_damaged_file, write_file_atomically

logger = logging.getLogger(__name__)


def read(path: str, default: Any) -> Any:
    """:return: the value, the default if there's none, it can't be read or it's of another type"""

    try:
        with open(path) as file:
            value: Any = json.load(file)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as err:
        logger.error(f"Could not read {path}: {err}")
        if os.path.isfile(path):
            preserve_damaged_file(path)
        return default
    return value if isinstance(value, type(default)) else default


def write(path: str, value: Any) -> None:
    try:
        write_file_atomically(path, json.dumps(value))
    except OSError as err:
        logger.error(f"Could not write {path}: {err}")
