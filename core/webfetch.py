"""
Fetching addresses users or websites decide about: only from public addresses, so that nobody reaches services in the
bot's network through it, and only up to a maximum size
"""

import asyncio
import ipaddress
import socket
from typing import Any

import aiohttp
from yarl import URL

MAX_BYTES: int = 20 * 1024 * 1024
TIMEOUT_SECONDS: int = 30
MAX_REDIRECTS: int = 5


def is_public(address: str) -> bool:
    """:return: whether an IP address belongs to the internet, not to the bot's computer or network"""

    ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address):
        # IPv4 addresses inside IPv6 ones: mapped, 6to4 and NAT64
        embedded: ipaddress.IPv4Address | None = ip.ipv4_mapped or ip.sixtofour
        if ip in ipaddress.ip_network("64:ff9b::/96"):
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None:
            return is_public(str(embedded))
    return ip.is_global and not ip.is_multicast


class PublicResolver(aiohttp.ThreadedResolver):
    """Only resolves to public addresses. The connection uses the checked address, so it can't change in between"""

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> list[Any]:
        found: list[Any] = [result for result in await super().resolve(host, port, family) if is_public(result["host"])]
        if not found:
            raise OSError(f"{host} has no public address")
        return found


def check(url: URL) -> None:
    """
    Names are checked by the resolver, but the connection doesn't ask it about addresses
    :raises ValueError: if it isn't a web address, or an address which isn't public
    """

    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError(f"{url} isn't a web address")
    try:
        public: bool = is_public(url.host)
    except ValueError:
        return
    if not public:
        raise ValueError(f"{url.host} isn't a public address")


async def fetch(url: str, max_bytes: int = MAX_BYTES) -> bytes:
    """
    :param url: an http or https address
    :return: what it returns
    :raises aiohttp.ClientError, OSError, TimeoutError, ValueError: if it can't be fetched, isn't public or is too large
    """

    current: URL = URL(url)
    # one limit for all requests together, redirects included: aiohttp's own counts for each request anew
    async with asyncio.timeout(TIMEOUT_SECONDS), aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=PublicResolver())) as session:
        for _ in range(MAX_REDIRECTS + 1):
            # redirects are followed here, so that their targets are checked as well
            check(current)
            async with session.get(current, allow_redirects=False) as response:
                if response.status in (301, 302, 303, 307, 308) and "Location" in response.headers:
                    current = current.join(URL(response.headers["Location"]))
                    continue
                response.raise_for_status()
                content: bytearray = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    content += chunk
                    if len(content) > max_bytes:
                        raise ValueError(f"{current.host} sent more than {max_bytes} bytes")
                return bytes(content)
    raise ValueError(f"{url} redirects too often")
