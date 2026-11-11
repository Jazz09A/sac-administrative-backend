"""Preprocesamiento de imagen y motores de OCR del módulo de escaneo."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

import cv2

from src.services.scanning.ocr import BuiltinOcrEngine, OcrReading, TesseractEngine
from src.services.scanning.preprocessing import (
    ImageDecodeError,
    binarize,
    decode_gray,
    deskew,
    encode_png,
    prepare_for_ocr,
)

WHITELIST = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"


def render_text(text: str, *, width: int = 1600, height: int = 260) -> bytes:
    """Dibuja texto negro sobre fondo blanco y devuelve un JPEG."""
    canvas = np.full((height, width), 255, dtype=np.uint8)
    cv2.putText(
        canvas,
        text,
        (40, height // 2),
        cv2.FONT_HERSHEY_SIMPLEX,
        3.2,
        0,
        5,
        cv2.LINE_AA,
    )
    ok, buffer = cv2.imencode(".jpg", canvas)
    assert ok
    return buffer.tobytes()


def test_decode_gray_rejects_garbage() -> None:
    with pytest.raises(ImageDecodeError):
        decode_gray(b"no-es-una-imagen")
    with pytest.raises(ImageDecodeError):
        decode_gray(b"")


def test_decode_gray_returns_single_channel() -> None:
    gray = decode_gray(render_text("12345678"))
    assert gray.ndim == 2
    assert gray.dtype == np.uint8


def test_binarize_produces_extreme_black_and_white() -> None:
    gray = decode_gray(render_text("12345678"))
    variants = binarize(gray)
    assert len(variants) == 2
    for variant in variants:
        unique = set(np.unique(variant).tolist())
        assert unique <= {0, 255}


def test_deskew_keeps_upright_text_untouched() -> None:
    gray = decode_gray(render_text("12345678"))
    assert np.array_equal(deskew(gray), gray)


def test_prepare_for_ocr_returns_gray_and_binary_variants() -> None:
    gray, variants = prepare_for_ocr(render_text("J-12345678-4"))
    assert gray.ndim == 2
    assert len(variants) == 2
    for variant in variants:
        assert set(np.unique(variant).tolist()) <= {0, 255}


def test_prepare_for_ocr_rejects_tiny_images() -> None:
    canvas = np.full((10, 10), 255, dtype=np.uint8)
    ok, buffer = cv2.imencode(".jpg", canvas)
    assert ok
    with pytest.raises(ImageDecodeError):
        prepare_for_ocr(buffer.tobytes())


def test_encode_png_round_trip() -> None:
    gray = decode_gray(render_text("12345678"))
    payload = encode_png(gray)
    assert payload[:8] == b"\x89PNG\r\n\x1a\n"
    assert decode_gray(payload).shape == gray.shape


def test_builtin_engine_reads_a_cedula() -> None:
    _, variants = prepare_for_ocr(render_text("12345678"))
    readings = BuiltinOcrEngine().read(variants[0], whitelist=WHITELIST)
    assert readings
    assert readings[0].text == "12345678"
    assert readings[0].engine == "builtin"
    assert 0 < readings[0].confidence <= 1


def test_builtin_engine_reads_a_rif_with_dashes() -> None:
    _, variants = prepare_for_ocr(render_text("J-12345678-4"))
    readings = BuiltinOcrEngine().read(variants[0], whitelist=WHITELIST)
    assert readings
    assert readings[0].text == "J-12345678-4"


def test_builtin_engine_ignores_text_without_identifiers() -> None:
    _, variants = prepare_for_ocr(render_text("NOMBRE JUAN"))
    readings = BuiltinOcrEngine().read(variants[0], whitelist=WHITELIST)
    assert all("J" not in reading.text for reading in readings)


def test_tesseract_engine_reports_availability() -> None:
    engine = TesseractEngine("/ruta/que/no/existe")
    assert engine.available() is False


def test_tesseract_engine_parses_the_tsv_output() -> None:
    tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
        "left\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t10\t20\t100\t40\t92.5\t12345678\n"
    )
    reading = TesseractEngine._parse_tsv(tsv)
    assert reading is not None
    assert reading.text == "12345678"
    assert reading.confidence == pytest.approx(0.925)
    assert reading.engine == "tesseract"


def test_tesseract_engine_ignores_empty_tsv() -> None:
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    assert TesseractEngine._parse_tsv(header) is None


def test_tesseract_engine_resolves_the_language_to_the_installed_ones() -> None:
    engine = TesseractEngine()
    engine._languages = ("spa",)
    assert engine._resolve_lang("spa+eng") == "spa"
    engine._languages = ("spa", "eng")
    assert engine._resolve_lang("spa+eng") == "spa+eng"


def test_ocr_reading_serializes_its_confidence() -> None:
    reading = OcrReading(text="12345678", confidence=0.5, engine="fake")
    assert reading.as_dict() == {
        "text": "12345678",
        "confidence": 0.5,
        "engine": "fake",
    }
