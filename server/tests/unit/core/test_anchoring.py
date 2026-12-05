from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from kahiye.core.anchoring import AWS_IP_RANGES_URL, AnchoringRefused, IpRanges, check_anchoring
from kahiye.core.platform_settings import PlatformSettings

NOW = datetime(2026, 10, 22, 10, 0, tzinfo=UTC)
RANGES = {
    "prefixes": [
        {"ip_prefix": "13.232.0.0/14", "region": "ap-south-1", "service": "EC2"},
        {"ip_prefix": "3.5.0.0/19", "region": "us-east-1", "service": "S3"},
    ],
    "ipv6_prefixes": [{"ipv6_prefix": "2406:da1a::/36", "region": "ap-south-1", "service": "EC2"}],
}


def platform(*hosts: str) -> PlatformSettings:
    return PlatformSettings.model_validate(
        {
            "a2p_enforce_from": "2026-11-17",
            "retention_floor_from": "2027-05-13",
            "retention_floor_days": 365,
            "platform_dnc_enabled": True,
            "media_endpoint_allowlist": [{"host": host, "adr": "0001"} for host in hosts],
            "engine_default_cap": 10,
            "carrier_limits": {},
            "sonnet5_live_thinking": "disabled",
            "default_turn_profile": {"name": "default", "version": 1},
            "rate_card": {},
            "updated_by": None,
        }
    )


def resolver(*addresses: str):
    async def resolve(host: str) -> list[str]:
        return list(addresses)

    return resolve


async def test_allowlisted_host_skips_dns():
    async def boom(host: str) -> list[str]:
        raise AssertionError("no DNS for an allowlisted host")

    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(AWS_IP_RANGES_URL)
        async with httpx.AsyncClient() as http:
            await check_anchoring(
                "voice.example.test", platform("voice.example.test"), resolve=boom, ranges=IpRanges(http), now=NOW
            )
        assert not route.called


async def test_ap_south_1_addresses_pass_and_others_refuse():
    with respx.mock() as mock:
        mock.get(AWS_IP_RANGES_URL).respond(json=RANGES)
        async with httpx.AsyncClient() as http:
            ranges = IpRanges(http)

            async def check(*addresses: str) -> None:
                await check_anchoring(
                    "voice.example.test", platform(), resolve=resolver(*addresses), ranges=ranges, now=NOW
                )

            await check("13.232.0.10")
            await check("13.232.0.10", "2406:da1a::1")
            for bad in (["3.5.0.1"], ["13.232.0.10", "3.5.0.1"], ["8.8.8.8"], []):
                with pytest.raises(AnchoringRefused, match="voice.example.test"):
                    await check(*bad)


async def test_ip_ranges_cached_for_24_hours():
    with respx.mock() as mock:
        route = mock.get(AWS_IP_RANGES_URL).respond(json=RANGES)
        async with httpx.AsyncClient() as http:
            ranges = IpRanges(http)
            first = await ranges.ap_south_1(NOW)
            await ranges.ap_south_1(NOW + timedelta(hours=23))
            assert route.call_count == 1
            await ranges.ap_south_1(NOW + timedelta(hours=24))
            assert route.call_count == 2
    assert [str(n) for n in first] == ["13.232.0.0/14", "2406:da1a::/36"]
