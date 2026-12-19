"""
What both backends share about the homeserver's rate limits: requests of the same kind (e.g. "send", "join") are sent
one after another, and whether a kind has been rate-limited recently.

Retrying several requests at the same time once the homeserver allows the next one, only one of them would succeed each
time, using up the retries of the others: so each kind has a queue (queue()). The homeserver doesn't tell how many
requests are left, so that's only known once it has refused one (limited(), is_ratelimited()).
"""

import asyncio
import time

MAX_RETRIES: int = 5
# used if the homeserver doesn't say how long to wait
DEFAULT_RETRY_SECONDS: float = 5
# upper limit of a single wait, in case the homeserver asks for an unreasonably long one
MAX_RETRY_SECONDS: float = 60
# how long a kind of request counts as rate-limited after the homeserver has last refused one. Synapse's limit for messages
# (rc_message, by default 10 in a row, then one every 5 seconds) takes about 50 seconds to recover completely
RATELIMITED_SECONDS: float = 60

# one queue per kind of request, joins and leaves are limited separately
_queues: dict[str, asyncio.Lock] = {}
# when the homeserver has last rate-limited a request, by its kind (time.monotonic())
_last_limited: dict[str, float] = {}


def queue(kind: str) -> asyncio.Lock:
    """The lock requests of a kind hold while they're sent and retried"""
    return _queues.setdefault(kind, asyncio.Lock())


def limited(kind: str) -> None:
    """Note that the homeserver has rate-limited a request of a kind just now"""
    _last_limited[kind] = time.monotonic()


def is_ratelimited(kind: str) -> bool:
    """
    :param kind: which queue the requests belong to, e.g. "send"
    :return: True if the homeserver has rate-limited such a request within the last RATELIMITED_SECONDS
    """

    return kind in _last_limited and time.monotonic() - _last_limited[kind] < RATELIMITED_SECONDS


def wait_seconds(seconds: float | None) -> float:
    """How long to wait before trying again, given what the homeserver asked for (None if nothing)"""
    return min(max(DEFAULT_RETRY_SECONDS if seconds is None else seconds, 0), MAX_RETRY_SECONDS)
