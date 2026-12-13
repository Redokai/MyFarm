"""Estado e arquivos dos cortes planos de uma variação.

variant["cut"] = {
  specs     [CutSpec] (posição relativa: continua valendo se o modelo for redimensionado)
  parts     [{slot, stl, print_stl, hex, reoriented, stats}] peças na posição montada e já apoiadas na mesa
  info      [{connectors: [{count, size_mm, depth_mm}], crumbs}] por corte
  warnings, zip, stamp
}
Sem "parts" quando o modelo mudou e os cortes precisam ser aplicados de novo.
"""
from __future__ import annotations

import time
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

import trimesh

from .mesh import color as C
from .mesh import cut as K
from .mesh.process import stats

MAX_CUTS = 6
HEX = ["#D9822B", "#3B82C4", "#4CAF6E", "#C4569B", "#E0B93B", "#7A6BD1", "#4DB6AC", "#B5543C"]


@lru_cache(maxsize=2)
def _solid(path: str, mtime: int):
    return K.load_manifold(trimesh.load(path, force="mesh"))


def _load(d: Path, variant: dict):
    f = d / variant["stl"]
    return _solid(str(f), f.stat().st_mtime_ns)


def parse(items) -> list[K.CutSpec]:
    if not isinstance(items, list) or not items:
        raise ValueError("Adicione pelo menos um corte")
    if len(items) > MAX_CUTS:
        raise ValueError(f"No máximo {MAX_CUTS} cortes")
    return [K.CutSpec.parse(c) for c in items]


def preview(d: Path, variant: dict, items) -> dict:
    man = _load(d, variant)
    return {"cuts": [K.preview(man, s) for s in parse(items)]}


def clear_files(d: Path, i: int) -> None:
    for pat in (f"variant_{i}_corte_*.stl", f"variant_{i}_cortes.zip"):
        for f in d.glob(pat):
            f.unlink(missing_ok=True)


def apply(d: Path, i: int, variant: dict, items) -> dict:
    specs = parse(items)
    pieces, info, warnings = K.apply_cuts(_load(d, variant), specs)
    clear_files(d, i)
    parts, files = [], []
    for k, p in enumerate(pieces):
        name, pname = f"variant_{i}_corte_{k + 1}.stl", f"variant_{i}_corte_{k + 1}_impressao.stl"
        p.mesh.export(d / name)
        p.print_mesh.export(d / pname)
        parts.append({"slot": k, "stl": name, "print_stl": pname, "hex": HEX[k % len(HEX)], "reoriented": p.reoriented,
                      "stats": stats(p.print_mesh).dict()})
        files.append((f"peca_{k + 1}.stl", d / pname))
    zname = f"variant_{i}_cortes.zip"
    (d / zname).write_bytes(C.parts_zip(files))
    return {"specs": [asdict(s) for s in specs], "parts": parts, "info": info, "warnings": warnings, "zip": zname, "stamp": int(time.time() * 1000)}


def after_reprocess(d: Path, i: int, old_variant: dict) -> dict | None:
    """O modelo mudou de tamanho: guarda a posição dos cortes, descarta as peças antigas."""
    clear_files(d, i)
    specs = (old_variant.get("cut") or {}).get("specs")
    return {"specs": specs} if specs else None
