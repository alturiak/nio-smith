"""
Checks the format of the events the bot sends: clients and homeservers don't complain about fields of the wrong type,
but some clients can't show the message then.
"""

from typing import Any

HTML_FORMAT = "org.matrix.custom.html"


def problems(event_type: str, content: Any) -> list[str]:
    """
    :param event_type: the type of an event, those not checked as a whole only for their relations and mentions
    :param content: its content, decrypted
    :return: what isn't as specified, nothing if it's fine
    """

    if not isinstance(content, dict):
        return [f"content is {content!r}"]
    found: list[str] = _relation_problems(content.get("m.relates_to")) + _mention_problems(content.get("m.mentions"))
    if event_type == "m.reaction":
        relation: Any = content.get("m.relates_to")
        if not isinstance(relation, dict) or relation.get("rel_type") != "m.annotation" or not isinstance(relation.get("key"), str):
            found.append(f"m.relates_to of a reaction is {relation!r}")
    elif event_type == "m.room.message":
        found += _message_problems(content)
    return found


def _wrong(content: dict, key: str, expected: type, required: bool = False) -> list[str]:
    """:return: a problem if the value isn't of the type, or missing though it's required"""
    if key not in content:
        return [f"{key} is missing"] if required else []
    value: Any = content[key]
    # a bool is an int in Python, but not in JSON
    return [] if isinstance(value, expected) and not (expected is int and isinstance(value, bool)) else [f"{key} is {value!r}"]


def _mention_problems(mentions: Any) -> list[str]:
    if mentions is None:
        return []
    if not isinstance(mentions, dict):
        return [f"m.mentions is {mentions!r}"]
    found: list[str] = _wrong(mentions, "room", bool) + _wrong(mentions, "user_ids", list)
    if not found and not all(isinstance(user_id, str) and user_id.startswith("@") for user_id in mentions.get("user_ids", [])):
        found.append(f"user_ids are {mentions['user_ids']!r}")
    return [f"m.mentions: {problem}" for problem in found]


def _relation_problems(relation: Any) -> list[str]:
    if relation is None:
        return []
    if not isinstance(relation, dict):
        return [f"m.relates_to is {relation!r}"]
    found: list[str] = []
    if "m.in_reply_to" in relation:
        reply: Any = relation["m.in_reply_to"]
        found += _wrong(reply, "event_id", str, required=True) if isinstance(reply, dict) else [f"m.in_reply_to is {reply!r}"]
    if "rel_type" in relation or "m.in_reply_to" not in relation:
        found += _wrong(relation, "rel_type", str, required=True) + _wrong(relation, "event_id", str, required=True)
    return [f"m.relates_to: {problem}" for problem in found]


def _message_problems(content: dict) -> list[str]:
    found: list[str] = _wrong(content, "msgtype", str, required=True) + _wrong(content, "body", str, required=True)
    found += _wrong(content, "formatted_body", str) + _wrong(content, "filename", str)
    if ("formatted_body" in content) != ("format" in content) or content.get("format", HTML_FORMAT) != HTML_FORMAT:
        found.append(f"format is {content.get('format')!r}, with formatted_body: {'formatted_body' in content}")
    for key in ("m.url_previews", "com.beeper.linkpreviews"):
        found += _wrong(content, key, list)

    if content.get("msgtype") == "m.image":
        file: Any = content.get("file", {"url": content.get("url")})
        uri: Any = file.get("url") if isinstance(file, dict) else None
        if not isinstance(uri, str) or not uri.startswith("mxc://"):
            found.append(f"no address of the image: {file!r}")
        if "file" in content and isinstance(file, dict):
            found += _wrong(file, "key", dict, True) + _wrong(file, "iv", str, True) + _wrong(file, "hashes", dict, True) + _wrong(file, "v", str, True)
        found += _wrong(content, "info", dict)
        if isinstance(info := content.get("info"), dict):
            for key in ("size", "w", "h"):
                found += _wrong(info, key, int)
            found += _wrong(info, "mimetype", str) + _wrong(info, "xyz.amorgan.blurhash", str)

    relation: Any = content.get("m.relates_to")
    edit: bool = isinstance(relation, dict) and relation.get("rel_type") == "m.replace"
    if edit != ("m.new_content" in content):
        found.append("an edit without m.new_content, or the other way round")
    elif edit:
        found += [f"m.new_content: {problem}" for problem in problems("m.room.message", content["m.new_content"])]
    return found
