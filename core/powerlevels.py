"""
Workaround for matrix-nio not supporting the power levels of room version 12 yet (present in 0.26.0): the creators of
such a room have an infinite power level (MSC4289), but are not listed in m.room.power_levels, so matrix-nio reports the
default level (usually 0) for them.

Upstream: https://github.com/matrix-nio/matrix-nio/pull/546
matrix-nio's objects are not modified. Rooms of a matrix-nio version containing that change have an attribute `creators`,
in which case matrix-nio's own result is used. Remove this file once such a version is required.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nio import AsyncClient, MatrixRoom

logger = logging.getLogger(__name__)

# the value used by matrix-nio's implementation, higher than any level which can be assigned in a room
CREATOR_POWER_LEVEL: int = 2**53 + 1
REQUEST_TIMEOUT = 30  # seconds

# creators by room_id. They can't change during the lifetime of a room, so they're only requested once
_creators: dict[str, set[str]] = {}


def has_privileged_creators(room_version: str) -> bool:
    """
    :param room_version: version of a room
    :return: True, if the creators of rooms of this version have an infinite power level
    """

    if room_version.isdigit():
        return int(room_version) >= 12
    return room_version == "org.matrix.hydra.11"


async def get_room_creators(client: AsyncClient, room_id: str) -> set[str]:
    """
    Get the privileged creators of a room from its m.room.create event. The complete state has to be requested, as this is
    the only way to get the sender of the event.
    :param client: the bot's client
    :param room_id: id of the room
    :return: user_ids of the creators, empty if the room version doesn't have privileged creators or they couldn't be retrieved
    """

    if room_id in _creators:
        return _creators[room_id]

    try:
        response = await asyncio.wait_for(client.room_get_state(room_id), REQUEST_TIMEOUT)
    except Exception as err:
        logger.warning(f"Could not get the creators of {room_id}: {err!r}")
        return set()

    # imported here, as room upgrades use this module's constants with any backend
    from nio import RoomGetStateResponse

    if not isinstance(response, RoomGetStateResponse):
        logger.warning(f"Could not get the creators of {room_id}: {response}")
        return set()

    for event in response.events:
        if event.get("type") == "m.room.create" and event.get("state_key") == "":
            content: dict = event.get("content", {})
            creators: set[str] = set()
            if has_privileged_creators(str(content.get("room_version", "1"))):
                creators = {event["sender"], *content.get("additional_creators", [])}
            _creators[room_id] = creators
            return creators

    logger.warning(f"Could not get the creators of {room_id}: no m.room.create event found")
    return set()


async def get_user_level(client: AsyncClient, room: MatrixRoom, user_id: str) -> int:
    """
    Get the power level of a user, taking the creators of version 12 rooms into account
    :param client: the bot's client
    :param room: the room
    :param user_id: the user
    :return: the power level of the user in the room
    """

    level: int = room.power_levels.get_user_level(user_id)

    # nothing to do if matrix-nio handles creators itself. Ids of rooms with privileged creators don't contain a domain,
    # so there's no need to request anything for other rooms
    if hasattr(room, "creators") or ":" in room.room_id:
        return level

    if user_id in await get_room_creators(client, room.room_id):
        return CREATOR_POWER_LEVEL
    return level
