"""Plivo V3 signature checks. The spike records validity; it never rejects a request."""

from plivo.utils import validate_v3_signature


def public_url(base: str, path: str, query: str) -> str:
    """Rebuild the URL Plivo actually called; behind ngrok, request.url is the local URL."""
    return base.rstrip("/") + path + (f"?{query}" if query else "")


def is_valid(method: str, url: str, headers: dict[str, str], auth_token: str, params: dict[str, str] | None) -> bool:
    lower = {k.lower(): v for k, v in headers.items()}
    signature = lower.get("x-plivo-signature-v3", "")
    nonce = lower.get("x-plivo-signature-v3-nonce", "")
    if not signature or not nonce:
        return False
    try:
        return bool(validate_v3_signature(method.upper(), url, nonce, auth_token, signature, dict(params or {})))
    except Exception:
        return False
