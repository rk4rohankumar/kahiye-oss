import asyncio
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address, ip_network
from urllib.parse import SplitResult, urlsplit, urlunsplit

import httpx

BLOCKED_NETWORKS: tuple[IPv4Network | IPv6Network, ...] = tuple(
    ip_network(cidr)
    for cidr in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/96",
        "::1/128",
        "64:ff9b::/96",
        "fc00::/7",
        "fe80::/10",
    )
)
OWN_HEADERS = frozenset({"host", "accept-encoding"})
Resolver = Callable[[str, int], Awaitable[list[str]]]


class UnsafeUrl(Exception):
    pass


@dataclass(frozen=True)
class SafeResponse:
    status_code: int
    body: bytes
    truncated: bool = False


async def resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


class SafeHttp:
    def __init__(
        self,
        http: httpx.AsyncClient,
        *,
        resolver: Resolver | None = None,
        vpc_cidr: IPv4Network | None = None,
        connect_timeout_s: float = 3.0,
        total_timeout_s: float = 10.0,
        max_body_bytes: int = 32_768,
    ) -> None:
        self.http, self.resolver = http, resolver or resolve
        self.blocked = BLOCKED_NETWORKS + ((vpc_cidr,) if vpc_cidr is not None else ())
        self.timeout = httpx.Timeout(total_timeout_s, connect=connect_timeout_s)
        self.total_timeout_s, self.max_body_bytes = total_timeout_s, max_body_bytes

    def _blocked(self, address: IPv4Address | IPv6Address) -> bool:
        if isinstance(address, IPv6Address):
            embedded = address.ipv4_mapped or address.sixtofour
            if embedded is not None:
                return self._blocked(embedded)
        return any(address in network for network in self.blocked)

    async def _vet(self, url: str) -> tuple[SplitResult, str, int, IPv4Address | IPv6Address]:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise UnsafeUrl("only https URLs are allowed")
        host, port = parts.hostname, parts.port or 443
        addresses = [ip_address(a) for a in await self.resolver(host, port)]
        if not addresses:
            raise UnsafeUrl(f"{host} does not resolve")
        if blocked := [str(a) for a in addresses if self._blocked(a)]:
            raise UnsafeUrl(f"{host} resolves to a blocked address {blocked[0]}")
        return parts, host, port, addresses[0]

    async def check_url(self, url: str) -> None:
        """Resolve and vet a URL without sending anything; raises UnsafeUrl."""
        async with asyncio.timeout(self.total_timeout_s):
            await self._vet(url)

    async def post(
        self,
        url: str,
        *,
        content: bytes,
        headers: Mapping[str, str],
        connect_timeout_s: float | None = None,
        total_timeout_s: float | None = None,
    ) -> SafeResponse:
        total = self.total_timeout_s if total_timeout_s is None else total_timeout_s
        connect = self.timeout.connect if connect_timeout_s is None else connect_timeout_s
        async with asyncio.timeout(total):
            parts, host, port, pinned = await self._vet(url)
            netloc = f"[{pinned}]" if pinned.version == 6 else str(pinned)
            target = urlunsplit(("https", f"{netloc}:{port}", parts.path or "/", parts.query, ""))
            request = self.http.build_request(
                "POST",
                target,
                content=content,
                headers={
                    **{name: value for name, value in headers.items() if name.lower() not in OWN_HEADERS},
                    "Host": parts.netloc.rpartition("@")[2],
                    "Accept-Encoding": "identity",
                },
                extensions={"sni_hostname": host},
                timeout=httpx.Timeout(total, connect=connect),
            )
            response = await self.http.send(request, stream=True, follow_redirects=False)
            try:
                encoding = response.headers.get("content-encoding", "identity").strip().lower()
                if encoding != "identity":
                    raise httpx.DecodingError(f"unsupported content-encoding {encoding!r}", request=request)
                body = bytearray()
                async for chunk in response.aiter_raw():
                    body += chunk
                    if len(body) > self.max_body_bytes:
                        break
            finally:
                await response.aclose()
        truncated = len(body) > self.max_body_bytes
        return SafeResponse(response.status_code, bytes(body[: self.max_body_bytes]), truncated)
