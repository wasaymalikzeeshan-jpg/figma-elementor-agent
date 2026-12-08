from fastapi.testclient import TestClient
from backend.api.main import app
from tests.unit.test_elementor import sample_ir

c = TestClient(app)
def test_health(): assert c.get("/health").json() == {"status": "ok"}
def test_preview_ok():
    r = c.post("/convert/preview", json=sample_ir().model_dump(mode="json"))
    assert r.status_code == 200 and r.json()["elements"] and r.json()["warnings"]
def test_preview_rejects_old_elementor():
    r = c.post("/convert/preview?elementor_version=3.10.0", json=sample_ir().model_dump(mode="json"))
    assert r.status_code == 422
def test_preview_rejects_invalid_ir():
    r = c.post("/convert/preview", json={"project_id": "p"}); assert r.status_code == 422
