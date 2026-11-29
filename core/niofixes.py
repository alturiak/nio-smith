"""
Workarounds for bugs in matrix-nio, applied once at startup before the first sync
"""

from nio.schemas import Schemas


def apply() -> None:
    """
    Apply all workarounds
    :return:
    """

    allow_predecessor_without_event_id()


def allow_predecessor_without_event_id() -> None:
    """
    Since room version 12, the predecessor in a room's m.room.create event has no event_id anymore, but nio requires
    one. It rejects such create events as invalid, which leaves the room's version at its default of "1" and its type and
    federation setting unset. nio validates events against its schema dicts at runtime, so changing the dict in place
    takes effect for all events parsed afterwards.
    :return:
    """

    predecessor: dict = Schemas.room_create["properties"]["content"]["properties"]["predecessor"]
    predecessor["required"] = [item for item in predecessor["required"] if item != "event_id"]
