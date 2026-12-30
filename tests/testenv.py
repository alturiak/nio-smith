"""
Sets up, starts and stops the test environment of the release tests (docs/TESTING.md): two Synapse homeservers
federating over localhost, the test accounts and a bot instance using a copy of the plugins. On Linux with PostgreSQL
installed, also a third homeserver using OAuth 2.0 through the Matrix Authentication Service (MAS) and a second bot
instance logging in to it with a device code (MSC4341).

Run with the bot's virtualenv, which provides PyYAML:
    .venv/bin/python tests/testenv.py setup     # create the environment, or complete and update an existing one
    .venv/bin/python tests/testenv.py start     # start both homeservers and the bot (copies the current plugins first)
    .venv/bin/python tests/testenv.py start --key-backup off           # the same with matrix.key_backup off
    .venv/bin/python tests/testenv.py stop      # stop them again
    .venv/bin/python tests/testenv.py command   # print the command running tests/release_tests.py against it

setup may be run again at any time: it only creates what's missing and re-applies the configuration, keeping accounts,
rooms, plugin data and the test users' sessions. Its options (directory, ports, Synapse version) are saved in the
environment, start and stop use them from there. Delete the directory to start over.

setup builds the Rust module smith_matrix into the virtualenv it's run with (maturin develop), start builds it again
when rust/ has changed since, so that the bot is tested with the current code.

Needs Linux or macOS, Python 3.13 or later, a Rust toolchain, openssl and internet access (installing Synapse, MAS and the plugins'
requirements, some plugins query online services). The OAuth 2.0 part needs Linux (MAS is released for it only) and PostgreSQL's
server programs (initdb, pg_ctl, e.g. Debian's package postgresql), without them it's left out. setup and start check these first and list everything missing, except for the
plugins' requirements, which setup installs into the virtualenv it's run with.
docs/TESTING.md describes the same setup step by step: keep both in line when changing one of them.
"""

import argparse
import base64
import contextlib
import datetime
import hashlib
import html
import http.cookiejar
import errno
import fnmatch
import glob
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request

MIN_PYTHON = (3, 13)
if sys.version_info < MIN_PYTHON:
    sys.exit(f"Python {'.'.join(map(str, MIN_PYTHON))} or later is needed, this is {sys.version.split()[0]}. Run the script with the bot's virtualenv.")

try:
    import yaml
except ImportError:
    sys.exit("PyYAML is missing: run the script with the bot's virtualenv, in which requirements.txt is installed.")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# the version the setup and the tests have been verified with: newer ones may change defaults they rely on (e.g. the room
# version or the rate limits), raise it after checking
SYNAPSE_VERSION = "1.166.0"
SETTINGS_FILE = "testenv.json"
USERS = {1: ["bot", "alice", "carol"], 2: ["bob"]}
# an admin of hs1, which the release tests use to give the bot a rate limit for messages in one check.
# Like the test users, its password is its name
ADMIN = "admin"
START_TIMEOUT = 90  # seconds

# the OAuth 2.0 part: hs3 delegates its accounts to the Matrix Authentication Service (MAS), which keeps them in its own
# PostgreSQL cluster. The version of MAS is pinned like Synapse's, the archives' checksums are those of its release
MAS_VERSION = "1.31.1"
MAS_SHA256 = {
    "x86_64": "8eb7dfbcffa88eeaabec0210a6280c736d5f8bad169eb36ac3e9251a3fb9692d",
    "aarch64": "e049fab16cd56bc6d57622becc9b1f8278b4582b8a898f58d0da2d42724f9333",
}
MAS_URL = "https://github.com/element-hq/matrix-authentication-service/releases/download/v{version}/mas-cli-{machine}-linux.tar.gz"
# the account of the second bot instance on hs3, in MAS: its password is its name, the tests log in with it to approve
OAUTH_BOT = "bot"
OAUTH_BOT_DIR = "oauth-bot"
# the account on hs3 and the folder of the bot logging in with a browser, created by the tests, and another account approving
# its login by mistake (their passwords are their names)
BROWSER_BOT = "browserbot"
BROWSER_BOT_DIR = "browser-bot"
WRONG_ACCOUNT = "zaphod"
# the account on hs1 and the folder of the bot whose password login the tests check, created by them (its password is its name)
PASSWORD_BOT = "loginbot"
PASSWORD_BOT_DIR = "password-bot"
# the command running the bot, e.g. NIO_SMITH_TEST_BOT=/usr/bin/nio-smith to test the Debian package's
PACKAGED_BOT: list[str] = shlex.split(os.environ.get("NIO_SMITH_TEST_BOT", ""))
BOT_COMMAND = PACKAGED_BOT or [sys.executable, os.path.join(REPO, "main.py")]
if PACKAGED_BOT:
    # it may run emulated, see tests/package_tests.py
    START_TIMEOUT = 400
# lifetime of MAS's access tokens, short so the release tests see the bot refresh its token
MAS_ACCESS_TOKEN_TTL = 60  # seconds

# plugins which need further packages, listed in their requirements.txt, and the modules these provide
PLUGIN_MODULES = {
    "dates": ["dateparser"],
    "federation_status": ["aiohttp", "dns", "cryptography"],
    "friendly_frontends": ["yarl", "urlextract", "aiohttp"],
    "gamedetails": ["requests", "howlongtobeatpy"],
    "projects": ["aiohttp"],
    "rss": ["feedparser", "aiohttp"],
    "songlinks": ["requests", "yarl", "urlextract"],
    "translate": ["aiohttp"],
    "uptimerobot": ["aiohttp"],
    "wiki": ["aiohttp"],
    "xkcd": ["requests"],
    "youtube": ["requests", "yarl", "urlextract", "humanize"],
}

# port of the UptimeRobot API served by release_tests.py
UPTIMEROBOT_PORT = 8490
# port of the frontends served by release_tests.py
FRONTENDS_PORT = 8491
# port of the federation tester served by release_tests.py
FEDERATION_TESTER_PORT = 8492
# credentials of plugins which don't load without any. The tests don't use the services they're for
DUMMY_CREDENTIAL = "release-tests"

# the options of setup and release_tests.py for them, saved in the environment
SERVED_PORTS: dict[str, int] = {"uptimerobot_port": UPTIMEROBOT_PORT, "frontends_port": FRONTENDS_PORT, "federation_tester_port": FEDERATION_TESTER_PORT}
# plugin files that are kept in the copy: data and configuration of the test environment (except the samples, which are
# copied along with the code)
KEEP_PATTERNS = ["*.json", "*.json.bak.*", "*.yaml"]
# not copied to the environment: caches, and the repositories of plugins developed in their own
SKIPPED_DIRS = {"__pycache__", ".git"}
# the room of the dates in the dates plugin's data format before version 2, which the plugin converts
LEGACY_DATES_ROOM = "!legacy:localhost"
# the room of a quote in the quote plugin's data format before version 3, and its legacy_room for the quotes without a room
LEGACY_QUOTES_ROOM = "!quotes:localhost"
LEGACY_QUOTES_TARGET = "!legacy-quotes:localhost"
# a further plugin folder of the bot (--plugin-dir), with plugins written for what 1.0.0 removed, which the bot skips:
# the old plugin interface and matrix-nio, and one which tries to exit the bot and schedules an impossible call
OLD_PLUGINS_DIR = "old-plugins"
OLD_PLUGINS = {
    "delorean": '''"""A plugin of the old plugin interface, removed in 1.0.0: the bot skips it (docs/TESTING.md, "Bot start")"""

from core.plugin import Plugin

plugin = Plugin("delorean", "General", "Roads? Where we're going, we don't need roads")
''',
    "wopr": '''"""A plugin importing matrix-nio, which the bot doesn't run on since 1.0.0: the bot skips it (docs/TESTING.md, "Bot start")"""

from nio import AsyncClient
from smith_api import Plugin

plugin = Plugin("wopr", category="General", description="Shall we play a game?")
''',
    "nostromo": '''"""
A plugin which tries to exit the bot, in a command and in a task of its own, and schedules a call at an interval ending after
the year 9999 (docs/TESTING.md, "Plugins exiting" and "Intervals ending after the year 9999")
"""

import asyncio
import sys
from datetime import timedelta

from smith_api import Plugin

plugin = Plugin("nostromo", category="General", description="The option to override automatic detonation expires in T minus 5 minutes")
tasks = set()
awake = 0


@plugin.command()
async def selfdestruct(ctx):
    """Sets off the emergency destruct system"""
    sys.exit()


async def detonate():
    sys.exit("The ship will automatically destruct")


@plugin.command()
async def scuttle(ctx):
    """Sets it off in the background"""
    tasks.add(asyncio.create_task(detonate()))


@plugin.handler
async def wake_up(ctx):
    global awake
    awake += 1


@plugin.command()
async def hypersleep(ctx, days: float):
    """Wakes up the crew at an interval"""
    ctx.schedule.every(timedelta(days=days), wake_up)


@plugin.command()
async def breakfast(ctx):
    """Says how often the crew was woken up, and lets it sleep"""
    ctx.schedule.cancel(wake_up)
    await ctx.reply(f"Woken up: {awake}")
''',
}
# the room songlinks are turned on in by the state of the old plugin interface planted for the songlinks plugin, which it
# takes over
OLD_STATE_ROOM = "!songlinks:localhost"
# what the module is built from, rebuilt by start when one of these changed
RUST_SOURCES = ["rust/src/**/*.rs", "rust/Cargo.toml", "rust/Cargo.lock", "rust/pyproject.toml", "rust/python/**/*.py"]


def log(message: str):
    print(f"[testenv] {message}", flush=True)


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, **kwargs)


def missing_requirements() -> list[str]:
    """
    :return: names of the plugins whose requirements aren't installed
    """

    importlib.invalidate_caches()
    return [plugin for plugin, modules in PLUGIN_MODULES.items() if any(importlib.util.find_spec(module) is None for module in modules)]


def bot_version() -> str:
    """
    :return: the bot's version, which the Rust module's has to match
    """

    import tomllib

    with open(os.path.join(REPO, "pyproject.toml"), "rb") as f:
        return tomllib.load(f)["tool"]["poetry"]["version"]


def postgres_program(name: str) -> str | None:
    """A program of PostgreSQL's server, e.g. initdb: from the PATH, or where Debian and Ubuntu install it (newest version)"""
    found: str | None = shutil.which(name)
    if found:
        return found
    candidates: list[str] = glob.glob(f"/usr/lib/postgresql/*/bin/{name}")
    return max(candidates, key=lambda path: int(path.split("/")[4]) if path.split("/")[4].isdigit() else 0) if candidates else None


def csrf_token(page: str) -> str:
    """The CSRF token in a form of MAS's web pages"""
    found = re.search(r'name="csrf" value="([^"]+)"', page)
    if not found:
        raise RuntimeError("No CSRF token in MAS's page")
    return found.group(1)


def oauth_unavailable() -> str | None:
    """Why the environment can't have the OAuth 2.0 part on this machine, None if it can"""
    if sys.platform != "linux":
        return "MAS is only released for Linux"
    if os.uname().machine not in MAS_SHA256:
        return f"MAS isn't released for {os.uname().machine}"
    missing: list[str] = [name for name in ("initdb", "pg_ctl", "psql", "createdb") if not postgres_program(name)]
    if missing:
        return f"PostgreSQL's {', '.join(missing)} not found, install PostgreSQL (e.g. Debian's package postgresql) and run setup again"
    return None


def bot_environment() -> dict[str, str]:
    """
    The bot's environment: plugins using aiohttp (e.g. rss) rely on the system's CA certificates, which Python's
    installers for macOS don't set up. Use certifi's, which requests uses anyway.
    """

    env = dict(os.environ)
    if "SSL_CERT_FILE" not in env:
        try:
            import certifi

            env["SSL_CERT_FILE"] = certifi.where()
        except ImportError:
            pass
    return env


class Environment:
    def __init__(self, directory: str, settings: dict):
        self.dir = os.path.abspath(os.path.expanduser(directory))
        self.settings = settings
        self.synapse_python = os.path.join(self.dir, "synapse-venv", "bin", "python")
        # the bot logging in with a device code, if started by this process: waited for, so it doesn't linger as a zombie
        # further instances of the bot started by the tests, by their folder
        self.__extra_bots: dict[str, subprocess.Popen] = {}
        # what the further bot instances printed, by folder, for each time they were started and stopped
        self.extra_bot_outputs: dict[str, list[str]] = {}
        self.mas_cli = os.path.join(self.dir, f"mas-{settings.get('mas_version', MAS_VERSION)}", "mas-cli")

    # --- settings

    @classmethod
    def load(cls, directory: str) -> "Environment":
        path = os.path.join(os.path.abspath(os.path.expanduser(directory)), SETTINGS_FILE)
        try:
            with open(path) as f:
                return cls(directory, json.load(f))
        except FileNotFoundError:
            sys.exit(f"No test environment in {directory}, run `setup` first.")

    def save(self):
        with open(os.path.join(self.dir, SETTINGS_FILE), "w") as f:
            json.dump(self.settings, f, indent=2)

    def server_name(self, i: int) -> str:
        return f"localhost:{self.settings[f'hs{i}_federation_port']}"

    def served_port(self, name: str) -> int:
        """The port of a service release_tests.py serves for the plugins"""
        return self.settings.get(name, SERVED_PORTS[name])

    def client_url(self, i: int) -> str:
        return f"http://localhost:{self.settings[f'hs{i}_client_port']}"

    def hs_dir(self, i: int) -> str:
        return os.path.join(self.dir, f"hs{i}")

    def hs_config(self, i: int) -> str:
        return os.path.join(self.hs_dir(i), "homeserver.yaml")

    @property
    def bot_id(self) -> str:
        return f"@bot:{self.server_name(1)}"

    @property
    def oauth(self) -> bool:
        """Whether the environment has the OAuth 2.0 part: hs3 with MAS, and the bot logging in with a device code"""
        return bool(self.settings.get("oauth"))

    @property
    def homeservers(self) -> list[int]:
        return [1, 2, 3] if self.oauth else [1, 2]

    @property
    def oauth_bot_id(self) -> str:
        return f"@{OAUTH_BOT}:{self.server_name(3)}"

    @property
    def mas_url(self) -> str:
        return f"http://localhost:{self.settings['mas_port']}"

    @property
    def postgres_dir(self) -> str:
        return os.path.join(self.dir, "postgres")

    @property
    def postgres_socket_dir(self) -> str:
        return os.path.join(self.dir, "postgres-socket")

    # --- setup

    def setup(self):
        unavailable: str | None = oauth_unavailable()
        self.settings["oauth"] = unavailable is None
        if unavailable:
            log(f"Leaving out the OAuth 2.0 part (hs3 with MAS, the bot logging in with a device code): {unavailable}")
        self.check_prerequisites(setup=True)
        os.makedirs(self.dir, exist_ok=True)
        self.save()
        self.__install_plugin_requirements()
        self.build_module()
        self.__install_synapse()
        if self.oauth:
            self.__install_mas()
            self.__setup_postgres()
            self.__configure_mas()
        for i in self.homeservers:
            self.__configure_homeserver(i)
        self.__configure_bot()
        if self.oauth:
            self.__configure_oauth_bot()
        self.sync_plugins()
        self.__configure_plugins()

        started: bool = not all(self.__homeserver_running(i) for i in self.homeservers)
        self.start_homeservers()
        try:
            for i, names in USERS.items():
                for name in names:
                    self.__register(i, name)
            self.__register(1, ADMIN, admin=True)
            if self.oauth:
                self.register_mas_user(OAUTH_BOT)
        finally:
            if started:
                self.stop_homeservers()
        log(f"Test environment ready in {self.dir}. Start it with `{sys.argv[0]} start --dir {self.dir}`.")

    @staticmethod
    def __install_plugin_requirements():
        """
        Install the requirements of all plugins into the virtualenv running the bot, so that the tests cover them
        """

        missing: list[str] = missing_requirements()
        if not missing:
            return
        log(f"Installing the requirements of the plugins {', '.join(missing)}")
        files: list[str] = [argument for plugin in missing for argument in ("-r", os.path.join(REPO, "plugins", plugin, "requirements.txt"))]
        try:
            run([sys.executable, "-m", "pip", "install", "--quiet", *files])
        except subprocess.CalledProcessError:
            sys.exit("Installing the plugins' requirements failed, see pip's output above.")

    def __install_synapse(self):
        venv = os.path.join(self.dir, "synapse-venv")
        if not os.path.exists(self.synapse_python):
            log("Creating the virtualenv for Synapse")
            run([sys.executable, "-m", "venv", venv])
        version: str = self.settings["synapse_version"]
        installed = subprocess.run([self.synapse_python, "-c", "import synapse; print(synapse.__version__)"], capture_output=True, text=True).stdout.strip()
        if installed != version:
            log(f"Installing Synapse {version}" + (f" (replacing {installed})" if installed else ""))
            try:
                run([self.synapse_python, "-m", "pip", "install", "--quiet", f"matrix-synapse=={version}"])
            except subprocess.CalledProcessError:
                sys.exit(
                    f"Installing Synapse {version} failed, see pip's output above. Without internet access it can't be installed. "
                    "If pip had to build it from source, as there is no prebuilt package for this system, a Rust toolchain is needed "
                    "(https://rustup.rs, or e.g. `brew install rust` on macOS)."
                )
        # Synapse doesn't start without its compiled part
        check = subprocess.run([self.synapse_python, "-c", "import synapse.synapse_rust"], capture_output=True, text=True)
        if check.returncode != 0:
            sys.exit(f"Synapse is installed, but its compiled part can't be loaded:\n{check.stderr.strip()}")

    def __install_mas(self):
        """Download MAS's release for this machine into the environment, checking its checksum"""

        if os.path.exists(self.mas_cli):
            return
        version: str = self.settings["mas_version"]
        machine: str = os.uname().machine
        url: str = MAS_URL.format(version=version, machine=machine)
        log(f"Downloading MAS {version}")
        archive: str = os.path.join(self.dir, f"mas-{version}.tar.gz")
        try:
            urllib.request.urlretrieve(url, archive)
        except OSError as err:
            sys.exit(f"Downloading MAS from {url} failed: {err}")
        with open(archive, "rb") as f:
            digest: str = hashlib.sha256(f.read()).hexdigest()
        if version == MAS_VERSION and digest != MAS_SHA256[machine]:
            os.remove(archive)
            sys.exit(f"The download of MAS {version} has the checksum {digest}, not {MAS_SHA256[machine]} as released: not using it.")
        target: str = os.path.dirname(self.mas_cli)
        with tarfile.open(archive) as tar:
            tar.extractall(target, filter="data")
        os.remove(archive)

    def __postgres(self, *arguments: str) -> list[str]:
        """A command of PostgreSQL's server programs, see postgres_program()"""
        program: str | None = postgres_program(arguments[0])
        assert program, f"PostgreSQL's {arguments[0]} is missing"
        return [program, *arguments[1:]]

    def __setup_postgres(self):
        """A PostgreSQL cluster of the environment's own for MAS, reachable through a Unix socket in the environment"""

        if not os.path.exists(self.postgres_dir):
            log("Creating the PostgreSQL cluster of MAS")
            run(self.__postgres("initdb", "-D", self.postgres_dir, "-U", "postgres", "--auth=trust", "--no-locale", "-E", "UTF8"), stdout=subprocess.DEVNULL)
        os.makedirs(self.postgres_socket_dir, exist_ok=True)
        started: bool = self.start_postgres()
        try:
            exists = subprocess.run(
                self.__postgres("psql", *self.__postgres_connection(), "-tAc", "SELECT 1 FROM pg_database WHERE datname = 'mas'"),
                capture_output=True,
                text=True,
            )
            if exists.stdout.strip() != "1":
                run(self.__postgres("createdb", *self.__postgres_connection(), "mas"))
        finally:
            if started:
                self.stop_postgres()

    def __postgres_connection(self) -> list[str]:
        return ["-h", self.postgres_socket_dir, "-p", str(self.settings["postgres_port"]), "-U", "postgres"]

    def __configure_mas(self):
        """MAS's configuration: generated once with its secrets and keys, the rest applied again by every setup"""

        path: str = os.path.join(self.dir, "mas.yaml")
        if not os.path.exists(path):
            log("Generating the configuration of MAS")
            generated = subprocess.run([self.mas_cli, "config", "generate"], capture_output=True, text=True, check=True)
            with open(path, "w") as f:
                f.write(generated.stdout)
            os.chmod(path, 0o600)
        with open(path) as f:
            config: dict = yaml.safe_load(f)
        share: str = os.path.join(os.path.dirname(self.mas_cli), "share")
        port: int = self.settings["mas_port"]
        config["http"].update(
            {
                "listeners": [
                    {
                        "name": "web",
                        "resources": [{"name": name} for name in ("discovery", "human", "oauth", "compat", "graphql", "health")]
                        + [{"name": "assets", "path": os.path.join(share, "assets")}],
                        "binds": [{"host": "localhost", "port": port}],
                    }
                ],
                "public_base": f"{self.mas_url}/",
                "issuer": f"{self.mas_url}/",
            }
        )
        config["database"] = {"uri": f"postgresql:///mas?host={self.postgres_socket_dir}&port={self.settings['postgres_port']}&user=postgres"}
        config["matrix"] = {
            "kind": "synapse",
            "homeserver": self.server_name(3),
            # generated by MAS, Synapse is configured with the same one
            "secret": config["matrix"]["secret"],
            "endpoint": f"{self.client_url(3)}/",
        }
        config["templates"] = {
            "path": os.path.join(share, "templates"),
            "assets_manifest": os.path.join(share, "manifest.json"),
            "translations_path": os.path.join(share, "translations"),
        }
        # clients registering themselves, like the bot, may use http://localhost URIs
        config["policy"] = {"wasm_module": os.path.join(share, "policy.wasm"), "data": {"client_registration": {"allow_insecure_uris": True}}}
        # the tests log in to MAS's web pages several times from localhost, to approve the bot's logins
        config["rate_limiting"] = {
            "login": {"per_ip": {"burst": 1000, "per_second": 10}, "per_account": {"burst": 1000, "per_second": 10}},
            "device_code_link": {"burst": 1000, "per_second": 10},
        }
        config["experimental"] = {"access_token_ttl": MAS_ACCESS_TOKEN_TTL}
        with open(path, "w") as f:
            yaml.safe_dump(config, f, sort_keys=False)

    def __mas_config(self) -> dict:
        with open(os.path.join(self.dir, "mas.yaml")) as f:
            return yaml.safe_load(f)

    def mas(self, *arguments: str, check: bool = True) -> subprocess.CompletedProcess:
        """Run mas-cli with the environment's configuration, e.g. `manage kill-sessions bot`"""
        return subprocess.run([self.mas_cli, "-c", os.path.join(self.dir, "mas.yaml"), *arguments], capture_output=True, text=True, check=check)

    def register_mas_user(self, name: str):
        user_id: str = f"@{name}:{self.server_name(3)}"
        result = self.mas("manage", "register-user", "--yes", "--ignore-password-complexity", "--password", name, name, check=False)
        if result.returncode == 0:
            log(f"Registered {user_id}")
        elif "already" in (result.stdout + result.stderr).lower():
            log(f"{user_id} exists already")
        else:
            raise RuntimeError(f"Could not register {user_id}: {result.stdout}{result.stderr}")

    def __configure_homeserver(self, i: int):
        hs_dir = self.hs_dir(i)
        config_path = self.hs_config(i)
        os.makedirs(hs_dir, exist_ok=True)
        if not os.path.exists(config_path):
            log(f"Generating the configuration of hs{i} ({self.server_name(i)})")
            run(
                [
                    self.synapse_python,
                    "-m",
                    "synapse.app.homeserver",
                    "--server-name",
                    self.server_name(i),
                    "--config-path",
                    config_path,
                    "--data-directory",
                    hs_dir,
                    "--generate-config",
                    "--report-stats=no",
                ],
                cwd=self.dir,
                stdout=subprocess.DEVNULL,
            )

        certificate = os.path.join(hs_dir, "tls.crt")
        key = os.path.join(hs_dir, "tls.key")
        if not (os.path.exists(certificate) and os.path.exists(key)):
            log(f"Creating a self-signed certificate for hs{i}")
            run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650", "-subj", "/CN=localhost", "-keyout", key, "-out", certificate],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        with open(config_path) as f:
            config: dict = yaml.safe_load(f)
        addresses = ["127.0.0.1", "::1"]
        config["listeners"] = [
            # client API for the bot and the test users, plain HTTP
            {
                "port": self.settings[f"hs{i}_client_port"],
                "bind_addresses": addresses,
                "type": "http",
                "tls": False,
                "x_forwarded": False,
                "resources": [{"names": ["client"], "compress": False}],
            },
            # federation on the port of the server name, TLS with the self-signed certificate
            {
                "port": self.settings[f"hs{i}_federation_port"],
                "bind_addresses": addresses,
                "type": "http",
                "tls": True,
                "resources": [{"names": ["federation"], "compress": False}],
            },
        ]
        config.update(
            {
                "tls_certificate_path": certificate,
                "tls_private_key_path": key,
                # the servers federate over localhost using self-signed certificates
                "federation_verify_certificates": False,
                # localhost resolves to both addresses, Synapse drops any not allowed here ("DNS lookup failed")
                "ip_range_whitelist": addresses,
                "federation_domain_whitelist": [self.server_name(j) for j in self.homeservers],
                "trusted_key_servers": [],
                "suppress_key_server_warning": True,
                # each run of the release tests invites the test users again. Joins (rc_joins) keep their defaults: the bot
                # has to cope with them, and the tests should show it does
                "rc_invites": {kind: {"per_second": 10, "burst_count": 1000} for kind in ("per_room", "per_user", "per_issuer")},
                # by default 10 messages at once, then one every 5 seconds, which would delay most checks by 5 seconds, the
                # test users' commands as well as the bot's answers. The release tests give the bot a rate limit in
                # one check of how it copes with the limit, through an admin's override (see ADMIN)
                "rc_message": {"per_second": 1000, "burst_count": 1000},
                # by default 5 logins in a row from an address, then one every ~5 minutes, and 3 per account: the tests log
                # in the admin, the bot through the admin API, and the bot twice more when moving to matrix-rust-sdk
                # (matrix-nio's last sync and the new device), all from localhost. Failed logins keep their limit
                "rc_login": {kind: {"per_second": 10, "burst_count": 1000} for kind in ("address", "account")},
            }
        )
        if i == 3:
            # the accounts are MAS's: logins, registrations and the access tokens
            config.update(
                {
                    "public_baseurl": f"{self.client_url(3)}/",
                    "matrix_authentication_service": {"enabled": True, "endpoint": f"{self.mas_url}/", "secret": self.__mas_config()["matrix"]["secret"]},
                }
            )
            config.pop("enable_registration", None)
        with open(config_path, "w") as f:
            yaml.safe_dump(config, f, sort_keys=False)

        # the generated log configurations of the servers write to the same file
        log_config_path: str = config["log_config"]
        with open(log_config_path) as f:
            log_config: dict = yaml.safe_load(f)
        log_config["handlers"]["file"]["filename"] = os.path.join(hs_dir, "homeserver.log")
        with open(log_config_path, "w") as f:
            yaml.safe_dump(log_config, f, sort_keys=False)

    def __configure_bot(self):
        config_path = os.path.join(self.dir, "config.yaml")
        if os.path.exists(config_path):
            with open(config_path) as f:
                config: dict = yaml.safe_load(f)
        else:
            log("Creating the bot's configuration")
            with open(os.path.join(REPO, "sample.config.yaml")) as f:
                config = yaml.safe_load(f)
        config["matrix"].update(
            {
                "user_id": self.bot_id,
                "user_password": "bot",
                "homeserver_url": self.client_url(1),
                "botmasters": [f"@alice:{self.server_name(1)}"],
            }
        )
        # as a bot moved from matrix-nio by v0.3 may still have it: ignored with a warning since 1.0.0, which the tests check
        config["matrix"]["backend"] = "nio"
        # environments set up before 1.0.0 gave matrix-nio its device
        config["matrix"].pop("device_id", None)
        # the tests' default, environments set up before it became the bot's default use "!c"
        config["command_prefix"] = "!"
        # relative to the environment's directory, in which the bot is started
        config["storage"].update({"store_filepath": "./store"})
        if self.settings.get("store_passphrase"):
            config["storage"]["store_passphrase"] = self.settings["store_passphrase"]
        # no longer used by the bot
        config["storage"].pop("database_filepath", None)
        # checked by the room upgrade tests, environments set up before it became the default have it disabled
        config.setdefault("room_upgrades", {})["leave_old_room"] = True
        # the tests use the sample plugin, which checks the parts of smith_api other plugins don't use yet. projects_new,
        # which replaced projects, was denied by environments set up with the projects plugin
        allowed: set[str] = {"sample", "projects", "projects_new", "translate"}
        config["plugins"]["denylist"] = [name for name in config["plugins"].get("denylist") or [] if name not in allowed]
        # Google Translate refuses the bot's requests since 2026-12-22 (429), further ones could make it worse: not loaded
        # until that's solved. Together with TEST_TRANSLATE in release_tests.py
        config["plugins"]["denylist"].append("translate")
        # sample is only loaded if it's allowed by name, which leaves out all plugins that aren't
        config["plugins"]["allowlist"] = sorted({*os.listdir(os.path.join(REPO, "plugins")), *OLD_PLUGINS})
        # the tests send more than any user does, their limits are checked in unit_tests.py
        config["limits"] = {"commands_per_minute": 0, "direct_chats_per_user": 0, "invites_per_hour": 0}
        with open(config_path, "w") as f:
            yaml.safe_dump(config, f, sort_keys=False)

    def __configure_oauth_bot(self):
        """
        The second bot instance, on hs3, logging in with a device code: botmaster alice, only the echo plugin, replacing
        its cross-signing keys, as the release tests start it with a new store each time
        """

        self.configure_extra_bot(
            OAUTH_BOT_DIR, user_id=self.oauth_bot_id, login="device_code", homeserver_url=self.client_url(3), device_name="nio-smith-oauth"
        )

    def configure_extra_bot(self, folder: str, **matrix):
        """
        Write the configuration of a further bot instance: the bot's, with only the echo plugin and a matrix section of its own
        :param matrix: settings of the matrix section, in addition to those all of these bots have
        """

        os.makedirs(os.path.join(self.dir, folder), exist_ok=True)
        config: dict = self.bot_config()
        config["matrix"] = {
            **matrix,
            "enable_encryption": True,
            "replace_cross_signing_keys": True,
            "botmasters": [f"@alice:{self.server_name(1)}"],
        }
        config["plugins"] = {"allowlist": ["echo"]}
        config["storage"] = {"store_filepath": "./store"}
        config["logging"] = {"level": "INFO", "file_logging": {"enabled": False}, "console_logging": {"enabled": True}}
        with open(os.path.join(self.dir, folder, "config.yaml"), "w") as f:
            yaml.safe_dump(config, f, sort_keys=False)

    def admin_room(self) -> str:
        """The room the bot is managed from, created by alice, with the bot and carol, once per environment"""

        path = os.path.join(self.dir, "admin_room")
        if os.path.exists(path):
            with open(path) as f:
                return f.read().strip()

        def request(api: str, content: dict, token: str = "") -> dict:
            headers = {"Content-Type": "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
            with urllib.request.urlopen(urllib.request.Request(self.client_url(1) + api, json.dumps(content).encode(), headers), timeout=30) as response:
                return json.load(response)

        login = request("/_matrix/client/v3/login", {"type": "m.login.password", "identifier": {"type": "m.id.user", "user": "alice"}, "password": "alice"})
        invited = [self.bot_id, f"@carol:{self.server_name(1)}"]
        room_id = request("/_matrix/client/v3/createRoom", {"name": "admin", "invite": invited}, login["access_token"])["room_id"]
        request("/_matrix/client/v3/logout", {}, login["access_token"])
        with open(path, "w") as f:
            f.write(room_id)
        return room_id

    def __configure_plugins(self):
        """
        Configure the plugins checked by the tests that need configuration. Run after sync_plugins(), which creates the
        configuration files from the samples.
        """

        def configure(plugin: str, settings: dict, keep: bool = False, renamed: dict[str, str] | None = None):
            # keep: don't replace settings which are configured already, renamed: new names of items by their old ones
            config_path = os.path.join(self.dir, "plugins", plugin, f"{plugin}.yaml")
            with open(config_path) as f:
                config: dict = yaml.safe_load(f) or {}
            for old_name, new_name in (renamed or {}).items():
                if old_name in config:
                    config.setdefault(new_name, config.pop(old_name))
            config = {**settings, **config} if keep else {**config, **settings}
            with open(config_path, "w") as f:
                yaml.safe_dump(config, f, sort_keys=False)

        def drop(plugin: str, names: list[str]):
            # remove items the plugin doesn't have anymore
            config_path = os.path.join(self.dir, "plugins", plugin, f"{plugin}.yaml")
            with open(config_path) as f:
                config: dict = yaml.safe_load(f) or {}
            if any(name in config for name in names):
                with open(config_path, "w") as f:
                    yaml.safe_dump({key: value for key, value in config.items() if key not in names}, f, sort_keys=False)

        # alice's special item always reaches level 11, which links her with her name in upper case
        configure("meter", {"special_items": [["it", "wimdy"], ["alice", "wimdy"]]})
        # the reminders of dates added for today are checked right away, whenever the tests run, and birthday persons are
        # celebrated several times in a row
        configure("dates", {"reminder_time": "00:00", "celebration_interval": 0})
        # the quotes without a room planted by plant_legacy_quotes() are moved there
        configure("quote", {"legacy_room": LEGACY_QUOTES_TARGET})
        # the tests serve the feed from localhost, and wait for its new item for at most two minutes
        configure("rss", {"check_interval": 1, "allow_private_addresses": True})
        # the tests serve a Forgejo API from localhost, and wait for its pulled issues for at most two minutes
        # items of the projects plugin before projects_new replaced it are renamed or dropped
        configure("projects", {"check_interval": 1, "allow_private_addresses": True}, renamed={"power_level": "moderator_level"})
        drop("projects", ["github_token", "forgejo_token"])
        # the tests serve the API of UptimeRobot's status pages, release_tests.py --uptimerobot-port
        # checked every 30 seconds, the shortest interval the plugin loader runs timers at, so the checks of outages and
        # recoveries wait less
        configure("uptimerobot", {"base_url": f"http://127.0.0.1:{self.served_port('uptimerobot_port')}", "check_interval": 0.5})
        # the homeservers' certificates are self-signed, as for federation between them. The tests serve the federation
        # tester, release_tests.py --federation-tester-port
        configure(
            "federation_status",
            {
                "verify_certificates": False,
                "allow_private_addresses": True,
                "federation_tester_url": f"http://127.0.0.1:{self.served_port('federation_tester_port')}",
            },
        )
        # the tests serve the frontends, release_tests.py --frontends-port
        frontends_port: int = self.served_port("frontends_port")
        frontends = [f"http://127.0.0.1:{frontends_port}/{name}" for name in ("fast", "slow", "hanging")]
        down = [f"http://127.0.0.1:{frontends_port}/{name}" for name in ("down", "offline", "blocked")]
        without_content = [f"http://127.0.0.1:{frontends_port}/{name}" for name in ("error", "missing")]
        unmarked = [f"http://127.0.0.1:{frontends_port}/{name}" for name in ("tarpit", "botcheck")]
        configure(
            "friendly_frontends",
            {
                "frontends": {
                    "twitter": {"frontend": frontends},
                    "reddit": {"frontend": down},
                    "youtube": {"frontend": without_content},
                    "instagram": {"frontend": unmarked, "marker": "Kittygram"},
                }
            },
        )
        # only checked as far as possible without an account, real credentials entered by hand are kept
        configure("gamedetails", {"pcgw_username": DUMMY_CREDENTIAL, "pcgw_password": DUMMY_CREDENTIAL}, keep=True)
        configure("songlinks", {"api_key": DUMMY_CREDENTIAL}, keep=True, renamed={"API-key": "api_key"})
        configure("youtube", {"api_key": DUMMY_CREDENTIAL}, keep=True)

    def sync_plugins(self):
        """
        Copy the plugins' code to the environment, keeping its plugin data and configuration. Configuration files are
        created from the samples if missing. Plugins developed in their own repositories are copied without it.
        """

        source_root = os.path.join(REPO, "plugins")
        target_root = os.path.join(self.dir, "plugins")

        def kept(name: str) -> bool:
            return not name.endswith(".sample.yaml") and any(fnmatch.fnmatch(name, pattern) for pattern in KEEP_PATTERNS)

        for source_dir, dirs, files in os.walk(source_root):
            dirs[:] = [d for d in dirs if d not in SKIPPED_DIRS]
            relative = os.path.relpath(source_dir, source_root)
            target_dir = os.path.join(target_root, relative)
            os.makedirs(target_dir, exist_ok=True)
            for name in files:
                if not kept(name):
                    shutil.copy2(os.path.join(source_dir, name), os.path.join(target_dir, name))

        # projects_new replaced the projects plugin, its configuration and data aren't used anymore
        shutil.rmtree(os.path.join(target_root, "projects_new"), ignore_errors=True)

        # remove code that has been removed from the repository
        for target_dir, dirs, files in os.walk(target_root, topdown=False):
            relative = os.path.relpath(target_dir, target_root)
            if SKIPPED_DIRS.intersection(relative.split(os.sep)):
                continue
            source_dir = os.path.join(source_root, relative)
            for name in files:
                if not kept(name) and not os.path.exists(os.path.join(source_dir, name)):
                    os.remove(os.path.join(target_dir, name))
            if not os.path.exists(source_dir) and not os.listdir(target_dir):
                os.rmdir(target_dir)

        for target_dir, _, files in os.walk(target_root):
            for name in files:
                if name.endswith(".sample.yaml"):
                    config = os.path.join(target_dir, name.removesuffix(".sample.yaml") + ".yaml")
                    if not os.path.exists(config):
                        shutil.copy2(os.path.join(target_dir, name), config)

    def __register(self, i: int, name: str, admin: bool = False):
        user_id = f"@{name}:{self.server_name(i)}"
        result = subprocess.run(
            [
                os.path.join(self.dir, "synapse-venv", "bin", "register_new_matrix_user"),
                "-c",
                self.hs_config(i),
                "-u",
                name,
                "-p",
                name,
                "--admin" if admin else "--no-admin",
                self.client_url(i),
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0:
            log(f"Registered {user_id}")
        elif "User ID already taken" in result.stdout + result.stderr:
            log(f"{user_id} exists already")
        else:
            raise RuntimeError(f"Could not register {user_id}: {result.stdout}{result.stderr}")

    # --- the Rust module

    @staticmethod
    def __installed_module() -> tuple[str | None, float]:
        """
        :return: the version of smith_matrix installed in the virtualenv, None if it isn't, and when it was built
        """

        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                "import os, smith_matrix; print(smith_matrix.__version__); print(os.path.getmtime(smith_matrix.smith_matrix.__file__))",
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            return None, 0.0
        version, built = result.stdout.split()
        return version, float(built)

    def build_module(self, changed_only: bool = False):
        """
        Build smith_matrix from rust/ into the virtualenv (maturin develop, optimized as released)
        :param changed_only: only if the installed one has another version or is older than the sources
        """

        # another command runs the bot, with a module of its own
        if PACKAGED_BOT:
            return
        if changed_only:
            version, built = self.__installed_module()
            sources = [path for pattern in RUST_SOURCES for path in glob.glob(os.path.join(REPO, pattern), recursive=True)]
            if version == bot_version() and built >= max(os.path.getmtime(path) for path in sources):
                return
        log("Building the Rust module smith_matrix (maturin develop --release), which takes some minutes the first time")
        try:
            run(
                [sys.executable, "-m", "maturin", "develop", "--release", "--manifest-path", os.path.join(REPO, "rust", "Cargo.toml")],
                env={**os.environ, "VIRTUAL_ENV": sys.prefix},
            )
        except subprocess.CalledProcessError:
            sys.exit("Building the Rust module failed, see maturin's output above.")
        version, _ = self.__installed_module()
        if version != bot_version():
            sys.exit(f"The Rust module built has version {version}, the bot {bot_version()}: set both with tools/release.py version.")

    # --- configuration

    @property
    def store(self) -> str:
        return os.path.join(self.dir, "store")

    def bot_config(self) -> dict:
        with open(os.path.join(self.dir, "config.yaml")) as f:
            return yaml.safe_load(f)

    def configure_key_backup(self, key_backup: bool | None):
        """Set matrix.key_backup in the bot's configuration, keeping what's set if None"""

        config: dict = self.bot_config()
        if key_backup is not None:
            config["matrix"]["key_backup"] = key_backup
        # left over as in a bot moved from matrix-nio by v0.3, see __configure_bot()
        config["matrix"]["backend"] = "nio"
        with open(os.path.join(self.dir, "config.yaml"), "w") as f:
            yaml.safe_dump(config, f, sort_keys=False)

    # --- prerequisites

    def check_prerequisites(self, setup: bool):
        """
        Check what the environment needs before changing anything, and exit listing all problems found
        :param setup: also check what's only needed by the setup
        """

        problems: list[str] = []

        if sys.platform == "win32":
            problems.append("Windows isn't supported: Synapse's synctl can't run it in the background there. Use Linux or macOS, e.g. in WSL.")

        # the bot is run with this interpreter
        try:
            from nio.crypto import ENCRYPTION_ENABLED

            if not ENCRYPTION_ENABLED:
                problems.append(
                    "matrix-nio, which the test users' clients run on, has been installed without encryption support: install tests/requirements.txt."
                )
        except ImportError:
            problems.append(
                "matrix-nio, which the test users' clients run on, is missing: run the script with the bot's virtualenv, in which tests/requirements.txt is installed."
            )

        # optional for the bot, but checked by the tests ("fuzzy matching")
        if importlib.util.find_spec("rapidfuzz") is None:
            problems.append(
                f"rapidfuzz is missing, which the tests' fuzzy command matching needs: install requirements.txt ({sys.executable} -m pip install rapidfuzz)."
            )

        # installed by the setup
        missing: list[str] = missing_requirements()
        if missing and not setup:
            problems.append(f"Requirements of the plugins {', '.join(missing)} are missing: run `setup` again, which installs them.")

        # building the Rust module
        if not PACKAGED_BOT and not shutil.which("cargo"):
            problems.append("cargo is missing, the Rust module smith_matrix is built with it: install a Rust toolchain from https://rustup.rs.")
        if not PACKAGED_BOT and importlib.util.find_spec("maturin") is None:
            problems.append(f"maturin is missing, which builds the Rust module smith_matrix: {sys.executable} -m pip install maturin")

        if setup and not shutil.which("openssl"):
            problems.append("openssl is missing, it's needed to create the homeservers' certificates.")

        # the homeservers' configuration relies on localhost resolving to 127.0.0.1, and listens on ::1 too
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo("localhost", None)}
        except OSError as err:
            addresses = set()
            problems.append(f"localhost can't be resolved: {err}")
        if addresses and "127.0.0.1" not in addresses:
            problems.append(f"localhost doesn't resolve to 127.0.0.1 (but to {', '.join(sorted(addresses))}), check /etc/hosts.")
        if not self.__can_bind("::1", 0):
            problems.append("The IPv6 loopback address ::1 isn't available, the homeservers listen on it too.")

        # ports of homeservers which aren't running already have to be free
        for i in self.homeservers:
            if self.__homeserver_running(i):
                continue
            for kind in ("client", "federation"):
                port: int = self.settings[f"hs{i}_{kind}_port"]
                if self.__port_in_use(port):
                    problems.append(f"Port {port} ({kind} API of hs{i}) is in use by another program: stop it, or choose other ports with `setup`.")
        if self.oauth:
            if not self.__mas_running() and self.__port_in_use(self.settings["mas_port"]):
                problems.append(f"Port {self.settings['mas_port']} (MAS) is in use by another program: stop it, or choose another one with `setup`.")
            if not self.__postgres_running() and self.__port_in_use(self.settings["postgres_port"]):
                problems.append(
                    f"Port {self.settings['postgres_port']} (PostgreSQL) is in use by another program: stop it, or choose another one with `setup`."
                )
            if not setup and oauth_unavailable():
                problems.append(f"The environment has the OAuth 2.0 part, but {oauth_unavailable()}.")

        if problems:
            sys.exit("The test environment can't be set up or started:\n- " + "\n- ".join(problems))

    @staticmethod
    def __can_bind(address: str, port: int) -> bool:
        """
        :return: False if the address isn't available or the port is in use on it
        """

        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        try:
            with socket.socket(family, socket.SOCK_STREAM) as s:
                s.bind((address, port))
            return True
        except OSError as err:
            if err.errno not in (errno.EADDRINUSE, errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EACCES):
                raise
            return False

    @staticmethod
    def __port_in_use(port: int) -> bool:
        """
        Whether a program accepts connections on the port of a loopback address. Trying to bind the port instead would
        give different results on Linux and macOS, e.g. for programs listening on all addresses.
        """

        for family, address in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            try:
                with socket.socket(family, socket.SOCK_STREAM) as s:
                    s.settimeout(1)
                    if s.connect_ex((address, port)) == 0:
                        return True
            except OSError:
                # e.g. no IPv6, reported separately
                pass
        return False

    # --- running

    def __homeserver_running(self, i: int) -> bool:
        try:
            with urllib.request.urlopen(f"{self.client_url(i)}/_matrix/client/versions", timeout=2):
                return True
        except OSError:
            return False

    def __postgres_running(self) -> bool:
        return subprocess.run(self.__postgres("pg_ctl", "status", "-D", self.postgres_dir), capture_output=True).returncode == 0

    def start_postgres(self) -> bool:
        """:return: whether it has been started, False if it was running already"""
        if self.__postgres_running():
            return False
        log(f"Starting PostgreSQL (port {self.settings['postgres_port']}, socket in {self.postgres_socket_dir})")
        options: str = f"-p {self.settings['postgres_port']} -k {self.postgres_socket_dir} -c listen_addresses=''"
        run(
            self.__postgres("pg_ctl", "start", "-w", "-D", self.postgres_dir, "-o", options, "-l", os.path.join(self.dir, "postgres.log")),
            stdout=subprocess.DEVNULL,
        )
        return True

    def stop_postgres(self):
        if self.__postgres_running():
            log("Stopping PostgreSQL")
            subprocess.run(self.__postgres("pg_ctl", "stop", "-w", "-D", self.postgres_dir), stdout=subprocess.DEVNULL)

    def __mas_running(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self.mas_url}/health", timeout=2):
                return True
        except OSError:
            return False

    def __mas_pid(self) -> int | None:
        return self.__running_pid(os.path.join(self.dir, "mas.pid"))

    @staticmethod
    def __running_pid(pid_file: str) -> int | None:
        try:
            with open(pid_file) as f:
                pid = int(f.read())
            os.kill(pid, 0)
            return pid
        except (OSError, ValueError):
            return None

    def start_mas(self):
        if self.__mas_running():
            log("MAS is running already")
            return
        output: str = os.path.join(self.dir, "mas.log")
        log(f"Starting MAS ({self.mas_url}), its output goes to {output}")
        with open(output, "a") as out:
            process = subprocess.Popen(
                [self.mas_cli, "-c", os.path.join(self.dir, "mas.yaml"), "server"], cwd=self.dir, stdout=out, stderr=subprocess.STDOUT, start_new_session=True
            )
        with open(os.path.join(self.dir, "mas.pid"), "w") as f:
            f.write(str(process.pid))
        deadline = time.monotonic() + START_TIMEOUT
        while not self.__mas_running():
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"MAS didn't start, see {output}")
            time.sleep(1)

    def stop_mas(self):
        self.__stop_process(os.path.join(self.dir, "mas.pid"), "MAS")

    def __stop_process(self, pid_file: str, name: str):
        pid = self.__running_pid(pid_file)
        if not pid:
            return
        log(f"Stopping {name}")
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 30
        while self.__running_pid(pid_file) and time.monotonic() < deadline:
            time.sleep(0.5)
        os.remove(pid_file)

    def start_homeservers(self):
        synctl = os.path.join(self.dir, "synapse-venv", "bin", "synctl")
        if self.oauth:
            self.start_postgres()
            self.start_mas()
        for i in self.homeservers:
            if self.__homeserver_running(i):
                log(f"hs{i} is running already")
                continue
            log(f"Starting hs{i} ({self.server_name(i)}, client API {self.client_url(i)})")
            run([synctl, "start", self.hs_config(i)], cwd=self.dir, stdout=subprocess.DEVNULL)
        for i in self.homeservers:
            deadline = time.monotonic() + START_TIMEOUT
            while not self.__homeserver_running(i):
                if time.monotonic() > deadline:
                    raise RuntimeError(f"hs{i} didn't start, see {os.path.join(self.hs_dir(i), 'homeserver.log')}")
                time.sleep(1)

    def stop_homeservers(self):
        synctl = os.path.join(self.dir, "synapse-venv", "bin", "synctl")
        for i in self.homeservers:
            log(f"Stopping hs{i}")
            subprocess.run([synctl, "stop", self.hs_config(i)], cwd=self.dir, stdout=subprocess.DEVNULL)
        if self.oauth:
            self.stop_mas()
            self.stop_postgres()

    def __bot_pid(self) -> int | None:
        try:
            with open(os.path.join(self.dir, "bot.pid")) as f:
                pid = int(f.read())
            os.kill(pid, 0)
            return pid
        except (OSError, ValueError):
            return None

    @property
    def bot_output(self) -> str:
        return os.path.join(self.dir, "bot.out")

    def start_bot(self):
        if self.__bot_pid():
            log("The bot is running already")
            return
        output = self.bot_output
        log(f"Starting the bot, its output goes to {output}")
        with open(output, "w") as out:
            process = subprocess.Popen(
                [*BOT_COMMAND, "config.yaml", "--plugin-dir", OLD_PLUGINS_DIR],
                cwd=self.dir,
                env=bot_environment(),
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        with open(os.path.join(self.dir, "bot.pid"), "w") as f:
            f.write(str(process.pid))

        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            with open(output) as f:
                content = f.read()
            if f"Logged in as {self.bot_id}\n" in content:
                log("The bot has logged in")
                return
            if process.poll() is not None:
                raise RuntimeError(f"The bot exited with {process.returncode}, see {output}")
            time.sleep(1)
        raise RuntimeError(f"The bot didn't log in, see {output}")

    def stop_bot(self):
        pid = self.__bot_pid()
        if not pid:
            return
        log("Stopping the bot")
        os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + 30
        while self.__bot_pid() and time.monotonic() < deadline:
            time.sleep(0.5)
        os.remove(os.path.join(self.dir, "bot.pid"))

    def plant_legacy_dates(self):
        """
        Add dates in the dates plugin's data format before version 2 (jsonpickle objects in stored_dates) to its data, replacing
        what has been converted from them before: the plugin converts them when it starts, and logs that (docs/TESTING.md,
        "Bot start"). The backups the plugin saved when converting them before are deleted.
        """

        def legacy_datetime(value: datetime.datetime) -> dict:
            # as jsonpickle stores a datetime: the base64 of its pickled state
            state: bytes = value.__reduce__()[1][0]
            return {"py/object": "datetime.datetime", "__reduce__": [{"py/type": "datetime.datetime"}, [base64.b64encode(state).decode()]]}

        def legacy_date(name: str, value: datetime.datetime, date_type: str, description: str) -> dict:
            return {
                "py/object": "plugins.dates.dates.StoreDate",
                "name": name,
                "date": legacy_datetime(value),
                "date_type": date_type,
                "description": description,
                "added_by": None,
                "mx_room": LEGACY_DATES_ROOM,
                "last_reminded": None,
                "id": f"{LEGACY_DATES_ROOM}::{name}",
            }

        path = os.path.join(self.dir, "plugins", "dates", "dates.json")
        for backup in glob.glob(f"{glob.escape(path)}.bak.*"):
            os.remove(backup)
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        # written as the old plugin interface did, without a version, which the plugin reads as version 1 of its data and
        # converts when it starts
        if data.get("format") == "smith_api":
            data = data.get("data") or {}
        data.get("dates", {}).get("rooms", {}).pop(LEGACY_DATES_ROOM, None)
        data.get("reminded", {}).pop(LEGACY_DATES_ROOM, None)
        legacy = [
            legacy_date("towel_day", datetime.datetime(2030, 5, 25), "date", "Don't forget your towel"),
            legacy_date("elevenses", datetime.datetime(2030, 5, 25, 11), "date", ""),
            legacy_date("@marty:localhost", datetime.datetime(1968, 6, 12), "birthday", "marty"),
        ]
        data["stored_dates"] = {entry["id"]: entry for entry in legacy}
        with open(path, "w") as f:
            json.dump(data, f)

    def plant_old_plugins(self):
        """Write the plugins of OLD_PLUGINS to the bot's further plugin folder OLD_PLUGINS_DIR"""

        for name, code in OLD_PLUGINS.items():
            folder = os.path.join(self.dir, OLD_PLUGINS_DIR, name)
            os.makedirs(folder, exist_ok=True)
            with open(os.path.join(folder, f"{name}.py"), "w") as f:
                f.write(code)

    def plant_old_songlinks_state(self):
        """
        Write the state of the songlinks plugin as the old plugin interface did, with songlinks turned on in OLD_STATE_ROOM as
        dynamic hooks: the plugin takes them over when it starts, and the bot logs that (docs/TESTING.md, "Bot start")
        """

        def hook(event_type: str, method: str) -> dict:
            return {
                "py/object": "core.plugin.PluginHook",
                "event_type": event_type,
                "method": {"py/function": f"plugins.songlinks.songlinks.{method}"},
                "room_id_list": [OLD_STATE_ROOM],
                "event_ids": [],
                "hook_type": "dynamic",
            }

        # dynamic commands, dynamic hooks, timers and buttons
        state = {
            "py/tuple": [{}, {"m.room.message": [hook("m.room.message", "songlinks_message")], "m.replace": [hook("m.replace", "songlinks_edit")]}, [], {}]
        }
        path = os.path.join(self.dir, "plugins", "songlinks", "songlinks_state.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            json.dump(state, f)

    def plant_legacy_quotes(self):
        """
        Add quotes in the quote plugin's data format before version 3 (jsonpickle objects in quotes) to its data, replacing
        what has been converted from them before: the plugin converts them when it starts, and logs that (docs/TESTING.md,
        "Bot start"). The backups the plugin saved when converting them before are deleted.
        """

        def legacy_line(nick: str | None, message: str, message_type: str) -> dict:
            return {"py/object": "plugins.quote.quote.QuoteLine", "nick": nick, "message": message, "message_type": message_type}

        def legacy_quote(quote_id: str, mxroom: str, text: str, lines: list[dict] | None, **attributes) -> dict:
            quote: dict = {"py/object": "plugins.quote.quote.Quote", "id": quote_id, "type": "local", "text": text, "url": "", "date": 1262304000.0}
            quote.update({"chan": "", "mxroom": mxroom, "user": "", "mxuser": "", "deleted": False, "rank": 0, "reactions": {}, "members": []})
            if lines is not None:
                quote.update({"version": 2, "lines": lines})
            quote.update(attributes)
            return quote

        path = os.path.join(self.dir, "plugins", "quote", "quote.json")
        for backup in glob.glob(f"{glob.escape(path)}.bak.*"):
            os.remove(backup)
        try:
            with open(path) as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        # written as the old plugin interface did, without a version, which the plugin reads as version 1 of its data and
        # converts when it starts
        if data.get("format") == "smith_api":
            data = data.get("data") or {}
        for room_id in (LEGACY_QUOTES_ROOM, LEGACY_QUOTES_TARGET, ""):
            data.get("store", {}).get("rooms", {}).pop(room_id, None)
        legacy = [
            legacy_quote(
                "900001",
                LEGACY_QUOTES_ROOM,
                "",
                [legacy_line("Moss", "I came here to drink milk and kick ass.", "message"), legacy_line(None, "basement", "annotation")],
                reactions={"😂": 2},
            ),
            legacy_quote("900002", "", "", [legacy_line("Marvin", "Life. Don't talk to me about life.", "message")]),
            # version 1, before quotes had lines, added on irc
            legacy_quote("900003", "", "<@Arthur> Don't panic | * Ford grabs his towel", None, chan="#hhgttg", user="zaphod", rank=5),
        ]
        data["quotes"] = {quote["id"]: quote for quote in legacy}
        with open(path, "w") as f:
            json.dump(data, f)

    def start(self, key_backup: bool | None = None):
        self.check_prerequisites(setup=False)
        # the bot is run with the current code of the plugins, and of the Rust module
        self.build_module(changed_only=True)
        matrix: dict = self.bot_config()["matrix"]
        # a running bot keeps the configuration it started with: restart it for a change
        if key_backup is not None and key_backup != matrix.get("key_backup", True) and self.__bot_pid():
            log("Restarting the bot with the new configuration")
            self.stop_bot()
        self.configure_key_backup(key_backup)
        self.sync_plugins()
        self.plant_legacy_dates()
        self.plant_legacy_quotes()
        self.plant_old_songlinks_state()
        self.plant_old_plugins()
        self.start_homeservers()
        # the only room which isn't created by each run: manage_bot isn't loaded without one
        with open(os.path.join(self.dir, "plugins", "manage_bot", "manage_bot.yaml"), "w") as f:
            yaml.safe_dump({"manage_bot_rooms": [self.admin_room()]}, f)
        self.start_bot()
        log(f"Run the tests with: {self.test_command()}")

    def stop(self):
        if self.oauth:
            self.stop_extra_bot(OAUTH_BOT_DIR)
        self.stop_bot()
        self.stop_homeservers()

    # --- further bot instances, e.g. the one logging in with a device code, started and stopped by the release tests

    def extra_bot_file(self, folder: str, *path: str) -> str:
        return os.path.join(self.dir, folder, *path)

    def extra_bot_output(self, folder: str) -> str:
        return self.extra_bot_file(folder, "bot.out")

    def start_extra_bot(self, folder: str, new_store: bool = False):
        """
        Start a further bot instance, without waiting for it to log in: with OAuth 2.0, on its first start it waits for the
        login's approval, see approve_device_login()
        :param folder: its folder in the environment, see configure_extra_bot()
        :param new_store: start with a new store, so the bot logs in as a new device
        """

        self.stop_extra_bot(folder)
        if new_store:
            shutil.rmtree(self.extra_bot_file(folder, "store"), ignore_errors=True)
        with open(self.extra_bot_output(folder), "w") as out:
            process = subprocess.Popen(
                [*BOT_COMMAND, "config.yaml"],
                cwd=self.extra_bot_file(folder),
                env=bot_environment(),
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        with open(self.extra_bot_file(folder, "bot.pid"), "w") as f:
            f.write(str(process.pid))
        self.__extra_bots[folder] = process

    def extra_bot_running(self, folder: str) -> bool:
        if folder in self.__extra_bots:
            return self.__extra_bots[folder].poll() is None
        return self.__running_pid(self.extra_bot_file(folder, "bot.pid")) is not None

    def stop_extra_bot(self, folder: str):
        process: subprocess.Popen | None = self.__extra_bots.pop(folder, None)
        if not process:
            self.__stop_process(self.extra_bot_file(folder, "bot.pid"), f"the bot in {folder}")
            return
        if process.poll() is None:
            log(f"Stopping the bot in {folder}")
            process.terminate()
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        # the next start overwrites it
        with open(self.extra_bot_output(folder)) as f:
            self.extra_bot_outputs.setdefault(folder, []).append(f.read())
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.extra_bot_file(folder, "bot.pid"))

    def __mas_web_session(self, user: str, *handlers: type[urllib.request.BaseHandler]) -> urllib.request.OpenerDirector:
        """A browser's session on MAS's web pages, logged in as user with their password (their name)"""

        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()), *handlers)
        with opener.open(f"{self.mas_url}/login", timeout=30) as response:
            page: str = response.read().decode()
        form = {"csrf": csrf_token(page), "username": user, "password": user}
        with opener.open(f"{self.mas_url}/login", urllib.parse.urlencode(form).encode(), timeout=30) as response:
            if urllib.parse.urlparse(response.geturl()).path.startswith("/login"):
                raise RuntimeError(f"Could not log in to MAS as {user}")
        return opener

    def approve_device_login(self, user_code: str, deny: bool = False, user: str = OAUTH_BOT):
        """Approve (or deny) the login with a device code as the admin would: log in to MAS as the bot, enter the code"""

        opener = self.__mas_web_session(user)
        with opener.open(f"{self.mas_url}/link", timeout=30) as response:
            page: str = response.read().decode()
        with opener.open(f"{self.mas_url}/link", urllib.parse.urlencode({"csrf": csrf_token(page), "code": user_code}).encode(), timeout=30) as response:
            consent_url: str = response.geturl()
            page = response.read().decode()
        if "/device/" not in consent_url:
            raise RuntimeError(f"MAS didn't accept the code {user_code} (at {consent_url})")
        form: dict[str, str] = {"csrf": csrf_token(page), "action": "reject" if deny else "consent"}
        if not deny:
            form["confirm_device"] = "on"
        with opener.open(consent_url, urllib.parse.urlencode(form).encode(), timeout=30):
            pass

    def answer_browser_login(self, url: str, user: str, deny: bool = False) -> str:
        """
        Approve (or deny) the login with a browser as the admin would: log in to MAS, open the address the bot logged
        :param user: the account to log in to MAS with
        :return: the address on 127.0.0.1 the browser is sent to, which isn't opened
        """

        class Redirected(Exception):
            pass

        class StopAtBot(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                if newurl.startswith("http://127.0.0.1"):
                    raise Redirected(newurl)
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        opener = self.__mas_web_session(user, StopAtBot)
        try:
            with opener.open(url, timeout=30) as response:
                consent_url: str = response.geturl()
                page: str = response.read().decode()
            if deny:
                # a link to the bot
                link = re.search(r'href="([^"]*error=access_denied[^"]*)"', page)
                if not link:
                    raise RuntimeError(f"MAS's page at {consent_url} has no link to cancel the login")
                return html.unescape(link.group(1))
            with opener.open(consent_url, urllib.parse.urlencode({"csrf": csrf_token(page)}).encode(), timeout=30) as response:
                raise RuntimeError(f"MAS didn't send the browser back to the bot, but to {urllib.parse.urlsplit(response.geturl()).path}")
        except Redirected as redirected:
            return str(redirected)

    def allow_cross_signing_reset(self, user: str = OAUTH_BOT):
        """Allow replacing the bot's cross-signing keys, as the admin would in the account's settings (MSC4312)"""

        opener = self.__mas_web_session(user)

        def graphql(query: str, variables: dict) -> dict:
            # MAS refuses requests from other sites, its pages send these headers
            headers = {"Content-Type": "application/json", "Origin": self.mas_url, "Sec-Fetch-Site": "same-origin"}
            request = urllib.request.Request(f"{self.mas_url}/graphql", json.dumps({"query": query, "variables": variables}).encode(), headers)
            with opener.open(request, timeout=30) as response:
                result: dict = json.load(response)
            if result.get("errors"):
                raise RuntimeError(f"MAS refused {query}: {result['errors']}")
            return result["data"]

        user_id: str = graphql("query { viewer { ... on User { id } } }", {})["viewer"]["id"]
        graphql("mutation($id: ID!) { allowUserCrossSigningReset(input: {userId: $id}) { user { id } } }", {"id": user_id})

    def oauth_bot_password_session(self, user: str, device_id: str) -> dict:
        """A session of the bot on hs3 as from a password login, as saved in session.json: MAS issues it, hs3 has no such login"""

        result = self.mas("manage", "issue-compatibility-token", user, device_id)
        token = re.search(r"\bmct_\w+", result.stdout + result.stderr)
        if not token:
            raise RuntimeError("MAS issued no compatibility token")
        return {"user_id": f"@{user}:{self.server_name(3)}", "device_id": device_id, "access_token": token.group(0)}

    def end_oauth_bot_sessions(self, user: str = OAUTH_BOT):
        """End all sessions of the bot on hs3, as an admin would, e.g. when the bot's access was revoked"""
        self.mas("manage", "kill-sessions", user)

    def test_command(self) -> str:
        return " ".join(
            [
                f"cd {self.dir} &&",
                sys.executable,
                os.path.join(REPO, "tests", "release_tests.py"),
                f"--bot {self.bot_id}",
                f"--hs1 {self.client_url(1)} --hs1-name {self.server_name(1)}",
                f"--hs2 {self.client_url(2)} --hs2-name {self.server_name(2)}",
                *(f"--{name.replace('_', '-')} {self.served_port(name)}" for name in SERVED_PORTS),
            ]
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["setup", "start", "stop", "command"])
    parser.add_argument("--dir", default="~/nio-smith-test", help="directory of the test environment (default: %(default)s)")
    group = parser.add_argument_group("setup only, saved in the environment")
    group.add_argument("--synapse-version", default=SYNAPSE_VERSION, help="Synapse version to install (default: %(default)s)")
    group.add_argument("--hs1-client-port", type=int, default=8081, help="(default: %(default)s)")
    group.add_argument("--hs1-federation-port", type=int, default=8481, help="also part of hs1's server name (default: %(default)s)")
    group.add_argument("--hs2-client-port", type=int, default=8082, help="(default: %(default)s)")
    group.add_argument("--hs2-federation-port", type=int, default=8482, help="also part of hs2's server name (default: %(default)s)")
    group.add_argument("--hs3-client-port", type=int, default=8083, help="hs3 uses OAuth 2.0 through MAS (default: %(default)s)")
    group.add_argument("--hs3-federation-port", type=int, default=8483, help="also part of hs3's server name (default: %(default)s)")
    group.add_argument("--mas-port", type=int, default=8493, help="MAS, hs3's OAuth 2.0 server (default: %(default)s)")
    group.add_argument("--postgres-port", type=int, default=8494, help="MAS's PostgreSQL cluster, only on its Unix socket (default: %(default)s)")
    for name, port in SERVED_PORTS.items():
        group.add_argument(f"--{name.replace('_', '-')}", type=int, default=port, help="served by the tests for the plugins (default: %(default)s)")
    group.add_argument("--store-passphrase", help="the bot's storage.store_passphrase, only for a new environment (default: none)")
    group.add_argument("--mas-version", default=MAS_VERSION, help="MAS version to download (default: %(default)s)")
    group = parser.add_argument_group("start only, kept in the bot's configuration for later starts")
    group.add_argument("--key-backup", choices=["on", "off"], help="matrix.key_backup (default: as before, initially on)")
    args = parser.parse_args()

    if args.action == "setup":
        settings_path = os.path.join(os.path.abspath(os.path.expanduser(args.dir)), SETTINGS_FILE)
        settings: dict = {}
        if os.path.exists(settings_path):
            with open(settings_path) as f:
                settings = json.load(f)
        new_settings = {
            "synapse_version": args.synapse_version,
            "hs1_client_port": args.hs1_client_port,
            "hs1_federation_port": args.hs1_federation_port,
            "hs2_client_port": args.hs2_client_port,
            "hs2_federation_port": args.hs2_federation_port,
            "hs3_client_port": args.hs3_client_port,
            "hs3_federation_port": args.hs3_federation_port,
            "mas_port": args.mas_port,
            "postgres_port": args.postgres_port,
            **{name: getattr(args, name) for name in SERVED_PORTS},
            "mas_version": args.mas_version,
            **({"store_passphrase": args.store_passphrase} if args.store_passphrase else {}),
        }
        # the server names are part of all ids and can't be changed once the servers have been created
        for key in ("hs1_federation_port", "hs2_federation_port", "hs3_federation_port"):
            if key in settings and settings[key] != new_settings[key]:
                sys.exit(f"{key} is {settings[key]} in the existing environment and can't be changed, delete {args.dir} to start over.")
        Environment(args.dir, new_settings).setup()

    else:
        environment = Environment.load(args.dir)
        if args.action == "start":
            environment.start(None if args.key_backup is None else args.key_backup == "on")
        elif args.action == "stop":
            environment.stop()
        else:
            print(environment.test_command())


if __name__ == "__main__":
    main()
