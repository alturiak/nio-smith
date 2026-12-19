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

How long to wait is taken from the response's `Retry-After` header (MSC4041), which matrix-nio doesn't read, otherwise
from `retry_after_ms` in its body, which MSC4041 deprecates.
"""

import asyncio
import datetime
import email.utils
import logging
from collections.abc import Awaitable, Callable

from core import ratelimit
from nio import AsyncClient, ErrorResponse, JoinResponse, JoinError, RoomLeaveResponse, Response

logger = logging.getLogger(__name__)

MAX_RETRIES: int = ratelimit.MAX_RETRIES


def retry_after(response: ErrorResponse) -> tuple[float, str]:
    """
    How long the homeserver asks to wait before trying a rate-limited request again
    :param response: the rate-limited response
    :return: the seconds to wait, at most MAX_RETRY_SECONDS, and where they come from: "Retry-After", "retry_after_ms" or
             "default"
    """

    seconds: float | None = None
    source: str = "default"
    header: str | None = response.transport_response.headers.get("Retry-After") if response.transport_response is not None else None
    if header:
        # seconds, or an HTTP date (RFC 9110)
        try:
            seconds = float(header)
        except ValueError:
            try:
                seconds = (email.utils.parsedate_to_datetime(header) - datetime.datetime.now(datetime.timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                seconds = None
        if seconds is not None:
            source = "Retry-After"
    if seconds is None and response.retry_after_ms:
        seconds = response.retry_after_ms / 1000
        source = "retry_after_ms"
    return ratelimit.wait_seconds(seconds), source


is_ratelimited = ratelimit.is_ratelimited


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

    async with ratelimit.queue(kind):
        response: Response = await request()
        retries: int = 0
        while isinstance(response, ErrorResponse) and response.status_code == "M_LIMIT_EXCEEDED" and retries < max_retries:
            retries += 1
            ratelimit.limited(kind)
            wait, source = retry_after(response)
            logger.warning(f"Ratelimit hit trying to {description}, trying again in {wait:.1f}s ({source}, retry: {retries}/{max_retries}).")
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
