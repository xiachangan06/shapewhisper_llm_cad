import base64
from io import BytesIO

import pytest
import trimesh
from fastapi.testclient import TestClient

from app.main import create_app
from test_web import FakeGenerator, local_worker, settings, submit


def test_geometry_of_derived_views_and_snapshot_stability(tmp_path):
    with TestClient(create_app(settings(tmp_path), FakeGenerator(), local_worker)) as client:
        sid = client.post("/api/sessions", json={"title": "Plate"}).json()["id"]
        assert submit(client, sid)["status"] == "completed"
        assert submit(client, sid, change_mode="parameters")["version_id"] == "v0002"
        root = f"/api/sessions/{sid}/versions"
        original = client.get(root).json()
        def mesh(angle):
            response = client.get(f"{root}/v0002/mesh?angle={angle}")
            assert response.status_code == 200, response.text[:120] if not response.is_success else ""
            return trimesh.load_mesh(BytesIO(response.content), file_type="stl")

        fine, coarse = mesh(0.05), mesh(0.8)
        assert fine.is_volume and coarse.is_volume
        assert len(fine.faces) > len(coarse.faces)
        assert 92858 < fine.volume < 92859 < coarse.volume
        assert client.get(f"{root}/v0002/mesh?angle=-1").status_code == 422
        assert client.get(f"{root}/v0002/difference/v0002").status_code == 422
        assert client.get(f"{root}/v0002/difference/v0003").status_code == 400

        for current, previous, change, empty in [
                ("v0002", "v0001", "removed", "added"),
                ("v0001", "v0002", "added", "removed")]:
            r = client.get(f"{root}/{current}/difference/{previous}")
            assert r.status_code == 200, r.text[:120]
            regions = r.json()["regions"]
            assert regions[empty] == {"stl": None, "volume": 0}
            assert regions[change]["volume"] == pytest.approx(2010.619, abs=0.001)
            assert regions["common"]["volume"] == pytest.approx(92858.407, abs=0.001)
            data = BytesIO(base64.b64decode(regions[change]["stl"]))
            ring = trimesh.load_mesh(data, file_type="stl")
            assert ring.is_volume and ring.extents == pytest.approx([20, 20, 10], abs=0.02)
        assert client.get(root).json() == original
