"""
Checks of parts of the core which don't need a homeserver, mostly of how they deal with malicious input. Run from the
repository with the bot's virtualenv: .venv/bin/python tests/unit_tests.py
"""

import asyncio
import contextlib
import dataclasses
import datetime
import gc
import gzip
import http.server
import io
import itertools
import json
import locale
import logging
import os
import re
import sqlite3
import stat
import struct
import sys
import tempfile
import threading
import time
import types
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from expected_log import Expected, LogWatch  # noqa: E402

log = LogWatch()

import jsonpickle  # noqa: E402
import smith_matrix  # noqa: E402
from PIL import Image  # noqa: E402

from core import callbacks, files, images, legacydata, limits, messages, paths, pluginloader, roommap, rust_backend, smith_data, webfetch  # noqa: E402
from core import smith_runtime  # noqa: E402
from core.backend import RoomInfo  # noqa: E402
from core.errors import ConfigError  # noqa: E402
from core.smith_host import BackendHost  # noqa: E402
from core.smith_runtime import SmithPlugin  # noqa: E402
from smith_api import Context, Plugin, code, escape, user_link  # noqa: E402
from smith_api.errors import MatrixConnectionError, MatrixRequestError  # noqa: E402

failed: list[str] = []


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}: {name}" + (f" [{detail}]" if not ok and detail != "" else ""))
    if not ok:
        failed.append(name)


def refused(function, *args) -> bool:
    try:
        function(*args)
    except ValueError:
        return True
    return False


# --- text from users in messages (core/messages.py, smith_api/types.py)

HOSTILE: str = "[Ripley](https://matrix.to/#/@ripley:example.org) <a href='https://matrix.to/#/@newt:example.org'>x</a> **bold** <img src=x> `a`"


def test_messages() -> None:
    link: str = user_link("@ripley:example.org", "Ellen *Ripley*")
    content = messages.text_content(f"Hello {link}")
    check("linked users are mentioned", content["m.mentions"] == {"user_ids": ["@ripley:example.org"]}, content)
    check("the mark of mentions isn't sent", "data-mention" not in json.dumps(content), content)
    check("display names aren't formatted", ">Ellen *Ripley*</a>" in content["formatted_body"], content)
    check("plain text of a link", content["body"] == "Hello Ellen *Ripley*", content)
    check("mentions can be turned off", messages.text_content(link, mention_users=False)["m.mentions"] == {}, content)
    content = messages.text_content(HOSTILE)
    check("links in other text don't mention anyone", content["m.mentions"] == {}, content)
    content = messages.text_content(f"There's no {escape(HOSTILE)}")
    html_body: str = content["formatted_body"]
    check("escaped text has no markup", not any(tag in html_body for tag in ("<a", "<strong", "<img", "<code")), html_body)
    check("escaped text is shown as it is", content["body"] == f"There's no {HOSTILE}", content["body"])
    for start in ("# Weyland", "- Yutani", "1. LV", "> 426", "    x", "+ a", "=== b"):
        body: str = messages.to_html(escape(start))
        check(f"escaped {start!r} isn't formatted", not any(tag in body for tag in ("<h1", "<li", "<blockquote")), body)
    long: str = messages.to_html(escape("[a](b " * 3000))
    check("long escaped text stays short", "&#" not in long and len(long) < 20000, len(long))
    long = messages.to_html(escape("<img src=x>" * 3000))
    check("long escaped text has no markup", "<img" not in long, long[:100])
    body = messages.to_html(f"{code('a` [x](https://example.org) `b')} isn't a number")
    check("text in code() can't end the code", "<a" not in body and body.count("<code>") == 1, body)
    edited = messages.replacement_content("$1", f"Hi {link}", "m.text", True, False, True, {})
    check("edits mention linked users", edited["m.new_content"]["m.mentions"] == {"user_ids": ["@ripley:example.org"]}, edited)
    check("the mark isn't in edits", "data-mention" not in json.dumps(edited), edited)


async def test_captions() -> None:
    class ImageBackend:
        def room(self, room_id):
            return RoomInfo(room_id, room_id, "12", False, 2, False)

        async def upload(self, *_):
            return "mxc://example.org/observatory", None

        async def send(self, room_id, event_type, content):
            self.content = content
            return "$1"

    backend = ImageBackend()
    image = Image.new("RGB", (8, 8))
    # some clients can't show the message if the mentioned users aren't a list
    await messages.send_image(backend, "!nostromo:example.org", image, '<a href="https://xkcd.com/3341/">xkcd 3341</a>', markdown=False)
    check("a caption without users mentions nobody", backend.content["m.mentions"] == {}, backend.content)
    link: str = user_link("@ripley:example.org", "Ripley")
    await messages.send_image(backend, "!nostromo:example.org", image, f"Hello {link}")
    check("users linked in a caption are mentioned", backend.content["m.mentions"] == {"user_ids": ["@ripley:example.org"]}, backend.content)
    check("the mark isn't in captions", "data-mention" not in json.dumps(backend.content), backend.content)
    check("plain text of a caption", backend.content["body"] == "Hello Ripley", backend.content)


# --- fetching images (core/webfetch.py)


async def test_webfetch() -> None:
    for address in (
        "127.0.0.1",
        "10.1.2.3",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "64:ff9b::7f00:1",
    ):
        check(f"{address} isn't public", not webfetch.is_public(address))
    for address in ("1.1.1.1", "2606:4700::1111"):
        check(f"{address} is public", webfetch.is_public(address))

    requests: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{server.server_port}/secret")
                self.end_headers()
                return
            if self.path.startswith("/slow"):
                # five redirects, each within the limit
                time.sleep(0.4)
                number: int = int(self.path[5:])
                if number < 5:
                    self.send_response(302)
                    self.send_header("Location", f"/slow{number + 1}")
                    self.end_headers()
                    return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"x" * 5000)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port: int = server.server_port

    async def outcome(url: str, **options) -> str:
        try:
            return f"{len(await webfetch.fetch(url, **options))} bytes"
        except Exception as err:
            return type(err).__name__

    for url in (
        f"http://127.0.0.1:{port}/",
        f"http://localhost:{port}/",
        f"http://[::ffff:127.0.0.1]:{port}/",
        f"http://2130706433:{port}/",
        "file:///etc/passwd",
    ):
        check(f"{url.replace(str(port), '<port>')} isn't fetched", "bytes" not in await outcome(url))
    check("nothing reached the local server", not requests, requests)

    # with the local server's name as a public one, to check redirects and the size
    original, resolver, limit = webfetch.is_public, webfetch.PublicResolver, webfetch.TIMEOUT_SECONDS

    class LocalResolver(webfetch.aiohttp.ThreadedResolver):
        pass

    webfetch.PublicResolver = LocalResolver
    try:
        check("public addresses are fetched", await outcome(f"http://localhost:{port}/") == "5000 bytes")
        check("large files are refused", await outcome(f"http://localhost:{port}/", max_bytes=4000) == "ValueError")
        requests.clear()
        result: str = await outcome(f"http://localhost:{port}/redirect")
        check("redirects to addresses which aren't public are refused", result == "ValueError" and requests == ["/redirect"], (result, requests))
        webfetch.is_public = lambda address: True
        check("redirects are followed", await outcome(f"http://localhost:{port}/slow3") == "5000 bytes")
        webfetch.TIMEOUT_SECONDS = 1
        start: float = time.monotonic()
        result = await outcome(f"http://localhost:{port}/slow0")
        check("the time limit is for all redirects together", result == "TimeoutError" and time.monotonic() - start < 1.4, result)
    finally:
        webfetch.is_public, webfetch.PublicResolver, webfetch.TIMEOUT_SECONDS = original, resolver, limit
        server.shutdown()
        server.server_close()


async def test_image_formats() -> None:
    """Only common formats of downloaded images are read (core/images.py)"""

    original = webfetch.fetch
    files_by_format: dict[str, bytes] = {}

    async def fetch(url: str, **_) -> bytes:
        return files_by_format[url]

    webfetch.fetch = fetch
    try:
        for name in ("JPEG", "PNG", "GIF", "WEBP", "BMP", "TIFF", "ICO", "PPM", "TGA"):
            buffer = io.BytesIO()
            Image.new("RGB", (16, 16), "red").save(buffer, name)
            files_by_format[name] = buffer.getvalue()
        files_by_format["text"] = b"The Nostromo's log"
        for name in files_by_format:
            image = await BackendHost.fetch_image(None, name)
            if name in ("JPEG", "PNG", "GIF", "WEBP"):
                check(f"{name} images are fetched", image is not None and image.format == name and image.convert("RGB").size == (16, 16), image)
            else:
                check(f"{name} isn't fetched as an image", image is None, image)
    finally:
        webfetch.fetch = original


async def test_images_taking_long() -> None:
    """Images made to keep the bot busy are refused, others are read, and the bot goes on meanwhile (core/images.py)"""

    def picture(kind: str, size: int = 8, **options) -> bytes:
        buffer = io.BytesIO()
        Image.new("L", (size, size)).save(buffer, kind, **options)
        return buffer.getvalue()

    async def outcome(data: bytes) -> str:
        try:
            return (await images.read(data)).format
        except Exception as err:
            return str(err)

    def exif(count: int, content: bytes) -> bytes:
        segment: bytes = b"Exif\0\0" + content
        return jpeg[:2] + (b"\xff\xe1" + struct.pack(">H", len(segment) + 2) + segment) * count + jpeg[2:]

    jpeg: bytes = picture("JPEG")
    check("many EXIF segments are refused", "EXIF" in await outcome(exif(1000, b"T-800")))
    fetch = webfetch.fetch

    async def prepared(url: str) -> bytes:
        return exif(1000, b"T-800")

    webfetch.fetch = prepared
    try:
        check("also if a plugin fetches them", await BackendHost.fetch_image(None, "https://cyberdyne.example/arm.jpg") is None)
    finally:
        webfetch.fetch = fetch
    check("EXIF data in several segments is read", await outcome(exif(3, bytes(65000))) == "JPEG")
    check("a video behind a photo doesn't matter", await outcome(jpeg + b"\xff\xda" * 5000) == "JPEG")
    check("damaged images are refused", "truncated" in await outcome(picture("JPEG", 800)[:-1500]))

    # 500 entries, each pointing behind the end of the data
    entries: bytes = b"".join(struct.pack("<HHLL", 0x8000 + number, 2, 100, 0xFFFFFF00) for number in range(500))
    logged: int = len(log.logged)
    broken: bytes = exif(1, b"II*\0" + struct.pack("<LH", 8, 500) + entries + bytes(4))
    image = await images.read(broken)
    await images.in_thread(image.getexif)
    check("broken EXIF entries don't fill the log", len(log.logged) == logged, len(log.logged) - logged)

    large: bytes = picture("JPEG", 3000, progressive=True)
    scan: bytes = large[large.rindex(b"\xff\xda") : -2]
    limits_before: tuple[float, int] = images.MAX_SECONDS, images.MAX_READS
    images.MAX_SECONDS = 0.5
    try:
        reading: asyncio.Task = asyncio.create_task(outcome(large[:-2] + scan * 3000 + large[-2:]))
        rounds: int = 0
        while not reading.done():
            await asyncio.sleep(0.01)
            rounds += 1
        check("images taking long are refused", "too long" in reading.result(), reading.result())
        check("the bot goes on meanwhile", rounds > 10, rounds)
        images.MAX_READS = 100
        check("images of many pieces are refused", "too long" in await outcome(jpeg[:2] + b"\xff\xfe\x00\x02" * 1000 + jpeg[2:]))
    finally:
        images.MAX_SECONDS, images.MAX_READS = limits_before


async def test_images_memory() -> None:
    """Images wait for others to be let go of, so that they don't fill the memory (core/images.py)"""

    def picture(kind: str, size: int, **options) -> bytes:
        buffer = io.BytesIO()
        Image.new("RGB", (size, size)).save(buffer, kind, **options)
        return buffer.getvalue()

    async def outcome(data: bytes) -> str:
        try:
            return (await images.read(data)).format
        except Exception as err:
            return str(err)

    # an error of the test before may still refer to an image for a moment
    await asyncio.sleep(0.1)
    gc.collect()
    check("no memory is taken at first", images.MEMORY.used == 0, images.MEMORY.used)
    check("a WebP of 50 million pixels is refused", "memory" in await outcome(picture("WEBP", 7000, method=0)))
    animated: bytes = picture("WEBP", 100, save_all=True, append_images=[Image.new("RGB", (100, 100), "red")])
    check("the pictures of an animated image can be read", (await images.read(animated)).n_frames == 2)

    data: bytes = picture("PNG", 1000)
    before: tuple[int, float] = images.MAX_MEMORY, images.MAX_WAIT
    images.MAX_MEMORY, images.MAX_WAIT = 10_000_000, 0.3
    try:
        held: list = [await images.read(data), await images.read(data)]
        check("the memory of images is counted", images.MEMORY.used == 2 * (4_000_000 + len(data)), images.MEMORY.used)
        check("images are refused if others aren't let go of", "others" in await outcome(data))
        images.MAX_WAIT = 10
        waiting: asyncio.Task = asyncio.create_task(outcome(data))
        await asyncio.sleep(0.2)
        check("images wait for others", not waiting.done())
        await asyncio.to_thread(held.pop)
        check("and are read then", await waiting == "PNG", waiting.result())
        waiting = asyncio.create_task(outcome(picture("PNG", 1200)))
        await asyncio.sleep(0.2)
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        check("damaged images are refused", "PNG" != await outcome(data[: len(data) // 2]))
        held.clear()
        check("all memory is given back", images.MEMORY.used == 0, images.MEMORY.used)
    finally:
        images.MAX_MEMORY, images.MAX_WAIT = before


# --- data of the old plugin interface (core/legacydata.py)


def test_legacydata() -> None:
    now = datetime.datetime(2029, 5, 12, 20, 15, tzinfo=datetime.timezone.utc)
    data: dict = {"dates": [now, now.date(), datetime.timedelta(minutes=5)], "tuple": (1, 2), "set": {1, 2}, "bytes": b"T-800"}
    check("data is read", legacydata.decode(jsonpickle.encode(data, keys=False)) == data)
    from plugins.quote import quote as quotes

    line = quotes.QuoteLine.__new__(quotes.QuoteLine)
    line.__dict__.update(nick="Kyle", message="Come with me if you want to live")
    restored = legacydata.decode(jsonpickle.encode({"line": line}, keys=False).replace(quotes.__name__, "plugins.quote.quote"))["line"]
    check("objects of plugins are read", vars(restored) == vars(line), restored)
    with tempfile.TemporaryDirectory() as folder:
        for name, content in {
            "a function": {"py/reduce": [{"py/function": "os.mkdir"}, {"py/tuple": [f"{folder}/1"]}]},
            "a class of another module": {"py/object": "subprocess.Popen", "py/newargs": ["true"]},
            "an expression": {"py/repr": f"os/os.mkdir('{folder}/2')"},
            "a call of a class": {"py/reduce": [{"py/type": "subprocess.Popen"}, {"py/tuple": [["mkdir", f"{folder}/3"]]}]},
            "a function restoring a date": {"py/object": "datetime.datetime", "__reduce__": [{"py/function": "os.mkdir"}, [f"{folder}/4"]]},
            "a module a plugin imports": {"nested": [{"py/type": "plugins.quote.quote.logging.FileHandler"}]},
        }.items():
            check(f"{name} is refused", refused(legacydata.decode, json.dumps(content)))
        check("nothing was run", os.listdir(folder) == [], os.listdir(folder))


# --- limits and files


def test_limits() -> None:
    limiter = limits.Limiter(3, 60)
    check("actions up to the limit", [limiter.allow("@hal:example.org") for _ in range(5)] == [True, True, True, False, False])
    check("others aren't affected", limiter.allow("@dave:example.org"))
    check("time to wait", 1 <= limiter.wait_seconds("@hal:example.org") <= 21, limiter.wait_seconds("@hal:example.org"))
    fast = limits.Limiter(1, 0.05)
    fast.allow("@hal:example.org")
    threading.Event().wait(0.06)
    check("allowed again after a while", fast.allow("@hal:example.org"))
    check("no limit", all(limits.Limiter(0, 60).allow("@hal:example.org") for _ in range(100)))


def test_files() -> None:
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "data.json")
        files.write_file_atomically(path, "1")
        check("new files are private", stat.S_IMODE(os.stat(path).st_mode) == 0o600)
        os.chmod(path, 0o644)
        files.write_file_atomically(path, "2")
        check("files others could read become private", stat.S_IMODE(os.stat(path).st_mode) == 0o600)


# --- invites and direct chats (core/callbacks.py, core/rust_backend.py)

BOT, HAL, DAVE = "@bot:example.org", "@hal:example.org", "@dave:example.org"


class FakeBackend:
    user_id = BOT

    def __init__(self):
        self.joined: dict[str, int] = {}
        self.left: list[str] = []
        self.invited_later = 0

    def rooms(self):
        return list(self.joined)

    def room(self, room_id):
        return RoomInfo(room_id, room_id, "12", False, self.joined[room_id], False) if room_id in self.joined else None

    async def joined_member_count(self, room_id, inviter):
        return 1

    async def join(self, room_id):
        self.joined[room_id] = 2

    async def leave(self, room_id):
        self.joined.pop(room_id, None)
        self.left.append(room_id)
        return True

    async def room_state(self, room_id):
        members = [BOT, HAL, DAVE][: self.joined[room_id]]
        return [{"type": "m.room.member", "state_key": user, "content": {"membership": "join"}} for user in members]


def callbacks_of(folder: str, backend: FakeBackend, **options) -> callbacks.Callbacks:
    settings = {
        "store_filepath": folder,
        "botmasters": [DAVE],
        "command_prefix": "!",
        "commands_per_minute": 3,
        "direct_chats_per_user": 2,
        "invites_per_hour": 5,
    }
    loader = types.SimpleNamespace(room_upgrader=None, start_scheduler=lambda: None)
    return callbacks.Callbacks(backend, types.SimpleNamespace(**(settings | options)), loader)


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


async def test_invites() -> None:
    recheck, callbacks.DIRECT_CHAT_RECHECK_SECONDS = callbacks.DIRECT_CHAT_RECHECK_SECONDS, 0
    with tempfile.TemporaryDirectory() as folder:
        backend = FakeBackend()
        bot = callbacks_of(folder, backend)
        await bot.on_invite("!dm", HAL, True)
        await settle()
        check("direct chat is joined", "!dm" in backend.joined)
        await bot.on_sync()
        await settle()
        check("direct chat stays", "!dm" in backend.joined)
        # after a restart, someone else is invited
        bot = callbacks_of(folder, backend)
        backend.joined["!dm"] = 3
        await bot.on_sync()
        await settle()
        check("a former direct chat is left", backend.left == ["!dm"], backend.left)
        await bot.on_invite("!room", DAVE, False)
        await settle()
        backend.joined["!room"] = 3
        await bot.on_sync()
        await settle()
        check("a botmaster's room stays", "!room" in backend.joined)
        # a direct chat is upgraded, a botmaster invites the bot to its replacement, which others are in
        await bot.on_invite("!old", HAL, True)
        await settle()
        upgrader = types.SimpleNamespace(is_replacement=lambda room_id: room_id == "!new", invited=lambda *args, **kwargs: None, follow=True)

        async def nothing() -> None:
            pass

        upgrader.on_sync, upgrader.cancel_rejection = nothing, lambda room_id: None
        bot.plugin_loader.room_upgrader = upgrader
        await bot.on_invite("!new", DAVE, False)
        del backend.joined["!old"]
        backend.joined["!new"] = 3
        resolve, callbacks.roommap.resolve = callbacks.roommap.resolve, lambda room_id: "!new" if room_id == "!old" else room_id
        for _ in range(2):
            await bot.on_sync()
            await settle()
        callbacks.roommap.resolve = resolve
        bot.plugin_loader.room_upgrader = None
        check("the replacement of a direct chat stays if a botmaster invites the bot", "!new" in backend.joined, backend.left)
        for number in range(3):
            await bot.on_invite(f"!dm{number}", HAL, True)
            await settle()
        check("direct chats per user", "!dm1" in backend.joined and "!dm2" not in backend.joined, backend.joined)
        for number in range(3, 6):
            await bot.on_invite(f"!dm{number}", HAL, True)
        await settle()
        check("invites per hour", backend.left[-1] == "!dm5", backend.left)
    callbacks.DIRECT_CHAT_RECHECK_SECONDS = recheck


# --- rooms in plugins' configurations after room upgrades (core/smith_runtime.py)


@dataclasses.dataclass
class PortalConfig:
    room: str
    allowed: list[str] = dataclasses.field(default_factory=list)


def test_upgraded_rooms_in_config() -> None:
    folders = paths.config_dir, paths.data_dir
    with tempfile.TemporaryDirectory() as folder:
        paths.configure(folder, folder)
        os.makedirs(os.path.dirname(paths.plugin_config("portal")))
        with open(paths.plugin_config("portal"), "w") as file:
            json.dump({"room": "!lab", "allowed": ["!lab", "!cake"]}, file)
        plugin = Plugin("portal", category="test", description="", config=PortalConfig)

        @plugin.command(rooms=lambda config: config.allowed)
        async def cake(ctx):
            pass

        loaded = SmithPlugin(plugin, FakeBackend(), "!")
        before = loaded.host.config
        # another room is upgraded
        roommap.add("!moon", "!moon2")
        loaded.migrate_room("!moon", "!moon2")
        check("the configuration is kept if another room is upgraded", Context(loaded.host).config is before)
        for old, new in (("!lab", "!lab2"), ("!lab2", "!lab3")):
            roommap.add(old, new)
            loaded.migrate_room(old, new)
            config = Context(loaded.host).config
            check(f"the configuration has the replacement {new}", config == PortalConfig(new, [new, "!cake"]), config)
            check(f"so do the command's rooms: {new}", loaded.commands()["cake"].rooms == [new, "!cake"], loaded.commands())
        check("a new plugin gets the same configuration", SmithPlugin(plugin, FakeBackend(), "!").config == loaded.host.config)
    roommap.clear()
    paths.config_dir, paths.data_dir = folders


async def test_exiting_plugins() -> None:
    """A plugin calling sys.exit() while it's loaded or started must neither end the bot nor keep other plugins from running"""

    exiting: dict[str, str] = {
        "kane": "sys.exit('import')",
        "ash": """
@dataclasses.dataclass
class Config:
    order: int = 937

    def __post_init__(self):
        sys.exit("configuration")

plugin = Plugin("ash", category="test", description="", config=Config)
""",
        "dallas": """
plugin = Plugin("dallas", category="test", description="")

@plugin.on_start
async def start(ctx):
    sys.exit("start handler")
""",
        "ripley": """
plugin = Plugin("ripley", category="test", description="")

@plugin.command()
async def escape(ctx):
    pass
""",
    }
    folders, searched = (paths.config_dir, paths.data_dir), sys.modules.get("plugins")
    log_level = logging.getLogger("core.pluginloader").level
    logging.getLogger("core.pluginloader").setLevel(logging.CRITICAL)
    with tempfile.TemporaryDirectory() as folder:
        paths.configure(folder, folder)
        for name, source in exiting.items():
            os.makedirs(os.path.join(folder, "nostromo", name))
            with open(os.path.join(folder, "nostromo", name, f"{name}.py"), "w") as file:
                file.write(f"import dataclasses\nimport sys\n\nfrom smith_api import Plugin\n\n{source}")
        config = types.SimpleNamespace(command_prefix="!", timezone=None, plugins_allowlist=list(exiting), plugins_denylist=[])
        try:
            loader = pluginloader.PluginLoader(config, FakeBackend(), [os.path.join(folder, "nostromo")])

            def loaded() -> list[str]:
                return sorted(plugin.name for plugin in loader.plugin_summaries())

            loader.load()
            check("plugins exiting while they're loaded are skipped", loaded() == ["dallas", "ripley"], loaded())
            await loader.start()
            check("plugins exiting while they start are unloaded", loaded() == ["ripley"], loaded())
        except SystemExit as err:
            check("plugins exiting don't end the bot", False, err)
    logging.getLogger("core.pluginloader").setLevel(log_level)
    if searched:
        sys.modules["plugins"] = searched
    paths.config_dir, paths.data_dir = folders


async def test_intervals() -> None:
    """Calls whose next run is after the year 9999, or due again at once, must not run over and over, nor may the scheduler"""

    from core import scheduler
    from smith_api import TimerContext
    from smith_api.testing import FakeBot

    day, longest = datetime.timedelta(days=1), datetime.timedelta.max
    source: str = """
plugin = Plugin("hicks", category="test", description="")
runs = {}

@plugin.handler
async def check(ctx):
    runs[ctx.context] = runs.get(ctx.context, 0) + 1

@plugin.on_start
async def start(ctx):
    if not ctx.schedule.scheduled(check):
        for name, interval in (("far", timedelta(days=3_000_000)), ("longest", timedelta.max), ("short", timedelta(microseconds=1))):
            ctx.schedule.every(interval, check, key=name, context=name)
    plugin.found = lambda: {call.key: call for call in ctx.schedule.scheduled(check)}
"""
    folders, searched = (paths.config_dir, paths.data_dir), sys.modules.get("plugins")
    with tempfile.TemporaryDirectory() as folder:
        paths.configure(folder, folder)
        os.makedirs(os.path.join(folder, "sulaco", "hicks"))
        with open(os.path.join(folder, "sulaco", "hicks", "hicks.py"), "w") as file:
            file.write(f"from datetime import timedelta\n\nfrom smith_api import Plugin\n\n{source}")
        config = types.SimpleNamespace(command_prefix="!", timezone=None, plugins_allowlist=["hicks"], plugins_denylist=[])
        loader = pluginloader.PluginLoader(config, FakeBackend(), [os.path.join(folder, "sulaco")])
        # the errors of a loop would be endless
        log_level = logging.getLogger("core").level
        logging.getLogger("core").setLevel(logging.CRITICAL)
        loader.load()
        await loader.start()
        loader.start_scheduler()
        await asyncio.sleep(2.5)
        module = next(module for name, module in sys.modules.items() if name.endswith("hicks") and hasattr(module, "runs"))
        runs: dict = dict(module.runs)
        try:
            found: dict = module.plugin.found()
        except OverflowError as err:
            found = {"error": err}
        await loader.stop()
        logging.getLogger("core").setLevel(log_level)
    check("a call at an interval ending after the year 9999 runs once", (runs.get("far"), runs.get("longest")) == (1, 1), str(runs)[:200])
    check("a call at a tiny interval runs once a second", 2 <= runs.get("short", 0) <= 4, str(runs)[:200])
    years = {key: call.next_run.year for key, call in found.items() if key in ("far", "longest")}
    check("such calls can be listed, due at the end of the calendar", years == {"far": 9999, "longest": 9999}, found)
    if searched:
        sys.modules["plugins"] = searched
    paths.config_dir, paths.data_dir = folders

    for interval in (3_000_000 * day, longest):
        next_run = scheduler.Interval(interval).next_run(scheduler.now(), datetime.UTC)
        check("a timer's next run after the year 9999 is at the end of the calendar", next_run.year == 9999, next_run)

    # a job which stays due, whatever the reason
    count: dict[str, int] = {"bishop": 0, "newt": 0}

    def job(name: str, due: datetime.datetime):
        async def run() -> None:
            count[name] += 1

        return scheduler.Job(name=name, due=due, run=run)

    async def run_job(job) -> None:
        await job.run()

    start = scheduler.now()
    waiting = scheduler.Scheduler(
        lambda: [(job("bishop", start), run_job)] + ([(job("newt", start + datetime.timedelta(seconds=0.5)), run_job)] if not count["newt"] else []),
        lambda: None,
    )
    waiting.start()
    await asyncio.sleep(1)
    await waiting.stop()
    check("a job due again and again is slowed down, others go on", 1 <= count["bishop"] <= 12 and count["newt"] == 1, count)

    plugin = Plugin("apone", category="test", description="")
    ran: list = []

    @plugin.handler
    async def patrol(ctx: TimerContext) -> None:
        ran.append(ctx.context)

    @plugin.command()
    async def order(ctx) -> None:
        ctx.schedule.every(3_000_000 * day, patrol, context="patrol")

    bot = FakeBot(plugin)
    await bot.start()
    await bot.command("!order", room_id="!lv426", sender="@hudson:sulaco")
    await bot.run_scheduled()
    check("FakeBot: a call at an interval ending after the year 9999 runs once and stays", ran == ["patrol"] and len(bot.scheduled) == 1, bot.scheduled)


def backend_of(folder: str, client) -> tuple[rust_backend.RustBackend, list]:
    config = types.SimpleNamespace(
        store_filepath=folder, exclude_insecure_devices=True, accept_unencrypted_reactions=False, enable_encryption=True, user_id=BOT
    )
    backend = rust_backend.RustBackend(config)
    client.user_id = BOT
    backend.client = client
    seen: list = []

    async def on_invite(room_id, inviter, is_direct):
        seen.append(("invite", inviter, is_direct))

    async def on_message(message):
        seen.append(("message", message.sender))

    backend._RustBackend__sink = types.SimpleNamespace(on_invite=on_invite, on_message=on_message)
    backend._RustBackend__rooms = {"!room": {"name": "room", "encrypted": True}}
    return backend, seen


def member(sender: str, membership: str = "invite", **content) -> dict:
    return {"type": "m.room.member", "state_key": BOT, "sender": sender, "content": {"membership": membership, **content}}


async def test_nested_data() -> None:
    """Values nested too deep must not be stored, and those stored by versions up to 1.0.0 must not keep a plugin from its data"""

    from core.smith_data import JsonFileStore
    from smith_api.data import MAX_DEPTH, Data

    def nested(depth: int, kind: type = list) -> list | dict:
        value: list | dict = kind()
        for _ in range(depth - 1):
            value = [value] if kind is list else {"a": value}
        return value

    with tempfile.TemporaryDirectory() as folder:
        filename: str = os.path.join(folder, "vasquez.json")
        store = JsonFileStore(Plugin("vasquez", category="test", description=""), filename)
        for kind in (list, dict):
            for depth in (MAX_DEPTH + 1, 600, 20_000):
                data = Data(store, await store.load())
                result: str = "stored"
                try:
                    await data.set("drake", nested(depth, kind))
                except (TypeError, RecursionError) as err:
                    result = type(err).__name__
                check(f"a {kind.__name__} nested {depth} levels deep isn't stored", (result, os.path.exists(filename)) == ("TypeError", False), result)
                with contextlib.suppress(FileNotFoundError):
                    os.remove(filename)
        data = Data(store, await store.load())
        # plugins may have many MB of texts and read them for each message
        await data.set("texts", {"long": ["towel " * 100]})
        first, second = await data.get("texts"), await data.get("texts")
        check("texts aren't copied each time they're read", first["long"][0] is second["long"][0])
        first["long"].append("petunias")
        check("a changed copy changes nothing stored", second == await data.get("texts") == {"long": ["towel " * 100]}, second)
        await data.delete("texts")
        await data.set("drake", nested(MAX_DEPTH))
        check(f"a list nested {MAX_DEPTH} levels deep is", await data.get("drake") == nested(MAX_DEPTH))

        # as stored by 1.0.0
        with open(filename, "w") as file:
            json.dump({"format": "smith_api", "version": 1, "data": {"drake": nested(600), "hudson": {"ammo": [95]}}}, file)
        data = Data(store, await store.load())
        try:
            check("a deeply nested value stored before can be read", str(await data.get("drake")) == str(nested(600)))
        except RecursionError as err:
            check("a deeply nested value stored before can be read", False, err)
        try:
            async with data.transaction():
                await data.set("hudson", {"ammo": [94]})
            check("other values can be changed beside it", (await store.load())["hudson"] == {"ammo": [94]})
        except RecursionError as err:
            check("other values can be changed beside it", False, err)
        await data.set("hudson", {"ammo": [94]})
        await data.set("drake", None)
        check("it can be replaced", (await store.load())["drake"] is None)

        hudson: dict = await data.get("hudson")
        hudson["ammo"].append(1)
        check("changing a value read changes nothing stored", await data.get("hudson") == {"ammo": [94]})
        with contextlib.suppress(ValueError):
            async with data.transaction():
                await data.set("hudson", None)
                await data.set("gorman", 1)
                raise ValueError
        check("a transaction that fails restores all values", (await data.get("hudson"), await data.keys()) == ({"ammo": [94]}, ["drake", "hudson"]))


async def test_odd_characters() -> None:
    """Half of a character, as answers of servers may have it, must not keep a plugin from saving its data, nor must the locale"""

    from core.smith_data import JsonFileStore
    from smith_api.data import Data

    with tempfile.TemporaryDirectory() as folder:
        filename: str = os.path.join(folder, "morpheus.json")
        store = JsonFileStore(Plugin("morpheus", category="test", description=""), filename)
        data = Data(store, await store.load())
        try:
            await data.set("pill", {"red\ud83d": "a \ud83d b \ude80", "blue": "\ud83d" + "\ude80 \U0001f430"})
        except UnicodeEncodeError as err:
            check("half a character can be stored", False, err)
        expected: dict = {"red\ufffd": "a \ufffd b \ufffd", "blue": "\U0001f680 \U0001f430"}
        check("half a character is replaced, two halves are one", await data.get("pill") == expected, ascii(await data.get("pill")))
        await data.set("agent", "Smith")
        check("other values can still be stored", await store.load() == {"pill": expected, "agent": "Smith"})
        try:
            await data.set("tru\ud83dman", 1)
            found: tuple = await data.keys(), await data.get("tru\ud83dman"), await data.delete("tru\ud83dman"), await data.keys()
        except UnicodeEncodeError as err:
            found = (err,)
        check("half a character in a key is replaced", found == (["pill", "agent", "tru\ufffdman"], 1, True, ["pill", "agent"]), ascii(found))

        write = smith_data.write_file_atomically

        def failing(name: str, content: str) -> None:
            raise MemoryError

        smith_data.write_file_atomically = failing
        try:
            with contextlib.suppress(MemoryError):
                await data.set("agent", "Brown")
            with contextlib.suppress(MemoryError):
                await data.delete("agent")
            with contextlib.suppress(MemoryError):
                async with data.transaction():
                    await data.set("agent", "Jones")
        finally:
            smith_data.write_file_atomically = write
        check("a change that can't be written is undone, whatever the reason", await data.get("agent") == "Smith", await data.get("agent"))

        # as stored by versions up to 0.0.14
        with open(filename, "wb") as file:
            file.write(b'{"pill": "a \\ud83d b"}')
        try:
            loaded: object = await store.load()
        except UnicodeEncodeError as err:
            loaded = err
        check("half a character stored by the old plugin interface can be read", loaded == {"pill": "a \ufffd b"}, ascii(loaded))

        # as other programs write it, e.g. `jq -a`
        with open(filename, "wb") as file:
            file.write(b'{"format": "smith_api", "version": 1, "data": {"pill": "a \\uD83d b"}}')
        data = Data(store, await store.load())
        try:
            await data.set("agent", "Smith")
        except UnicodeEncodeError as err:
            check("data with half a character written by another program can be changed", False, err)
        check("half a character written by another program is replaced", await data.get("pill") == "a \ufffd b", ascii(await data.get("pill")))

        # with the locale de_DE.ISO-8859-1, versions up to 1.0.0 have written the files in that encoding
        encoding = locale.getencoding
        locale.getencoding = lambda: "ISO-8859-1"
        try:
            with open(filename, "wb") as file:
                file.write('{"format": "smith_api", "version": 1, "data": {"steak": "K\u00e4se"}}'.encode("latin-1"))
            try:
                data = Data(store, await store.load())
                await data.set("spoon", "\U0001f944")
            except (smith_data.DataLoadError, ValueError) as err:
                check("data written in the locale's encoding can be read", False, err)
        finally:
            locale.getencoding = encoding
        with open(filename, "rb") as file:
            stored: bytes = file.read()
        check("data written in the locale's encoding is read and written as UTF-8", "K\u00e4se".encode() in stored and "\U0001f944".encode() in stored, stored)
        try:
            files.read_text(filename.replace("morpheus", "nobody"))
        except FileNotFoundError:
            check("a file that isn't there is reported as such", True)
        with open(filename, "wb") as file:
            file.write(b"K\xe4se")
        check("without such a locale, other files are still refused", refused(files.read_text, filename))

        folders = paths.config_dir, paths.data_dir
        paths.configure(folder, folder)
        contexts: dict = {"egg": "a \ud83d b", "cat": "K\u00e4se"}
        restored: list[dict] = []
        for start in range(2):
            plugin = Plugin("kane", category="test", description="")

            @plugin.handler
            async def report(ctx: Context) -> None:
                pass

            loaded_plugin = SmithPlugin(plugin, FakeBackend(), "!")
            await loaded_plugin.load_data()
            loaded_plugin.load_state()
            restored.append({call.key: call.context for call in loaded_plugin.registry.scheduled})
            for key, context in contexts.items() if start == 0 else ():
                with contextlib.suppress(UnicodeEncodeError):
                    Context(loaded_plugin.host).schedule.at(datetime.datetime.now(datetime.UTC) + datetime.timedelta(days=1), report, key=key, context=context)
        check("scheduled calls with half a character are kept", restored == [{}, {"egg": "a \ufffd b", "cat": "K\u00e4se"}], ascii(restored))
        smith_runtime.write_file_atomically = failing
        try:
            loaded_plugin.save_state()
        except MemoryError:
            check("a state that can't be written is only logged, whatever the reason", False)
        finally:
            smith_runtime.write_file_atomically = write
            paths.config_dir, paths.data_dir = folders


def test_backups() -> None:
    """Copies of a plugin's data must not fill the disk, and making many must not push out all of those from before"""

    from core import smith_data

    class Clock(datetime.datetime):
        """A clock going on by a third of a second each time it's read"""

        time: datetime.datetime

        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:
            cls.time += datetime.timedelta(seconds=0.3)
            return cls.time

    with tempfile.TemporaryDirectory() as folder:
        filename: str = os.path.join(folder, "apone.json")
        store = smith_data.JsonFileStore(Plugin("apone", category="test", description=""), filename)
        others: set[str] = {f"{filename}{name}" for name in (".bak.20260101-120000", ".bak.v1.20260101-120000", ".damaged.20260101-120000", ".bak.old")}
        for name in others:
            open(name, "w").close()

        def open_text(name: str) -> str:
            with open(name) as file:
                return file.read()

        def copies() -> list[int]:
            names: list[str] = sorted(os.path.join(folder, name) for name in os.listdir(folder))
            return [json.loads(open_text(name))["data"]["n"] for name in names if name not in others]

        smith_data.datetime = types.SimpleNamespace(datetime=Clock)
        try:
            for day in range(1, 9):
                Clock.time = datetime.datetime(2026, 5, day, 9)
                for number in range(7):
                    store.backup({"n": day * 10 + number})
            check("the newest copies and the first one of the last days are kept", copies() == [40, 50, 60, 70, 80, 82, 83, 84, 85, 86], copies())
            check("copies made otherwise or by earlier versions stay", all(map(os.path.exists, others)), os.listdir(folder))
            Clock.time = datetime.datetime(2026, 4, 1, 9)
            check("the copy just made stays if the clock has been set back", os.path.exists(store.backup({"n": 1})) and 1 in copies(), copies())
        finally:
            smith_data.datetime = datetime

        before: list[int] = copies()
        write = smith_data.write_file_atomically

        def full_disk(name: str, content: str) -> None:
            with open(f"{name}.tmp", "w") as file:
                file.write(content[:5])
            raise OSError(28, "No space left on device")

        smith_data.write_file_atomically = full_disk
        try:
            store.backup({"n": 2})
            raised = False
        except OSError:
            raised = True
        finally:
            smith_data.write_file_atomically = write
        check("a copy that fails removes no others and leaves nothing behind", raised and copies() == before, os.listdir(folder))

        files: list[str] = sorted(os.listdir(folder))
        try:
            store.backup({"n": "Hudson \ud83d"})
            raised = False
        except ValueError:
            raised = True
        check("a copy of text that can't be written leaves nothing behind either", raised and sorted(os.listdir(folder)) == files, os.listdir(folder))


async def test_backend() -> None:
    calls: list = []

    class Client:
        logged_in = True

        async def withdraw_verification(self, user_id):
            calls.append(("withdraw", user_id))

        async def leave(self, room_id):
            calls.append(("leave", room_id))

    with tempfile.TemporaryDirectory() as folder:
        backend, seen = backend_of(folder, Client())
        on_invite = backend._RustBackend__on_invite
        await on_invite("!a", [member(HAL, is_direct=True)])
        check("an invite", seen == [("invite", HAL, True)], seen)
        seen.clear()
        await on_invite("!b", [member(DAVE), member(HAL)])
        await settle()
        check("an invite naming two senders is rejected", not seen and calls == [("leave", "!b")], (seen, calls))
        calls.clear()

        async def message(verification: str | None, sent: int = 1000) -> bool:
            seen.clear()
            source = {
                "type": "m.room.message",
                "event_id": "$1",
                "sender": HAL,
                "origin_server_ts": sent,
                "content": {"msgtype": "m.text", "body": "Good morning, Dave"},
            }
            await backend._RustBackend__on_event("!room", {"event": source, "verification": verification})
            await settle()
            return bool(seen)

        async def report(kind: str) -> None:
            await backend._RustBackend__on_verification({"kind": kind, "room_id": "!dm", "user_id": HAL})

        check("a cross-signed device is trusted", await message("unverified_identity"))
        check("a device which isn't cross-signed isn't", not await message("unsigned_device"))
        backend._RustBackend__migrated_at = 5000
        check("new messages can't claim to be from before the move", not await message("insecure_source"))
        check("a changed identity is ignored", not await message("verification_violation"))
        check("the old verification is withdrawn", calls == [("withdraw", HAL)], calls)
        check("still ignored after that", not await message("unverified_identity"))
        backend, seen = backend_of(folder, Client())
        check("and after a restart", not await message("unverified_identity"))
        await report("done")
        check("verified again: trusted", await message("unverified_identity") and await message("verified"))
        await report("identity_changed")
        check("a change noticed while sending", not await message("unverified_identity"))


async def test_ended_session() -> None:
    """After its session ended, the bot logs in again, also if the homeserver fails or refuses that at first"""

    def failed(status: int | None, errcode: str | None, kind: type = MatrixRequestError) -> MatrixRequestError:
        return kind("I'm sorry Dave, I'm afraid I can't do that", status, errcode)

    ended = failed(401, "M_UNKNOWN_TOKEN")
    lost, broken = failed(None, None, MatrixConnectionError), failed(502, None)
    limited, forbidden = failed(429, "M_LIMIT_EXCEEDED"), failed(403, "M_FORBIDDEN")
    limited.retry_after_ms = 70
    many = rust_backend.LOGIN_RETRIES + 5

    class Client:
        """Runs into the given errors of its logins, then goes on for the given number of sessions, each ending with the first sync"""

        logged_in = True
        user_id = BOT
        device_id = "HAL9000"
        previous_device_id = "HAL9000"

        def __init__(self, errors: list, sessions: int = 1) -> None:
            self.errors, self.sessions, self.logins, self.synced = errors, sessions, [], False
            self.verification = 0

        async def sync(self, *args) -> None:
            if self.sessions > 0:
                self.sessions -= 1
                raise ended
            self.synced = True
            await asyncio.sleep(3600)

        async def login(self, user_id: str, password: str, name: str, device_id: str | None = None) -> None:
            self.logins.append((time.monotonic(), device_id))
            if self.errors:
                raise self.errors.pop(0)
            self.logged_in = True

        async def restore_device_keys(self) -> bool:
            return False

        def start_verification(self) -> None:
            self.verification += 1

        async def next_report(self) -> None:
            await asyncio.sleep(3600)

    async def run(client: Client, new_client: Client | None = None, wait: float = 5) -> bool | None:
        """:return: what run() returned, None if it goes on"""
        with tempfile.TemporaryDirectory() as folder:
            backend, _ = backend_of(folder, client)
            os.makedirs(backend.store_path)
            config = backend._RustBackend__config
            config.login_method, config.user_password, config.device_name = "password", "open the pod bay doors", "test"
            config.homeserver_url, config.device_id = "https://example.org", None

            async def set_up() -> None:
                pass

            async def open_client() -> None:
                backend.client = new_client

            backend._RustBackend__setup_encryption = set_up
            backend._RustBackend__open_client = open_client
            task = asyncio.create_task(backend.run(None))
            for _ in range(int(wait / 0.01)):
                await asyncio.sleep(0.01)
                if task.done() or (new_client or client).synced:
                    break
            result = task.result() if task.done() else None
            for running in {task, *backend._RustBackend__tasks}:
                running.cancel()
            await asyncio.sleep(0)
            return result

    seconds, rust_backend.LOGIN_RETRY_SECONDS = rust_backend.LOGIN_RETRY_SECONDS, 0.02
    logging.getLogger("core.rust_backend").setLevel(logging.CRITICAL)
    try:
        for name, errors in {
            "without errors": [],
            "after lost connections": [lost] * many,
            "after errors of the homeserver": [broken] * many,
            "after its limit": [limited] * 3,
            "after a few refusals": [forbidden] * rust_backend.LOGIN_RETRIES,
        }.items():
            client = Client(list(errors))
            result = await run(client)
            as_same_device = {device for _, device in client.logins} == {"HAL9000"}
            check(f"session ended: logged in again {name}", result is None and client.synced and as_same_device, (result, len(client.logins)))
        client = Client([limited] * 2)
        await run(client)
        pauses = [after[0] - before[0] for before, after in itertools.pairwise(client.logins)]
        check("session ended: waits as long as the homeserver says", len(pauses) == 2 and min(pauses) >= 0.07, pauses)
        client = Client([forbidden] * many)
        check("session ended: gives up after some refusals", await run(client) is False and len(client.logins) == rust_backend.LOGIN_RETRIES + 1, client.logins)
        client = Client([failed(403, "M_USER_DEACTIVATED")])
        check("session ended: gives up if the account is deactivated", await run(client) is False and len(client.logins) == 1, client.logins)
        client = Client([], sessions=4)
        await run(client)
        pauses = [after[0] - before[0] for before, after in itertools.pairwise(client.logins)]
        check("sessions ending right away: pauses between the logins", client.synced and len(pauses) == 3 and min(pauses) >= 0.015, pauses)
        client, new_client = Client([failed(None, "client_refused")]), Client([], sessions=0)
        new_client.logged_in = False
        await run(client, new_client)
        check("session ended, bot unknown: registered and logged in again", new_client.synced and len(new_client.logins) == 1, new_client.logins)
        check("session ended, bot unknown: verification started on the new client", new_client.verification == 1, new_client.verification)
    finally:
        logging.getLogger("core.rust_backend").setLevel(logging.NOTSET)
        rust_backend.LOGIN_RETRY_SECONDS = seconds


class FakeHomeserver:
    """Answers each sync with the next of the given ones. A sync that failed gets the same answer again, like from a real one.
    members: the member events of every room"""

    def __init__(self, syncs: list[dict], members: list[dict] | None = None, name: str | None = None) -> None:
        """:param name: the server name it answers if asked for it"""

        # path, Authorization and content of all requests
        self.requests: list[tuple[str, str | None, str]] = []
        requests = self.requests
        # where to redirect all requests to: an address, "" for another path of the same one, None: nowhere
        self.redirect: str | None = None
        # users' profiles: status and content, always packed, as it's then the unpacked size that counts
        self.profiles: dict[str, tuple[int, dict]] = {}
        # what it answers about rooms, by the end of the path: an address or a room id
        self.rooms: dict[str, dict] = {}
        homeserver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self) -> None:
                content = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(errors="replace")
                requests.append((self.path, self.headers.get("Authorization"), content))
                url = urllib.parse.urlsplit(self.path)
                if homeserver.redirect is not None and not url.path.startswith("/moved"):
                    self.send_response(307)
                    self.send_header("Location", f"{homeserver.redirect}/moved{self.path}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status, body = 200, {}
                if url.path.endswith("/versions"):
                    body = {"versions": ["v1.1", "v1.11", "v1.12"]}
                elif url.path == "/_matrix/key/v2/server" and name:
                    body = {"server_name": name}
                elif url.path.endswith("/login"):
                    body = {"user_id": BOT, "device_id": "HAL9000", "access_token": "pod bay doors"}
                elif url.path.endswith("/sync"):
                    done = int(urllib.parse.parse_qs(url.query).get("since", ["0"])[0])
                    body = {"next_batch": str(min(done + 1, len(syncs))), "device_one_time_keys_count": {"signed_curve25519": 50}}
                    body |= syncs[done] if done < len(syncs) else {}
                elif url.path.endswith("/keys/upload"):
                    body = {"one_time_key_counts": {"signed_curve25519": 50}}
                elif url.path.endswith("/keys/query"):
                    body = {"device_keys": {}}
                elif url.path.endswith("/members") and members is not None:
                    body = {"chunk": members}
                elif (user := urllib.parse.unquote(url.path.rsplit("/", 1)[1])) in homeserver.profiles:
                    status, body = homeserver.profiles[user]
                elif user in homeserver.rooms:
                    body = homeserver.rooms[user]
                else:
                    status, body = 404, {"errcode": "M_NOT_FOUND", "error": "Not found"}
                data = json.dumps(body).encode()
                self.send_response(status)
                if "/profile/" in url.path and "gzip" in self.headers.get("Accept-Encoding", ""):
                    data = gzip.compress(data)
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = answer

            def log_message(self, *args: object) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


async def test_odd_events() -> None:
    """Events the SDK can't handle must neither stop the syncs nor get lost if they change who is in a room"""

    ids = itertools.count(1)
    room, other_room, invited = "!discovery:example.org", "!leonov:example.org", "!europa:example.org"

    def event(kind: str, content: dict, sender: str = HAL, **fields) -> dict:
        number = next(ids)
        return {"type": kind, "content": content, "sender": sender, "event_id": f"$e{number}", "origin_server_ts": 1700000000000 + number, **fields}

    def joined(user: str, membership: str = "join", **content) -> dict:
        return event("m.room.member", {"membership": membership, **content}, user, state_key=user)

    def rooms(events: list, room_id: str = room, state: list | None = None) -> dict:
        return {"rooms": {"join": {room_id: {"timeline": {"events": events, "limited": False, "prev_batch": "p"}, "state": {"events": state or []}}}}}

    def start(version: str) -> dict:
        state = [
            event("m.room.create", {"creator": HAL, "room_version": version}, state_key=""),
            event("m.room.power_levels", {"users": {HAL: 100}}, state_key=""),
        ]
        first = rooms([], state=[*state, joined(HAL), joined(DAVE), joined(BOT)])
        first["rooms"]["join"] |= rooms([], other_room, [*state, joined(HAL), joined(BOT)])["rooms"]["join"]
        return first

    def nested(levels: int) -> list:
        value: list = []
        for _ in range(levels):
            value = [value]
        return value

    def redaction(of: dict, **content) -> dict:
        return event("m.room.redaction", content, redacts=of["event_id"])

    def invite(**content) -> dict:
        state = event("m.room.member", {"membership": "invite", **content}, state_key=BOT)
        return {"rooms": {"invite": {invited: {"invite_state": {"events": [state]}}}}}

    fraction, large, fine = joined(DAVE, x=1.5), joined(DAVE, x=2**60), joined(DAVE)
    deep = joined(DAVE)
    deep["unsigned"] = {"prev_content": {"membership": "join", "x": nested(124)}}
    greeting = event("m.room.message", {"msgtype": "m.text", "body": "Good morning, Dave", "x": [1.5, 2**60, nested(50)]})
    cases: dict[str, tuple[str, list[dict]]] = {
        "two invites with a field of the wrong type": ("11", [invite(is_direct="x"), invite(is_direct="x")]),
        "two invites with a reason of the wrong type": ("11", [invite(reason=5), invite(reason=5)]),
        "a redacted state event with a fraction": ("5", [rooms([fraction]), rooms([redaction(fraction)])]),
        "a redacted state event with a large number": ("5", [rooms([large]), rooms([redaction(large)])]),
        "a redaction with a fraction": ("5", [rooms([fine]), rooms([redaction(fine, x=1.5)])]),
        "a deeply nested event": ("11", [rooms([deep])]),
        "a deeply nested message": ("11", [rooms([event("m.room.message", {"msgtype": "m.text", "body": "x", "x": nested(124)})])]),
        "leaving with a reason of the wrong type": ("11", [rooms([joined(DAVE, "leave", reason=5)])]),
        "leaving with a negative time": ("11", [rooms([joined(DAVE, "leave") | {"origin_server_ts": -1}])]),
    }
    for name, (version, syncs) in cases.items():
        syncs = [start(version), *syncs, rooms([greeting], other_room)]
        homeserver = FakeHomeserver(syncs)
        with tempfile.TemporaryDirectory() as folder:
            try:
                client = await smith_matrix.Client.open(homeserver.url, folder)
                await client.login(BOT, "open the pod bay doors", "test")
                for _ in syncs:
                    result = await client.sync(0)
                members = (await client.room_snapshots())[room]["members"]
                check(f"{name}: the bot still gets messages", [e["event"] for e in result["events"]] == [greeting], result["events"])
                check(f"{name}: the members are right", (DAVE in members) != name.startswith("leaving") and HAL in members, members)
                del client
                gc.collect()
                client = await smith_matrix.Client.open(homeserver.url, folder)
                check(f"{name}: the bot starts again", room in await client.room_snapshots())
            # a panic in the module isn't an Exception
            except BaseException as err:
                check(f"{name}: the bot still gets messages", False, repr(err)[:200])
            finally:
                client = None
                homeserver.close()


async def test_profiles() -> None:
    """Profiles come from any homeserver: large ones are refused, and only the name and the picture are used"""

    homeserver = FakeHomeserver([])
    fine: dict = {"displayname": "Dave", "avatar_url": "mxc://example.org/dave"}
    homeserver.profiles = {
        DAVE: (200, fine | {"org.example.log": ["Open the pod bay doors"] * 100}),
        HAL: (200, {"displayname": ["HAL"], "avatar_url": 9000}),
        "@large:example.org": (200, fine | {"org.example.log": ["Open the pod bay doors"] * 10_000}),
        "@failed:example.org": (502, {"errcode": "M_UNKNOWN", "error": "Daisy, Daisy " * 10_000}),
        "@name:example.org": (200, {"displayname": "x" * 100_000}),
    }
    with tempfile.TemporaryDirectory() as folder:
        try:
            client = await smith_matrix.Client.open(homeserver.url, folder)
            await client.login(BOT, "open the pod bay doors", "test")
            profile = await client.profile(DAVE)
            check("profiles only have the name and the picture", profile == fine, profile)
            profile = await client.profile(HAL)
            check("a name and a picture that aren't text are left out", profile == {}, profile)
            for user in ("@large:example.org", "@failed:example.org", "@name:example.org"):
                try:
                    result = f"{len(str(await client.profile(user)))} characters"
                except smith_matrix.RequestError as err:
                    result = str(err.args[0])
                check(f"large profiles are refused: {user}", result.endswith("more than 65536 bytes"), result[:200])
            try:
                result = str(await client.profile("@frank:example.org"))
            except smith_matrix.RequestError as err:
                result = str(err.args[1:3])
            check("a missing profile is still an error with its status", result == "(404, 'M_NOT_FOUND')", result)
        finally:
            client = None
            homeserver.close()


async def test_room_answers() -> None:
    """What the homeserver answers about a room's address and its summary comes from other servers: large answers are refused"""

    homeserver = FakeHomeserver([])
    servers = [f"discovery{number}.example.org" for number in range(10_000)]
    homeserver.rooms = {
        "#discovery:example.org": {"room_id": "!discovery:example.org", "servers": servers},
        "#large:example.org": {"room_id": "!large:example.org", "servers": servers * 10},
        "!discovery:example.org": {"num_joined_members": 2001, "topic": "Open the pod bay doors"},
        "!large:example.org": {"num_joined_members": 2001, "topic": "Open the pod bay doors " * 100_000},
    }
    with tempfile.TemporaryDirectory() as folder:
        try:
            client = await smith_matrix.Client.open(homeserver.url, folder)
            await client.login(BOT, "open the pod bay doors", "test")
            for name, expected in (("discovery", "!discovery:example.org"), ("large", None), ("missing", None)):
                result = await client.resolve_alias(f"#{name}:example.org")
                check(f"the room of an address, {name}", result == expected, result)
            for name, expected in (("discovery", 2001), ("large", None), ("missing", None)):
                result = await client.joined_member_count(f"!{name}:example.org", None)
                check(f"the number of a room's members, {name}", result == expected, result)
        finally:
            client = None
            homeserver.close()


async def test_unreadable_member() -> None:
    """Up to 1.0.0, whoever left with an event the SDK can't read stayed a member in the store: that must be put right"""
    room = "!discovery:example.org"

    def event(number: int, kind: str, content: dict, sender: str, state_key: str) -> dict:
        sent = 1700000000000 + number
        return {"type": kind, "content": content, "sender": sender, "state_key": state_key, "event_id": f"$e{number}", "origin_server_ts": sent}

    state = [event(0, "m.room.create", {"creator": HAL, "room_version": "11"}, HAL, "")]
    state += [event(number, "m.room.member", {"membership": "join"}, user, user) for number, user in enumerate((HAL, DAVE, BOT), 1)]
    timeline = {"events": [], "limited": False, "prev_batch": "p"}
    syncs = [{"rooms": {"join": {room: {"timeline": timeline, "state": {"events": state}}}}}]
    wrong_type = event(4, "m.room.member", {"membership": "leave", "reason": 5}, DAVE, DAVE)
    wrong_time = event(4, "m.room.member", {"membership": "leave"}, DAVE, DAVE) | {"origin_server_ts": -1}
    for name, left, answers, expected in (
        ("a field of the wrong type", wrong_type, True, {HAL, BOT}),
        ("a negative time", wrong_time, True, {HAL, BOT}),
        ("the homeserver doesn't answer", wrong_type, False, set()),
    ):
        # the homeserver names the room in these, unlike in a sync
        homeserver = FakeHomeserver(syncs, [member | {"room_id": room} for member in (state[1], left, state[3])] if answers else None)
        with tempfile.TemporaryDirectory() as folder:
            client = await smith_matrix.Client.open(homeserver.url, folder)
            await client.login(BOT, "open the pod bay doors", "test")
            await client.sync(0)
            before = set((await client.room_snapshots())[room]["members"])
            check(f"an unreadable member, {name}: everybody is there before", before == {HAL, DAVE, BOT}, before)
            del client
            gc.collect()
            # what 1.0.0 left behind: only the event is new, the list of members isn't
            with contextlib.closing(sqlite3.connect(os.path.join(folder, "matrix-sdk-state.sqlite3"))) as store, store:
                stored = [(row, json.loads(data)) for row, data in store.execute("SELECT rowid, data FROM state_event")]
                rows = [row for row, data in stored if data.get("state_key") == DAVE]
                store.execute("UPDATE state_event SET data = ? WHERE rowid = ?", (json.dumps(left).encode(), *rows))
            client = await smith_matrix.Client.open(homeserver.url, folder)
            after = set((await client.room_snapshots())[room]["members"])
            check(f"an unreadable member, {name}: the members are right after that", after == expected, after)
            client = None
        homeserver.close()


async def test_verification_requests() -> None:
    """Verification requests the SDK doesn't know, e.g. by strangers, must not hold up the syncs"""

    room, plain = "!hal9000:example.org", "!pod:example.org"
    now = int(time.time() * 1000)
    request = {"from_device": "MONOLITH", "methods": ["m.sas.v1"]}

    def state(kind: str, content: dict, key: str = "", sender: str = HAL) -> dict:
        return {"type": kind, "content": content, "sender": sender, "state_key": key, "event_id": f"${kind}{key}", "origin_server_ts": now}

    def message(number: int, content: dict) -> dict:
        return {"type": "m.room.message", "content": content, "sender": HAL, "event_id": f"$m{number}", "origin_server_ts": now}

    def timeline(events: list, room_id: str, start: list | None = None) -> dict:
        return {room_id: {"timeline": {"events": events, "limited": False, "prev_batch": "p"}, "state": {"events": start or []}}}

    start = [
        state("m.room.create", {"creator": HAL, "room_version": "11"}),
        *(state("m.room.member", {"membership": "join"}, user, user) for user in (HAL, DAVE, BOT)),
    ]
    in_room = {"msgtype": "m.key.verification.request", "body": "Open the pod bay doors", "to": BOT, **request}
    to_device = [{"type": "m.key.verification.request", "sender": HAL, "content": {**request, "transaction_id": f"t{n}", "timestamp": now}} for n in range(3)]
    greeting = message(9, {"msgtype": "m.text", "body": "Good morning, Dave"})
    cases: dict[str, dict] = {
        "requests to the bot's device": {"to_device": {"events": to_device}},
        "requests in a room": {"rooms": {"join": timeline([message(n, in_room) for n in range(3)], room)}},
    }
    for name, requests in cases.items():
        first = {"rooms": {"join": timeline([], room, start) | timeline([], plain, start)}}
        homeserver = FakeHomeserver([first, requests, {"rooms": {"join": timeline([greeting], plain)}}])
        with tempfile.TemporaryDirectory() as folder:
            try:
                client = await smith_matrix.Client.open(homeserver.url, folder)
                await client.login(BOT, "open the pod bay doors", "test")
                client.start_verification()
                await client.sync(0)
                before = time.monotonic()
                await client.sync(0)
                result = await client.sync(0)
                took = time.monotonic() - before
                check(f"{name}: the bot gets the next message at once", [e["event"] for e in result["events"]] == [greeting] and took < 3, f"{took:.1f}s")
            finally:
                client = None
                homeserver.close()


async def test_other_homeserver() -> None:
    """The session in the store is only for the homeserver it's from"""

    old = FakeHomeserver([{}], name="example.org")
    warnings: list[str] = []
    collect = logging.Handler()
    collect.emit = lambda record: warnings.append(record.getMessage())
    logging.getLogger("core.homeserver").addHandler(collect)
    session = "Bearer pod bay doors"
    host = "http://localhost:{}"

    async def opened(folder: str, url: str, user_id: str = BOT) -> str:
        """:return: why the backend refused to open its client, empty if it didn't"""
        config = types.SimpleNamespace(
            store_filepath=folder,
            homeserver_url=url,
            user_id=user_id,
            store_passphrase=None,
            exclude_insecure_devices=True,
            login_method="password",
            key_backup=False,
            device_id=None,
        )
        backend = rust_backend.RustBackend(config)
        try:
            await backend.open()
            return ""
        except ConfigError as err:
            return str(err)
        finally:
            for task in backend._RustBackend__tasks:
                task.cancel()
            backend.client = None
            gc.collect()

    async def store(folder: str) -> str:
        path = os.path.join(folder, rust_backend.STORE_FOLDER)
        os.makedirs(path)
        client = await smith_matrix.Client.open(old.url, path)
        await client.login(BOT, "open the pod bay doors", "test")
        del client
        gc.collect()
        return path

    # name of the other homeserver, matrix.user_id, whether the bot has used the old address before, what the error names
    cases: dict[str, tuple[str | None, str, bool, str | None]] = {
        "address and user id of another homeserver": (None, "@hal9000:monolith.example", True, "matrix.user_id"),
        "address and user id of another homeserver, first start with the check": (None, "@hal9000:monolith.example", False, "matrix.user_id"),
        "only the address of another homeserver": ("monolith.example", BOT, True, "monolith.example"),
        "only the address of another homeserver, first start with the check": ("monolith.example", BOT, False, "monolith.example"),
        "an address that doesn't name its homeserver": (None, BOT, True, "can't tell"),
        "another address of the same homeserver": ("example.org", BOT, True, None),
    }
    for name, (server_name, user_id, used, error) in cases.items():
        new = FakeHomeserver([{}], name=server_name)
        with tempfile.TemporaryDirectory() as folder:
            path = await store(folder)
            if used:
                check(f"{name}: the bot starts with the old address", not (problem := await opened(folder, old.url)), problem)
            problem = await opened(folder, host.format(new.server.server_port), user_id)
            sent = any(authorization == session for _, authorization, _ in new.requests)
            if error:
                check(f"{name}: refused, the session isn't sent", error in problem and not sent, (problem, new.requests))
                check(f"{name}: the bot starts with the old address again", not (problem := await opened(folder, old.url)), problem)
            else:
                check(f"{name}: the bot starts", not problem, problem)
            # a new session isn't for the addresses of the one before it
            os.remove(os.path.join(path, "session.json"))
            await opened(folder, old.url)
            check(f"{name}: addresses forgotten without a session", not os.path.exists(os.path.join(path, "homeserver.json")))
        new.close()

    new = FakeHomeserver([{}])
    check("no warning without a redirect", not warnings, warnings)
    for target, name in {new.url: "to another address", "": "to another path of the same address"}.items():
        old.redirect = target
        warnings.clear()
        with tempfile.TemporaryDirectory() as folder:
            await opened(folder, old.url)
        warned = len(warnings) == 1 and f"matrix.homeserver_url redirects to {target}, " in warnings[0]
        check(f"redirect {name}: {'warning naming it' if target else 'no warning'}", warned if target else not warnings, warnings)
    logging.getLogger("core.homeserver").removeHandler(collect)
    new.close()
    old.close()


def test_large_data() -> None:
    """A plugin's data that has grown large is logged, again each time it has doubled"""

    with tempfile.TemporaryDirectory() as folder:
        store = smith_data.JsonFileStore(Plugin("delorean", category="Test", description="Great Scott"), os.path.join(folder, "delorean.json"))
        for size in (9, 11, 12, 19, 21, 9):
            store.write({"flux": "x" * size * 1_000_000})
    sizes: list[str] = re.findall(r"Plugin delorean has (\d+) MB", "\n".join(log.logged))
    check("large data is logged when it gets large and when it has doubled", sizes == ["11", "21"], sizes)


async def main() -> None:
    test_messages()
    await test_captions()
    await test_webfetch()
    await test_image_formats()
    await test_images_taking_long()
    await test_images_memory()
    test_legacydata()
    test_limits()
    test_files()
    test_large_data()
    await test_invites()
    test_upgraded_rooms_in_config()
    await test_exiting_plugins()
    await test_intervals()
    await test_nested_data()
    await test_odd_characters()
    test_backups()
    await test_backend()
    await test_ended_session()
    # before those whose warnings of the module aren't expected, as only this one logs what the module does
    await test_other_homeserver()
    await test_odd_events()
    await test_profiles()
    await test_room_answers()
    await test_unreadable_member()
    await test_verification_requests()


# what the checks provoke, everything else fails them. Data of the old plugin interface is written like it was then
DIRECT_CHAT_LIMIT: str = r"they have 2 direct chats with the bot \(limits\.direct_chats_per_user\)"
EXPECTED: list[Expected] = [
    Expected(r"core\.smith_data \[WARNING\] Plugin delorean has (11|21) MB of data \([^\n]*delorean\.json\)\. [^\n]*", 2),
    Expected(r"core\.scheduler \[ERROR\] bishop is due at [^\n]* again and again, though it has run at [^\n]*: running it every 30 s only"),
    Expected(r"core\.smith_runtime \[ERROR\] Could not write [^\n]*kane[^\n]*: "),
    Expected(r"core\.homeserver \[WARNING\] matrix\.homeserver_url redirects to http://127\.0\.0\.1:\d+, [^\n]*"),
    Expected(r"core\.messages \[WARNING\] Not converting a text of (42000|69000) characters from Markdown, the limit is 10000", 2),
    Expected(r"py\.warnings \[WARNING\] \S+: DeprecationWarning: keys will default to True in jsonpickle 5\.0\.0\n[^\n]*jsonpickle\.(en|de)code\([^\n]*", 3),
    Expected(r"core\.callbacks \[WARNING\] Leaving !dm due to unauthorised invite, it is not a direct chat \(3 joined or invited members\)\."),
    Expected(rf"core\.callbacks \[WARNING\] Rejecting invite to !dm[23] from @hal:example\.org: {DIRECT_CHAT_LIMIT}", 2),
    Expected(r"core\.callbacks \[WARNING\] Rejecting invite to !dm[23] from @hal:example\.org due to unauthorised invite\.", 2),
    Expected(r"core\.callbacks \[WARNING\] Rejecting invite to !dm[45] from @hal:example\.org: more than 5 per hour \(limits\.invites_per_hour\)", 2),
    Expected(r"core\.rust_backend \[WARNING\] Rejecting the invite to !b, as it names several senders: @dave:example\.org, @hal:example\.org"),
    Expected(r"core\.rust_backend \[WARNING\] The identity of @hal:example\.org, whom the bot had verified, has changed: [^\n]*", 2),
]

asyncio.run(main())
# unclosed files and connections are reported when they're deleted
gc.collect()
unexpected: list[str] = log.unexpected(EXPECTED)
check("no unexpected errors or warnings", not unexpected, "\n".join(unexpected))
print(f"\n{len(failed)} failed: {', '.join(failed)}" if failed else "\nall passed")
sys.exit(bool(failed))
