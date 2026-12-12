"""Estado de cores de uma variação: regiões, paleta (até 4 filamentos), 3MF pintado e peças separadas.

Fica em variant["color"]:
  params        parâmetros da segmentação
  n_regions     nº de regiões; rótulos por face em regions_<i>.npy (+ .bin uint16 para o navegador)
  palette       [{hex, material_id}] — índice = slot = filamento (T0..T3)
  region_slots  slot de cada região
  painted_3mf   3MF com pintura por triângulo (modo multicolor)
  parts         [{slot, stl, stats}] (modo peças para colar) + parts_zip
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import trimesh

from .mesh import color as C
from .mesh.process import stats

DEFAULT_PALETTE = ["#F2F2F2", "#E0457B", "#1F1F1F", "#F5B700"]


def _paths(d: Path, i: int) -> dict[str, Path]:
    return {
        "labels": d / f"regions_{i}.npy",
        "bin": d / f"regions_{i}.bin",
        "slots": d / f"slots_{i}.npy",
        "3mf": d / f"variant_{i}_cores.3mf",
        "zip": d / f"variant_{i}_pecas.zip",
    }


def _save_labels(p: dict[str, Path], labels: np.ndarray) -> None:
    np.save(p["labels"], labels)
    labels.astype("<u2").tofile(p["bin"])


def compute_regions(d: Path, i: int, variant: dict, params: dict) -> dict:
    mesh = trimesh.load(d / variant["stl"], force="mesh")
    p = _paths(d, i)
    old = variant.get("color") or {}
    prm = {
        "max_regions": int(params.get("max_regions", old.get("params", {}).get("max_regions", 8))),
        "min_area_pct": float(params.get("min_area_pct", old.get("params", {}).get("min_area_pct", 1.0))),
        "scale_pct": float(params.get("scale_pct", old.get("params", {}).get("scale_pct", 3.0))),
    }
    reg = C.segment_regions(mesh, **prm)
    _save_labels(p, reg.labels)
    if p["slots"].exists():  # mantém a pintura anterior: cada nova região herda a cor majoritária
        slots_face = np.load(p["slots"])
        if len(slots_face) == len(mesh.faces):
            region_slots = C.region_majority(reg.labels, slots_face, reg.count, mesh.area_faces)
        else:
            region_slots = [0] * reg.count
    else:
        region_slots = [0] * reg.count
    palette = old.get("palette") or [{"hex": DEFAULT_PALETTE[0], "material_id": None}]
    state = {
        "params": prm,
        "n_regions": reg.count,
        "region_area_pct": [round(float(a) * 100 / float(reg.areas.sum()), 2) for a in reg.areas],
        "regions_bin": p["bin"].name,
        "palette": palette,
        "region_slots": region_slots,
    }
    return _apply_colors(d, i, variant, mesh, state, reg.labels)


def set_colors(d: Path, i: int, variant: dict, palette: list[dict], region_slots: list[int]) -> dict:
    state = dict(variant.get("color") or {})
    if not state.get("n_regions"):
        raise ValueError("Detecte as regiões primeiro")
    palette = palette[: C.MAX_COLORS] or [{"hex": DEFAULT_PALETTE[0], "material_id": None}]
    if len(region_slots) != state["n_regions"]:
        raise ValueError("Quantidade de regiões não confere")
    state["palette"] = palette
    state["region_slots"] = [min(max(int(s), 0), len(palette) - 1) for s in region_slots]
    mesh = trimesh.load(d / variant["stl"], force="mesh")
    labels = np.load(_paths(d, i)["labels"])
    return _apply_colors(d, i, variant, mesh, state, labels)


def _apply_colors(d: Path, i: int, variant: dict, mesh: trimesh.Trimesh, state: dict, labels: np.ndarray) -> dict:
    p = _paths(d, i)
    slots_face = C.face_slots_from_regions(labels, state["region_slots"])
    np.save(p["slots"], slots_face)
    used = sorted({int(s) for s in state["region_slots"]})
    state["used_slots"] = used
    area = mesh.area_faces
    state["slot_area_pct"] = [round(float(area[slots_face == s].sum() * 100 / area.sum()), 2) for s in range(len(state["palette"]))]
    C.export_painted_3mf(mesh, slots_face, p["3mf"], [c["hex"] for c in state["palette"]])
    state["painted_3mf"] = p["3mf"].name
    # peças ficam desatualizadas quando a pintura muda
    state.pop("parts", None)
    state.pop("parts_zip", None)
    for f in d.glob(f"variant_{i}_parte_*.stl"):
        f.unlink(missing_ok=True)
    p["zip"].unlink(missing_ok=True)
    return state


def split_parts(d: Path, i: int, variant: dict, resolution: int = 160) -> dict:
    state = dict(variant.get("color") or {})
    p = _paths(d, i)
    if not p["slots"].exists():
        raise ValueError("Pinte as regiões primeiro")
    mesh = trimesh.load(d / variant["stl"], force="mesh")
    slots_face = np.load(p["slots"])
    parts = C.split_by_color(mesh, slots_face, resolution=resolution)
    out, files = [], []
    for part in sorted(parts, key=lambda x: x.slot):
        name = f"variant_{i}_parte_{part.slot + 1}.stl"
        part.mesh.export(d / name)
        hexc = state["palette"][part.slot]["hex"] if part.slot < len(state.get("palette", [])) else "#cccccc"
        out.append({"slot": part.slot, "stl": name, "hex": hexc, "stats": stats(part.mesh).dict()})
        files.append((f"parte_{part.slot + 1}_{hexc.lstrip('#')}.stl", d / name))
    p["zip"].write_bytes(C.parts_zip(files))
    state["parts"] = out
    state["parts_zip"] = p["zip"].name
    state["parts_resolution"] = resolution
    return state


def after_reprocess(d: Path, i: int, old_mesh: trimesh.Trimesh | None, old_variant: dict, new_variant: dict) -> dict | None:
    """Reescala/base plana mudou a malha: leva a pintura junto (centróide normalizado) e refaz regiões/3MF."""
    state = old_variant.get("color")
    p = _paths(d, i)
    if not state or old_mesh is None or not p["slots"].exists():
        return None
    old_slots = np.load(p["slots"])
    if len(old_slots) != len(old_mesh.faces):
        return None
    new_mesh = trimesh.load(d / new_variant["stl"], force="mesh")
    np.save(p["slots"], C.transfer_face_slots(old_mesh, old_slots, new_mesh))
    had_parts = bool(state.get("parts"))
    tmp = dict(new_variant, color=state)
    new_state = compute_regions(d, i, tmp, state.get("params", {}))
    if had_parts:
        new_state = split_parts(d, i, dict(new_variant, color=new_state), state.get("parts_resolution", 160))
    return new_state
