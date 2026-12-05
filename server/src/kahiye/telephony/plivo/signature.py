import base64
import hashlib
import hmac
from collections.abc import Mapping
from urllib.parse import parse_qs, urlsplit


def _sorted_query(values: Mapping[str, list[str]]) -> str:
    return "&".join(f"{key}={value}" for key in sorted(values) for value in sorted(values[key]))


def v3_signature(auth_token: str, method: str, url: str, params: Mapping[str, str], nonce: str) -> str:
    parts = urlsplit(url)
    base = f"{parts.scheme}://{parts.netloc}{parts.path}"
    query = parse_qs(parts.query, keep_blank_values=True)
    if method == "GET" or not params:
        signed = _sorted_query({key: [value] for key, value in params.items()} | query)
        base += f"?{signed}" if signed else ""
    else:
        signed = _sorted_query(query)
        base += "?" + (f"{signed}." if signed else "") + "".join(f"{key}{params[key]}" for key in sorted(params))
    digest = hmac.new(auth_token.encode(), f"{base}.{nonce}".encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def verify_v3(
    auth_token: str, method: str, url: str, params: Mapping[str, str], nonce: str | None, signatures: str | None
) -> bool:
    if not nonce or not signatures:
        return False
    expected = v3_signature(auth_token, method, url, params, nonce).encode()
    return any(hmac.compare_digest(expected, candidate.encode()) for candidate in signatures.split(","))
