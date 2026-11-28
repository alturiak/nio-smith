"""
Mapping of upgraded rooms to their replacements. Configuration files keep referring to the old room ids, so they're
translated when they're read. The mapping is maintained by core/roomupgrade.py.
"""

from typing import Any, Dict, Set

_replacements: Dict[str, str] = {}


def clear():
    _replacements.clear()


def add(old_room_id: str, new_room_id: str):
    """
    :param old_room_id: a room which has been replaced
    :param new_room_id: its replacement
    :return:
    """

    # the replacement is in use again, if it has been replaced before
    _replacements.pop(new_room_id, None)
    _replacements[old_room_id] = new_room_id


def resolve(room_id: str) -> str:
    """
    :param room_id: any room id
    :return: the id of the room which currently replaces the given one, the given id if it hasn't been replaced
    """

    seen: Set[str] = set()
    while room_id in _replacements and room_id not in seen:
        seen.add(room_id)
        room_id = _replacements[room_id]
    return room_id


def translate(value: Any) -> Any:
    """
    Replace all ids of upgraded rooms in a configuration value
    :param value: a string, or a list or dict containing strings
    :return: the value with all upgraded room ids replaced
    """

    if not _replacements:
        return value
    if isinstance(value, str):
        return resolve(value)
    if isinstance(value, list):
        translated: list = [translate(item) for item in value]
        if translated != value:
            # don't list a room twice, if both the old and the new id have been configured
            translated = [item for index, item in enumerate(translated) if item not in translated[:index]]
        return translated
    if isinstance(value, dict):
        return {translate(key): translate(item) for key, item in value.items()}
    return value
