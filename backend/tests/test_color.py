import numpy as np
import trimesh

from app.mesh import color as C


def test_paint_codes():
    assert [C._paint_code(s) for s in range(4)] == ["4", "8", "0C", "1C"]


def test_split_conserves_volume():
    box = trimesh.creation.box((40, 40, 40))
    box = trimesh.Trimesh(box.vertices, box.faces)
    box = box.subdivide().subdivide()
    slots = (box.triangles_center[:, 2] > 10).astype(int)  # topo em outra cor
    parts = C.split_by_color(box, slots, resolution=80)
    assert {p.slot for p in parts} == {0, 1}
    assert all(p.mesh.is_watertight for p in parts)
    total = sum(p.mesh.volume for p in parts)
    assert abs(total - box.volume) / box.volume < 0.01
