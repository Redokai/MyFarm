"""Benchmark: Hunyuan3D direto (este app) x ComfyUI (opcional).

Uso:
  python benchmark/run.py                                  # só o app, todos os modelos padrão
  python benchmark/run.py --models 2mini 2.0 --steps 30
  python benchmark/run.py --comfy http://127.0.0.1:8188 --workflow meu_workflow_api.json

Imagens: benchmark/images/*.png|jpg. Resultados: benchmark/results/<data>/ (STLs + report.html).

Para o ComfyUI, exporte seu workflow com "Save (API Format)". O script troca o nome
da imagem no nó LoadImage e lê o arquivo 3D (glb/obj/stl) gerado em /history.
"""
from __future__ import annotations

import argparse
import html
import json
import sys
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import trimesh  # noqa: E402
from PIL import Image  # noqa: E402

from app.ai.hunyuan import GenParams, HunyuanGenerator  # noqa: E402
from app.mesh.process import MeshOptions, prepare_for_print  # noqa: E402


def run_app(images, models, args, out: Path) -> list[dict]:
    gen = HunyuanGenerator()
    rows = []
    for model in models:
        for img_path in images:
            p = GenParams(model=model, steps=args.steps, guidance_scale=args.guidance, octree_resolution=args.octree, seed=args.seed)
            img = Image.open(img_path)
            res = gen.generate(img, p)
            mesh, st = prepare_for_print(res.meshes[0], MeshOptions(target_height_mm=args.height))
            name = f"app_{model}_{img_path.stem}.stl"
            mesh.export(out / name)
            raw = res.meshes[0]
            rows.append({
                "engine": f"app:{model}", "image": img_path.name, "seconds": round(res.seconds, 1),
                "vram_gb": round(res.peak_vram_gb, 2), "raw_faces": len(raw.faces), "raw_watertight": bool(raw.is_watertight),
                **{f"final_{k}": v for k, v in st.dict().items()}, "stl": name,
            })
            print(rows[-1])
    return rows


# ---------------------------------------------------------------- ComfyUI
def _http(url, data=None, ctype="application/json"):
    req = urllib.request.Request(url, data=data, headers={"Content-Type": ctype} if data else {})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def _upload(comfy: str, img_path: Path) -> str:
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{img_path.name}\"\r\n"
        f"Content-Type: application/octet-stream\r\n\r\n"
    ).encode() + img_path.read_bytes() + f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{boundary}--\r\n".encode()
    return json.loads(_http(f"{comfy}/upload/image", body, f"multipart/form-data; boundary={boundary}"))["name"]


def _find_3d_outputs(outputs: dict) -> list[dict]:
    found = []
    for node in outputs.values():
        for key, items in node.items():
            if isinstance(items, list):
                for it in items:
                    if isinstance(it, dict) and str(it.get("filename", "")).lower().endswith((".glb", ".obj", ".stl", ".ply")):
                        found.append(it)
    return found


def run_comfy(images, args, out: Path) -> list[dict]:
    wf_template = json.loads(Path(args.workflow).read_text(encoding="utf-8"))
    rows = []
    for img_path in images:
        wf = json.loads(json.dumps(wf_template))
        name = _upload(args.comfy, img_path)
        for node in wf.values():
            if node.get("class_type") == "LoadImage":
                node["inputs"]["image"] = name
        t0 = time.perf_counter()
        pid = json.loads(_http(f"{args.comfy}/prompt", json.dumps({"prompt": wf}).encode()))["prompt_id"]
        while True:
            hist = json.loads(_http(f"{args.comfy}/history/{pid}"))
            if pid in hist and hist[pid].get("status", {}).get("completed"):
                break
            time.sleep(1)
        secs = time.perf_counter() - t0
        files = _find_3d_outputs(hist[pid]["outputs"])
        row = {"engine": "comfyui", "image": img_path.name, "seconds": round(secs, 1)}
        if files:
            f = files[0]
            q = urllib.parse.urlencode({"filename": f["filename"], "subfolder": f.get("subfolder", ""), "type": f.get("type", "output")})
            data = _http(f"{args.comfy}/view?{q}")
            local = out / f"comfy_raw_{img_path.stem}{Path(f['filename']).suffix}"
            local.write_bytes(data)
            raw = trimesh.load(local, force="mesh")
            mesh, st = prepare_for_print(raw, MeshOptions(target_height_mm=args.height))
            name = f"comfy_{img_path.stem}.stl"
            mesh.export(out / name)
            row.update({"raw_faces": len(raw.faces), "raw_watertight": bool(raw.is_watertight), **{f"final_{k}": v for k, v in st.dict().items()}, "stl": name})
        else:
            row["error"] = "Nenhum arquivo 3D encontrado nas saídas do workflow"
        rows.append(row)
        print(row)
    return rows


def report(rows: list[dict], out: Path) -> None:
    cols = sorted({k for r in rows for k in r}, key=lambda k: (k != "engine", k != "image", k))
    head = "".join(f"<th>{html.escape(c)}</th>" for c in cols)
    body = "".join("<tr>" + "".join(f"<td>{html.escape(str(r.get(c, '')))}</td>" for c in cols) + "</tr>" for r in rows)
    (out / "report.html").write_text(
        f"""<!doctype html><meta charset=utf-8><title>Benchmark</title>
<style>body{{font-family:system-ui;margin:24px}}table{{border-collapse:collapse;font-size:13px}}td,th{{border:1px solid #ddd;padding:4px 8px}}th{{background:#f4f2ee}}</style>
<h1>Benchmark imagem→3D</h1><p>{datetime.now():%d/%m/%Y %H:%M}</p><table><tr>{head}</tr>{body}</table>""",
        encoding="utf-8",
    )
    (out / "results.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print("Relatório:", out / "report.html")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", default=str(ROOT / "benchmark" / "images"))
    ap.add_argument("--models", nargs="+", default=["2mini"])
    ap.add_argument("--steps", type=int, default=30)
    ap.add_argument("--guidance", type=float, default=5.0)
    ap.add_argument("--octree", type=int, default=380)
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--height", type=float, default=80)
    ap.add_argument("--comfy", default="")
    ap.add_argument("--workflow", default="")
    ap.add_argument("--skip-app", action="store_true")
    args = ap.parse_args()

    images = sorted(p for p in Path(args.images).iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"))
    if not images:
        sys.exit(f"Coloque imagens em {args.images}")
    out = ROOT / "benchmark" / "results" / datetime.now().strftime("%Y%m%d_%H%M%S")
    out.mkdir(parents=True)
    rows = [] if args.skip_app else run_app(images, args.models, args, out)
    if args.comfy:
        if not args.workflow:
            sys.exit("--workflow é obrigatório com --comfy")
        rows += run_comfy(images, args, out)
    report(rows, out)


if __name__ == "__main__":
    main()
