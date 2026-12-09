from typing import Any

# -*- coding: utf8 -*-
import asyncio
import datetime
import html
import ipaddress
import random
import socket
import ssl
import time

import aiohttp
import dns.asyncresolver
import dns.exception
from cryptography import x509
from nio import AsyncClient, ProfileGetError, ProfileGetResponse

from core.bot_commands import Command
from core.plugin import Plugin
import logging

logger = logging.getLogger(__name__)
plugin = Plugin(
    "federation_status",
    "Matrix",
    "Keeps track of federation status with all homeservers in the bot's rooms",
)


def setup():
    """
    This just moves the initial setup-commands to the top for better readability
    :return: -
    """

    plugin.add_config("room_list", default_value=None, is_required=False)
    plugin.add_config("warn_cert_expiry", default_value=7, is_required=True)
    plugin.add_config("server_max_age", default_value=60, is_required=True)
    plugin.add_config("report_connectivity_changes", default_value=False, is_required=True)
    plugin.add_config("check_frequency", default_value=5, is_required=True)
    plugin.add_config("server_ignore_list", default_value=[], is_required=False)
    # check the servers with a federation tester instead of from the bot, e.g. https://federationtester.matrix.org
    plugin.add_config("federation_tester_url", default_value=None, is_required=False)
    # verify the servers' certificates when checking them from the bot, like homeservers do
    plugin.add_config("verify_certificates", default_value=True, is_required=False)
    # also check whether the bot's homeserver reaches the servers, by requesting profiles of their users
    plugin.add_config("check_homeserver", default_value=True, is_required=False)
    plugin.add_command(
        "federation",
        command_federation_status,
        "Displays the current status of all federating servers in the room",
        room_id=plugin.read_config("room_list"),
    )
    plugin.add_command("federation_update", update_federation_status, "Update all known server's data", room_id=plugin.read_config("room_list"))
    plugin.add_timer(update_federation_status, frequency=datetime.timedelta(minutes=plugin.read_config("check_frequency")))


# timeouts of the checks in seconds
CONNECT_TIMEOUT: float = 5.0
REQUEST_TIMEOUT: float = 10.0
TESTER_TIMEOUT: float = 30.0
# homeservers retry federation requests, give them time
HOMESERVER_TIMEOUT: float = 90.0
# servers checked at the same time
CONCURRENT_CHECKS: int = 10


class Server:
    # added later, missing in data stored by earlier versions
    error: str | None = None
    homeserver_reachable: bool | None = None
    homeserver_error: str | None = None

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
        self.currently_alive: bool = False

    def is_alive(self) -> bool:
        """
        Checks if the server is currently alive, e.g. if last_alive >= last_update.
        :return:
        """

        return bool(self.last_alive and self.last_update and self.last_alive >= self.last_update)

    def federates(self) -> bool:
        """
        Checks whether the server federates with the bot's homeserver: whether the homeserver reaches it, or the bot if
        that's unknown
        """

        return self.homeserver_reachable if self.homeserver_reachable is not None else self.currently_alive

    def has_problem(self) -> bool:
        """
        Checks whether the bot or its homeserver doesn't reach the server
        """

        return not self.currently_alive or self.homeserver_reachable is False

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
        elif not await self.last_updated_within(datetime.timedelta(minutes=plugin.read_config("server_max_age") + random.randint(-5, 5))):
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
            datetime.timedelta(days=plugin.read_config("warn_cert_expiry")),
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

    async def federation_test(self, session: aiohttp.ClientSession, client: AsyncClient):
        """
        Check the server, from the bot, or with the federation tester if federation_tester_url is configured, and from
        the bot's homeserver, and update its data. Its data stays as it is if the federation tester can't be reached.
        :param session: the session to make requests with
        :param client: the bot's client, to check the server from its homeserver
        """

        logger.debug(f"Updating {self.server_name}")
        await asyncio.gather(
            self.federation_tester_test(session) if plugin.read_config("federation_tester_url") else self.local_test(session),
            self.homeserver_test(client),
        )

    async def homeserver_test(self, client: AsyncClient):
        """
        Check whether the bot's homeserver reaches the server, by requesting the profile of one of its users, which the
        homeserver fetches over federation. The server is reachable if it answers, even if it doesn't know the user or
        refuses the request. Stays unknown for the homeserver's own server, if check_homeserver is off, and if the
        homeserver's answer doesn't tell, e.g. if it's rate-limited.
        :param client: the bot's client
        """

        own_server: str = homeserver_name(client)
        if not plugin.read_config("check_homeserver") or self.server_name == own_server:
            self.homeserver_reachable = None
            self.homeserver_error = None
            return
        user_ids: list[str] = sorted(
            (await plugin.get_users_on_servers(client, [self.server_name], plugin.read_config("room_list") or [])).get(self.server_name, [])
        )
        if not user_ids:
            return

        try:
            response: ProfileGetResponse | ProfileGetError = await asyncio.wait_for(client.get_profile(user_ids[0]), HOMESERVER_TIMEOUT)
        except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as err:
            # the bot couldn't ask its homeserver, which says nothing about the server
            logger.debug(f"Profile request for {user_ids[0]} failed: {err!r}")
            return

        status: int | None = response.transport_response.status if response.transport_response else None
        if isinstance(response, ProfileGetResponse) or (status is not None and status < 500 and status != 429):
            self.homeserver_reachable = True
            self.homeserver_error = None
        elif status is not None and status >= 500:
            self.homeserver_reachable = False
            self.homeserver_error = f"{response.message} (HTTP {status})"
            logger.debug(f"{self.server_name} is unreachable from {own_server}: {self.homeserver_error}")

    async def local_test(self, session: aiohttp.ClientSession):
        """
        Check the server from the bot: resolve the addresses of its federation API, read their certificates, and query
        the server's version and keys. It's alive if at least one of its addresses answers.
        :param session: the session to make requests with
        """

        resolved: Resolved = await resolve_server_name(session, self.server_name)
        addresses: list[tuple[str, int]] = await resolve_addresses(resolved.targets)
        self.last_update = datetime.datetime.now()
        if not addresses:
            self.cert_expiry = None
            self.mark_offline(f"no address found for {', '.join(f'{host}:{port}' for host, port in resolved.targets) or self.server_name}")
            return

        expiry_dates: list[datetime.datetime | None] = await asyncio.gather(
            *(certificate_expiry(address, port, resolved.tls_name) for address, port in addresses)
        )
        # unknown if no certificate could be retrieved
        self.cert_expiry = min((date for date in expiry_dates if date), default=None)

        errors: list[str] = []
        for address, port in addresses:
            try:
                version: dict[str, Any] = await query_server(session, address, port, resolved, self.server_name)
            except FederationError as err:
                errors.append(f"{format_address(address, port)}: {err}")
                continue
            self.software = version.get("name")
            self.version = version.get("version")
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
        self.error = error

    async def federation_tester_test(self, session: aiohttp.ClientSession):
        """
        Check the server with the federation tester
        :param session: the session to make requests with
        """

        try:
            async with session.get(
                plugin.read_config("federation_tester_url") + "/api/report",
                params={"server_name": self.server_name},
                timeout=aiohttp.ClientTimeout(total=TESTER_TIMEOUT),
            ) as response:
                if response.status != 200:
                    logger.warning(f"Federation tester answered {response.status} for {self.server_name}")
                    return
                federation_data: dict[str, Any] = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            logger.warning(f"Connection to federation tester failed: {err}")
            return

        self.last_update = datetime.datetime.now()
        version: dict[str, Any] = federation_data.get("Version") or {}
        self.software = version.get("name")
        self.version = version.get("version")
        # check the certificates of all addresses the server's federation API resolves to, and store the smallest expiry date
        addresses: list[tuple[str, int]] = federation_addresses(self.server_name, federation_data)
        # certificates are valid for the hostname of the server name or the one it delegates to
        tls_name: str = split_host_port((federation_data.get("WellKnownResult") or {}).get("m.server") or self.server_name)[0]
        expiry_dates: list[datetime.datetime | None] = await asyncio.gather(*(certificate_expiry(address, port, tls_name) for address, port in addresses))
        # unknown if no certificate could be retrieved
        self.cert_expiry = min((date for date in expiry_dates if date), default=None)

        if federation_data.get("FederationOK"):
            self.last_alive = datetime.datetime.now()
            self.currently_alive = True
            self.error = None
        else:
            self.mark_offline(tester_error(federation_data))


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


async def fetch_well_known(session: aiohttp.ClientSession, hostname: str) -> str | None:
    """
    Fetch the delegated server name from https://<hostname>/.well-known/matrix/server
    :return: the delegated server name, None if there's none or it's invalid
    """

    try:
        async with session.get(f"https://{hostname}/.well-known/matrix/server", timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)) as response:
            if response.status != 200:
                return None
            data: Any = await response.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, UnicodeDecodeError) as err:
        logger.debug(f"No .well-known for {hostname}: {err}")
        return None
    delegated: Any = data.get("m.server") if isinstance(data, dict) else None
    if not isinstance(delegated, str) or not delegated:
        return None
    try:
        split_host_port(delegated)
    except ValueError:
        return None
    return delegated


async def lookup_srv(hostname: str) -> list[tuple[str, int]]:
    """
    Look up the SRV records of a server's federation API, _matrix-fed._tcp, or the deprecated _matrix._tcp
    :return: targets and ports, ordered by priority and weight, an empty list if there are no records
    """

    for service in ("_matrix-fed._tcp", "_matrix._tcp"):
        try:
            answer = await dns.asyncresolver.resolve(f"{service}.{hostname}", "SRV", lifetime=CONNECT_TIMEOUT)
        except dns.exception.DNSException:
            continue
        records = sorted(answer, key=lambda record: (record.priority, -record.weight))
        targets: list[tuple[str, int]] = [(record.target.to_text(omit_final_dot=True), record.port) for record in records]
        # a target of "." means that the service isn't available
        return [(target, port) for target, port in targets if target not in ("", ".")]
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


async def resolve_addresses(targets: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """
    Resolve the targets' hostnames to their IPv4 and IPv6 addresses
    :return: IP addresses and ports, without duplicates
    """

    loop = asyncio.get_running_loop()
    addresses: list[tuple[str, int]] = []
    for host, port in targets:
        try:
            infos = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), REQUEST_TIMEOUT)
        except (OSError, asyncio.TimeoutError) as err:
            logger.debug(f"Resolving {host} failed: {err}")
            continue
        for family, _, _, _, sockaddr in infos:
            address: tuple[str, int] = (sockaddr[0], port)
            if family in (socket.AF_INET, socket.AF_INET6) and address not in addresses:
                addresses.append(address)
    return addresses


def tls_context() -> ssl.SSLContext:
    """
    :return: the TLS context for requests to servers, verifying their certificates unless verify_certificates is off
    """

    context: ssl.SSLContext = ssl.create_default_context()
    if not plugin.read_config("verify_certificates"):
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


async def query_server(session: aiohttp.ClientSession, address: str, port: int, resolved: Resolved, server_name: str) -> dict[str, Any]:
    """
    Query a server's version and keys at one of its addresses
    :param session: the session to make requests with
    :param address: the IP address to connect to
    :param port: the port to connect to
    :param resolved: the server name's resolution, for the certificate's hostname and the Host header
    :param server_name: the server name, which its keys have to name
    :return: the server's software and version, e.g. {"name": "Synapse", "version": "1.166.0"}
    :raise FederationError: if the server can't be reached, its certificate is invalid or its answers are unexpected
    """

    base_url: str = f"https://{format_address(address, port)}"
    request_args: dict[str, Any] = {
        "headers": {"Host": resolved.host_header},
        "ssl": tls_context(),
        # also sent if certificates aren't verified, as some servers refuse connections without it
        "server_hostname": None if is_ip_address(resolved.tls_name) else resolved.tls_name,
        "timeout": aiohttp.ClientTimeout(total=REQUEST_TIMEOUT, connect=CONNECT_TIMEOUT),
        "allow_redirects": False,
    }
    try:
        async with session.get(f"{base_url}/_matrix/key/v2/server", **request_args) as response:
            if response.status != 200:
                raise FederationError(f"keys: HTTP {response.status}")
            keys: Any = await response.json(content_type=None)
        async with session.get(f"{base_url}/_matrix/federation/v1/version", **request_args) as response:
            if response.status != 200:
                raise FederationError(f"version: HTTP {response.status}")
            version: Any = await response.json(content_type=None)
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
    return (version.get("server") if isinstance(version, dict) else None) or {}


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


def federation_addresses(server_name: str, federation_data: dict[str, Any]) -> list[tuple[str, int]]:
    """
    Reads the addresses a server's federation API is reached at from a federation tester report
    :param server_name: the server's name
    :param federation_data: the federation tester's report
    :return: list of (host or IP address, port)
    """

    dns_result: dict[str, Any] = federation_data.get("DNSResult") or {}
    # addresses and ports resolved from .well-known, SRV records, the server name's port or the default port
    addresses: list[tuple[str, int]] = []
    for address in dns_result.get("Addrs") or []:
        try:
            addresses.append(split_host_port(address))
        except ValueError:
            logger.warning(f"Unexpected address {address} of {server_name} from federation tester")
    if addresses:
        return addresses

    # older federation testers only list the hosts: use the port of .well-known or the server name
    delegated: str = (federation_data.get("WellKnownResult") or {}).get("m.server") or server_name
    port: int = split_host_port(delegated)[1]
    return [(split_host_port(host)[0], port) for host in (dns_result.get("Hosts") or {}).keys()]


async def certificate_expiry(host: str, port: int = 8448, tls_name: str | None = None) -> datetime.datetime | None:
    """
    Connects to a host on the given port and retrieves its TLS certificate. The certificate isn't verified, so that
    expired and otherwise invalid ones are retrieved as well.
    :param host: a hostname, IPv4 or IPv6 address
    :param port: the port to connect to
    :param tls_name: the hostname to request the certificate for (SNI), the host by default
    :return: the certificate's expiry date in local time, None if it couldn't be retrieved
    """

    context: ssl.SSLContext = ssl.create_default_context()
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
    except (OSError, ValueError, asyncio.TimeoutError) as err:
        logger.debug(f"Retrieving the certificate of {format_address(host, port)} failed: {err}")
        return None
    finally:
        if writer:
            writer.close()
    # naive local time, like all other timestamps of the plugin
    return expiry_date.astimezone().replace(tzinfo=None)


def homeserver_name(client: AsyncClient) -> str:
    """
    :return: the server name of the bot's homeserver
    """

    return (client.user_id or client.user or ":").split(":", 1)[1]


def esc(text: str) -> str:
    """
    :return: text with HTML special characters escaped, for error messages of servers
    """

    return html.escape(text, quote=False)


async def check_servers(client: AsyncClient, servers: list[Server]):
    """
    Check servers, several at the same time
    """

    semaphore = asyncio.Semaphore(CONCURRENT_CHECKS)
    async with aiohttp.ClientSession() as session:

        async def check(server: Server):
            async with semaphore:
                await server.federation_test(session, client)

        await asyncio.gather(*(check(server) for server in servers))


async def update_federation_status(client_or_command: AsyncClient | Command):
    """
    Regularly check last_update timestamps of each server and get an updated status if older than server_max_age
    :param client:
    :return:
    """

    client: AsyncClient
    forced_update: bool = False
    if isinstance(client_or_command, AsyncClient):
        # we're called by timer
        client = client_or_command
    else:
        # we're called by command, force an update
        client = client_or_command.client
        forced_update = True

    # get a list of shared servers on rooms the plugin is active for
    shared_servers: list[str] = await plugin.get_connected_servers(client, plugin.read_config("room_list"))
    server_list_saved: dict[str, Server] | None = await plugin.read_data("server_list")
    data_changed: bool = False

    if not server_list_saved:
        # get initial server status and save it
        server_list_new: dict[str, Server] = {server_name: Server(server_name) for server_name in shared_servers}
        await check_servers(client, list(server_list_new.values()))
        await plugin.store_data("server_list", server_list_new)

    else:
        server_names_saved: list[str] = list(server_list_saved.keys())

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
        previously_dead_servers: list[str] = []
        previously_alive_servers: list[str] = []
        new_dead_servers: list[str] = []
        new_alive_servers: list[str] = []
        need_warning_servers: list[tuple[str, datetime.datetime]] = []

        never_checked_servers: list[str] = [x.server_name for x in server_list_saved.values() if x.last_update is None]

        for server in server_list_saved.values():
            if server.federates():
                previously_alive_servers.append(server.server_name)
            else:
                previously_dead_servers.append(server.server_name)

        # update servers' status if required
        server_list_new: dict[str, Server] = server_list_saved
        servers_to_update: list[Server] = [server for server in server_list_new.values() if forced_update or await server.needs_update()]
        await check_servers(client, servers_to_update)
        for server in servers_to_update:
            data_changed = True
            # don't report a server as recovered if its previous state has been unknown
            if server.federates() and server.server_name not in previously_alive_servers + never_checked_servers:
                new_alive_servers.append(server.server_name)

            if not server.federates() and server.server_name not in previously_dead_servers:
                new_dead_servers.append(server.server_name)

            if await server.needs_warning():
                need_warning_servers.append((server.server_name, server.cert_expiry))
                server.last_posted_warning = datetime.datetime.now()

        # announce any changes
        own_server: str = homeserver_name(client)
        room_list: list[str] = plugin.read_config("room_list")
        if not room_list:
            room_list = [x for x in client.rooms]

        for room_id in room_list:
            if plugin.read_config("report_connectivity_changes"):
                for server in new_dead_servers:
                    if server not in plugin.read_config("server_ignore_list"):
                        try:
                            user_ids: list[str] = (await plugin.get_users_on_servers(client, [server], [room_id]))[server]
                            message: str
                            if server_list_new[server].currently_alive:
                                message = f"Federation error: {server} unreachable from {own_server}, though the bot reaches it.  \n"
                            else:
                                message = f"Federation error: {server} offline.  \n"
                            message += f"Isolated users: {', '.join([await plugin.link_user_by_id(client, room_id, user_id) for user_id in user_ids])}."
                            await plugin.send_notice(client, room_id, message)
                        except KeyError:
                            pass

                for server in new_alive_servers:
                    if server not in plugin.read_config("server_ignore_list"):
                        try:
                            user_ids: list[str] = (await plugin.get_users_on_servers(client, [server], [room_id]))[server]
                            message: str = f"Federation recovery: {server} back online.  \n"
                            message += f"Welcome back, {', '.join([await plugin.link_user_by_id(client, room_id, user_id) for user_id in user_ids])}."
                            await plugin.send_notice(client, room_id, message)
                        except KeyError:
                            pass

            expire_date: datetime.datetime
            for server, expire_date in need_warning_servers:
                if server not in plugin.read_config("server_ignore_list"):
                    try:
                        user_ids: list[str] = (await plugin.get_users_on_servers(client, [server], [room_id]))[server]
                        users: str = ", ".join([await plugin.link_user_by_id(client, room_id, user_id) for user_id in user_ids])
                        message: str
                        if expire_date <= datetime.datetime.now():
                            message = f"Federation warning: {server}'s certificate expired on {expire_date}  \n"
                            message += f"{users} {'is' if len(user_ids) == 1 else 'are'} isolated until the server's certificate has been renewed."
                        else:
                            message = (
                                f"Federation warning: {server}'s certificate will expire on {expire_date} (in {expire_date - datetime.datetime.now()})  \n"
                            )
                            message += f"{users} will be isolated until the server's certificate has been renewed."

                        await plugin.send_message(client, room_id, message)
                    except KeyError:
                        pass

        if data_changed:
            await plugin.store_data("server_list", server_list_new)


async def command_federation_status(command: Command):
    """
    Displays the current status of all federating servers in the room
    :param command:
    :return:
    """

    message: str = ""
    room_list: list[str] = []

    if len(command.args) == 1 and command.args[0] == "global":
        message += f"Federation status (all known rooms):  \n"
    elif len(command.args) == 0:
        message += f"Federation status (this room only):  \n"
        room_list = [command.room.room_id]
    else:
        await plugin.respond_notice(command, "Usage: `federation [global]`")
        return

    server_list_saved: dict[str, Server] | None = await plugin.read_data("server_list")
    server: Server
    server_name: str
    own_server: str = homeserver_name(command.client)

    for server_name in await plugin.get_connected_servers(command.client, room_list):
        # servers joined since the last update haven't been checked yet
        server = (server_list_saved or {}).get(server_name)
        if server is None:
            message += f"{server_name}: not checked yet.  \n"
            continue
        if not server.currently_alive and server.homeserver_reachable is not True:
            message += f"<font color=red>{server.server_name} offline (last alive: {server.last_alive or 'never'})</font>. "
        elif server.homeserver_reachable is False:
            message += f"<font color=red>{server.server_name} unreachable from {own_server}</font>. "
        elif not server.currently_alive:
            message += f"<font color=yellow>{server.server_name} online, unreachable from the bot</font>. "
        elif server.is_expired():
            message += f"<font color=red>{server.server_name} certificate expired</font>. "
        elif server.cert_expiry and (datetime.datetime.now() + datetime.timedelta(days=plugin.read_config("warn_cert_expiry"))) > server.cert_expiry:
            message += f"<font color=yellow>{server.server_name} warning</font>. "
        else:
            message += f"<font color=green>{server.server_name} online</font>. "
        if server.software:
            message += f"**Server**: {server.software} ({server.version}). "
        if not server.currently_alive and server.error:
            message += f"**Error**: {esc(server.error)}. "
        if server.homeserver_reachable is False and server.homeserver_error:
            message += f"**Error from {own_server}**: {esc(server.homeserver_error)}. "
        if server.is_expired():
            message += f"**Cert expiry**: {server.cert_expiry} (expired). "
        elif server.cert_expiry:
            message += f"**Cert expiry**: {server.cert_expiry} ({server.cert_expiry - datetime.datetime.now()}). "

        num_users: int = len((await plugin.get_users_on_servers(command.client, [server.server_name], room_list))[server_name])
        message += f"**Users**: {num_users}.  \n"

    await plugin.respond_notice(command, message)


setup()
