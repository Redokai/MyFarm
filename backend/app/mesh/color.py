"""Multicolor: regiões topológicas, 3MF pintado (OrcaSlicer) e separação em peças.

Modo 1 (pintura): a malha é dividida em regiões por vincos (ângulo diedro); o usuário
atribui a cada região um dos até 4 filamentos. Exporta 3MF com pintura por triângulo
(atributo `paint_color`, o mesmo que o Orca/Bambu grava ao pintar com o pincel;
obs.: o CLI só fatia em várias cores se `filament_map` tiver uma entrada por filamento — ver slicer/orca.py).

Modo 2 (peças para colar): cada cor vira um sólido fechado. O volume interno é dividido
pela cor da superfície mais próxima (partição tipo Voronoi numa grade de voxels); as
células são intersectadas com a malha original (manifold3d), preservando a superfície
externa exata. A última peça é "malha menos as outras", então as peças não se sobrepõem.
"""
from __future__ import annotations

import heapq
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

MAX_COLORS = 4


# ------------------------------------------------------------------ regiões
@dataclass
class Regions:
    labels: np.ndarray  # região de cada face (int32), 0 = maior região
    areas: np.ndarray  # área (mm²) de cada região
    count: int


def _decimated(mesh: trimesh.Trimesh, faces: int) -> trimesh.Trimesh:
    if len(mesh.faces) <= faces:
        return mesh
    try:
        import pymeshlab

        ms = pymeshlab.MeshSet()
        ms.add_mesh(pymeshlab.Mesh(mesh.vertices, mesh.faces))
        ms.apply_filter("meshing_decimation_quadric_edge_collapse", targetfacenum=faces, preservenormal=True, qualitythr=0.5)
        m = ms.current_mesh()
        return trimesh.Trimesh(m.vertex_matrix(), m.face_matrix(), process=True)
    except Exception:  # noqa: BLE001
        return mesh


def vertex_concavity(mesh: trimesh.Trimesh, scale_pct: float = 4.0, proxy_faces: int = 30000) -> np.ndarray:
    """Concavidade de cada vértice numa vizinhança de raio = scale_pct% do maior lado.

    Para cada vértice, média de cos(ângulo) entre a normal e a direção aos vizinhos: >0 = côncavo
    (vizinhos "acima" do plano tangente, como no encontro braço-corpo), <0 = convexo, ~0 = plano.
    Vizinhos com normal oposta (outro lado de uma parede fina) são ignorados.
    Calculado numa versão simplificada da malha e levado aos vértices da malha cheia.
    """
    proxy = _decimated(mesh, proxy_faces)
    v, n = np.asarray(proxy.vertices), np.asarray(proxy.vertex_normals)
    radius = float(mesh.extents.max()) * scale_pct / 100.0
    nbrs = cKDTree(v).query_ball_point(v, radius, workers=-1)
    conc = np.zeros(len(v))
    for i, idx in enumerate(nbrs):
        if len(idx) < 4:
            continue
        idx = np.asarray(idx)
        idx = idx[(n[idx] @ n[i]) > -0.3]
        d = v[idx] - v[i]
        L = np.linalg.norm(d, axis=1)
        ok = L > 1e-9
        if ok.any():
            conc[i] = float(np.mean((d[ok] @ n[i]) / L[ok]))
    if proxy is mesh:
        return conc
    _, near = cKDTree(v).query(mesh.vertices, workers=-1)
    return conc[near]


def segment_regions(
    mesh: trimesh.Trimesh,
    max_regions: int = 8,
    min_area_pct: float = 1.0,
    scale_pct: float = 3.0,
    proxy_faces: int = 12000,
) -> Regions:
    """Segmentação hierárquica pela "regra dos mínimos" (partes se encontram em vincos côncavos).

    1. Simplifica a malha (proxy) e mede a concavidade em escala (vertex_concavity).
    2. Cada face do proxy começa como uma região; funde sempre o par vizinho com o MENOR custo,
       custo = vinco médio da fronteira em comum, atenuado para regiões pequenas (some com ruído).
       Assim as fronteiras que sobram no fim são os vincos mais fortes, mesmo que não formem anéis fechados.
    3. Para em `max_regions`; regiões menores que `min_area_pct` são absorvidas.
    4. Leva os rótulos para a malha cheia (face mais próxima) e suaviza as bordas.
    """
    proxy = _decimated(mesh, proxy_faces)
    pv, pn = np.asarray(proxy.vertices), np.asarray(proxy.vertex_normals)
    conc = vertex_concavity(proxy, scale_pct, proxy_faces=len(proxy.faces) + 1)
    # "vinco" de cada aresta: côncavo pesa inteiro; convexo só se for quina viva
    e = proxy.face_adjacency_edges
    ce = (conc[e[:, 0]] + conc[e[:, 1]]) / 2
    crease = np.maximum(ce, 0) + 0.7 * np.maximum(-ce - 0.3, 0)
    elen = np.linalg.norm(pv[e[:, 0]] - pv[e[:, 1]], axis=1)
    adj = proxy.face_adjacency
    nf = len(proxy.faces)
    area = proxy.area_faces.astype(float).copy()
    total = float(area.sum())
    ref = total * 0.03

    # arestas entre regiões: soma(vinco·comprimento), soma(comprimento)
    nbr: list[dict[int, list[float]]] = [dict() for _ in range(nf)]
    for (a, b), c, L in zip(adj.tolist(), crease.tolist(), elen.tolist()):
        for x, y in ((a, b), (b, a)):
            d = nbr[x].get(y)
            if d is None:
                nbr[x][y] = [c * L, L]
            else:
                d[0] += c * L
                d[1] += L

    def cost(a: int, b: int) -> float:
        cw, L = nbr[a][b]
        small = min(area[a], area[b])
        return (cw / max(L, 1e-12)) * min(1.0, (small / ref) ** 0.5)

    parent = list(range(nf))
    version = [0] * nf

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    heap = [(cost(a, b), a, b, 0, 0) for a in range(nf) for b in nbr[a] if a < b]
    heapq.heapify(heap)
    alive = nf
    min_area = total * min_area_pct / 100.0
    while heap and alive > 1:
        c, a, b, va, vb = heapq.heappop(heap)
        if parent[a] != a or parent[b] != b or version[a] != va or version[b] != vb:
            continue
        if alive <= max_regions and min(area[a], area[b]) >= min_area:
            break
        # funde b em a (a fica com o maior índice de adjacências para mover menos)
        if len(nbr[b]) > len(nbr[a]):
            a, b = b, a
        parent[b] = a
        area[a] += area[b]
        for n, (cw, L) in nbr[b].items():
            if n == a:
                continue
            d = nbr[a].get(n)
            if d is None:
                nbr[a][n] = [cw, L]
            else:
                d[0] += cw
                d[1] += L
            nb = nbr[n].pop(b)
            dn = nbr[n].get(a)
            if dn is None:
                nbr[n][a] = nb
            else:
                dn[0] += nb[0]
                dn[1] += nb[1]
        nbr[a].pop(b, None)
        nbr[b] = {}
        alive -= 1
        version[a] += 1
        for n in nbr[a]:
            heapq.heappush(heap, (cost(a, n), a, n, version[a], version[n]))

    plabels = np.array([find(i) for i in range(nf)])
    _, plabels = np.unique(plabels, return_inverse=True)

    # leva para a malha cheia e suaviza bordas serrilhadas (voto da vizinhança)
    if proxy is mesh:
        labels = plabels
    else:
        _, near = cKDTree(proxy.triangles_center).query(mesh.triangles_center, workers=-1)
        labels = plabels[near]
        labels = _smooth_labels(mesh, labels, passes=4)

    face_area = mesh.area_faces
    uniq, labels = np.unique(labels, return_inverse=True)
    areas = np.bincount(labels, face_area)
    order = np.argsort(-areas)  # 0 = maior região
    remap = np.empty_like(order)
    remap[order] = np.arange(len(order))
    return Regions(remap[labels].astype(np.int32), areas[order], len(uniq))


def _smooth_labels(mesh: trimesh.Trimesh, labels: np.ndarray, passes: int = 3) -> np.ndarray:
    """Face adota o rótulo de 2+ vizinhas quando discorda delas (remove dentes na borda)."""
    nf = len(mesh.faces)
    adj = mesh.face_adjacency
    nb = np.full((nf, 3), -1, np.int64)
    cnt = np.zeros(nf, np.int64)
    for a, b in ((adj[:, 0], adj[:, 1]), (adj[:, 1], adj[:, 0])):
        order = np.argsort(a, kind="stable")
        a_s, b_s = a[order], b[order]
        first = np.searchsorted(a_s, a_s, side="left")
        pos = np.arange(len(a_s)) - first + cnt[a_s]
        ok = pos < 3
        nb[a_s[ok], pos[ok]] = b_s[ok]
        np.add.at(cnt, a_s, 1)
    lab = labels.copy()
    for _ in range(passes):
        nl = np.where(nb >= 0, lab[np.maximum(nb, 0)], -1)
        a_eq_b = (nl[:, 0] == nl[:, 1]) & (nl[:, 0] >= 0)
        a_eq_c = (nl[:, 0] == nl[:, 2]) & (nl[:, 0] >= 0)
        b_eq_c = (nl[:, 1] == nl[:, 2]) & (nl[:, 1] >= 0)
        cand = np.where(a_eq_b | a_eq_c, nl[:, 0], np.where(b_eq_c, nl[:, 1], lab))
        lab = cand
    return lab


def face_slots_from_regions(labels: np.ndarray, region_slots: list[int]) -> np.ndarray:
    rs = np.asarray(region_slots, dtype=np.int16)
    out = np.zeros(len(labels), np.int16)
    valid = labels < len(rs)
    out[valid] = rs[labels[valid]]
    return np.clip(out, 0, MAX_COLORS - 1)


def region_majority(labels: np.ndarray, face_slots: np.ndarray, n_regions: int, weights: np.ndarray) -> list[int]:
    votes = np.zeros((n_regions, MAX_COLORS))
    np.add.at(votes, (labels, face_slots.astype(int)), weights)
    return votes.argmax(axis=1).astype(int).tolist()


def transfer_face_slots(old: trimesh.Trimesh, old_slots: np.ndarray, new: trimesh.Trimesh) -> np.ndarray:
    """Leva a pintura para a malha reprocessada (reescala, base plana) pelo centróide normalizado."""

    def norm(m):
        lo, ext = m.bounds[0], np.maximum(m.extents, 1e-9)
        return (m.triangles_center - lo) / ext

    _, idx = cKDTree(norm(old)).query(norm(new), workers=-1)
    return old_slots[idx]


# ------------------------------------------------------------------ 3MF pintado
def _paint_code(slot: int) -> str:
    """Serialização do TriangleSelector (PrusaSlicer/Orca) para um triângulo inteiro no estado `slot+1`."""
    state = slot + 1
    if state < 3:
        return format(state << 2, "X")  # 1 -> "4", 2 -> "8"
    return format(((state - 3) << 4) | 0xC, "02X")  # 3 -> "0C", 4 -> "1C"


def export_painted_3mf(mesh: trimesh.Trimesh, face_slots: np.ndarray, path: Path, palette: list[str] | None = None) -> None:
    v = np.asarray(mesh.vertices, dtype=np.float64)
    f = np.asarray(mesh.faces, dtype=np.int64)
    codes = [_paint_code(i) for i in range(MAX_COLORS)]
    vx = "\n".join(f'<vertex x="{a:.5f}" y="{b:.5f}" z="{c:.5f}"/>' for a, b, c in v)
    tr = "\n".join(
        f'<triangle v1="{a}" v2="{b}" v3="{c}" paint_color="{codes[s]}"/>'
        for (a, b, c), s in zip(f, face_slots.astype(int))
    )
    colors = "".join(f'<metadata name="color_{i + 1}">{h}</metadata>' for i, h in enumerate(palette or []))
    model = f"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:slic3rpe="http://schemas.slic3r.org/3mf/2017/06">
<metadata name="Application">print3d-quote</metadata>{colors}
<resources>
<object id="1" type="model" name="modelo_multicolor">
<mesh>
<vertices>
{vx}
</vertices>
<triangles>
{tr}
</triangles>
</mesh>
</object>
</resources>
<build>
<item objectid="1"/>
</build>
</model>"""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", model)


# ------------------------------------------------------------------ peças separadas
def _to_manifold(m: trimesh.Trimesh):
    import manifold3d as m3d

    man = m3d.Manifold(m3d.Mesh(vert_properties=np.asarray(m.vertices, np.float32), tri_verts=np.asarray(m.faces, np.uint32)))
    if man.status() != m3d.Error.NoError:
        raise ValueError(f"Malha não é um sólido fechado válido ({man.status()})")
    return man


def _from_manifold(man) -> trimesh.Trimesh:
    mm = man.to_mesh()
    return trimesh.Trimesh(np.asarray(mm.vert_properties)[:, :3], np.asarray(mm.tri_verts), process=True)


@dataclass
class Part:
    slot: int
    mesh: trimesh.Trimesh


def split_by_color(mesh: trimesh.Trimesh, face_slots: np.ndarray, resolution: int = 160) -> list[Part]:
    from skimage.measure import marching_cubes

    slots = [int(s) for s in np.unique(face_slots)]
    if len(slots) < 2:
        return [Part(slots[0] if slots else 0, mesh.copy())]

    # amostras da superfície com a cor de cada uma
    pts, fidx = trimesh.sample.sample_surface_even(mesh, 60000, seed=7)
    pts = np.vstack([pts, mesh.triangles_center])
    lab = np.concatenate([face_slots[fidx], face_slots]).astype(np.int16)
    tree = cKDTree(pts)

    pitch = float(mesh.extents.max()) / resolution
    lo = mesh.bounds[0] - 2 * pitch
    shape = np.ceil((mesh.bounds[1] + 2 * pitch - lo) / pitch).astype(int) + 1
    axes = [lo[i] + pitch * np.arange(shape[i]) for i in range(3)]
    grid = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 3)
    _, nn = tree.query(grid, workers=-1)
    field = lab[nn].reshape(shape)

    area_by_slot = {s: float(mesh.area_faces[face_slots == s].sum()) for s in slots}
    base = max(slots, key=area_by_slot.get)  # maior cor = "resto"
    whole = _to_manifold(mesh)
    parts: list[Part] = []
    cells = []
    for s in slots:
        if s == base:
            continue
        ind = np.pad((field == s).astype(np.float32), 1)
        verts, faces, _, _ = marching_cubes(ind, 0.5, spacing=(pitch, pitch, pitch))
        cell = trimesh.Trimesh(verts + lo - pitch, faces, process=True)
        if cell.volume < 0:
            cell.invert()
        try:
            cell_m = _to_manifold(cell)
        except ValueError:
            trimesh.repair.fix_normals(cell)
            cell_m = _to_manifold(cell)
        cells.append(cell_m)
        piece = _from_manifold(whole ^ cell_m)
        if len(piece.faces):
            parts.append(Part(s, piece))
    rest = whole
    for c in cells:
        rest = rest - c
    parts.insert(0, Part(base, _from_manifold(rest)))
    return _absorb_crumbs(parts, float(mesh.volume))


def _absorb_crumbs(parts: list[Part], total_volume: float, min_frac: float = 0.004) -> list[Part]:
    """A partição por voxels deixa fragmentos minúsculos; cada um é unido à peça vizinha que ele toca.

    Corpos maiores que min_frac do volume total ficam (ex.: duas nadadeiras da mesma cor são legítimas).
    """
    import manifold3d as m3d

    limit = total_volume * min_frac
    keep: list[list[trimesh.Trimesh]] = []
    crumbs: list[tuple[int, trimesh.Trimesh]] = []
    for k, p in enumerate(parts):
        bodies = p.mesh.split(only_watertight=False)
        # microcavidades internas (casca invertida, volume ~0) nos encontros de 3 cores: preenche descartando
        cavities = [b for b in bodies if b.volume < 0 and abs(b.volume) < limit]
        if cavities:
            bodies = [b for b in bodies if not any(b is c for c in cavities)]
            p = Part(p.slot, trimesh.util.concatenate(bodies) if len(bodies) > 1 else bodies[0])
            parts[k] = p
        big =[b for b in bodies if abs(b.volume) >= limit]
        if not big and bodies:  # a cor inteira é pequena: mantém o maior pedaço
            big = [max(bodies, key=lambda b: abs(b.volume))]
        keep.append(big)
        crumbs += [(k, b) for b in bodies if not any(b is x for x in big)]
    if not crumbs:
        return parts
    trees = [cKDTree(np.vstack([b.vertices for b in bs])) if bs else None for bs in keep]
    extra: list[list[trimesh.Trimesh]] = [[] for _ in parts]
    for k, c in crumbs:
        best, bd = k, np.inf
        for j, t in enumerate(trees):
            if j == k or t is None:
                continue
            d = float(np.median(t.query(c.vertices[:: max(1, len(c.vertices) // 200)])[0]))
            if d < bd:
                best, bd = j, d
        extra[best].append(c)
    out = []
    for k, p in enumerate(parts):
        pieces = keep[k] + extra[k]
        if not pieces:
            continue
        try:
            man = m3d.Manifold.batch_boolean([_to_manifold(b) for b in pieces], m3d.OpType.Add)
            mesh = _from_manifold(man)
        except Exception:  # noqa: BLE001
            mesh = trimesh.util.concatenate(pieces)
        out.append(Part(p.slot, mesh))
    return out


def parts_zip(parts: list[tuple[str, Path]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, p in parts:
            z.write(p, name)
    return buf.getvalue()
