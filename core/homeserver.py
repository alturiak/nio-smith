"""Keeps the bot from sending its session (access token, refresh token) to another homeserver than the one it's from"""

import contextlib
import json
import os
from urllib.parse import urlsplit

import aiohttp

from core import storedjson
from core.errors import ConfigError

# next to the session: the addresses of its homeserver the bot has used it with, the last one at the end
ADDRESSES_FILE: str = "homeserver.json"
TIMEOUT_SECONDS: int = 10
PORTS: dict[str, int] = {"http": 80, "https": 443}


def address(url: str) -> list:
    """Scheme, host and port of matrix.homeserver_url, and the path"""
    try:
        parts = urlsplit(url)
        return [parts.scheme, parts.hostname, parts.port or PORTS.get(parts.scheme), parts.path.rstrip("/")]
    except ValueError as err:
        raise ConfigError(f"matrix.homeserver_url isn't an address: {url} ({err})") from err


def note(store_path: str, url: str) -> None:
    """Remember the address the session is used with"""
    path: str = os.path.join(store_path, ADDRESSES_FILE)
    known: list = storedjson.read(path, [])
    if known[-1:] != [address(url)]:
        storedjson.write(path, [other for other in known if other != address(url)] + [address(url)])


def forget(store_path: str) -> None:
    """Without a session: the next one may be from another homeserver, which mustn't share the addresses of this one"""
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(store_path, ADDRESSES_FILE))


async def server_name(url: str) -> str | None:
    """The name the homeserver at an address gives itself, asked without any credentials. None if it doesn't answer that, as not all addresses do"""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS), trust_env=True) as session:
            async with session.get(url.rstrip("/") + "/_matrix/key/v2/server", allow_redirects=False) as response:
                return str(json.loads(await response.text())["server_name"]).lower() if response.status == 200 else None
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError, KeyError, TypeError):
        return None


async def check(store_path: str, session_user: str, user_id: str, url: str, store: str) -> None:
    """
    To be called before the client is opened, which sends the access token
    :param session_user: the user the session in the store belongs to
    :raises ConfigError: if the session is, or may be, from another homeserver than the one at the address
    """

    path: str = os.path.join(store_path, ADDRESSES_FILE)
    known: list = storedjson.read(path, [])
    if address(url) in known:
        note(store_path, url)
        return
    ours: str = session_user.split(":", 1)[-1].lower()
    configured: str = user_id.split(":", 1)[-1].lower()
    away: str = f"To move the bot to another homeserver, move the whole folder {store} away first and keep it, it has the recovery key of {session_user}"
    if configured != ours:
        raise ConfigError(f"The store in {store} belongs to {session_user}, but matrix.user_id is {user_id}, on another homeserver. {away}")
    name: str | None = await server_name(url)
    if name is not None and name != ours:
        raise ConfigError(f"The store in {store} belongs to {session_user}, but the homeserver at {url} is {name}. Correct matrix.homeserver_url. {away}")
    if name is None and known and address(url)[1] not in [other[1] for other in known]:
        raise ConfigError(
            f"matrix.homeserver_url has changed from {known[-1][1]} to {url}, and the bot can't tell whether that's still the homeserver of {session_user}. "
            f"If it is, delete {path} and start the bot again. {away}"
        )
    note(store_path, url)
