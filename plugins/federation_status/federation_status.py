from typing import Any

# -*- coding: utf8 -*-
import asyncio
import datetime
import random
import ssl
import socket
import requests
from cryptography import x509
from nio import AsyncClient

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
    plugin.add_config(
        "federation_tester_url",
        default_value="https://federationtester.matrix.org",
        is_required=True,
    )
    plugin.add_command(
        "federation",
        command_federation_status,
        "Displays the current status of all federating servers in the room",
        room_id=plugin.read_config("room_list"),
    )
    plugin.add_command("federation_update", update_federation_status, "Update all known server's data", room_id=plugin.read_config("room_list"))
    plugin.add_timer(update_federation_status, frequency=datetime.timedelta(minutes=plugin.read_config("check_frequency")))


class Server:
    def __init__(self, server_name: str):
        self.server_name: str = server_name
        self.last_update: datetime.datetime | None = None
        self.last_alive: datetime.datetime | None = None
        self.cert_expiry: datetime.datetime | None = None
        self.last_posted_warning: datetime.datetime = datetime.datetime(1970, 1, 1)
        self.software: str | None = None
        self.version: str | None = None

        self.federation_test()
        self.currently_alive: bool = self.is_alive()

    def is_alive(self) -> bool:
        """
        Checks if the server is currently alive, e.g. if last_alive >= last_update.
        :return:
        """

        return bool(self.last_alive and self.last_update and self.last_alive >= self.last_update)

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

        # server is currently offline and hasn't been offline for more than a week
        elif not self.currently_alive and self.last_alive and self.last_alive > datetime.datetime.now() - datetime.timedelta(days=7):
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

    def federation_test(self):
        """
        Do a federation_test for the given server
        :return:   Tuple of:    last_update: timestamp of the last successful update,
                                last_alive: timestamp of the servers last successful check,
                                cert_expiry: timestamp of the server's certificate expiry date
        """

        api_parameters = {"server_name": self.server_name}
        logger.debug(f"Updating {self.server_name}")

        try:
            response: requests.Response = requests.get(
                plugin.read_config("federation_tester_url") + "/api/report",
                params=api_parameters,
                timeout=30,
            )
        except requests.exceptions.RequestException as err:
            logger.warning(f"Connection to federation-tester failed: {err}")
            return

        if response.status_code == 200:
            federation_data: dict[str, Any] = response.json()
            self.last_update = datetime.datetime.now()
            self.software = federation_data.get("Version").get("name")
            self.version = federation_data.get("Version").get("version")
            # check the certificates of all addresses the server's federation API resolves to, and store the smallest expiry date
            addresses: list[tuple[str, int]] = federation_addresses(self.server_name, federation_data)
            # certificates are valid for the hostname of the server name or the one it delegates to
            tls_name: str = split_host_port(federation_data.get("WellKnownResult", {}).get("m.server") or self.server_name)[0]
            expiry_dates: list[datetime.datetime] = []
            for address, port in addresses:
                expire_date: datetime.datetime | None = ssl_expiry_datetime(address, port, tls_name)
                if expire_date:
                    expiry_dates.append(expire_date)
            # unknown if no certificate could be retrieved
            self.cert_expiry = min(expiry_dates, default=None)

            if federation_data.get("FederationOK"):
                self.last_alive = datetime.datetime.now()
                self.currently_alive = True
            else:
                self.currently_alive = False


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


def federation_addresses(server_name: str, federation_data: dict[str, Any]) -> list[tuple[str, int]]:
    """
    Reads the addresses a server's federation API is reached at from a federation-tester report
    :param server_name: the server's name
    :param federation_data: the federation-tester's report
    :return: list of (host or IP address, port)
    """

    dns_result: dict[str, Any] = federation_data.get("DNSResult") or {}
    # addresses and ports resolved from .well-known, SRV records, the server name's port or the default port
    addresses: list[tuple[str, int]] = []
    for address in dns_result.get("Addrs") or []:
        try:
            addresses.append(split_host_port(address))
        except ValueError:
            logger.warning(f"Unexpected address {address} of {server_name} from federation-tester")
    if addresses:
        return addresses

    # older federation-testers only list the hosts: use the port of .well-known or the server name
    delegated: str = (federation_data.get("WellKnownResult") or {}).get("m.server") or server_name
    port: int = split_host_port(delegated)[1]
    return [(split_host_port(host)[0], port) for host in (dns_result.get("Hosts") or {}).keys()]


def ssl_expiry_datetime(host: str, port: int = 8448, tls_name: str | None = None) -> datetime.datetime | None:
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
    try:
        with socket.create_connection((host, port), timeout=3.0) as sock:
            with context.wrap_socket(sock, server_hostname=tls_name or host) as conn:
                certificate: bytes | None = conn.getpeercert(binary_form=True)
        if not certificate:
            return None
        expiry_date: datetime.datetime = x509.load_der_x509_certificate(certificate).not_valid_after_utc
    except (OSError, ValueError) as err:
        logger.debug(f"Retrieving the certificate of {host}:{port} failed: {err}")
        return None
    # naive local time, like all other timestamps of the plugin
    return expiry_date.astimezone().replace(tzinfo=None)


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
        server_list_new: dict[str, Server] = {}
        # get initial server status and save it
        for server_name in shared_servers:
            # creating a Server queries it, which blocks
            server_list_new[server_name] = await asyncio.to_thread(Server, server_name)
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
                server_list_saved[server_name] = await asyncio.to_thread(Server, server_name)
        del server_names_saved

        # check for changes
        previously_dead_servers: list[str] = []
        previously_alive_servers: list[str] = []
        new_dead_servers: list[str] = []
        new_alive_servers: list[str] = []
        need_warning_servers: list[tuple[str, datetime.datetime]] = []

        never_checked_servers: list[str] = [x.server_name for x in server_list_saved.values() if x.last_update is None]

        for server in server_list_saved.values():
            if server.currently_alive:
                previously_alive_servers.append(server.server_name)
            else:
                previously_dead_servers.append(server.server_name)

        # update servers' status if required
        server_list_new: dict[str, Server] = server_list_saved
        for server in server_list_new.values():
            if forced_update or await server.needs_update():
                await asyncio.to_thread(server.federation_test)
                data_changed = True
                # don't report a server as recovered if its previous state has been unknown
                if server.currently_alive and server.server_name not in previously_alive_servers + never_checked_servers:
                    new_alive_servers.append(server.server_name)

                if not server.currently_alive and server.server_name not in previously_dead_servers:
                    new_dead_servers.append(server.server_name)

                if await server.needs_warning():
                    need_warning_servers.append((server.server_name, server.cert_expiry))
                    server.last_posted_warning = datetime.datetime.now()

        # announce any changes
        room_list: list[str] = plugin.read_config("room_list")
        if not room_list:
            room_list = [x for x in client.rooms]

        for room_id in room_list:
            if plugin.read_config("report_connectivity_changes"):
                for server in new_dead_servers:
                    if server not in plugin.read_config("server_ignore_list"):
                        try:
                            user_ids: list[str] = (await plugin.get_users_on_servers(client, [server], [room_id]))[server]
                            message: str = f"Federation error: {server} offline.  \n"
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

    for server_name in await plugin.get_connected_servers(command.client, room_list):
        # servers joined since the last update haven't been checked yet
        server = (server_list_saved or {}).get(server_name)
        if server is None:
            message += f"{server_name}: not checked yet.  \n"
            continue
        if not server.currently_alive:
            message += f"<font color=red>{server.server_name} offline (last alive: {server.last_alive})</font>. "
        elif server.is_expired():
            message += f"<font color=red>{server.server_name} certificate expired</font>. "
        elif server.cert_expiry and (datetime.datetime.now() + datetime.timedelta(days=plugin.read_config("warn_cert_expiry"))) > server.cert_expiry:
            message += f"<font color=yellow>{server.server_name} warning</font>. "
        else:
            message += f"<font color=green>{server.server_name} online</font>. "
        if server.software:
            message += f"**Server**: {server.software} ({server.version}). "
        if server.is_expired():
            message += f"**Cert expiry**: {server.cert_expiry} (expired). "
        elif server.cert_expiry:
            message += f"**Cert expiry**: {server.cert_expiry} ({server.cert_expiry - datetime.datetime.now()}). "

        num_users: int = len((await plugin.get_users_on_servers(command.client, [server.server_name], room_list))[server_name])
        message += f"**Users**: {num_users}.  \n"

    await plugin.respond_notice(command, message)


setup()
