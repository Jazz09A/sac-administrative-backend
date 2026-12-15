"""Seleccion del motor de OCR e invocacion del binario de Tesseract."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.services.scanning.ocr import (
    BuiltinOcrEngine,
    OcrEngineUnavailable,
    RapidOcrEngine,
    TesseractEngine,
    build_ocr_engine,
)


def test_build_engine_returns_none_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCAN_OCR_ENGINE", "off")
    assert build_ocr_engine() is None


def test_build_engine_prefers_rapidocr_in_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    """`auto` elige RapidOCR cuando el motor carga (orden: rapidocr → tesseract → builtin)."""

    class _AvailableRapidOcr(RapidOcrEngine):
        def available(self) -> bool:  # sin cargar los modelos ONNX en el test
            return True

    monkeypatch.setenv("SCAN_OCR_ENGINE", "auto")
    monkeypatch.setattr(
        "src.services.scanning.ocr.get_shared_engine",
        lambda: _AvailableRapidOcr(),
    )
    engine = build_ocr_engine()
    assert isinstance(engine, RapidOcrEngine)


def test_build_engine_falls_back_to_builtin_without_tesseract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`auto` cae al motor interno si RapidOCR no carga y Tesseract no existe."""
    monkeypatch.setenv("SCAN_OCR_ENGINE", "auto")
    monkeypatch.setenv("SCAN_OCR_TESSERACT_CMD", "/no/existe/tesseract")

    def _no_rapidocr() -> RapidOcrEngine:
        raise OcrEngineUnavailable("sin modelos")

    monkeypatch.setattr("src.services.scanning.ocr.get_shared_engine", _no_rapidocr)
    engine = build_ocr_engine()
    assert isinstance(engine, BuiltinOcrEngine)


def test_build_engine_uses_tesseract_when_rapidocr_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`auto` usa Tesseract cuando RapidOCR no está disponible."""

    def _no_rapidocr() -> RapidOcrEngine:
        raise OcrEngineUnavailable("sin modelos")

    monkeypatch.setenv("SCAN_OCR_ENGINE", "auto")
    monkeypatch.delenv("SCAN_OCR_TESSERACT_CMD", raising=False)
    monkeypatch.setattr("src.services.scanning.ocr.get_shared_engine", _no_rapidocr)
    engine = build_ocr_engine()
    expected = TesseractEngine if TesseractEngine().available() else BuiltinOcrEngine
    assert isinstance(engine, expected)


def test_build_engine_raises_when_tesseract_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SCAN_OCR_ENGINE", "tesseract")
    monkeypatch.setenv("SCAN_OCR_TESSERACT_CMD", "/no/existe/tesseract")
    with pytest.raises(OcrEngineUnavailable):
        build_ocr_engine()


def test_read_raises_when_the_binary_is_missing() -> None:
    engine = TesseractEngine("/no/existe/tesseract")
    with pytest.raises(OcrEngineUnavailable):
        engine.read(None, whitelist="0123456789")  # type: ignore[arg-type]


def test_run_invokes_tesseract_with_the_whitelist(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}

    def fake_run(args, **kwargs):  # type: ignore[no-untyped-def]
        captured["args"] = args
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=b"level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t"
            b"left\ttop\twidth\theight\tconf\ttext\n"
            b"5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t88.0\t12345678\n",
            stderr=b"",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    engine = TesseractEngine("/usr/bin/tesseract")
    source = tmp_path / "frame.png"
    source.write_bytes(b"png")

    tsv = engine._run(
        "/usr/bin/tesseract",
        source,
        whitelist="0123456789-",
        lang="spa",
        psm=6,
    )
    reading = engine._parse_tsv(tsv)

    assert reading is not None
    assert reading.text == "12345678"
    args = captured["args"]
    assert isinstance(args, list)
    assert "--psm" in args and "6" in args
    assert any(str(part).startswith("tessedit_char_whitelist=") for part in args)
    assert "tsv" in args


def test_run_raises_when_tesseract_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args, **kwargs):  # type: ignore[no-untyped-def]
        return subprocess.CompletedProcess(args=args, returncode=1, stdout=b"", stderr=b"boom")

    monkeypatch.setattr(subprocess, "run", fake_run)

    engine = TesseractEngine("/usr/bin/tesseract")
    with pytest.raises(OcrEngineUnavailable):
        engine._run("/usr/bin/tesseract", Path("/tmp/frame.png"), whitelist="0", lang="spa", psm=6)


def test_languages_returns_empty_when_the_binary_is_missing() -> None:
    engine = TesseractEngine("/no/existe/tesseract")
    assert engine.languages() == ()


def test_resolve_lang_keeps_the_requested_when_nothing_is_installed() -> None:
    engine = TesseractEngine("/usr/bin/tesseract")
    engine._languages = ()
    assert engine._resolve_lang("spa+eng") == "spa+eng"
