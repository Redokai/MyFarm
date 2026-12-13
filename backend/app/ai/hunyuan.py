"""Imagem -> malha usando Hunyuan3D-2 (apenas geometria)."""
from __future__ import annotations

import gc
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import trimesh
from PIL import Image

from ..config import AI_MODELS, MV_MODELS, settings


@dataclass
class GenParams:
    model: str = "2mini"
    steps: int = 30
    guidance_scale: float = 5.0
    octree_resolution: int = 380
    seed: int = 1234
    num_variations: int = 1
    remove_background: bool = True


@dataclass
class GenResult:
    meshes: list[trimesh.Trimesh]
    seeds: list[int]
    seconds: float
    peak_vram_gb: float
    image_rgba: Image.Image
    extra: dict = field(default_factory=dict)


def weights_ready(repo: str, subfolder: str) -> bool:
    import os
    from pathlib import Path

    target = Path(os.environ["HY3DGEN_MODELS"]) / repo / subfolder
    return (target / "config.yaml").exists() and any(target.glob("*.safetensors"))


def download_cancellable(items: list[tuple[str, str]], progress, label: str) -> None:
    """Baixa os pesos numa thread e chama progress() a cada segundo.

    progress pode levantar exceção (cancelamento): a espera para na hora e o download
    continua em segundo plano, ficando pronto para a próxima vez.
    """
    import os
    from pathlib import Path

    err: list[BaseException] = []

    def run():
        try:
            for repo, sub in items:
                ensure_weights(repo, sub)
        except BaseException as e:  # noqa: BLE001
            err.append(e)

    t = threading.Thread(target=run, daemon=True, name="hf-download")
    t.start()
    roots = {Path(os.environ["HY3DGEN_MODELS"]) / repo / ".cache" for repo, _ in items}
    while t.is_alive():
        t.join(1)
        mb = sum(f.stat().st_size for r in roots if r.exists() for f in r.rglob("*.incomplete")) // 1_000_000
        progress(0.02 + min(0.05, 0.05 * mb / 5000), f"Baixando {label} (só na primeira vez, ~5 GB): {mb} MB")
    if err:
        raise err[0]


def ensure_weights(repo: str, subfolder: str) -> None:
    """Baixa os pesos arquivo a arquivo para HY3DGEN_MODELS/<repo>/<subfolder>.

    O hy3dgen usa snapshot_download, que lista a árvore do repositório e costuma
    receber 429 do Hugging Face; baixar só os arquivos necessários evita isso.
    """
    import os
    from pathlib import Path

    from huggingface_hub import hf_hub_download
    from huggingface_hub.errors import EntryNotFoundError

    base = Path(os.environ["HY3DGEN_MODELS"]) / repo
    target = base / subfolder
    if weights_ready(repo, subfolder):
        return
    hf_hub_download(repo, f"{subfolder}/config.yaml", local_dir=base)
    try:
        hf_hub_download(repo, f"{subfolder}/model.fp16.safetensors", local_dir=base)
    except EntryNotFoundError:
        hf_hub_download(repo, f"{subfolder}/model.safetensors", local_dir=base)


TURBO_VAE = {
    "tencent/Hunyuan3D-2": ("tencent/Hunyuan3D-2", "hunyuan3d-vae-v2-0-turbo"),
    "tencent/Hunyuan3D-2mini": ("tencent/Hunyuan3D-2mini", "hunyuan3d-vae-v2-mini-turbo"),
    "tencent/Hunyuan3D-2mv": ("tencent/Hunyuan3D-2", "hunyuan3d-vae-v2-0-turbo"),
}


class HunyuanGenerator:
    """Mantém um pipeline carregado na GPU; troca de modelo sob demanda."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pipe = None
        self._model_key: str | None = None
        self._rembg = None

    # ---------- carregamento ----------
    def _load(self, model_key: str) -> None:
        if self._model_key == model_key and self._pipe is not None:
            return
        import torch
        from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

        self._pipe = None
        gc.collect()
        torch.cuda.empty_cache()

        repo, subfolder = AI_MODELS[model_key]
        ensure_weights(repo, subfolder)
        if "turbo" in model_key:
            ensure_weights(*TURBO_VAE[repo])
        pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
            repo, subfolder=subfolder, use_safetensors=True, device=settings.device
        )
        if "turbo" in model_key:
            pipe.enable_flashvdm(topk_mode="merge")
        self._pipe = pipe
        self._model_key = model_key

    def unload(self) -> None:
        """Libera a GPU (ex.: para o gerador de vistas). Chame com self._lock adquirido."""
        import torch

        self._pipe = None
        self._model_key = None
        gc.collect()
        torch.cuda.empty_cache()

    def _remove_bg(self, img: Image.Image) -> Image.Image:
        if self._rembg is None:
            from hy3dgen.rembg import BackgroundRemover

            self._rembg = BackgroundRemover()
        return self._rembg(img.convert("RGB"))

    # ---------- API ----------
    def preprocess(self, img: Image.Image, remove_background: bool = True) -> Image.Image:
        has_alpha = img.mode == "RGBA" and img.getextrema()[3][0] < 250
        if remove_background and not has_alpha:
            img = self._remove_bg(img)
        return img.convert("RGBA")

    def generate(
        self,
        image: Image.Image,
        p: GenParams,
        progress: Callable[[float, str], None] | None = None,
        views: dict[str, Image.Image] | None = None,
    ) -> GenResult:
        """views: vistas extras {left|back|right: imagem}; exige um modelo multivista (2mv)."""
        import torch

        progress = progress or (lambda *_: None)
        with self._lock:
            t0 = time.perf_counter()
            repo, sub = AI_MODELS[p.model]
            need = [(repo, sub)] + ([TURBO_VAE[repo]] if "turbo" in p.model else [])
            missing = [x for x in need if not weights_ready(*x)]
            if missing:
                download_cancellable(missing, progress, f"modelo {p.model}")
            progress(0.08 if missing else 0.02, f"Carregando modelo {p.model}")
            self._load(p.model)
            progress(0.10 if missing else 0.08, "Removendo fundo")
            rgba = self.preprocess(image, p.remove_background)
            cond: Image.Image | dict = rgba
            if p.model in MV_MODELS:
                cond = {"front": rgba}
                for name, im in (views or {}).items():
                    progress(0.08, f"Removendo fundo da vista {name}")
                    cond[name] = self.preprocess(im, True)

            torch.cuda.reset_peak_memory_stats()
            meshes, seeds = [], []
            n = max(1, p.num_variations)
            for i in range(n):
                seed = p.seed + i
                base = 0.1 + 0.85 * i / n
                span = 0.85 / n

                def cb(step, _t, _latents, _base=base, _span=span):
                    progress(_base + _span * (step + 1) / p.steps, f"Variação {i + 1}/{n}: passo {step + 1}/{p.steps}")

                out = self._pipe(
                    image=cond,
                    num_inference_steps=p.steps,
                    guidance_scale=p.guidance_scale,
                    octree_resolution=p.octree_resolution,
                    generator=torch.Generator(device=settings.device).manual_seed(seed),
                    output_type="trimesh",
                    callback=cb,
                    callback_steps=1,
                )
                meshes.append(out[0])
                seeds.append(seed)

            peak = torch.cuda.max_memory_allocated() / 1024**3
            return GenResult(meshes, seeds, time.perf_counter() - t0, peak, rgba)


class MockGenerator:
    """Gera formas simples sem GPU, para testar a aplicação."""

    def unload(self) -> None:
        pass

    _lock = threading.Lock()

    def generate(self, image: Image.Image, p: GenParams, progress=None, views=None) -> GenResult:
        progress = progress or (lambda *_: None)
        meshes, seeds = [], []
        for i in range(max(1, p.num_variations)):
            progress((i + 1) / p.num_variations, f"Mock {i + 1}")
            m = trimesh.creation.capsule(height=1.0, radius=0.35 + 0.05 * i)
            m.apply_transform(trimesh.transformations.rotation_matrix(-1.5708, [1, 0, 0]))  # Y-up como o Hunyuan
            meshes.append(m)
            seeds.append(p.seed + i)
        return GenResult(meshes, seeds, 0.1, 0.0, image.convert("RGBA"))


_generator = None


def get_generator():
    global _generator
    if _generator is None:
        _generator = MockGenerator() if settings.mock_ai else HunyuanGenerator()
    return _generator
