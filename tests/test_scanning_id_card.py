"""Lectura de la cédula completa: ráfaga multi-frame y bloque id_card."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

import cv2
from test_scanning_service import (
    FakeContributorRepository,
    FakeFiscalRepository,
    _contributor,
)

# SQLModel necesita todos los modelos mapeados para resolver las relaciones.
import src.models.contributor  # noqa: F401
import src.models.face_template  # noqa: F401
import src.models.fiscal  # noqa: F401
import src.models.photo  # noqa: F401
import src.models.user  # noqa: F401
import src.models.visit  # noqa: F401
from src.models.contributor import Contributor
from src.models.fiscal import Fiscal
from src.services.scanning.ocr import OcrReading, OcrWord
from src.services.scanning.service import (
    ScanOutcome,
    ScanService,
)


def _card_image() -> bytes:
    """Dibuja una 'tarjeta' sintética suficiente para que OpenCV la decodifique."""
    canvas = np.full((640, 1000), 255, dtype=np.uint8)
    cv2.putText(
        canvas,
        "CEDULA DE IDENTIDAD",
        (40, 80),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.6,
        0,
        3,
        cv2.LINE_AA,
    )
    cv2.putText(
        canvas,
        "V-12.345.678",
        (40, 200),
        cv2.FONT_HERSHEY_SIMPLEX,
        2.4,
        0,
        5,
        cv2.LINE_AA,
    )
    ok, buffer = cv2.imencode(".jpg", canvas)
    assert ok
    return buffer.tobytes()


class FakeWordEngine:
    """Motor con read_words: devuelve palabras fijas con posición."""

    name = "fake-words"

    def __init__(
        self,
        words: list[OcrWord] | None = None,
        readings: list[OcrReading] | None = None,
    ) -> None:
        self._words = words or []
        self._readings = readings or []

    def available(self) -> bool:
        return True

    def read(self, image: Any, **kwargs: Any) -> list[OcrReading]:
        return list(self._readings)

    def read_words(self, image: Any, **kwargs: Any) -> list[OcrWord]:
        return list(self._words)


class FakeStripEngine:
    """Motor sin read_words: solo texto completo (fallback de franja)."""

    name = "fake-strip"

    def __init__(self, readings: list[OcrReading] | None = None) -> None:
        self._readings = readings or []

    def available(self) -> bool:
        return True

    def read(self, image: Any, **kwargs: Any) -> list[OcrReading]:
        return list(self._readings)


def _cedula_words() -> list[OcrWord]:
    return [
        OcrWord(
            text="CEDULA DE IDENTIDAD",
            confidence=0.92,
            box=(40, 30, 500, 60),
            engine="fake-words",
        ),
        OcrWord(
            text="V-12.345.678",
            confidence=0.93,
            box=(40, 120, 500, 80),
            engine="fake-words",
        ),
    ]


def _service(
    contributors: list[Contributor] | None = None,
    fiscals: list[Fiscal] | None = None,
    engine: Any = None,
) -> ScanService:
    return ScanService(
        db=None,  # type: ignore[arg-type]
        engine=engine,
        contributor_repo=FakeContributorRepository(contributors),
        fiscal_repo=FakeFiscalRepository(fiscals),
    )


@pytest.mark.asyncio
async def test_read_images_extracts_cedula_with_id_card_block() -> None:
    engine = FakeWordEngine(words=_cedula_words())
    service = _service([_contributor()], engine=engine)
    decision = await service.read_images(image_bytes_list=[_card_image()])

    assert decision.allow is True
    assert decision.outcome is ScanOutcome.REGISTERED_CONTRIBUTOR
    assert decision.identifier == "12345678"
    assert decision.id_card is not None
    assert decision.id_card.normalized == "V12345678"
    assert decision.id_card.formatted == "V-12.345.678"
    assert decision.id_card.nationality == "V"
    assert decision.id_card.frames_processed == 1


@pytest.mark.asyncio
async def test_read_images_consensus_counts_frames_that_agree() -> None:
    engine = FakeWordEngine(words=_cedula_words())
    service = _service([_contributor()], engine=engine)
    frames = [_card_image(), _card_image(), _card_image()]
    decision = await service.read_images(image_bytes_list=frames)

    assert decision.id_card is not None
    assert decision.id_card.frames_processed == 3
    assert decision.id_card.frames_agreed == 3


@pytest.mark.asyncio
async def test_read_images_skips_frames_that_do_not_decode() -> None:
    engine = FakeWordEngine(words=_cedula_words())
    service = _service([_contributor()], engine=engine)
    decision = await service.read_images(image_bytes_list=[b"no-es-una-imagen", _card_image()])
    assert decision.allow is True
    assert decision.id_card is not None
    assert decision.id_card.frames_processed == 1


@pytest.mark.asyncio
async def test_read_images_all_corrupt_frames_are_unreadable() -> None:
    service = _service([], engine=FakeWordEngine(words=_cedula_words()))
    decision = await service.read_images(image_bytes_list=[b"x", b"y"])
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.IMAGE_UNREADABLE


@pytest.mark.asyncio
async def test_read_images_unregistered_cedula_is_denied_with_reading() -> None:
    engine = FakeWordEngine(words=_cedula_words())
    service = _service([], engine=engine)
    decision = await service.read_images(image_bytes_list=[_card_image()])

    # La política OCR es fail-closed: sin ficha se deniega, pero la lectura
    # queda disponible para la confirmación del operador.
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.UNREGISTERED_IDENTIFIER
    assert decision.id_card is not None
    assert decision.id_card.normalized == "V12345678"


@pytest.mark.asyncio
async def test_read_images_cedula_stored_with_letter_prefix_still_matches() -> None:
    engine = FakeWordEngine(words=_cedula_words())
    contributor = _contributor(cedula="V-12345678")
    service = _service([contributor], engine=engine)
    decision = await service.read_images(image_bytes_list=[_card_image()])
    assert decision.allow is True
    assert decision.contributor is not None
    assert decision.contributor.id == contributor.id


@pytest.mark.asyncio
async def test_read_images_without_engine_reports_ocr_unavailable() -> None:
    service = _service([], engine=None)
    service._engine_resolved = True  # engine=None ya resuelto
    decision = await service.read_images(image_bytes_list=[_card_image()])
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.OCR_UNAVAILABLE


@pytest.mark.asyncio
async def test_read_images_falls_back_to_strip_pipeline_for_rif() -> None:
    """Un certificado RIF por este endpoint resuelve RIF, no cédula."""
    rif_words = [
        OcrWord(
            text="J-12345678-4",
            confidence=0.9,
            box=(40, 120, 500, 80),
            engine="fake-words",
        )
    ]
    engine = FakeWordEngine(
        words=rif_words,
        readings=[OcrReading(text="J-12345678-4", confidence=0.9, engine="fake-words")],
    )
    service = _service([_contributor()], engine=engine)
    decision = await service.read_images(image_bytes_list=[_card_image()])

    # La franja resuelve el RIF contra la ficha; la cédula sin letra nunca gana.
    assert decision.allow is True
    assert decision.identifier == "J-12345678-4"
    assert decision.identifier_kind.value == "rif"


@pytest.mark.asyncio
async def test_read_images_strip_only_engine_keeps_legacy_behavior() -> None:
    """Un motor sin read_words sigue el camino de franja existente."""
    engine = FakeStripEngine([OcrReading(text="12345678", confidence=0.92, engine="fake-strip")])
    service = _service([_contributor()], engine=engine)
    decision = await service.read_images(image_bytes_list=[_card_image()])
    assert decision.allow is True
    assert decision.identifier == "12345678"
    assert decision.id_card is None
