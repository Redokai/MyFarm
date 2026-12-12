"""Limpeza da malha gerada pela IA e preparo para impressão (STL em mm, Z para cima)."""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import trimesh


@dataclass
class MeshOptions:
    target_height_mm: float = 80.0  # a foto não tem escala: o usuário informa
    max_faces: int = 200_000
    flat_base_mm: float = 0.0  # >0 corta a base para ficar plana (melhor adesão)
    keep_largest_only: bool = True
    # dimensões finais X, Y, Z em mm; se definido, tem prioridade sobre target_height_mm
    # (permite escala não proporcional, ex.: só alargar no eixo X)
    target_size_mm: tuple[float, float, float] | None = None


@dataclass
class MeshStats:
    vertices: int
    faces: int
    watertight: bool
    volume_cm3: float
    area_cm2: float
    size_mm: tuple[float, float, float]
    bodies: int

    def dict(self):
        return asdict(self)


def _y_up_to_z_up(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    # Hunyuan3D gera Y para cima; fatiadores usam Z para cima.
    mesh.apply_transform(trimesh.transformations.rotation_matrix(np.pi / 2, [1, 0, 0]))
    return mesh


def _repair(mesh: trimesh.Trimesh, keep_largest_only: bool) -> trimesh.Trimesh:
    mesh.merge_vertices()
    mesh.update_faces(mesh.nondegenerate_faces())
    mesh.update_faces(mesh.unique_faces())
    mesh.remove_unreferenced_vertices()

    if keep_largest_only:
        parts = mesh.split(only_watertight=False)
        if len(parts) > 1:
            # remove "flutuantes": fica com componentes que tenham ≥ 2% da maior área
            parts = sorted(parts, key=lambda m: m.area, reverse=True)
            biggest = parts[0].area
            mesh = trimesh.util.concatenate([p for p in parts if p.area >= 0.02 * biggest])

    trimesh.repair.fix_normals(mesh)
    trimesh.repair.fill_holes(mesh)
    if not mesh.is_watertight:
        mesh = _pymeshlab_repair(mesh)
    if mesh.volume < 0:
        mesh.invert()
    return mesh


def _pymeshlab_repair(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    try:
        import pymeshlab
    except ImportError:
        return mesh
    ms = pymeshlab.MeshSet()
    ms.add_mesh(pymeshlab.Mesh(mesh.vertices, mesh.faces))
    for f in (
        "meshing_remove_duplicate_vertices",
        "meshing_remove_duplicate_faces",
        "meshing_repair_non_manifold_edges",
        "meshing_repair_non_manifold_vertices",
    ):
        try:
            ms.apply_filter(f)
        except Exception:
            pass
    try:
        ms.apply_filter("meshing_close_holes", maxholesize=1000)
    except Exception:
        pass
    m = ms.current_mesh()
    out = trimesh.Trimesh(m.vertex_matrix(), m.face_matrix(), process=True)
    trimesh.repair.fix_normals(out)
    return out


def _decimate(mesh: trimesh.Trimesh, max_faces: int) -> trimesh.Trimesh:
    if len(mesh.faces) <= max_faces:
        return mesh
    try:
        import pymeshlab

        ms = pymeshlab.MeshSet()
        ms.add_mesh(pymeshlab.Mesh(mesh.vertices, mesh.faces))
        ms.apply_filter(
            "meshing_decimation_quadric_edge_collapse",
            targetfacenum=max_faces,
            preservenormal=True,
            preservetopology=True,
            qualitythr=0.5,
        )
        m = ms.current_mesh()
        return trimesh.Trimesh(m.vertex_matrix(), m.face_matrix(), process=True)
    except Exception:
        return mesh


def _flat_base(mesh: trimesh.Trimesh, cut_mm: float) -> trimesh.Trimesh:
    if cut_mm <= 0:
        return mesh
    z0 = mesh.bounds[0][2] + cut_mm
    try:
        cut = trimesh.intersections.slice_mesh_plane(mesh, [0, 0, 1], [0, 0, z0], cap=True)
        if cut is not None and len(cut.faces):
            return cut
    except Exception:
        pass
    return mesh


def scale_to_height(mesh: trimesh.Trimesh, height_mm: float) -> trimesh.Trimesh:
    h = mesh.extents[2]
    if h > 0:
        mesh.apply_scale(height_mm / h)
    return place_on_bed(mesh)


def scale_to_size(mesh: trimesh.Trimesh, size_mm: tuple[float, float, float]) -> trimesh.Trimesh:
    """Escala cada eixo de forma independente para chegar exatamente em X × Y × Z mm."""
    ext = mesh.extents
    factors = [float(t) / e if e > 0 and t and t > 0 else 1.0 for t, e in zip(size_mm, ext)]
    mesh.apply_transform(np.diag([*factors, 1.0]))
    return place_on_bed(mesh)


def _fit(mesh: trimesh.Trimesh, opt: "MeshOptions") -> trimesh.Trimesh:
    if opt.target_size_mm and all(v and v > 0 for v in opt.target_size_mm):
        return scale_to_size(mesh, opt.target_size_mm)
    return scale_to_height(mesh, opt.target_height_mm)


def place_on_bed(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    b = mesh.bounds
    center_xy = (b[0][:2] + b[1][:2]) / 2
    mesh.apply_translation([-center_xy[0], -center_xy[1], -b[0][2]])
    return mesh


def stats(mesh: trimesh.Trimesh) -> MeshStats:
    vol = abs(mesh.volume) / 1000 if mesh.is_volume or mesh.is_watertight else float(mesh.convex_hull.volume) / 1000
    ext = mesh.extents
    return MeshStats(
        vertices=len(mesh.vertices),
        faces=len(mesh.faces),
        watertight=bool(mesh.is_watertight),
        volume_cm3=round(float(vol), 3),
        area_cm2=round(float(mesh.area) / 100, 3),
        size_mm=(round(float(ext[0]), 2), round(float(ext[1]), 2), round(float(ext[2]), 2)),
        bodies=len(mesh.split(only_watertight=False)),
    )


def prepare_for_print(raw: trimesh.Trimesh, opt: MeshOptions, ai_y_up: bool = True) -> tuple[trimesh.Trimesh, MeshStats]:
    mesh = raw.copy()
    if ai_y_up:
        mesh = _y_up_to_z_up(mesh)
    mesh = _repair(mesh, opt.keep_largest_only)
    mesh = _decimate(mesh, opt.max_faces)
    # escala antes do corte da base, para o corte ser em mm reais
    mesh = _fit(mesh, opt)
    if opt.flat_base_mm > 0:
        mesh = _flat_base(mesh, opt.flat_base_mm)
        mesh = _fit(mesh, opt)
    return mesh, stats(mesh)
