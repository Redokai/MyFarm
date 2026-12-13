"""Seleção do objeto na foto antes da geração 3D.

- SAM 2: máscara a partir de cliques (+/-) e/ou caixa.
- GroundingDINO: acha a caixa do objeto a partir de um texto; o texto em português
  é traduzido para inglês com MarianMT (os detectores entendem melhor inglês).
Tudo local, via transformers. Modelos carregados sob demanda e mantidos em memória.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

from ..config import settings

SAM_ID = "facebook/sam2.1-hiera-large"
DINO_ID = "IDEA-Research/grounding-dino-base"
MT_ID = "Helsinki-NLP/opus-mt-ROMANCE-en"


@dataclass
class Detection:
    box: list[float]  # x0, y0, x1, y1 em pixels da imagem original
    score: float
    label: str


class Segmenter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sam = None
        self._dino = None
        self._mt = None

    # ---------------------------------------------------------- carregamento
    def _load_sam(self):
        if self._sam is None:
            import torch
            from transformers import Sam2Model, Sam2Processor

            proc = Sam2Processor.from_pretrained(SAM_ID)
            model = Sam2Model.from_pretrained(SAM_ID, torch_dtype=torch.float32).to(settings.device).eval()
            self._sam = (proc, model)
        return self._sam

    def _load_dino(self):
        if self._dino is None:
            from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor

            proc = AutoProcessor.from_pretrained(DINO_ID)
            model = AutoModelForZeroShotObjectDetection.from_pretrained(DINO_ID).to(settings.device).eval()
            self._dino = (proc, model)
        return self._dino

    def _load_mt(self):
        if self._mt is None:
            from transformers import MarianMTModel, MarianTokenizer

            tok = MarianTokenizer.from_pretrained(MT_ID)
            model = MarianMTModel.from_pretrained(MT_ID).eval()  # CPU basta
            self._mt = (tok, model)
        return self._mt

    # ---------------------------------------------------------- texto
    def translate(self, text: str) -> str:
        text = text.strip()
        if not text:
            return text
        try:
            import torch

            tok, model = self._load_mt()
            with torch.no_grad():
                out = model.generate(**tok([text], return_tensors="pt"), max_new_tokens=60)
            return tok.decode(out[0], skip_special_tokens=True).strip()
        except Exception:  # noqa: BLE001 - sem tradução, usa o texto original
            return text

    def detect(self, image: Image.Image, text: str, threshold: float = 0.25) -> tuple[str, list[Detection]]:
        import torch

        query = self.translate(text)
        prompt = query.lower().rstrip(".") + "."
        with self._lock:
            proc, model = self._load_dino()
            rgb = image.convert("RGB")
            inputs = proc(images=rgb, text=prompt, return_tensors="pt").to(settings.device)
            with torch.no_grad():
                out = model(**inputs)
            res = proc.post_process_grounded_object_detection(
                out, inputs.input_ids, threshold=threshold, text_threshold=threshold, target_sizes=[rgb.size[::-1]]
            )[0]
        labels = res.get("text_labels") or res.get("labels") or []
        dets = [
            Detection([round(float(v), 1) for v in b], round(float(s), 3), str(l))
            for b, s, l in zip(res["boxes"].tolist(), res["scores"].tolist(), labels)
        ]
        dets.sort(key=lambda d: d.score, reverse=True)
        return query, dets

    # ---------------------------------------------------------- máscara
    def segment(
        self,
        image: Image.Image,
        points: list[tuple[float, float, int]] | None = None,
        box: list[float] | None = None,
    ) -> np.ndarray:
        """points: (x, y, 1=incluir | 0=excluir). Retorna máscara bool HxW."""
        import torch

        if not points and not box:
            raise ValueError("Informe ao menos um clique ou uma caixa")
        rgb = image.convert("RGB")
        kw: dict = {}
        if points:
            kw["input_points"] = [[[[float(x), float(y)] for x, y, _ in points]]]
            kw["input_labels"] = [[[int(l) for _, _, l in points]]]
        if box:
            kw["input_boxes"] = [[[float(v) for v in box]]]
        with self._lock:
            proc, model = self._load_sam()
            inputs = proc(images=rgb, return_tensors="pt", **kw).to(settings.device)
            with torch.no_grad():
                # com um único clique, várias hipóteses ajudam; escolhe a de maior IoU previsto
                multi = bool(points) and len(points) == 1 and not box
                out = model(**inputs, multimask_output=multi)
            masks = proc.post_process_masks(out.pred_masks.cpu(), inputs["original_sizes"])[0]  # [obj, n, H, W]
            m = masks[0]
            if m.shape[0] > 1:
                best = int(out.iou_scores[0, 0].argmax().item())
                m = m[best]
            else:
                m = m[0]
        return _clean_mask(m.numpy().astype(bool))


def _clean_mask(mask: np.ndarray) -> np.ndarray:
    """Mantém o maior componente (e os que tocam nele) e fecha furinhos."""
    import cv2

    m = mask.astype(np.uint8)
    n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n > 2:
        areas = stats[1:, cv2.CC_STAT_AREA]
        biggest = areas.max()
        keep = [i + 1 for i, a in enumerate(areas) if a >= 0.05 * biggest]
        m = np.isin(lab, keep).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    return m.astype(bool)


def cutout(image: Image.Image, mask: np.ndarray, pad: float = 0.12, size: int = 1024) -> Image.Image:
    """Objeto recortado em RGBA, centralizado num quadrado com margem (formato que o Hunyuan3D espera)."""
    rgba = image.convert("RGBA")
    alpha = Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))
    rgba.putalpha(alpha)
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        raise ValueError("Máscara vazia")
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    obj = rgba.crop((x0, y0, x1, y1))
    side = int(max(obj.size) * (1 + 2 * pad))
    canvas = Image.new("RGBA", (side, side), (255, 255, 255, 0))
    canvas.paste(obj, ((side - obj.width) // 2, (side - obj.height) // 2), obj)
    return canvas.resize((size, size), Image.LANCZOS)


def overlay(image: Image.Image, mask: np.ndarray, points=None, box=None, max_side: int = 1400) -> Image.Image:
    """Prévia: fora da máscara escurecido, contorno laranja, cliques e caixa desenhados."""
    import cv2

    rgb = np.array(image.convert("RGB")).astype(np.float32)
    m = mask.astype(bool)
    out = rgb.copy()
    out[~m] = out[~m] * 0.3
    tint = np.array([217, 130, 43], np.float32)
    out[m] = out[m] * 0.75 + tint * 0.25
    out = out.astype(np.uint8)
    contours, _ = cv2.findContours(m.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    t = max(2, int(max(out.shape[:2]) / 400))
    cv2.drawContours(out, contours, -1, (255, 160, 60), t)
    if box:
        cv2.rectangle(out, (int(box[0]), int(box[1])), (int(box[2]), int(box[3])), (80, 170, 255), t)
    for x, y, l in points or []:
        cv2.circle(out, (int(x), int(y)), t * 4, (60, 200, 90) if l else (230, 60, 60), -1)
        cv2.circle(out, (int(x), int(y)), t * 4, (255, 255, 255), max(1, t // 2))
    img = Image.fromarray(out)
    img.thumbnail((max_side, max_side))
    return img


def _segmenter_unload(self: "Segmenter") -> None:
    """Libera a GPU (os modelos voltam a carregar sob demanda na próxima seleção)."""
    import gc

    import torch

    with self._lock:
        self._sam = self._dino = None
        gc.collect()
        torch.cuda.empty_cache()


Segmenter.unload = _segmenter_unload

_segmenter: Segmenter | None = None


def get_segmenter() -> Segmenter:
    global _segmenter
    if _segmenter is None:
        _segmenter = Segmenter()
    return _segmenter
