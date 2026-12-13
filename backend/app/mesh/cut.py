"""Cortes planos com encaixes (macho/fêmea), para imprimir em partes e montar.

O corte é geométrico (booleana exata do manifold3d): as faces ficam planas e fechadas e o
resto da superfície não muda. Convenções:
- plano: eixo (x|y|z) + posição relativa 0..1 na caixa do modelo + duas inclinações em graus;
- "acima" é o lado para onde a normal aponta. O pino nasce no lado de baixo e o furo fica no de
  cima (num corte horizontal, as duas peças imprimem sem suporte no encaixe); `swap` inverte;
- um plano pode atravessar várias seções (ex.: pescoço e trança). As listadas em `keep` não são
  cortadas: os dois lados continuam unidos por ali.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import manifold3d as m3d
import numpy as np
import trimesh

from .color import _from_manifold, _to_manifold

CONNECTORS = ("none", "cube", "cone", "trapezoid")
TOP_SCALE = {"cube": 1.0, "cone": 0.4, "trapezoid": 0.6}  # topo / base do pino
WALLS = (1.2, 0.8)  # parede em volta do furo (mm): a ideal e a mínima para seções finas
MIN_SIDE = 3.0  # menor pino que ainda imprime bem (mm)
MIN_DEPTH = 2.5
EPS = 0.005
CRUMB_FRAC = 0.003  # lasca menor que isto (fração do volume) fica presa à peça vizinha


@dataclass
class CutSpec:
    axis: str = "z"
    pos: float = 0.5
    tilt_a: float = 0.0
    tilt_b: float = 0.0
    keep: list[int] = field(default_factory=list)
    connector: str = "cube"
    size_mm: float = 0.0  # largura da base do pino; 0 = automático
    depth_mm: float = 0.0  # 0 = automático
    count: int = 1  # por seção cortada
    clearance_mm: float = 0.15  # folga de cada lado
    swap: bool = False

    @staticmethod
    def parse(d: dict) -> "CutSpec":
        def num(k, lo, hi, label, typ=float):
            try:
                v = typ(d.get(k, getattr(CutSpec, k)))
            except (TypeError, ValueError, OverflowError):
                raise ValueError(f"{label}: valor inválido")
            if not lo <= v <= hi:
                raise ValueError(f"{label} deve ficar entre {lo} e {hi}")
            return v

        axis, conn = d.get("axis", "z"), d.get("connector", "cube")
        if axis not in ("x", "y", "z"):
            raise ValueError("Eixo deve ser x, y ou z")
        if conn not in CONNECTORS:
            raise ValueError("Encaixe deve ser none, cube, cone ou trapezoid")
        return CutSpec(
            axis=axis,
            pos=num("pos", 0.005, 0.995, "Posição"),
            tilt_a=num("tilt_a", -60, 60, "Inclinação"),
            tilt_b=num("tilt_b", -60, 60, "Inclinação"),
            keep=sorted({int(i) for i in d.get("keep") or []}),
            connector=conn,
            size_mm=num("size_mm", 0, 100, "Largura do encaixe (mm)"),
            depth_mm=num("depth_mm", 0, 100, "Profundidade do encaixe (mm)"),
            count=num("count", 1, 4, "Encaixes por seção", int),
            clearance_mm=num("clearance_mm", 0, 1, "Folga (mm)"),
            swap=bool(d.get("swap", False)),
        )


@dataclass
class Frame:
    """Sistema local do plano: o plano é z=0 e a normal é +z."""

    o: np.ndarray
    u: np.ndarray
    v: np.ndarray
    n: np.ndarray

    @staticmethod
    def of(spec: CutSpec, bounds: np.ndarray) -> "Frame":
        i = "xyz".index(spec.axis)
        e = np.eye(3)
        a, b = e[(i + 1) % 3], e[(i + 2) % 3]
        n = e[i] + math.tan(math.radians(spec.tilt_a)) * a + math.tan(math.radians(spec.tilt_b)) * b
        n /= np.linalg.norm(n)
        u = a - n * (a @ n)
        u /= np.linalg.norm(u)
        o = bounds.mean(axis=0)
        o[i] = bounds[0][i] + spec.pos * (bounds[1][i] - bounds[0][i])
        return Frame(o, u, np.cross(n, u), n)

    def local(self, man):
        r = np.stack([self.u, self.v, self.n])
        return man.transform(np.column_stack([r, -r @ self.o]))

    def world(self, man):
        r = np.stack([self.u, self.v, self.n], axis=1)
        return man.transform(np.column_stack([r, self.o]))

    def section(self, man, z: float = 0.0):
        return self.local(man).slice(z)


def _bounds(man) -> np.ndarray:
    return np.asarray(man.bounding_box(), dtype=float).reshape(2, 3)


def _islands(cs, min_area: float = 0.05) -> list:
    return sorted((c for c in cs.decompose() if c.area() > min_area), key=lambda c: -c.area())


def _distance_map(cs, frame=None, res: int = 220):
    """Distância de cada ponto interno até a borda da seção (mm). `frame` fixa a grade (canto, mm/pixel, tamanho)."""
    from PIL import Image, ImageDraw
    from scipy.ndimage import distance_transform_edt

    polys = [np.asarray(p, float) for p in cs.to_polygons()]
    if frame is None:
        pts = np.concatenate(polys)
        lo, hi = pts.min(0), pts.max(0)
        px = max(float((hi - lo).max()) / res, 0.02)
        w, h = np.ceil((hi - lo) / px).astype(int) + 3
        frame = (lo, px, int(w), int(h))
    lo, px, w, h = frame
    img = Image.new("L", (w, h), 0)
    dr = ImageDraw.Draw(img)
    # contornos externos são anti-horários (área > 0); furos, horários
    for hole in (False, True):
        for p in polys:
            x, y = p[:, 0], p[:, 1]
            if (np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)) < 0) == hole:
                dr.polygon([tuple(q) for q in ((p - lo) / px + 1)], fill=0 if hole else 1)
    dt = distance_transform_edt(np.asarray(img)) * px
    return dt, frame


def sections(man, spec: CutSpec) -> tuple[Frame, list]:
    fr = Frame.of(spec, _bounds(man))
    return fr, _islands(fr.section(man))


def preview(man, spec: CutSpec) -> dict:
    """Seções que o plano atravessa, em coordenadas do plano, para desenhar na tela."""
    fr, isl = sections(man, spec)
    out = []
    for k, c in enumerate(isl):
        polys = [np.asarray(p, float) for p in c.simplify(0.05).to_polygons()]
        area = [float(np.dot(p[:, 0], np.roll(p[:, 1], -1)) - np.dot(p[:, 1], np.roll(p[:, 0], -1))) for p in polys]
        if not polys:
            continue
        out.append({
            "index": k,
            "area_mm2": round(float(c.area()), 1),
            "outer": [p.round(3).tolist() for p, a in zip(polys, area) if a > 0],
            "holes": [p.round(3).tolist() for p, a in zip(polys, area) if a < 0],
        })
    return {"origin": fr.o.tolist(), "u": fr.u.tolist(), "v": fr.v.tolist(), "normal": fr.n.tolist(), "islands": out}


# ------------------------------------------------------------------ corte
def _split(piece, fr: Frame, kept, crumb: float) -> tuple[list, int]:
    """Divide uma peça pelo plano, religando as seções mantidas e as lascas minúsculas."""
    pos, neg = piece.split_by_plane(fr.n.tolist(), float(fr.n @ fr.o))
    above = [] if pos.is_empty() else pos.decompose()
    below = [] if neg.is_empty() else neg.decompose()
    if not above or not below:
        return [piece], 0
    nodes = above + below
    parent = list(range(len(nodes)))

    def find(i):
        while parent[i] != i:
            i = parent[i]
        return i

    sa = [fr.section(m, EPS) for m in above]
    sb = [fr.section(m, -EPS) for m in below]
    contact: dict[tuple[int, int], float] = {}
    for i, a in enumerate(sa):
        for j, b in enumerate(sb):
            c = a ^ b
            if c.is_empty() or c.area() < 1e-3:
                continue
            contact[(i, len(above) + j)] = c.area()
            if kept is not None and any((q ^ kept).area() > 0.5 * q.area() for q in _islands(c, 1e-3)):
                parent[find(i)] = find(len(above) + j)
    # lascas (o plano roçando um relevo) ficam com a peça vizinha de maior contato
    crumbs = 0
    for k, m in enumerate(nodes):
        if abs(m.volume()) >= crumb or find(k) != k or any(find(q) == k for q in range(len(nodes)) if q != k):
            continue
        near = sorted(((ar, i + j - k) for (i, j), ar in contact.items() if k in (i, j)), reverse=True)
        if near:
            parent[k] = find(near[0][1])
            crumbs += 1
    groups: dict[int, list] = {}
    for k, m in enumerate(nodes):
        groups.setdefault(find(k), []).append(m)
    return [g[0] if len(g) == 1 else m3d.Manifold.batch_boolean(g, m3d.OpType.Add) for g in groups.values()], crumbs


# ------------------------------------------------------------------ encaixes
def _prism(kind: str, half: float, depth: float, grow: float = 0.0, root: float = 0.0):
    """Pino em coordenadas locais, base em z=0 e ponta em +z. `grow` engorda tudo (folga/parede)."""
    h, top = half + grow, half * TOP_SCALE[kind] + grow
    cs = m3d.CrossSection.circle(h, 64) if kind == "cone" else m3d.CrossSection.square((2 * h, 2 * h), center=True)
    body = cs.extrude(depth + grow, scale_top=(top / h, top / h))
    if root > 0:  # atravessa a face do corte, para a união/subtração não depender de faces coincidentes
        body = body + cs.extrude(root + 0.01).translate((0, 0, -root))
    return body


def _pick_points(margin, lo, px, n: int, sep: float) -> list[np.ndarray] | None:
    """`margin` > 0 onde o encaixe cabe; n=1 pega o ponto com mais sobra, n>1 espalha pela seção."""
    ys, xs = np.nonzero(margin > px)
    if not len(xs):
        return None
    cand = np.stack([xs, ys], 1) * px + lo - px
    d = margin[ys, xs]
    if n == 1:
        return [cand[int(np.argmax(d))]]
    # começa no extremo mais distante do centro e vai afastando os demais
    pts = [cand[int(np.argmax(((cand - cand.mean(0)) ** 2).sum(1)))]]
    while len(pts) < n:
        far = np.min([((cand - p) ** 2).sum(1) for p in pts], axis=0)
        k = int(np.argmax(far))
        if far[k] < sep**2:
            return None
        pts.append(cand[k])
    return pts


def _inside(probe, solid, tol: float = 0.01) -> bool:
    return (probe ^ solid).volume() >= (1 - tol) * probe.volume()


def _connect(island, spec: CutSpec, fr: Frame, male, female, up: bool):
    """Coloca os encaixes numa seção. Devolve (male, female, info) ou None se não couber."""
    base, grid = _distance_map(island)
    lo, px = grid[:2]
    rmax = float(base.max())
    diag = 1.0 if spec.connector == "cone" else math.sqrt(2)
    c = spec.clearance_mm
    side0 = spec.size_mm or min(16.0, max(MIN_SIDE, 2 * 0.62 * (rmax - WALLS[0] - c) / diag))
    sgn = 1 if up else -1
    flip = None if up else np.array([[1, 0, 0, 0], [0, -1, 0, 0], [0, 0, -1, 0]], float)
    male_l, female_l = fr.local(male), fr.local(female)
    maps: dict[float, np.ndarray | None] = {}

    def usable(depth: float):
        """Região da seção que continua maciça até a ponta do furo (e na raiz do pino)."""
        key = round(depth, 1)
        if key not in maps:
            reg = island ^ male_l.slice(-sgn * 1.0)
            for z in (key / 2, key):
                reg = reg ^ female_l.slice(sgn * z)
            maps[key] = None if reg.is_empty() or reg.area() < 1 else _distance_map(reg, grid)[0]
        return maps[key]

    def place(m, p):
        if flip is not None:
            m = m.transform(flip)
        return fr.world(m.translate((float(p[0]), float(p[1]), 0)))

    kind = spec.connector
    back = _prism("cube", 1, 1) if kind != "cone" else m3d.Manifold.cylinder(1, 1, 1, 64)  # raiz do pino
    for n in range(spec.count, 0, -1):
        for wall in WALLS:
            side = side0
            while side >= min(MIN_SIDE, side0) - 1e-6:
                half = side / 2
                auto = min(12.0, max(4.0, side))
                d0 = spec.depth_mm or auto
                for depth in (d0, d0 * 0.75, d0 * 0.62, d0 * 0.5, min(auto, d0 * 0.35)):
                    if depth < min(MIN_DEPTH, d0):
                        break
                    dm = usable(depth)
                    if dm is None:
                        continue
                    grow = c + wall
                    margin = np.minimum(base - half * diag - grow, dm - half * diag * TOP_SCALE[kind] - grow)
                    pts = _pick_points(margin, lo, px, n, 2 * half * diag + c + grow)
                    if not pts:
                        continue
                    probe = _prism(kind, half, depth, c + wall).translate((0, 0, 0.05))
                    root = back.scale((half, half, 0.95)).translate((0, 0, -1.0))
                    if not all(_inside(place(probe, p), female) and _inside(place(root, p), male, 0.05) for p in pts):
                        continue
                    for p in pts:
                        male = male + place(_prism(kind, half, depth, 0, 0.8), p)
                        female = female - place(_prism(kind, half, depth, c, 0.8), p)
                    return male, female, {"count": n, "size_mm": round(side, 1), "depth_mm": round(depth, 1)}
                side *= 0.88
    return None


# ------------------------------------------------------------------ orientação para imprimir
def _bottom_area(mesh: trimesh.Trimesh) -> float:
    z0 = mesh.bounds[0][2]
    low = (mesh.triangles[:, :, 2] < z0 + 0.05).all(axis=1)
    return float(mesh.area_faces[low].sum())


def _for_printing(mesh: trimesh.Trimesh, faces: list[tuple[np.ndarray, float]]) -> tuple[trimesh.Trimesh, bool]:
    """Apoia a peça na maior face de corte livre (sem pino) quando isso dá bem mais mesa que a base atual."""
    best, score = mesh.copy(), 1.5 * _bottom_area(mesh)
    turned = False
    for normal, _ in faces:
        m = mesh.copy()
        m.apply_transform(trimesh.geometry.align_vectors(normal, [0, 0, -1]))
        a = _bottom_area(m)
        if a > score:
            best, score, turned = m, a, not np.allclose(normal, [0, 0, -1], atol=1e-3)
    b = best.bounds
    best.apply_translation([-(b[0][0] + b[1][0]) / 2, -(b[0][1] + b[1][1]) / 2, -b[0][2]])
    return best, turned


@dataclass
class CutPiece:
    mesh: trimesh.Trimesh  # na posição do modelo montado
    print_mesh: trimesh.Trimesh  # apoiada na mesa
    reoriented: bool


def apply_cuts(man, specs: list[CutSpec]) -> tuple[list[CutPiece], list[dict], list[str]]:
    """Aplica os planos e depois os encaixes. Devolve (peças de baixo para cima, info por corte, avisos)."""
    crumb = CRUMB_FRAC * man.volume()
    pieces, frames, warnings = [man], [], []
    info: list[dict] = []
    for k, spec in enumerate(specs, 1):
        fr, isl = sections(man, spec)
        frames.append(fr)
        kept = None
        ids = [i for i in spec.keep if i < len(isl)]
        if not isl:
            warnings.append(f"Corte {k}: o plano não atravessa o modelo.")
        elif len(ids) == len(isl):
            warnings.append(f"Corte {k}: todas as seções estão marcadas para manter, nada foi cortado.")
        if ids:
            kept = m3d.CrossSection.batch_boolean([isl[i] for i in ids], m3d.OpType.Add)
        new, crumbs = [], 0
        for p in pieces:
            got, c = _split(p, fr, kept, crumb)
            new += got
            crumbs += c
        if len(new) == len(pieces) and isl and len(ids) < len(isl):
            warnings.append(f"Corte {k}: as partes continuam ligadas fora das seções cortadas, então nada se soltou.")
        pieces = new
        info.append({"connectors": [], "crumbs": crumbs})

    if len(pieces) < 2:
        raise ValueError("Os cortes não separaram o modelo. " + " ".join(warnings))

    free_faces: list[list[tuple[np.ndarray, float]]] = [[] for _ in pieces]
    for k, (spec, fr) in enumerate(zip(specs, frames), 1):
        sa = [fr.section(p, EPS) for p in pieces]
        sb = [fr.section(p, -EPS) for p in pieces]
        failed = 0
        for a in range(len(pieces)):
            for b in range(len(pieces)):
                if a == b or sa[a].is_empty() or sb[b].is_empty():
                    continue
                for isl in _islands(sa[a] ^ sb[b], 1.0):
                    male, female = (a, b) if spec.swap else (b, a)
                    got = None
                    if spec.connector != "none":
                        got = _connect(isl, spec, fr, pieces[male], pieces[female], up=not spec.swap)
                        if got:
                            pieces[male], pieces[female] = got[0], got[1]
                            info[k - 1]["connectors"].append(got[2])
                            wanted = spec.size_mm and got[2]["size_mm"] < spec.size_mm - 0.05
                            if wanted or got[2]["count"] < spec.count or (spec.depth_mm and got[2]["depth_mm"] < spec.depth_mm - 0.05):
                                warnings.append(
                                    f"Corte {k}: o encaixe pedido não cabia em uma seção de {isl.area():.0f} mm²; "
                                    f"ficou {got[2]['count']}× {got[2]['size_mm']} mm com {got[2]['depth_mm']} mm de profundidade.")
                        else:
                            failed += 1
                    out_a, out_b = -fr.n, fr.n  # para fora de cada peça
                    if not (got and male == a):
                        free_faces[a].append((out_a, isl.area()))
                    if not (got and male == b):
                        free_faces[b].append((out_b, isl.area()))
        if failed:
            warnings.append(f"Corte {k}: {failed} seção(ões) sem encaixe, por serem finas demais (pino mínimo de {MIN_SIDE:.0f} mm). Cole direto.")

    out = []
    order = sorted(range(len(pieces)), key=lambda i: _bounds(pieces[i]).mean(0)[2])
    for i in order:
        mesh = _from_manifold(pieces[i])
        pm, turned = _for_printing(mesh, free_faces[i])
        out.append(CutPiece(mesh, pm, turned))
    return out, info, warnings


def load_manifold(mesh: trimesh.Trimesh):
    return _to_manifold(mesh)
