"""
Fuzzy string matching for commands and display names, if rapidfuzz is installed. It's optional: without it, commands and
names have to match exactly (names case-insensitively).
"""

import logging

logger = logging.getLogger(__name__)

try:
    from rapidfuzz import fuzz
except ImportError:
    fuzz = None

# whether fuzzy matching is available
AVAILABLE: bool = fuzz is not None


def ratio(first: str, second: str) -> int | None:
    """
    Similarity of two strings
    :param first:
    :param second:
    :return: 0 (nothing in common) to 100 (equal), None if fuzzy matching isn't available
    """

    return round(fuzz.ratio(first, second)) if fuzz else None


def log_availability() -> None:
    """
    Log that fuzzy matching is disabled, if rapidfuzz isn't installed. Call once logging has been configured
    :return:
    """

    if not AVAILABLE:
        logger.info("rapidfuzz is not installed, fuzzy matching of commands and display names is disabled. Install rapidfuzz to enable it.")
