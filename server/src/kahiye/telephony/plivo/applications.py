import httpx

PLIVO_API_BASE = "https://api.plivo.com"


class PlivoApiError(Exception):
    def __init__(self, status_code: int, body: str):
        super().__init__(f"Plivo API returned {status_code}: {body}")
        self.status_code = status_code
        self.body = body


async def upsert_application(
    client: httpx.AsyncClient,
    *,
    api_base: str,
    auth_id: str,
    auth_token: str,
    app_id: str | None,
    app_name: str,
    answer_url: str,
    hangup_url: str,
    fallback_answer_url: str,
) -> str:
    account, auth = f"{api_base}/v1/Account/{auth_id}", (auth_id, auth_token)
    body = {
        "answer_url": answer_url,
        "answer_method": "POST",
        "hangup_url": hangup_url,
        "hangup_method": "POST",
        "fallback_answer_url": fallback_answer_url,
        "fallback_method": "GET",
    }
    if app_id is not None:
        response = await client.post(f"{account}/Application/{app_id}/", json=body, auth=auth)
        if response.status_code == 202:
            return app_id
        if response.status_code != 404:
            raise PlivoApiError(response.status_code, response.text)
    response = await client.post(f"{account}/Application/", json=body | {"app_name": app_name}, auth=auth)
    if response.status_code != 201:
        raise PlivoApiError(response.status_code, response.text)
    return response.json()["app_id"]


async def link_number(
    client: httpx.AsyncClient, *, api_base: str, auth_id: str, auth_token: str, e164: str, app_id: str
) -> None:
    response = await client.post(
        f"{api_base}/v1/Account/{auth_id}/Number/{e164.lstrip('+')}/",
        json={"app_id": app_id},
        auth=(auth_id, auth_token),
    )
    if response.status_code != 202:
        raise PlivoApiError(response.status_code, response.text)
