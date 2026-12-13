import io
import zipfile

import pytest
import trimesh
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def url(client):
    stl = trimesh.creation.box(extents=(40, 40, 80)).export(file_type="stl")
    j = client.post("/api/jobs/stl", files={"stl": ("a.stl", stl)}, data={"height_mm": "0"}).json()
    return f"/api/jobs/{j['id']}"


def test_cut_flow(client, url):
    cuts = [{"axis": "z", "pos": 0.5, "connector": "trapezoid"}]
    pv = client.post(f"{url}/variants/0/cuts/preview", json={"cuts": cuts}).json()["cuts"][0]
    assert pv["origin"] == pytest.approx([0, 0, 40]) and pv["islands"][0]["area_mm2"] == 1600
    r = client.post(f"{url}/variants/0/cuts", json={"cuts": cuts})
    assert r.status_code == 200, r.text
    c = r.json()["cut"]
    assert len(c["parts"]) == 2 and c["info"][0]["connectors"][0]["count"] == 1
    z = zipfile.ZipFile(io.BytesIO(client.get(f"{url}/files/{c['zip']}").content))
    assert z.namelist() == ["peca_1.stl", "peca_2.stl"]

    q = client.post(f"{url}/quote", json={"mode": "cuts", "use_slicer": False}).json()
    assert len(q["slice"]["parts"]) == 2 and q["inputs"]["mode"] == "cuts"

    # redimensionar mantém os planos e descarta as peças antigas
    v = client.post(f"{url}/variants/0/reprocess", json={"size_mm": [20, 20, 40]}).json()["variants"][0]
    assert v["cut"]["specs"][0]["pos"] == 0.5 and "parts" not in v["cut"]
    assert client.get(f"{url}/files/{c['parts'][0]['stl']}").status_code == 404
    assert client.post(f"{url}/quote", json={"mode": "cuts", "use_slicer": False}).status_code == 400
    assert "cut" not in client.delete(f"{url}/variants/0/cuts").json()


@pytest.mark.parametrize("cuts", [None, [], [{"axis": "z"}] * 7, [{"axis": "q"}], [{"size_mm": -1}]])
def test_bad_cuts(client, url, cuts):
    assert client.post(f"{url}/variants/0/cuts", json={"cuts": cuts}).status_code == 400
