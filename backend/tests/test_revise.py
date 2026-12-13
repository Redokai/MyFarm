import io
import time

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import settings
from app.main import app


@pytest.fixture(scope="module")
def client():
    assert settings.mock_ai and "p3q-test-" in str(settings.data_dir)  # nunca tocar nos dados reais
    with TestClient(app) as c:
        yield c


def png(color="red"):
    b = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(b, "PNG")
    return b.getvalue()


def draft(c, params='{"model": "2.0-turbo", "num_variations": 1, "height_mm": 80}'):
    r = c.post("/api/jobs/draft", files={"image": ("a.png", png(), "image/png")}, data={"params": params, "customer": "Ana"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def wait(c, jid):
    for _ in range(200):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.05)
    raise AssertionError("não terminou")


def done_with_view(c):
    jid = draft(c)
    assert c.post(f"/api/jobs/{jid}/views/left", files={"image": ("l.png", png("blue"), "image/png")}).status_code == 200
    assert c.post(f"/api/jobs/{jid}/start", json={}).status_code == 200
    j = wait(c, jid)
    assert j["status"] == "done", j["error"]
    return j


def test_revise_then_regenerate_keeps_original(client):
    old = done_with_view(client)
    assert old["params"]["model"] == "2mv-turbo"
    client.post(f"/api/jobs/{old['id']}/variants/0/reprocess", json={"size_mm": [50, 50, 90]})
    old = client.get(f"/api/jobs/{old['id']}").json()

    new = client.post(f"/api/jobs/{old['id']}/revise").json()
    assert new["id"] != old["id"] and new["status"] == "draft" and new["customer"] == "Ana"
    assert new["params"]["revised_from"] == old["id"]
    assert "size_mm" not in new["params"] and new["params"]["height_mm"] == 90
    assert list(client.get(f"/api/jobs/{new['id']}").json()["views"]) == ["left"]

    # mexer nas vistas da revisão não afeta o original
    client.delete(f"/api/jobs/{new['id']}/views/left")
    client.post(f"/api/jobs/{new['id']}/views/back", files={"image": ("b.png", png("green"), "image/png")})
    r = client.post(f"/api/jobs/{new['id']}/start", json={"model": "2mv", "steps": 50, "octree_resolution": 448, "seed": 7})
    assert r.status_code == 200, r.text
    res = wait(client, new["id"])
    assert res["status"] == "done", res["error"]
    assert (res["params"]["model"], res["params"]["steps"], res["params"]["octree_resolution"]) == ("2mv", 50, 448)
    assert res["params"]["views"] == ["back"] and res["variants"][0]["seed"] == 7
    assert client.get(f"/api/jobs/{old['id']}").json() == old


def test_without_views_leaves_multiview_model(client):
    old = done_with_view(client)
    new = client.post(f"/api/jobs/{old['id']}/revise").json()
    client.delete(f"/api/jobs/{new['id']}/views/left")
    r = client.post(f"/api/jobs/{new['id']}/start", json={}).json()
    assert r["params"]["model"] == "2.0-turbo" and "views" not in r["params"]
    wait(client, new["id"])


@pytest.mark.parametrize("body", [
    {"steps": 0}, {"steps": "abc"}, {"steps": None}, {"octree_resolution": 2000}, {"num_variations": 99}, {"model": "x"}, {"height_mm": 0},
])
def test_invalid_params_keep_draft(client, body):
    jid = draft(client)
    assert client.post(f"/api/jobs/{jid}/start", json=body).status_code == 400
    assert client.get(f"/api/jobs/{jid}").json()["status"] == "draft"


def test_cannot_revise_draft(client):
    assert client.post(f"/api/jobs/{draft(client)}/revise").status_code == 409
