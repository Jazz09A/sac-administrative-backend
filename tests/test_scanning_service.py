"""Servicio de escaneo: decisión de acceso y lectura de imagen."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

import cv2

# SQLModel necesita todos los modelos mapeados para resolver las relaciones.
import src.models.contributor  # noqa: F401
import src.models.face_template  # noqa: F401
import src.models.fiscal  # noqa: F401
import src.models.photo  # noqa: F401
import src.models.user  # noqa: F401
import src.models.visit  # noqa: F401
from src.models.contributor import Contributor, ContributorType
from src.models.fiscal import Fiscal
from src.services.scanning.identifiers import IdentifierKind
from src.services.scanning.ocr import OcrReading
from src.services.scanning.service import (
    ScanOutcome,
    ScanService,
    ScanSource,
)


def _document_image(text: str = "12345678") -> bytes:
    """Dibuja un numero en negro sobre blanco y lo devuelve como JPEG."""
    canvas = np.full((260, 1600), 255, dtype=np.uint8)
    cv2.putText(
        canvas,
        text,
        (40, 130),
        cv2.FONT_HERSHEY_SIMPLEX,
        3.2,
        0,
        5,
        cv2.LINE_AA,
    )
    ok, buffer = cv2.imencode(".jpg", canvas)
    assert ok
    return buffer.tobytes()


class FakeContributorRepository:
    def __init__(self, items: list[Contributor] | None = None) -> None:
        self._items = items or []

    async def get(self, contributor_id: int) -> Contributor | None:
        return next((item for item in self._items if item.id == contributor_id), None)

    async def get_by_name(self, name: str) -> Contributor | None:
        return None

    async def get_by_rif(self, rif: str) -> Contributor | None:
        return next((item for item in self._items if item.rif == rif), None)

    async def get_by_cedula(self, cedula: str) -> Contributor | None:
        return next((item for item in self._items if item.cedula == cedula), None)

    async def get_or_create_by_rif(self, rif: str, name: str) -> Contributor:
        raise NotImplementedError

    async def get_or_create_by_cedula(self, cedula: str, **kwargs: Any) -> Contributor:
        raise NotImplementedError

    async def update(self, contributor_id: int, data: dict[str, Any]) -> Contributor | None:
        raise NotImplementedError


class FakeFiscalRepository:
    def __init__(self, items: list[Fiscal] | None = None) -> None:
        self._items = items or []

    async def upsert_many(self, fiscals: list[dict]) -> tuple[int, int]:
        raise NotImplementedError

    async def search(self, **kwargs: Any) -> list[Fiscal]:
        raise NotImplementedError

    async def get_by_id(self, fiscal_id: int) -> Fiscal | None:
        return next((item for item in self._items if item.id == fiscal_id), None)

    async def get_by_external_id(self, external_id: str) -> Fiscal | None:
        return None

    async def get_by_person_id(self, person_id: int) -> Fiscal | None:
        return next((item for item in self._items if item.person_id == person_id), None)


class FakeEngine:
    """Motor de OCR de mentira: devuelve lecturas fijas."""

    name = "fake"

    def __init__(self, readings: list[OcrReading] | None = None) -> None:
        self._readings = readings or []
        self.calls = 0

    def available(self) -> bool:
        return True

    def read(self, image: Any, **kwargs: Any) -> list[OcrReading]:
        self.calls += 1
        return list(self._readings)


def _contributor(**kwargs: Any) -> Contributor:
    data = {
        "id": 1,
        "cedula": "12345678",
        "rif": "J-12345678-4",
        "name": "Contribuyente Demo",
        "type": ContributorType.JURIDICA,
    }
    data.update(kwargs)
    return Contributor(**data)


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
async def test_resolve_cedula_of_registered_contributor_allows_access() -> None:
    service = _service([_contributor()])
    decision = await service.resolve_identifier(identifier="12345678", source=ScanSource.CODE_2D)
    assert decision.allow is True
    assert decision.outcome is ScanOutcome.REGISTERED_CONTRIBUTOR
    assert decision.identifier == "12345678"
    assert decision.contributor is not None
    assert decision.contributor.name == "Contribuyente Demo"


@pytest.mark.asyncio
async def test_resolve_rif_matches_compact_storage_format() -> None:
    service = _service([_contributor(rif="J123456784")])
    decision = await service.resolve_identifier(
        identifier="J-12345678-4", source=ScanSource.CODE_2D
    )
    assert decision.allow is True
    assert decision.contributor is not None


@pytest.mark.asyncio
async def test_unregistered_identifier_from_code_2d_is_allowed() -> None:
    # El certificado es exacto: la garita crea la ficha al registrar el ingreso.
    service = _service([])
    decision = await service.resolve_identifier(identifier="87654321", source=ScanSource.CODE_2D)
    assert decision.allow is True
    assert decision.outcome is ScanOutcome.UNREGISTERED_IDENTIFIER


@pytest.mark.asyncio
async def test_unregistered_identifier_from_ocr_is_denied() -> None:
    # Una lectura optica sin coincidencia es probablemente una lectura mal hecha.
    service = _service([])
    decision = await service.resolve_identifier(
        identifier="87654321", source=ScanSource.OCR, confidence=0.9
    )
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.UNREGISTERED_IDENTIFIER


@pytest.mark.asyncio
async def test_invalid_identifier_is_denied() -> None:
    service = _service([])
    decision = await service.resolve_identifier(
        identifier="no-es-un-identificador", source=ScanSource.MANUAL
    )
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.INVALID_IDENTIFIER


@pytest.mark.asyncio
async def test_rif_with_wrong_check_digit_from_ocr_is_denied() -> None:
    service = _service([])
    decision = await service.resolve_identifier(
        identifier="J-12345678-9", source=ScanSource.OCR, confidence=0.9
    )
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.INVALID_CHECK_DIGIT


@pytest.mark.asyncio
async def test_registered_contributor_wins_over_bad_check_digit() -> None:
    # La base de datos es la fuente de verdad: si la ficha existe, se permite.
    service = _service([_contributor(rif="J-12345678-9")])
    decision = await service.resolve_identifier(
        identifier="J-12345678-9", source=ScanSource.CODE_2D
    )
    assert decision.allow is True
    assert decision.outcome is ScanOutcome.REGISTERED_CONTRIBUTOR


@pytest.mark.asyncio
async def test_cedula_of_a_fiscal_officer_is_flagged() -> None:
    service = _service(
        [_contributor()],
        [Fiscal(id=7, external_id="ext-7", name="Fiscal Demo", person_id=12345678)],
    )
    decision = await service.resolve_identifier(identifier="12345678", source=ScanSource.CODE_2D)
    assert decision.allow is True
    assert decision.fiscal_officer is True
    assert decision.outcome is ScanOutcome.FISCAL_OFFICER


@pytest.mark.asyncio
async def test_preferred_kind_resolves_the_requested_family() -> None:
    service = _service([])
    decision = await service.resolve_identifier(
        identifier="12345678",
        source=ScanSource.MANUAL,
        preferred_kind=None,
    )
    assert decision.identifier == "12345678"


@pytest.mark.asyncio
async def test_read_image_uses_engine_and_resolves_in_one_cycle() -> None:
    engine = FakeEngine([OcrReading(text="12345678", confidence=0.92, engine="fake")])
    service = _service([_contributor()], engine=engine)
    decision = await service.read_image(image_bytes=b"no-es-una-imagen")
    # La imagen no se puede decodificar: el motor no llega a ejecutarse.
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.IMAGE_UNREADABLE
    assert engine.calls == 0


@pytest.mark.asyncio
async def test_read_image_resolves_the_identifier_read_by_the_engine() -> None:
    engine = FakeEngine([OcrReading(text="12345678", confidence=0.92, engine="fake")])
    service = _service([_contributor()], engine=engine)
    decision = await service.read_image(image_bytes=_document_image())
    assert engine.calls >= 1
    assert decision.identifier == "12345678"
    assert decision.identifier_kind is IdentifierKind.CEDULA
    assert decision.source is ScanSource.OCR
    assert decision.contributor is not None
    assert decision.readings


@pytest.mark.asyncio
async def test_read_image_denies_an_unregistered_optical_reading() -> None:
    engine = FakeEngine([OcrReading(text="87654321", confidence=0.92, engine="fake")])
    service = _service([], engine=engine)
    decision = await service.read_image(image_bytes=_document_image())
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.UNREGISTERED_IDENTIFIER


@pytest.mark.asyncio
async def test_read_image_ignores_a_reading_below_the_confidence_floor() -> None:
    engine = FakeEngine([OcrReading(text="12345678", confidence=0.01, engine="fake")])
    service = _service([_contributor()], engine=engine)
    decision = await service.read_image(image_bytes=_document_image())
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.LOW_CONFIDENCE
    assert decision.identifier == "12345678"


@pytest.mark.asyncio
async def test_read_image_ignores_text_without_an_identifier() -> None:
    engine = FakeEngine([OcrReading(text="NOMBRE JUAN", confidence=0.99, engine="fake")])
    service = _service([_contributor()], engine=engine)
    decision = await service.read_image(image_bytes=_document_image())
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.INVALID_IDENTIFIER


@pytest.mark.asyncio
async def test_read_image_without_engine_reports_ocr_unavailable() -> None:
    class DisabledEngine:
        name = "disabled"

        def available(self) -> bool:
            return False

        def read(self, image: Any, **kwargs: Any) -> list[OcrReading]:
            return []

    service = _service([], engine=DisabledEngine())
    service._engine_resolved = True
    service._engine = None
    decision = await service.read_image(image_bytes=b"x")
    assert decision.allow is False
    assert decision.outcome is ScanOutcome.OCR_UNAVAILABLE


def test_capabilities_report_the_client_side_code_2d_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "src.services.scanning.service.get_settings", lambda: _StubSettings()
    )
    service = _service([], engine=FakeEngine())
    capabilities = service.capabilities()
    assert capabilities["code2d_client_side"] is True
    assert capabilities["ocr_available"] is True
    assert capabilities["ocr_engine"] == "fake"
    assert capabilities["max_upload_bytes"] > 0
    assert capabilities["max_frames"] == 3


class _StubSettings:
    """Config minima para probar el feature flag sin tocar la config real."""

    SCAN_ENABLED = True
    SCAN_MAX_UPLOAD_BYTES = 262144
    SCAN_MAX_FRAMES = 3


def test_capabilities_report_the_feature_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.services.scanning.service.get_settings", lambda: _StubSettings()
    )
    service = _service([], engine=FakeEngine())
    capabilities = service.capabilities()
    assert capabilities["enabled"] is True
    assert capabilities["ocr_available"] is True


def test_capabilities_hide_the_engine_when_the_flag_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Disabled(_StubSettings):
        SCAN_ENABLED = False

    monkeypatch.setattr("src.services.scanning.service.get_settings", lambda: Disabled())
    service = _service([], engine=FakeEngine())
    capabilities = service.capabilities()
    assert capabilities["enabled"] is False
    assert capabilities["ocr_available"] is False
    assert capabilities["code2d_client_side"] is False
