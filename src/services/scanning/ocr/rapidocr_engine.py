"""
Motor de OCR basado en RapidOCR (ONNXRuntime, PP-OCRv4).

A diferencia de Tesseract no depende de un binario del sistema: los modelos
ONNX viajan dentro del paquete, así que funciona igual en cualquier host
on-premise sin pasos de instalación extra.

Por qué existe además de Tesseract: la cédula laminada tiene fondo gris,
escudo en filigrana y reflejos del plástico. RapidOCR (detector DBNet +
reconocedor CRNN) tolera mucho mejor ese material que un OCR pensado para
papel, y además entrega cajas por palabra, que es lo que el extractor por
anclas de ``venezuela.py`` necesita.

El modelo se carga una sola vez por proceso: :func:`get_shared_engine` es
un singleton con ``lru_cache`` (la carga pesa varios segundos y no debe
repetirse por request). La inferencia corre fuera del event loop (el
servicio la invoca con ``run_in_threadpool``).
"""

from __future__ import annotations

import functools
import os

import numpy as np

from ..preprocessing import ImageDecodeError
from .base import OcrEngineUnavailable, OcrReading, OcrWord


def _ensure_bgr(image: np.ndarray) -> np.ndarray:
    """RapidOCR espera un lienzo BGR de 3 canales; aceptamos grises también."""
    import cv2

    if image.ndim == 2:
        return cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
    if image.ndim == 3 and image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return image


def _quad_to_xywh(points: list[list[float]]) -> tuple[int, int, int, int]:
    """Caja 4-puntos de PP-OCR -> (x, y, ancho, alto) axis-aligned."""
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    return (round(x0), round(y0), round(x1 - x0), round(y1 - y0))


class RapidOcrEngine:
    """Lectura óptica con RapidOCR; entrega texto completo y palabras con caja."""

    name = "rapidocr"

    def __init__(self, model_dir: str | None = None) -> None:
        self._model_dir = model_dir
        self._engine = None

    def available(self) -> bool:
        """El motor está disponible si el paquete y sus modelos cargan."""
        try:
            self._load()
        except OcrEngineUnavailable:
            return False
        return True

    # -- carga perezosa del modelo ------------------------------------------------

    def _load(self):
        if self._engine is not None:
            return self._engine
        try:
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:  # pragma: no cover - depende del entorno
            raise OcrEngineUnavailable(
                "rapidocr-onnxruntime no está instalado en el servidor"
            ) from exc

        kwargs: dict[str, object] = {}
        if self._model_dir:
            # Modelos externos opcionales: el directorio debe traer los tres
            # archivos ONNX de detección, clasificación y reconocimiento.
            from pathlib import Path

            base = Path(self._model_dir)
            names = {
                "det_model_path": "ch_PP-OCRv4_det_infer.onnx",
                "cls_model_path": "ch_ppocr_mobile_v2.0_cls_infer.onnx",
                "rec_model_path": "ch_PP-OCRv4_rec_infer.onnx",
            }
            for key, filename in names.items():
                candidate = base / filename
                if candidate.exists():
                    kwargs[key] = str(candidate)

        try:
            self._engine = RapidOCR(**kwargs)
        except Exception as exc:  # la carga del modelo puede fallar de mil formas
            raise OcrEngineUnavailable(f"RapidOCR no pudo cargar sus modelos: {exc}") from exc
        return self._engine

    def warmup(self) -> None:
        """Fuerza la carga del modelo (se llama en el lifespan, no por request)."""
        engine = self._load()
        try:
            engine(np.zeros((8, 8, 3), dtype=np.uint8))
        except Exception:  # noqa: BLE001, S110 - el warm-up nunca tumba el arranque
            pass

    # -- lectura -----------------------------------------------------------------

    def _infer(self, image: np.ndarray) -> list[tuple[str, float, tuple[int, int, int, int]]]:
        """Corre el pipeline y devuelve (texto, confianza, caja) por línea."""
        engine = self._load()
        bgr = _ensure_bgr(image)
        if bgr.size == 0:
            raise ImageDecodeError("La imagen no tiene dimensiones utilizables")
        try:
            result, _elapsed = engine(bgr)
        except Exception as exc:  # errores de inferencia onnx variados
            raise OcrEngineUnavailable(f"RapidOCR falló durante la inferencia: {exc}") from exc
        if not result:
            return []

        detected: list[tuple[str, float, tuple[int, int, int, int]]] = []
        for item in result:
            if not item or len(item) < 3:
                continue
            box_points, text, score = item[0], item[1], item[2]
            if not text:
                continue
            detected.append((str(text), float(score or 0.0), _quad_to_xywh(box_points)))
        return detected

    def read(
        self,
        image: np.ndarray,
        *,
        whitelist: str = "",
        lang: str = "spa+eng",
        psm_modes: tuple[int, ...] = (6, 11),
    ) -> list[OcrReading]:
        """Lectura de la imagen completa: una sola lectura con confianza media."""
        detected = self._infer(image)
        if not detected:
            return []
        text = " ".join(part for part, _, _ in detected).strip()
        if not text:
            return []
        average = sum(score for _, score, _ in detected) / len(detected)
        return [
            OcrReading(
                text=text,
                confidence=max(0.0, min(1.0, average)),
                engine=self.name,
            )
        ]

    def read_words(
        self,
        image: np.ndarray,
        *,
        whitelist: str = "",
        lang: str = "spa+eng",
        psm_modes: tuple[int, ...] = (6, 11),
    ) -> list[OcrWord]:
        """Palabras/líneas detectadas con su caja, para el extractor por anclas."""
        return [
            OcrWord(text=text, confidence=score, box=box, engine=self.name)
            for text, score, box in self._infer(image)
        ]


def build_engine() -> RapidOcrEngine:
    """Construye el motor usando la configuración del entorno."""
    model_dir = os.getenv("SCAN_OCR_MODEL_DIR", "").strip()
    return RapidOcrEngine(model_dir or None)


@functools.lru_cache(maxsize=1)
def get_shared_engine() -> RapidOcrEngine:
    """
    Singleton del motor: los modelos ONNX pesan y cargarlos por request sería
    inaceptable. La primera llamada carga; las siguientes reusan la instancia.
    """
    engine = build_engine()
    engine.warmup()
    return engine
