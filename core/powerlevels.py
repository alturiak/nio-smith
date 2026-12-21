"""
The power levels of room version 12 (MSC4289): the creators of such a room have an infinite power level, but aren't
listed in m.room.power_levels.
"""

# higher than any level which can be assigned in a room, the value matrix-nio used for the creators' infinite level
CREATOR_POWER_LEVEL: int = 2**53 + 1


def has_privileged_creators(room_version: str) -> bool:
    """
    :param room_version: version of a room
    :return: True, if the creators of rooms of this version have an infinite power level
    """

    if room_version.isdigit():
        return int(room_version) >= 12
    return room_version == "org.matrix.hydra.11"
