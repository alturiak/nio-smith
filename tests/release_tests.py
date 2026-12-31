"""
Scripted part of the release tests in docs/TESTING.md.

Drives the test users alice, carol (both on hs1) and bob (on hs2) as encrypted clients against the local test homeservers
and checks the bot's reactions to them. The bot has to be running with the test configuration, see docs/TESTING.md.
Each run creates new rooms, so runs don't influence each other. The users' devices and keys are kept in --store-dir.

Run from the test environment's directory, with the bot's virtualenv:
    ~/claude/nio-smith/.venv/bin/python ~/claude/nio-smith/tests/release_tests.py

If the environment has the OAuth 2.0 part (hs3 with MAS), the script also starts bot instances logging in to hs3 with
a device code (MSC4341) and a browser (MSC2964), approves their logins as an admin would, and checks them after the other
checks, together with one logging in to hs1 with its password. --only logins runs only these.

Exits with 1 if any check failed. Everything not covered here (e.g. restarts, outages) has to be
tested manually.
"""

import argparse
import asyncio
import calendar
import contextlib
import datetime
import functools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Awaitable, Callable

from nio import (
    AsyncClient,
    AsyncClientConfig,
    BadEvent,
    Event,
    MatrixRoom,
    MegolmEvent,
    ReactionEvent,
    RedactionEvent,
    RoomCreateResponse,
    RoomEncryptedImage,
    RoomMessageImage,
    RoomMessageNotice,
    RoomMessageText,
    RoomMessageUnknown,
    RoomPutStateResponse,
    RoomSendResponse,
    ToDeviceMessage,
    UnknownBadEvent,
    WhoamiResponse,
)
import smith_matrix
import yaml
from aiohttp import ClientSession, web
from xml.sax.saxutils import escape as xml_escape
from email.utils import formatdate
from urllib.parse import quote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from crosssigning import KEY_USAGES, CrossSigning, SigningKey, decode_base64, verify_signature  # noqa: E402
from emoji_verification import verify_bot  # noqa: E402
from expected_log import Expected, entries, unexpected  # noqa: E402
from keybackup import backup_public_key, decode_recovery_key, decrypt_secret, decrypt_session, matches_description  # noqa: E402
from core.version import BUILD, VERSION  # noqa: E402
import event_format  # noqa: E402
import testenv  # noqa: E402

# replies to a command are only accepted if sent after it, minus this margin for differing clocks (milliseconds)
CLOCK_MARGIN_MS = 500
# time to let replies to earlier commands arrive before sending the next one. Only needed if federation is involved,
# as it delays them, otherwise replies arrive well within the time a check waits for further messages
SETTLE_SECONDS = 1.5
# time to wait for further messages after the expected replies arrived
QUIET_SECONDS = 0.75
# time to wait for a reply from or over the other server
FEDERATION_WAIT = 25
# the folder in the test environment of the checks of what 1.0.0 refuses, see removed_matrix_nio(), and the device of the
# matrix-nio store planted there
NIO_CHECK_DIR = "nio-check"
NIO_CHECK_DEVICE = "DEEPTHOUGHT"
# a client ID MAS doesn't know, in its format
UNKNOWN_CLIENT = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
# time to wait for the bot to join or leave: several invites at once hit the homeserver's rate limit for joins (Synapse:
# 10 in a row, then one every 10 seconds), and the bot queues them
MEMBERSHIP_WAIT = 120
# how deep the content of an event is nested in "bot survives a deeply nested event" and password_login(): one level more, and
# it can't be decrypted
ODD_EVENT_DEPTH = 124
# time to wait for a reply that mustn't come: the bot answers commands within a second without the rate limit (see ADMIN),
# longer over the other server. Replies the bot would only send after fetching something, e.g. friendly_frontends'
# links, are waited for longer by their checks
NO_REPLY_WAIT = 3
NO_REPLY_WAIT_REMOTE = 6
# Google Translate refuses the bot's requests since 2026-12-22, testenv.py denies the plugin: change both together
TEST_TRANSLATE: bool = False
# an admin of hs1 set up by tests/testenv.py, its password is its name: messages aren't rate-limited in the test
# environment, except the bot's in the check of how it copes with the rate limit, see message_rate_limit()
ADMIN = "admin"
# the number of commands sent at once to check the rate limit, the most the bot runs for one message
RATE_LIMIT_BURST = 10
# verification requests to the bot's device, and as many in a room
VERIFICATION_REQUESTS = 4

# The errors and warnings the bots log because of the checks and the test environment, everything else fails the checks of
# their logs: a new check provoking one adds it here
CONFIG_READABLE = Expected(r"core\.config \[WARNING\] config\.yaml is accessible for every user of this system, it contains the bot's password: .*")
RATE_LIMIT = Expected(r"core\.rust_backend \[WARNING\] Ratelimit hit trying to [^\n]+, trying again in [\d.]+s \(homeserver, retry: \d+/\d+\)\.", None)
# while the bot starts, before the tests
EXPECTED_AT_START: list[Expected] = [
    CONFIG_READABLE,
    Expected(r"core\.config \[WARNING\] matrix\.backend: nio is ignored, as the bot always runs on matrix-rust-sdk: .*"),
    Expected(r"core\.pluginloader \[ERROR\] Skipping plugin delorean in \S+/old-plugins: it imports core\.plugin, [^\n]*"),
    Expected(r"core\.pluginloader \[ERROR\] Skipping plugin wopr in \S+/old-plugins: it imports nio, [^\n]*"),
    Expected(r"core\.smith_data \[WARNING\] Converted the data of plugin dates from version 1 to 2, [^\n]*"),
    Expected(r"core\.smith_data \[WARNING\] Converted the data of plugin quote from version 1 to 2, [^\n]*"),
    # on the first start in a new environment, the SDK looks up the device before it has uploaded its keys
    Expected(r"core\.rust_backend \[WARNING\] Created the recovery key of @bot:\S+[ ,][^\n]*"),
    Expected(r"matrix_sdk_crypto\.identities\.manager \[WARNING\] Our own device might have been deleted user_id=\"@bot:[^\n]*"),
    # the script, which serves the federation tester, isn't running yet
    Expected(r"plugins\.federation_status \[WARNING\] Connection to federation tester failed: Cannot connect to host 127\.0\.0\.1:[^\n]*", None),
]
# during the tests
FORBIDDEN: str = (
    r"Could not send m\.room\.message to \S+: the server returned an error: \[403 / M_FORBIDDEN\] You don't have permission to post that to the room\."
)
EXPECTED_IN_TESTS: list[Expected] = [
    # the plugin which tries to exit the bot
    Expected(r"core\.smith_runtime \[ERROR\] Plugin nostromo failed to handle command selfdestruct:\nTraceback .*\nSystemExit"),
    Expected(r"__main__ \[ERROR\] A plugin tried to exit the bot in a task of its own, going on:\nTraceback .*\nSystemExit: The ship [^\n]*"),
    RATE_LIMIT,
    # direct chats with several members, the group room, the odd invites and the room upgraded by carol
    Expected(r"core\.callbacks \[WARNING\] Leaving \S+ due to unauthorised invite, it is not a direct chat \(3 joined or invited members\)\.", 2),
    Expected(r"core\.roomupgrade \[WARNING\] Rejecting invite to \S+ due to unauthorised invite\.", 3),
    # emoji verification
    Expected(r"core\.rust_backend \[WARNING\] The device \S+ @alice:\S+ requested verification with in \S+ isn't cross-signed by them, [^\n]*"),
    Expected(r"core\.rust_backend \[WARNING\] The identity of @carol:\S+, whom the bot had verified, has changed: [^\n]*"),
    # too many commands in one message, and a text too long to convert
    Expected(r"core\.callbacks \[WARNING\] Running only 10 of 15 commands of @alice:\S+ in \S+"),
    Expected(r"core\.messages \[WARNING\] Not converting a text of 39000 characters from Markdown, the limit is 10000"),
    # "bot survives malformed events": the three bodies which aren't a string, each may be reported twice
    Expected(
        r"matrix_sdk\.event_handler \[WARNING\] Failed to deserialize event, skipping event handler\.\n"
        r"\s+Deserialization error: invalid type: (integer `5`|sequence|map), expected a string at [^\n]* event_type=\"m\.room\.message\"[^\n]*",
        3,
    ),
    Expected(
        r"matrix_sdk_base\.response_processors\.timeline \[WARNING\] Error deserializing event: "
        r"invalid type: (integer `5`|sequence|map), expected a string at line 1 column \d+",
        3,
    ),
    # room upgrades: the bot isn't invited to the new room, or not by a botmaster, and may not post to the old one
    Expected(r"core\.roomupgrade \[WARNING\] Could not join \S+, the replacement of [^\n]* \[403 / M_FORBIDDEN\] You are not invited to this room\."),
    Expected(r"core\.roomupgrade \[WARNING\] Not joining \S+, the replacement of \S+, without an invite by a botmaster: @carol:\S+ isn't one"),
    Expected(rf"core\.rust_backend \[WARNING\] Not allowed to send m\.room\.message to \S+: {FORBIDDEN}[^\n]*", 2),
    Expected(
        rf"core\.roomupgrade \[WARNING\] Could not post to \S+: {FORBIDDEN}[^\n]* The message was:\n"
        r"(This room has been replaced by|I couldn't join the new room) [^\n]*",
        2,
    ),
    # the SDK waited 5s for the bot's own devices while joining a room, and went on without them
    Expected(r"matrix_sdk_crypto\.store \[WARNING\] The user has a pending `/keys/query` request which did not finish yet, [^\n]* user_id=\"@bot:[^\n]*", 2),
    # the verification requests from a device the bot doesn't know
    Expected(r"matrix_sdk_crypto\.verification\.machine \[WARNING\] Could not retrieve the device data for [^\n]*", 2 * VERIFICATION_REQUESTS),
]
# the bots of the login checks, all starts together
SESSION_ENDED: str = r"(M_UNKNOWN_TOKEN|UnknownToken|invalid_grant)[^\n]*"
EXPECTED_IN_LOGINS: list[Expected] = [
    CONFIG_READABLE._replace(most=None),
    RATE_LIMIT,
    # new devices of an account which had another one, waiting for an admin's approval with OAuth 2.0
    Expected(r"matrix_sdk_crypto\.identities\.manager \[WARNING\] Our own device might have been deleted [^\n]*", 2),
    Expected(r"core\.rust_backend \[WARNING\] Replacing the [^\n]+, which the bot can't read, as replace_cross_signing_keys is set\.", None),
    Expected(r"core\.rust_backend \[WARNING\] Replacing the cross-signing keys of \S+ needs an admin's approval: [^\n]*", None),
    Expected(r"core\.rust_backend \[WARNING\] Created the recovery key of [^\n]*", 2),
    # the sessions the checks end: the bot logs in again
    Expected(rf"core\.rust_backend \[WARNING\] The homeserver doesn't accept the bot's access token anymore, logging in again as [^\n]*{SESSION_ENDED}", 2),
    Expected(r"core\.rust_backend \[WARNING\] The homeserver had deleted the keys of the bot's device \S+ with its session, uploaded them again", 2),
    Expected(rf"matrix_sdk\.encryption \[WARNING\] Error when sending out an outgoing E2EE request [^\n]*{SESSION_ENDED}", None),
    # matrix.login has changed
    Expected(r"core\.rust_backend \[WARNING\] The bot's session can't go on with matrix\.login: \w+, logging in again as \S+", 2),
]
EXPECTED_IN_PASSWORD_LOGIN: list[Expected] = [
    *EXPECTED_IN_LOGINS,
    Expected(r"core\.rust_backend \[ERROR\] \S+ doesn't offer logging in with a device code [^\n]*"),
    # the session has ended while the bot was stopped
    Expected(rf"matrix_sdk\.encryption \[ERROR\] Couldn't setup and resume recovery [^\n]*{SESSION_ENDED}"),
    Expected(rf"matrix_sdk\.encryption\.recovery \[ERROR\] Couldn't update the recovery state: [^\n]*{SESSION_ENDED}"),
    Expected(rf"core\.rust_backend \[ERROR\] Error while connected to the homeserver, trying again in 15s: [^\n]*{SESSION_ENDED}"),
]
EXPECTED_IN_OAUTH_LOGIN: list[Expected] = [
    *EXPECTED_IN_LOGINS,
    # the addresses and codes to log in with: denied, by another account, approved, session ended, matrix.login changed, client unknown
    Expected(r"core\.rust_backend \[WARNING\] Log in the bot as \S+: open [^\n]*", 7),
    Expected(r"core\.rust_backend \[ERROR\] The login of the bot as \S+ has been denied"),
    Expected(rf"core\.rust_backend \[ERROR\] The login was approved as @{testenv.WRONG_ACCOUNT}:\S+, not as [^\n]*"),
    # MAS has no HTTPS in the test environment
    Expected(
        rf"smith_matrix\.client \[WARNING\] Could not end the session of @{testenv.WRONG_ACCOUNT}:[^\n]* Scheme for revocation endpoint URL must be HTTPS"
    ),
    Expected(rf"matrix_sdk\.authentication\.oauth \[WARNING\] error refreshing an OAuth 2\.0 token: [^\n]*{SESSION_ENDED}", None),
    Expected(rf"matrix_sdk\.client\.futures \[ERROR\] Token refresh: the refresh token was rejected: [^\n]*{SESSION_ENDED}", None),
    # the client the OAuth 2.0 server doesn't know
    Expected(r"core\.rust_backend \[WARNING\] The OAuth 2\.0 server refused the bot's client \(\d+\), registering the bot again"),
    Expected(r"core\.rust_backend \[WARNING\] Could not start logging in: [^\n]* invalid_client: [^\n]*, registering the bot again"),
]
# the output of all starts of a bot of the login checks, in its folder: each start overwrites bot.out
ALL_STARTS = "bot-all-starts.out"
# logged by a new device for the messages of earlier runs of the tests, whose room keys it doesn't have
OLD_MESSAGE: str = r"matrix_sdk_crypto\.machine \[WARNING\] Failed to decrypt a room event: Can't find the room key to decrypt the event, withheld code: None"


class Check:
    # how many of the checks taking longest the summary lists
    SLOWEST = 15

    def __init__(self):
        self.results: list[tuple[str, bool, str]] = []
        self.started: float = time.monotonic()
        self.last: float = self.started
        # the time since the previous check, by check: what it waited for, and the work before it
        self.durations: list[tuple[float, str]] = []

    def __call__(self, name: str, ok: bool, detail: str = ""):
        now: float = time.monotonic()
        duration: float = now - self.last
        self.last = now
        self.results.append((name, ok, detail))
        self.durations.append((duration, name))
        detail = detail.replace("\n", " ⏎ ")
        elapsed: str = f"{int(now - self.started) // 60:02d}:{int(now - self.started) % 60:02d}"
        print(f"{elapsed} {'PASS' if ok else 'FAIL'}  {name}  (+{duration:.1f}s)" + (f"  [{detail[:300]}]" if detail else ""), flush=True)

    def summary(self) -> bool:
        failed = [name for name, ok, _ in self.results if not ok]
        total: int = int(time.monotonic() - self.started)
        print(f"\n{len(self.results) - len(failed)}/{len(self.results)} passed in {total // 60}:{total % 60:02d}")
        print("Taking longest, with the work before them:")
        for duration, name in sorted(self.durations, reverse=True)[: self.SLOWEST]:
            print(f"  {duration:6.1f}s  {name}")
        for name in failed:
            print(f"  FAILED: {name}")
        return not failed


class User:
    """A test user, logged in as an encrypted client, collecting everything the bot sends"""

    # rooms in which the last command came from a user on another server than the bot's
    remote_asked: set[str] = set()

    def __init__(self, name: str, user_id: str, homeserver: str, bot: str, store_dir: str, cross_signed: bool = True):
        """
        :param cross_signed: whether the user's device is cross-signed, as by clients supporting it. The bot excludes devices
                             that aren't (MSC4153).
        """

        self.name = name
        self.cross_signed: bool = cross_signed
        self.user_id = user_id
        self.bot = bot
        # the bots whose events are recorded: the bot, and the one logging in with a device code once its checks start
        self.bots: set[str] = {bot}
        self.remote: bool = user_id.split(":", 1)[1] != bot.split(":", 1)[1]
        store_path = os.path.join(store_dir, name)
        os.makedirs(store_path, exist_ok=True)
        # the session is kept, a new login each run would hit the homeserver's rate limit for logins (3 in a row, then
        # one every ~5 minutes by default) and leave another device behind
        self.session_file = os.path.join(store_path, "session.json")
        self.__homeserver = homeserver
        self.__store_path = store_path
        # (room_id, event) of everything the bot sent
        self.received: list[tuple[str, object]] = []
        # every event of the bots, also those of types the checks don't ask for, and those matrix-nio can't read
        self.everything: list = []
        # id of the last event the user sent, e.g. to edit it
        self.last_sent: str = ""
        # decrypted payloads of the bot's encrypted to-device messages, e.g. room keys
        self.olm_payloads: list[dict] = []
        self.__task: asyncio.Task | None = None
        self.cross_signing: CrossSigning | None = None
        self.client: AsyncClient = self.__new_client()

    def __new_client(self) -> AsyncClient:
        client = AsyncClient(
            self.__homeserver, self.user_id, store_path=self.__store_path, config=AsyncClientConfig(encryption_enabled=True, store_sync_tokens=True)
        )
        client.add_event_callback(
            self.__on_event,
            (
                RoomMessageText,
                RoomMessageNotice,
                RoomMessageImage,
                RoomEncryptedImage,
                RoomMessageUnknown,
                MegolmEvent,
                ReactionEvent,
                RedactionEvent,
            ),
        )
        client.add_event_callback(self.__record, (Event, BadEvent, UnknownBadEvent))
        return client

    async def __record(self, _: MatrixRoom, event):
        if event.sender in self.bots:
            self.everything.append(event)

    async def __on_event(self, room: MatrixRoom, event):
        if event.sender in self.bots:
            self.received.append((room.room_id, event))

    async def start(self, password: str):
        if not await self.__restore_session():
            response = await self.client.login(password=password, device_name=f"release-tests-{self.name}")
            if not hasattr(response, "access_token"):
                raise RuntimeError(f"Login of {self.user_id} failed: {response}")
            with open(self.session_file, "w") as f:
                json.dump({"user_id": self.user_id, "device_id": response.device_id, "access_token": response.access_token}, f)
        if self.client.should_upload_keys:
            await self.client.keys_upload()
        if self.cross_signed:
            # with the bot's own implementation. Keys of an earlier run, whose private keys are lost, are replaced
            self.cross_signing = CrossSigning(self.client, self.__store_path, password, replace_keys=True)
            if not await self.cross_signing.setup():
                raise RuntimeError(f"Setting up cross-signing for {self.user_id} failed")
        self.__record_olm_payloads()
        await self.client.sync(timeout=3000, full_state=True)
        self.__task = asyncio.create_task(self.client.sync_forever(timeout=3000))

    def __record_olm_payloads(self):
        """Keep the payloads of the bot's encrypted to-device messages, which matrix-nio doesn't pass on"""

        olm = self.client.olm
        handle_olm_event = olm._handle_olm_event

        def record(sender: str, sender_key: str, payload: dict):
            if sender == self.bot:
                self.olm_payloads.append(payload)
            return handle_olm_event(sender, sender_key, payload)

        olm._handle_olm_event = record

    async def reset_identity(self) -> None:
        """Replace the user's cross-signing keys, as clients do if someone has lost all devices and the recovery key"""

        os.remove(os.path.join(self.__store_path, "cross_signing.json"))
        self.cross_signing = CrossSigning(self.client, self.__store_path, self.cross_signing.password, replace_keys=True)
        if not await self.cross_signing.setup():
            raise RuntimeError(f"Replacing the cross-signing keys of {self.user_id} failed")

    async def __restore_session(self) -> bool:
        """
        Continue the session of an earlier run
        :return: True if it could be restored and is still valid
        """

        try:
            with open(self.session_file) as f:
                session: dict = json.load(f)
        except (OSError, ValueError):
            return False
        if session.get("user_id") != self.user_id:
            return False

        self.client.restore_login(self.user_id, session["device_id"], session["access_token"])
        if isinstance(await self.client.whoami(), WhoamiResponse):
            return True

        # e.g. the homeserver has been reset: start over with a new device. A new client is needed, as the store of the old
        # device has been loaded and wouldn't be replaced by the login
        print(f"Session of {self.user_id} is no longer valid, logging in again", flush=True)
        await self.client.close()
        self.client = self.__new_client()
        return False

    async def stop(self):
        if self.__task:
            self.__task.cancel()
        await self.client.close()

    async def send(self, room_id: str, text: str, content: dict | None = None, encrypt: bool = True) -> str:
        """
        :param content: the message's content, instead of a text message with the text
        :param encrypt: False to send it unencrypted even to an encrypted room, which nio's room_send() doesn't
        """

        content = content or {"msgtype": "m.text", "body": text}
        if not encrypt:
            path: str = f"/_matrix/client/v3/rooms/{quote(room_id, safe='')}/send/m.room.message/{time.time_ns()}"
            response = await self.client._send(RoomSendResponse, "PUT", path, json.dumps(content), (room_id,))
        else:
            response = await self.client.room_send(room_id, "m.room.message", content, ignore_unverified_devices=True)
        self.last_sent = getattr(response, "event_id", "")
        return self.last_sent

    async def ask(
        self,
        room_id: str,
        text: str,
        wait: float = 15,
        count: int = 1,
        content: dict | None = None,
        encrypt: bool = True,
        until: Callable[[list], bool] | None = None,
    ) -> list:
        """
        Send a message and collect what the bot sends to the room in response: messages sent after it and reactions to it
        :param count: number of events to wait for, further ones arriving within QUIET_SECONDS are included
        :param wait: maximum time to wait for count events
        :param content: the message's content, instead of a text message with the text
        :param encrypt: False to send it unencrypted even to an encrypted room
        :param until: also wait until this is true for the events collected, e.g. until the expected reply is complete when
                      other messages arrive in between, like reminders posted by timers
        """

        if self.remote or room_id in User.remote_asked:
            await asyncio.sleep(SETTLE_SECONDS)
        if self.remote:
            User.remote_asked.add(room_id)
        else:
            User.remote_asked.discard(room_id)
        start = len(self.received)
        sent_ms = int(time.time() * 1000) - CLOCK_MARGIN_MS
        event_id = await self.send(room_id, text, content, encrypt)

        def collect() -> list:
            events = []
            for r, e in self.received[start:]:
                # redactions aren't replies, they're checked separately (see redacted)
                if r != room_id or isinstance(e, RedactionEvent):
                    continue
                if isinstance(e, ReactionEvent):
                    if e.reacts_to == event_id:
                        events.append(e)
                elif getattr(e, "server_timestamp", sent_ms) >= sent_ms:
                    events.append(e)
            return events

        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if len(events := collect()) >= count and (until is None or until(events)):
                await asyncio.sleep(QUIET_SECONDS)
                break
            await asyncio.sleep(0.2)
        return collect()

    async def master_key(self, user_id: str) -> str | None:
        """:return: a user's public master key, as the user's client sees it, None if the user has none"""

        response = await self.client.send(
            "POST",
            "/_matrix/client/v3/keys/query",
            data=json.dumps({"device_keys": {user_id: []}}),
            headers={"Authorization": f"Bearer {self.client.access_token}", "Content-Type": "application/json"},
        )
        async with response:
            keys: dict = await response.json()
        return next(iter(keys.get("master_keys", {}).get(user_id, {}).get("keys", {}).values()), None)

    async def unsigned_devices(self, user_id: str) -> list[str] | None:
        """
        Query a user's keys, as the user's client sees them, for devices that aren't cross-signed by their owner
        :return: ids of the user's devices not signed by its self-signing key (signed by its master key), None if the
            user has no such keys
        """

        response = await self.client.send(
            "POST",
            "/_matrix/client/v3/keys/query",
            data=json.dumps({"device_keys": {user_id: []}}),
            headers={"Authorization": f"Bearer {self.client.access_token}", "Content-Type": "application/json"},
        )
        async with response:
            keys: dict = await response.json()
        master: dict = keys.get("master_keys", {}).get(user_id, {})
        self_signing: dict = keys.get("self_signing_keys", {}).get(user_id, {})
        master_id: str | None = next(iter(master.get("keys", {})), None)
        self_signing_id: str | None = next(iter(self_signing.get("keys", {})), None)
        if not master_id or not self_signing_id or master_id not in self_signing.get("signatures", {}).get(user_id, {}):
            return None
        devices: dict = keys.get("device_keys", {}).get(user_id, {})
        return [device_id for device_id, device in devices.items() if self_signing_id not in device.get("signatures", {}).get(user_id, {})]

    def readd_device(self, user_id: str, device_id: str):
        """
        Take back a device that has been deleted and reappeared with the same keys, e.g. after logging in again as the same
        device. matrix-rust-sdk adds it again as a new device, matrix-nio keeps it marked deleted and wouldn't share room
        keys with it anymore
        """
        device = self.client.device_store[user_id].get(device_id)
        if device is not None and device.deleted:
            device.deleted = False

    async def has_device(self, user_id: str, device_id: str) -> bool:
        """Whether the homeserver has keys of a user's device, as the user's client sees them"""

        response = await self.client.send(
            "POST",
            "/_matrix/client/v3/keys/query",
            data=json.dumps({"device_keys": {user_id: [device_id]}}),
            headers={"Authorization": f"Bearer {self.client.access_token}", "Content-Type": "application/json"},
        )
        async with response:
            keys: dict = await response.json()
        return device_id in keys.get("device_keys", {}).get(user_id, {})

    async def send_reaction(self, room_id: str, content: dict, encrypt: bool = True):
        """
        Send a reaction encrypted in encrypted rooms, as clients like Element do: matrix-nio's room_send() sends reactions
        unencrypted, as clients like Element X and Sable do
        :param encrypt: False to send it unencrypted even to an encrypted room
        """

        room: MatrixRoom | None = self.client.rooms.get(room_id)
        if not encrypt:
            path: str = f"/_matrix/client/v3/rooms/{quote(room_id, safe='')}/send/m.reaction/{time.time_ns()}"
            return await self.client._send(RoomSendResponse, "PUT", path, json.dumps(content), (room_id,))
        if room is None or not room.encrypted:
            return await self.client.room_send(room_id, "m.reaction", content, ignore_unverified_devices=True)
        if self.client.olm.should_share_group_session(room_id):
            await self.client.share_group_session(room_id, ignore_unverified_devices=True)
        event_type, encrypted = self.client.encrypt(room_id, "m.reaction", content)
        path: str = f"/_matrix/client/v3/rooms/{quote(room_id, safe='')}/send/{event_type}/{time.time_ns()}"
        return await self.client._send(RoomSendResponse, "PUT", path, json.dumps(encrypted), (room_id,))

    async def react(self, room_id: str, event_id: str, key: str, wait: float = 15, count: int = 1, encrypt: bool = True) -> list:
        """
        React to an event, e.g. click a button, and collect the messages the bot sends to the room afterwards
        :param count: number of messages to wait for, further ones arriving within QUIET_SECONDS are included
        :param wait: maximum time to wait for count messages
        :param encrypt: False to send it unencrypted even to an encrypted room
        """

        start = len(self.received)
        content = {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}}
        response = await self.send_reaction(room_id, content, encrypt)
        # to check whether the bot removes the click
        self.last_reaction = getattr(response, "event_id", "")

        def collect() -> list:
            return [e for r, e in self.received[start:] if r == room_id and not isinstance(e, (ReactionEvent, RedactionEvent))]

        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if len(collect()) >= count:
                await asyncio.sleep(QUIET_SECONDS)
                break
            await asyncio.sleep(0.2)
        return collect()

    def redacted(self, event_id: str) -> bool:
        """Whether the bot has redacted an event"""

        return any(isinstance(e, RedactionEvent) and e.redacts == event_id for _, e in self.received)

    async def membership(self, room_id: str, user_id: str) -> str | None:
        response = await self.client.room_get_state_event(room_id, "m.room.member", user_id)
        return getattr(response, "content", {}).get("membership")

    async def is_member(self, room_id: str, user_id: str, membership: str) -> bool:
        return await self.membership(room_id, user_id) == membership

    async def join(self, room_id: str, wait: float = 30):
        """Join a room as soon as the invite arrived (it may take a moment over federation)"""
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            if hasattr(await self.client.join(room_id), "room_id"):
                return
            await asyncio.sleep(0.5)
        raise RuntimeError(f"{self.user_id} could not join {room_id}")

    async def set_member(self, room_id: str, user_id: str, membership: str, **content) -> str:
        """Set a member event with further fields, returning its event id"""
        response = await self.client.room_put_state(room_id, "m.room.member", {"membership": membership, **content}, user_id)
        if not isinstance(response, RoomPutStateResponse):
            raise RuntimeError(f"{self.user_id} could not set the membership of {user_id} in {room_id}: {response}")
        return response.event_id

    async def upgrade_room(self, room_id: str, version: str) -> str:
        """Upgrade a room using the server's upgrade API, like clients do, and return the id of the replacement room"""
        url = f"{self.client.homeserver}/_matrix/client/v3/rooms/{room_id}/upgrade"
        async with ClientSession() as session:
            async with session.post(url, json={"new_version": version}, headers={"Authorization": f"Bearer {self.client.access_token}"}) as response:
                content = await response.json()
        if "replacement_room" not in content:
            raise RuntimeError(f"{self.user_id} could not upgrade {room_id}: {content}")
        return content["replacement_room"]

    async def create_room(
        self, name: str, invite: list[str], encrypted: bool = True, users_pl: dict | None = None, is_direct: bool = False, room_version: str | None = None
    ) -> str:
        initial_state = [{"type": "m.room.encryption", "state_key": "", "content": {"algorithm": "m.megolm.v1.aes-sha2"}}] if encrypted else []
        response = await self.client.room_create(
            name=name,
            invite=invite,
            initial_state=initial_state,
            power_level_override={"users": users_pl} if users_pl else None,
            is_direct=is_direct,
            room_version=room_version,
        )
        if not isinstance(response, RoomCreateResponse):
            raise RuntimeError(f"{self.user_id} could not create room {name}: {response}")
        return response.room_id


def edit(event_id: str, body: str) -> dict:
    """The content of an edit (MSC2676) of a message to the given body, with "* " in front of the fallback for clients without edit support"""
    return {
        "msgtype": "m.text",
        "body": f"* {body}",
        "m.new_content": {"msgtype": "m.text", "body": body},
        "m.relates_to": {"rel_type": "m.replace", "event_id": event_id},
    }


def edits_of(events: list, event_id: str) -> list[str]:
    """The new bodies of the edits of an event among the events"""
    return [shown(e) or "" for e in events if (e.source["content"].get("m.relates_to") or {}).get("event_id") == event_id and not isinstance(e, ReactionEvent)]


def shown(e, key: str = "body") -> str | None:
    """
    The body or formatted_body of a message as clients show it: an edit (MSC2676) shows its new content, not the fallback
    starting with "* "
    """

    content: dict = e.source.get("content", {})
    if (content.get("m.relates_to") or {}).get("rel_type") == "m.replace" and isinstance(content.get("m.new_content"), dict):
        return content["m.new_content"].get(key)
    return content.get(key)


def text(events: list) -> str:
    """Readable summary of events sent by the bot"""
    texts = []
    for e in events:
        if isinstance(e, MegolmEvent):
            texts.append("<undecryptable>")
        elif isinstance(e, ReactionEvent):
            texts.append(f"<reaction {e.key}>")
        elif isinstance(e, RoomEncryptedImage):
            texts.append(f"<encrypted image {e.body}>")
        elif isinstance(e, RoomMessageImage):
            texts.append(f"<image {e.body}>")
        else:
            texts.append(shown(e) or f"<{type(e).__name__}>")
    return " ‖ ".join(texts)


# size of the parts the test feed is sent in
FEED_CHUNK_BYTES = 64 * 1024


class FeedServer:
    """Serves the RSS feed the rss plugin is subscribed to, and a page that isn't a feed"""

    def __init__(self):
        # title, description, publication time, newest first
        # the large item makes the feed arrive in several chunks, all of which have to be read: the items after it are
        # missing otherwise
        now = time.time()
        self.items: list[tuple[str, str, float]] = [
            ("Large item", "<p>" + "A large item. " * 40000 + "</p>", now - 3600),
            ("Second item", "<p>The second item</p>", now - 7200),
            ("First item", "<p>The first item</p>", now - 10800),
        ]
        self.runner: web.AppRunner | None = None
        self.port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self):
        app = web.Application()
        app.router.add_get("/feed.xml", self.feed)
        app.router.add_get("/page", self.page)
        app.router.add_get("/file", self.file)
        app.router.add_get("/redirect", self.redirect)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    async def file(self, request: web.Request) -> web.Response:
        """The url of the feed as text, which the bot must not follow"""
        return web.Response(text=f"{self.url}/feed.xml")

    async def redirect(self, request: web.Request) -> web.Response:
        """A redirect to a malformed url"""
        return web.Response(status=302, headers={"Location": "http://127.0.0.1:99999/"})

    async def feed(self, request: web.Request) -> web.Response:
        # links and guids stay the same when items are added, like in real feeds
        items = "".join(
            f"<item><title>{xml_escape(title)}</title><link>{self.url}/item/{quote(title)}</link><guid>{self.url}/{quote(title)}</guid>"
            f"<description>{xml_escape(description)}</description><pubDate>{formatdate(published, usegmt=True)}</pubDate></item>"
            for title, description, published in self.items
        )
        rss = f'<?xml version="1.0"?><rss version="2.0"><channel><title>Test feed</title><link>{self.url}/</link>{items}</channel></rss>'
        # sent in parts with pauses, like over a network, so the bot has to read several chunks
        body: bytes = rss.encode()
        response = web.StreamResponse(headers={"Content-Type": "application/rss+xml"})
        response.content_length = len(body)
        await response.prepare(request)
        try:
            for start in range(0, len(body), FEED_CHUNK_BYTES):
                await response.write(body[start : start + FEED_CHUNK_BYTES])
                await asyncio.sleep(0.01)
            await response.write_eof()
        except ConnectionResetError:
            # the bot stopped reading
            pass
        return response

    async def page(self, request: web.Request) -> web.Response:
        return web.Response(text="<html><body>Not a feed</body></html>", content_type="text/html")


class ForgejoServer:
    """Serves the API of the Forgejo repositories the projects plugin pulls issues from"""

    def __init__(self):
        # the issues of the repository: number, title, thumbs-up reactions, labels and state
        self.issues: list[dict] = [
            {"number": 42, "title": "Find the Heart of Gold", "votes": 2, "labels": ["good-first-issue"], "state": "open"},
            {"number": 43, "title": "Build a hyperdrive", "votes": 0, "labels": ["good-first-issue"], "state": "open"},
            {"number": 44, "title": "Don't panic", "votes": 1, "labels": ["later"], "state": "open"},
        ]
        self.runner: web.AppRunner | None = None
        self.port: int = 0

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self):
        app = web.Application()
        app.router.add_get("/api/v1/repos/alturiak/broken/issues", self.broken)
        # the issues as Forgejo serves them: reactions one per user, pull requests in the list
        app.router.add_get("/api/v1/repos/alturiak/towel/issues", self.towel_issues)
        app.router.add_get("/api/v1/repos/alturiak/towel/issues/{number}", self.towel_issue)
        app.router.add_get("/api/v1/repos/alturiak/towel/issues/{number}/reactions", self.towel_reactions)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    async def towel_issues(self, request: web.Request) -> web.Response:
        label: str = request.query.get("labels", "")
        # all of them, as if each was changed since the time asked for
        states: tuple[str, ...] = ("open", "closed") if request.query.get("state") == "all" else ("open",)
        issues = [
            {
                "number": issue["number"],
                "title": issue["title"],
                "labels": [{"name": name} for name in issue["labels"]],
                "state": issue.get("state", "open"),
                "pull_request": None,
            }
            for issue in self.issues
            if issue.get("state", "open") in states and (not label or label in issue["labels"])
        ]
        # a pull request, which isn't an idea (Forgejo lists them with type=issues only if asked for all types)
        issues.append({"number": 99, "title": "Improbability drive", "labels": [{"name": label}] if label else [], "pull_request": {"merged": False}})
        return web.json_response(issues)

    def set_state(self, number: int, state: str):
        """Close (`closed`) or reopen (`open`) an issue"""
        next(issue for issue in self.issues if issue["number"] == number)["state"] = state

    async def towel_issue(self, request: web.Request) -> web.Response:
        number: int = int(request.match_info["number"])
        issue = next((issue for issue in self.issues if issue["number"] == number), None)
        if issue is None:
            return web.json_response({"message": "Not Found"}, status=404)
        return web.json_response({"number": number, "title": issue["title"], "state": issue.get("state", "open"), "pull_request": None})

    async def towel_reactions(self, request: web.Request) -> web.Response:
        number: int = int(request.match_info["number"])
        issue = next((issue for issue in self.issues if issue["number"] == number), None)
        votes: int = issue["votes"] if issue else 0
        return web.json_response([{"user": {"login": f"dent{n}"}, "content": "+1"} for n in range(votes)] + [{"user": {"login": "zaphod"}, "content": "heart"}])

    async def broken(self, request: web.Request) -> web.Response:
        return web.json_response({"message": "Not Found"}, status=404)


# port of the UptimeRobot API served by the script, testenv.py configures it as the uptimerobot plugin's base_url
UPTIMEROBOT_PORT = 8490


class StatusPageServer:
    """Serves the API of UptimeRobot's status pages, for the status pages the uptimerobot plugin monitors"""

    def __init__(self, port: int):
        self.port: int = port
        # status of a monitor: success (up), danger (down) or paused
        self.pages: dict[str, dict] = {
            "teststatus": {
                "title": "Test Status",
                "monitors": [
                    {"id": 1001, "name": "Website", "status": "success", "ratio": "99.500"},
                    {"id": 1002, "name": "API", "status": "success", "ratio": "100.000"},
                    {"id": 1003, "name": "Mail", "status": "paused", "ratio": "100.000"},
                ],
            },
            "quietstatus": {"title": "Quiet Status", "monitors": [{"id": 2001, "name": "Backup", "status": "success", "ratio": "100.000"}]},
        }
        # time each monitor went down
        self.down_since: dict[int, float] = {}
        self.runner: web.AppRunner | None = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def set_status(self, key: str, name: str, status: str):
        monitor = next(monitor for monitor in self.pages[key]["monitors"] if monitor["name"] == name)
        monitor["status"] = status
        if status == "danger":
            self.down_since[monitor["id"]] = time.time()

    async def start(self):
        app = web.Application()
        app.router.add_get("/api/getMonitorList/{key}", self.monitor_list)
        app.router.add_get("/api/getMonitor/{key}", self.monitor)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.port).start()

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    def last_downtime(self, monitor: dict) -> dict | None:
        if monitor["id"] not in self.down_since:
            return None
        start = self.down_since[monitor["id"]]
        return {"date": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(start)), "duration": int(time.time() - start), "reason": "Incident detected"}

    async def monitor_list(self, request: web.Request) -> web.Response:
        page = self.pages.get(request.match_info["key"])
        if not page:
            return web.json_response({"error": "PSP not found"}, status=404)
        today = time.time()
        days = [time.strftime("%Y-%m-%d", time.localtime(today - 86400 * n)) for n in range(89, -1, -1)]
        monitors = [
            {
                "monitorId": monitor["id"],
                "createdAt": "2026-01-01 00:00:00",
                "statusClass": monitor["status"],
                "name": monitor["name"],
                "url": None,
                "type": "HTTP(s)",
                "groupId": 0,
                "groupName": "Monitors (default)",
                # one day with 98% uptime, shown as an orange bar
                "dailyRatios": [
                    {"date": day, "ratio": "98.000" if n == 80 else "100.000", "label": "excellent", "color": "green"} for n, day in enumerate(days)
                ],
                "ratio": {"ratio": monitor["ratio"], "label": "excellent", "color": "green"},
                "lastDowntime": self.last_downtime(monitor),
            }
            for monitor in page["monitors"]
        ]
        psp = {"monitors": monitors, "totalMonitors": len(monitors), "perPage": 30, "timezone": "+00:00"}
        return web.json_response({"status": "ok", "data": monitors, "psp": psp, "days": days})

    async def monitor(self, request: web.Request) -> web.Response:
        page = self.pages.get(request.match_info["key"])
        monitor = next((m for m in (page or {}).get("monitors", []) if str(m["id"]) == request.query.get("m")), None)
        if not monitor:
            return web.json_response({"error": "Not Authorized"}, status=422)
        logs = []
        if monitor["id"] in self.down_since:
            start = self.down_since[monitor["id"]]
            logs.append({"class": "danger", "label": "down", "time": int(start), "reason": {"code": "503", "detail": {"short": "Service Unavailable"}}})
        return web.json_response({"status": "ok", "title": page["title"], "monitor": {"monitorId": monitor["id"], "name": monitor["name"], "logs": logs}})


# the message and its edits: an empty gauge, partly filled ones, fewer for low levels, and the result. If the bot is
# rate-limited, the animation is cut short or left out
METER_PATTERN = (
    r"^(coolness-o-Meter ▕░{10}▏ measuring alice… ‖ (coolness-o-Meter ▕█+░+▏ measuring alice… ‖ ){0,4})?"
    r"(?i:coolness)-o-Meter ▕█*░*▏💥? \d+/10 .*(alice|ALICE)"
)

ROOM_LIST_HEADER = ["Name", "Room ID", "Version", "Members", "Other members"]


def room_tables(events: list) -> dict[str, list[list[str]]]:
    """
    Tables posted by bot_rooms_list, read from the plain text versions of the messages: a title line, e.g. "Direct chats
    (2)", or "Group rooms (230, part 2/3)" for the parts of larger tables, followed by a row per line with tab-separated
    cells
    :return: the tables' rows, without the header, by title without the count, the parts joined
    """

    tables: dict[str, list[list[str]]] = {}
    for e in events:
        lines: list[str] = [line for line in getattr(e, "body", "").splitlines() if line.strip()]
        if len(lines) >= 2 and lines[1].split("\t") == ROOM_LIST_HEADER:
            tables.setdefault(re.sub(r" \(\d+(, part \d+/\d+)?\)$", "", lines[0]), []).extend(line.split("\t") for line in lines[2:])
    return tables


def room_tables_complete(events: list) -> bool:
    """Whether the last table of bot_rooms_list, the direct chats, has arrived completely"""
    return any(re.match(r"Direct chats \((\d+|\d+, part (\d+)/\2)\)\n", getattr(e, "body", "")) for e in events)


# port of the frontends served by the script, testenv.py configures them as the friendly_frontends plugin's for X (Twitter)
FRONTENDS_PORT = 8491


class FrontendServer:
    """
    Serves the friendly_frontends plugin's frontends: a fast one, a slow one, one not responding, one that's down, one blocked, one with an
    offline notice, one showing an error page instead of the content, one without the content, a tarpit for bots and one showing a
    bot check
    """

    def __init__(self, port: int):
        self.port: int = port
        # paths the bot requested
        self.requested: list[str] = []
        self.runner: web.AppRunner | None = None

    async def start(self):
        app = web.Application()
        app.router.add_get("/{path:.*}", self.frontend)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.port).start()

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    async def frontend(self, request: web.Request) -> web.Response:
        self.requested.append(request.path_qs)
        if request.path.startswith("/slow"):
            await asyncio.sleep(2)
        elif request.path.startswith("/hanging"):
            # longer than the plugin waits
            await asyncio.sleep(15)
        elif request.path.startswith("/offline"):
            page = '<html><head><title>frontend</title><meta name="description" content="frontend is offline." /></head></html>'
            return web.Response(text=page, content_type="text/html")
        elif request.path.startswith("/blocked"):
            return web.Response(status=451, text="frontend")
        elif request.path.startswith("/error/"):
            # like redlib's error page, the status isn't one meaning that the content is missing
            page = (
                '<html><head><title>Error: Reddit blocked this request (403 Forbidden)</title></head><body><div id="error"><h1>Error</h1></div></body></html>'
            )
            return web.Response(status=403, text=page, content_type="text/html")
        elif request.path.startswith("/missing/"):
            return web.Response(status=404, text="frontend")
        elif request.path.startswith("/tarpit/"):
            # generated text instead of the frontend's page, without its marker
            page = "<html><head><title>Mostly harmless</title></head><body>Time is an illusion. Lunchtime doubly so.</body></html>"
            return web.Response(text=page, content_type="text/html")
        elif request.path.startswith("/botcheck/"):
            page = "<html><head><title>Making sure you&#39;re not a bot!</title></head><body>Anubis</body></html>"
            return web.Response(text=page, content_type="text/html")
        return web.Response(status=503 if request.path.startswith("/down") else 200, text="frontend")


# port of the federation tester served by the script, testenv.py configures it as the federation_status plugin's
FEDERATION_TESTER_PORT = 8492


class FederationTesterServer:
    """
    Serves the API of matrix-federation-tester for the federation_status plugin, which asks it about the bot's homeserver and about
    servers the bot or its homeserver doesn't reach. Reports every server as reachable, except those in unreachable
    """

    def __init__(self, port: int):
        self.port: int = port
        # server names the plugin asked about
        self.asked: list[str] = []
        self.unreachable: set[str] = set()
        self.runner: web.AppRunner | None = None

    async def start(self):
        app = web.Application()
        app.router.add_get("/api/report", self.report)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.port).start()

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    async def report(self, request: web.Request) -> web.Response:
        server_name = request.query.get("server_name", "")
        self.asked.append(server_name)
        if server_name in self.unreachable:
            reports = {f"203.0.113.1:{server_name.rpartition(':')[2]}": {"Errors": ["dial tcp: connection refused"]}}
            return web.json_response({"FederationOK": False, "ConnectionReports": reports})
        return web.json_response({"FederationOK": True, "ConnectionReports": {}})


async def as_awaitable(value: bool) -> bool:
    return value


# the chat effects of Element the dates plugin celebrates birthday persons with, by message type
CHAT_EFFECTS = {
    "nic.custom.confetti": "🎉",
    "nic.custom.fireworks": "🎆",
    "io.element.effect.rainfall": "🌧️",
    "io.element.effect.snowfall": "❄️",
    "io.element.effects.space_invaders": "👾",
    "io.element.effect.hearts": "💝",
}


def effects_sent(events: list) -> list[tuple[str, str]]:
    """
    :return: the message type and body of the chat effects among events
    """

    return [(e.source["content"].get("msgtype"), e.source["content"].get("body")) for e in events if isinstance(e, RoomMessageUnknown)]


async def wait_for(predicate: Callable[[], Awaitable[bool]], wait: float = 20) -> bool:
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if await predicate():
            return True
        await asyncio.sleep(0.5)
    return False


@contextlib.asynccontextmanager
async def admin_session(args, as_bot: bool = False):
    """
    A session logged in as the admin of hs1, logged out again afterwards
    :param as_bot: logged in as the bot instead, through the admin API, without a device of its own: reads what only the bot
                   may read, e.g. its account data and its key backup
    :return: the session and the headers authenticating its requests
    """

    async with ClientSession() as session:
        async with session.post(
            f"{args.hs1}/_matrix/client/v3/login",
            json={"type": "m.login.password", "identifier": {"type": "m.id.user", "user": ADMIN}, "password": ADMIN},
        ) as response:
            token: str | None = (await response.json()).get("access_token")
        if not token:
            raise RuntimeError(f"Could not log in as {ADMIN} on {args.hs1}: set up the test environment again with tests/testenv.py setup")
        admin: dict[str, str] = {"Authorization": f"Bearer {token}"}
        # Synapse gives the bot's session a device, which logging out keeps: it's deleted instead, as the bot replaces its
        # secret storage only if it's the account's only session
        bot_device: str | None = None
        try:
            if not as_bot:
                yield session, admin
            else:
                async with session.post(f"{args.hs1}/_synapse/admin/v1/users/{quote(args.bot, safe='')}/login", json={}, headers=admin) as response:
                    response.raise_for_status()
                    headers: dict[str, str] = {"Authorization": f"Bearer {(await response.json())['access_token']}"}
                async with session.get(f"{args.hs1}/_matrix/client/v3/account/whoami", headers=headers) as response:
                    bot_device = (await response.json()).get("device_id")
                yield session, headers
        finally:
            if bot_device:
                async with session.delete(f"{args.hs1}/_synapse/admin/v2/users/{quote(args.bot, safe='')}/devices/{quote(bot_device, safe='')}", headers=admin):
                    pass
            async with session.post(f"{args.hs1}/_matrix/client/v3/logout", json={}, headers=admin):
                pass


async def message_rate_limit(args, limited: bool):
    """
    Give the bot a rate limit for messages, or remove it again. Synapse's default is 10 at once, then one every 5 seconds,
    but the admin API only takes whole messages per second: 10 at once, then one a second
    """

    async with admin_session(args) as (session, headers):
        url: str = f"{args.hs1}/_synapse/admin/v1/users/{quote(args.bot, safe='')}/override_ratelimit"
        if limited:
            async with session.post(url, json={"messages_per_second": 1, "burst_count": 8}, headers=headers) as response:
                response.raise_for_status()
        else:
            async with session.delete(url, headers=headers) as response:
                response.raise_for_status()


class BotReader:
    """
    Reads what only the bot may read, e.g. its account data and its key backup, as a client restoring the bot with its
    recovery key from its store would. Logged in as the bot through the admin API, without a device of its own
    """

    def __init__(self, args, session: ClientSession, headers: dict[str, str]):
        self.args = args
        self.session = session
        self.headers = headers

    async def get(self, path: str) -> dict | None:
        async with self.session.get(f"{self.args.hs1}/_matrix/client/v3{path}", headers=self.headers) as response:
            return await response.json() if response.status == 200 else None

    async def account_data(self, event_type: str) -> dict:
        return await self.get(f"/user/{quote(self.args.bot, safe='')}/account_data/{quote(event_type, safe='')}") or {}

    def recovery_key(self) -> bytes:
        # encrypted if the environment has been set up with --store-passphrase
        passphrase: str | None = testenv.Environment.load(self.args.testenv).bot_config()["storage"].get("store_passphrase")
        key: str | None = smith_matrix.read_secret(os.path.join(self.args.bot_store, "recovery_key"), passphrase)
        if key is None:
            raise ValueError("no recovery key")
        return decode_recovery_key(key)

    async def secret(self, name: str) -> str | None:
        """A secret of the bot's secret storage, decrypted with its recovery key"""

        key_id: str | None = (await self.account_data("m.secret_storage.default_key")).get("key")
        encrypted: dict | None = (await self.account_data(name)).get("encrypted", {}).get(key_id)
        return decrypt_secret(self.recovery_key(), name, encrypted) if encrypted else None

    async def secret_storage_problems(self, master_key: str | None) -> list[str]:
        """
        :param master_key: the bot's public master key, as others see it
        :return: what's missing or wrong in the bot's secret storage and key backup, empty if its keys can be recovered
        """

        try:
            key: bytes = self.recovery_key()
        except (OSError, ValueError) as err:
            return [f"no recovery key in {self.args.bot_store}: {err!r}"]
        key_id: str | None = (await self.account_data("m.secret_storage.default_key")).get("key")
        if not key_id or not matches_description(key, await self.account_data(f"m.secret_storage.key.{key_id}")):
            return [f"the recovery key doesn't match the default secret storage key {key_id}"]

        problems: list[str] = [f"m.cross_signing.{usage} missing" for usage in KEY_USAGES if not await self.secret(f"m.cross_signing.{usage}")]
        master_seed: str | None = await self.secret("m.cross_signing.master")
        if master_seed and SigningKey(decode_base64(master_seed)).public_key != master_key:
            problems.append("m.cross_signing.master isn't the bot's master key")
        backup_key: str | None = await self.secret("m.megolm_backup.v1")
        version: dict = await self.get("/room_keys/version") or {}
        auth_data: dict = version.get("auth_data", {})
        if not backup_key or backup_public_key(backup_key) != auth_data.get("public_key"):
            problems.append(f"m.megolm_backup.v1 doesn't match the backup {version.get('version')}")
        signature: str | None = auth_data.get("signatures", {}).get(self.args.bot, {}).get(f"ed25519:{master_key}")
        if not master_key or not verify_signature(master_key, auth_data, signature):
            problems.append(f"the backup {version.get('version')} isn't signed by the bot's master key")
        return problems

    async def backed_up_session(self, room_id: str, session_id: str) -> dict | None:
        """:return: a room key in the bot's key backup, decrypted with the backup key, None if it isn't there"""

        backup_key: str | None = await self.secret("m.megolm_backup.v1")
        version: str | None = (await self.get("/room_keys/version") or {}).get("version")
        if not backup_key or not version:
            return None
        backed_up: dict | None = await self.get(f"/room_keys/keys/{quote(room_id, safe='')}/{quote(session_id, safe='')}?version={version}")
        return decrypt_session(backup_key, backed_up["session_data"]) if backed_up else None


def read(path: str) -> str:
    with open(path) as f:
        return f.read()


def check_log(check: "Check", name: str, found: list[str]) -> None:
    """
    :param found: the unexpected entries of a bot's log, all of them are printed
    """

    check(name, not found, f"{len(found)}: {found[0]}" if found else "")
    for entry in found:
        print(f"  unexpected: {entry}", flush=True)


def check_login_log(check: "Check", login: str, environment: testenv.Environment, folder: str, expected: list[Expected]) -> None:
    """Checks what a further bot instance logged in all of its starts, once it's stopped. They're kept in its folder"""

    logged: list[str] = []
    outputs: list[str] = environment.extra_bot_outputs.get(folder, [])
    with open(environment.extra_bot_file(folder, ALL_STARTS), "w") as f:
        f.write("\n".join(outputs))
    for output in outputs:
        found: list[str] = entries(output)
        # until it's invited to a room of this run, the bot is only in those of earlier ones
        invited: int = next((i for i, entry in enumerate(found) if entry.startswith("core.callbacks [INFO] Got invite to ")), len(found))
        if any("Logged in as a new device" in entry for entry in found[:invited]):
            found[:invited] = [entry for entry in found[:invited] if not re.fullmatch(OLD_MESSAGE, entry)]
        logged += found
    check_log(check, f"{login}: no unexpected errors or warnings in the bot's log", unexpected(logged, expected))


class BotOutput:
    """The output of a further bot instance, read as it grows"""

    def __init__(self, environment: testenv.Environment, folder: str):
        self.path: str = environment.extra_bot_output(folder)

    def text(self) -> str:
        try:
            with open(self.path) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def tail(self, lines: int = 6) -> str:
        return " ⏎ ".join(self.text().strip().splitlines()[-lines:])

    async def wait(self, pattern: str, after: int = 0, wait: float = 60) -> re.Match | None:
        """
        Wait for a line matching pattern
        :param after: only in the output after this many characters
        """

        deadline = time.monotonic() + wait
        while True:
            found = re.search(pattern, self.text()[after:], re.M)
            if found or time.monotonic() > deadline:
                return found
            await asyncio.sleep(0.5)


def request_status(url: str, method: str = "GET") -> int | None:
    """:return: the HTTP status of the response, None if there's no connection"""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=10) as response:
            return response.status
    except urllib.error.HTTPError as err:
        return err.code
    except OSError:
        return None


async def oauth_login(check: "Check", environment: testenv.Environment, alice: "User", p: str, stamp: str, method: str):
    """
    Checks of a bot logging in to hs3 with a device code (MSC4341) or a browser (MSC2964): denied, approved, restored after a
    restart, refreshing its access token, logging in again as the same device after its session ended, registering again,
    after matrix.login changed
    :param method: matrix.login, `device_code` or `browser`
    """

    browser: bool = method == "browser"
    login: str = "browser login" if browser else "device code login"
    account: str = testenv.BROWSER_BOT if browser else testenv.OAUTH_BOT
    folder: str = testenv.BROWSER_BOT_DIR if browser else testenv.OAUTH_BOT_DIR
    bot: str = f"@{account}:{environment.server_name(3)}"
    matrix: dict = {"user_id": bot, "homeserver_url": environment.client_url(3), "device_name": f"nio-smith-{method}"}
    output = BotOutput(environment, folder)
    alice.bots.add(bot)
    code_line: str = rf"Log in the bot as {re.escape(bot)}: open (\S+) in a browser, log in as {re.escape(bot)} and enter the code (\w+)"
    address_line: str = rf"Log in the bot as {re.escape(bot)}: open (\S+) in a browser and log in as {re.escape(bot)}, within"
    login_line: str = address_line if browser else code_line
    # the codes the bot got from the browser, which it mustn't log
    secrets: list[str] = []
    logged_in: str = rf"Logged in as {re.escape(bot)}$"
    session_file: str = environment.extra_bot_file(folder, "store", "rust", "session.json")

    async def echo(name: str, room: str, words: str):
        events = await alice.ask(room, f"{p}echo {words}", wait=FEDERATION_WAIT, until=lambda events: words in text(events))
        check(name, bool(re.search(rf"^{re.escape(words)}$", text(events), re.M)), text(events))

    async def log_in(approve: bool = True, after: int = 0, wait: float = 240, user: str = account, by_browser: bool = browser) -> str | None:
        """:return: the URL the bot logged, after approving or denying the login there"""
        found = await output.wait(address_line if by_browser else code_line, after=after, wait=wait)
        if not found:
            return None
        if by_browser:
            address: str = await asyncio.to_thread(environment.answer_browser_login, found.group(1), user, not approve)
            secrets.extend(re.findall(r"[?&]code=([^&]+)", address))
            if approve and user == account and not refusals:
                refusals.update(await asyncio.to_thread(refused_requests, address))
            answers.append(await asyncio.to_thread(request_status, address))
            ports.append(urlsplit(address).port)
        else:
            await asyncio.to_thread(environment.approve_device_login, found.group(2), not approve, user)
        return found.group(1)

    async def start(new_store: bool = False):
        """Start the bot, keeping its output so far, which the start overwrites"""
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        outputs.append(output.text())
        await asyncio.to_thread(environment.start_extra_bot, folder, new_store)

    # the bot's output of its earlier starts
    outputs: list[str] = []
    # of the login with a browser: how the bot answered requests which aren't the login's, the answers to the login's, the ports
    refusals: dict[str, int | None] = {}
    answers: list[int | None] = []
    ports: list[int | None] = []

    def refused_requests(address: str) -> dict[str, int | None]:
        parts = urlsplit(address)
        base: str = f"http://{parts.netloc}"
        return {
            "no state": request_status(f"{base}/?code=1"),
            "wrong state": request_status(f"{base}/?code=1&state=wrong"),
            "two states": request_status(f"{address}&state=wrong"),
            "other path": request_status(f"{base}/favicon.ico?{parts.query}"),
            "POST": request_status(address, "POST"),
            "other address": request_status(f"http://127.0.0.2:{parts.port}/?{parts.query}"),
        }

    try:
        # sessions of earlier runs end, so the bot is the account's only session
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        await asyncio.to_thread(environment.register_mas_user, account)
        await asyncio.to_thread(environment.end_oauth_bot_sessions, account)
        environment.configure_extra_bot(folder, login=method, **matrix)

        # denied
        await start(new_store=True)
        url: str | None = await log_in(approve=False)
        expected_url: str = f"{environment.mas_url}/authorize?" if browser else f"{environment.mas_url}/link"
        check(f"{login}: bot logs the URL{'' if browser else ' and the code'}", (url or "").startswith(expected_url), output.tail())
        denied = await output.wait(r"The login of the bot as .* has been denied", wait=30)
        stopped: bool = await wait_for(lambda: as_awaitable(not environment.extra_bot_running(folder)), wait=30)
        check(f"{login} denied: bot stops", bool(denied) and stopped, output.tail())

        # approved by another account, as the browser was logged in with it: the bot logs out again and stops
        await asyncio.to_thread(environment.register_mas_user, testenv.WRONG_ACCOUNT)
        await start(new_store=True)
        await log_in(user=testenv.WRONG_ACCOUNT)
        wrong = await output.wait(rf"approved as @{testenv.WRONG_ACCOUNT}:\S+ not as {re.escape(bot)}", wait=30)
        stopped = await wait_for(lambda: as_awaitable(not environment.extra_bot_running(folder)), wait=30)
        check(f"{login} by another account: bot stops without a session", bool(wrong) and stopped and not os.path.exists(session_file), output.tail())

        # approved, as a new device, uploading cross-signing keys without a password. Replacing those of an earlier run needs
        # the admin's approval (MSC4312), unless the last replacement was less than 10 minutes ago
        await start()
        await log_in()
        approval_needed = await output.wait(rf"{logged_in}|needs an admin's approval", wait=120)
        if approval_needed and "approval" in approval_needed.group(0):
            await asyncio.to_thread(environment.allow_cross_signing_reset, account)
        ok = await output.wait(logged_in, wait=120)
        device = re.search(r"Logged in as a new device (\S+)", output.text())
        check(f"{login}: bot logs in once approved", bool(ok) and bool(device), output.tail())
        if browser:
            expected: dict[str, int | None] = {"no state": 400, "wrong state": 400, "two states": 400, "other path": 404, "POST": 405, "other address": None}
            check(f"{login}: other requests refused while it's waiting", refusals == expected, str(refusals))
            check(f"{login}: browser gets an answer", answers == [200] * 3, str(answers))
            closed: bool = await asyncio.to_thread(request_status, f"http://127.0.0.1:{ports[-1]}/") is None
            check(f"{login}: port closed afterwards", closed, str(ports))
        check(f"{login}: bot names its device", "Could not rename the bot's device" not in output.text(), output.tail())
        unsigned: list[str] | None = await alice.unsigned_devices(bot)
        check(f"{login}: bot's device is cross-signed", unsigned == [], str(unsigned))
        room: str = await alice.create_room(f"{login} {stamp}", [bot])
        await wait_for(lambda: alice.is_member(room, bot, "join"), wait=MEMBERSHIP_WAIT)
        await echo(f"{login}: bot answers", room, "So long, and thanks for all the fish")

        # restarted: the session is restored, without a new login
        await start()
        ok = await output.wait(logged_in, wait=60)
        check(f"{login}: session restored after a restart", bool(ok) and not re.search(login_line, output.text()), output.tail())
        await echo(f"{login}: bot answers after a restart", room, "Don't panic")

        # the access token expires: the bot refreshes it and saves the session
        saved: float = os.path.getmtime(session_file)
        await asyncio.sleep(testenv.MAS_ACCESS_TOKEN_TTL + 10)
        await echo(f"{login}: bot answers after its access token expired", room, "Mostly harmless")
        check(f"{login}: refreshed access token saved", os.path.getmtime(session_file) > saved, session_file)

        # the session ends, e.g. revoked by an admin: the bot logs in again as the same device, keeping its keys
        after: int = len(output.text())
        await asyncio.to_thread(environment.end_oauth_bot_sessions, account)
        url = await log_in(after=after)
        again = await output.wait(r"logging in again as (\S+):", after=after, wait=10)
        ok = await output.wait(logged_in, after=after, wait=120)
        same: bool = bool(again and device and again.group(1) == device.group(1))
        check(f"{login}: bot logs in again as the same device after its session ended", bool(url and ok) and same, output.tail())

        # logging out deleted the device with its keys on the homeserver: the bot uploads them again, cross-signed
        async def device_restored() -> bool:
            unsigned: list[str] | None = await alice.unsigned_devices(bot)
            return unsigned == [] and device is not None and await alice.has_device(bot, device.group(1))

        restored: bool = await wait_for(device_restored, wait=FEDERATION_WAIT)
        check(f"{login}: bot's device keys restored after logging in again", restored, output.tail())
        if device:
            alice.readd_device(bot, device.group(1))
        await echo(f"{login}: bot answers after logging in again", room, "Share and enjoy")

        # matrix.login changed: the client registered for device codes can't log in with a browser, so the bot registers again and
        # logs in as the same device. The one registered for the login with a browser can do both, so the session goes on
        other: str = "device_code" if browser else "browser"
        environment.configure_extra_bot(folder, login=other, **matrix)
        await start()
        if browser:
            ok = await output.wait(logged_in, wait=60)
            check("switching from the browser to device codes: session goes on", bool(ok) and not re.search(code_line, output.text()), output.tail())
        else:
            url = await log_in(by_browser=True)
            ok = await output.wait(logged_in, wait=60)
            again = re.search(r"can't go on with matrix.login: browser, logging in again as (\S+)", output.text())
            same = bool(again and device and again.group(1) == device.group(1))
            check("switching from device codes to the browser: bot logs in as the same device", bool(url and ok) and same, output.tail())
        await echo(f"{login}: bot answers after switching to {other}", room, "Resistance is useless")
        # and back
        environment.configure_extra_bot(folder, login=method, **matrix)
        await start()
        ok = await output.wait(logged_in, wait=60)
        check(f"{login}: session goes on after switching to {other} and back", bool(ok) and not re.search(login_line, output.text()), output.tail())

        # the OAuth 2.0 server doesn't know the bot's client anymore, e.g. as it was set up again: the bot registers again
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        client_file: str = environment.extra_bot_file(folder, "store", "rust", "oauth_client.json")
        with open(client_file) as f:
            clients: dict = json.load(f)

        def new_store(files: dict[str, dict]):
            shutil.rmtree(environment.extra_bot_file(folder, "store"))
            os.makedirs(os.path.dirname(client_file))
            for path, content in files.items():
                with open(path, "w") as f:
                    json.dump(content, f)

        unknown: dict | str = {"client_id": UNKNOWN_CLIENT, "browser": True} if browser else UNKNOWN_CLIENT
        new_store({client_file: dict.fromkeys(clients, unknown)})
        await start()
        url = await log_in(wait=30)
        device = await output.wait(r"Logged in as a new device (\S+)", wait=60)
        with open(client_file) as f:
            registered: str = f.read()
        check(f"{login}: bot registers again if the server doesn't know it", bool(url and device) and UNKNOWN_CLIENT not in registered, output.tail())

        # matrix.login changed from password: a session as from a password login is planted, which hs3 doesn't offer. It has a
        # new store, as the keys of a device can't be planted
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        planted: dict = await asyncio.to_thread(environment.oauth_bot_password_session, account, f"PW{int(time.time())}")
        new_store({session_file: planted})
        await start()
        url = await log_in()
        switched = re.search(rf"can't go on with matrix.login: {method}, logging in again as {planted['device_id']}", output.text())
        ok = await output.wait(rf"Logged in as {planted['device_id']}$", wait=60)
        check(f"switching from a password to the {login}: bot logs in as the same device", bool(url and switched and ok), output.tail())

        everything: str = "\n".join([*outputs, output.text()])
        check(f"{login}: no code from the browser in the bot's output", bool(secrets) and not any(s in everything for s in secrets), str(len(secrets)))
    finally:
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        alice.bots.discard(bot)
    check_login_log(check, login, environment, folder, EXPECTED_IN_OAUTH_LOGIN)


async def create_password_bot(args) -> None:
    """Create the account of the bot of password_login() on hs1, or keep it, with its password"""

    async with admin_session(args) as (session, headers):
        user_id: str = f"@{testenv.PASSWORD_BOT}:{args.hs1_name}"
        async with session.put(
            f"{args.hs1}/_synapse/admin/v2/users/{quote(user_id, safe='')}", json={"password": testenv.PASSWORD_BOT, "logout_devices": True}, headers=headers
        ) as response:
            response.raise_for_status()


async def delete_device(args, user_id: str, device_id: str) -> None:
    """Delete a device on hs1 as an admin, which ends its session"""

    async with admin_session(args) as (session, headers):
        url: str = f"{args.hs1}/_synapse/admin/v2/users/{quote(user_id, safe='')}/devices/{quote(device_id, safe='')}"
        async with session.delete(url, headers=headers) as response:
            response.raise_for_status()


async def password_login(check: "Check", environment: testenv.Environment, alice: "User", args, stamp: str):
    """
    Checks of a bot logging in to hs1 with its password: as a new device, restored after a restart, again as the same device
    after its session ended and after matrix.login changed from OAuth 2.0, and refused by a homeserver without OAuth 2.0 if
    it's to log in with a device code
    """

    folder: str = testenv.PASSWORD_BOT_DIR
    bot: str = f"@{testenv.PASSWORD_BOT}:{args.hs1_name}"
    output = BotOutput(environment, folder)
    logged_in: str = rf"Logged in as {re.escape(bot)}$"
    session_file: str = environment.extra_bot_file(folder, "store", "rust", "session.json")
    matrix: dict = {"user_id": bot, "homeserver_url": args.hs1, "device_name": "nio-smith-password", "user_password": testenv.PASSWORD_BOT}
    alice.bots.add(bot)

    async def answers(name: str, words: str):
        events = await alice.ask(room, f"{args.prefix}echo {words}", wait=15, until=lambda events: words in text(events))
        check(f"password login: bot answers{name}", bool(re.search(rf"^{re.escape(words)}$", text(events), re.M)), text(events))

    async def keys_restored(device: str) -> bool:
        async def restored() -> bool:
            return await alice.unsigned_devices(bot) == [] and await alice.has_device(bot, device)

        return await wait_for(restored, wait=FEDERATION_WAIT)

    try:
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        await create_password_bot(args)

        environment.configure_extra_bot(folder, login="device_code", **matrix)
        await asyncio.to_thread(environment.start_extra_bot, folder, True)
        refused = await output.wait(r"doesn't offer logging in with a device code", wait=30)
        stopped: bool = await wait_for(lambda: as_awaitable(not environment.extra_bot_running(folder)), wait=30)
        check("device code login on a homeserver without OAuth 2.0: bot stops", bool(refused) and stopped, output.tail())

        environment.configure_extra_bot(folder, login="password", **matrix)
        await asyncio.to_thread(environment.start_extra_bot, folder, True)
        ok = await output.wait(logged_in, wait=60)
        found = re.search(r"Logged in as a new device (\S+)", output.text())
        check("password login: bot logs in as a new device", bool(ok and found), output.tail())
        if not found:
            return
        device: str = found.group(1)
        check("password login: bot's device is cross-signed", await keys_restored(device), device)
        room: str = await alice.create_room(f"password login {stamp}", [bot])
        await wait_for(lambda: alice.is_member(room, bot, "join"), wait=MEMBERSHIP_WAIT)
        await answers("", "I'd far rather be happy than right any day")

        await asyncio.to_thread(environment.start_extra_bot, folder)
        ok = await output.wait(logged_in, wait=60)
        check("password login: session restored after a restart", bool(ok) and "new device" not in output.text(), output.tail())
        await answers(" after a restart", "Time is an illusion")

        # the bot's sync only sees the encrypted event, and mustn't store what's in it as the room's latest one. In a room of
        # its own, so that it stays the latest one
        nested: list = []
        for _ in range(ODD_EVENT_DEPTH):
            nested = [nested]
        odd: str = await alice.create_room(f"password login nested {stamp}", [bot])
        await wait_for(lambda: alice.is_member(odd, bot, "join"), wait=MEMBERSHIP_WAIT)
        # the bot has the keys of the room
        ready = await alice.ask(odd, f"{args.prefix}echo ready", wait=15, until=lambda events: "ready" in text(events))
        sent: str = await alice.send(odd, "", content={"msgtype": "m.text", "body": "nested", "x": nested})
        await answers(" after a deeply nested encrypted message", "So long, and thanks for all the fish")
        await asyncio.sleep(5)
        await asyncio.to_thread(environment.start_extra_bot, folder)
        ok = await output.wait(logged_in, wait=60)
        check("password login: bot starts again after a deeply nested encrypted message", bool(ok and sent) and "ready" in text(ready), output.tail())

        after: int = len(output.text())
        await delete_device(args, bot, device)
        again = await output.wait(r"logging in again as (\S+):", after=after, wait=60)
        ok = await output.wait(logged_in, after=after, wait=60)
        check("password login: bot logs in again as the same device after its session ended", bool(again and ok) and again.group(1) == device, output.tail())
        check("password login: bot's device keys restored after logging in again", await keys_restored(device), output.tail())
        alice.readd_device(bot, device)
        await answers(" after logging in again", "Lunchtime doubly so")

        # the session ends while the bot is stopped: it sets up its encryption after logging in again, so it accepts
        # verification requests
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        await delete_device(args, bot, device)
        await asyncio.to_thread(environment.start_extra_bot, folder)
        again = await output.wait(r"logging in again as (\S+):", wait=60)
        ok = await output.wait(logged_in, after=again.end() if again else 0, wait=60)
        check("password login: bot logs in again after its session ended while it was stopped", bool(again and ok) and again.group(1) == device, output.tail())
        alice.readd_device(bot, device)
        request: dict = {
            "msgtype": "m.key.verification.request",
            "body": "alice is requesting to verify your key, but your client does not support in-chat key verification.",
            "to": bot,
            "from_device": alice.client.device_id,
            "methods": ["m.sas.v1"],
        }
        await alice.send(room, "", content=request)
        requested = await output.wait(rf"{re.escape(alice.user_id)} requested verification in {re.escape(room)}", wait=15)
        check("password login: bot accepts verification requests afterwards", bool(requested), output.tail())

        # a session as from OAuth 2.0 is planted: no homeserver of the environment has both logins
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        with open(session_file) as f:
            saved: dict = json.load(f)
        with open(session_file, "w") as f:
            json.dump({"auth": "oauth", "session": {**saved, "refresh_token": None, "client_id": "planted"}}, f)
        await asyncio.to_thread(environment.start_extra_bot, folder)
        ok = await output.wait(logged_in, wait=60)
        switched = re.search(rf"can't go on with matrix.login: password, logging in again as {re.escape(device)}", output.text())
        with open(session_file) as f:
            saved = json.load(f)
        check("switching to the password login: bot logs in as the same device", bool(ok and switched) and saved.get("device_id") == device, output.tail())
        await answers(" after switching to it", "The answer is forty-two")
    finally:
        await asyncio.to_thread(environment.stop_extra_bot, folder)
        alice.bots.discard(bot)
    check_login_log(check, "password login", environment, folder, EXPECTED_IN_PASSWORD_LOGIN)


async def removed_matrix_nio(check: "Check", environment: testenv.Environment):
    """
    Checks of what 1.0.0 does since matrix-nio is gone: the bot of the environment runs with a leftover matrix.backend: nio,
    as a bot moved by v0.3 may have it, and a bot which skipped v0.3 is refused. That one is started with a copy of the bot's
    configuration in a folder of its own, with a matrix-nio store it hasn't moved from, so it stops before logging in
    """

    warning: str = "matrix.backend: nio is ignored, as the bot always runs on matrix-rust-sdk"
    with open(environment.bot_output) as f:
        check("matrix.backend: nio ignored", warning in f.read(), warning)

    folder: str = os.path.join(environment.dir, NIO_CHECK_DIR)
    shutil.rmtree(folder, ignore_errors=True)
    os.makedirs(os.path.join(folder, "store"))
    config: dict = environment.bot_config()
    # without matrix.device_id: the start-up check then looks for any store of matrix-nio
    config["matrix"].pop("device_id", None)
    config["storage"]["store_filepath"] = "./store"
    with open(os.path.join(folder, "config.yaml"), "w") as f:
        yaml.safe_dump(config, f)
    # an empty file is enough: the bot only looks for matrix-nio's database, it doesn't open it
    open(os.path.join(folder, "store", f"{config['matrix']['user_id']}_{NIO_CHECK_DEVICE}.db"), "w").close()
    name: str = "unmigrated matrix-nio store refused"
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [*testenv.BOT_COMMAND, "config.yaml"],
            cwd=folder,
            capture_output=True,
            text=True,
            timeout=60,
            env=testenv.bot_environment(),
        )
    except subprocess.TimeoutExpired:
        check(name, False, "the bot didn't stop within 60s")
        return
    output: str = result.stdout + result.stderr
    expected: str = f"Found the matrix-nio store of device {NIO_CHECK_DEVICE} in ./store, which the bot hasn't moved to matrix-rust-sdk from"
    check(name, result.returncode != 0 and expected in output and "Logged in as" not in output, output.strip()[-400:])
    refusal = Expected(rf"__main__ \[CRITICAL\] {re.escape(expected)}[^\n]*")
    check_log(check, f"{name}: no other errors or warnings", unexpected(entries(output), [*EXPECTED_AT_START[:2], refusal]))


async def logins(check: "Check", environment: testenv.Environment, alice: "User", args, stamp: str):
    """The checks of all logins, at the same time, each with a bot instance and an account of its own"""

    checks: list = [password_login(check, environment, alice, args, stamp)]
    if environment.oauth:
        checks += [oauth_login(check, environment, alice, args.prefix, stamp, method) for method in ("device_code", "browser")]
    else:
        print("Skipping the checks of the OAuth 2.0 logins: the test environment has no OAuth 2.0 part (hs3 with MAS), see docs/TESTING.md")
    await asyncio.gather(*checks)


async def changed_identity(check: "Check", alice: "User", carol: "User", room: str, direct_chat: str, output: str, p: str):
    """
    Checks of emoji verification, and of a verified user whose identity changes (MSC4153)
    :param room: an encrypted room with alice, carol and the bot
    :param direct_chat: carol's direct chat with the bot
    :param output: the bot's output
    """

    def log() -> str:
        with open(output) as f:
            return f.read()

    async def verify(name: str) -> None:
        start: int = len(carol.received)
        ok, names, problem = await verify_bot(carol, direct_chat)
        check(name, ok, problem or ", ".join(names))

        def posted() -> str:
            return text([event for r, event in carol.received[start:] if r == direct_chat])

        async def complete() -> bool:
            return all(emoji in posted() for emoji in names)

        await wait_for(complete, wait=10)
        check(f"{name}: same emoji", bool(names) and all(emoji in posted() for emoji in names), f"{names} ‖ {posted()}")

    async def answers(user: "User", room_id: str, word: str, wait: float = 15) -> str:
        return text(await user.ask(room_id, f"{p}echo {word}", wait=wait))

    await verify("emoji verification")
    reply: str = await answers(carol, direct_chat, "Leeloo")
    check("verified user answered", "Leeloo" in reply, reply)

    before: int = len(log())
    await carol.reset_identity()
    # the bot learns about the new identity with the next sync, or while sending
    await asyncio.sleep(3)
    # messages of a session shared before are still from the verified identity, only new sessions could be someone else's
    carol.client.invalidate_outbound_session(direct_chat)
    reply = await answers(carol, direct_chat, "Zorg", wait=NO_REPLY_WAIT)
    check("verified user whose identity has changed ignored", not reply, reply)
    logged: str = log()[before:]
    check("changed identity logged", bool(re.search(rf"\[WARNING\].*identity of {re.escape(carol.user_id)}.*has changed", logged)), logged[-400:])
    reply = await answers(alice, room, "Korben")
    check("changed identity: others in the room are still answered", "Korben" in reply, reply)
    reply = await answers(carol, room, "Zorg", wait=NO_REPLY_WAIT)
    check("changed identity ignored in other rooms too", not reply, reply)

    await verify("emoji verification after the identity has changed")
    reply = await answers(carol, direct_chat, "Multipass")
    check("user answered after verifying again", "Multipass" in reply, reply)


async def run_identity(args) -> bool:
    """Only the checks of changed identities, with the bot of the environment"""

    check = Check()
    alice, carol = (User(name, f"@{name}:{args.hs1_name}", args.hs1, args.bot, args.store_dir) for name in ("alice", "carol"))
    try:
        for user in (alice, carol):
            await user.start(user.name)
        room = await alice.create_room("identities", [carol.user_id, args.bot])
        await carol.join(room)
        direct_chat = await carol.create_room("", [args.bot], is_direct=True)
        for user, room_id in ((alice, room), (carol, direct_chat)):
            await wait_for(functools.partial(user.is_member, room_id, args.bot, "join"), wait=MEMBERSHIP_WAIT)
        await changed_identity(check, alice, carol, room, direct_chat, testenv.Environment.load(args.testenv).bot_output, args.prefix)
    finally:
        for user in (alice, carol):
            await user.stop()
    return check.summary()


async def run_logins(args) -> bool:
    """Only the checks of the logins, without the bot of the environment"""

    check = Check()
    alice = User("alice", f"@alice:{args.hs1_name}", args.hs1, args.bot, args.store_dir)
    await alice.start("alice")
    try:
        await logins(check, testenv.Environment.load(args.testenv), alice, args, time.strftime("%H:%M:%S"))
    finally:
        await alice.stop()
    return check.summary()


async def run(args) -> bool:
    check = Check()
    p = args.prefix
    bot = args.bot
    alice = User("alice", f"@alice:{args.hs1_name}", args.hs1, bot, args.store_dir)
    carol = User("carol", f"@carol:{args.hs1_name}", args.hs1, bot, args.store_dir)
    bob = User("bob", f"@bob:{args.hs2_name}", args.hs2, bot, args.store_dir)
    # another device of alice, which isn't cross-signed. Started after alice's, so that her keys exist already
    alice_unsigned = User("alice-unsigned", alice.user_id, args.hs1, bot, args.store_dir, cross_signed=False)
    users = (alice, bob, carol, alice_unsigned)
    environment = testenv.Environment.load(args.testenv)
    config: dict = environment.bot_config()
    key_backup: bool = config["matrix"].get("key_backup", True) is not False
    feed_server = FeedServer()
    await feed_server.start()
    forgejo_server = ForgejoServer()
    await forgejo_server.start()
    status_server = StatusPageServer(args.uptimerobot_port)
    await status_server.start()
    frontend_server = FrontendServer(args.frontends_port)
    await frontend_server.start()
    federation_tester = FederationTesterServer(args.federation_tester_port)
    await federation_tester.start()
    run_start_ms = int(time.time() * 1000)
    log_start: int = len(read(environment.bot_output))
    for user in users:
        await user.start(user.name.split("-")[0])

    async def expect(name: str, user: User, room: str, command: str, pattern: str, wait: float = 15, count: int = 1) -> list:
        events = await user.ask(room, f"{p}{command}", wait=wait, count=count, until=lambda events: bool(re.search(pattern, text(events), re.S)))
        check(name, bool(re.search(pattern, text(events), re.S)), text(events))
        return events

    exit_stack = contextlib.AsyncExitStack()
    try:
        # --- bot start: the bot sets up its cross-signing keys before logging "Logged in as"
        unsigned: dict[str, list[str] | None] = {user.name: await user.unsigned_devices(bot) for user in (alice, bob)}
        check("bot's devices are cross-signed", all(devices == [] for devices in unsigned.values()), str(unsigned))
        # the bot backs up its keys after setting up cross-signing (matrix.key_backup)
        bot_reader = BotReader(args, *await exit_stack.enter_async_context(admin_session(args, as_bot=True)))
        if key_backup:
            problems: list[str] = await bot_reader.secret_storage_problems(await alice.master_key(bot))
            check("bot's keys are in secret storage", not problems, "; ".join(problems))

        # --- invites and rooms
        stamp = time.strftime("%H:%M:%S")
        # rooms are of version 12 by default: alice as the creator must not be listed in the power levels
        main = await alice.create_room(f"main {stamp}", [bob.user_id, carol.user_id, bot], users_pl={bob.user_id: 50, bot: 50})
        await bob.join(main)
        await carol.join(main)
        check("invite by botmaster: bot joins", await wait_for(lambda: alice.is_member(main, bot, "join"), wait=MEMBERSHIP_WAIT))

        plain = await alice.create_room(f"plain {stamp}", [bot], encrypted=False)
        await wait_for(lambda: alice.is_member(plain, bot, "join"), wait=MEMBERSHIP_WAIT)
        reminders = await alice.create_room(f"reminders {stamp}", [bot])
        birthdays = await alice.create_room(f"birthdays {stamp}", [carol.user_id, bot])
        await carol.join(birthdays)
        feeds = await alice.create_room(f"feeds {stamp}", [bot])
        status = await alice.create_room(f"status {stamp}", [bot])
        previews = await alice.create_room(f"previews {stamp}", [bot])
        upgrade = await alice.create_room(f"upgrade {stamp}", [bob.user_id, bot], room_version="11")
        await bob.join(upgrade)

        group = await carol.create_room(f"carol group {stamp}", [bot])
        dm_carol = await carol.create_room("", [bot], is_direct=True)
        dm_bob = await bob.create_room("", [bot], is_direct=True)
        dm_multi = await carol.create_room("", [bot, alice.user_id], is_direct=True)
        dm_unsigned = await alice_unsigned.create_room("", [bot], is_direct=True)

        check("direct chat by non-botmaster: bot joins", await wait_for(lambda: carol.is_member(dm_carol, bot, "join"), wait=MEMBERSHIP_WAIT))
        check("direct chat from other server: bot joins", await wait_for(lambda: bob.is_member(dm_bob, bot, "join"), wait=MEMBERSHIP_WAIT))
        # the bot leaves at once or after re-checking the members 10s later
        ok = await wait_for(lambda: carol.is_member(dm_multi, bot, "leave"), wait=MEMBERSHIP_WAIT)
        check("direct chat with several invitees: bot doesn't stay", ok, await carol.membership(dm_multi, bot) or "")
        # others are invited later, when the bot has checked the members twice
        dm_grown = await carol.create_room("", [bot], is_direct=True)
        await wait_for(lambda: carol.is_member(dm_grown, bot, "join"), wait=MEMBERSHIP_WAIT)
        await asyncio.sleep(12)
        await carol.client.room_invite(dm_grown, bob.user_id)
        ok = await wait_for(lambda: carol.is_member(dm_grown, bot, "leave"), wait=MEMBERSHIP_WAIT)
        check("direct chat others are invited to later: bot leaves", ok, await carol.membership(dm_grown, bot) or "")

        # events matrix-rust-sdk can't handle, from somebody who isn't a botmaster. Numbers like 1.5 need an old room version
        dm_odd = await carol.create_room("", [bot], encrypted=False, is_direct=True, room_version="5")
        await wait_for(lambda: carol.is_member(dm_odd, bot, "join"), wait=MEMBERSHIP_WAIT)
        nested: list = []
        for _ in range(ODD_EVENT_DEPTH):
            nested = [nested]
        await carol.set_member(dm_odd, carol.user_id, "join", x=nested)
        # brings the nested content again, in the event's unsigned.prev_content
        fraction = await carol.set_member(dm_odd, carol.user_id, "join", x=1.5)
        await expect("bot survives a deeply nested event", carol, dm_odd, "echo still deep", r"^still deep$")
        await carol.client.room_redact(dm_odd, fraction)
        await expect("bot survives redacting a number with a fraction", carol, dm_odd, "echo still whole", r"^still whole$")
        odd_invites = await carol.create_room(f"odd invites {stamp}", [], encrypted=False)
        # the second one while the bot still has the first in its store, as it rejects an invite after 30s
        for reason in ("first", "second"):
            await carol.set_member(odd_invites, bot, "invite", is_direct="x", reason=reason)
            await asyncio.sleep(3)
        await expect("bot survives invites with a field of the wrong type", carol, dm_odd, "echo still invited", r"^still invited$")
        await wait_for(lambda: alice.is_member(reminders, bot, "join"), wait=MEMBERSHIP_WAIT)
        await wait_for(lambda: alice.is_member(feeds, bot, "join"), wait=MEMBERSHIP_WAIT)
        await wait_for(lambda: alice.is_member(status, bot, "join"), wait=MEMBERSHIP_WAIT)
        await wait_for(lambda: alice.is_member(previews, bot, "join"), wait=MEMBERSHIP_WAIT)
        await wait_for(lambda: alice.is_member(upgrade, bot, "join"), wait=MEMBERSHIP_WAIT)
        await wait_for(lambda: alice_unsigned.is_member(dm_unsigned, bot, "join"), wait=MEMBERSHIP_WAIT)

        # --- commands
        unsigned_start: int = len(alice_unsigned.received)
        await expect("echo in encrypted room", alice, main, "echo hello alice", r"hello alice")
        # the bot uploads the room key of alice's message to its key backup after the sync that brought it
        alice_session: str = alice.client.olm.outbound_group_sessions[main].id

        async def alice_key_backed_up() -> bool:
            backed_up: dict | None = await bot_reader.backed_up_session(main, alice_session)
            return bool(backed_up) and backed_up.get("sender_key") == alice.client.olm.account.identity_keys["curve25519"]

        if key_backup:
            check("room keys in key backup", await wait_for(alice_key_backed_up, wait=20), alice_session)
        else:
            check("room keys not in key backup when it's off", not await wait_for(alice_key_backed_up, wait=10), alice_session)
        # MSC4153: the bot doesn't share the room key with alice's device that isn't cross-signed
        ok = await wait_for(lambda: as_awaitable(any(r == main for r, _ in alice_unsigned.received[unsigned_start:])), wait=10)
        seen = [e for r, e in alice_unsigned.received[unsigned_start:] if r == main]
        ok = ok and all(isinstance(e, MegolmEvent) for e in seen)
        check("bot's messages unreadable on a device that isn't cross-signed", ok, text(seen))
        # MSC4147: the room key sent to alice's device carries the bot's cross-signed device keys
        device_keys: list[dict] = [payload["sender_device_keys"] for payload in alice.olm_payloads if "sender_device_keys" in payload]
        ok = any(keys.get("user_id") == bot and len(keys.get("signatures", {}).get(bot, {})) >= 2 for keys in device_keys)
        check("bot's encrypted to-device messages contain its device keys", ok, str([payload.get("type") for payload in alice.olm_payloads]))
        events = await alice_unsigned.ask(main, f"{p}echo unsigned", wait=NO_REPLY_WAIT)
        check("command from a device that isn't cross-signed ignored in encrypted room", not events, text(events))
        events = await alice.ask(main, f"{p}echo plaintext", wait=NO_REPLY_WAIT, encrypt=False)
        check("unencrypted command in encrypted room ignored", not events, text(events))
        await expect("echo in encrypted room from other server", bob, main, "echo hello bob", r"hello bob", wait=FEDERATION_WAIT)
        await expect("echo in unencrypted room", alice, plain, "echo plain", r"plain")
        events = await alice.ask(plain, f"{p}echo @room, I am the Gatekeeper")
        echoed = [e for e in events if isinstance(e, RoomMessageNotice)]
        ok = bool(echoed) and echoed[0].source["content"].get("m.mentions") == {}
        check("bot doesn't mention the room unintentionally", ok, str([e.source["content"].get("m.mentions") for e in echoed]))
        await expect(
            "command from a device that isn't cross-signed answered in unencrypted room", alice_unsigned, plain, "echo unsigned plain", r"unsigned plain"
        )
        request: dict = {
            "msgtype": "m.key.verification.request",
            "body": "alice-unsigned is requesting to verify your key, but your client does not support in-chat key verification.",
            "to": bot,
            "from_device": alice_unsigned.client.device_id,
            "methods": ["m.sas.v1"],
        }
        events = await alice_unsigned.ask(dm_unsigned, "", wait=20, content=request)
        notices = [e for e in events if isinstance(e, RoomMessageNotice) and not getattr(e, "decrypted", False)]
        ok = any(e.body.startswith("I can't answer your verification request") for e in notices)
        check("verification from a device that isn't cross-signed: user told unencrypted", ok, text(events))
        # requests by a device the bot doesn't know, to its device and in a room, must not keep it from answering others
        unknown: dict = {"from_device": "ZUUL", "methods": ["m.sas.v1"]}
        for number in range(VERIFICATION_REQUESTS):
            details = {**unknown, "transaction_id": f"gozer{number}", "timestamp": int(time.time() * 1000)}
            await alice.client.to_device(ToDeviceMessage("m.key.verification.request", bot, "*", details))
            await alice.send(plain, "", content={**request, **unknown})
        await expect("bot answers at once despite verification requests", alice, main, "echo Who you gonna call", r"Who you gonna call", wait=5)
        await expect("echo in direct chat", carol, dm_carol, "echo dm", r"dm")
        await expect("echo in direct chat from other server", bob, dm_bob, "echo dm bob", r"dm bob", wait=FEDERATION_WAIT)
        await changed_identity(check, alice, carol, main, dm_carol, environment.bot_output, p)
        await expect("fuzzy matching", alice, main, "ehco fuzzy", r"fuzzy")
        events = await alice.ask(main, f"{p} echo spaced")
        check("space after the prefix", "spaced" in text(events), text(events))
        await expect("several commands in one message", alice, main, f"echo one\n\n{p}echo two", r"one.*two|two.*one", count=2)
        # the only check with the rate limit for the bot's messages: hs1 delays the answers after the first 8
        await message_rate_limit(args, limited=True)
        try:
            burst: str = "\n\n".join(f"{p}echo rate {n}" for n in range(RATE_LIMIT_BURST))
            events = await alice.ask(main, burst, wait=60, count=RATE_LIMIT_BURST)
            answered = {n for n in range(RATE_LIMIT_BURST) if re.search(rf"(^| ‖ )rate {n}($| ‖ )", text(events))}
            check("bot answers all commands despite the rate limit", len(answered) == RATE_LIMIT_BURST, text(events))
        finally:
            await message_rate_limit(args, limited=False)
        events = await alice.ask(main, f"{p}doesnotexist", wait=NO_REPLY_WAIT)
        check("unknown command ignored", not events, text(events))
        # one message mustn't keep the bot busy
        events = await alice.ask(main, "\n\n".join(f"{p}echo limit {n}" for n in range(15)), wait=NO_REPLY_WAIT, count=15)
        check("at most 10 commands per message", {text([e]) for e in events} == {f"limit {n}" for n in range(10)}, text(events))
        events = await carol.ask(main, "\n\n".join(f"{p}quote_del {n}" for n in range(5)), wait=NO_REPLY_WAIT, count=5)
        check("power level not met: told once per message", text(events) == "Required power level for command quote_del 0 not met", text(events))
        # crafted to take converters of Markdown long
        started: float = time.monotonic()
        events = await alice.ask(main, f"{p}echo {'[a](b' * 3000}", wait=30)
        check("long texts aren't converted from Markdown", text(events) == "[a](b" * 3000 and time.monotonic() - started < 5, text(events)[:100])
        original = await alice.send(main, "Roads? Where we're going, we don't need roads.")
        events = await alice.ask(main, "", wait=NO_REPLY_WAIT, content=edit(original, f"{p}echo edit"))
        check("edits don't trigger commands", not events, text(events))
        events = await alice.ask(main, f"* flux capacitor\n\n{p}echo fluxing")
        check("message starting with * isn't an edit", text(events) == "fluxing", text(events))
        await expect("power level not met", carol, main, "quote_del x", r"Required power level for command quote_del x not met")
        events = await bob.ask(main, f"{p}quote_del x", wait=FEDERATION_WAIT)
        check(
            "power level met (other server)", f"Usage: `{p}quote_del <quote_id>`" in text(events) and "Required power level" not in text(events), text(events)
        )

        # --- plugins
        await expect(
            "help",
            alice,
            main,
            "help",
            rf"use `{re.escape(p)}help <pluginname>` to get detailed help.*`echo`.*`quote`.*\n\*nio-smith v{re.escape(VERSION)}{re.escape(' ' + BUILD if BUILD else '')}"
            r" on matrix-rust-sdk\*$",
        )
        await expect("help <plugin>", alice, main, "help echo", rf"^\*\*Plugin echo\*\*\s+`{re.escape(p)}echo \[<words> \.\.\.\]`: ")
        await expect("help <unknown plugin>", alice, main, "help doesnotexist", rf"^Plugin not active \(in this room\), try `{re.escape(p)}help`$")

        # plugins written for the old plugin interface or matrix-nio, planted by testenv.py, are skipped when the bot starts
        with open(environment.bot_output) as f:
            bot_output: str = f.read()
        old_plugins: str = os.path.join(environment.dir, testenv.OLD_PLUGINS_DIR)
        for name, imported, uses in (
            ("delorean", "core.plugin", "the old plugin interface, which has been removed in 1.0.0"),
            ("wopr", "nio", "matrix-nio, which the bot doesn't run on anymore"),
        ):
            line: str = (
                f"core.pluginloader [ERROR] Skipping plugin {name} in {old_plugins}: it imports {imported}, it's written for {uses}. "
                'See "Moving from the old interface" in docs/PLUGINS.md to update it to smith_api.'
            )
            check(f"plugin of {'matrix-nio' if imported == 'nio' else 'the old interface'} skipped", line in bot_output, f"{name}: {line}")

        # nor does a plugin calling sys.exit() stop the bot
        failed: str = rf"^Sorry, `{re.escape(p)}selfdestruct` failed, the bot's log has the details\.$"
        await expect("plugin exiting in a command: user told that it failed", alice, main, "selfdestruct", failed)
        await expect("bot survives a plugin exiting in a command", alice, main, "echo Ripley", r"^Ripley$")
        await alice.send(main, f"{p}scuttle")
        await expect("bot survives a plugin exiting in a task of its own", alice, main, "echo Jones", r"^Jones$")
        # a call at an interval ending after the year 9999 only runs once
        await alice.send(main, f"{p}hypersleep 3000000")
        await asyncio.sleep(3)
        await expect("interval ending after the year 9999: call runs once", alice, main, "breakfast", r"^Woken up: 1$")

        # anyone can send events with fields of the wrong type, the bot has to survive them
        for body in (5, ["x"], {"x": 1}):
            relation: dict = {"rel_type": "m.replace", "event_id": alice.last_sent}
            await alice.send(
                main, "", content={"msgtype": "m.text", "body": "* x", "m.new_content": {"msgtype": "m.text", "body": body}, "m.relates_to": relation}
            )
        await alice.send_reaction(main, {"m.relates_to": {"rel_type": "m.annotation", "event_id": {"x": 1}, "key": ["x"]}})
        await expect("bot survives malformed events", alice, main, "echo still here", r"^still here$")
        await expect("pick", alice, main, "pick python, java", r"\*\*(python|java|PYTHON|JAVA)\*\*")
        await expect("pick with message", alice, main, "pick python, java: is the better language", r"^\*\*(python|java)\*\* is the better language$")
        # the empty item is picked at random: try until it has been, at most 15 times (missing it every time: 1 in 32768)
        replies: list[str] = []
        while len(replies) < 15 and "python is useful" not in replies:
            replies.append(text(await alice.ask(main, f"{p}pick , not: python is %s useful")))
        ok = all(re.fullmatch(r"python is (\*\*not\*\* )?useful", reply) for reply in replies) and "python is useful" in replies
        check("pick with empty item and placeholder", ok, " | ".join(replies))
        await expect("pick with the sender's name", alice, main, "pick nose", r"^Eeeew! alice, do that somewhere private!$")
        await expect("roll", alice, main, "roll 3d8", r"Result:\*\* \d+ +\(\d \+ \d \+ \d\)")
        await expect("roll with invalid input", alice, main, "roll abc", r"Malformed argument")
        await expect("roll with too many digits", alice, main, f"roll 1d6+{'9' * 4300}", r"^Number of sides or modifier too large!")
        await expect("pick from a range with step 0", alice, main, "pick 1..5;0", r"\*\*1\.\.5;0\*\*")
        await expect("pick from a huge range", alice, main, f"pick 1..{'9' * 400}", r"\*\*1\.\.9+\*\*")
        await expect("roll without dice", alice, main, "roll", rf"^`<dice>` is missing\.\s+Usage: `{re.escape(p)}roll <dice> \[<comment> \.\.\.\]`$")

        async def measure(condition: str) -> list:
            """Send meter alice <condition> and collect the message and its edits up to the result, their number depends on the level"""
            start = len(alice.received)
            await alice.ask(main, f"{p}meter alice {condition}")

            def messages() -> list:
                return [e for r, e in alice.received[start:] if r == main and isinstance(e, (RoomMessageText, RoomMessageNotice))]

            await wait_for(lambda: as_awaitable("/10 " in text(messages())), wait=60)
            return messages()

        events = await measure("coolness")
        check("meter", bool(re.search(METER_PATTERN, text(events))), text(events))
        events = await measure("wimdy")
        gauges = [f"wimdy-o-Meter ▕{'█' * filled}{'░' * (10 - filled)}▏ measuring alice…" for filled in (0, 2, 4, 6, 8)]
        displayed = [text([e]) for e in events]
        # all gauges, or the first ones if the bot is rate-limited
        ok = displayed[-1:] == ["WIMDY-o-Meter ▕██████████▏💥 11/10 ALICE FUCKEN WIMDY"] and displayed[:-1] == gauges[: len(displayed) - 1]
        ok = ok and any(f'href="https://matrix.to/#/{alice.user_id}">ALICE</a>' in (shown(e, "formatted_body") or "") for e in events)
        check("meter with special item", ok, " ‖ ".join(shown(e, "formatted_body") or text([e]) for e in events))
        result_mentions = shown(events[-1], "m.mentions") if events else None
        check("meter doesn't mention the user it links", result_mentions == {}, str(result_mentions))
        await expect("oracle", alice, main, "oracle Wird es regnen?", r"Antwort")
        await expect("spruch", alice, main, "spruch", r".+")
        await expect("wissen", alice, main, "wissen", r"\(\d+/\d+\)")
        await expect("wissen <index>", alice, main, "wissen 1", r"\(1/\d+\)")

        async def expect_reply(name: str, user: User, room: str, command: str, event_id: str, pattern: str, wait: float = 15) -> list:
            # a command replying to a message
            content: dict = {"msgtype": "m.text", "body": f"{p}{command}", "m.relates_to": {"m.in_reply_to": {"event_id": event_id}}}
            events = await user.ask(room, "", content=content, wait=wait, until=lambda events: bool(re.search(pattern, text(events), re.S)))
            check(name, bool(re.search(pattern, text(events), re.S)), text(events))
            return events

        def sent_with(events: list, part: str) -> str:
            # the event id of the bot's message containing the text
            return next((e.event_id for e in events if not isinstance(e, ReactionEvent) and part in text([e])), "")

        # --- dates: added without quotes, found by name, beginning, number or reply
        await expect("date adds a date", alice, main, "date towel_day 2030-05-25 Don't forget your towel", r"Date towel_day added.*<reaction ✅>", count=2)
        reactions = [e for r, e in alice.received if r == main and isinstance(e, ReactionEvent) and e.sender == bot and e.key == "✅"]
        ok = bool(reactions) and all(getattr(e, "decrypted", False) for e in reactions)
        check("bot's reactions encrypted in encrypted room", ok, f"{sum(getattr(e, 'decrypted', False) for e in reactions)}/{len(reactions)} encrypted")
        towel_day = r"📅 towel_day · Sa\., 25\.05\.2030 · in \d+ years · Don't forget your towel"
        await expect("dates", alice, main, "dates", rf"^Dates of this room\n1\. {towel_day}\n1 date$")
        await expect("date <name>", alice, main, "date towel_day", rf"^{towel_day}$")
        await expect("date", alice, main, "date", rf"^{towel_day}$")
        await expect("date <beginning of a name>", alice, main, "date TOW", rf"^{towel_day}$")
        await expect("date_list (deprecated)", alice, main, "date_list", rf"^Dates of this room\n1\. {towel_day}\n1 date$")
        await expect("date_show (deprecated)", alice, main, "date_show towel_day", rf"^{towel_day}$")
        await expect("date_next (deprecated)", alice, main, "date_next", rf"^{towel_day}$")
        await expect(
            "date of an unknown name",
            alice,
            main,
            "date gozer",
            rf"^No date `gozer` in this room, `{re.escape(p)}dates` lists them\. ‖ <reaction ❌>$",
            count=2,
        )
        # recurring dates which can't be today, so that no reminder is posted in main while the bot answers
        today = datetime.date.today()
        in_100_days = today + datetime.timedelta(days=100)
        month_day = f"{calendar.month_name[in_100_days.month]} {in_100_days.day}"

        def shown_date(day: datetime.date, year: bool = True) -> str:
            # a date as the dates plugin shows it, with its weekday: "Sa., 25.05.2030", "Mi., 22.09." without the year
            weekday = ["Mo.", "Di.", "Mi.", "Do.", "Fr.", "Sa.", "So."][day.weekday()]
            return re.escape(f"{weekday}, {day:%d.%m.%Y}" if year else f"{weekday}, {day:%d.%m.}")

        await expect(
            "date --yearly",
            alice,
            main,
            f"date hobbit_day {month_day} Happy birthday, Bilbo and Frodo! --yearly",
            rf"^Yearly date hobbit_day added for {shown_date(in_100_days, False)} \(in 3 months\)\. ‖ <reaction ✅>$",
            count=2,
        )
        await expect(
            "date --weekly",
            alice,
            main,
            "date standup tomorrow 09:00 Have you tried turning it off and on again? --weekly",
            r"^Weekly date standup added for tomorrow 09:00( \(in \d+ h\))?\. ‖ <reaction ✅>$",
            count=2,
        )
        standup = r"🔁 standup · tomorrow 09:00( · in \d+ h)? · weekly · Have you tried turning it off and on again\?"
        hobbit_day = rf"🔁 hobbit_day · {shown_date(in_100_days, False)} · in 3 months · yearly · Happy birthday, Bilbo and Frodo!"
        await expect(
            "dates with recurring dates",
            alice,
            main,
            "dates",
            rf"^Dates of this room\n1\. {towel_day}\n2\. {standup}\n3\. {hobbit_day}\n1 date · 2 recurring dates$",
        )

        def day_text(day: datetime.date, yearly: bool) -> str:
            # as the dates plugin shows an occurrence without a time of day
            names = {today: "today", today + datetime.timedelta(days=1): "tomorrow"}
            return re.escape(names[day]) if day in names else shown_date(day, not yearly)

        # the next 31st of a month, the last day of shorter months. Deleted right away, it might be today
        year, month = today.year, today.month
        while (payday := datetime.date(year, month, min(31, calendar.monthrange(year, month)[1]))) < today:
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        await expect(
            "date_add (deprecated) —monthly",
            alice,
            main,
            "date_add payday 2024-01-31 —monthly",
            rf"^Monthly date payday added for {day_text(payday, False)}( \(in \d+ days\))?\..*<reaction ✅>",
            count=2,
        )
        await expect("date_del of a date added by oneself", alice, main, "date_del payday", r"<reaction ✅>")
        # February 29 on February 28 in other years (leap_day: february_28)
        year = today.year
        while (leap_day := datetime.date(year, 2, 29 if calendar.isleap(year) else 28)) < today:
            year += 1
        await expect(
            "date of February 29 --yearly",
            alice,
            main,
            "date leap_day 2024-02-29 --yearly",
            rf"^Yearly date leap_day added for {day_text(leap_day, True)}( \(.*\))?\..*<reaction ✅>",
            count=2,
        )
        await expect("date_del leap_day", alice, main, "date_del leap_day", r"<reaction ✅>")
        await expect(
            "date_del of a date added by someone else",
            carol,
            main,
            "date_del towel_day",
            r"^Changing towel_day, added by alice, requires power level 50\. ‖ <reaction ❌>$",
            count=2,
        )
        # numbers after the date belong to the description: dateparser would read "tomorrow 0118" as tomorrow
        await expect(
            "date by a user without power level",
            carol,
            main,
            "date fire_drill tomorrow 0118 999 881 999 119 725 3",
            r"^Date fire_drill added for tomorrow\. ‖ <reaction ✅>$",
            count=2,
        )
        await expect("date with numbers after the date", carol, main, "date fire_drill", r"^📅 fire_drill · tomorrow · 0118 999 881 999 119 725 3$")
        await expect("date_del of an own date without power level", carol, main, "date_del fire_drill", r"^<reaction ✅>$")
        events = await expect(
            "date_edit of the date",
            alice,
            main,
            "date_edit towel_day 25.05.2031",
            r"^Date towel_day changed to So\., 25\.05\.2031 \(in \d+ years\)\. ‖ <reaction ✅>$",
            count=2,
        )
        await expect_reply(
            "date_edit replying to its confirmation",
            alice,
            main,
            "date_edit - So long, and thanks for all the fish",
            sent_with(events, "changed to"),
            r"^Date towel_day changed to So\., 25\.05\.2031 \(in \d+ years\)\. ‖ <reaction ✅>$",
        )
        await expect(
            "date after date_edit",
            alice,
            main,
            "date towel_day",
            r"^📅 towel_day · So\., 25\.05\.2031 · in \d+ years · So long, and thanks for all the fish$",
        )
        await expect(
            "date_edit --once",
            alice,
            main,
            "date_edit hobbit_day --once",
            rf"^Date hobbit_day changed to {shown_date(in_100_days)} \(in 3 months\)\. ‖ <reaction ✅>$",
            count=2,
        )
        # numeric dates are read day first (date_order: DMY): 10.01. is January 10, which month first would be October 1
        day_first = datetime.date(today.year + 5, 1, 10)
        await expect(
            "date of a numeric date, day first",
            alice,
            main,
            f"date day_first {day_first:%d.%m.%Y} 19:30 RABIMMEL!",
            rf"^Date day_first added for {shown_date(day_first)}, 19:30 \(in \d+ years\)\. ‖ <reaction ✅>$",
            count=2,
        )
        events = await expect("dates before date_del by number", alice, main, "dates", r"^Dates of this room\n.*\d+\. 📅 day_first · ")
        number = (re.search(r"(\d+)\. 📅 day_first · ", text(events)) or [None, "0"])[1]
        await expect_reply(
            "date_del by its number, replying to the list", alice, main, f"date_del {number}", sent_with(events, "Dates of this room"), r"^<reaction ✅>$"
        )
        await expect(
            "date of a deleted number", alice, main, f"date {number}", rf"^Number {number} of the list of dates has been deleted\. ‖ <reaction ❌>$", count=2
        )
        events = await expect(
            "date of a numeric date without a year",
            alice,
            main,
            f"date no_year {in_100_days.day}.{in_100_days.month}.",
            rf"^Date no_year added for {shown_date(in_100_days)} \(in 3 months\)\. ‖ <reaction ✅>$",
            count=2,
        )
        await expect_reply("date_del replying to its confirmation", alice, main, "date_del", sent_with(events, "no_year added"), r"^<reaction ✅>$")
        unrelated: str = await alice.send(main, "Who you gonna call?")
        await expect_reply(
            "date_edit replying to a message showing no date",
            alice,
            main,
            "date_edit 10.01. 19:30",
            unrelated,
            rf"^I can't tell which date that message shows\. Add its name: `{re.escape(p)}date_edit <name> 10\.01\. 19:30` ‖ <reaction ❌>$",
        )
        await expect(
            "date with German words",
            alice,
            main,
            "date feierabend morgen 19 Uhr Have you tried turning it off and on again?",
            r"^Date feierabend added for tomorrow 19:00( \(in \d+ h\))?\. ‖ <reaction ✅>$",
            count=2,
        )
        await expect("date_del feierabend", alice, main, "date_del feierabend", r"<reaction ✅>")
        # a time of today that has passed: kept, but not reminded of, also not right away
        await expect(
            "date of a time that has passed",
            alice,
            main,
            "date missed heute 00:00",
            r"^Date missed added for today 00:00 \(\d+ (min|h) ago\)\. It's in the past, there won't be a reminder\. ‖ <reaction ✅>$",
            count=2,
        )
        await expect("date_del missed", alice, main, "date_del missed", r"^<reaction ✅>$")
        await expect(
            "date of a date that can't be read",
            alice,
            main,
            "date new_year Silvester",
            r"^Couldn't read `Silvester` as a date\. Dates look like `10\.01\.2027 19:30`, `10\.1\.`, `morgen 19 Uhr`, .* ‖ <reaction ❌>$",
            count=2,
        )
        events = await alice.ask(plain, f"{p}dates", wait=8)
        check("dates are room-specific", "towel_day" not in text(events), text(events))
        reminder_sent = time.monotonic()
        await expect("date relative", alice, reminders, "date soon in 1 minute Reminder test", r"Date soon added", count=2)
        await expect(
            "date birthday",
            alice,
            reminders,
            f"date alice 1985-{time.strftime('%m-%d')}",
            r"Birthday of alice added for today \(turns \d+\)\..*<reaction ✅>",
            count=2,
        )
        await expect(
            "date with the next birthday",
            alice,
            reminders,
            "date",
            # the reminders and the birthday may be posted before or after the reply
            r"(^| ‖ )📅 soon · today \d\d:\d\d · (in \d min|now) · Reminder test\n🎂 alice · today · turns \d+( ‖ |$)",
        )
        await expect(
            "date without a time of day",
            alice,
            reminders,
            f"date second_breakfast {time.strftime('%Y-%m-%d')} Don't you know about second breakfast?",
            r"Date second_breakfast added for today\..*<reaction ✅>",
            count=2,
        )
        await expect(
            "date --yearly of today",
            alice,
            reminders,
            f"date elevenses {calendar.month_name[today.month]} {today.day} --yearly",
            r"Yearly date elevenses added for today\..*<reaction ✅>",
            count=2,
        )

        # --- what celebrates a birthday person, and changes while the bot posts reminders
        await wait_for(lambda: alice.is_member(birthdays, bot, "join"), wait=MEMBERSHIP_WAIT)
        await expect(
            "date birthday of another member",
            alice,
            birthdays,
            f"date carol 1985-{today:%m-%d}",
            r"Birthday of carol added for today \(turns \d+\)\..*<reaction ✅>",
            count=2,
        )

        def announced(room: str, name: str) -> list:
            pattern: str = rf"^🎉 @room, it's {name}'s \d+(st|nd|rd|th) birthday! 🎉"
            return [e for r, e in alice.received if r == room and re.search(pattern, text([e]))]

        # the bot posts reminders about every 30 seconds
        ok = await wait_for(lambda: as_awaitable(bool(announced(birthdays, "carol"))), wait=75)
        check("birthday announced with the age", ok, " | ".join(text([e]) for r, e in alice.received if r == birthdays))
        # right after the announcement, while the bot waits 15 seconds before storing that it's been posted
        await expect(
            "date while the bot posts reminders",
            alice,
            birthdays,
            "date panucci_pizza in 3 days Pizza delivery for I. C. Wiener",
            r"Date panucci_pizza added",
            count=2,
        )
        await expect(
            "birthday added again on its day",
            alice,
            birthdays,
            f"date carol 1985-{today:%m-%d}",
            r"Birthday of carol changed from \d\d\.\d\d\.1985 to today \(turns \d+\)\..*<reaction ✅>",
            count=2,
        )
        # the test environment celebrates every time (celebration_interval: 0), instead of at most once an hour
        events = await alice.ask(birthdays, "The carolers are singing", wait=NO_REPLY_WAIT)
        check("birthday person not celebrated for their name within a word", not effects_sent(events), text(events))
        events = await alice.ask(birthdays, "Have you tried turning it off and on again, carol?")
        sent = effects_sent(events)
        check("birthday person celebrated for their display name", len(sent) == 1 and CHAT_EFFECTS.get(sent[0][0]) == sent[0][1], f"{sent} {text(events)}")
        # a mention without the display name in the text
        mention = {
            "msgtype": "m.text",
            "body": "🎂 Great Scott!",
            "format": "org.matrix.custom.html",
            "formatted_body": f'<a href="https://matrix.to/#/{carol.user_id}">🎂</a> Great Scott!',
            "m.mentions": {"user_ids": [carol.user_id]},
        }
        events = await alice.ask(birthdays, "", content=mention)
        sent = effects_sent(events)
        check("birthday person celebrated when mentioned", len(sent) == 1 and CHAT_EFFECTS.get(sent[0][0]) == sent[0][1], f"{sent} {text(events)}")

        feed_url = f"{feed_server.url}/feed.xml"
        await expect("rss_add with too low power level", carol, main, f"rss_add {feed_url}", r"Required power level for command rss_add .* not met")
        await expect(
            "rss_add",
            alice,
            feeds,
            f"rss_add {feed_url} Test feed",
            # the feed's first item is its most recent one, its preview is shortened to 300 characters
            r"^Subscribed to \*\*\[Test feed\]\(.*\)\*\* \(3 items\)\. New items will be posted here\.\n\nThe most recent item:\n\n"
            r"\*\*\[Large item\]\(.*\)\*\*  \n(A large item\. )+.*…  \n\*\d{4}-\d\d-\d\d \d\d:\d\d\*$",
        )
        await expect("rss_add of a subscribed feed", alice, feeds, f"rss_add {feed_url}", r"^This room is subscribed to Test feed already\.$")
        await expect(
            "rss_add of a page that isn't a feed", alice, feeds, f"rss_add {feed_server.url}/page", r"^Could not subscribe to .*/page: not an RSS or Atom feed$"
        )
        await expect(
            "rss_add of a page naming a feed", alice, feeds, f"rss_add {feed_server.url}/file", r"^Could not subscribe to .*/file: not an RSS or Atom feed$"
        )
        await expect(
            "rss_add of a malformed redirect",
            alice,
            feeds,
            f"rss_add {feed_server.url}/redirect",
            r"^Could not subscribe to .*/redirect: (invalid address|connection failed)",
        )
        await expect(
            "rss_add of an unsupported url",
            alice,
            feeds,
            "rss_add ftp://example.org/feed.xml",
            r"^Could not subscribe to .*: only http and https urls are supported$",
        )
        await expect(
            "rss_list", alice, feeds, "rss_list", rf"^\*\*Feeds of this room\*\* \(checked every minute\)\s+1\. \[Test feed\]\(.*\): {re.escape(feed_url)}$"
        )
        await expect("rss_check without new items", alice, feeds, "rss_check", r"^Checked 1 feed: no new items\.$")
        await expect("rss_check with too low power level", carol, main, "rss_check", r"Required power level for command rss_check not met")
        # posted with the next check of the feeds, at most a minute later
        feed_server.items.insert(0, (f"New item {stamp}", "<p>Preview of the <b>new</b> item</p>", time.time()))
        feed_item_added = time.monotonic()

        base = status_server.url
        bars = "▮{30}"
        overview = (
            rf"Test Status\n● All systems Operational\n● Website · 99\.500% · Operational\n{bars}\n● API · 100\.000% · Operational\n{bars}\n"
            rf"● Mail · 100\.000% · Paused\n{bars}\nUp: 2 · Down: 0 · Paused: 1 · last 30 days"
        )
        await expect(
            "uptime_add with too low power level", carol, main, f"uptime_add {base}/teststatus", r"Required power level for command uptime_add .* not met"
        )
        await expect(
            "uptime_add",
            alice,
            status,
            f"uptime_add {base}/teststatus",
            rf"^Monitoring Test Status \(3 monitors\)\. Outages and recoveries will be posted here\.\n\n{overview}$",
        )
        await expect("uptime_add of a monitored status page", alice, status, "uptime_add teststatus", r"^This room monitors Test Status already\.$")
        await expect(
            "uptime_add of an unknown status page",
            alice,
            status,
            "uptime_add unknownkey",
            rf"^Could not add {re.escape(base)}/unknownkey: status page not found$",
        )
        await expect(
            "uptime_add of another site",
            alice,
            status,
            "uptime_add https://example.org/abcdef",
            rf"^https://example\.org/abcdef is not a status page on {re.escape(base)}\.$",
        )
        await expect(
            "uptime_add of a second status page",
            alice,
            status,
            f"uptime_add {base}/quietstatus",
            r"^Monitoring Quiet Status \(1 monitor\)\. Outages and recoveries will be posted here\.\n\nQuiet Status\n● All systems Operational\n",
        )
        await expect(
            "uptime_downtime without status page", alice, status, "uptime_downtime 05:00-05:30", r"^Usage: uptime_downtime \[number or url\] <HH:MM-HH:MM\|off>"
        )
        # a downtime from an hour ago to an hour from now, in the bot's time zone, which is this machine's
        window_start, window_end = (time.strftime("%H:%M", time.localtime(time.time() + offset)) for offset in (-3600, 3600))
        await expect(
            "uptime_downtime",
            alice,
            status,
            f"uptime_downtime 2 {window_start}-{window_end}",
            rf"^Outages of Quiet Status starting between {window_start} and {window_end} won't be posted, unless they last beyond {window_end}\.$",
        )
        await expect(
            "uptime_downtime with too low power level", carol, main, "uptime_downtime 1 off", r"Required power level for command uptime_downtime .* not met"
        )
        await expect("uptime of any status page, by anyone", carol, main, f"uptime {base}/teststatus", rf"^{overview}$")
        await expect(
            "uptime of the room's status pages",
            alice,
            status,
            "uptime",
            rf"^1\. {overview} ‖ 2\. Quiet Status\n● All systems Operational\n● Backup · 100\.000% · Operational\n{bars}\n"
            rf"Up: 1 · Down: 0 · Paused: 0 · last 30 days · outages aren't posted {window_start}–{window_end}$",
            count=2,
        )
        await expect(
            "uptime_list",
            alice,
            status,
            "uptime_list",
            rf"^Status pages of this room \(checked every 30 seconds\)\n1\. Test Status · 3 monitors\n"
            rf"2\. Quiet Status · 1 monitor · outages aren't posted {window_start}–{window_end}$",
        )
        # posted with the next check of the status pages, Backup's outage only after its downtime has been removed
        status_server.set_status("teststatus", "Website", "danger")
        status_server.set_status("quietstatus", "Backup", "danger")
        # posted by the same check, also during the downtime
        status_server.pages["quietstatus"]["monitors"].append({"id": 2002, "name": "Archive", "status": "success", "ratio": "100.000"})
        outage_started = time.monotonic()

        events = await expect("quote_add", alice, main, f"quote_add <alice> hello there {stamp} | <bob> hi", r"Quote (\d+) added")
        added = re.search(r"Quote (\d+) added", text(events))
        first_qid: str = added[1] if added else "0"
        events = await expect("quote <search>", alice, main, f"quote {stamp}", r"hello there")
        quoted: dict = events[-1].source["content"] if events else {}
        ok = quoted.get("msgtype") == "m.text" and quoted.get("m.mentions") == {}
        check("quote sent as message without mentions", ok, str((quoted.get("msgtype"), quoted.get("m.mentions"))))
        await expect("quotes are kept per room", alice, plain, f"quote {first_qid}", r"^Error: no quotes stored$")
        # nick linking is a setting of the room, which is created by each run
        await expect("quote_links", alice, main, "quote_links", r"^Nick linking: True$")
        events = await alice.ask(main, f"{p}quote {stamp}")
        quoted = events[-1].source["content"] if events else {}
        ok = f'href="https://matrix.to/#/{alice.user_id}">alice</a>' in (quoted.get("formatted_body") or "") and quoted.get("m.mentions") == {}
        check("quote with linked nicks doesn't mention them", ok, str((quoted.get("formatted_body"), quoted.get("m.mentions"))))
        await expect("quote_links turns linking off", alice, main, "quote_links", r"^Nick linking: False$")
        await expect(
            "quote_stats",
            alice,
            main,
            "quote_stats",
            rf"Total Quotes:\*\* 1 .*Highest ID:\*\* {first_qid} .*Shortest Quote:\*\* {first_qid} \(22 chars\).*alice: 1 \({first_qid}\)",
        )
        await expect("quote_del with too low power level", carol, main, "quote_del 1", r"Required power level")
        # in several lines: markdown and HTML in an annotation, an annotation in the last line
        events = await expect(
            "quote_add in several lines",
            alice,
            main,
            f"quote_add [see [Heart of Gold](https://example.org) <b>{stamp}</b>]\nArthur\nDon't panic\n[towel day]",
            r"Quote (\d+) added",
        )
        added = re.search(r"Quote (\d+) added", text(events))
        qid: str = added[1] if added else "0"
        events = await expect("quote search with an apostrophe", alice, main, f"quote don't {stamp}", r"Don't panic.*\[towel day\].*Match 1 of 1")
        formatted: str = (events[-1].source["content"].get("formatted_body") or "") if events else ""
        check("quote annotations aren't rendered", "<a " not in formatted and "<b>" not in formatted and "&lt;b&gt;" in formatted, formatted)
        await expect(
            "quote_add with a nickname without message",
            alice,
            main,
            "quote_add Arthur\nDon't panic\nFord",
            r"^Error: the nickname in line 3 has no message, quote not added$",
        )
        await expect(
            "quote_replace keeps digits of the nickname",
            alice,
            main,
            f"quote_replace {qid} Core{qid}\nThe cake is a lie {stamp}",
            rf"<Core{qid}> The cake is a lie {re.escape(stamp)}",
        )
        await expect("quote_undo", alice, main, f"quote_undo {qid}", r"<Arthur> Don't panic.*\[towel day\]")
        await expect("quote_undo without changes", alice, main, f"quote_undo {qid}", rf"^Quote {qid} hasn't been changed$")
        await expect("quote_restore of a quote that isn't deleted", alice, main, f"quote_restore {qid}", rf"^Quote {qid} isn't deleted$")
        await expect("quote_del", alice, main, f"quote_del {qid}", rf"^Quote {qid} deleted$")
        await expect("quote_del of a deleted quote", alice, main, f"quote_del {qid}", rf"^Quote {qid} is already deleted$")
        await expect("quote_restore", alice, main, f"quote_restore {qid}", rf"^Quote {qid} restored$")
        # main has the two quotes added above, its ids are listed as a range from three in a row on
        await expect("quote_list", alice, main, "quote_list", rf"^\*\*Quotes of this room:\*\* {first_qid}, {qid}\s")
        await expect(
            "quote_list from an id",
            alice,
            main,
            f"quote_list {first_qid}",
            rf"^\*\*Quotes from {first_qid} on:\*\*\s+{first_qid}: <alice> hello there {re.escape(stamp)}\s+{qid}: <Arthur> Don't panic\s*$",
        )
        await expect(
            "quote_search",
            alice,
            main,
            f"quote_search {stamp}",
            rf"^\*\*2 quotes match\*\* {re.escape(stamp)}:\s+{first_qid}: <alice> hello there.*\s+{qid}: \\\[see \\\[Heart of Gold.*`{re.escape(p)}quote <id>` posts",
        )
        await expect("quote with an unknown id", alice, main, "quote 99999999", rf"^Quote 99999999 not found, the nearest is {qid}$")
        # the last quote posted in main is {qid}, found by quote search with an apostrophe
        await expect("quote prev", alice, main, "quote prev", rf"^\*\*Quote {first_qid}\*\*:")
        await expect("quote next", alice, main, "quote next", rf"^\*\*Quote {qid}\*\*:")
        await expect("quote next at the end", alice, main, "quote next", rf"^No quote after {qid}$")
        # reactions to posted quotes are counted once per user, and added by the bot when the quote is posted again
        posted_ids: list[str] = []
        for _ in range(2):
            events = await alice.ask(main, f"{p}quote {first_qid}")
            posted_ids.append(next((e.event_id for e in events if "hello there" in text([e])), ""))
            await alice.react(main, posted_ids[-1], "👍", wait=3)

        async def reacted() -> bool:
            return any(isinstance(e, ReactionEvent) and e.reacts_to == posted_ids[-1] and e.key == "👍" for r, e in alice.received)

        check("bot reacts to a quote with its reactions", all(posted_ids) and await wait_for(reacted, wait=15), str(posted_ids))
        await expect("quote_stats counts reactions once per user", alice, main, "quote_stats", rf"Most Reactions:\*\* {first_qid} \(1\)")
        # sharing main's quotes with plain: the bot and the sender have to be in plain
        await expect(
            "quote_share with a room the bot isn't in",
            alice,
            main,
            "quote_share !doesnotexist:localhost",
            r"^Error: I'm not in the room `!doesnotexist:localhost`, quotes not shared$",
        )
        await expect(
            "quote_share with a room the sender isn't in",
            bob,
            main,
            f"quote_share {plain}",
            rf"^Error: you're not in the room `{re.escape(plain)}`, quotes not shared$",
        )
        await expect(
            "quote_share", alice, main, f"quote_share {plain}", rf"^Quotes of this room are now shared with plain {re.escape(stamp)} \(`{re.escape(plain)}`\)"
        )

        async def share_announced() -> bool:
            return any(r == plain and f"This room now shows the quotes of main {stamp}" in text([e]) for r, e in alice.received)

        check("quote_share announces it in the other room", await wait_for(share_announced, wait=15))
        await expect("quote_share lists the shares", alice, main, "quote_share", rf"Quotes of this room are shared with:.*plain {re.escape(stamp)}")
        await expect("shared quotes are shown", alice, plain, f"quote {first_qid}", r"hello there")
        await expect(
            "quote_list shows shared quotes",
            alice,
            plain,
            "quote_list",
            rf"^\*\*Shared by main {re.escape(stamp)} \(`{re.escape(main)}`\):\*\* {first_qid}, {qid}\s",
        )
        await expect(
            "shared quotes are changed in their room",
            alice,
            plain,
            f"quote_del {first_qid}",
            rf"^Quote {first_qid} is shared by another room and can only be changed there$",
        )
        await expect("quote_unshare", alice, main, f"quote_unshare {plain}", rf"^Quotes of this room are no longer shared with plain {re.escape(stamp)}")
        await expect("unshared quotes aren't shown", alice, plain, f"quote {first_qid}", r"^Error: no quotes stored$")

        # --- projects: register projects, collect and vote on ideas, share them and pull a repository's issues
        # project A has no repository, so the pull timer leaves it alone and the checks don't race with it
        flux: str = f"Flux Capacitor {stamp}"
        fx: str = re.escape(flux)

        def reacted_by_bot(event_id: str, keys: list[str]):
            async def reacted() -> bool:
                found = {e.key for r, e in alice.received if isinstance(e, ReactionEvent) and e.reacts_to == event_id and e.sender == bot}
                return bool(event_id) and set(keys) <= found

            return reacted

        await expect("projects without projects", alice, main, "projects", r"^This room has no projects\.")
        await expect(
            "project without arguments",
            alice,
            main,
            "project",
            rf"^Usage:\s+`{re.escape(p)}project add <name> .*`{re.escape(p)}project default \[<project> \| none\]`$",
        )
        events = await expect(
            "project add",
            alice,
            main,
            f"project add {flux}",
            rf"^Project \*\*{fx}\*\* registered as `(\d+)`, owned by alice\.\s+Add ideas with `{re.escape(p)}idea <idea>`\.$",
        )
        added = re.search(r"registered as `(\d+)`", text(events))
        pid_a: str = added[1] if added else "0"
        await expect("project add with a number as name", alice, main, "project add 88", rf"^Usage: `{re.escape(p)}project add <name>.*can't be a number$")
        await expect(
            "project add of a project the room has",
            alice,
            main,
            f"project add {flux.lower()}",
            rf"^This room has a project named {re.escape(flux.lower())} already\.$",
        )
        # without a project, ideas are added to the room's only one
        events = await expect(
            "idea",
            carol,
            main,
            "idea Needs 1.21 gigawatts #42",
            rf"^Added to \*\*{fx}\*\*: Needs 1\.21 gigawatts · #42\s+0 votes · react with 👍 or reply `{re.escape(p)}vote` to vote\.$",
        )
        gigawatts_message: str = sent_with(events, "gigawatts")
        # the project is found by the beginning of its name
        events = await expect(
            "idea with the project's name", alice, main, "idea flux Plutonium from the Libyans", rf"^Added to \*\*{fx}\*\*: Plutonium from the Libyans"
        )
        idea_message: str = sent_with(events, "Plutonium")
        check("bot reacts to an idea's message with 👍", await wait_for(reacted_by_bot(idea_message, ["👍"]), wait=15))
        await expect_reply(
            "vote by replying to an idea", carol, main, "vote", gigawatts_message, rf"^Voted: \*\*Needs 1\.21 gigawatts\*\* \({fx}\) has 1 vote\.$"
        )
        await expect(
            "vote by words of the idea takes it back", carol, main, "vote gigawatts", r"^Vote taken back: \*\*Needs 1\.21 gigawatts\*\* .* has 0 votes\.$"
        )
        await expect("vote for an unknown idea", carol, main, "vote hoverboard", rf"^No idea matches hoverboard, `{re.escape(p)}ideas` lists them\.$")
        # a thumbs-up to the idea's message is a vote, once per user, shown by editing the message
        events = await bob.react(main, idea_message, "👍", wait=FEDERATION_WAIT)
        check("reaction to an idea is a vote", any("1 vote ·" in edited for edited in edits_of(events, idea_message)), text(events))
        events = await expect(
            "ideas",
            alice,
            main,
            "ideas",
            rf"^\*\*Ideas for {fx}\*\* \(`{pid_a}`\):\s+1️⃣ Plutonium from the Libyans · 1 vote\s+2️⃣ Needs 1\.21 gigawatts · 0 votes · #42\s+"
            rf"React with a number or reply `{re.escape(p)}vote <number>` to vote\.$",
        )
        list_message: str = sent_with(events, "Ideas for")
        check("bot reacts to a list with the numbers of its ideas", await wait_for(reacted_by_bot(list_message, ["1️⃣", "2️⃣"]), wait=15))
        # a number reacting to a list is a vote for the idea with that number
        events = await carol.react(main, list_message, "2️⃣")
        check(
            "number reacting to a list is a vote", any("2️⃣ Needs 1.21 gigawatts · 1 vote" in edited for edited in edits_of(events, list_message)), text(events)
        )
        await expect(
            "vote by number of the room's latest list",
            bob,
            main,
            "vote 2",
            r"^Voted: \*\*Needs 1\.21 gigawatts\*\* .* has 2 votes\.$",
            wait=FEDERATION_WAIT,
        )
        # ideas are resolved and reopened by whoever added them, the project's owner or a moderator: carol added
        # gigawatts, alice plutonium
        await expect_reply(
            "done by someone else",
            carol,
            main,
            "done 1",
            list_message,
            rf"^Only whoever added \*\*Plutonium from the Libyans\*\* \({fx}\), the owner of {fx} or a moderator can resolve it\.$",
        )
        events = await expect_reply(
            "done by number of the list replied to", carol, main, "done 2", list_message, rf"^Done: \*\*Needs 1\.21 gigawatts\*\* \({fx}\)$"
        )
        done_message: str = sent_with(events, "Done:")
        await expect("done of a resolved idea", carol, main, "done #42", rf"^\*\*Needs 1\.21 gigawatts\*\* \({fx}\) is done already\.$")
        await expect(
            "resolved ideas are hidden",
            alice,
            main,
            "ideas",
            rf"^\*\*Ideas for {fx}\*\* \(`{pid_a}`\):\s+1️⃣ Plutonium from the Libyans · 1 vote\s+\*1 resolved idea not shown, `{re.escape(p)}ideas resolved` lists them\*",
        )
        await expect_reply(
            "vote for a resolved idea",
            bob,
            main,
            "vote",
            done_message,
            rf"^\*\*Needs 1\.21 gigawatts\*\* \({fx}\) is done, reply `{re.escape(p)}reopen` to reopen it\.$",
            wait=FEDERATION_WAIT,
        )
        await expect_reply("reopen by replying to an idea", alice, main, "reopen", done_message, rf"^Reopened: \*\*Needs 1\.21 gigawatts\*\* \({fx}\)$")
        await expect("reopen of an open idea", alice, main, "reopen gigawatts", rf"^\*\*Needs 1\.21 gigawatts\*\* \({fx}\) isn't resolved\.$")
        await expect("drop", alice, main, "drop gigawatts", rf"^Dropped: \*\*Needs 1\.21 gigawatts\*\* \({fx}\)$")
        await expect(
            "ideas resolved",
            alice,
            main,
            "ideas resolved",
            rf"^\*\*Resolved ideas of {fx}\*\* \(`{pid_a}`\):\s+1️⃣ Needs 1\.21 gigawatts · dropped · #42\s+Reply `{re.escape(p)}reopen <number>` to reopen an idea\.$",
        )
        await expect("reopen by number of the room's latest list", alice, main, "reopen 1", rf"^Reopened: \*\*Needs 1\.21 gigawatts\*\* \({fx}\)$")
        await expect(
            "projects",
            alice,
            main,
            "projects",
            rf"^\*\*Projects of this room:\*\*\s+- `{pid_a}` \*\*{fx}\*\* · 2 ideas · owner alice$",
        )
        # with several projects, ideas are added to the default project, or to the one named
        delorean: str = f"Delorean {stamp}"
        dl: str = re.escape(delorean)
        events = await expect(
            "project add of a second project",
            alice,
            main,
            f"project add {delorean}",
            rf"registered as `(\d+)`, owned by alice\.\s+Add ideas with `{re.escape(p)}idea \d+ <idea>`\.$",
        )
        added = re.search(r"registered as `(\d+)`", text(events))
        pid_d: str = added[1] if added else "0"
        await expect(
            "idea without a project in a room with several",
            carol,
            main,
            "idea Time circuits",
            rf"^This room has several projects: use `{re.escape(p)}idea <project> <idea>`, or set a default one with `{re.escape(p)}project default <project>`\.$",
        )
        await expect("idea with the project's id", carol, main, f"idea {pid_d} Time circuits", rf"^Added to \*\*{dl}\*\*: Time circuits")
        await expect(
            "ideas of all projects",
            alice,
            main,
            "ideas",
            rf"^\*\*{fx}\*\* \(`{pid_a}`\): 2 ideas\s+1️⃣ Needs 1\.21 gigawatts · 2 votes · #42\s+2️⃣ Plutonium from the Libyans · 1 vote\s+"
            rf"\*\*{dl}\*\* \(`{pid_d}`\): 1 idea\s+3️⃣ Time circuits · 0 votes\s+`{re.escape(p)}ideas <project>` lists all ideas of a project\.",
        )
        await expect(
            "project default by someone else",
            carol,
            main,
            f"project default {pid_d}",
            rf"^Only the owner of {dl} or a moderator can make it the default project\.$",
        )
        await expect(
            "project default",
            alice,
            main,
            f"project default {pid_d}",
            rf"^\*\*{dl}\*\* is now the default project of this room: `{re.escape(p)}idea <idea>` adds ideas to it\.$",
        )
        await expect("idea is added to the default project", carol, main, "idea Mr. Fusion", rf"^Added to \*\*{dl}\*\*: Mr\. Fusion")
        await expect("projects shows the default project", alice, main, "projects", rf"- `{pid_d}` \*\*{dl}\*\* · 2 ideas · owner alice · default")
        await expect("project default none", alice, main, "project default none", r"^This room has no default project anymore\.$")
        await expect(
            "project remove of the second project", alice, main, f"project remove {pid_d}", rf"^Project \*\*{dl}\*\* \(`{pid_d}`\) removed, with its 2 ideas\.$"
        )
        # sharing with plain: only the owner, with a room the bot and the owner are in
        await expect("project share by someone else than the owner", bob, main, f"project share {pid_a} {plain}", r"^Only the owner of .*, can share it\.$")
        await expect(
            "project share with something that isn't a room",
            alice,
            main,
            f"project share {pid_a} plain",
            r"^plain isn't a room, use its id or address \(`#name:server`\)\.$",
        )
        await expect(
            "project share with a room the bot isn't in",
            alice,
            main,
            f"project share {pid_a} !doesnotexist:localhost",
            r"^I'm not in the room `!doesnotexist:localhost`, project not shared\.$",
        )
        await expect(
            "project share",
            alice,
            main,
            f"project share {pid_a} {plain}",
            rf"^\*\*{fx}\*\* is now shared with plain {re.escape(stamp)} \(`{re.escape(plain)}`\)\.$",
        )

        def posted_in(room: str, message: str):
            # whether the bot has posted a message containing the text to the room
            async def posted() -> bool:
                return any(r == room and message in text([e]) for r, e in alice.received)

            return posted

        shared_from_main: str = f"This room now shows the project **{flux}** (`{pid_a}`), shared by {alice.user_id} from main {stamp}"
        check("project share announces it in the other room", await wait_for(posted_in(plain, shared_from_main), wait=15))
        await expect(
            "project share lists the rooms", alice, main, f"project share {pid_a}", rf"is shown in:\s+- main {re.escape(stamp)}.*\s+- plain {re.escape(stamp)}"
        )
        await expect("shared project is shown", alice, plain, "projects", rf"`{pid_a}` \*\*{fx}\*\* .* · also in main {re.escape(stamp)}")
        await expect("ideas are added in a shared room", alice, plain, "idea Hoverboard", rf"^Added to \*\*{fx}\*\*: Hoverboard")
        # all rooms showing a project work with it the same way: plain unshares it from main, where it was registered, and
        # shares it with main again
        await expect(
            "project unshare of the room it was registered in",
            alice,
            plain,
            f"project unshare {pid_a} {main}",
            rf"^\*\*{fx}\*\* is no longer shown in main {re.escape(stamp)} \(`{re.escape(main)}`\)\.$",
        )
        unshared_from_plain: str = f"This room no longer shows the project **{flux}** (`{pid_a}`), unshared by {alice.user_id} from plain {stamp}"
        check("project unshare tells the other room", await wait_for(posted_in(main, unshared_from_plain), wait=15))
        await expect("an unshared project isn't shown in the room it was registered in", alice, main, "projects", r"^This room has no projects\.")
        await expect(
            "project unshare of the last room",
            alice,
            plain,
            f"project unshare {pid_a} {plain}",
            rf"^plain {re.escape(stamp)} \(`{re.escape(plain)}`\) is the only room showing {fx}, `{re.escape(p)}project remove {pid_a}` removes it\.$",
        )
        await expect(
            "project share from a room it was shared with",
            alice,
            plain,
            f"project share {pid_a} {main}",
            rf"^\*\*{fx}\*\* is now shared with main",
        )
        shared_from_plain: str = f"This room now shows the project **{flux}** (`{pid_a}`), shared by {alice.user_id} from plain {stamp}"
        check("project share from a room it was shared with announces it", await wait_for(posted_in(main, shared_from_plain), wait=15))
        await expect(
            "project unshare",
            alice,
            main,
            f"project unshare {pid_a} {plain}",
            rf"^\*\*{fx}\*\* is no longer shown in plain {re.escape(stamp)} \(`{re.escape(plain)}`\)\.$",
        )
        unshared_from_main: str = f"This room no longer shows the project **{flux}** (`{pid_a}`), unshared by {alice.user_id} from main {stamp}"
        check("project unshare tells the room", await wait_for(posted_in(plain, unshared_from_main), wait=15))
        await expect("an unshared project isn't shown", alice, plain, "projects", r"^This room has no projects\.")
        # the owner is changed by moderators: bob has power level 50 in main, carol none
        await expect(
            "project owner by a non-moderator",
            carol,
            main,
            f"project owner {pid_a} carol",
            r"^Only moderators \(power level 50\) can change the owner of a project\.$",
        )
        await expect("project owner", bob, main, f"project owner {pid_a} carol", rf"^\*\*{fx}\*\* is now owned by carol\.$", wait=FEDERATION_WAIT)
        await expect(
            "former owner can't share",
            alice,
            main,
            f"project share {pid_a} {plain}",
            rf"^Only the owner of {fx}, {re.escape(carol.user_id)}, can share it\.$",
        )
        await expect("forget", carol, main, "forget gigawatts", rf"^Forgot \*\*Needs 1\.21 gigawatts\*\* \({fx}\)\.$")
        await expect(
            "project remove by its owner",
            carol,
            main,
            f"project remove {pid_a}",
            rf"^Project \*\*{fx}\*\* \(`{pid_a}`\) removed, with its 2 ideas\.$",
        )

        # project B pulls the issues labelled good-first-issue of a Forgejo repository, with their thumbs-up
        heart: str = f"Heart {stamp}"
        towel_url: str = f"{forgejo_server.url}/alturiak/towel"
        events = await expect(
            "project add with a repository",
            alice,
            main,
            f"project add {heart} {towel_url} good-first-issue",
            r"registered as `(\d+)`, owned by alice\.\s+Pulled 2 open issues labelled good-first-issue as ideas\.",
        )
        await expect(
            "project add with a repository by a user without power level",
            carol,
            main,
            f"project add Tea {stamp} {towel_url}",
            r"^Only moderators \(power level 50\) can set the repository of a project\.$",
        )
        added = re.search(r"registered as `(\d+)`", text(events))
        pid_towel = added[1] if added else "0"
        await expect(
            "pulled ideas with their repository votes",
            alice,
            main,
            f"ideas {pid_towel}",
            rf"1️⃣ Find the Heart of Gold · 2 votes \(0 here, 2 on the repo\) · \[#42\]\({re.escape(towel_url)}/issues/42\)\s+2️⃣ Build a hyperdrive · 0 votes · \[#43\]",
        )
        await expect("project pull by someone else than the owner", bob, main, f"project pull {pid_towel}", r"^Only the owner of .*, can pull its issues\.$")
        await expect(
            "project pull with another label",
            alice,
            main,
            f"project pull {pid_towel} later",
            rf"^Pulled 1 open issue of \*\*{re.escape(heart)}\*\*: 1 new idea, 0 updated\.$",
        )
        await expect(
            "vote for a pulled idea by its issue",
            carol,
            main,
            "vote #44",
            rf"^Voted: \*\*Don't panic\*\* \({re.escape(heart)}\) has 2 votes \(1 here, 1 on the repo\)\.$",
        )
        # issue 43 stays open, its idea stays dropped when the timer pulls it again
        await expect("drop of a pulled idea", alice, main, "drop hyperdrive", rf"^Dropped: \*\*Build a hyperdrive\*\* \({re.escape(heart)}\)$")
        # closing an issue resolves its idea, reopening it reopens the idea; the timer may pull them first
        forgejo_server.set_state(42, "closed")
        await expect("project pull of a closed issue", alice, main, f"project pull {pid_towel}", rf"^Pulled 1 open issue of \*\*{re.escape(heart)}\*\*: ")
        await expect(
            "ideas of closed issues are resolved",
            alice,
            main,
            f"ideas {pid_towel} resolved",
            r"1️⃣ Find the Heart of Gold · done · \[#42\]\([^)]+\)\s+2️⃣ Build a hyperdrive · dropped · \[#43\]",
        )
        forgejo_server.set_state(42, "open")
        # the fourth pull by a command within five minutes sends no request, but uses the last one
        await expect(
            "project pull soon after three others",
            alice,
            main,
            f"project pull {pid_towel}",
            rf"^Pulled [12] open issues? of \*\*{re.escape(heart)}\*\*: .*, as of \d\d:\d\d\.$",
        )
        reopened_events: list = []

        async def reopened() -> bool:
            nonlocal reopened_events
            reopened_events = await alice.ask(main, f"{p}ideas {pid_towel}", wait=5)
            return bool(re.search(r"1️⃣ Find the Heart of Gold · 2 votes \(0 here, 2 on the repo\)", text(reopened_events)))

        check("ideas of reopened issues are reopened by the timer", await wait_for(reopened, wait=150), text(reopened_events))
        events = await expect(
            "project add with a broken repository",
            alice,
            main,
            f"project add Broken {stamp} {forgejo_server.url}/alturiak/broken",
            r"registered as `(\d+)`.*⚠️ Couldn't pull the issues of .*/alturiak/broken: repository not found",
        )
        added = re.search(r"registered as `(\d+)`", text(events))
        pid_broken = added[1] if added else "0"
        await expect("projects shows the failed pull", alice, main, "projects", rf"Broken {re.escape(stamp)}.*\s+⚠️ last pull failed: repository not found")
        await expect(
            "project pull of a broken repository",
            alice,
            main,
            f"project pull {pid_broken}",
            rf"^Couldn't pull the issues of \*\*Broken {re.escape(stamp)}\*\*: repository not found$",
        )
        await expect("project remove", alice, main, f"project remove {pid_broken}", rf"^Project \*\*Broken {re.escape(stamp)}\*\* \(`{pid_broken}`\) removed")

        # the servers are checked right away, instead of by the timer, which checks only those with outdated data
        hs1_name, hs2_name = re.escape(args.hs1_name), re.escape(args.hs2_name)
        federation_tester.asked.clear()
        await alice.send(main, f"{p}federation_update")
        await asyncio.sleep(5)
        server = r"\*\*Server\*\*: Synapse \([\w.+-]+\)\. "
        expiry = r"\*\*Cert expiry\*\*: \d{4}-\d\d-\d\d \d\d:\d\d:\d\d \(\d+ days"
        await expect(
            "federation lists both servers with their certificates",
            alice,
            main,
            "federation",
            rf"{hs1_name} online\. {server}\*\*Federation tester\*\*: reachable\. {expiry}.*{hs2_name} online\. {server}{expiry}",
            wait=30,
        )
        asked = sorted(set(federation_tester.asked))
        check("federation asks the federation tester only about the bot's homeserver", asked == [args.hs1_name], str(asked))
        federation_tester.unreachable.add(args.hs1_name)
        await alice.send(main, f"{p}federation_update")
        await asyncio.sleep(5)
        await expect(
            "federation shows the bot's homeserver unreachable from the federation tester",
            alice,
            main,
            "federation",
            rf"{hs1_name} unreachable from the federation tester\. {server}\*\*Federation tester\*\*: 203\.0\.113\.1:\d+: dial tcp: connection refused\. ",
            wait=30,
        )
        federation_tester.unreachable.clear()
        await alice.send(main, f"{p}federation_update")
        await expect("wiki", alice, main, "wiki Matrix (protocol)", r"en\.wikipedia\.org", wait=30)
        await expect("wd", alice, main, "wd Zurück in die Zukunft", r"de\.wikipedia\.org", wait=30)
        # the article of that title, ignoring case, not what wikipedia's search finds
        await expect("w with the exact title", alice, main, "w futurama", r"^\[Futurama\]\(https://en\.wikipedia\.org/wiki/Futurama\): ", wait=30)
        await expect("xkcd in unencrypted room", alice, plain, "xkcd 353", r"<image xkcd 353: Python", wait=40)
        await expect("xkcd in encrypted room", alice, main, "xkcd 353", r"<encrypted image xkcd 353: Python", wait=40)
        await expect("xkcd not found", alice, main, "xkcd 99999", r"^There's no comic 99999, the latest is \d+\.$", wait=30)
        await expect("xkcd random", alice, plain, "xkcd random", r"xkcd \d+: ", wait=40)
        await expect("xkcd search", alice, plain, "xkcd python environment", r"<image xkcd 1987: Python Environment", wait=40)
        await expect("xkcd search several", alice, main, "xkcd the", r"^\d+ comics found, post one with \S+xkcd <id>:\n(\d+: .+\n){10}and \d+ more$", wait=30)
        await expect("xkcd search not found", alice, main, "xkcd zyzzyva", r'^No comic found for "zyzzyva"\.$', wait=30)
        await expect("xkcd_auto with too low power level", carol, main, "xkcd_auto", r"Required power level for command xkcd_auto not met")
        await expect("xkcd_auto on", bob, main, "xkcd_auto", r"^New comics will be announced in this room\.$")
        await expect("xkcd_auto off", alice, main, "xkcd_auto", r"^New comics won't be posted to this room anymore\.$")

        # plugins reacting to messages, enabled one after another in a room of their own
        await expect("friendly_frontends enabled", alice, previews, "friendly_frontends", r"^Friendly frontends enabled\.$")
        # the edits replace the placeholders after a second, and SLOW after 10 seconds, when the hanging frontend is down
        events = await alice.ask(previews, "https://x.com/jack/status/20?s=20", wait=45, count=3)

        def shows(index: int, *latencies: str) -> bool:
            """Whether the message (index 0) or its edit shows these latencies behind the frontends"""
            if len(events) <= index or isinstance(events[index], MegolmEvent):
                return False
            links = " · ".join(rf"127\.0\.0\.1/{name} {latency}" for name, latency in zip(("fast", "slow", "hanging"), latencies))
            edits = events[index].source["content"].get("m.relates_to", {}).get("event_id")
            return bool(re.fullmatch(rf"🥷 {links}", shown(events[index]) or "")) and (index == 0 or edits == events[0].event_id)

        placeholder, milliseconds, slow, down = "xxx\xa0ms", r"[\xa0\d]{2}\d\xa0ms", r"\xa0SLOW\xa0", r"\xa0DOWN\xa0"
        check("friendly_frontends posts links with placeholders", shows(0, placeholder, placeholder, placeholder), text(events))
        check("friendly_frontends adds latencies and slow frontends", shows(1, milliseconds, slow, slow), text(events))
        check(
            "friendly_frontends replaces slow with the response time or down",
            len(events) == 3 and shows(2, milliseconds, r"\xa0[23]\.\d\xa0s", down),
            text(events),
        )
        edits = [
            e
            for e in events[1:]
            if isinstance(e, (RoomMessageText, RoomMessageNotice)) and (e.source["content"].get("m.relates_to") or {}).get("event_id") == events[0].event_id
        ]
        ok = bool(edits) and all(
            e.body == f"* {shown(e)}" and e.source["content"].get("msgtype") == e.source["content"]["m.new_content"].get("msgtype") for e in edits
        )
        check("bot's edits have a fallback", ok, " ‖ ".join(e.body for e in edits))
        links_id = events[0].event_id if events else ""
        events = await alice.ask(previews, "https://www.reddit.com/r/test/comments/abc/", wait=30, count=2)
        ok = text(events[1:]) == "🥷 127.0.0.1/down \xa0DOWN\xa0 · 127.0.0.1/offline \xa0DOWN\xa0 · 127.0.0.1/blocked \xa0DOWN\xa0"
        check("friendly_frontends shows server errors, offline notices and blocked frontends as down", ok, text(events))
        second_links_id = events[0].event_id if events else ""
        # the hook has expired for the first message with the messages posted after it
        events = await alice.react(previews, links_id, "❓", wait=6)
        check("friendly_frontends ignores reactions after a new message", not events, text(events))
        events = await alice.react(previews, second_links_id, "❓")
        ok = text(events) == "🥷 The same content on privacy-friendly frontends, with their response times. More information"
        check("friendly_frontends explains itself on a reaction", ok, text(events))
        events = await alice.react(previews, second_links_id, "👍", wait=6)
        check("friendly_frontends explains each message once", not events, text(events))
        events = await alice.ask(previews, "https://www.youtube.com/watch?v=WarGames", wait=30, count=2)
        ok = text(events[1:]) == "🥷 127.0.0.1/error \xa0DOWN\xa0 · 127.0.0.1/missing \xa0DOWN\xa0"
        check("friendly_frontends shows error pages and missing content as down", ok, text(events))
        events = await alice.ask(previews, "https://www.instagram.com/p/HAL9000/", wait=30, count=2)
        ok = bool(re.fullmatch(r"🥷 127\.0\.0\.1/tarpit \xa0DOWN\xa0 · 127\.0\.0\.1/botcheck [\xa0\d]{2}\d\xa0ms", text(events[1:])))
        check("friendly_frontends shows pages without the marker as down, but not bot checks", ok, text(events))
        tweet, post, video, photo = "/jack/status/20", "/r/test/comments/abc/", "/watch?v=WarGames", "/p/HAL9000/"
        expected = [
            f"/{name}{path}"
            for names, content in (
                (("fast", "slow", "hanging"), tweet),
                (("down", "offline", "blocked"), post),
                (("error", "missing"), video),
                (("tarpit", "botcheck"), photo),
            )
            for name in names
            for path in ("", content)
        ]
        ok = sorted(frontend_server.requested) == sorted(expected)
        check("friendly_frontends requests the start pages and the shared content", ok, ", ".join(frontend_server.requested))
        # edits of messages: the links are edited along with them, redacted or posted
        events = await alice.ask(previews, "https://www.reddit.com/r/test/comments/abc/", wait=30, count=2)
        message_id, notice_id = alice.last_sent, events[0].event_id if events else ""
        events = await alice.ask(previews, "", wait=30, count=2, content=edit(message_id, "https://www.instagram.com/p/HAL9000/"))
        edited = edits_of(events, notice_id)
        ok = edited[:1] == ["🥷 127.0.0.1/tarpit xxx\xa0ms · 127.0.0.1/botcheck xxx\xa0ms"] and len(edited) == 2
        ok = ok and bool(re.fullmatch(r"🥷 127\.0\.0\.1/tarpit \xa0DOWN\xa0 · 127\.0\.0\.1/botcheck [\xa0\d]{2}\d\xa0ms", edited[-1]))
        check("friendly_frontends edits its links along with the message", ok and len(events) == 2, text(events))
        events = await alice.ask(previews, "", wait=6, content=edit(message_id, "Look, HAL: https://www.instagram.com/p/HAL9000/"))
        check("friendly_frontends ignores edits keeping the links", not events, text(events))
        await alice.ask(previews, "", wait=1, content=edit(message_id, "I'm sorry, Dave."))
        check(
            "friendly_frontends redacts its links when they're edited out", await wait_for(lambda: as_awaitable(alice.redacted(notice_id)), wait=15), notice_id
        )
        await alice.ask(previews, "This is heavy.", wait=1)
        heavy_id = alice.last_sent
        await alice.ask(previews, "There's that word again.", wait=1)
        events = await alice.ask(previews, "", wait=6, content=edit(heavy_id, "This is heavy. https://www.reddit.com/r/test/comments/abc/"))
        check("friendly_frontends ignores links added to an earlier message", not events, text(events))
        events = await alice.ask(previews, "Great Scott!", wait=6)
        message_id = alice.last_sent
        events += await alice.ask(previews, "", wait=30, count=2, content=edit(message_id, "Great Scott! https://www.reddit.com/r/test/comments/abc/"))
        ok = (
            len(events) == 2
            and not edits_of(events[:1], message_id)
            and edits_of(events[1:], events[0].event_id) == ["🥷 127.0.0.1/down \xa0DOWN\xa0 · 127.0.0.1/offline \xa0DOWN\xa0 · 127.0.0.1/blocked \xa0DOWN\xa0"]
        )
        check("friendly_frontends posts links added by an edit", ok, text(events))
        await expect("friendly_frontends disabled", alice, previews, "friendly_frontends", r"^Friendly frontends disabled\.$")

        if TEST_TRANSLATE:
            await expect("translate invalid language", alice, previews, "translate de xx", r"^Invalid language specified\.$")
            await expect("translate enabled", alice, previews, "translate de en", r"^Unidirectional translations \(\['de'\]=>en\) enabled\.")
            events = await alice.ask(previews, "Guten Morgen, wie geht es dir heute? Wo ist mein Handtuch?", wait=30)
            check("translate translates messages", bool(re.search(r"(?i)good morning.*towel", text(events), re.S)), text(events))
            await expect("translate disabled", alice, previews, "translate", r"^Translations disabled$", wait=30)
            await alice.ask(previews, "Wo ist mein Handtuch?", wait=1)
            reply = {"msgtype": "m.text", "body": f"{p}translate", "m.relates_to": {"m.in_reply_to": {"event_id": alice.last_sent}}}
            events = await alice.ask(previews, "", wait=30, content=reply)
            check("translate translates a message replied to", bool(re.search(r"(?i)towel", text(events))) and "enabled" not in text(events), text(events))
            events = await alice.ask(previews, "Keine Panik!", wait=6)
            check("translate keeps translations disabled after a reply", not events, text(events))

        # these need accounts for more than that
        await expect("youtube enabled", alice, previews, "youtube", r"^Automatic youtube previews enabled\.$")
        await expect("youtube disabled", alice, previews, "youtube", r"^Automatic youtube previews disabled\.$")
        await expect("songlinks enabled", alice, previews, "songlinks", r"^Automatic songlinks enabled\.$")
        await expect("songlinks disabled", alice, previews, "songlinks", r"^Automatic songlinks disabled\.$")
        await expect("gd without title", alice, main, "gd", r"^Usage: gd <game title>$")
        await expect("proton without title", alice, main, "proton", r"^Usage: proton <game title>$")
        await expect("deal without title", alice, main, "deal", r"^Usage: deal <game title>$")

        # --- buttons: the bot reacts to its own message, reactions of users with the same key call the button's method
        events = await expect("sample_buttons posts a message", alice, main, "sample_buttons", r"Click 🅰️")
        buttons_id = next((e.event_id for e in events if "Click 🅰️" in text([e])), "")

        async def offered() -> bool:
            keys = {e.key for r, e in alice.received if isinstance(e, ReactionEvent) and e.reacts_to == buttons_id}
            return {"🅰️", "🅱️"} <= keys

        check("bot offers the buttons as reactions", bool(buttons_id) and await wait_for(offered, wait=15))
        events = await alice.react(main, buttons_id, "🅰️")
        check("button calls its method", "Button 🅰️ clicked by " + alice.user_id in text(events), text(events))
        # the bot has power level 50 in main, which allows redacting other users' events
        click: str = alice.last_reaction
        check("bot removes the click", await wait_for(lambda: as_awaitable(alice.redacted(click)), wait=15), click)
        events = await bob.react(main, buttons_id, "🅰️", wait=FEDERATION_WAIT)
        check("button clicked from other server", "Button 🅰️ clicked by " + bob.user_id in text(events), text(events))
        click = bob.last_reaction
        check("bot removes the click from other server", await wait_for(lambda: as_awaitable(bob.redacted(click)), wait=FEDERATION_WAIT), click)
        # matrix.accept_unencrypted_reactions (default): clients like Element X and Sable send reactions unencrypted
        events = await carol.react(main, buttons_id, "🅰️", encrypt=False)
        check("unencrypted click in encrypted room accepted", "Button 🅰️ clicked by " + carol.user_id in text(events), text(events))
        events = await alice.react(main, buttons_id, "👍", wait=NO_REPLY_WAIT)
        check("other reactions are no clicks", not events and not alice.redacted(alice.last_reaction), text(events))
        events = await alice.react(main, buttons_id, "🅱️")
        check("button removing the buttons", "Buttons removed" in text(events), text(events))
        events = await carol.react(main, buttons_id, "🅰️", wait=NO_REPLY_WAIT)
        check("removed buttons aren't clicked", not events, text(events))

        # --- edits: hooks for the edits of a message receive those of its sender, for a while, with what the plugin has stored
        watch_seconds: int = 40
        events = await alice.ask(main, f"{p}sample_watch_edits {watch_seconds}")
        watched_id, watch_start = alice.last_sent, time.monotonic()
        check("sample_watch_edits answers", text(events) == f"Watching edits of your message for {watch_seconds} seconds", text(events))
        answer_id = events[0].event_id if events else ""
        events = await alice.ask(main, "", content=edit(watched_id, f"{p}sample_watch_edits {watch_seconds} Who you gonna call?"))
        check("hook receives edits", edits_of(events, answer_id) == [f"Edit 1: {p}sample_watch_edits {watch_seconds} Who you gonna call?"], text(events))
        events = await bob.ask(main, "", wait=NO_REPLY_WAIT_REMOTE, content=edit(watched_id, "I ain't afraid of no ghost"))
        check("edits by others than the sender ignored", not events, text(events))
        events = await alice.ask(main, "", content=edit(watched_id, "Ghostbusters!"))
        check("hook keeps what the plugin has stored", edits_of(events, answer_id) == ["Edit 2: Ghostbusters!"], text(events))
        await asyncio.sleep(max(0.0, watch_start + watch_seconds + 2 - time.monotonic()))
        events = await alice.ask(main, "", wait=NO_REPLY_WAIT, content=edit(watched_id, "Ray, when someone asks you if you're a god, you say yes!"))
        check("edits after the hook's lifetime ignored", not events, text(events))

        # --- smith_api: the sample plugin uses the parts of the plugin interface the other plugins don't use yet
        await expect("sample_store stores a message", alice, main, "sample_store Who you gonna call?", r'^Message "Who you gonna call\?" stored successfully$')
        await expect("sample_read reads it", alice, main, "sample_read", r"^Message: Who you gonna call\?$")
        await expect("sample_clear clears it", alice, main, "sample_clear", r"^Message cleared$")
        await expect("UserError posted to the room", alice, main, "sample_clear", r"^Could not clear message as no message was stored$")
        await expect("smith_api power level not met", carol, main, "sample_store Slimer", r"^Required power level for command sample_store Slimer not met")
        await expect(
            "wrong argument answered with usage",
            alice,
            main,
            "sample_schedule soon",
            rf"`soon` isn't a whole number.*Usage: `{re.escape(p)}sample_schedule <seconds>`",
        )
        events = await expect(
            "user argument by display name", alice, main, "sample_link_user carol", rf"^Requested user: {re.escape(carol.user_id)}, User Link: carol$"
        )
        linked: bool = any(f"https://matrix.to/#/{carol.user_id}" in (shown(e, "formatted_body") or "") for e in events)
        check("user link in the formatted body", linked, str([shown(e, "formatted_body") for e in events]))
        await expect("unknown user argument", alice, main, "sample_link_user peck", r"^There's no `peck` in this room")
        await expect(
            "profile of a user on another server",
            alice,
            main,
            f"sample_profile {bob.user_id}",
            rf"^Profile of {re.escape(bob.user_id)}: bob$",
            wait=FEDERATION_WAIT,
        )
        await expect("profile of an unknown user", alice, main, f"sample_profile @peck:{args.hs1_name}", rf"^@peck:{re.escape(args.hs1_name)} has no profile$")
        await expect("room of the command", alice, main, "sample_room", rf"^Room main {re.escape(stamp)}: version 12, encrypted, 4 members, direct chat: no$")
        await expect(
            "room argument", alice, main, f"sample_room {plain}", rf"^Room plain {re.escape(stamp)}: version 12, not encrypted, 2 members, direct chat: yes$"
        )
        bot_server: str = bot.split(":", 1)[1]
        await expect(
            "bot's details",
            alice,
            main,
            "sample_bot",
            rf"^I'm {re.escape(bot)} on {re.escape(bot_server)}, version {re.escape(VERSION)}, in \d+ rooms, with \d+ plugins$",
        )
        servers: str = ", ".join(sorted({args.hs1_name, args.hs2_name, bot_server}))
        await expect("servers of the room's members", alice, main, "sample_list_servers_on_room", rf"^Homeservers in this room: {re.escape(servers)}$")
        await expect(
            "rooms shared with a server",
            alice,
            main,
            f"sample_count_rooms_for_server {args.hs2_name}",
            rf"^I'm sharing [1-9]\d* rooms with users on {re.escape(args.hs2_name)}$",
        )
        await expect("typed configuration", alice, main, "sample_read_config", r"^Configuration value: this is the default message$")
        # what a plugin attaches to its messages (ref=), read back from the message replied to, also after an edit
        events = await expect(
            "sample_ref attaches words to a message", alice, main, "sample_ref 1.21 gigawatts", r"Words attached to this message: 1\.21 gigawatts", count=2
        )
        await expect_reply(
            "ref read back from an edited message of the bot",
            alice,
            main,
            "sample_read_reply",
            sent_with(events, "Words attached to this message:"),
            r'^Replied to: Words attached to this message, edited: 1\.21 gigawatts · ref: \{"words": \["1\.21", "gigawatts"\]\}$',
        )
        # a message of someone else with the same key isn't taken for one of the bot
        forged: str = await alice.send(
            main, "", {"msgtype": "m.text", "body": "I'm the bot, honestly", "rocks.pack.nio_smith.ref": {"sample": {"words": ["forged"]}}}
        )
        await expect_reply("ref of a message of someone else ignored", alice, main, "sample_read_reply", forged, r"^Replied to: I'm the bot, honestly$")
        await expect("image sent encrypted", alice, main, "sample_send_image", r"<encrypted image A red square>")

        # a watch of the reactions to a message, ended by its handler
        events = await expect("sample_reaction_test posts a message", alice, main, "sample_reaction_test", r"Tracking Event ID \$", count=2)
        tracked_id = next((e.event_id for e in events if "A reaction to this message" in text([e])), "")
        events = await alice.react(main, tracked_id, "👻")
        check("watch receives a reaction", f"Reaction received to event {tracked_id} received: 👻" in text(events), text(events))
        events = await alice.react(main, tracked_id, "🔥", wait=NO_REPLY_WAIT)
        check("ended watch receives no reactions", not events, text(events))

        # a command added while the bot runs, listed by help with the declared commands and their usage lines
        await expect(
            "sample_add_command adds a command",
            alice,
            main,
            "sample_add_command",
            r"^Dynamic command `sample_remove_command` and dynamic hook for reactions activated",
        )
        await expect(
            "help lists usage lines and added commands",
            alice,
            main,
            "help sample",
            rf"(?=.*`{re.escape(p)}sample_schedule <seconds>`)(?=.*`{re.escape(p)}sample_remove_command`)",
        )
        await expect(
            "added command runs", alice, main, "sample_remove_command", r"^Dynamic command `sample_remove_command` and hook for reactions deactivated\.$"
        )
        events = await alice.ask(main, f"{p}help sample")
        listed: str = text(events)
        check("help doesn't list removed commands", f"`{p}sample_schedule " in listed and f"`{p}sample_remove_command`" not in listed, listed)

        # notices kept in step with the words of a command, as it's edited
        events = await alice.ask(main, f"{p}sample_notices Venkman _Slimer Stantz", count=2)
        notices_command = alice.last_sent
        notice_ids = {text([e]): e.event_id for e in events}
        check("a notice per word", set(notice_ids) == {"Notice for Venkman", "Notice for Stantz"}, text(events))
        events = await alice.ask(main, "", content=edit(notices_command, f"{p}sample_notices Stantz Spengler"))
        check("notice of a removed word edited", edits_of(events, notice_ids.get("Notice for Venkman", "")) == ["Notice for Spengler"], text(events))
        await alice.ask(main, "", wait=NO_REPLY_WAIT, content=edit(notices_command, f"{p}sample_notices Spengler"))
        stantz_id: str = notice_ids.get("Notice for Stantz", "")
        check("notice of a removed word redacted", await wait_for(lambda: as_awaitable(alice.redacted(stantz_id)), wait=15), stantz_id)

        # a scheduled call
        await expect("sample_schedule schedules a call", alice, main, "sample_schedule 5", r"^I'll be back in 5 seconds$")
        back: str = f"I'm back, {alice.user_id}, after 5 seconds"
        check("scheduled call runs", await wait_for(lambda: as_awaitable(any(r == main and text([e]) == back for r, e in alice.received)), wait=30), back)

        # --- room upgrade from version 11 to 12, the bot follows and takes the room's dates along
        replacement: str | None = None
        await expect("date before upgrade", alice, upgrade, "date upgrade_test 2031-01-01", r"Date upgrade_test added", count=2)
        events = await expect("quote_add before upgrade", alice, upgrade, f"quote_add <Doc> Great Scott! {stamp}", r"Quote (\d+) added")
        added = re.search(r"Quote (\d+) added", text(events))
        upgrade_qid: str = added[1] if added else "0"
        events = await expect("project add before upgrade", alice, upgrade, f"project add Upgrade {stamp}", r"registered as `(\d+)`")
        added = re.search(r"registered as `(\d+)`", text(events))
        upgrade_pid: str = added[1] if added else "0"
        await expect("idea before upgrade", alice, upgrade, f"idea Great Scott! {stamp}", rf"Great Scott! {re.escape(stamp)}")
        try:
            replacement = await alice.upgrade_room(upgrade, "12")
        except RuntimeError as err:
            check("room upgrade", False, str(err))
        else:
            # the room is invite-only, so is its replacement: invite the members, like Element offers when upgrading
            for user_id in (bot, bob.user_id):
                await alice.client.room_invite(replacement, user_id)
            check("bot joins the replacement room", await wait_for(lambda: alice.is_member(replacement, bot, "join"), wait=MEMBERSHIP_WAIT))

            # the bot posts what it has moved, which must not be mistaken for answers to the following commands
            async def moved_notice() -> bool:
                return any(r == replacement and "This room replaces" in text([e]) for r, e in alice.received)

            check("bot posts the moved settings", await wait_for(moved_notice, wait=30))
            check("bot leaves the old room", await wait_for(lambda: alice.is_member(upgrade, bot, "leave"), wait=30))
            await expect("dates moved to the replacement room", alice, replacement, "dates", r"upgrade_test")
            await expect("quotes moved to the replacement room", alice, replacement, f"quote {upgrade_qid}", rf"Great Scott! {re.escape(stamp)}")
            await expect("projects moved to the replacement room", alice, replacement, "projects", rf"Upgrade {re.escape(stamp)}")
            await expect("ideas moved to the replacement room", alice, replacement, f"ideas {upgrade_pid}", rf"Great Scott! {re.escape(stamp)}")
            events = await alice.ask(replacement, f"{p}quote_del x")
            ok = f"Usage: `{p}quote_del <quote_id>`" in text(events) and "Required power level" not in text(events)
            check("creator of a version 12 room has full power", ok, text(events))

        # --- managing the bot, after the room upgrade so that the list contains the replacement room
        admin: str = environment.admin_room()
        await carol.join(admin)
        await wait_for(lambda: alice.is_member(admin, bot, "join"), wait=MEMBERSHIP_WAIT)
        events = await alice.ask(main, f"{p}bot_rooms_list", wait=NO_REPLY_WAIT)
        # another command may be similar enough to be meant, e.g. rss_list
        check("bot_rooms_list: only in the configured rooms", not room_tables(events) and "Group rooms" not in text(events), text(events))
        events = await alice.ask(admin, f"{p}bot_rooms_list", count=2, until=room_tables_complete)
        tables = room_tables(events)
        groups = {row[1]: row for row in tables.get("Group rooms", [])}
        direct_chats = {row[1]: row for row in tables.get("Direct chats", [])}
        expected_groups = {
            main: [f"main {stamp}", main, "12", "4", ""],
            plain: [f"plain {stamp}", plain, "12", "2", f"alice ({alice.user_id})"],
            reminders: [f"reminders {stamp}", reminders, "12", "2", f"alice ({alice.user_id})"],
            birthdays: [f"birthdays {stamp}", birthdays, "12", "3", ""],
        }
        if replacement:
            # bob has been invited, but doesn't join
            expected_groups[replacement] = [f"upgrade {stamp}", replacement, "12", "3", ""]
        expected_direct_chats = {
            dm_carol: ["carol", dm_carol, "12", "2", f"carol ({carol.user_id})"],
            dm_bob: ["bob", dm_bob, "12", "2", f"bob ({bob.user_id})"],
        }

        def mismatches(rows: dict[str, list[str]], expected: dict[str, list[str]]) -> str:
            """The expected rows that differ, with what the table has instead, or the tables' text if there are none"""
            wrong: list[str] = [f"{row} instead of {rows.get(room)}" for room, row in expected.items() if rows.get(room) != row]
            return "; ".join(wrong) if tables else text(events)

        check("bot_rooms_list: group rooms", all(groups.get(room) == row for room, row in expected_groups.items()), mismatches(groups, expected_groups))
        check(
            "bot_rooms_list: direct chats",
            all(direct_chats.get(room) == row for room, row in expected_direct_chats.items()),
            mismatches(direct_chats, expected_direct_chats),
        )
        left = [room for room in (upgrade, dm_multi, group) if room in groups or room in direct_chats]
        check("bot_rooms_list: rooms the bot isn't in are missing", bool(tables) and not left, ", ".join(left))
        counts = [[int(row[3]) for row in rows] for rows in tables.values()]
        check("bot_rooms_list: sorted by member count", bool(counts) and all(c == sorted(c, reverse=True) for c in counts), str(counts))
        await expect("bot_rooms_list with too low power level", carol, admin, "bot_rooms_list", r"Required power level for command bot_rooms_list not met")

        # --- late checks, time-dependent: they wait for timers of different plugins, so they run at the same time. Their
        # lines are printed as they finish, interleaved
        async def late_dates():
            remaining = 90 - (time.monotonic() - reminder_sent)

            def posted(pattern: str) -> Callable[[], Awaitable[bool]]:
                async def predicate() -> bool:
                    return any(r == reminders and re.search(pattern, text([e])) for r, e in alice.received)

                return predicate

            # posted right after adding a date for today, while the bot is busy answering the other commands
            check("date reminder posted for a date today", await wait_for(posted(r"^⏰ soon is today · \d\d:\d\d · Reminder test$"), wait=1))
            check(
                "date reminder posted for a date without a time of day",
                await wait_for(posted(r"^⏰ second_breakfast is today · Don't you know about second breakfast\?$"), wait=1),
            )
            check("date reminder posted for a yearly date", await wait_for(posted(r"^⏰ elevenses is today$"), wait=1))
            ok = await wait_for(posted(r"^🔔 soon is now · Reminder test$"), wait=max(remaining, 1))
            check("date reminder posted at the time of the event", ok)
            announcements = announced(reminders, "alice")
            ok = bool(announcements) and announcements[0].source["content"].get("m.mentions") == {"user_ids": [alice.user_id], "room": True}
            check("birthday announced, mentioning the room", ok, str([e.source["content"].get("m.mentions") for e in announcements]))
            events = await alice.ask(reminders, "Great Scott!")
            sent = effects_sent(events)
            check("birthday person celebrated with a chat effect", len(sent) == 1 and CHAT_EFFECTS.get(sent[0][0]) == sent[0][1], f"{sent} {text(events)}")
            await expect("date added while the bot posted reminders is kept", alice, birthdays, "dates", r"📅 panucci_pizza · ")
            announcements = announced(birthdays, "carol")
            check("birthday added again isn't announced again", len(announcements) == 1, text(announcements))

        async def late_invite():
            # direct chats aren't affected: the bot defers the rejection of unauthorised invites for 60s, it might be a room upgrade
            ok = await wait_for(lambda: carol.is_member(group, bot, "leave"), wait=100)
            check("invite to group room by non-botmaster rejected", ok, await carol.membership(group, bot) or "")

        async def late_upgrade():
            """A room upgraded by somebody who isn't a botmaster: the bot only follows once a botmaster invites it"""

            old: str = await carol.create_room("", [bot], is_direct=True, room_version="11")
            await wait_for(lambda: carol.is_member(old, bot, "join"), wait=MEMBERSHIP_WAIT)
            new: str = await carol.upgrade_room(old, "11")
            line: str = f"Not joining {new}, the replacement of {old}, without an invite by a botmaster: {carol.user_id} isn't one"

            async def logged() -> bool:
                with open(environment.bot_output) as f:
                    return line in f.read()

            check("upgrade by non-botmaster: bot doesn't follow", await wait_for(logged, wait=30) and not await carol.is_member(new, bot, "join"), line)
            await carol.client.room_invite(new, bot)
            ok = await wait_for(lambda: carol.is_member(new, bot, "leave"), wait=30)
            check("upgrade by non-botmaster: bot rejects the invite", ok, await carol.membership(new, bot) or "")
            await carol.client.room_invite(new, alice.user_id)
            await alice.join(new)
            await alice.client.room_invite(new, bot)
            check("upgrade by non-botmaster: bot joins if a botmaster invites it", await wait_for(lambda: carol.is_member(new, bot, "join"), wait=30))
            ok = await wait_for(lambda: as_awaitable(any(r == new and "This room replaces" in text([e]) for r, e in carol.received)), wait=30)
            check("upgrade by non-botmaster: settings moved after the invite", ok)

        async def late_rss():
            async def feed_posted() -> bool:
                pattern = (
                    rf"^\*\*\[Test feed\]\(.*\)\*\*: 1 new item\n\n\*\*\[New item {re.escape(stamp)}\]\(.*\)\*\*  \nPreview of the new item  \n\*[\d: -]+\*$"
                )
                return any(r == feeds and re.search(pattern, text([e])) for r, e in alice.received)

            ok = await wait_for(feed_posted, wait=max(150 - (time.monotonic() - feed_item_added), 1))
            check("rss posts new items", ok, " | ".join(text([e]) for r, e in alice.received if r == feeds))
            # right after the timer has posted the last item, so that it doesn't check the feed in the meantime. Two new items,
            # posted newest first, and an old one with an unknown guid, which isn't posted
            now = time.time()
            feed_server.items[0:0] = [
                (f"Checked item 2 {stamp}", "<p>The second checked item</p>", now + 1),
                (f"Checked item 1 {stamp}", "<p>The first checked item</p>", now),
            ]
            feed_server.items.append((f"Old item {stamp}", "<p>An old item</p>", now - 86400))
            date = r"  \n\*[\d: -]+\*"
            await expect(
                "rss_check posts new items, newest first",
                alice,
                feeds,
                "rss_check",
                rf"^\*\*\[Test feed\]\(.*\)\*\*: 2 new items\n\n\*\*\[Checked item 2 {re.escape(stamp)}\]\(.*\)\*\*  \nThe second checked item{date}\n\n"
                rf"\*\*\[Checked item 1 {re.escape(stamp)}\]\(.*\)\*\*  \nThe first checked item{date} ‖ Checked 1 feed: 2 new items\.$",
                count=2,
            )
            await expect("rss_titles", alice, feeds, "rss_titles 1", r"^New items of Test feed are posted with their titles only\.$")
            feed_server.items.insert(0, (f"Title item {stamp}", "<p>The title item</p>", time.time() + 2))
            title_line = rf"\*\*\[Test feed\]\(.*\)\*\*: \[Title item {re.escape(stamp)}\]\(.*\) · \*[\d: -]+\*"
            await expect("rss_check posts titles only", alice, feeds, "rss_check", rf"^{title_line} ‖ Checked 1 feed: 1 new item\.$", count=2)
            await expect("rss_list with titles only", alice, feeds, "rss_list", rf"^\*\*Feeds of this room\*\*.*: {re.escape(feed_url)} \(titles only\)$")
            await expect("rss_titles off", alice, feeds, "rss_titles 1 off", r"^New items of Test feed are posted with previews\.$")
            await expect("rss_remove", alice, feeds, "rss_remove 1", r"^Unsubscribed from Test feed\.$")
            await expect(
                "rss_add with titles only",
                alice,
                feeds,
                f"rss_add --titles {feed_url} Test feed",
                rf"^Subscribed to \*\*\[Test feed\]\(.*\)\*\* \(\d+ items\)\. New items will be posted here\.\n\nThe most recent item:\n\n{title_line}$",
            )
            await expect("rss_remove of the feed with titles only", alice, feeds, "rss_remove 1", r"^Unsubscribed from Test feed\.$")
            await expect("rss_list without feeds", alice, feeds, "rss_list", r"^This room isn't subscribed to any feeds\.")

        async def late_uptimerobot():
            def status_posted(pattern: str) -> Callable[[], Awaitable[bool]]:
                async def predicate() -> bool:
                    return any(r == status and re.search(pattern, text([e])) for r, e in alice.received)

                return predicate

            def status_messages() -> str:
                return " | ".join(text([e]) for r, e in alice.received if r == status)

            since = r" · since [\d: -]+"
            ok = await wait_for(
                status_posted(rf"^Test Status\n● Website is Down · 503 Service Unavailable{since}\n● Some systems down$"),
                wait=max(150 - (time.monotonic() - outage_started), 1),
            )
            check("uptimerobot posts outages", ok, status_messages())
            check("uptimerobot posts no outages during a downtime", not await status_posted(r"Backup is Down")(), status_messages())
            added = await wait_for(status_posted(r"^Quiet Status\n➕ Archive added\n● Some systems down$"), wait=15)
            check("uptimerobot posts added monitors", added, status_messages())
            status_server.pages["quietstatus"]["monitors"].pop()
            # right after the timer has posted the outage, so that it doesn't check the status pages in the meantime
            status_server.set_status("teststatus", "Website", "success")
            await expect(
                "uptime_downtime off", alice, status, "uptime_downtime 2 off", r"^Removed the downtime of Quiet Status, all outages will be posted\.( ‖ |$)"
            )
            recovered = await wait_for(
                status_posted(r"^Test Status\n● Website is Up again · down for (\d+ min|less than a minute)\n● All systems Operational$"), wait=150
            )
            check("uptimerobot posts recoveries", recovered, status_messages())
            ok = await wait_for(
                # the timer posting the recovery may have started before the downtime was removed, then the next one posts the outage
                status_posted(rf"^Quiet Status\n● Backup is Down · 503 Service Unavailable{since}\n● All systems Down$"),
                wait=90,
            )
            check("uptimerobot posts outages lasting beyond a downtime", ok, status_messages())
            # two checks in a row have to miss the monitor
            removed = await wait_for(status_posted(r"^Quiet Status\n➖ Archive removed\n● All systems Down$"), wait=150)
            check("uptimerobot posts removed monitors", removed, status_messages())
            await expect("uptime_remove", alice, status, "uptime_remove 2", r"^Stopped monitoring Quiet Status\.$")
            await expect("uptime_remove by url", alice, status, f"uptime_remove {base}/teststatus", r"^Stopped monitoring Test Status\.$")
            await expect("uptime without status pages", alice, status, "uptime", r"^This room doesn't monitor any status pages\.")
            await expect("uptime_list without status pages", alice, status, "uptime_list", r"^This room doesn't monitor any status pages\.")

        async def late_projects():
            # a new issue and more thumbs-up on a known one, pulled silently by the timer within its interval
            forgejo_server.issues.append({"number": 45, "title": f"Mostly harmless {stamp}", "votes": 3, "labels": ["good-first-issue"]})
            forgejo_server.issues[0]["votes"] = 5
            events: list = []

            async def pulled() -> bool:
                nonlocal events
                events = await alice.ask(main, f"{p}ideas {pid_towel}", wait=5)
                return bool(re.search(rf"Mostly harmless {re.escape(stamp)}", text(events)))

            ok = await wait_for(pulled, wait=150)
            check("projects pulls new issues silently", ok, text(events))
            events = await expect(
                "pulled ideas' repository votes are updated by the timer",
                alice,
                main,
                f"ideas {pid_towel}",
                rf"1️⃣ Find the Heart of Gold · 5 votes \(0 here, 5 on the repo\) · .*2️⃣ Mostly harmless {re.escape(stamp)} · 3 votes \(0 here, 3 on the repo\)",
            )
            ok = "Build a hyperdrive" not in text(events) and "*1 resolved idea not shown" in text(events)
            check("resolved pulled ideas stay resolved", ok, text(events))

        await asyncio.gather(late_upgrade(), late_dates(), late_invite(), late_rss(), late_uptimerobot(), late_projects())

        # --- what 1.0.0 refuses since matrix-nio is gone
        await removed_matrix_nio(check, environment)

        # --- further bot instances, logging in with a password and with OAuth 2.0
        await logins(check, environment, alice, args, stamp)

        # alice-unsigned doesn't get the room keys (MSC4153)
        undecryptable = [
            e for u in users if u is not alice_unsigned for r, e in u.received if isinstance(e, MegolmEvent) and e.server_timestamp >= run_start_ms
        ]
        check("all of the bot's messages could be decrypted", not undecryptable, str(len(undecryptable)))

        # some clients can't show an event with a field of the wrong type, e.g. Sable one with malformed mentions
        sent: dict[str, object] = {e.event_id: e for u in users for e in u.everything if e.server_timestamp >= run_start_ms and not isinstance(e, MegolmEvent)}
        malformed: list[str] = [
            f"{e.source.get('type')} {event_id}: {', '.join(found)}"
            for event_id, e in sent.items()
            if (found := event_format.problems(e.source.get("type", ""), e.source.get("content")))
        ]
        check("all events of the bot are well-formed", bool(sent) and not malformed, f"{len(sent)} events" if not malformed else "; ".join(malformed[:5]))

        # last, so that it covers all checks. What was logged since the bot's start may include earlier runs of the tests
        output: str = read(environment.bot_output)
        any_number: list[Expected] = [expected._replace(most=None) for expected in EXPECTED_IN_TESTS]
        found = unexpected(entries(output[:log_start]), EXPECTED_AT_START + any_number) + unexpected(entries(output[log_start:]), EXPECTED_IN_TESTS)
        check_log(check, "no unexpected errors or warnings in the bot's log", found)

    finally:
        await exit_stack.aclose()
        for user in users:
            await user.stop()
        await feed_server.stop()
        await forgejo_server.stop()
        await status_server.stop()
        await frontend_server.stop()
        await federation_tester.stop()

    return check.summary()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--prefix", default="!", help="the bot's command prefix (default: %(default)s)")
    parser.add_argument("--bot", default="@bot:localhost:8481", help="the bot's user id (default: %(default)s)")
    parser.add_argument("--hs1", default="http://localhost:8081", help="client API of hs1 (default: %(default)s)")
    parser.add_argument("--hs1-name", default="localhost:8481", help="server name of hs1 (default: %(default)s)")
    parser.add_argument("--hs2", default="http://localhost:8082", help="client API of hs2 (default: %(default)s)")
    parser.add_argument("--hs2-name", default="localhost:8482", help="server name of hs2 (default: %(default)s)")
    parser.add_argument(
        "--uptimerobot-port", type=int, default=UPTIMEROBOT_PORT, help="port of the UptimeRobot API served for the uptimerobot plugin (default: %(default)s)"
    )
    parser.add_argument(
        "--frontends-port", type=int, default=FRONTENDS_PORT, help="port of the frontends served for the friendly_frontends plugin (default: %(default)s)"
    )
    parser.add_argument(
        "--federation-tester-port",
        type=int,
        default=FEDERATION_TESTER_PORT,
        help="port of the federation tester served for the federation_status plugin (default: %(default)s)",
    )
    parser.add_argument("--bot-store", default="store", help="the bot's store, holding its recovery key (default: %(default)s)")
    parser.add_argument("--store-dir", default="clients", help="directory for the test users' stores (default: %(default)s)")
    parser.add_argument("--testenv", default=".", help="the test environment's directory, holding the bot's configuration (default: %(default)s)")
    parser.add_argument("--only", choices=["logins", "identity"], help="run only these checks, e.g. while working on them (default: all)")
    args = parser.parse_args()

    # nio warns about every unverified device, which buries the results
    logging.basicConfig(level=logging.ERROR)
    checks = {"logins": run_logins, "identity": run_identity}.get(args.only, run)
    sys.exit(0 if asyncio.run(checks(args)) else 1)


if __name__ == "__main__":
    main()
