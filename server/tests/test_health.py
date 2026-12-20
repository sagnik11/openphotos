import json
import logging

from fastapi.testclient import TestClient

from openphotos import __version__
from openphotos.logging import JsonFormatter


def test_health(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_openapi_is_served(client: TestClient) -> None:
    response = client.get("/api/openapi.json")
    assert response.status_code == 200
    assert "/api/health" in response.json()["paths"]


def test_json_log_format_includes_extras() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello %s", ("world",), None)
    record.asset_id = "a1"
    out = json.loads(JsonFormatter().format(record))
    assert out["msg"] == "hello world"
    assert out["level"] == "INFO"
    assert out["asset_id"] == "a1"
