import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network

import httpx

from kahiye.core.platform_settings import PlatformSettings, is_allowlisted

AWS_IP_RANGES_URL = "https://ip-ranges.amazonaws.com/ip-ranges.json"
REGION = "ap-south-1"
CACHE_TTL = timedelta(hours=24)

Resolver = Callable[[str], Awaitable[list[str]]]


class AnchoringRefused(Exception):
    pass


class AnchoringUnavailable(Exception):
    """The AWS ranges could not be fetched or read, so the check cannot decide."""


class IpRanges:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http
        self._fetched_at: datetime | None = None
        self._networks: list[IPv4Network | IPv6Network] = []

    async def ap_south_1(self, now: datetime) -> list[IPv4Network | IPv6Network]:
        if self._fetched_at is None or now - self._fetched_at >= CACHE_TTL:
            try:
                response = await self.http.get(AWS_IP_RANGES_URL)
                response.raise_for_status()
                body = response.json()
                self._networks = [
                    ip_network(entry[key])
                    for key, entries in (
                        ("ip_prefix", body["prefixes"]),
                        ("ipv6_prefix", body.get("ipv6_prefixes", [])),
                    )
                    for entry in entries
                    if entry["region"] == REGION
                ]
            except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as err:
                raise AnchoringUnavailable(f"{AWS_IP_RANGES_URL}: {type(err).__name__}") from err
            self._fetched_at = now
        return self._networks


async def resolve_host(host: str) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        return []
    return sorted({str(info[4][0]) for info in infos})


async def check_anchoring(
    host: str, platform: PlatformSettings, *, resolve: Resolver, ranges: IpRanges, now: datetime
) -> None:
    if is_allowlisted(platform, host):
        return
    addresses = await resolve(host)
    if not addresses:
        raise AnchoringRefused(f"{host} does not resolve to any address")
    networks = await ranges.ap_south_1(now)
    outside = [a for a in addresses if not any(ip_address(a) in network for network in networks)]
    if outside:
        raise AnchoringRefused(f"{host} resolves outside {REGION}: {', '.join(outside)}")
