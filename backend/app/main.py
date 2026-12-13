from __future__ import annotations

import io
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import trimesh
from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from sqlmodel import Session, select

from .config import AI_MODELS, MV_MODELS, ROOT, VIEW_NAMES, settings
from .models import Job, Material, QuoteRecord, engine, get_setting, init_db, set_setting
from .pricing import PriceInputs, Rates, compute_quote
from . import colorsvc, cutsvc
from .slicer import orca
from .worker import build_variant, enqueue, job_dir, queue_size, start_worker

_slice_lock = threading.Lock()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    # jobs interrompidos por reinício voltam para a fila
    with Session(engine) as s:
        for j in s.exec(select(Job).where(Job.status.in_(["queued", "running"]))).all():
            j.status, j.progress, j.message = "queued", 0, "Reenfileirado após reinício"
            s.add(j)
            enqueue(j.id)
        s.commit()
    start_worker()
    yield


app = FastAPI(title="print3d-quote", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])


def _job(s: Session, job_id: str) -> Job:
    job = s.get(Job, job_id)
    if not job:
        raise HTTPException(404, "Job não encontrado")
    return job


# ------------------------------------------------------------------ info
@app.get("/api/health")
def health():
    from .ai import views as _views

    info = {"mock_ai": settings.mock_ai, "queue": queue_size(), "models": list(AI_MODELS), "orca": settings.orca_exe.exists(),
            "views_ai": _views.available()}
    try:
        import torch

        if torch.cuda.is_available():
            info["gpu"] = torch.cuda.get_device_name(0)
            info["vram_gb"] = round(torch.cuda.get_device_properties(0).total_memory / 1024**3, 1)
    except Exception as e:  # noqa: BLE001
        info["gpu_error"] = str(e)
    return info


# ------------------------------------------------------------------ jobs
@app.post("/api/jobs")
async def create_job(
    image: UploadFile = File(...),
    params: str = Form("{}"),
    customer: str = Form(""),
    notes: str = Form(""),
):
    p = json.loads(params or "{}")
    if p.get("model", "2mini") not in AI_MODELS:
        raise HTTPException(400, "Modelo inválido")
    raw = await image.read()
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:
        raise HTTPException(400, "Imagem inválida")
    job = Job(params=p, customer=customer, notes=notes, image_name=image.filename or "imagem")
    with Session(engine) as s:
        s.add(job)
        s.commit()
        s.refresh(job)
    img.convert("RGBA").save(job_dir(job.id) / "input.png")
    enqueue(job.id)
    return job


@app.post("/api/jobs/draft")
async def create_draft(
    image: UploadFile = File(...),
    params: str = Form("{}"),
    customer: str = Form(""),
    notes: str = Form(""),
):
    """Cria o pedido sem gerar ainda: primeiro o usuário seleciona o objeto na foto."""
    p = json.loads(params or "{}")
    if p.get("model", "2mini") not in AI_MODELS:
        raise HTTPException(400, "Modelo inválido")
    raw = await image.read()
    try:
        img = Image.open(io.BytesIO(raw))
        img = ImageOps.exif_transpose(img)  # fotos de celular vêm giradas via EXIF
    except Exception:
        raise HTTPException(400, "Imagem inválida")
    job = Job(status="draft", params=p, customer=customer, notes=notes, image_name=image.filename or "imagem", message="Selecione o objeto")
    with Session(engine) as s:
        s.add(job)
        s.commit()
        s.refresh(job)
    img.convert("RGB").save(job_dir(job.id) / "input.png")
    return job


# Parâmetros de geração que o usuário pode mudar: nome -> (tipo, mínimo, máximo, rótulo)
GEN_LIMITS = {
    "steps": (int, 1, 100, "Steps"),
    "guidance_scale": (float, 0, 20, "Guidance"),
    "octree_resolution": (int, 64, 512, "Octree res."),
    "num_variations": (int, 1, 6, "Variações"),
    "seed": (int, 0, 2**32 - 1, "Seed"),
    "height_mm": (float, 1, 2000, "Altura final (mm)"),
    "flat_base_mm": (float, 0, 50, "Base plana (mm)"),
}


def _gen_params(body: dict) -> dict:
    """Valida os parâmetros de geração enviados pela interface e ignora chaves desconhecidas."""
    out: dict = {}
    if "model" in body:
        if body["model"] not in AI_MODELS:
            raise HTTPException(400, "Modelo inválido")
        out["model"] = body["model"]
    for k, (typ, lo, hi, label) in GEN_LIMITS.items():
        if k not in body:
            continue
        try:
            v = typ(body[k])
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(400, f"{label}: valor inválido")
        if not lo <= v <= hi:
            raise HTTPException(400, f"{label} deve ficar entre {lo} e {hi}")
        out[k] = v
    return out


def _draft(s: Session, job_id: str) -> Job:
    job = _job(s, job_id)
    if job.status not in ("draft", "done", "error"):
        raise HTTPException(409, "Job em processamento")
    return job


@app.post("/api/jobs/{job_id}/detect")
def detect_object(job_id: str, body: dict = Body(...)):
    """Texto (PT ou EN) -> caixas candidatas. Já segmenta usando a melhor."""
    from .ai.segment import get_segmenter

    with Session(engine) as s:
        _draft(s, job_id)
    img = Image.open(job_dir(job_id) / "input.png")
    query, dets = get_segmenter().detect(img, body.get("text", ""), float(body.get("threshold", 0.25)))
    result = {"query": query, "detections": [d.__dict__ for d in dets]}
    if dets:
        result["selection"] = _apply_selection(job_id, img, [], dets[0].box)
    return result


@app.post("/api/jobs/{job_id}/segment")
def segment_object(job_id: str, body: dict = Body(...)):
    """body: points [[x, y, 1|0], ...], box [x0, y0, x1, y1] em pixels da imagem. Vazio limpa a seleção."""
    with Session(engine) as s:
        _draft(s, job_id)
    points = [tuple(p) for p in body.get("points") or []]
    box = body.get("box") or None
    if not points and not box:
        d = job_dir(job_id)
        for n in ("mask.png", "cutout.png", "overlay.png"):
            (d / n).unlink(missing_ok=True)
        _set_selection(job_id, None)
        return {"selection": None}
    img = Image.open(job_dir(job_id) / "input.png")
    return {"selection": _apply_selection(job_id, img, points, box)}


def _set_selection(job_id: str, sel: dict | None) -> None:
    with Session(engine) as s:
        job = s.get(Job, job_id)
        params = dict(job.params)
        if sel is None:
            params.pop("selection", None)
        else:
            params["selection"] = sel
        job.params = params
        s.add(job)
        s.commit()


def _apply_selection(job_id: str, img: Image.Image, points: list, box: list | None) -> dict:
    import time as _t

    import numpy as np

    from .ai.segment import cutout, get_segmenter, overlay

    try:
        mask = get_segmenter().segment(img, points, box)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not mask.any():
        raise HTTPException(422, "Nada foi selecionado; tente outro clique")
    d = job_dir(job_id)
    Image.fromarray((mask * 255).astype(np.uint8)).save(d / "mask.png")
    cutout(img, mask).save(d / "cutout.png")
    overlay(img, mask, points, box).save(d / "overlay.png")
    sel = {"points": [list(p) for p in points], "box": box, "area_pct": round(100 * float(mask.mean()), 2), "stamp": int(_t.time() * 1000)}
    _set_selection(job_id, sel)
    return sel


@app.post("/api/jobs/{job_id}/start")
def start_job(job_id: str, body: dict = Body(default={})):
    """Inicia a geração 3D de um rascunho. Sem seleção, usa a foto inteira com remoção de fundo automática."""
    with Session(engine) as s:
        job = _job(s, job_id)
        if job.status != "draft":
            raise HTTPException(409, "Este pedido já foi iniciado")
        params = {**job.params, **_gen_params(body)}
        use_views = bool(body.get("use_views", True))
        if job_id in _views_progress:
            raise HTTPException(409, "Aguarde a geração das vistas terminar")
        pending = _pending_views(job) if use_views else []
        if pending:
            raise HTTPException(409, f"Aceite ou rejeite as vistas geradas antes de gerar o 3D: {', '.join(pending)}")
        views = list(_views_of(job_id)) if use_views else []
        if views:
            params["views"] = views
            if params.get("model") not in MV_MODELS:
                params["model"] = "2mv-turbo" if "turbo" in str(params.get("model")) else "2mv"
        else:
            params.pop("views", None)
            if params.get("model") in MV_MODELS:
                params["model"] = "2.0-turbo" if "turbo" in params["model"] else "2.0"
        job.params, job.status, job.progress, job.message = params, "queued", 0, "Na fila"
        s.add(job)
        s.commit()
        s.refresh(job)
    enqueue(job_id)
    return job


@app.post("/api/jobs/stl")
async def create_stl_job(
    stl: UploadFile = File(...),
    height_mm: float = Form(0),
    customer: str = Form(""),
    notes: str = Form(""),
):
    """Orçar um STL que já existe (sem IA). height_mm=0 mantém a escala do arquivo."""
    data = await stl.read()
    try:
        mesh = trimesh.load(io.BytesIO(data), file_type=Path(stl.filename or "a.stl").suffix[1:] or "stl", force="mesh")
    except Exception:
        raise HTTPException(400, "Arquivo 3D inválido")
    params = {"height_mm": height_mm or float(mesh.extents[2]), "keep_largest_only": False}
    job = Job(kind="stl", params=params, customer=customer, notes=notes, image_name=stl.filename or "modelo.stl")
    with Session(engine) as s:
        s.add(job)
        s.commit()
        s.refresh(job)
        job.variants = [build_variant(job.id, 0, mesh, params, None, ai_y_up=False)]
        job.status, job.progress, job.message = "done", 1.0, "Pronto"
        s.add(job)
        s.commit()
        s.refresh(job)
        return job


@app.get("/api/jobs")
def list_jobs(limit: int = 50):
    with Session(engine) as s:
        return s.exec(select(Job).order_by(Job.created_at.desc()).limit(limit)).all()


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with Session(engine) as s:
        job = _job(s, job_id)
        quotes = s.exec(select(QuoteRecord).where(QuoteRecord.job_id == job_id).order_by(QuoteRecord.created_at.desc())).all()
        return {**job.model_dump(), "quotes": [q.model_dump() for q in quotes], "views": _views_of(job_id)}


def _views_of(job_id: str) -> dict[str, int]:
    """Vistas extras presentes: {nome: carimbo de tempo} (para invalidar cache no navegador)."""
    d = job_dir(job_id)
    return {n: int((d / f"view_{n}.png").stat().st_mtime * 1000) for n in VIEW_NAMES if (d / f"view_{n}.png").exists()}


# ------------------------------------------------------------------ vistas extras (multivista)
# params["views_meta"][nome] = {source: "ai"|"photo", status: "pending"|"accepted", prompt?, negative_prompt?, seed?}
# Vistas geradas por IA entram como "pending" e precisam de aceite humano antes da geração 3D.
def _set_view_meta(job_id: str, updates: dict[str, dict | None]) -> dict:
    with Session(engine) as s:
        job = s.get(Job, job_id)
        params = dict(job.params)
        meta = dict(params.get("views_meta") or {})
        for name, m in updates.items():
            if m is None:
                meta.pop(name, None)
            else:
                meta[name] = m
        params["views_meta"] = meta
        job.params = params
        s.add(job)
        s.commit()
        return meta


def _pending_views(job: Job) -> list[str]:
    meta = job.params.get("views_meta") or {}
    present = _views_of(job.id)
    return [n for n in present if (meta.get(n) or {}).get("status") == "pending"]


def _check_view(name: str) -> None:
    if name not in VIEW_NAMES:
        raise HTTPException(400, f"Vista deve ser uma de {', '.join(VIEW_NAMES)}")


@app.post("/api/jobs/{job_id}/views/{name}")
async def upload_view(job_id: str, name: str, image: UploadFile = File(...)):
    """Foto real de uma vista (lateral esquerda do personagem, costas, lateral direita)."""
    _check_view(name)
    with Session(engine) as s:
        _draft(s, job_id)
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(await image.read())))
    except Exception:
        raise HTTPException(400, "Imagem inválida")
    img.save(job_dir(job_id) / f"view_{name}.png")
    _set_view_meta(job_id, {name: {"source": "photo", "status": "accepted"}})
    return _views_of(job_id)


@app.delete("/api/jobs/{job_id}/views/{name}")
def delete_view(job_id: str, name: str):
    _check_view(name)
    (job_dir(job_id) / f"view_{name}.png").unlink(missing_ok=True)
    _set_view_meta(job_id, {name: None})
    return _views_of(job_id)


@app.post("/api/jobs/{job_id}/views/{name}/accept")
def accept_view(job_id: str, name: str):
    """Aceite humano de uma vista gerada por IA (rejeitar = DELETE ou gerar de novo com outro prompt)."""
    _check_view(name)
    with Session(engine) as s:
        job = _draft(s, job_id)
        meta = dict((job.params.get("views_meta") or {}).get(name) or {"source": "photo"})
    if name not in _views_of(job_id):
        raise HTTPException(404, "Vista não existe")
    meta["status"] = "accepted"
    _set_view_meta(job_id, {name: meta})
    return _views_of(job_id)


_views_progress: dict[str, dict] = {}
_views_cancel: set[str] = set()


class ViewsCancelled(Exception):
    pass


@app.get("/api/jobs/{job_id}/views-progress")
def views_progress(job_id: str):
    """Progresso da geração de vistas (para o loader). running=False quando não há geração em curso."""
    import time as _t

    p = _views_progress.get(job_id)
    if not p:
        return {"running": False}
    return {**{k: v for k, v in p.items() if k != "t0"}, "elapsed": round(_t.time() - p["t0"], 1),
            "cancelling": job_id in _views_cancel}


@app.post("/api/jobs/{job_id}/views-cancel")
def views_cancel(job_id: str):
    """Pede o cancelamento da geração de vistas; ela para no próximo passo de difusão (poucos segundos)."""
    if job_id not in _views_progress:
        return {"ok": True, "running": False}
    _views_cancel.add(job_id)
    return {"ok": True, "running": True}


@app.post("/api/jobs/{job_id}/generate-views")
def generate_views(job_id: str, body: dict = Body(default={})):
    """Gera as vistas por IA a partir do recorte da frente. body: views[], prompt, negative_prompt, seed, steps.

    O prompt corrige o que a frente não mostra (ex.: "sutiã cônico pontiagudo visto de perfil").
    """
    from .ai import views as V
    from .ai.hunyuan import get_generator

    if not V.available():
        raise HTTPException(501, "Gerador de vistas (MV-Adapter) não instalado em vendor/MV-Adapter")
    names = [n for n in body.get("views") or list(VIEW_NAMES)]
    for n in names:
        _check_view(n)
    with Session(engine) as s:
        _draft(s, job_id)
    d = job_dir(job_id)
    front = d / "cutout.png"
    if not front.exists():
        raise HTTPException(400, "Selecione o objeto na foto antes de gerar as vistas")
    vp = V.ViewParams(
        prompt=(body.get("prompt") or V.DEFAULT_PROMPT).strip(),
        negative_prompt=(body.get("negative_prompt") or V.DEFAULT_NEGATIVE).strip(),
        seed=int(body.get("seed", 42)),
        steps=int(body.get("steps", 40)),
    )
    gen = get_generator()
    import time as _t

    t0 = _t.time()

    def progress(stage: str, step: int, total: int) -> None:
        if job_id in _views_cancel:
            raise ViewsCancelled()
        _views_progress[job_id] = {"running": True, "stage": stage, "step": step, "total": total, "t0": t0, "views": names}

    if job_id in _views_progress:
        raise HTTPException(409, "Já há uma geração de vistas em andamento para este pedido")
    _views_progress[job_id] = {"running": True, "stage": "queue", "step": 0, "total": vp.steps, "t0": t0, "views": names}
    _views_cancel.discard(job_id)
    try:
        return _generate_views_locked(job_id, d, front, names, vp, V, gen, progress)
    except ViewsCancelled:
        return {"cancelled": True, "views": _views_of(job_id)}
    finally:
        _views_progress.pop(job_id, None)
        _views_cancel.discard(job_id)


def _generate_views_locked(job_id, d, front, names, vp, V, gen, progress):
    vg = V.get_view_generator()
    # a GPU é uma só: espera o job 3D em curso (dá para cancelar na espera) e depois tira o Hunyuan
    # e o segmentador da memória enquanto gera as vistas
    while not gen._lock.acquire(timeout=1):
        progress("queue", 0, vp.steps)
    try:
        progress("load", 0, vp.steps)
        gen.unload()
        from .ai.segment import get_segmenter

        get_segmenter().unload()
        try:
            out = vg.generate(Image.open(front), vp, progress)
        finally:
            vg.unload()
    finally:
        gen._lock.release()
    for n in names:
        out[n].save(d / f"view_{n}.png")
    out["grid"].save(d / "views_grid.png")
    info = {"source": "ai", "status": "pending", "prompt": vp.prompt, "negative_prompt": vp.negative_prompt, "seed": vp.seed}
    _set_view_meta(job_id, {n: dict(info) for n in names})
    return {"views": _views_of(job_id), "prompt": vp.prompt, "negative_prompt": vp.negative_prompt, "seed": vp.seed}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    """Cancela a geração 3D (na fila ou rodando). O pedido volta a rascunho."""
    from .worker import request_cancel

    with Session(engine) as s:
        job = _job(s, job_id)
        if job.status not in ("queued", "running"):
            raise HTTPException(409, "Este pedido não está gerando")
        request_cancel(job_id)
        job.message = "Cancelando…"
        s.add(job)
        s.commit()
    return {"ok": True}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    import shutil

    with Session(engine) as s:
        job = _job(s, job_id)
        if job.status == "running":
            raise HTTPException(409, "Job em execução")
        for q in s.exec(select(QuoteRecord).where(QuoteRecord.job_id == job_id)).all():
            s.delete(q)
        s.delete(job)
        s.commit()
    shutil.rmtree(settings.data_dir / "jobs" / job_id, ignore_errors=True)
    return {"ok": True}


@app.get("/api/jobs/{job_id}/files/{name}")
def job_file(job_id: str, name: str):
    p = (settings.data_dir / "jobs" / job_id / name).resolve()
    if p.parent != (settings.data_dir / "jobs" / job_id).resolve() or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=f"{job_id}_{name}")


@app.post("/api/jobs/{job_id}/variants/{index}/reprocess")
def reprocess(job_id: str, index: int, body: dict = Body(...)):
    """Reescala / refaz a limpeza a partir da malha bruta (sem rodar a IA de novo)."""
    with Session(engine) as s:
        job = _job(s, job_id)
        if index >= len(job.variants):
            raise HTTPException(404, "Variação inexistente")
        v = job.variants[index]
        params = {**job.params, **{k: body[k] for k in ("height_mm", "size_mm", "flat_base_mm", "max_faces", "keep_largest_only") if k in body}}
        if "size_mm" in body:
            size = body["size_mm"]
            if size is not None and (len(size) != 3 or any(float(v) <= 0 or float(v) > 2000 for v in size)):
                raise HTTPException(400, "Dimensões inválidas (X, Y, Z em mm, entre 0 e 2000)")
            if size:
                params["height_mm"] = float(size[2])
        elif "height_mm" in body:
            params.pop("size_mm", None)  # só altura: volta à escala proporcional
        raw = trimesh.load(job_dir(job_id) / v["raw"], force="mesh")
        old_mesh = trimesh.load(job_dir(job_id) / v["stl"], force="mesh") if v.get("color") else None
        new_v = build_variant(job_id, index, raw, params, v.get("seed"), ai_y_up=v.get("ai_y_up", True))
        if old_mesh is not None:
            cs = colorsvc.after_reprocess(job_dir(job_id), index, old_mesh, v, new_v)
            if cs:
                new_v["color"] = cs
        cut = cutsvc.after_reprocess(job_dir(job_id), index, v)
        if cut:
            new_v["cut"] = cut
        variants = list(job.variants)
        variants[index] = new_v
        job.variants, job.params, job.selected = variants, params, index
        s.add(job)
        s.commit()
        s.refresh(job)
        return job


def _clone_job(job_id: str, params: dict, **fields) -> Job:
    """Novo pedido com a mesma foto, recorte e vistas. O pedido original não é alterado."""
    with Session(engine) as s:
        old = _job(s, job_id)
        job = Job(params=params, customer=old.customer, notes=old.notes, image_name=old.image_name, **fields)
        s.add(job)
        s.commit()
        s.refresh(job)
    for n in ("input.png", "mask.png", "cutout.png", "overlay.png", *(f"view_{v}.png" for v in VIEW_NAMES)):
        src = job_dir(job_id) / n
        if src.exists():
            (job_dir(job.id) / n).write_bytes(src.read_bytes())
    return job


@app.post("/api/jobs/{job_id}/regenerate")
def regenerate(job_id: str, body: dict = Body(default={})):
    with Session(engine) as s:
        old = _job(s, job_id)
        if old.kind != "ai":
            raise HTTPException(400, "Só jobs de imagem podem ser regenerados")
        params = {**old.params, **_gen_params(body)}
    job = _clone_job(job_id, params)
    enqueue(job.id)
    return job


@app.post("/api/jobs/{job_id}/revise")
def revise(job_id: str):
    """Abre um rascunho a partir de um pedido já gerado, para revisar vistas e parâmetros antes de gerar de novo."""
    with Session(engine) as s:
        old = _job(s, job_id)
        if old.kind != "ai":
            raise HTTPException(400, "Só pedidos criados a partir de imagem podem ser revisados")
        if old.status not in ("done", "error"):
            raise HTTPException(409, "Só pedidos concluídos ou com erro podem ser revisados")
        params = dict(old.params)
    # size_mm é o redimensionamento X/Y/Z do modelo antigo: deformaria o novo. A altura continua valendo.
    for k in ("size_mm", "views"):
        params.pop(k, None)
    params["revised_from"] = job_id
    return _clone_job(job_id, params, status="draft", message="Revise as vistas e os parâmetros")


# ------------------------------------------------------------------ orçamento
# ------------------------------------------------------------------ cores (multicolor / peças)
def _variant(s: Session, job_id: str, index: int) -> tuple[Job, dict]:
    job = _job(s, job_id)
    if job.status != "done" or index >= len(job.variants):
        raise HTTPException(404, "Variação indisponível")
    return job, dict(job.variants[index])


def _save_color(s: Session, job: Job, index: int, state: dict | None) -> dict:
    variants = [dict(v) for v in job.variants]
    if state is None:
        variants[index].pop("color", None)
    else:
        variants[index]["color"] = state
    job.variants = variants
    s.add(job)
    s.commit()
    s.refresh(job)
    return job.variants[index]


@app.post("/api/jobs/{job_id}/variants/{index}/regions")
def detect_regions(job_id: str, index: int, body: dict = Body(default={})):
    """Divide o modelo em regiões pelos vincos. body: max_regions (2-30), min_area_pct, scale_pct."""
    with Session(engine) as s:
        job, v = _variant(s, job_id, index)
        mr = int(body.get("max_regions", 8))
        if not 2 <= mr <= 30:
            raise HTTPException(400, "Número de regiões deve ficar entre 2 e 30")
        state = colorsvc.compute_regions(job_dir(job_id), index, v, body)
        return _save_color(s, job, index, state)


@app.put("/api/jobs/{job_id}/variants/{index}/colors")
def save_colors(job_id: str, index: int, body: dict = Body(...)):
    """body: palette [{hex, material_id}] (até 4), region_slots [slot por região]."""
    with Session(engine) as s:
        job, v = _variant(s, job_id, index)
        try:
            state = colorsvc.set_colors(job_dir(job_id), index, v, body.get("palette") or [], body.get("region_slots") or [])
        except ValueError as e:
            raise HTTPException(400, str(e))
        return _save_color(s, job, index, state)


@app.post("/api/jobs/{job_id}/variants/{index}/split")
def split_colors(job_id: str, index: int, body: dict = Body(default={})):
    """Gera um sólido fechado por cor, para imprimir separado e colar."""
    with Session(engine) as s:
        job, v = _variant(s, job_id, index)
        res = int(body.get("resolution", 160))
        if not 60 <= res <= 320:
            raise HTTPException(400, "Resolução entre 60 e 320")
        try:
            state = colorsvc.split_parts(job_dir(job_id), index, v, res)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return _save_color(s, job, index, state)


@app.delete("/api/jobs/{job_id}/variants/{index}/colors")
def clear_colors(job_id: str, index: int):
    with Session(engine) as s:
        job, _ = _variant(s, job_id, index)
        d = job_dir(job_id)
        for pat in (f"regions_{index}.*", f"slots_{index}.npy", f"variant_{index}_cores.3mf", f"variant_{index}_parte_*.stl", f"variant_{index}_pecas.zip"):
            for f in d.glob(pat):
                f.unlink(missing_ok=True)
        return _save_color(s, job, index, None)


# ------------------------------------------------------------------ cortes planos com encaixe
_cut_lock = threading.Lock()


@app.post("/api/jobs/{job_id}/variants/{index}/cuts/preview")
def preview_cuts(job_id: str, index: int, body: dict = Body(...)):
    """Seções que cada plano atravessa (para desenhar e escolher quais cortar). body: cuts[]"""
    with Session(engine) as s:
        _, v = _variant(s, job_id, index)
    try:
        with _cut_lock:
            return cutsvc.preview(job_dir(job_id), v, body.get("cuts"))
    except ValueError as e:
        raise HTTPException(400, str(e))


def _save_cut(job_id: str, index: int, state: dict | None) -> dict:
    with Session(engine) as s:
        job, _ = _variant(s, job_id, index)
        variants = [dict(x) for x in job.variants]
        variants[index].pop("cut", None)
        if state:
            variants[index]["cut"] = state
        job.variants = variants
        s.add(job)
        s.commit()
        s.refresh(job)
        return job.variants[index]


@app.post("/api/jobs/{job_id}/variants/{index}/cuts")
def apply_cuts(job_id: str, index: int, body: dict = Body(...)):
    """Corta o modelo e aplica os encaixes. body: cuts[] (ver mesh.cut.CutSpec)"""
    with Session(engine) as s:
        _, v = _variant(s, job_id, index)
    try:
        with _cut_lock:
            state = cutsvc.apply(job_dir(job_id), index, v, body.get("cuts"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _save_cut(job_id, index, state)


@app.delete("/api/jobs/{job_id}/variants/{index}/cuts")
def clear_cuts(job_id: str, index: int):
    with Session(engine) as s:
        _variant(s, job_id, index)
    cutsvc.clear_files(job_dir(job_id), index)
    return _save_cut(job_id, index, None)


# ------------------------------------------------------------------ orçamento
def _slicer_overrides(cfg: dict) -> dict:
    return {
        "sparse_infill_density": f"{int(cfg.get('infill_pct', 15))}%",
        "enable_support": "1" if cfg.get("supports") else "0",
    }


@app.post("/api/jobs/{job_id}/quote")
def make_quote(job_id: str, body: dict = Body(...)):
    """body: variant, mode (single|multicolor|parts|cuts), material_id, quantity, use_slicer,
    machine, process, infill_pct, supports, rates{...}

    single     — uma cor, material escolhido.
    multicolor — 3MF pintado, um filamento por cor da paleta (até 4), trocas de cor incluídas no tempo.
    parts      — cada cor é uma peça separada; fatia cada uma e soma, + colagem por peça.
    cuts       — igual a parts, com as peças dos cortes planos, todas no material escolhido.
    """
    mode = body.get("mode", "single")
    with Session(engine) as s:
        job = _job(s, job_id)
        if job.status != "done":
            raise HTTPException(409, "Modelo ainda não está pronto")
        vi = int(body.get("variant", job.selected))
        v = job.variants[vi]
        mats = {m.id: m for m in s.exec(select(Material)).all()}
    default_mat = mats.get(int(body["material_id"])) if body.get("material_id") else next(iter(mats.values()))
    slicer_cfg = {**get_setting("slicer"), **{k: body[k] for k in ("machine", "process", "infill_pct", "supports") if k in body}}
    rates = Rates(**{**get_setting("rates"), **body.get("rates", {})})
    rates.filament_cost_per_kg = default_mat.cost_per_kg
    d = job_dir(job_id)
    can_slice = bool(body.get("use_slicer", True) and slicer_cfg.get("machine") and slicer_cfg.get("process"))
    infill = float(slicer_cfg.get("infill_pct", 15)) / 100
    slice_info: dict = {"mode": mode}
    if can_slice and not orca.compatible("process", slicer_cfg["process"], slicer_cfg["machine"]):
        slice_info["profile_warning"] = (f"O processo \"{slicer_cfg['process']}\" não é da impressora \"{slicer_cfg['machine']}\": "
                                         "tempo e preço podem sair muito errados. Troque o processo em Configurações e recalcule.")
    qty = int(body.get("quantity", 1))

    def slot_material(slot: int, palette: list) -> Material:
        mid = palette[slot].get("material_id") if slot < len(palette) else None
        return mats.get(int(mid)) if mid else default_mat

    if mode == "single":
        material = default_mat
        sr = None
        if can_slice and material.orca_filament:
            try:
                with _slice_lock:
                    sr = orca.slice_stl(d / v["stl"], slicer_cfg["machine"], slicer_cfg["process"], material.orca_filament, d / f"slice_{vi}", _slicer_overrides(slicer_cfg))
            except Exception as e:  # noqa: BLE001
                slice_info["slicer_error"] = str(e)[-1500:]
        if sr is None:
            st = v["stats"]
            sr = orca.estimate(st["volume_cm3"], st["area_cm2"], density=material.density, infill=infill)
        inputs = PriceInputs(sr.filament_g, sr.print_time_s, qty)
        mat_label = material.name
        slice_info.update({"source": sr.source, "print_time_s": sr.print_time_s, "filament_g": round(sr.filament_g, 2)})
        if sr.gcode_path:
            slice_info["gcode"] = str(sr.gcode_path.relative_to(d)).replace("\\", "/")

    elif mode == "multicolor":
        cs = v.get("color") or {}
        if not cs.get("painted_3mf"):
            raise HTTPException(400, "Pinte as regiões antes de orçar em multicolor")
        palette = cs["palette"]
        smats = [slot_material(i, palette) for i in range(len(palette))]
        sr = None
        if can_slice and all(m.orca_filament for m in smats):
            try:
                with _slice_lock:
                    sr = orca.slice_stl(d / cs["painted_3mf"], slicer_cfg["machine"], slicer_cfg["process"], [m.orca_filament for m in smats],
                                        d / f"slice_{vi}_mc", _slicer_overrides(slicer_cfg), colors=[c["hex"] for c in palette])
            except Exception as e:  # noqa: BLE001
                slice_info["slicer_error"] = str(e)[-1500:]
        elif can_slice:
            slice_info["slicer_error"] = "Algum material da paleta não tem perfil de filamento do Orca: usando estimativa"
        if sr is not None and sr.per_filament_g:
            per_g = (sr.per_filament_g + [0.0] * len(smats))[: len(smats)]
            changes = sr.tool_changes
        else:
            st = v["stats"]
            est = orca.estimate(st["volume_cm3"], st["area_cm2"], density=default_mat.density, infill=infill)
            shares = cs.get("slot_area_pct") or [100]
            per_g = [est.filament_g * (shares[i] if i < len(shares) else 0) / 100 for i in range(len(smats))]
            # estimativa grosseira de troca de cor: ~1 por camada de 0,2 mm em cada cor extra, 90 s e 1,2 g de purga cada
            extra_colors = max(0, len([x for x in shares if x > 0]) - 1)
            changes = int(st["size_mm"][2] / 0.2 * extra_colors)
            per_g = [g + (changes * 1.2 / max(1, extra_colors + 1)) for g in per_g]
            sr = orca.SliceResult(est.print_time_s + changes * 90, sum(per_g), None, None, "estimate")
        inputs = PriceInputs(sum(per_g), sr.print_time_s, qty, filaments=[(g, m.cost_per_kg) for g, m in zip(per_g, smats)], color_changes=changes)
        mat_label = " + ".join(f"{m.name} ({c['hex']})" for m, c in zip(smats, palette))
        slice_info.update({"source": sr.source, "print_time_s": sr.print_time_s, "filament_g": round(sum(per_g), 2),
                           "per_filament_g": [round(g, 2) for g in per_g], "tool_changes": changes})
        if sr.gcode_path:
            slice_info["gcode"] = str(sr.gcode_path.relative_to(d)).replace("\\", "/")

    elif mode in ("parts", "cuts"):
        cs = v.get("color" if mode == "parts" else "cut") or {}
        if not cs.get("parts"):
            raise HTTPException(400, "Separe as peças antes de orçar por peças" if mode == "parts" else "Aplique os cortes antes de orçar por peças cortadas")
        palette = cs.get("palette") or []  # peças de corte não têm paleta: usam o material escolhido
        total_t, fil, per_part = 0.0, [], []
        for part in cs["parts"]:
            m = slot_material(part["slot"], palette)
            sr = None
            if can_slice and m.orca_filament:
                try:
                    with _slice_lock:
                        sr = orca.slice_stl(d / part.get("print_stl", part["stl"]), slicer_cfg["machine"], slicer_cfg["process"], m.orca_filament,
                                            d / f"slice_{vi}_{'p' if mode == 'parts' else 'c'}{part['slot'] + 1}", _slicer_overrides(slicer_cfg))
                except Exception as e:  # noqa: BLE001
                    slice_info.setdefault("slicer_error", str(e)[-800:])
            if sr is None:
                st = part["stats"]
                sr = orca.estimate(st["volume_cm3"], st["area_cm2"], density=m.density, infill=infill)
            total_t += sr.print_time_s
            fil.append((sr.filament_g, m.cost_per_kg))
            per_part.append({"slot": part["slot"], "hex": part["hex"], "material": m.name, "g": round(sr.filament_g, 2),
                             "print_time_s": sr.print_time_s, "source": sr.source,
                             "gcode": str(sr.gcode_path.relative_to(d)).replace("\\", "/") if sr.gcode_path else None})
        n_parts = len(cs["parts"])
        inputs = PriceInputs(sum(g for g, _ in fil), total_t, qty, filaments=fil, extra_labor_min=rates.assembly_min_per_part * n_parts)
        mat_label = " + ".join(f"{p['material']} ({p['hex']})" for p in per_part) if mode == "parts" else default_mat.name
        slice_info.update({"source": "orca" if all(p["source"] == "orca" for p in per_part) else "estimate",
                           "print_time_s": total_t, "filament_g": round(sum(g for g, _ in fil), 2), "parts": per_part})
    else:
        raise HTTPException(400, "mode deve ser single, multicolor, parts ou cuts")

    q = compute_quote(inputs, rates)
    rec = QuoteRecord(
        job_id=job_id,
        variant=vi,
        inputs={"mode": mode, "material": mat_label, "material_id": default_mat.id, "quantity": qty, "slicer": slicer_cfg, "rates": rates.__dict__},
        slice=slice_info,
        result=q.dict(),
    )
    with Session(engine) as s:
        s.add(rec)
        s.commit()
        s.refresh(rec)
        return rec


@app.get("/api/jobs/{job_id}/quotes/{quote_id}/gcode/{n}")
def quote_part_gcode(job_id: str, quote_id: int, n: int):
    with Session(engine) as s:
        rec = s.get(QuoteRecord, quote_id)
        parts = (rec.slice.get("parts") if rec and rec.job_id == job_id else None) or []
        if n >= len(parts) or not parts[n].get("gcode"):
            raise HTTPException(404)
        return FileResponse(job_dir(job_id) / parts[n]["gcode"], filename=f"{job_id}_parte_{parts[n]['slot'] + 1}.gcode")


@app.get("/api/jobs/{job_id}/quotes/{quote_id}/gcode")
def quote_gcode(job_id: str, quote_id: int):
    with Session(engine) as s:
        rec = s.get(QuoteRecord, quote_id)
        if not rec or rec.job_id != job_id or not rec.slice.get("gcode"):
            raise HTTPException(404)
        return FileResponse(job_dir(job_id) / rec.slice["gcode"], filename=f"{job_id}.gcode")


# ------------------------------------------------------------------ configurações
@app.get("/api/settings")
def read_settings():
    return {"rates": get_setting("rates"), "slicer": get_setting("slicer")}


@app.put("/api/settings")
def write_settings(body: dict = Body(...)):
    if "rates" in body:
        set_setting("rates", Rates(**{**get_setting("rates"), **body["rates"]}).__dict__)
    if "slicer" in body:
        set_setting("slicer", {**get_setting("slicer"), **body["slicer"]})
    return read_settings()


@app.get("/api/orca/profiles")
def orca_profiles(user_only: bool = True, reload: bool = False, machine: str = ""):
    if reload:
        orca.reload_profiles()
    return {"user_dir": str(orca.user_profile_dir() or ""), **(orca.profiles_for(machine) if machine else orca.list_profiles(user_only))}


@app.get("/api/materials")
def list_materials():
    with Session(engine) as s:
        return s.exec(select(Material)).all()


@app.post("/api/materials")
def upsert_material(m: Material):
    with Session(engine) as s:
        if m.orca_filament:
            try:
                info = orca.filament_info(m.orca_filament)
                if not m.density:
                    m.density = info["density"]
            except KeyError:
                pass
        m = s.merge(m)
        s.commit()
        s.refresh(m)
        return m


@app.delete("/api/materials/{mid}")
def delete_material(mid: int):
    with Session(engine) as s:
        m = s.get(Material, mid)
        if m:
            s.delete(m)
            s.commit()
    return {"ok": True}


# ------------------------------------------------------------------ frontend compilado (produção)
_dist = ROOT / "frontend" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="ui")
