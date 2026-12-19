import logging
import re
import subprocess
import tomllib
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT: Path = Path(__file__).resolve().parent.parent
PYPROJECT: Path = ROOT / "pyproject.toml"
BUILD_FILE: Path = ROOT / "BUILD"
"""git describe of the code, for bots deployed without their git repository, see describe()"""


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


def git(*args: str) -> str:
    """:return: the output of a git command in the bot's repository, "" if it fails"""

    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def describe(version: str) -> str:
    """
    Describe the code relative to the release of its version, as `git describe --tags --long --dirty --match v<version>
    --abbrev=7` does, e.g. `v0.1.0-5-gcf8b1f2`, or only the commit (`cf8b1f2`) if there's no tag for the version yet: read
    from git if the bot runs from its repository, otherwise from the file BUILD, which a deployment may write with the
    same command
    :return: the description, "" if it's unknown
    """

    if (ROOT / ".git").exists():
        return git("describe", "--tags", "--long", "--dirty", "--match", f"v{version}", "--abbrev=7") or git(
            "describe", "--always", "--dirty", "--exclude=*", "--abbrev=7"
        )
    try:
        return BUILD_FILE.read_text().strip()
    except OSError:
        return ""


def build_text(described: str) -> str:
    """
    :param described: see describe()
    :return: the commits since the version's release and the latest one, e.g. `+5 (cf8b1f2)`, `(cf8b1f2, modified)` with
             uncommitted changes, "" for the release itself or if it's unknown
    """

    match = re.fullmatch(r"(?:v.+-(\d+)-g)?([0-9a-f]{7,40})(-dirty)?", described)
    if not match:
        if described:
            logger.warning(f"Could not read the bot's commit from {described!r}")
        return ""
    ahead: int = int(match[1] or 0)
    if match[1] is not None and not ahead and not match[3]:
        return ""
    return (f"+{ahead} " if ahead else "") + f"({match[2]}{', modified' if match[3] else ''})"


# the bot's version
VERSION: str = read_version()
# the commits since the version's release, e.g. "+5 (cf8b1f2)", "" for a release
BUILD: str = build_text(describe(VERSION))
