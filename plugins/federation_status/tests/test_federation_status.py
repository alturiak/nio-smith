"""
Checks of the federation_status plugin without a homeserver: its signature check of server keys (/_matrix/key/v2/server),
with keys signed with a generated Ed25519 key, then changed in the ways a broken or forged answer would be, what it keeps
of a server's name and version, and that a server whose check fails unexpectedly doesn't stop those of the others.

Run from nio-smith's repository, with the bot's virtualenv:
    .venv/bin/python plugins/federation_status/tests/test_federation_status.py

Exits with 1 if any check failed.
"""

import asyncio
import base64
import copy
import datetime
import gzip
import html
import json
import os
import sys
import time
from types import SimpleNamespace
from typing import Any

import aiohttp
from aiohttp import web
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

sys.path.insert(0, os.getcwd())
sys.path.insert(0, os.path.join(os.getcwd(), "plugins"))
sys.path.insert(0, os.path.join(os.getcwd(), "tests"))
from expected_log import Expected, LogWatch  # noqa: E402
from smith_api.context import Federation  # noqa: E402
from smith_api.testing import FakeBot  # noqa: E402
from federation_status import federation_status  # noqa: E402
from federation_status.federation_status import (  # noqa: E402
    MAX_TEXT,
    Resolved,
    Server,
    canonical_json,
    check_servers,
    keys_signed,
    read_json,
    resolve_addresses,
)

SERVER = "aperture-science.example"
KEY_ID = "ed25519:glados"

log = LogWatch()
failures: list[str] = []


def check(name: str, ok: bool) -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}")
    if not ok:
        failures.append(name)


def unpadded_base64(value: bytes) -> str:
    return base64.b64encode(value).decode().rstrip("=")


def signed_keys(private_key: Ed25519PrivateKey, key_id: str = KEY_ID, server: str = SERVER) -> dict[str, Any]:
    """
    :return: a server's keys as /_matrix/key/v2/server returns them, signed like a homeserver signs them
    """

    public_key: bytes = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    keys: dict[str, Any] = {
        "server_name": server,
        "valid_until_ts": int(time.time() * 1000) + 86_400_000,
        "verify_keys": {key_id: {"key": unpadded_base64(public_key)}},
        "old_verify_keys": {},
    }
    keys["signatures"] = {server: {key_id: unpadded_base64(private_key.sign(canonical_json(keys)))}}
    return keys


def checked(name: Any, version: Any) -> Server:
    """:return: a server checked while it answers with this name and version, the requests replaced"""

    async def resolve_server_name(*_) -> Resolved:
        return Resolved([(SERVER, 8448)], SERVER, SERVER)

    async def resolve_addresses(*_) -> list[tuple[str, int]]:
        return [("203.0.113.1", 8448)]

    async def certificate_expiry(*_) -> None:
        return None

    async def query_server(*_) -> dict[str, Any]:
        return {"name": name, "version": version}

    replaced = (resolve_server_name, resolve_addresses, certificate_expiry, query_server)
    before = {function.__name__: getattr(federation_status, function.__name__) for function in replaced}
    vars(federation_status).update({function.__name__: function for function in replaced})
    try:
        server = Server(SERVER)
        asyncio.run(server.local_test(None, None))
    finally:
        vars(federation_status).update(before)
    return server


def check_versions() -> None:
    server = checked("Synapse", "1.140.0")
    check("name and version are kept", (server.software, server.version, server.currently_alive) == ("Synapse", "1.140.0", True))
    nested: list = []
    for _ in range(600):
        nested = [nested]
    for value in (nested, {"a": nested}, 42, None):
        server = checked(value, value)
        check(f"{type(value).__name__} as name and version isn't kept", (server.software, server.version, server.currently_alive) == (None, None, True))
    server = checked("a" * 3_000_000, "1" * (MAX_TEXT + 1))
    check("a long name and version are cut off", (len(server.software), len(server.version)) == (MAX_TEXT, MAX_TEXT))
    server = checked("Syn\ud83dapse \U0001f680", "1.140.0\ude80")
    check("half a character in the name and version is replaced", (server.software, server.version) == ("Syn?apse \U0001f680", "1.140.0?"))
    # as stored by 1.0.0
    server = Server.from_dict(Server(SERVER).to_dict() | {"software": nested, "version": "1" * 3_000_000})
    check("the same goes for a name and version stored before", server.software is None and len(server.version) == MAX_TEXT)


class OddServer(Server):
    """A server whose checks do what the test wants"""

    def __init__(self, server_name: str, local: Any = None, homeserver: Any = None):
        super().__init__(server_name)
        self.local, self.homeserver = local, homeserver

    async def local_test(self, session: Any, tls: Any):
        self.last_update = datetime.datetime.now()
        await self.answer(self.local)
        self.last_alive, self.currently_alive, self.error = datetime.datetime.now(), True, None

    async def homeserver_test(self, ctx: Any, user_id: Any):
        await self.answer(self.homeserver)
        self.homeserver_reachable = True

    @staticmethod
    async def answer(what: Any):
        await asyncio.sleep(0.01)
        if isinstance(what, BaseException):
            raise what
        if what:
            await asyncio.sleep(what)


async def check_isolation() -> None:
    """One server's failing checks concern neither the others nor its own other check"""

    federation_status.settings.federation_tester_url = ""
    ctx: Any = SimpleNamespace(bot=SimpleNamespace(server_name="own.example"), log=federation_status.logger)
    ctx.config = SimpleNamespace(room_list=[])
    ctx.federation = SimpleNamespace(servers=lambda _: [], users_on=lambda *_: {})
    slow = OddServer("slow.example", homeserver=0.2)
    odd = OddServer("odd.example", local=RuntimeError("not\nexpected"))
    profile = OddServer("profile.example", homeserver=AttributeError("not expected"))
    memory = OddServer("memory.example", local=MemoryError())
    memory.currently_alive = True
    servers: list[Server] = [odd, profile, memory, slow]
    for _ in range(3):
        await check_servers(ctx, servers)
    check("the others are checked", slow.currently_alive and slow.homeserver_reachable is True)
    check("a server whose check fails is offline, with a reason", not odd.currently_alive and odd.error == "unexpected answer (RuntimeError)")
    check("its other check still counts", odd.homeserver_reachable is True)
    check("a failing check from the homeserver leaves its opinion unknown", profile.currently_alive and profile.homeserver_reachable is None)
    check("running out of memory doesn't make a server offline", memory.currently_alive)

    task = asyncio.create_task(check_servers(ctx, [OddServer("hanging.example", local=60, homeserver=60)]))
    await asyncio.sleep(0.05)
    task.cancel()
    results = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 5)
    check("the checks can be cancelled", isinstance(results[0], asyncio.CancelledError))

    check("odd names have no addresses", await resolve_addresses([("a..b", 8448), ("a" * 64 + ".example", 8448), ("a\ud800.example", 8448)]) == [])


async def check_sizes() -> None:
    """Answers are read up to a limit, which counts what they unpack to. Asks a server on this computer only"""

    limit: int = federation_status.MAX_ANSWER_BYTES
    many_keys: bytes = json.dumps({f"ed25519:a_{number}": {"expired_ts": 1700000000000, "key": "A" * 43} for number in range(2000)}).encode()
    answers: dict[str, bytes] = {
        "/small": b'{"a": 1}',
        "/many": many_keys,
        "/exact": b" " * (limit - 2) + b"{}",
        "/large": b" " * (limit - 1) + b"{}",
        "/huge": b" " * 50 * limit,
    }

    async def answer(request: web.Request) -> web.Response:
        body: bytes = answers[request.path]
        if "gzip" in request.query:
            return web.Response(body=gzip.compress(body), headers={"Content-Encoding": "gzip"})
        return web.Response(body=body)

    app = web.Application()
    app.router.add_get("/{name}", answer)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url: str = f"http://127.0.0.1:{runner.addresses[0][1]}"
        async with aiohttp.ClientSession() as session:
            for query in ("", "?gzip"):
                for path, body in answers.items():
                    async with session.get(url + path + query) as response:
                        try:
                            result: Any = await read_json(response)
                        except ValueError as err:
                            result = str(err)
                    expected: Any = json.loads(body) if len(body) <= limit else f"answer larger than {limit // 1024} KiB"
                    check(f"answer {path}{query}: {'read' if len(body) <= limit else 'refused'}", result == expected)
    finally:
        await runner.cleanup()


async def check_limits() -> None:
    """A server's targets, addresses and time are limited, without leaving out other targets or protocols"""

    def v4(target: int, count: int) -> list[tuple[str, int]]:
        return [(f"192.0.{target}.{number}", 8448) for number in range(1, count + 1)]

    def v6(target: int, count: int) -> list[tuple[str, int]]:
        return [(f"2001:db8:{target}::{number}", 8448) for number in range(1, count + 1)]

    choose = federation_status.choose_addresses
    check("few addresses are all kept, in order", choose([v6(1, 2) + v4(1, 2), v4(2, 1)]) == v6(1, 2) + v4(1, 2) + v4(2, 1))
    check("addresses named twice count once", choose([v4(1, 8), v4(1, 8)]) == v4(1, 8))
    check("IPv4 and IPv6 are both kept", choose([v4(1, 100) + v6(1, 100)]) == v4(1, 4) + v6(1, 4))
    check("a protocol with few addresses leaves room for the other one", choose([v4(1, 100) + v6(1, 1)]) == v4(1, 7) + v6(1, 1))
    check("a target with many addresses leaves room for the others", choose([v4(1, 100), v4(2, 1), v6(3, 1)]) == v4(1, 6) + v4(2, 1) + v6(3, 1))
    check("no addresses", choose([]) == [] and choose([[], []]) == [])

    async def resolve(name: str, service: str, lifetime: float) -> list[SimpleNamespace]:
        records = [(20, 5, "backup"), (10, 1, "second"), (10, 9, "first")] + [(30, 0, f"late{number}") for number in range(40)]
        return [
            SimpleNamespace(priority=priority, weight=weight, port=8448, target=SimpleNamespace(to_text=lambda omit_final_dot, target=target: target))
            for priority, weight, target in records
        ]

    original = federation_status.dns.asyncresolver.resolve
    federation_status.dns.asyncresolver.resolve = resolve
    try:
        targets = await federation_status.lookup_srv(SERVER)
    finally:
        federation_status.dns.asyncresolver.resolve = original
    check("the targets with the highest priority are kept", [target for target, _ in targets[:3]] == ["first", "second", "backup"] and len(targets) == 8)

    class SlowServer(Server):
        async def query_addresses(self, session: Any, tls: Any, errors: list[str]):
            self.cert_expiry = datetime.datetime(2030, 1, 1)
            errors.append("192.0.2.1:8448: timeout")
            await asyncio.sleep(30)

    timeout: float = federation_status.CHECK_TIMEOUT
    federation_status.CHECK_TIMEOUT = 0.05
    try:
        slow = SlowServer(SERVER)
        await slow.local_test(None, federation_status.tls_context())
    finally:
        federation_status.CHECK_TIMEOUT = timeout
    check(
        "a slow server is offline, with the reason first",
        not slow.currently_alive and slow.error == "check not finished within 0 seconds; 192.0.2.1:8448: timeout",
    )
    check("what's known about it is kept", slow.cert_expiry is not None and slow.last_update is not None)


async def check_large_rooms() -> None:
    """The members of a room are read once, not for each of its servers: that would stop the whole bot in large rooms"""

    room, other = "!large:x", "!other:x"
    names: list[str] = [f"s{number}.example" for number in range(200)]
    members = {
        room: {f"@user{number}:{names[number % 200]}": "User" for number in range(500)},
        other: {"@user0:s0.example": "User", "@bob:other.example": "Bob"},
    }
    saved: dict[str, Any] = {}
    for name in [*names, "own.example"]:
        server = Server(name)
        server.last_update = server.last_alive = datetime.datetime.now() - datetime.timedelta(days=1)
        server.currently_alive = True
        saved[name] = server.to_dict()
    config = federation_status.Config(report_connectivity_changes=True)
    bot = FakeBot(federation_status.plugin, config=config, data={"server_list": saved}, members=members, user_id="@smith:own.example")
    calls: list[int] = []
    asked: list[str] = []
    single: list[bool] = []
    original, original_test = Federation.users_on, Server.federation_test

    def users_on(self: Federation, servers: list[str], room_ids: list[str] | None = None) -> dict[str, list[str]]:
        calls.append(len(servers))
        return original(self, servers, room_ids)

    def texts(room_id: str) -> list[str]:
        # the plugin escapes the dots of names
        return [html.unescape(text) for text in bot.texts(room_id)]

    async def federation_test(self: Server, session: Any, ctx: Any, *others: Any) -> None:
        self.last_update = datetime.datetime.now()
        self.currently_alive = False
        asked.append(others[-1])
        single.append(original(ctx.federation, self.server_name) == original(ctx.federation, [self.server_name]))

    Federation.users_on, Server.federation_test = users_on, federation_test
    try:
        await bot.command("!federation", room_id=room, sender="@bob:other.example")
        text: str = texts(room)[-1]
        check("!federation reads the members once", calls == [201])
        check("!federation counts the users of each server", "s0.example online" in text and text.count("**Users**: 3.") + text.count("**Users**: 2.") > 50)
        await bot.command("!federation", room_id=other, sender="@bob:other.example")
        check("only the room's own users count", "s0.example online" in texts(other)[-1] and "**Users**: 1." in texts(other)[-1])
        calls.clear()
        await bot.run_timer(federation_status.check_federation)
        check("the checks read each room's members a few times, however many servers change", len(calls) <= 1 + 2 * 2)
        outages: list[str] = [text for text in texts(room) if "s7.example offline" in text]
        check(
            "an outage names the server's users",
            len(outages) == 1 and all(user in outages[0] for user in ("@user7:", "@user207:", "@user407:")) and "@user8:" not in outages[0],
        )
        check(
            "each change is posted to the rooms it concerns",
            sum("offline." in text for text in texts(room)) == 200 and sum("offline." in text for text in texts(other)) == 1,
        )
        check("the homeserver is asked for the first user of each server", "@user107:s107.example" in asked and "@user307:s107.example" not in asked)
        check("users_on() takes a single name as well", len(single) > 200 and all(single))
    finally:
        Federation.users_on, Server.federation_test = original, original_test


def main() -> None:
    private_key = Ed25519PrivateKey.generate()
    keys = signed_keys(private_key)
    check("signed keys are accepted", keys_signed(keys, SERVER))

    with_unsigned = copy.deepcopy(keys)
    with_unsigned["unsigned"] = {"note": "the cake is a lie"}
    check("unsigned is left out of the signed data", keys_signed(with_unsigned, SERVER))

    changed = copy.deepcopy(keys)
    changed["valid_until_ts"] += 1
    check("changed keys are refused", not keys_signed(changed, SERVER))

    other_key = copy.deepcopy(keys)
    other_key["verify_keys"][KEY_ID]["key"] = signed_keys(Ed25519PrivateKey.generate())["verify_keys"][KEY_ID]["key"]
    check("a signature by another key is refused", not keys_signed(other_key, SERVER))

    check("a signature for another server name is refused", not keys_signed(keys, "black-mesa.example"))

    no_signatures = copy.deepcopy(keys)
    del no_signatures["signatures"]
    check("keys without signatures are refused", not keys_signed(no_signatures, SERVER))

    unknown_key = copy.deepcopy(keys)
    unknown_key["signatures"][SERVER] = {"ed25519:caroline": keys["signatures"][SERVER][KEY_ID]}
    check("a signature by a key not in verify_keys is refused", not keys_signed(unknown_key, SERVER))

    other_algorithm = signed_keys(private_key, key_id="curve25519:glados")
    check("keys of other algorithms are ignored", not keys_signed(other_algorithm, SERVER))

    broken_key = copy.deepcopy(keys)
    broken_key["verify_keys"][KEY_ID]["key"] = unpadded_base64(b"too short")
    check("a key of the wrong length is refused", not keys_signed(broken_key, SERVER))

    broken_base64 = copy.deepcopy(keys)
    broken_base64["signatures"][SERVER][KEY_ID] = "not base64!"
    check("a signature that isn't base64 is refused", not keys_signed(broken_base64, SERVER))

    wrong_types = copy.deepcopy(keys)
    wrong_types["signatures"][SERVER][KEY_ID] = 42
    check("a signature that isn't a string is refused", not keys_signed(wrong_types, SERVER))

    for odd in ([1], "x", None):
        check(f"signatures of the wrong type are refused: {odd!r}", not keys_signed({**keys, "signatures": odd}, SERVER))
    check("keys that can't be encoded are refused", not keys_signed({**keys, "note": "\ud800"}, SERVER))

    second_key = Ed25519PrivateKey.generate()
    two_keys = signed_keys(second_key, key_id="ed25519:wheatley")
    two_keys["signatures"][SERVER][KEY_ID] = "AAAA"
    check("one valid signature among broken ones is enough", keys_signed(two_keys, SERVER))

    check_versions()

    asyncio.run(check_isolation())
    asyncio.run(check_sizes())
    asyncio.run(check_limits())
    asyncio.run(check_large_rooms())

    unexpected = log.unexpected(
        [
            # once, though they fail three times
            Expected(r"plugins\.federation_status \[WARNING\] Checking odd\.example from the bot failed: RuntimeError\([^\n]*", 1),
            Expected(r"plugins\.federation_status \[WARNING\] Checking profile\.example from the bot's homeserver failed: AttributeError\([^\n]*", 1),
            # each time, as the server keeps its status
            Expected(r"plugins\.federation_status \[WARNING\] Checking memory\.example from the bot failed: MemoryError\(\)", 3),
        ]
    )
    check("no unexpected errors or warnings", not unexpected)
    print("\n".join(unexpected))
    print(f"\n{len(failures)} failed" if failures else "\nall passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
