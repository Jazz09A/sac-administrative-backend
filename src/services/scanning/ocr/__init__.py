"""
Selección del motor de OCR según la configuración del servidor.

- ``SCAN_OCR_ENGINE=auto``      → Tesseract si está, si no el motor interno.
- ``SCAN_OCR_ENGINE=tesseract`` → solo Tesseract (falla si no está).
- ``SCAN_OCR_ENGINE=builtin``   → solo el motor interno sin dependencias.
- ``SCAN_OCR_ENGINE=off``       → el módulo de escaneo no lee texto.
"""

from __future__ import annotations

import os

from .base import OcrEngine, OcrEngineUnavailable, OcrReading
from .builtin_engine import BuiltinOcrEngine
from .tesseract_engine import TesseractEngine

__all__ = [
    "BuiltinOcrEngine",
    "OcrEngine",
    "OcrEngineUnavailable",
    "OcrReading",
    "TesseractEngine",
    "build_ocr_engine",
]


def build_ocr_engine() -> OcrEngine | None:
    """Devuelve el motor configurado, o ``None`` si el escaneo OCR está apagado."""
    mode = (os.getenv("SCAN_OCR_ENGINE") or "auto").strip().lower()

    if mode == "off":
        return None

    if mode == "builtin":
        return BuiltinOcrEngine()

    tesseract = TesseractEngine(
        os.getenv("SCAN_OCR_TESSERACT_CMD", "").strip() or None,
        os.getenv("SCAN_OCR_TESSDATA_DIR", "").strip() or None,
    )
    if tesseract.available():
        return tesseract

    if mode == "tesseract":
        raise OcrEngineUnavailable(
            "SCAN_OCR_ENGINE=tesseract pero el binario de tesseract no está disponible"
        )

    builtin = BuiltinOcrEngine()
    return builtin if builtin.available() else None
