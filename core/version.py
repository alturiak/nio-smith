import logging
import tomllib
from pathlib import Path

logger = logging.getLogger(__name__)

PYPROJECT: Path = Path(__file__).resolve().parent.parent / "pyproject.toml"


def read_version() -> str:
    """
    Read the bot's version from pyproject.toml, which the release commits set
    :return: the version, e.g. "0.0.12", or "unknown" if it can't be read
    """

    try:
        with open(PYPROJECT, "rb") as f:
            return str(tomllib.load(f)["tool"]["poetry"]["version"])
    except (OSError, tomllib.TOMLDecodeError, KeyError) as err:
        logger.warning(f"Could not read the bot's version from {PYPROJECT}: {err!r}")
        return "unknown"


# the bot's version
VERSION: str = read_version()
