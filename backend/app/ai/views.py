"""Gera vistas laterais/traseira a partir da frente (MV-Adapter i2mv SDXL), para o Hunyuan3D-2mv.

As vistas são ortográficas, elevação 0, no mesmo enquadramento — o que o 2mv espera.
Convenção do 2mv: "left" = lado esquerdo do personagem (rosto virado para a esquerda da imagem).
"""
from __future__ import annotations

import gc
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from ..config import ROOT, settings

MV_ADAPTER_DIR = ROOT / "vendor" / "MV-Adapter"
# azimutes gerados pelo MV-Adapter (padrão do treino: 6 vistas). A correspondência com a
# convenção do 2mv foi tirada do script de exemplo; confira na primeira execução real.
AZIMUTHS = [0, 45, 90, 180, 270, 315]
VIEW_AZIMUTH = {"front": 0, "right": 90, "back": 180, "left": 270}

DEFAULT_PROMPT = "high quality, 3d figurine, toy, clean studio render, consistent design"
DEFAULT_NEGATIVE = "watermark, ugly, deformed, noisy, blurry, low contrast, extra limbs, text"


@dataclass
class ViewParams:
    prompt: str = DEFAULT_PROMPT
    negative_prompt: str = DEFAULT_NEGATIVE
    seed: int = 42
    steps: int = 40
    guidance_scale: float = 3.0
    size: int = 768


def available() -> bool:
    return (MV_ADAPTER_DIR / "mvadapter").is_dir()


def _square_on_gray(img: Image.Image, size: int) -> Image.Image:
    """Recorta pelo alfa, ocupa 90% do quadro e compõe sobre cinza (como o MV-Adapter espera)."""
    a = np.array(img.convert("RGBA"))
    alpha = a[..., 3] > 0
    ys, xs = np.where(alpha)
    crop = a[max(ys.min() - 1, 0) : ys.max() + 2, max(xs.min() - 1, 0) : xs.max() + 2]
    h, w = crop.shape[:2]
    s = size * 0.9 / max(h, w)
    crop = np.array(Image.fromarray(crop).resize((max(1, int(w * s)), max(1, int(h * s))), Image.LANCZOS))
    out = np.zeros((size, size, 4), np.uint8)
    y0, x0 = (size - crop.shape[0]) // 2, (size - crop.shape[1]) // 2
    out[y0 : y0 + crop.shape[0], x0 : x0 + crop.shape[1]] = crop
    f = out.astype(np.float32) / 255
    rgb = f[..., :3] * f[..., 3:] + (1 - f[..., 3:]) * 0.5
    return Image.fromarray((rgb * 255).clip(0, 255).astype(np.uint8))


class ViewGenerator:
    def __init__(self) -> None:
        self._pipe = None

    def _load(self):
        if self._pipe is not None:
            return
        import torch
        from diffusers import AutoencoderKL

        if str(MV_ADAPTER_DIR) not in sys.path:
            sys.path.insert(0, str(MV_ADAPTER_DIR))
        from mvadapter.pipelines.pipeline_mvadapter_i2mv_sdxl import MVAdapterI2MVSDXLPipeline
        from mvadapter.schedulers.scheduling_shift_snr import ShiftSNRScheduler

        pipe = MVAdapterI2MVSDXLPipeline.from_pretrained(
            "stabilityai/stable-diffusion-xl-base-1.0",
            vae=AutoencoderKL.from_pretrained("madebyollin/sdxl-vae-fp16-fix"),
        )
        pipe.scheduler = ShiftSNRScheduler.from_scheduler(pipe.scheduler, shift_mode="interpolated", shift_scale=8.0)
        pipe.init_custom_adapter(num_views=len(AZIMUTHS))
        pipe.load_custom_adapter("huanngzh/mv-adapter", weight_name="mvadapter_i2mv_sdxl.safetensors")
        pipe.to(device=settings.device, dtype=torch.float16)
        pipe.cond_encoder.to(device=settings.device, dtype=torch.float16)
        pipe.enable_vae_slicing()
        self._pipe = pipe

    def unload(self) -> None:
        import torch

        self._pipe = None
        gc.collect()
        torch.cuda.empty_cache()

    def generate(self, front_rgba: Image.Image, p: ViewParams) -> dict[str, Image.Image]:
        """Retorna {front,left,back,right, grid} — imagens RGB size×size."""
        import torch
        from mvadapter.utils.geometry import get_plucker_embeds_from_cameras_ortho
        from mvadapter.utils.mesh_utils.camera import get_orthogonal_camera

        self._load()
        n = len(AZIMUTHS)
        cams = get_orthogonal_camera(
            elevation_deg=[0] * n, distance=[1.8] * n, left=-0.55, right=0.55, bottom=-0.55, top=0.55,
            azimuth_deg=[a - 90 for a in AZIMUTHS], device=settings.device,
        )
        plucker = get_plucker_embeds_from_cameras_ortho(cams.c2w, [1.1] * n, p.size)
        control = ((plucker + 1.0) / 2.0).clamp(0, 1)
        ref = _square_on_gray(front_rgba, p.size)
        imgs = self._pipe(
            p.prompt,
            height=p.size, width=p.size,
            num_inference_steps=p.steps, guidance_scale=p.guidance_scale,
            num_images_per_prompt=n,
            control_image=control, control_conditioning_scale=1.0,
            reference_image=ref, reference_conditioning_scale=1.0,
            negative_prompt=p.negative_prompt,
            generator=torch.Generator(device=settings.device).manual_seed(p.seed),
        ).images
        by_az = dict(zip(AZIMUTHS, imgs))
        out = {name: by_az[az] for name, az in VIEW_AZIMUTH.items()}
        grid = Image.new("RGB", (p.size * n // 2, p.size * 2))
        for i, im in enumerate(imgs):
            grid.paste(im, ((i % (n // 2)) * p.size, (i // (n // 2)) * p.size))
        out["grid"] = grid.resize((grid.width // 2, grid.height // 2))
        return out


_gen: ViewGenerator | None = None


def get_view_generator() -> ViewGenerator:
    global _gen
    if _gen is None:
        _gen = ViewGenerator()
    return _gen
