"""
What the bot posts while users verify it with emoji, on either backend (core/verification.py on matrix-nio, the Rust
module's verification in core/rust_backend.py).
"""

# sent unencrypted to devices requesting verification which can't read the bot's encrypted answers (MSC4153)
UNREADABLE_NOTICE = (
    "I can't answer your verification request: this session isn't verified with your other sessions, so it can't read my "
    "encrypted messages. Please verify this session first, with another session or your recovery key, then verify me again. "
    "This message isn't encrypted, as your session couldn't read it otherwise."
)
NOT_DIRECT = "I can only be verified in a direct chat with me."
NOT_SET_UP = "I can't be verified yet, my cross-signing keys aren't set up."
# a request in the old room of an upgraded direct chat, which clients may still consider the direct chat
OLD_ROOM_FORBIDDEN = "Your client started the verification in the old room {room_id}, where I'm not allowed to post anymore. It probably still lists that room as our direct chat."
OLD_ROOM = "Your client started the verification in the old room {room_id}.  \n"


def emoji_message(emoji: list[tuple[str, str]]) -> str:
    """The emoji to compare, as (symbol, name)"""
    return "Please compare these emoji with the ones your client shows, and confirm there if they match:  \n" + "  \n".join(
        f"{symbol} {name}" for symbol, name in emoji
    )
