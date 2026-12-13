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
# azimutes gerados pelo MV-Adapter e sua correspondência com a
# convenção do 2mv ("left" = rosto virado para a esquerda da imagem).
# As 6 vistas do treino. Com só 4 (0/90/180/270) cabe folgado em 16 GB e roda ~8x mais rápido, mas a cabeça
# sai em 3/4 nas laterais (inconsistente com o corpo); com 6 os perfis saem corretos (~4 min na 5070 Ti).
AZIMUTHS = [0, 45, 90, 180, 270, 315]
VIEW_AZIMUTH = {"front": 0, "left": 90, "back": 180, "right": 270}  # conferido: em 90° o rosto aponta para a esquerda da imagem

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


def _ensure_path() -> None:
    if str(MV_ADAPTER_DIR) not in sys.path:
        sys.path.insert(0, str(MV_ADAPTER_DIR))


def _plucker_control(azimuths: list[float], size: int, device: str):
    """Condicionamento de câmera (Plücker) para câmeras ortográficas, elevação 0, distância 1,8.

    Portado de MV-Adapter (Apache-2.0): mesh_utils/camera.get_c2w + geometry.get_plucker_embeds_from_cameras_ortho.
    Reproduzido aqui porque o pacote mvadapter.utils importa nvdiffrast/triton (só usados para texturização).
    """
    import math

    import torch
    import torch.nn.functional as F

    az = torch.tensor([(a - 90) * math.pi / 180 for a in azimuths], dtype=torch.float32, device=device)
    pos = torch.stack([1.8 * torch.cos(az), 1.8 * torch.sin(az), torch.zeros_like(az)], dim=-1)
    up = torch.tensor([0, 0, 1], dtype=torch.float32, device=device).expand_as(pos)
    lookat = F.normalize(-pos, dim=-1)
    right = F.normalize(torch.cross(lookat, up, dim=-1), dim=-1)
    up = F.normalize(torch.cross(right, lookat, dim=-1), dim=-1)
    embeds = []
    for i in range(len(azimuths)):
        c2w = torch.eye(4, device=device)
        c2w[:3, :3] = torch.stack([right[i], up[i], -lookat[i]], dim=-1)
        c2w[:3, 3] = pos[i]
        w2c = c2w.inverse()
        w2c[1, :] *= -1  # blender -> opencv
        w2c[2, :] *= -1
        R, T = w2c[:3, :3], w2c[:3, 3]
        cam_pos = F.normalize(-R.T @ T, dim=0)
        view_dir = R.T @ torch.tensor([0, 0, 1.0], device=device)
        embeds.append(torch.cat([view_dir, cam_pos])[:, None, None].repeat(1, size, size))
    return ((torch.stack(embeds) + 1.0) / 2.0).clamp(0, 1)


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

        _ensure_path()
        from mvadapter.pipelines.pipeline_mvadapter_i2mv_sdxl import MVAdapterI2MVSDXLPipeline
        from mvadapter.schedulers.scheduling_shift_snr import ShiftSNRScheduler

        class _Pipe(MVAdapterI2MVSDXLPipeline):
            # os codificadores de texto ficam na CPU entre gerações; sem isto o diffusers deduziria
            # o dispositivo de execução a partir deles e criaria os latentes na CPU
            @property
            def _execution_device(self):
                return torch.device(settings.device)

        pipe = _Pipe.from_pretrained(
            "stabilityai/stable-diffusion-xl-base-1.0",
            vae=AutoencoderKL.from_pretrained("madebyollin/sdxl-vae-fp16-fix"),
        )
        pipe.scheduler = ShiftSNRScheduler.from_scheduler(pipe.scheduler, shift_mode="interpolated", shift_scale=8.0)
        pipe.init_custom_adapter(num_views=len(AZIMUTHS))
        pipe.load_custom_adapter("huanngzh/mv-adapter", weight_name="mvadapter_i2mv_sdxl.safetensors")
        # Tudo na GPU, como no script original (~13 GB). O offload do accelerate não serve: o hook copia os
        # cross_attention_kwargs e a passada de referência do MV-Adapter grava as features ali. Por isso o
        # Hunyuan e o segmentador são descarregados antes (ver main.generate_views); sem isso a VRAM
        # transborda para a RAM compartilhada e cada passo leva ~40 s.
        pipe.to(device=settings.device, dtype=torch.float16)
        pipe.cond_encoder.to(device=settings.device, dtype=torch.float16)
        pipe.enable_vae_slicing()
        self._pipe = pipe

    def unload(self) -> None:
        import torch

        self._pipe = None
        gc.collect()
        torch.cuda.empty_cache()

    def generate(self, front_rgba: Image.Image, p: ViewParams, progress=None) -> dict[str, Image.Image]:
        """Retorna {front,left,back,right, grid} — imagens RGB size×size.

        progress(stage, step, total): "load" | "encode" | "denoise" | "decode".
        """
        import torch

        progress = progress or (lambda *_: None)
        progress("load", 0, p.steps)
        self._load()
        progress("encode", 0, p.steps)
        pipe = self._pipe
        n = len(AZIMUTHS)
        control = _plucker_control(AZIMUTHS, p.size, settings.device)

        # codifica o texto e tira os codificadores (~1,6 GB) da GPU antes da UNet
        pipe.text_encoder.to(settings.device)
        pipe.text_encoder_2.to(settings.device)
        with torch.no_grad():
            pe, npe, ppe, nppe = pipe.encode_prompt(
                prompt=p.prompt, device=settings.device, num_images_per_prompt=1,
                do_classifier_free_guidance=True, negative_prompt=p.negative_prompt,
            )
        pipe.text_encoder.to("cpu")
        pipe.text_encoder_2.to("cpu")
        torch.cuda.empty_cache()
        ref = _square_on_gray(front_rgba, p.size)

        def _step_cb(_pipe, step, _t, kw):
            progress("decode" if step + 1 >= p.steps else "denoise", step + 1, p.steps)
            return kw

        progress("denoise", 0, p.steps)
        imgs = pipe(
            prompt_embeds=pe, negative_prompt_embeds=npe,
            pooled_prompt_embeds=ppe, negative_pooled_prompt_embeds=nppe,
            height=p.size, width=p.size,
            num_inference_steps=p.steps, guidance_scale=p.guidance_scale,
            num_images_per_prompt=n,
            control_image=control, control_conditioning_scale=1.0,
            reference_image=ref, reference_conditioning_scale=1.0,
            generator=torch.Generator(device=settings.device).manual_seed(p.seed),
            callback_on_step_end=_step_cb,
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
