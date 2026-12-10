"""
Spike of the Rust rewrite (docs/RUST_REWRITE.md, phase 1): checks the go/no-go items against a test environment set up
by tests/testenv.py, with the bot running on matrix-nio when the script starts:

    .venv/bin/python tests/testenv.py --dir ~/nio-smith-spike --hs1-client-port 8181 --hs1-federation-port 8581 \
        --hs2-client-port 8182 --hs2-federation-port 8582 setup
    .venv/bin/python tests/testenv.py --dir ~/nio-smith-spike start
    .venv/bin/maturin develop -m rust/Cargo.toml
    .venv/bin/python rust/spike.py --env ~/nio-smith-spike

The script stops the bot (matrix-nio) halfway and moves it to the Rust client: afterwards, the environment's bot has a
new device and the old one can't be used anymore. To run it again, keep a copy of the environment from before the first
run (with the environment stopped) and restore it before each run.
"""

import argparse
import asyncio
import json
import logging
import os
import shutil
import signal
import time
from typing import Awaitable, Callable

import uvloop
import yaml
from nio import AsyncClient, AsyncClientConfig, InviteMemberEvent, JoinResponse, MegolmEvent, RoomMessageText

import smith_matrix

logging.basicConfig(level=logging.WARNING, format="%(asctime)s | %(name)s [%(levelname)s] %(message)s")
logger = logging.getLogger("spike")

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, details: str = "") -> bool:
    results.append((name, ok, details))
    print(f"{'PASS' if ok else 'FAIL'} {name}{f': {details}' if details else ''}", flush=True)
    return ok


async def wait_for(predicate: Callable[[], bool | Awaitable[bool]], timeout: float = 30) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if asyncio.iscoroutine(value):
            value = await value
        if value:
            return True
        await asyncio.sleep(0.5)
    return False


class RustUser:
    """A Rust client collecting what its sync and verification responder report"""

    def __init__(self, client):
        self.client = client
        self.events: list[tuple[str, str, dict]] = []
        self.task: asyncio.Task | None = None

    @classmethod
    async def login(cls, homeserver: str, user_id: str, password: str, store: str, name: str, **kwargs) -> "RustUser":
        for attempt in range(10):
            try:
                return cls(await smith_matrix.Client.login(homeserver, user_id, password, store, name, **kwargs))
            except RuntimeError as e:
                if "M_LIMIT_EXCEEDED" not in str(e) and "429" not in str(e) and "Too Many Requests" not in str(e):
                    raise
                logger.warning(f"login of {user_id} rate-limited, trying again in 10 s")
                await asyncio.sleep(10)
        raise RuntimeError(f"login of {user_id} rate-limited")

    def start(self, auto_join: bool = False):
        self.client.start_sync()
        self.task = asyncio.create_task(self.__collect(auto_join))

    async def __collect(self, auto_join: bool):
        while True:
            kind, room_id, data = await self.client.next_event()
            self.events.append((kind, room_id, json.loads(data)))
            if kind == "invite" and auto_join:
                try:
                    own_id = self.client.user_id
                    inviter = next(
                        (e["sender"] for e in json.loads(data) if e.get("type") == "m.room.member" and e.get("state_key") == own_id),
                        None,
                    )
                    if inviter:
                        await self.client.query_keys(inviter)
                    await self.client.join(room_id)
                except RuntimeError as e:
                    logger.warning(f"could not join {room_id}: {e}")

    def timeline(self, room_id: str) -> list[dict]:
        return [event for kind, room, event in self.events if kind == "timeline" and room == room_id]

    def verification(self) -> list[tuple[str, dict]]:
        return [(room, event) for kind, room, event in self.events if kind == "verification"]

    async def info(self, room_id: str) -> dict:
        try:
            return json.loads(await self.client.room_info(room_id))
        except RuntimeError:
            return {}

    async def membership(self, room_id: str, user_id: str) -> str | None:
        return (await self.info(room_id)).get("members", {}).get(user_id, {}).get("membership")


async def run(env: str) -> None:
    with open(os.path.join(env, "testenv.json")) as f:
        settings = json.load(f)
    hs1 = f"http://localhost:{settings['hs1_client_port']}"
    hs2 = f"http://localhost:{settings['hs2_client_port']}"
    name1 = f"localhost:{settings['hs1_federation_port']}"
    name2 = f"localhost:{settings['hs2_federation_port']}"
    bot, alice, bob, carol = f"@bot:{name1}", f"@alice:{name1}", f"@bob:{name2}", f"@carol:{name1}"
    with open(os.path.join(env, "config.yaml")) as f:
        config = yaml.safe_load(f)
    nio_store = os.path.join(env, config["storage"]["store_filepath"])
    nio_device = config["matrix"]["device_id"]
    spike = os.path.join(env, "spike")
    shutil.rmtree(spike, ignore_errors=True)
    os.makedirs(spike)

    check("running on uvloop, as the bot does", isinstance(asyncio.get_running_loop(), uvloop.Loop), type(asyncio.get_running_loop()).__name__)

    # --- while the bot runs on matrix-nio
    a = await RustUser.login(hs1, alice, "alice", os.path.join(spike, "alice"), "alice (spike)")
    check("rust client: password login", bool(a.client.device_id), a.client.device_id)
    await a.client.bootstrap_cross_signing()
    a.start()

    # bob on matrix-nio, without cross-signing: the bot excludes his device
    b = AsyncClient(hs2, bob, store_path=os.path.join(spike, "bob"), config=AsyncClientConfig(encryption_enabled=True))
    os.makedirs(os.path.join(spike, "bob"))
    await b.login("bob", device_name="bob (spike, not cross-signed)")
    bob_received: list[tuple[str, object]] = []

    async def bob_invite(room, event):
        if isinstance(event, InviteMemberEvent) and event.state_key == bob and event.membership == "invite":
            await b.join(room.room_id)

    async def bob_message(room, event):
        bob_received.append((room.room_id, event))

    b.add_event_callback(bob_invite, InviteMemberEvent)
    b.add_event_callback(bob_message, (RoomMessageText, MegolmEvent))
    bob_task = asyncio.create_task(b.sync_forever(timeout=10000))

    zion = await a.client.create_room("Zion", [bot, bob])
    joined = await wait_for(lambda: a.membership(zion, bot), 30)
    joined = joined and await wait_for(lambda: _eq(a.membership(zion, bot), "join"), 30)
    check("setup: the bot (matrix-nio) joins an encrypted room", joined, zion)
    await wait_for(lambda: _eq(a.membership(zion, bob), "join"), 30)

    old_message = await a.client.send_raw(zion, "m.room.message", json.dumps({"msgtype": "m.text", "body": "!echo Where we're going, we don't need roads."}))
    answered = await wait_for(lambda: any(e.get("sender") == bot and e.get("type") == "m.room.message" for e in a.timeline(zion)), 30)
    check("setup: the bot (matrix-nio) answers an encrypted command", answered)

    try:
        emoji = await asyncio.wait_for(a.client.verify_user(bot), 60)
        check("rust client verifies the bot on matrix-nio (in-room emoji verification)", len(emoji) == 7, ", ".join(emoji))
    except (RuntimeError, asyncio.TimeoutError) as e:
        check("rust client verifies the bot on matrix-nio (in-room emoji verification)", False, repr(e))
    await wait_for(lambda: _verified(a, bot), 20)
    alice_trusts_before = json.loads(await a.client.identity_info(bot))
    check("setup: alice trusts the bot's identity", bool(alice_trusts_before and alice_trusts_before["verified"]), json.dumps(alice_trusts_before))

    # --- stop the bot and export its keys
    with open(os.path.join(env, "bot.pid")) as f:
        pid = int(f.read())
    os.kill(pid, signal.SIGTERM)
    await wait_for(lambda: not _alive(pid), 30)
    os.remove(os.path.join(env, "bot.pid"))

    export = os.path.join(spike, "room_keys.txt")
    exporter = AsyncClient(hs1, bot, device_id=nio_device, store_path=nio_store, config=AsyncClientConfig(encryption_enabled=True))
    try:
        exporter.restore_login(bot, nio_device, "unused")
        await exporter.export_keys(export, "spike")
        check("matrix-nio exports the room keys of its store", os.path.getsize(export) > 0, f"{os.path.getsize(export)} bytes")
    except Exception as e:
        check("matrix-nio exports the room keys of its store", False, repr(e))
    finally:
        await exporter.close()

    # --- the bot on the Rust client, as a new device
    # decrypting everything: imported keys come from an "insecure source", which the SDK's strict trust requirement
    # refuses. The bot decides by the sender's verification state instead.
    r = await RustUser.login(hs1, bot, "bot", os.path.join(spike, "bot"), "nio-smith (spike)", decrypt_untrusted=True)
    with open(os.path.join(nio_store, "cross_signing.json")) as f:
        keys = json.load(f)
    try:
        await r.client.import_cross_signing(keys["master"], keys["self_signing"], keys["user_signing"])
        status = json.loads(await r.client.crypto_status())
        check("import of the bot's cross-signing private keys", status["master"] and status["self_signing"] and status["user_signing"], json.dumps(status))
    except RuntimeError as e:
        check("import of the bot's cross-signing private keys", False, repr(e))
    try:
        imported, total = await r.client.import_room_keys(export, "spike")
        check("import of the room keys exported by matrix-nio", imported > 0 and imported == total, f"{imported} of {total}")
    except RuntimeError as e:
        check("import of the room keys exported by matrix-nio", False, repr(e))
    await r.client.sync_once()
    try:
        event = json.loads(await r.client.get_event(zion, old_message))
        body = event.get("content", {}).get("body")
        check(
            "decrypting a message received by matrix-nio, with the imported keys",
            body and "need roads" in body,
            f"{event.get('type')}: {body} {event.get('_verification_state') or event.get('_unable_to_decrypt', '')}",
        )
    except RuntimeError as e:
        check("decrypting a message received by matrix-nio, with the imported keys", False, repr(e))

    await asyncio.sleep(2)
    device = json.loads(await a.client.device_info(bot, r.client.device_id))
    check("alice sees the new device as cross-signed by the bot", bool(device and device["cross_signed_by_owner"]), json.dumps(device))
    alice_trusts = json.loads(await a.client.identity_info(bot))
    check(
        "alice still trusts the bot, same master key",
        bool(alice_trusts and alice_trusts["verified"] and alice_trusts["master_key"] == alice_trusts_before["master_key"]),
        json.dumps(alice_trusts),
    )
    check("alice trusts the bot's new device", bool(device and device["verified"]), json.dumps(device))

    # room preview of an invite, before the bot syncs and joins it
    c = await RustUser.login(hs1, carol, "carol", os.path.join(spike, "carol"), "carol (spike)")
    await c.client.bootstrap_cross_signing()
    c.start()
    preview_room = await c.client.create_room("Twin Pines Mall", [bot], encrypted=False)
    await r.client.sync_once()
    try:
        preview = json.loads(await r.client.room_preview(preview_room, [name1]))
        check(
            "room preview of a room the bot is invited to", preview.get("name") == "Twin Pines Mall" and preview.get("state") == "Invited", json.dumps(preview)
        )
    except RuntimeError as e:
        check("room preview of a room the bot is invited to", False, repr(e))

    # --- the bot running on the Rust client
    r.client.start_verification_responder()
    r.start(auto_join=True)
    await asyncio.sleep(3)

    # raw content with custom fields, and custom events
    sent = await r.client.send_raw(
        zion,
        "m.room.message",
        json.dumps({"msgtype": "m.notice", "body": "Great Scott!", "m.url_previews": [], "rocks.pack.spike": {"gigawatts": 1.21}}),
    )
    await wait_for(lambda: any(e.get("event_id") == sent for e in a.timeline(zion)), 20)
    seen = next((e for e in a.timeline(zion) if e.get("event_id") == sent), {})
    content = seen.get("content", {})
    check(
        "sending raw content with custom fields (encrypted)",
        content.get("m.url_previews") == [] and content.get("rocks.pack.spike") == {"gigawatts": 1.21},
        json.dumps(content),
    )

    custom = await a.client.send_raw(zion, "rocks.pack.spike.flux", json.dumps({"capacitor": "fluxing", "year": 1955}))
    await wait_for(lambda: any(e.get("event_id") == custom for e in r.timeline(zion)), 20)
    seen = next((e for e in r.timeline(zion) if e.get("event_id") == custom), {})
    check(
        "receiving a custom event type with its full JSON (encrypted)",
        seen.get("type") == "rocks.pack.spike.flux" and seen.get("content", {}).get("year") == 1955,
        json.dumps(seen)[:300],
    )

    text = await a.client.send_raw(zion, "m.room.message", json.dumps({"msgtype": "m.text", "body": "Roads? Where we're going…"}))
    await wait_for(lambda: any(e.get("event_id") == text for e in r.timeline(zion)), 20)
    seen = next((e for e in r.timeline(zion) if e.get("event_id") == text), {})
    check(
        "receiving a message from a cross-signed device, decrypted", seen.get("content", {}).get("body") == "Roads? Where we're going…", json.dumps(seen)[:300]
    )

    # MSC4153: bob's device isn't cross-signed
    to_bob = await r.client.send_raw(zion, "m.room.message", json.dumps({"msgtype": "m.notice", "body": "1.21 gigawatts!"}))
    await asyncio.sleep(5)
    bob_got = [e for room, e in bob_received if getattr(e, "event_id", None) == to_bob]
    check(
        "no room key for a device that isn't cross-signed",
        bool(bob_got) and all(isinstance(e, MegolmEvent) for e in bob_got),
        ", ".join(type(e).__name__ for e in bob_got) or "bob got nothing",
    )
    response = await b.room_send(zion, "m.room.message", {"msgtype": "m.text", "body": "This is heavy."}, ignore_unverified_devices=True)
    from_bob = getattr(response, "event_id", None)
    await wait_for(lambda: any(e.get("event_id") == from_bob for e in r.timeline(zion)), 20)
    seen = next((e for e in r.timeline(zion) if e.get("event_id") == from_bob), {})
    check(
        "a message from a device that isn't cross-signed is recognisable by its verification state",
        "UnsignedDevice" in seen.get("_verification_state", ""),
        f"{seen.get('type')}: {seen.get('_verification_state')}",
    )
    seen = next((e for e in r.timeline(zion) if e.get("event_id") == text), {})
    check(
        "a message from a cross-signed device has the verification state of one",
        seen.get("_verification_state") is not None and "UnsignedDevice" not in seen["_verification_state"] and "None(" not in seen["_verification_state"],
        seen.get("_verification_state", ""),
    )

    # verification: in a direct chat, and refused in other rooms
    # first, as clients do it when there's no direct chat yet: creating it and sending the request right away. Then
    # again in the direct chat created by the first attempt.
    for name in ["verification requested together with creating the direct chat", "verification by a user in an existing direct chat, emoji only"]:
        before = len(r.verification())
        try:
            emoji = await asyncio.wait_for(c.client.verify_user(bot), 60)
            await wait_for(lambda: any(event["step"] == "done" for _, event in r.verification()[before:]), 10)
            steps = [event["step"] for _, event in r.verification()[before:]]
            check(name, len(emoji) == 7 and "done" in steps, f"{', '.join(emoji)}; bot: {steps}")
        except (RuntimeError, asyncio.TimeoutError) as e:
            check(name, False, f"{e!r}; bot: {r.verification()[before:]}")
        if await _verified(c, bot):
            break
    await wait_for(lambda: _verified(c, bot), 20)
    carol_trusts = json.loads(await c.client.identity_info(bot))
    check("carol trusts the bot after verifying it", bool(carol_trusts and carol_trusts["verified"]), json.dumps(carol_trusts))

    request = {"msgtype": "m.key.verification.request", "body": "verify me", "from_device": a.client.device_id, "methods": ["m.sas.v1"], "to": bot}
    await a.client.send_raw(zion, "m.room.message", json.dumps(request))
    refused = await wait_for(lambda: any(room == zion and "refused" in event["step"] for room, event in r.verification()), 20)
    check("verification requested in a room that isn't a direct chat is refused", refused, json.dumps([e for room, e in r.verification() if room == zion]))

    # power levels of room version 12, room previews
    v12 = await a.client.create_room("Hill Valley (v12)", [bot], room_version="12")
    await wait_for(lambda: _eq(r.membership(v12, bot), "join"), 30)
    info = await r.info(v12)
    levels = {user: member["power_level"] for user, member in info.get("members", {}).items()}
    check("room version 12: the creator has infinite power", info.get("version") == "12" and levels.get(alice) == "infinite", json.dumps(levels))

    # recovery: secret storage and key backup, restored on another device
    try:
        recovery_key = await asyncio.wait_for(r.client.enable_recovery(), 60)
        check("enabling secret storage and key backup", bool(recovery_key), json.loads(await r.client.crypto_status())["backups"])
    except (RuntimeError, asyncio.TimeoutError) as e:
        recovery_key = None
        check("enabling secret storage and key backup", False, repr(e))
    if recovery_key:
        r2 = await RustUser.login(hs1, bot, "bot", os.path.join(spike, "bot2"), "nio-smith (spike, recovered)", decrypt_untrusted=True)
        await r2.client.sync_once()
        try:
            await r2.client.recover(recovery_key)
            status = json.loads(await r2.client.crypto_status())
            check("recovering cross-signing keys and backup key with the recovery key", status["master"] and status["self_signing"], json.dumps(status))
        except RuntimeError as e:
            check("recovering cross-signing keys and backup key with the recovery key", False, repr(e))
        try:
            await r2.client.download_backup(zion)
            event = json.loads(await r2.client.get_event(zion, old_message))
            body = event.get("content", {}).get("body")
            check(
                "decrypting an old message with a key from the backup",
                body and "need roads" in body,
                f"{event.get('type')}: {body} {event.get('_verification_state') or event.get('_unable_to_decrypt', '')}",
            )
        except RuntimeError as e:
            check("decrypting an old message with a key from the backup", False, repr(e))
        await r2.client.logout()

    bob_task.cancel()
    await b.close()
    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed" + (f", failed: {'; '.join(failed)}" if failed else ""))


async def _eq(value: Awaitable, expected) -> bool:
    return await value == expected


async def _verified(user: RustUser, user_id: str) -> bool:
    identity = json.loads(await user.client.identity_info(user_id))
    return bool(identity and identity["verified"])


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", default="~/nio-smith-spike", help="directory of the test environment (default: %(default)s)")
    args = parser.parse_args()
    # uvloop, as the bot uses it: pyo3-async-runtimes has to work with it
    uvloop.run(run(os.path.expanduser(args.env)))


if __name__ == "__main__":
    main()
