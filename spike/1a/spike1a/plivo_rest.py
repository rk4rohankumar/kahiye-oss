"""The handful of Plivo REST calls the spike needs, over httpx with JSON bodies."""

import httpx

PLIVO_API = "https://api.plivo.com"


class PlivoRest:
    def __init__(self, auth_id: str, auth_token: str, *, base: str = PLIVO_API, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(
            base_url=f"{base}/v1/Account/{auth_id}",
            auth=(auth_id, auth_token),
            timeout=15.0,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        response = await self._client.request(method, path, **kwargs)
        is_json = "json" in response.headers.get("content-type", "")
        return {"status": response.status_code, "body": response.json() if response.content and is_json else {}}

    async def account(self) -> dict:
        return await self._request("GET", "/")

    async def create_app(self, name: str, answer_url: str, hangup_url: str, fallback_url: str | None = None) -> dict:
        body = {"app_name": name, "answer_url": answer_url, "answer_method": "POST",
                "hangup_url": hangup_url, "hangup_method": "POST"}
        if fallback_url:
            # Production serves the fallback XML from static S3, which rejects POST (spec §9.2).
            body |= {"fallback_answer_url": fallback_url, "fallback_method": "GET"}
        return await self._request("POST", "/Application/", json=body)

    async def update_app(self, app_id: str, **fields: str) -> dict:
        return await self._request("POST", f"/Application/{app_id}/", json=fields)

    async def link_number(self, number: str, app_id: str) -> dict:
        return await self._request("POST", f"/Number/{number.lstrip('+')}/", json={"app_id": app_id})

    async def assign_number_to_subaccount(self, number: str, subaccount_auth_id: str) -> dict:
        return await self._request("POST", f"/Number/{number.lstrip('+')}/", json={"subaccount": subaccount_auth_id})

    async def make_call(self, from_number: str, to_number: str, answer_url: str, hangup_url: str) -> dict:
        body = {"from": from_number.lstrip("+"), "to": to_number.lstrip("+"), "answer_url": answer_url,
                "answer_method": "POST", "hangup_url": hangup_url, "hangup_method": "POST",
                "ring_timeout": 30, "time_limit": 600}
        return await self._request("POST", "/Call/", json=body)

    async def hangup(self, call_uuid: str) -> dict:
        if not call_uuid:
            raise ValueError("call_uuid is required: an empty uuid would hang up every call on the account")
        return await self._request("DELETE", f"/Call/{call_uuid}/")

    async def transfer(self, call_uuid: str, aleg_url: str, method: str = "GET") -> dict:
        if not call_uuid:
            raise ValueError("call_uuid is required")
        return await self._request("POST", f"/Call/{call_uuid}/", json={"legs": "aleg", "aleg_url": aleg_url, "aleg_method": method})

    async def get_call(self, call_uuid: str, *, live: bool = False) -> dict:
        params = {"status": "live"} if live else None
        return await self._request("GET", f"/Call/{call_uuid}/", params=params)

    async def create_subaccount(self, name: str) -> dict:
        return await self._request("POST", "/Subaccount/", json={"name": name, "enabled": True})
