"""Writing files safely"""

import datetime
import locale
import logging
import os
import shutil

logger = logging.getLogger(__name__)


def read_text(filename: str) -> str:
    """
    Read a file written by the bot: UTF-8, or the locale's encoding, which versions up to 1.0.0 have used
    :raises UnicodeDecodeError: if it's neither
    """

    with open(filename, "rb") as file:
        content: bytes = file.read()
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        encoding: str = locale.getencoding()
        if encoding.lower().replace("-", "") in ("utf8", "ansi_x3.41968", "ascii"):
            raise
        return content.decode(encoding)


def write_file_atomically(filename: str, content: str):
    """
    Replace the content of a file in one step, so that an interrupted write can't leave a partial file behind
    :param filename: the file to write
    :param content: the new content of the file
    :return:
    """

    # before touching any file: raises a UnicodeEncodeError for text that can't be written
    data: bytes = content.encode("utf-8")
    target: str = os.path.realpath(filename)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temp_filename: str = f"{target}.tmp"
    with open(os.open(temp_filename, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    if os.path.isfile(target):
        # never for other users, also if an earlier version created the file readable for them
        os.chmod(temp_filename, os.stat(target).st_mode & 0o700)
    os.replace(temp_filename, target)


def preserve_damaged_file(filename: str):
    """
    Keep a copy of a file that could not be read, as it will be overwritten by the next write
    :param filename: the unreadable file
    :return:
    """

    copy_filename: str = f"{filename}.damaged.{datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
    try:
        shutil.copy2(filename, copy_filename)
        os.chmod(copy_filename, 0o600)
        logger.critical(f"A copy of the unreadable file {filename} has been saved as {copy_filename}")
    except OSError as err:
        logger.critical(f"Could not save a copy of the unreadable file {filename}: {err}")
