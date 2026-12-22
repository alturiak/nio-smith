"""
Verifies the bot from a test user's client as Element does, by comparing emoji in a direct chat
(https://spec.matrix.org/latest/client-server-api/#short-authentication-string-sas-verification). matrix-nio only verifies
devices with to-device messages, which the bot refuses. Used by release_tests.py.
"""

import asyncio
import time
from collections.abc import Callable

from nio import RoomMessageUnknown, UnknownEvent
from nio.crypto.sas import Sas as NioSas
from vodozemac import Curve25519PublicKey, Sas

PREFIX: str = "m.key.verification."


async def verify_bot(user, room_id: str, wait: float = 30) -> tuple[bool, list[str], str]:
    """
    Verify the bot in a direct chat, confirming the emoji without comparing them
    :param user: the User of release_tests.py, with cross-signing set up
    :return: whether both sides are done and the bot's keys were confirmed, the emoji, and what went wrong
    """

    client, bot = user.client, user.bot
    events: list[tuple[str, dict]] = []

    def on_event(room, event) -> None:
        if room.room_id == room_id and event.sender == bot:
            events.append((event.source.get("type", ""), event.source.get("content", {})))

    client.add_event_callback(on_event, (UnknownEvent, RoomMessageUnknown))

    async def received(step: str) -> dict:
        def find() -> dict | None:
            for event_type, content in events:
                if content.get("m.relates_to", {}).get("event_id") == flow and event_type in (PREFIX + step, PREFIX + "cancel"):
                    if event_type.endswith("cancel"):
                        raise RuntimeError(f"cancelled instead of {step}: {content.get('reason')}")
                    return content
            return None

        return await until(find, step)

    async def until(find: Callable, step: str) -> dict:
        deadline: float = time.monotonic() + wait
        while time.monotonic() < deadline:
            if found := find():
                return found
            await asyncio.sleep(0.1)
        raise RuntimeError(f"no {step} from the bot, only {[event_type for event_type, _ in events]}")

    async def send(step: str, content: dict) -> None:
        content = {**content, "m.relates_to": {"rel_type": "m.reference", "event_id": flow}}
        await client.room_send(room_id, PREFIX + step, content, ignore_unverified_devices=True)

    request: dict = {
        "msgtype": PREFIX + "request",
        "body": f"{user.name} is requesting to verify your key, but your client does not support in-chat key verification.",
        "to": bot,
        "from_device": client.device_id,
        "methods": ["m.sas.v1"],
    }
    names: list[str] = []
    try:
        flow: str = await user.send(room_id, "", content=request)
        ready: dict = await received("ready")
        bot_device: str = ready["from_device"]
        await send(
            "start",
            {
                "from_device": client.device_id,
                "method": "m.sas.v1",
                "key_agreement_protocols": ["curve25519-hkdf-sha256"],
                "hashes": ["sha256"],
                "message_authentication_codes": ["hkdf-hmac-sha256.v2"],
                "short_authentication_string": ["emoji", "decimal"],
            },
        )
        await received("accept")
        sas = Sas()
        own_key: str = sas.public_key.to_base64()
        await send("key", {"key": own_key})
        bot_key: str = (await received("key"))["key"]
        shared = sas.diffie_hellman(Curve25519PublicKey.from_base64(bot_key))
        info: str = f"MATRIX_KEY_VERIFICATION_SAS|{client.user_id}|{client.device_id}|{own_key}|{bot}|{bot_device}|{bot_key}|{flow}"
        names = [NioSas.emoji[index][0].rstrip("\ufe0f") for index in shared.bytes(info).emoji_indices]

        base: str = f"MATRIX_KEY_VERIFICATION_MAC{client.user_id}{client.device_id}{bot}{bot_device}{flow}"
        master: str = user.cross_signing.master_key
        keys: dict[str, str] = {f"ed25519:{client.device_id}": client.olm.account.identity_keys["ed25519"], f"ed25519:{master}": master}
        macs: dict[str, str] = {key_id: shared.calculate_mac(key, base + key_id) for key_id, key in keys.items()}
        await send("mac", {"mac": macs, "keys": shared.calculate_mac(",".join(sorted(keys)), base + "KEY_IDS")})

        confirmed: dict[str, str] = (await received("mac"))["mac"]
        base = f"MATRIX_KEY_VERIFICATION_MAC{bot}{bot_device}{client.user_id}{client.device_id}{flow}"
        bot_master: str = await user.master_key(bot)
        # raises an exception if it isn't the code of the bot's master key
        shared.verify_mac(bot_master, base + f"ed25519:{bot_master}", confirmed[f"ed25519:{bot_master}"])
        await send("done", {})
        await received("done")
    except Exception as err:
        return False, names, f"{type(err).__name__}: {err}"
    finally:
        client.event_callbacks = [callback for callback in client.event_callbacks if callback.func is not on_event]
    return True, names, ""
