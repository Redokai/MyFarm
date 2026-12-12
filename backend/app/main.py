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

from .config import AI_MODELS, ROOT, settings
from .models import Job, Material, QuoteRecord, engine, get_setting, init_db, set_setting
from .pricing import PriceInputs, Rates, compute_quote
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
    info = {"mock_ai": settings.mock_ai, "queue": queue_size(), "models": list(AI_MODELS), "orca": settings.orca_exe.exists()}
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
        params = {**job.params, **body}
        if params.get("model", "2mini") not in AI_MODELS:
            raise HTTPException(400, "Modelo inválido")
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
        return {**job.model_dump(), "quotes": [q.model_dump() for q in quotes]}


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
        new_v = build_variant(job_id, index, raw, params, v.get("seed"), ai_y_up=v.get("ai_y_up", True))
        variants = list(job.variants)
        variants[index] = new_v
        job.variants, job.params, job.selected = variants, params, index
        s.add(job)
        s.commit()
        s.refresh(job)
        return job


@app.post("/api/jobs/{job_id}/regenerate")
def regenerate(job_id: str, body: dict = Body(default={})):
    with Session(engine) as s:
        old = _job(s, job_id)
        if old.kind != "ai":
            raise HTTPException(400, "Só jobs de imagem podem ser regenerados")
        job = Job(params={**old.params, **body}, customer=old.customer, notes=old.notes, image_name=old.image_name)
        s.add(job)
        s.commit()
        s.refresh(job)
    for n in ("input.png", "mask.png", "cutout.png", "overlay.png"):
        src = job_dir(job_id) / n
        if src.exists():
            (job_dir(job.id) / n).write_bytes(src.read_bytes())
    enqueue(job.id)
    return job


# ------------------------------------------------------------------ orçamento
@app.post("/api/jobs/{job_id}/quote")
def make_quote(job_id: str, body: dict = Body(...)):
    """body: variant, material_id, quantity, use_slicer, machine, process, infill_pct, supports, rates{...}"""
    with Session(engine) as s:
        job = _job(s, job_id)
        if job.status != "done":
            raise HTTPException(409, "Modelo ainda não está pronto")
        vi = int(body.get("variant", job.selected))
        v = job.variants[vi]
        material = s.get(Material, int(body["material_id"])) if body.get("material_id") else s.exec(select(Material)).first()

    slicer_cfg = {**get_setting("slicer"), **{k: body[k] for k in ("machine", "process", "infill_pct", "supports") if k in body}}
    rates = Rates(**{**get_setting("rates"), **body.get("rates", {})})
    rates.filament_cost_per_kg = material.cost_per_kg
    stl = job_dir(job_id) / v["stl"]

    slice_info: dict = {}
    sr = None
    if body.get("use_slicer", True) and slicer_cfg.get("machine") and slicer_cfg.get("process") and material.orca_filament:
        overrides = {
            "sparse_infill_density": f"{int(slicer_cfg.get('infill_pct', 15))}%",
            "enable_support": "1" if slicer_cfg.get("supports") else "0",
        }
        try:
            with _slice_lock:
                sr = orca.slice_stl(stl, slicer_cfg["machine"], slicer_cfg["process"], material.orca_filament, job_dir(job_id) / f"slice_{vi}", overrides)
        except Exception as e:  # noqa: BLE001
            slice_info["slicer_error"] = str(e)[-1500:]
    if sr is None:
        st = v["stats"]
        sr = orca.estimate(st["volume_cm3"], st["area_cm2"], density=material.density, infill=float(slicer_cfg.get("infill_pct", 15)) / 100)

    slice_info.update({"source": sr.source, "print_time_s": sr.print_time_s, "filament_g": round(sr.filament_g, 2), "filament_mm": sr.filament_mm})
    if sr.gcode_path:
        slice_info["gcode"] = str(sr.gcode_path.relative_to(job_dir(job_id))).replace("\\", "/")

    q = compute_quote(PriceInputs(sr.filament_g, sr.print_time_s, int(body.get("quantity", 1))), rates)
    rec = QuoteRecord(
        job_id=job_id,
        variant=vi,
        inputs={"material": material.name, "material_id": material.id, "quantity": int(body.get("quantity", 1)), "slicer": slicer_cfg, "rates": rates.__dict__},
        slice=slice_info,
        result=q.dict(),
    )
    with Session(engine) as s:
        s.add(rec)
        s.commit()
        s.refresh(rec)
        return rec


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
def orca_profiles(user_only: bool = True, reload: bool = False):
    if reload:
        orca.reload_profiles()
    return {"user_dir": str(orca.user_profile_dir() or ""), **orca.list_profiles(user_only)}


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
