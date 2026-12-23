"""
The errors and warnings the tests expect in the log, as they provoke them: everything else fails them. Used by
release_tests.py for the output of its bots, by unit_tests.py and the plugins' tests for their own process.
"""

import logging
import re
import warnings
from collections.abc import Iterable
from typing import NamedTuple

# a line as the bot logs it (logging.Formatter in core/config.py), other lines belong to the one before
ENTRY: re.Pattern = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3} \| (?=\S+ \[[A-Z]+\] )", re.M)
LEVEL: re.Pattern = re.compile(r"\S+ \[([A-Z]+)\] ")
# levels which aren't a problem, as long as the entry is a single line: output that isn't logged follows it
HARMLESS: frozenset[str] = frozenset({"DEBUG", "INFO"})
# the bot repeats what was logged during its start (core/startuplog.py)
REPEATED: re.Pattern = re.compile(r"core\.startuplog \[[A-Z]+\]   (.*?)(?: \(\d+x\))?", re.S)
REPEATED_HEADLINE: re.Pattern = re.compile(r"core\.startuplog \[[A-Z]+\] Started with .*, repeated here in case they've scrolled by:")
# uvloop calls a function deprecated in Python 3.14, which reports the bot's line calling uvloop
UVLOOP_WARNING: re.Pattern = re.compile(r"^\S*main\.py:\d+: DeprecationWarning: 'asyncio\.iscoroutinefunction' is deprecated .*\n  loop\.add_signal_handler\(.*\n?", re.M)


class Expected(NamedTuple):
    """An expected entry of the log"""

    # matches the whole entry without its time, i.e. "<logger> [<LEVEL>] <message>", including a traceback
    pattern: str
    # how often it may be logged, None: any number of times
    most: int | None = 1


def entries(output: str) -> list[str]:
    """:return: the entries of a bot's output without their times. The first one is what's printed before the first entry"""
    return [entry.rstrip("\n") for entry in ENTRY.split(UVLOOP_WARNING.sub("", output))]


def unexpected(logged: Iterable[str], expected: Iterable[Expected]) -> list[str]:
    """
    :param logged: entries, see entries()
    :return: those which are errors or warnings, or aren't from the logger, and aren't expected or logged more often
    """

    left: list[list] = [[re.compile(pattern, re.S), most] for pattern, most in expected]
    first_lines: set[str] = set()
    result: list[str] = []
    for entry in logged:
        level = LEVEL.match(entry)
        first_lines.add(entry.split("\n", 1)[0])
        if not entry or level and level.group(1) in HARMLESS and "\n" not in entry or REPEATED_HEADLINE.fullmatch(entry):
            continue
        if (repeated := REPEATED.fullmatch(entry)) and repeated.group(1) in first_lines:
            continue
        for candidate in left:
            if candidate[1] != 0 and candidate[0].fullmatch(entry):
                if candidate[1] is not None:
                    candidate[1] -= 1
                break
        else:
            result.append(entry)
    return result


class LogWatch(logging.Handler):
    """Collects the errors and warnings of this process, also those of Python itself, from its creation on"""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.logged: list[str] = []
        logging.getLogger().addHandler(self)
        logging.captureWarnings(True)
        warnings.simplefilter("default")

    def emit(self, record: logging.LogRecord) -> None:
        self.logged.append(f"{record.name} [{record.levelname}] {self.format(record)}".rstrip("\n"))

    def unexpected(self, expected: Iterable[Expected] = ()) -> list[str]:
        """See unexpected()"""
        return unexpected(self.logged, expected)
