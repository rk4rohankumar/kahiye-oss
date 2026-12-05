import asyncio
import gzip
import time
from ipaddress import IPv4Network, IPv6Network

import httpx
import pytest
import respx

from kahiye.core.safe_http import BLOCKED_NETWORKS, SafeHttp, SafeResponse, UnsafeUrl

URL = "https://hooks.example.test/kahiye"
VETTED = "203.0.113.10"
TARGET = f"https://{VETTED}:443/kahiye"


class Resolver:
    def __init__(self, *answers: list[str]) -> None:
        self.answers, self.calls = list(answers), []

    async def __call__(self, host: str, port: int) -> list[str]:
        self.calls.append((host, port))
        return self.answers.pop(0)


def resolver(*answers: list[str]) -> Resolver:
    return Resolver(*answers)


async def post(safe: SafeHttp, url: str = URL) -> SafeResponse:
    return await safe.post(url, content=b"{}", headers={"Content-Type": "application/json"})


def host_in(network: IPv4Network | IPv6Network) -> str:
    return str(network.network_address + 1)


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


async def test_metadata_address_is_refused(http):
    with pytest.raises(UnsafeUrl, match="^hooks.example.test resolves to a blocked address 169.254.169.254$"):
        await post(SafeHttp(http, resolver=resolver(["169.254.169.254"])))


@pytest.mark.parametrize("network", [n for n in BLOCKED_NETWORKS if n.version == 4], ids=str)
async def test_rfc1918_cgnat_loopback_multicast_are_refused(http, network):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(url__regex=r".*")
        with pytest.raises(UnsafeUrl, match="blocked address"):
            await post(SafeHttp(http, resolver=resolver([host_in(network)])))
    assert route.call_count == 0


@pytest.mark.parametrize(
    "address", ["::1", "fc00::1", "fd12:3456::1", "fe80::1", "::ffff:10.0.0.1", "::ffff:169.254.169.254"]
)
async def test_ipv6_ula_link_local_and_loopback_are_refused(http, address):
    with pytest.raises(UnsafeUrl, match="blocked address"):
        await post(SafeHttp(http, resolver=resolver([address])))


async def test_vpc_cidr_is_refused_when_set(http):
    with respx.mock(assert_all_called=False) as mock:
        mock.post(TARGET.replace(VETTED, "198.51.100.7")).respond(204)
        assert (
            await SafeHttp(http, resolver=resolver(["198.51.100.7"])).post(URL, content=b"", headers={})
        ).status_code == 204
        vpc = SafeHttp(http, resolver=resolver(["198.51.100.7"]), vpc_cidr=IPv4Network("198.51.100.0/24"))
        with pytest.raises(UnsafeUrl, match="blocked address 198.51.100.7"):
            await post(vpc)


async def test_any_bad_address_in_the_answer_refuses(http):
    with pytest.raises(UnsafeUrl, match="blocked address 10.0.0.5"):
        await post(SafeHttp(http, resolver=resolver([VETTED, "10.0.0.5"])))


async def test_dns_rebinding_cannot_change_the_pinned_address(http):
    resolve = resolver([VETTED], ["127.0.0.1"])
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(TARGET).respond(200, text="ok")
        response = await SafeHttp(http, resolver=resolve).post(URL, content=b"{}", headers={"X-Kahiye-Event-Id": "e"})
    request = route.calls.last.request
    assert (response.status_code, response.body) == (200, b"ok")
    assert resolve.calls == [("hooks.example.test", 443)]
    assert (request.headers["Host"], request.extensions["sni_hostname"]) == ("hooks.example.test", "hooks.example.test")
    assert (request.url.host, request.headers["X-Kahiye-Event-Id"]) == (VETTED, "e")


async def test_redirects_are_refused(http):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(TARGET).respond(302, headers={"Location": "https://169.254.169.254/latest/meta-data"})
        meta = mock.route(host="169.254.169.254")
        response = await post(SafeHttp(http, resolver=resolver([VETTED])))
    assert (response.status_code, route.call_count, meta.call_count) == (302, 1, 0)


@pytest.mark.parametrize("url", ["http://hooks.example.test/kahiye", "ftp://hooks.example.test/", "https:///nohost"])
async def test_http_is_refused(http, url):
    with pytest.raises(UnsafeUrl, match="^only https URLs are allowed$"):
        await post(SafeHttp(http, resolver=resolver([VETTED])), url)


async def test_body_is_capped(http):
    with respx.mock() as mock:
        mock.post(TARGET).respond(500, content=b"x" * 100_000)
        response = await SafeHttp(http, resolver=resolver([VETTED]), max_body_bytes=1000).post(
            URL, content=b"", headers={}
        )
    assert (response.status_code, len(response.body)) == (500, 1000)


@pytest.mark.parametrize(
    "address",
    ["::", "::a00:1", "64:ff9b::a9fe:a9fe", "2002:a00:1::1", "198.18.0.1", "192.0.0.8", "240.0.0.1", "255.255.255.255"],
)
async def test_unspecified_embedded_ipv4_and_reserved_ranges_are_refused(http, address):
    with pytest.raises(UnsafeUrl, match="blocked address"):
        await post(SafeHttp(http, resolver=resolver([address])))


async def test_a_caller_host_header_in_any_case_is_replaced(http):
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post(TARGET).respond(200)
        await SafeHttp(http, resolver=resolver([VETTED])).post(
            URL, content=b"{}", headers={"host": "internal.example", "HOST": "x"}
        )
    sent = route.calls[0].request.headers
    assert sent.get_list("host") == ["hooks.example.test"]


async def test_body_over_cap_is_truncated_flagged(http):
    with respx.mock() as mock:
        mock.post(TARGET).mock(
            side_effect=[httpx.Response(200, content=b"x" * 1001), httpx.Response(200, content=b"x" * 1000)]
        )
        safe = SafeHttp(http, resolver=resolver([VETTED], [VETTED]), max_body_bytes=1000)
        over, exact = await post(safe), await post(safe)
    assert (len(over.body), over.truncated) == (1000, True)
    assert (len(exact.body), exact.truncated) == (1000, False)


async def test_per_request_timeouts_override_defaults(http):
    async def drip():
        while True:
            yield b"x"
            await asyncio.sleep(0.05)

    with respx.mock() as mock:
        route = mock.post(TARGET).mock(side_effect=lambda request: httpx.Response(200, content=drip()))
        safe = SafeHttp(http, resolver=resolver([VETTED]), total_timeout_s=30.0)
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            await safe.post(URL, content=b"{}", headers={}, connect_timeout_s=0.1, total_timeout_s=0.2)
    assert time.monotonic() - started < 0.4
    assert route.calls.last.request.extensions["timeout"]["connect"] == 0.1


async def test_check_url_vets_without_sending(http):
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(url__regex=r".*")
        await SafeHttp(http, resolver=resolver([VETTED])).check_url(URL)
        with pytest.raises(UnsafeUrl, match="blocked address 10.0.0.5"):
            await SafeHttp(http, resolver=resolver(["10.0.0.5"])).check_url(URL)
        with pytest.raises(UnsafeUrl, match="^only https URLs are allowed$"):
            await SafeHttp(http, resolver=resolver([VETTED])).check_url("http://hooks.example.test/")
    assert route.call_count == 0


async def test_requests_identity_encoding_whatever_the_caller_sends(http):
    with respx.mock() as mock:
        route = mock.post(TARGET).respond(200)
        await SafeHttp(http, resolver=resolver([VETTED])).post(
            URL, content=b"{}", headers={"accept-encoding": "gzip, br"}
        )
    assert route.calls.last.request.headers.get_list("accept-encoding") == ["identity"]


@pytest.mark.parametrize("encoding", ["gzip", "br", "x-custom"])
async def test_an_encoded_response_is_refused(http, encoding):
    with respx.mock() as mock:
        mock.post(TARGET).respond(
            200, content=gzip.compress(b'{"found": false}'), headers={"Content-Encoding": encoding}
        )
        with pytest.raises(httpx.DecodingError, match="content-encoding"):
            await post(SafeHttp(http, resolver=resolver([VETTED])))


async def test_identity_content_encoding_is_accepted(http):
    with respx.mock() as mock:
        mock.post(TARGET).respond(200, content=b"ok", headers={"Content-Encoding": "Identity"})
        assert (await post(SafeHttp(http, resolver=resolver([VETTED])))).body == b"ok"
