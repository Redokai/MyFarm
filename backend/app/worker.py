"""Fila com um único worker de GPU (evita estourar a VRAM).

Na fase web, troque por Redis/RQ mantendo `process_job` como a tarefa.
"""
from __future__ import annotations

import queue
import threading
import time
import traceback
from pathlib import Path

import trimesh
from PIL import Image
from sqlmodel import Session

from .ai.hunyuan import GenParams, get_generator
from .config import settings
from .mesh.process import MeshOptions, prepare_for_print
from .models import Job, engine

_q: "queue.Queue[str]" = queue.Queue()
_thread: threading.Thread | None = None
_cancel: set[str] = set()


class JobCancelled(Exception):
    pass


def request_cancel(job_id: str) -> None:
    """Pede para parar o job; a geração para no próximo passo da IA (poucos segundos)."""
    _cancel.add(job_id)


def job_dir(job_id: str) -> Path:
    d = settings.data_dir / "jobs" / job_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _update(job_id: str, **fields) -> None:
    with Session(engine) as s:
        job = s.get(Job, job_id)
        if not job:
            return
        for k, v in fields.items():
            setattr(job, k, v)
        s.add(job)
        s.commit()


def mesh_options(params: dict) -> MeshOptions:
    return MeshOptions(
        target_height_mm=float(params.get("height_mm", 80)),
        max_faces=int(params.get("max_faces", 200_000)),
        flat_base_mm=float(params.get("flat_base_mm", 0)),
        keep_largest_only=bool(params.get("keep_largest_only", True)),
        target_size_mm=tuple(float(v) for v in params["size_mm"]) if params.get("size_mm") else None,
    )


def build_variant(job_id: str, index: int, raw: trimesh.Trimesh, params: dict, seed: int | None, ai_y_up: bool) -> dict:
    d = job_dir(job_id)
    raw_path = d / f"raw_{index}.ply"
    if not raw_path.exists():
        raw.export(raw_path)
    mesh, st = prepare_for_print(raw, mesh_options(params), ai_y_up=ai_y_up)
    stl_path = d / f"variant_{index}.stl"
    mesh.export(stl_path)
    return {"index": index, "seed": seed, "stl": stl_path.name, "raw": raw_path.name, "ai_y_up": ai_y_up, "stats": st.dict()}


def process_job(job_id: str) -> None:
    with Session(engine) as s:
        job = s.get(Job, job_id)
        params = dict(job.params)
    d = job_dir(job_id)
    _update(job_id, status="running", progress=0.01, message="Iniciando")

    last = [0.0, 0.0]  # progresso e hora da última gravação

    def progress(p: float, msg: str):
        if job_id in _cancel:
            raise JobCancelled()
        # limita gravações no banco (a cada +2% ou 1 s)
        if p - last[0] >= 0.02 or p >= 1 or time.time() - last[1] >= 1:
            last[0], last[1] = p, time.time()
            _update(job_id, progress=round(min(p, 0.97), 3), message=msg)

    gp = GenParams(
        model=params.get("model", "2mini"),
        steps=int(params.get("steps", 30)),
        guidance_scale=float(params.get("guidance_scale", 5.0)),
        octree_resolution=int(params.get("octree_resolution", 380)),
        seed=int(params.get("seed", 1234)),
        num_variations=int(params.get("num_variations", 1)),
        remove_background=bool(params.get("remove_background", True)),
    )
    if (d / "cutout.png").exists():
        # objeto já isolado pelo usuário (SAM 2): não roda a remoção de fundo automática
        img = Image.open(d / "cutout.png")
        gp.remove_background = False
    else:
        img = Image.open(d / "input.png")
    views = {}
    for name in params.get("views") or []:
        f = d / f"view_{name}.png"
        if f.exists():
            views[name] = Image.open(f)
    res = get_generator().generate(img, gp, progress, views=views or None)
    if job_id in _cancel:
        raise JobCancelled()
    res.image_rgba.save(d / "input_nobg.png")

    _update(job_id, progress=0.97, message="Limpando malha e gerando STL")
    variants = [build_variant(job_id, i, m, params, seed, ai_y_up=True) for i, (m, seed) in enumerate(zip(res.meshes, res.seeds))]
    _update(
        job_id,
        status="done",
        progress=1.0,
        message="Pronto",
        variants=variants,
        gen_seconds=round(res.seconds, 1),
        peak_vram_gb=round(res.peak_vram_gb, 2),
    )


def _loop() -> None:
    while True:
        job_id = _q.get()
        t0 = time.time()
        try:
            if job_id in _cancel:
                raise JobCancelled()
            process_job(job_id)
        except JobCancelled:
            # volta a rascunho (mantém seleção e vistas) e libera a VRAM
            _update(job_id, status="draft", progress=0, message="Cancelado", error="")
            gen = get_generator()
            with gen._lock:
                gen.unload()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            _update(job_id, status="error", error=f"{type(e).__name__}: {e}", message="Falhou")
        finally:
            _cancel.discard(job_id)
            print(f"[worker] job {job_id} em {time.time() - t0:.1f}s")
            _q.task_done()


def start_worker() -> None:
    global _thread
    if _thread is None:
        _thread = threading.Thread(target=_loop, daemon=True, name="gpu-worker")
        _thread.start()


def enqueue(job_id: str) -> None:
    _q.put(job_id)


def queue_size() -> int:
    return _q.qsize()
