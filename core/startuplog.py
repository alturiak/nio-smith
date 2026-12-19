"""
Collects the warnings and errors the bot logs while it starts, e.g. while loading the plugins, and repeats them before it
logs in, so that they aren't missed when they've scrolled by
"""

import logging

logger = logging.getLogger(__name__)

# the bot's own loggers: lines of matrix-nio and other libraries aren't repeated
OWN_LOGGERS: tuple[str, ...] = ("core", "plugins", "smith_api", "__main__")
# the most lines repeated, the rest is counted
MAX_LINES: int = 20


class StartupLog(logging.Handler):
    """Collects warnings and errors of the bot's own loggers, by logger, level and first line of the message"""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: dict[tuple[str, int, str], int] = {}

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.split(".", 1)[0] not in OWN_LOGGERS or record.name == __name__:
            return
        try:
            message: str = record.getMessage()
        except Exception:
            message = str(record.msg)
        line: str = (message.splitlines() or [""])[0]
        key: tuple[str, int, str] = (record.name, record.levelno, line)
        self.lines[key] = self.lines.get(key, 0) + 1


handler: StartupLog | None = None


def start() -> None:
    """Start collecting, once the logging is set up"""

    global handler
    if handler is None:
        handler = StartupLog()
        logging.getLogger().addHandler(handler)


def summarize() -> None:
    """Stop collecting and repeat what was collected, nothing if there's nothing or it has been done before"""

    global handler
    if handler is None:
        return
    logging.getLogger().removeHandler(handler)
    lines: dict[tuple[str, int, str], int] = handler.lines
    # stays not None, so that later logins don't start collecting again
    handler.lines = {}
    if not lines:
        return
    errors: int = sum(count for (_, level, _), count in lines.items() if level >= logging.ERROR)
    warnings: int = sum(lines.values()) - errors
    level: int = logging.ERROR if errors else logging.WARNING
    counts: list[str] = [f"{n} {name}{'s' if n != 1 else ''}" for n, name in ((errors, "error"), (warnings, "warning")) if n]
    logger.log(level, f"Started with {' and '.join(counts)}, repeated here in case they've scrolled by:")
    for (name, line_level, line), count in list(lines.items())[:MAX_LINES]:
        logger.log(line_level, f"  {name} [{logging.getLevelName(line_level)}] {line}" + (f" ({count}x)" if count > 1 else ""))
    if len(lines) > MAX_LINES:
        logger.log(level, f"  ... and {len(lines) - MAX_LINES} more, see above")
