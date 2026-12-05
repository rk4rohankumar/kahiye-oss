from pathlib import Path

import pytest
from pydantic import ValidationError

from kahiye.contracts.authapi import RESERVED_TENANT_SLUGS, TenantCreate

WEB_APP = Path(__file__).parents[4] / "web" / "app"


def top_level_segments(app: Path) -> set[str]:
    """Static first path segments the web app serves: route folders (route groups flattened) and root files."""
    found: set[str] = set()
    for entry in app.iterdir():
        if entry.name.startswith("(") and entry.is_dir():
            found |= top_level_segments(entry)
        elif entry.is_dir() and not entry.name.startswith(("[", "_")):
            found.add(entry.name)
    return found


def test_every_top_level_web_route_is_a_reserved_slug():
    assert top_level_segments(WEB_APP) - RESERVED_TENANT_SLUGS == set()


@pytest.mark.parametrize("slug", sorted(RESERVED_TENANT_SLUGS))
def test_tenant_create_refuses_a_reserved_slug(slug):
    body = {
        "slug": slug,
        "legal_name": "Acme",
        "sector": "other",
        "timezone": "Asia/Kolkata",
        "default_locale": "hi-IN",
        "owner_email": "o@x.test",
    }
    with pytest.raises(ValidationError, match="reserved"):
        TenantCreate.model_validate(body)
    assert TenantCreate.model_validate(body | {"slug": f"{slug}_co"}).slug == f"{slug}_co"
