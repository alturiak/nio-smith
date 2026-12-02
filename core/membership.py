"""
Joining and leaving rooms, trying again if the homeserver rate-limits the request.

Synapse limits joins (rc_joins, by default 10 in a row, then one every 10 seconds) and leaves (counted as messages,
rc_message), which a few invites arriving at once are enough to hit. matrix-nio returns such responses as errors instead
of retrying, so an invite would be lost and, worse, a room the bot decided to leave (e.g. after an unauthorised invite)
would silently stay joined.

Requests of the same kind are sent one after another: retrying them all at the same time once the homeserver allows
the next one, only one of them would succeed each time, using up the retries of the others. The retries wait as long as
the homeserver asks, so with several requests queued this may take a while: call these functions from background
tasks, not directly from sync callbacks.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from nio import AsyncClient, ErrorResponse, JoinResponse, JoinError, RoomLeaveResponse, Response

logger = logging.getLogger(__name__)

MAX_RETRIES: int = 5
# used if the homeserver doesn't say how long to wait
DEFAULT_RETRY_SECONDS: float = 5
# upper limit of a single wait, in case the homeserver asks for an unreasonably long one
MAX_RETRY_SECONDS: float = 60

# one queue per kind of request, joins and leaves are limited separately
_queues: dict[str, asyncio.Lock] = {}
# how long a kind of request counts as rate-limited after the homeserver has last refused one. Synapse's limit for messages
# (rc_message, by default 10 in a row, then one every 5 seconds) takes about 50 seconds to recover completely
RATELIMITED_SECONDS: float = 60
# when the homeserver has last rate-limited a request, by its kind (time.monotonic())
_last_limited: dict[str, float] = {}


def is_ratelimited(kind: str) -> bool:
    """
    The homeserver doesn't tell how many requests are left, so this is only known once it has refused one
    :param kind: which queue the requests belong to, see with_retries()
    :return: True if the homeserver has rate-limited such a request within the last RATELIMITED_SECONDS
    """

    return kind in _last_limited and time.monotonic() - _last_limited[kind] < RATELIMITED_SECONDS


async def with_retries(request: Callable[[], Awaitable[Response]], description: str, kind: str, max_retries: int = MAX_RETRIES) -> Response:
    """
    Send a request, repeating it as long as the homeserver rate-limits it, up to max_retries times. Requests of the same
    kind wait for each other.
    :param request: sends the request and returns its response
    :param description: what the request does, for the log
    :param kind: which queue the request belongs to, e.g. "join"
    :param max_retries: how often to try again at most
    :return: the last response
    """

    async with _queues.setdefault(kind, asyncio.Lock()):
        response: Response = await request()
        retries: int = 0
        while isinstance(response, ErrorResponse) and response.status_code == "M_LIMIT_EXCEEDED" and retries < max_retries:
            retries += 1
            _last_limited[kind] = time.monotonic()
            wait: float = min(response.retry_after_ms / 1000 if response.retry_after_ms else DEFAULT_RETRY_SECONDS, MAX_RETRY_SECONDS)
            logger.warning(f"Ratelimit hit trying to {description}, trying again in {wait:.1f}s (Retry: {retries}/{max_retries}).")
            await asyncio.sleep(wait)
            response = await request()
        return response


async def join(client: AsyncClient, room_id: str) -> JoinResponse | JoinError:
    """
    Join a room
    :param client: the bot's client
    :param room_id: the room to join
    :return: the response of the last attempt
    """

    return await with_retries(lambda: client.join(room_id), f"join {room_id}", "join")


async def leave(client: AsyncClient, room_id: str) -> bool:
    """
    Leave a room (or reject an invite to it). A failure is logged as an error, as it means the bot stays in a room it
    should have left.
    :param client: the bot's client
    :param room_id: the room to leave
    :return: True, if the room has been left
    """

    response = await with_retries(lambda: client.room_leave(room_id), f"leave {room_id}", "leave")
    if isinstance(response, RoomLeaveResponse):
        return True
    logger.error(f"Could not leave {room_id}: {response}")
    return False
