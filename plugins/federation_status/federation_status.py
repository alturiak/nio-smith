from typing import Any

# -*- coding: utf8 -*-
import asyncio
import base64
import datetime
import ipaddress
import json
import random
import socket
import ssl
import time

import aiohttp
from yarl import URL
import dns.asyncresolver
import dns.exception
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from dataclasses import dataclass, field
import logging

from smith_api import CommandContext, Context, MatrixConnectionError, MatrixRequestError, Plugin, Room, TimerContext, UserError, escape

# the plugin's logger, as ctx.log, for the functions without a context
logger = logging.getLogger("plugins.federation_status")


@dataclass
class Config:
    """federation_status.yaml"""

    # the rooms whose servers are checked and in which the commands are offered, all if empty
    room_list: list[str] = field(default_factory=list)
    # days before a certificate expires to warn about it
    warn_cert_expiry: int = 7
    # minutes after which a server is checked again
    server_max_age: int = 60
    # post when servers go offline and come back
    report_connectivity_changes: bool = False
    # minutes between two checks of whether servers need to be checked again
    check_frequency: int = 5
    # servers that aren't reported
    server_ignore_list: list[str] = field(default_factory=list)
    # federation tester asked about servers the bot or its homeserver doesn't reach, and about the bot's homeserver, empty to never ask one
    federation_tester_url: str = "https://federationtester.matrix.org"
    # verify the servers' certificates when checking them from the bot, like homeservers do
    verify_certificates: bool = True
    # also check whether the bot's homeserver reaches the servers, by requesting profiles of their users
    check_homeserver: bool = True
    # check servers on loopback, private and other non-public addresses, e.g. homeservers in the bot's own network
    allow_private_addresses: bool = False
    # the power level needed to check the servers right away and to list those of all rooms
    power_level: int = 50


plugin = Plugin(
    "federation_status",
    category="Matrix",
    description="Keeps track of federation status with all homeservers in the bot's rooms",
    config=Config,
    data_version=2,
)
# the configuration, for the helpers without a context
settings: Config = Config()


@plugin.on_start
async def read_settings(ctx: Context):
    global settings
    settings = ctx.config


# timeouts of the checks in seconds
CONNECT_TIMEOUT: float = 5.0
REQUEST_TIMEOUT: float = 10.0
# of .well-known files
MAX_REDIRECTS: int = 5
TESTER_TIMEOUT: float = 30.0
# homeservers retry federation requests, give them time
HOMESERVER_TIMEOUT: float = 90.0
# for a server from the bot, with all its lookups, .well-known and addresses
CHECK_TIMEOUT: float = 60.0
# servers checked at the same time
CONCURRENT_CHECKS: int = 10
# targets of SRV records and addresses that are tried for a server
MAX_TARGETS: int = 8
MAX_ADDRESSES: int = 8
# bytes of a server's answer, unpacked. They usually have a few KiB, keys with 2000 old ones 200 KiB
MAX_ANSWER_BYTES: int = 256 * 1024
# reports of the federation tester contain the keys and certificates of each address
MAX_REPORT_BYTES: int = 1024 * 1024
# characters kept of a server's software and version
MAX_TEXT: int = 100
# characters of an error shown or logged
MAX_ERROR: int = 500


def short_text(value: Any) -> str | None:
    """:return: a text from a server's answer, cut off at MAX_TEXT characters, None if it isn't text. Characters without UTF-8 become a question mark."""

    if not isinstance(value, str):
        return None
    # lone surrogates, half of a character, can't be stored
    value = value[: MAX_TEXT + 1].encode(errors="replace").decode()
    return value if len(value) <= MAX_TEXT else value[: MAX_TEXT - 1] + "…"


class Server:
    # added later, missing in data stored by earlier versions
    error: str | None = None
    homeserver_reachable: bool | None = None
    homeserver_error: str | None = None
    tester_reachable: bool | None = None
    tester_error: str | None = None
    is_own_server: bool = False

    def __init__(self, server_name: str):
        self.server_name: str = server_name
        self.last_update: datetime.datetime | None = None
        self.last_alive: datetime.datetime | None = None
        self.cert_expiry: datetime.datetime | None = None
        self.last_posted_warning: datetime.datetime = datetime.datetime(1970, 1, 1)
        self.software: str | None = None
        self.version: str | None = None
        # why the server is offline, None if it's online
        self.error: str | None = None
        # whether the bot's homeserver reaches the server, None if unknown, e.g. for its own server
        self.homeserver_reachable: bool | None = None
        # why the bot's homeserver doesn't reach the server
        self.homeserver_error: str | None = None
        # whether the federation tester reaches the server, None if it hasn't been asked
        self.tester_reachable: bool | None = None
        # why the federation tester doesn't reach the server
        self.tester_error: str | None = None
        # whether it's the bot's homeserver
        self.is_own_server: bool = False
        self.currently_alive: bool = False

    # attributes holding a point in time, kept as ISO 8601 text in the plugin's data
    TIMES: tuple[str, ...] = ("last_update", "last_alive", "cert_expiry", "last_posted_warning")

    def to_dict(self) -> dict[str, Any]:
        """:return: the server's data, as kept in the plugin's data"""

        values: dict[str, Any] = dict(vars(self))
        for name in self.TIMES:
            values[name] = values[name].isoformat() if values.get(name) else None
        return values

    @classmethod
    def from_dict(cls, values: dict[str, Any]) -> "Server":
        """:return: a server from the plugin's data"""

        server: Server = cls(values["server_name"])
        for name, value in values.items():
            if name in cls.TIMES:
                value = datetime.datetime.fromisoformat(value) if value else None
            elif name in ("software", "version"):
                # versions up to 1.0.0 have stored whatever the server answered
                value = short_text(value)
            setattr(server, name, value)
        if server.last_posted_warning is None:
            server.last_posted_warning = datetime.datetime(1970, 1, 1)
        return server

    def is_alive(self) -> bool:
        """
        Checks if the server is currently alive, e.g. if last_alive >= last_update.
        :return:
        """

        return bool(self.last_alive and self.last_update and self.last_alive >= self.last_update)

    def federates(self) -> bool:
        """
        Checks whether the server federates with the bot's homeserver: whether the homeserver reaches it, or the bot if
        that's unknown. For the bot's homeserver: whether the federation tester reaches it, from outside, or the bot if
        that's unknown.
        """

        if self.is_own_server and self.tester_reachable is not None:
            return self.tester_reachable
        return self.homeserver_reachable if self.homeserver_reachable is not None else self.currently_alive

    def has_problem(self) -> bool:
        """
        Checks whether the bot or its homeserver doesn't reach the server
        """

        return not self.currently_alive or self.homeserver_reachable is False or (self.is_own_server and self.tester_reachable is False)

    def is_expired(self) -> bool:
        """
        Checks if the server's certificate is currently expired
        :return: False if its expiry date is unknown
        """

        return self.cert_expiry is not None and self.cert_expiry <= datetime.datetime.now()

    async def last_updated_within(self, timeframe: datetime.timedelta) -> bool:
        """
        Checks whether the server has been successfully updated within the given timeframe
        :param timeframe:
        :return:
        """

        return self.last_update > (datetime.datetime.now() - timeframe)

    async def needs_update(self) -> bool:
        """
        Checks whether the server's data needs to be updates
        :return:
        """

        # server has never been checked successfully
        if self.last_update is None:
            return True

        # server is currently offline, for the bot or its homeserver, and hasn't been offline for more than a week
        elif self.has_problem() and self.last_alive and self.last_alive > datetime.datetime.now() - datetime.timedelta(days=7):
            return True

        # certificate will expire in less than 10 minutes
        elif self.cert_expiry and self.cert_expiry < datetime.datetime.now() + datetime.timedelta(minutes=10):
            return True

        # server hasn't been updated for more than server_max_age (+-5 minutes to distribute updates a little)
        elif not await self.last_updated_within(datetime.timedelta(minutes=settings.server_max_age + random.randint(-5, 5))):
            return True

        else:
            return False

    async def needs_warning(self) -> bool:
        """
        Warn once, if a certificate expiration date is known, is in the future, but less than warn_steps away, and once
        after it has expired
        :return:
        """

        # TODO: only report servers that have been offline for more than 5 minutes, but report expired certs immediately?

        warn_steps: list[datetime.timedelta] = [
            datetime.timedelta(minutes=10),
            datetime.timedelta(days=1),
            datetime.timedelta(days=settings.warn_cert_expiry),
        ]

        step: datetime.timedelta
        if not self.cert_expiry:
            return False
        elif self.is_expired():
            return self.last_posted_warning < self.cert_expiry
        else:
            for step in warn_steps:
                if datetime.datetime.now() < self.cert_expiry < (datetime.datetime.now() + step) and self.last_posted_warning < (
                    datetime.datetime.now() - step
                ):
                    return True
            return False

    async def federation_test(self, session: aiohttp.ClientSession, ctx: Context, tls: ssl.SSLContext, user_id: str | None):
        """
        Check the server from the bot and from the bot's homeserver, and update its data. The federation tester is
        asked about the bot's homeserver, for a view from outside, and about servers the bot or its homeserver doesn't
        reach, to tell whether the problem is on their side or on ours. It doesn't learn about other servers.
        :param session: the session to make requests with
        :param ctx: the context, to check the server from the bot's homeserver
        :param tls: the TLS context to query the server with
        :param user_id: one of the server's users, to ask the bot's homeserver for
        """

        logger.debug(f"Updating {self.server_name}")
        self.is_own_server = self.server_name == ctx.bot.server_name
        # both run to their end, whatever happens to the other one. Cancelling still works, e.g. when the bot is stopped.
        local_error, homeserver_error = await asyncio.gather(self.local_test(session, tls), self.homeserver_test(ctx, user_id), return_exceptions=True)
        if local_error is not None:
            text: str = self.unexpected("from the bot", local_error, self.error)
            # running out of memory says nothing about the server, it keeps its status
            if not isinstance(local_error, MemoryError):
                self.mark_offline(text)
        if homeserver_error is not None:
            self.homeserver_error = self.unexpected("from the bot's homeserver", homeserver_error, self.homeserver_error)
            self.homeserver_reachable = None
        if settings.federation_tester_url and (self.is_own_server or self.has_problem()):
            try:
                await self.tester_test(session)
            except Exception as err:
                self.tester_reachable = None
                logger.warning(f"Asking the federation tester about {self.server_name} failed: {repr(err)[:MAX_ERROR]}")
        else:
            self.tester_reachable = None
            self.tester_error = None

    async def homeserver_test(self, ctx: Context, user_id: str | None):
        """
        Check whether the bot's homeserver reaches the server, by requesting the profile of one of its users, which the
        homeserver fetches over federation. The server is reachable if it answers, even if it doesn't know the user or
        refuses the request. Stays unknown for the homeserver's own server, if check_homeserver is off, and if the
        homeserver's answer doesn't tell, e.g. if it's rate-limited.
        :param user_id: one of the server's users, None if there are none
        """

        own_server: str = ctx.bot.server_name
        if not ctx.config.check_homeserver or self.server_name == own_server:
            self.homeserver_reachable = None
            self.homeserver_error = None
            return
        if not user_id:
            return

        try:
            await asyncio.wait_for(ctx.users.profile(user_id), HOMESERVER_TIMEOUT)
        except (asyncio.TimeoutError, MatrixConnectionError, aiohttp.ClientError, OSError) as err:
            # the bot couldn't ask its homeserver, which says nothing about the server
            logger.debug(f"Profile request for {user_id} failed: {err!r}")
            return
        except MatrixRequestError as err:
            if err.status is not None and err.status >= 500:
                self.homeserver_reachable = False
                # the homeserver's answer, without what the bot asked for
                self.homeserver_error = f"{str(err).split(': ', 1)[-1]} (HTTP {err.status})"
                logger.debug(f"{self.server_name} is unreachable from {own_server}: {self.homeserver_error}")
            elif err.status is not None and err.status != 429:
                # the server answered, even if it doesn't know the user or refuses the request
                self.homeserver_reachable = True
                self.homeserver_error = None
            return
        self.homeserver_reachable = True
        self.homeserver_error = None

    def unexpected(self, where: str, error: BaseException, previous: str | None) -> str:
        """
        Log an exception nobody expected during a check, once as long as it stays the same: servers are checked every few minutes
        :param previous: the error of the last check
        :return: a text for it, without what the server answered
        """

        text: str = f"unexpected answer ({type(error).__name__})"
        logger.log(logging.DEBUG if previous == text else logging.WARNING, f"Checking {self.server_name} {where} failed: {repr(error)[:MAX_ERROR]}")
        return text

    async def local_test(self, session: aiohttp.ClientSession, tls: ssl.SSLContext):
        """
        Check the server from the bot, for CHECK_TIMEOUT at most
        :param session: the session to make requests with
        :param tls: the TLS context to query the server with
        """

        # before anything can fail, so that the server isn't checked again each time and has no outdated certificate
        self.last_update = datetime.datetime.now()
        self.cert_expiry = None
        errors: list[str] = []
        try:
            async with asyncio.timeout(CHECK_TIMEOUT):
                await self.query_addresses(session, tls, errors)
        except TimeoutError:
            self.mark_offline("; ".join([f"check not finished within {CHECK_TIMEOUT:.0f} seconds", *errors]))

    async def query_addresses(self, session: aiohttp.ClientSession, tls: ssl.SSLContext, errors: list[str]):
        """
        Resolve the addresses of the server's federation API, read their certificates, and query the server's version
        and keys. It's alive if at least one of its addresses answers.
        :param session: the session to make requests with
        :param tls: the TLS context to query the server with
        :param errors: gets the errors of the addresses
        """

        resolved: Resolved = await resolve_server_name(session, self.server_name)
        addresses: list[tuple[str, int]] = await resolve_addresses(resolved.targets)
        if not addresses:
            self.mark_offline(f"no address found for {', '.join(f'{host}:{port}' for host, port in resolved.targets) or self.server_name}")
            return

        expiry_dates: list[datetime.datetime | None] = await asyncio.gather(
            *(certificate_expiry(address, port, resolved.tls_name) for address, port in addresses)
        )
        # unknown if no certificate could be retrieved
        self.cert_expiry = min((date for date in expiry_dates if date), default=None)

        # those that have shown a certificate first, so that the others don't use up the time
        answered: dict[tuple[str, int], bool] = {address: date is not None for address, date in zip(addresses, expiry_dates)}
        for address, port in sorted(addresses, key=lambda address: not answered[address]):
            try:
                version: dict[str, Any] = await query_server(session, address, port, resolved, self.server_name, tls)
            except FederationError as err:
                errors.append(f"{format_address(address, port)}: {err}")
                continue
            self.software = short_text(version.get("name"))
            self.version = short_text(version.get("version"))
            self.last_alive = datetime.datetime.now()
            self.currently_alive = True
            self.error = None
            return
        self.mark_offline("; ".join(errors))

    def mark_offline(self, error: str):
        """
        Mark the server as offline
        :param error: why it's offline
        """

        logger.debug(f"{self.server_name} is offline: {error}")
        self.currently_alive = False
        # texts of servers may contain anything, e.g. surrogates, which can't be stored
        self.error = " ".join(error.encode(errors="replace").decode().split())[:MAX_ERROR]

    async def tester_test(self, session: aiohttp.ClientSession):
        """
        Ask the federation tester whether it reaches the server. Its opinion stays unknown if it can't be reached.
        :param session: the session to make requests with
        """

        self.tester_reachable = None
        self.tester_error = None
        try:
            async with session.get(
                settings.federation_tester_url.rstrip("/") + "/api/report",
                params={"server_name": self.server_name},
                timeout=aiohttp.ClientTimeout(total=TESTER_TIMEOUT),
            ) as response:
                if response.status != 200:
                    logger.warning(f"Federation tester answered {response.status} for {self.server_name}")
                    return
                federation_data: Any = await read_json(response, MAX_REPORT_BYTES)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, UnicodeDecodeError) as err:
            logger.warning(f"Connection to federation tester failed: {err}")
            return
        if not isinstance(federation_data, dict) or "FederationOK" not in federation_data:
            logger.warning(f"Unexpected answer of the federation tester for {self.server_name}")
            return

        self.tester_reachable = bool(federation_data["FederationOK"])
        if not self.tester_reachable:
            self.tester_error = tester_error(federation_data)
            logger.debug(f"{self.server_name} is unreachable from the federation tester: {self.tester_error}")


class FederationError(Exception):
    """A server's federation API couldn't be reached or answered unexpectedly"""


class Resolved:
    """The result of resolving a server name, as described by the spec (Server-Server API, Resolving server names)"""

    def __init__(self, targets: list[tuple[str, int]], tls_name: str, host_header: str):
        # hostnames or IP addresses and ports to connect to, in the order to try them
        self.targets: list[tuple[str, int]] = targets
        # the hostname the certificate has to be valid for
        self.tls_name: str = tls_name
        # the Host header of requests
        self.host_header: str = host_header


def is_ip_address(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def format_address(host: str, port: int) -> str:
    """
    :return: host and port, IPv6 addresses in brackets
    """

    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def split_host_port(address: str, default_port: int = 8448) -> tuple[str, int]:
    """
    Splits a server name or address into host and port, e.g. "nostromo.example.net:443", "[2001:db8::1]:8448" or
    "1.2.3.4"
    :param address: a hostname, IPv4 or IPv6 address (in brackets if followed by a port), optionally followed by a port
    :param default_port: the port if there is none
    :return: the host without brackets or a trailing ".", and the port
    """

    host: str = address
    port: int = default_port
    if address.startswith("["):
        host, _, rest = address[1:].partition("]")
        if rest.startswith(":"):
            port = int(rest[1:])
    elif address.count(":") == 1:
        host, port_str = address.split(":")
        port = int(port_str)
    return host.rstrip("."), port


def has_port(address: str) -> bool:
    """
    :return: whether a server name or delegated server name has an explicit port
    """

    return address.rpartition("]")[2].startswith(":") if address.startswith("[") else ":" in address


async def read_json(response: aiohttp.ClientResponse, max_bytes: int = MAX_ANSWER_BYTES) -> Any:
    """
    :param max_bytes: how much is read at most. It counts unpacked, as a small compressed answer may become a huge one
    :return: a server's answer, always read as UTF-8, whatever encoding it names
    :raise ValueError: if it isn't JSON, nested too deeply or too large
    """

    content: bytearray = bytearray()
    async for chunk in response.content.iter_chunked(64 * 1024):
        content += chunk
        if len(content) > max_bytes:
            raise ValueError(f"answer larger than {max_bytes // 1024} KiB")
    try:
        return json.loads(content.decode())
    except RecursionError:
        raise ValueError("answer nested too deeply")


async def fetch_well_known(session: aiohttp.ClientSession, hostname: str) -> str | None:
    """
    Fetch the delegated server name from https://<hostname>/.well-known/matrix/server
    :return: the delegated server name, None if there's none or it's invalid
    """

    try:
        url: URL = URL(f"https://{hostname}/.well-known/matrix/server")
        data: Any = None
        # redirects are followed here: the connection doesn't ask the resolver about addresses
        for _ in range(MAX_REDIRECTS + 1):
            if url.scheme not in ("http", "https") or not url.host:
                return None
            if is_ip_address(url.host) and not settings.allow_private_addresses and not is_public(url.host):
                return None
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT), allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308) and "Location" in response.headers:
                    url = url.join(URL(response.headers["Location"]))
                    continue
                if response.status != 200:
                    return None
                data = await read_json(response)
                break
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, UnicodeDecodeError) as err:
        logger.debug(f"No .well-known for {hostname}: {err}")
        return None
    delegated: Any = data.get("m.server") if isinstance(data, dict) else None
    if not isinstance(delegated, str) or not delegated:
        return None
    try:
        if not 0 < split_host_port(delegated)[1] < 65536:
            return None
    except ValueError:
        return None
    return delegated


async def lookup_srv(hostname: str) -> list[tuple[str, int]]:
    """
    Look up the SRV records of a server's federation API, _matrix-fed._tcp, or the deprecated _matrix._tcp
    :return: the first MAX_TARGETS targets and ports, ordered by priority and weight, an empty list if there are no records
    """

    for service in ("_matrix-fed._tcp", "_matrix._tcp"):
        try:
            answer = await dns.asyncresolver.resolve(f"{service}.{hostname}", "SRV", lifetime=CONNECT_TIMEOUT)
        except dns.exception.DNSException:
            continue
        records = sorted(answer, key=lambda record: (record.priority, -record.weight))
        targets: list[tuple[str, int]] = [(record.target.to_text(omit_final_dot=True), record.port) for record in records]
        # a target of "." means that the service isn't available
        return [(target, port) for target, port in targets if target not in ("", ".")][:MAX_TARGETS]
    return []


async def resolve_server_name(session: aiohttp.ClientSession, server_name: str) -> Resolved:
    """
    Resolve a server name to the targets of its federation API, as described by the spec
    :param session: the session to fetch .well-known with
    :param server_name: the server name
    :return: the targets, the hostname certificates have to be valid for and the Host header of requests
    """

    hostname, port = split_host_port(server_name)
    # IP literals and explicit ports are used as they are
    if is_ip_address(hostname) or has_port(server_name):
        return Resolved([(hostname, port)], hostname, server_name)

    delegated: str | None = await fetch_well_known(session, hostname)
    if delegated:
        delegated_host, delegated_port = split_host_port(delegated)
        if is_ip_address(delegated_host) or has_port(delegated):
            return Resolved([(delegated_host, delegated_port)], delegated_host, delegated)
        srv_targets: list[tuple[str, int]] = await lookup_srv(delegated_host)
        return Resolved(srv_targets or [(delegated_host, 8448)], delegated_host, delegated_host)

    srv_targets = await lookup_srv(hostname)
    return Resolved(srv_targets or [(hostname, 8448)], hostname, hostname)


def is_public(address: str) -> bool:
    """:return: whether an IP address belongs to the internet, not to the bot's computer or network"""

    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        # IPv4 addresses inside IPv6 ones: mapped, 6to4 and NAT64
        embedded = ip.ipv4_mapped or ip.sixtofour
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public(str(embedded))
    return ip.is_global and not ip.is_multicast


class PublicResolver(aiohttp.ThreadedResolver):
    """Only resolves to public addresses, unless allow_private_addresses is set"""

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> list[Any]:
        results = await super().resolve(host, port, family)
        if not settings.allow_private_addresses and not all(is_public(result["host"]) for result in results):
            raise OSError(f"{host} is not a public address")
        return results


def choose_addresses(targets: list[list[tuple[str, int]]]) -> list[tuple[str, int]]:
    """
    Choose the addresses to try, MAX_ADDRESSES at most: the first IPv4 and the first IPv6 address of each target, then
    their second ones and so on, so that neither a target nor a protocol with many addresses leaves no room for the others
    :param targets: the addresses and ports of each target, in the order to try them
    :return: the chosen ones in the same order, without duplicates
    """

    ranks: dict[tuple[str, int], tuple[int, int]] = {}
    for number, addresses in enumerate(targets):
        counts: dict[bool, int] = {False: 0, True: 0}
        for address in addresses:
            if address not in ranks:
                is_ipv6: bool = ":" in address[0]
                ranks[address] = (counts[is_ipv6], number)
                counts[is_ipv6] += 1
    chosen: list[tuple[str, int]] = sorted(ranks, key=lambda address: ranks[address])[:MAX_ADDRESSES]
    return [address for address in ranks if address in chosen]


async def resolve_addresses(targets: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """
    Resolve the targets' hostnames to their IPv4 and IPv6 addresses
    :return: IP addresses and ports, without duplicates, MAX_ADDRESSES at most
    """

    loop = asyncio.get_running_loop()
    found: list[list[tuple[str, int]]] = []
    for host, port in targets:
        try:
            infos = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), REQUEST_TIMEOUT)
        except (OSError, ValueError, asyncio.TimeoutError) as err:
            # ValueError: not a hostname, e.g. a part of it is too long
            logger.debug(f"Resolving {host!r} failed: {err}")
            continue
        addresses: list[tuple[str, int]] = []
        counts: dict[int, int] = {socket.AF_INET: 0, socket.AF_INET6: 0}
        for family, _, _, _, sockaddr in infos:
            # a name may have thousands of addresses
            if counts.get(family, MAX_ADDRESSES) >= MAX_ADDRESSES:
                continue
            counts[family] += 1
            if not settings.allow_private_addresses and not is_public(sockaddr[0]):
                logger.debug(f"{host} has the address {sockaddr[0]}, which isn't public (allow_private_addresses)")
                continue
            addresses.append((sockaddr[0], port))
        found.append(addresses)
    return choose_addresses(found)


def tls_context() -> ssl.SSLContext:
    """
    :return: the TLS context for requests to servers, verifying their certificates unless verify_certificates is off.
             It takes a while and about 1 MB to load the certificate authorities, so use it for all servers.
    """

    context: ssl.SSLContext = ssl.create_default_context()
    if not settings.verify_certificates:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


async def query_server(session: aiohttp.ClientSession, address: str, port: int, resolved: Resolved, server_name: str, tls: ssl.SSLContext) -> dict[str, Any]:
    """
    Query a server's version and keys at one of its addresses
    :param session: the session to make requests with
    :param address: the IP address to connect to
    :param port: the port to connect to
    :param resolved: the server name's resolution, for the certificate's hostname and the Host header
    :param server_name: the server name, which its keys have to name
    :param tls: the TLS context, see tls_context()
    :return: the server's software and version, e.g. {"name": "Synapse", "version": "1.166.0"}
    :raise FederationError: if the server can't be reached, its certificate is invalid or its answers are unexpected
    """

    base_url: str = f"https://{format_address(address, port)}"
    request_args: dict[str, Any] = {
        "headers": {"Host": resolved.host_header},
        "ssl": tls,
        # also sent if certificates aren't verified, as some servers refuse connections without it
        "server_hostname": None if is_ip_address(resolved.tls_name) else resolved.tls_name,
        "timeout": aiohttp.ClientTimeout(total=REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT),
        "allow_redirects": False,
    }
    try:
        async with session.get(f"{base_url}/_matrix/key/v2/server", **request_args) as response:
            if response.status != 200:
                raise FederationError(f"keys: HTTP {response.status}")
            keys: Any = await read_json(response)
        async with session.get(f"{base_url}/_matrix/federation/v1/version", **request_args) as response:
            if response.status != 200:
                raise FederationError(f"version: HTTP {response.status}")
            version: Any = await read_json(response)
    except aiohttp.ClientConnectorCertificateError as err:
        certificate_error: Exception = err.certificate_error
        raise FederationError(f"invalid certificate: {getattr(certificate_error, 'verify_message', None) or certificate_error}")
    except aiohttp.ClientConnectorError as err:
        raise FederationError(connection_error(err.os_error))
    except asyncio.TimeoutError:
        raise FederationError("timeout")
    except (aiohttp.ClientError, ValueError, UnicodeDecodeError) as err:
        raise FederationError(str(err) or type(err).__name__)

    if not isinstance(keys, dict) or keys.get("server_name") != server_name:
        raise FederationError(f"keys of another server: {keys.get('server_name') if isinstance(keys, dict) else None}")
    if not keys.get("verify_keys"):
        raise FederationError("no keys")
    if not isinstance(keys.get("valid_until_ts"), int) or keys["valid_until_ts"] < time.time() * 1000:
        raise FederationError("keys expired")
    if not keys_signed(keys, server_name):
        raise FederationError("keys not signed by the server")
    server: Any = version.get("server") if isinstance(version, dict) else None
    return server if isinstance(server, dict) else {}


def unpadded_base64_decode(value: str) -> bytes:
    return base64.b64decode(value + "=" * (-len(value) % 4))


def canonical_json(value: Any) -> bytes:
    """
    :return: the canonical JSON of a value, as signed in Matrix
    """

    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def keys_signed(keys: dict[str, Any], server_name: str) -> bool:
    """
    Checks whether a server's keys (/_matrix/key/v2/server) are signed by the server with one of these keys, as
    homeservers require before trusting them
    :param keys: the server's answer
    :param server_name: the server's name
    :return: whether at least one of its Ed25519 keys signed them
    """

    signatures: Any = keys.get("signatures")
    signatures = signatures.get(server_name) if isinstance(signatures, dict) else None
    verify_keys: Any = keys.get("verify_keys")
    if not isinstance(signatures, dict) or not isinstance(verify_keys, dict):
        return False
    try:
        signed: bytes = canonical_json({key: value for key, value in keys.items() if key not in ("signatures", "unsigned")})
    except (ValueError, RecursionError):
        # e.g. surrogates, which have no UTF-8
        return False
    for key_id, signature in signatures.items():
        key: Any = (verify_keys.get(key_id) or {}).get("key") if isinstance(verify_keys.get(key_id), dict) else None
        if not key_id.startswith("ed25519:") or not isinstance(key, str) or not isinstance(signature, str):
            continue
        try:
            Ed25519PublicKey.from_public_bytes(unpadded_base64_decode(key)).verify(unpadded_base64_decode(signature), signed)
            return True
        except (InvalidSignature, ValueError, TypeError):
            continue
    return False


def connection_error(err: OSError) -> str:
    """
    :return: a short description of why a connection failed
    """

    if isinstance(err, ConnectionRefusedError):
        return "connection refused"
    elif isinstance(err, TimeoutError):
        return "timeout"
    return f"connection failed: {err.strerror or err}"


def tester_error(federation_data: dict[str, Any]) -> str:
    """
    :return: the errors of the federation tester's report
    """

    errors: list[str] = []
    for address, report in (federation_data.get("ConnectionReports") or {}).items():
        errors += [f"{address}: {error}" for error in (report or {}).get("Errors") or []]
    errors += [
        f"{address}: {error.get('Message', error) if isinstance(error, dict) else error}"
        for address, error in (federation_data.get("ConnectionErrors") or {}).items()
    ]
    return "; ".join(errors) or "federation tester reports errors"


async def certificate_expiry(host: str, port: int = 8448, tls_name: str | None = None) -> datetime.datetime | None:
    """
    Connects to a host on the given port and retrieves its TLS certificate. The certificate isn't verified, so that
    expired and otherwise invalid ones are retrieved as well.
    :param host: a hostname, IPv4 or IPv6 address
    :param port: the port to connect to
    :param tls_name: the hostname to request the certificate for (SNI), the host by default
    :return: the certificate's expiry date in local time, None if it couldn't be retrieved
    """

    # without certificate authorities, as nothing is verified: loading them takes a while and about 1 MB each time
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    server_hostname: str | None = tls_name or host
    # no SNI for IP addresses
    if is_ip_address(server_hostname):
        server_hostname = None
    writer: asyncio.StreamWriter | None = None
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port, ssl=context, server_hostname=server_hostname or ""), CONNECT_TIMEOUT)
        certificate: bytes | None = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        if not certificate:
            return None
        expiry_date: datetime.datetime = x509.load_der_x509_certificate(certificate).not_valid_after_utc
    except (OSError, ValueError, OverflowError, asyncio.TimeoutError, x509.InvalidVersion) as err:
        logger.debug(f"Retrieving the certificate of {format_address(host, port)} failed: {err}")
        return None
    finally:
        if writer:
            writer.close()
    # naive local time, like all other timestamps of the plugin
    try:
        return expiry_date.astimezone().replace(tzinfo=None)
    except OverflowError:
        # 9999-12-31 23:59:59 UTC, "never expires": there's no later time in time zones east of UTC
        return expiry_date.replace(tzinfo=None)


def tester_opinion(server: Server, own_server: str) -> str:
    """
    :return: what the federation tester's opinion means, for servers it has been asked about
    """

    if server.is_own_server:
        return "reachable" if server.tester_reachable else server.tester_error or "unreachable"
    elif server.tester_reachable:
        side: str = own_server if server.homeserver_reachable is False else "the bot"
        return f"reachable, probably a problem on {side}'s side"
    return f"unreachable as well: {server.tester_error or 'unknown error'}"


def offline_message(server: Server, own_server: str) -> str:
    """
    :return: the first line of the message announcing that a server went offline
    """

    if server.is_own_server and server.tester_reachable is False:
        return (
            f"Federation error: {escape(server.server_name)} (the bot's homeserver) unreachable from the federation tester, other servers may not reach it: "
            f"{escape(str(server.tester_error))}  \n"
        )
    elif server.is_own_server:
        return f"Federation error: {escape(server.server_name)} (the bot's homeserver) offline.  \n"
    message: str
    if server.currently_alive:
        message = f"Federation error: {escape(server.server_name)} unreachable from {own_server}, though the bot reaches it."
    else:
        message = f"Federation error: {escape(server.server_name)} offline."
    if server.tester_reachable is True:
        message += f" The federation tester reaches it, so the problem is probably on {own_server}'s side."
    elif server.tester_reachable is False:
        message += " The federation tester doesn't reach it either."
    return message + "  \n"


def users_by_server(ctx: Context, room_ids: list[str] | None = None) -> dict[str, list[str]]:
    """
    Large rooms have tens of thousands of members on thousands of servers. Going through them for each server would stop the
    whole bot, so they're read once, for all servers
    :param room_ids: the rooms, all rooms of the bot if None or empty
    :return: the members of the rooms by server
    """

    return ctx.federation.users_on(ctx.federation.servers(room_ids), room_ids)


def affected_users(ctx: Context, members: dict[str, list[str]], server: Server) -> list[str]:
    """
    The users of a room affected by a server's problems: those on the server, or, for the bot's homeserver, those on
    other servers, whom the users of the bot's homeserver are cut off from. Never the bot itself.
    :param members: the room's members by server, see users_by_server()
    :return: their user ids, empty if there are none in the room
    """

    servers: list[str] = [server.server_name]
    if server.is_own_server:
        servers = [name for name in members if name != server.server_name]
    return sorted(user_id for name in servers for user_id in members.get(name, []) if user_id != ctx.bot.user_id)


async def link_users(room: Room, user_ids: list[str]) -> str:
    """:return: links to the users, which mention them, their user ids if they aren't members of the room"""

    links: list[str] = []
    for user_id in user_ids:
        member = await room.member(user_id)
        links.append(member.link() if member else user_id)
    return ", ".join(links)


async def check_servers(ctx: Context, servers: list[Server]):
    """
    Check servers, several at the same time
    """

    semaphore = asyncio.Semaphore(CONCURRENT_CHECKS)
    # loaded anew each time, as the system's certificate authorities may have changed
    tls: ssl.SSLContext = tls_context()
    members: dict[str, list[str]] = users_by_server(ctx, ctx.config.room_list)

    async def check(server: Server):
        async with semaphore:
            try:
                # a session of its own: no connection stays open longer than the check, or is used for another server at the same address
                async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicResolver())) as session:
                    await server.federation_test(session, ctx, tls, min(members.get(server.server_name, []), default=None))
            except Exception as err:
                # only concerns this server, the others' results have to be stored and posted
                ctx.log.warning(f"Checking {server.server_name} failed: {repr(err)[:MAX_ERROR]}")

    await asyncio.gather(*(check(server) for server in servers))


async def read_servers(ctx: Context) -> dict[str, Server]:
    """:return: the servers checked so far, by name"""

    return {name: Server.from_dict(values) for name, values in (await ctx.data.get("server_list") or {}).items()}


async def store_servers(ctx: Context, servers: dict[str, Server]):
    await ctx.data.set("server_list", {name: server.to_dict() for name, server in servers.items()})


@plugin.migration(from_version=1)
def convert_servers(data: dict) -> dict:
    """Data of the old plugin interface: the servers were Server objects restored by jsonpickle, kept as dictionaries now"""

    def when(value: Any) -> str | None:
        if isinstance(value, datetime.datetime):
            return value.isoformat()
        return value if isinstance(value, str) else None

    servers: dict[str, dict[str, Any]] = {}
    for name, old in (data.get("server_list") or {}).items():
        values: dict[str, Any] = dict(old) if isinstance(old, dict) else dict(vars(old))
        values = {key: value for key, value in values.items() if not key.startswith("py/")}
        values["server_name"] = values.get("server_name") or name
        for key in Server.TIMES:
            values[key] = when(values.get(key))
        servers[name] = Server.from_dict(values).to_dict()
    return {**data, "server_list": servers}


@plugin.every(lambda config: datetime.timedelta(minutes=config.check_frequency))
async def check_federation(ctx: TimerContext):
    """Check the servers whose data is outdated, and announce changes"""

    await update_federation_status(ctx)


async def send(ctx: Context, room_id: str, message: str, notice: bool = True):
    """Post a message about a server, logging it if it can't be posted, so that the other rooms still get it"""

    try:
        await ctx.send(room_id, message, notice=notice)
    except MatrixRequestError as err:
        ctx.log.warning(f"Could not post to {room_id}: {err}")


async def update_federation_status(ctx: Context, forced_update: bool = False):
    """
    Check last_update timestamps of each server and get an updated status if older than server_max_age
    :param forced_update: check all servers
    """

    # get a list of shared servers on rooms the plugin is active for
    shared_servers: dict[str, None] = dict.fromkeys(ctx.federation.servers(ctx.config.room_list))
    server_list_saved: dict[str, Server] = await read_servers(ctx)
    data_changed: bool = False

    if not server_list_saved:
        # get initial server status and save it
        server_list_new: dict[str, Server] = {server_name: Server(server_name) for server_name in shared_servers}
        await check_servers(ctx, list(server_list_new.values()))
        await store_servers(ctx, server_list_new)

    else:
        server_names_saved: set[str] = set(server_list_saved)

        # delete data for servers we're not federating with anymore
        for server_name in server_names_saved:
            if server_name not in shared_servers:
                del server_list_saved[server_name]
                data_changed = True

        # add new servers
        for server_name in shared_servers:
            if server_name not in server_names_saved:
                server_list_saved[server_name] = Server(server_name)
        del server_names_saved

        # check for changes
        previously_dead_servers: set[str] = set()
        previously_alive_servers: set[str] = set()
        new_dead_servers: list[str] = []
        new_alive_servers: list[str] = []
        need_warning_servers: list[tuple[str, datetime.datetime]] = []

        never_checked_servers: set[str] = {x.server_name for x in server_list_saved.values() if x.last_update is None}

        for server in server_list_saved.values():
            if server.federates():
                previously_alive_servers.add(server.server_name)
            else:
                previously_dead_servers.add(server.server_name)

        # update servers' status if required
        server_list_new: dict[str, Server] = server_list_saved
        servers_to_update: list[Server] = [server for server in server_list_new.values() if forced_update or await server.needs_update()]
        await check_servers(ctx, servers_to_update)
        for server in servers_to_update:
            data_changed = True
            # don't report a server as recovered if its previous state has been unknown
            if server.federates() and server.server_name not in previously_alive_servers and server.server_name not in never_checked_servers:
                new_alive_servers.append(server.server_name)

            if not server.federates() and server.server_name not in previously_dead_servers:
                new_dead_servers.append(server.server_name)

            if await server.needs_warning():
                need_warning_servers.append((server.server_name, server.cert_expiry))
                server.last_posted_warning = datetime.datetime.now()

        # announce any changes
        own_server: str = ctx.bot.server_name
        ignored: list[str] = ctx.config.server_ignore_list
        rooms: list[Room] = [room for room in ctx.bot.rooms() if not ctx.config.room_list or room.id in ctx.config.room_list]

        for room in rooms:
            room_id: str = room.id
            members: dict[str, list[str]] = {}
            if new_dead_servers or new_alive_servers or need_warning_servers:
                # the rest of the bot gets its turn after each room
                await asyncio.sleep(0)
                members = users_by_server(ctx, [room_id])
            if ctx.config.report_connectivity_changes:
                for server in new_dead_servers:
                    if server not in ignored:
                        user_ids: list[str] = affected_users(ctx, members, server_list_new[server])
                        if user_ids:
                            users: str = await link_users(room, user_ids)
                            message: str = offline_message(server_list_new[server], own_server)
                            message += f"Cut off from {server}: {users}." if server_list_new[server].is_own_server else f"Isolated users: {users}."
                            await send(ctx, room_id, message)

                for server in new_alive_servers:
                    if server not in ignored:
                        user_ids: list[str] = affected_users(ctx, members, server_list_new[server])
                        if user_ids:
                            users: str = await link_users(room, user_ids)
                            message: str
                            if server_list_new[server].is_own_server and server_list_new[server].tester_reachable:
                                message = f"Federation recovery: {server} (the bot's homeserver) reachable from the federation tester again.  \n"
                                message += f"Reconnected with {server}: {users}."
                            elif server_list_new[server].is_own_server:
                                message = f"Federation recovery: {server} (the bot's homeserver) back online.  \n"
                                message += f"Reconnected with {server}: {users}."
                            else:
                                message = f"Federation recovery: {escape(server)} back online.  \n"
                                message += f"Welcome back, {users}."
                            await send(ctx, room_id, message)

            expire_date: datetime.datetime
            for server, expire_date in need_warning_servers:
                if server not in ignored:
                    user_ids: list[str] = affected_users(ctx, members, server_list_new[server])
                    if user_ids:
                        users: str = await link_users(room, user_ids)
                        # users of the bot's homeserver are cut off from the others, not the other way round
                        isolated: str = f"cut off from {escape(server)}" if server_list_new[server].is_own_server else "isolated"
                        message: str
                        if expire_date <= datetime.datetime.now():
                            message = f"Federation warning: {escape(server)}'s certificate expired on {expire_date}  \n"
                            message += f"{users} {'is' if len(user_ids) == 1 else 'are'} {isolated} until the server's certificate has been renewed."
                        else:
                            message = f"Federation warning: {escape(server)}'s certificate will expire on {expire_date} (in {expire_date - datetime.datetime.now()})  \n"
                            message += f"{users} will be {isolated} until the server's certificate has been renewed."

                        await send(ctx, room_id, message, notice=False)

        if data_changed:
            await store_servers(ctx, server_list_new)


@plugin.command("federation", rooms=lambda config: config.room_list)
async def command_federation_status(ctx: CommandContext, *args: str):
    """Displays the current status of all federating servers in the room"""

    message: str = ""
    room_list: list[str] = []

    if len(args) == 1 and args[0] == "global":
        if await ctx.room.power_level(ctx.sender.id) < ctx.config.power_level:
            raise UserError(f"Listing the servers of all rooms needs power level {ctx.config.power_level}.")
        message += f"Federation status (all known rooms):  \n"
    elif len(args) == 0:
        message += f"Federation status (this room only):  \n"
        room_list = [ctx.room.id]
    else:
        raise UserError("Usage: `federation [global]`")

    server_list_saved: dict[str, Server] = await read_servers(ctx)
    server: Server
    server_name: str
    own_server: str = ctx.bot.server_name

    # the rest of the bot gets its turn in between, each step takes a while with thousands of servers
    await asyncio.sleep(0)
    users: dict[str, list[str]] = users_by_server(ctx, room_list)
    await asyncio.sleep(0)
    for server_name in sorted(users):
        # servers joined since the last update haven't been checked yet
        server = server_list_saved.get(server_name)
        if server is None:
            message += f"{escape(server_name)}: not checked yet.  \n"
            continue
        if server.is_own_server and server.tester_reachable is False:
            message += f"<font color=red>{escape(server.server_name)} unreachable from the federation tester</font>. "
        elif not server.currently_alive and server.homeserver_reachable is not True:
            message += f"<font color=red>{escape(server.server_name)} offline (last alive: {server.last_alive or 'never'})</font>. "
        elif server.homeserver_reachable is False:
            message += f"<font color=red>{escape(server.server_name)} unreachable from {own_server}</font>. "
        elif not server.currently_alive:
            message += f"<font color=yellow>{escape(server.server_name)} online, unreachable from the bot</font>. "
        elif server.is_expired():
            message += f"<font color=red>{escape(server.server_name)} certificate expired</font>. "
        elif server.cert_expiry and (datetime.datetime.now() + datetime.timedelta(days=settings.warn_cert_expiry)) > server.cert_expiry:
            message += f"<font color=yellow>{escape(server.server_name)} warning</font>. "
        else:
            message += f"<font color=green>{escape(server.server_name)} online</font>. "
        if server.software:
            message += f"**Server**: {escape(str(server.software))} ({escape(str(server.version))}). "
        if not server.currently_alive and server.error:
            message += f"**Error**: {escape(server.error)}. "
        if server.homeserver_reachable is False and server.homeserver_error:
            message += f"**Error from {own_server}**: {escape(server.homeserver_error)}. "
        if server.tester_reachable is not None:
            message += f"**Federation tester**: {escape(tester_opinion(server, own_server))}. "
        if server.is_expired():
            message += f"**Cert expiry**: {server.cert_expiry} (expired). "
        elif server.cert_expiry:
            message += f"**Cert expiry**: {server.cert_expiry} ({server.cert_expiry - datetime.datetime.now()}). "

        message += f"**Users**: {len(users[server_name])}.  \n"

    await ctx.reply(message)


@plugin.command("federation_update", rooms=lambda config: config.room_list, power_level=lambda config: config.power_level)
async def federation_update(ctx: CommandContext):
    """Update all known server's data"""

    await update_federation_status(ctx, forced_update=True)
