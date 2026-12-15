"""
API de escaneo de identificaciones y certificados fiscales.

Es una **forma adicional de ingreso** en garita; convive con la biometria
facial (`/biometrics`) y con la captura manual de cedula.

- ``POST /scanning/resolve`` -> llega el identificador ya decodificado (codigo
  2D leido en el dispositivo) y se cruza contra la base de datos.
- ``POST /scanning/ocr`` -> llega el recorte de la foto; el servidor limpia la
  imagen, la lee con OCR restringido y cruza el resultado en el mismo ciclo.
- ``GET /scanning/capabilities`` -> que puede hacer el servidor (motor de OCR
  disponible, tope de carga) para que la interfaz no prometa lo que no hay.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import Settings, get_settings
from src.core.database import get_db
from src.core.image_type import sniff_image_content_type
from src.core.security import require_operator
from src.services.scanning.identifiers import IdentifierKind
from src.services.scanning.service import ScanService, ScanSource

router = APIRouter(dependencies=[Depends(require_operator)])
DbSession = Annotated[AsyncSession, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


class ScanResolveRequest(BaseModel):
    """Identificador ya decodificado en el dispositivo."""

    identifier: str = Field(min_length=3, max_length=64)
    document_type: Literal["cedula", "rif", "certificate", "unknown"] = "unknown"
    source: Literal["code2d", "ocr", "manual"] = "code2d"

    @field_validator("identifier")
    @classmethod
    def strip_identifier(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("El identificador esta vacio")
        return stripped


class ScanContributorPublic(BaseModel):
    id: int
    cedula: str | None = None
    rif: str | None = None
    name: str | None = None


class ScanReadingPublic(BaseModel):
    text: str
    confidence: float
    engine: str


class IdCardCandidatePublic(BaseModel):
    nationality: str | None = None
    digits: str
    normalized: str
    formatted: str
    score: float
    engine: str = ""
    warnings: list[str] = Field(default_factory=list)


class IdCardScanPublic(BaseModel):
    """Extracción del anverso de la cédula venezolana (número con letra)."""

    normalized: str
    formatted: str
    nationality: str | None = None
    digits: str
    warnings: list[str] = Field(default_factory=list)
    candidates: list[IdCardCandidatePublic] = Field(default_factory=list)
    frames_processed: int = 0
    frames_agreed: int = 1


class ScanDecisionPublic(BaseModel):
    """Decision de acceso en el mismo ciclo que la lectura del documento."""

    allow: bool
    outcome: str
    identifier: str | None = None
    identifier_kind: IdentifierKind = IdentifierKind.UNKNOWN
    source: ScanSource = ScanSource.MANUAL
    confidence: float | None = None
    contributor: ScanContributorPublic | None = None
    fiscal_officer: bool = False
    readings: list[ScanReadingPublic] = Field(default_factory=list)
    id_card: IdCardScanPublic | None = None


class ScanCapabilitiesPublic(BaseModel):
    enabled: bool
    ocr_available: bool
    ocr_engine: str | None = None
    code2d_client_side: bool = True
    max_upload_bytes: int
    max_frames: int = 1


def require_scan_enabled() -> None:
    """
    Feature flag del módulo de escaneo.

    Con `SCAN_ENABLED=false` las rutas de lectura responden 403 aunque alguien
    las llame directo. `GET /capabilities` sigue respondiendo (no filtra nada):
    es lo que la consola consulta para saber si mostrar la estación.
    """
    if not get_settings().SCAN_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="El modulo de escaneo esta deshabilitado en este servidor.",
        )


@router.get("/capabilities", response_model=ScanCapabilitiesPublic)
async def scan_capabilities(db: DbSession) -> ScanCapabilitiesPublic:
    """Que motores de lectura hay disponibles en este servidor."""
    service = ScanService(db)
    return ScanCapabilitiesPublic(**service.capabilities())


@router.post(
    "/resolve",
    response_model=ScanDecisionPublic,
    dependencies=[Depends(require_scan_enabled)],
)
async def resolve_identifier(body: ScanResolveRequest, db: DbSession) -> ScanDecisionPublic:
    """
    Cruza un identificador contra la base de datos y decide el acceso.

    El cliente decodifica el codigo 2D en el dispositivo: al servidor solo
    llega el texto del identificador, nunca una imagen.
    """
    service = ScanService(db)
    decision = await service.resolve_identifier(
        identifier=body.identifier,
        source=ScanSource(body.source),
        preferred_kind=_preferred_kind(body.document_type),
    )
    return ScanDecisionPublic(**decision.as_dict())


@router.post(
    "/ocr",
    response_model=ScanDecisionPublic,
    dependencies=[Depends(require_scan_enabled)],
)
async def read_document(
    db: DbSession,
    settings: SettingsDep,
    image: Annotated[UploadFile | None, File()] = None,
    images: Annotated[list[UploadFile] | None, File()] = None,
) -> ScanDecisionPublic:
    """
    Limpia la(s) imagen(es), la(s) lee con OCR y resuelve el identificador.

    Acepta el campo legado ``image`` (un solo recorte) o ``images`` (rafaga
    de hasta ``SCAN_MAX_FRAMES`` fotogramas de la cedula completa encuadrada
    con la guia ID-1). El recorte ya viene acotado por el cliente a la guia
    visual y comprimido a unos pocos kilobytes: el servidor nunca recibe un
    video.
    """
    uploads = [upload for upload in (images or []) if upload and upload.filename]
    if image is not None and image.filename:
        uploads.insert(0, image)
    if not uploads:
        raise HTTPException(status_code=400, detail="La imagen es obligatoria")
    if len(uploads) > settings.SCAN_MAX_FRAMES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Se permiten hasta {settings.SCAN_MAX_FRAMES} imagenes por lectura.",
        )

    frames: list[bytes] = []
    for upload in uploads:
        data = await upload.read()
        await upload.close()
        if len(data) > settings.SCAN_MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                detail=(
                    "La imagen supera el maximo permitido "
                    f"({settings.SCAN_MAX_UPLOAD_BYTES} bytes). "
                    "Acercate al documento para que el recorte sea mas pequeno."
                ),
            )
        try:
            sniff_image_content_type(data)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        frames.append(data)

    service = ScanService(db)
    decision = await service.read_images(image_bytes_list=frames, source=ScanSource.OCR)
    return ScanDecisionPublic(**decision.as_dict())


def _preferred_kind(document_type: str) -> IdentifierKind | None:
    """Traduce el tipo de documento declarado por el cliente a una familia."""
    if document_type == "cedula":
        return IdentifierKind.CEDULA
    if document_type == "rif":
        return IdentifierKind.RIF
    return None
