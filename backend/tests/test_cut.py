import pytest
import trimesh

from app.mesh.cut import CutSpec, apply_cuts, load_manifold, preview

KINDS = ["cube", "cone", "trapezoid"]


def box(size=(40, 40, 80), at=(0, 0, 40)):
    b = trimesh.creation.box(extents=size)
    b.apply_translation(at)
    return load_manifold(b)


def cut(man, **kw):
    return apply_cuts(man, [CutSpec.parse(kw)])


def test_plain_cut_is_flat_and_keeps_volume():
    man = box()
    pieces, _, warns = cut(man, pos=0.25, connector="none")
    assert len(pieces) == 2 and not warns
    assert all(p.mesh.is_watertight for p in pieces)
    assert sum(p.mesh.volume for p in pieces) == pytest.approx(man.volume(), rel=1e-5)
    assert pieces[0].mesh.bounds[1][2] == pytest.approx(20, abs=1e-4)
    assert pieces[1].mesh.bounds[0][2] == pytest.approx(20, abs=1e-4)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("count", [1, 2])
def test_connectors_fit_without_collision(kind, swap, count):
    pieces, info, warns = cut(box(), connector=kind, swap=swap, count=count, size_mm=8, depth_mm=6, clearance_mm=0.2)
    assert not warns and info[0]["connectors"] == [{"count": count, "size_mm": 8, "depth_mm": 6}]
    lo, hi = (load_manifold(p.mesh) for p in pieces)
    assert all(p.mesh.is_watertight and p.mesh.body_count == 1 for p in pieces)
    assert (lo ^ hi).volume() < 1e-3  # montadas, as peças não se sobrepõem
    # o pino entra 6 mm na outra peça e sobra a folga no fundo
    assert (lo if not swap else hi).volume() > box().volume() / 2
    assert (pieces[1].mesh.bounds[0][2] if swap else 80 - pieces[0].mesh.bounds[1][2]) == pytest.approx(34, abs=0.01)
    # folga lateral real: nada encosta além da face do corte
    moved = hi.translate((0.13, 0.13, 0))
    assert (lo ^ moved).volume() < 1e-3
    assert (lo ^ hi.translate((0.5, 0, 0))).volume() > 0.1


def test_tilted_and_lateral_cuts():
    man = box()
    for kw in ({"tilt_a": 25, "tilt_b": -15}, {"axis": "x"}, {"axis": "y", "pos": 0.3, "tilt_a": 10}):
        pieces, info, _ = cut(man, count=1, **kw)
        assert len(pieces) == 2 and info[0]["connectors"], kw
        a, b = (load_manifold(p.mesh) for p in pieces)
        assert (a ^ b).volume() < 1e-2
        for p in pieces:
            assert p.mesh.is_watertight and p.print_mesh.bounds[0][2] == pytest.approx(0, abs=1e-6)


def mug():
    """Corpo (pescoço) com uma alça tipo trança presa só no topo."""
    body = box((30, 30, 80), (0, 0, 40))
    return body + box((20, 10, 10), (22, 0, 75)) + box((10, 10, 60), (30, 0, 50))


def test_keep_section_leaves_braid_whole():
    man = mug()
    pv = preview(man, CutSpec.parse({"pos": 0.5}))
    assert [round(i["area_mm2"]) for i in pv["islands"]] == [900, 100]
    assert len(cut(man, pos=0.5)[0]) == 3  # sem escolher, a trança também é cortada
    pieces, _, warns = cut(man, pos=0.5, keep=[1], connector="none")
    assert len(pieces) == 2 and not warns
    assert sum(p.mesh.volume for p in pieces) == pytest.approx(man.volume(), rel=1e-5)
    assert pieces[1].mesh.bounds[0][2] == pytest.approx(20, abs=1e-3)  # trança inteira, até a ponta


def test_kept_section_that_still_holds_parts_is_an_error():
    ring = mug() + box((20, 10, 10), (22, 0, 25))  # alça presa em cima e embaixo
    with pytest.raises(ValueError, match="continuam ligadas"):
        cut(ring, pos=0.5, keep=[1])


def test_two_cuts_and_thin_section():
    pieces, info, _ = apply_cuts(box(), [CutSpec.parse({"pos": 0.3}), CutSpec.parse({"pos": 0.7, "connector": "cone", "count": 2})])
    assert len(pieces) == 3 and all(i["connectors"] for i in info)
    mans = [load_manifold(p.mesh) for p in pieces]
    assert all((mans[i] ^ mans[j]).volume() < 1e-3 for i in range(3) for j in range(i))
    pieces, info, warns = cut(box((4, 40, 80)))
    assert len(pieces) == 2 and not info[0]["connectors"] and "finas demais" in warns[0]


def test_oversized_connector_shrinks_with_warning():
    pieces, info, warns = cut(box(), size_mm=60, depth_mm=90)
    assert info[0]["connectors"][0]["size_mm"] < 40 and "não cabia" in warns[0]
    assert all(p.mesh.is_watertight for p in pieces)


def test_side_piece_lies_on_cut_face():
    pieces, _, _ = cut(box((30, 40, 80)), axis="x", connector="none")
    assert all(p.reoriented and p.print_mesh.extents[2] == pytest.approx(15, abs=1e-3) for p in pieces)


@pytest.mark.parametrize("bad", [{"axis": "w"}, {"pos": 2}, {"connector": "x"}, {"count": 9}, {"clearance_mm": "a"}])
def test_invalid_spec(bad):
    with pytest.raises(ValueError):
        CutSpec.parse(bad)
