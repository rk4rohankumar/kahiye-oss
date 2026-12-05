from fastapi.testclient import TestClient

from kahiye.api.app import create_app as create_api_app
from kahiye.core.settings import Settings
from kahiye.engine.app import create_app as create_engine_app


def test_api_live_and_engine_live():
    settings = Settings(env="test", replica_id="local")
    assert TestClient(create_api_app(settings)).get("/live").json() == {"status": "ok"}
    response = TestClient(create_engine_app(settings)).get("/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "replica": "local"}
