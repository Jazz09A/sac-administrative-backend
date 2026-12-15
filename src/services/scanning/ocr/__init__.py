"""
Selección del motor de OCR según la configuración del servidor.

- ``SCAN_OCR_ENGINE=auto``      → RapidOCR si está, si no Tesseract, si no el motor interno.
- ``SCAN_OCR_ENGINE=rapidocr``  → solo RapidOCR (falla si no está).
- ``SCAN_OCR_ENGINE=tesseract`` → solo Tesseract (falla si no está).
- ``SCAN_OCR_ENGINE=builtin``   → solo el motor interno sin dependencias.
- ``SCAN_OCR_ENGINE=off``       → el módulo de escaneo no lee texto.

RapidOCR se comparte a nivel proceso (:func:`get_shared_engine`): los
modelos ONNX se cargan una sola vez. Tesseract y el builtin son baratos de
construir, así que se instancian por llamada como siempre.
"""

from __future__ import annotations

import os

from .base import OcrEngine, OcrEngineUnavailable, OcrReading, OcrWord, WordOcrEngine
from .builtin_engine import BuiltinOcrEngine
from .rapidocr_engine import RapidOcrEngine, get_shared_engine
from .tesseract_engine import TesseractEngine

__all__ = [
    "BuiltinOcrEngine",
    "OcrEngine",
    "OcrEngineUnavailable",
    "OcrReading",
    "OcrWord",
    "RapidOcrEngine",
    "TesseractEngine",
    "WordOcrEngine",
    "build_ocr_engine",
    "get_shared_engine",
]


def _rapidocr() -> RapidOcrEngine:
    """Motor compartido: puede lanzar OcrEngineUnavailable si no carga."""
    return get_shared_engine()


def build_ocr_engine() -> OcrEngine | None:
    """Devuelve el motor configurado, o ``None`` si el escaneo OCR está apagado."""
    mode = (os.getenv("SCAN_OCR_ENGINE") or "auto").strip().lower()

    if mode == "off":
        return None

    if mode == "builtin":
        return BuiltinOcrEngine()

    if mode == "rapidocr":
        rapidocr = _rapidocr()
        if not rapidocr.available():
            raise OcrEngineUnavailable("SCAN_OCR_ENGINE=rapidocr pero el motor no está disponible")
        return rapidocr

    if mode == "tesseract":
        tesseract = TesseractEngine(
            os.getenv("SCAN_OCR_TESSERACT_CMD", "").strip() or None,
            os.getenv("SCAN_OCR_TESSDATA_DIR", "").strip() or None,
        )
        if not tesseract.available():
            raise OcrEngineUnavailable(
                "SCAN_OCR_ENGINE=tesseract pero el binario de tesseract no está disponible"
            )
        return tesseract

    # auto: RapidOCR primero (mejor en tarjeta laminada), luego Tesseract,
    # luego el motor interno. Un motor que no carga no tumba al siguiente.
    try:
        rapidocr = _rapidocr()
        if rapidocr.available():
            return rapidocr
    except OcrEngineUnavailable:
        pass

    tesseract = TesseractEngine(
        os.getenv("SCAN_OCR_TESSERACT_CMD", "").strip() or None,
        os.getenv("SCAN_OCR_TESSDATA_DIR", "").strip() or None,
    )
    if tesseract.available():
        return tesseract

    builtin = BuiltinOcrEngine()
    return builtin if builtin.available() else None
