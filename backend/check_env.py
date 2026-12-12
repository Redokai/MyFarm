"""Valida GPU + Hunyuan3D gerando um STL a partir de uma imagem de exemplo.

python check_env.py [imagem] [--model 2mini]
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from PIL import Image  # noqa: E402

from app.ai.hunyuan import GenParams, HunyuanGenerator  # noqa: E402
from app.config import ROOT  # noqa: E402
from app.mesh.process import MeshOptions, prepare_for_print  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("image", nargs="?", default=str(ROOT / "benchmark" / "images" / "demo.png"))
ap.add_argument("--model", default="2mini")
ap.add_argument("--height", type=float, default=80)
a = ap.parse_args()

import torch  # noqa: E402

print("torch", torch.__version__, "| CUDA", torch.cuda.is_available(), "|", torch.cuda.get_device_name(0))
res = HunyuanGenerator().generate(Image.open(a.image), GenParams(model=a.model), lambda p, m: print(f"  {p:5.0%} {m}", end="\r"))
mesh, st = prepare_for_print(res.meshes[0], MeshOptions(target_height_mm=a.height))
out = ROOT / "data" / f"check_{a.model}.stl"
mesh.export(out)
print(f"\nOK em {res.seconds:.1f}s, pico VRAM {res.peak_vram_gb:.2f} GB")
print(st)
print("STL:", out)
