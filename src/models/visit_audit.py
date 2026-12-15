"""
Auditoría del flujo de visita: transiciones de estado y bitácora de trámites.

Tablas nuevas (`create_all`); nunca ALTER sobre `visit`.
Última mod: 2026-11-11 | Changes: F2 — visit_transitions + visit_actions.
"""

from datetime import date, datetime
from typing import Optional
from uuid import UUID

from pydantic import Field as PydanticField
from pydantic import field_validator
from sqlalchemy import Column
from sqlmodel import Field, SQLModel

from src.core.datetime_type import UtcNaiveDateTime
from src.models.visit_passage import VisitHandoffPublic, VisitPassagePublic


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class VisitTransition(SQLModel, table=True):  # type: ignore
    """Registro inmutable de cada cambio de estado de una visita.

    El actor del evento hacia `en_atencion` (la llamada) es quien atendió:
    los reportes lo derivan de aquí, sin columnas nuevas en `visit`.
    """

    __tablename__ = "visit_transitions"

    id: Optional[int] = Field(default=None, primary_key=True)
    visit_id: UUID = Field(foreign_key="visit.id", index=True)
    from_status: str = Field(max_length=32, index=True)
    to_status: str = Field(max_length=32, index=True)
    is_reversal: bool = Field(default=False, index=True)
    reason: Optional[str] = Field(default=None, max_length=1000)
    actor_person_id: str = Field(max_length=20, index=True)
    actor_name: Optional[str] = Field(default=None, max_length=255)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )


class VisitTransitionPublic(SQLModel):
    id: int
    visit_id: UUID
    from_status: str
    to_status: str
    is_reversal: bool
    reason: Optional[str] = None
    actor_person_id: str
    actor_name: Optional[str] = None
    created_at: Optional[datetime] = None


class VisitTransitionIn(SQLModel):
    to_status: str = PydanticField(..., min_length=1, max_length=32)
    expected_status: Optional[str] = PydanticField(default=None, max_length=32)
    reason: Optional[str] = PydanticField(default=None, max_length=1000)

    @field_validator("to_status", "expected_status", "reason")
    @classmethod
    def _strip(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class VisitAction(SQLModel, table=True):  # type: ignore
    """Bitácora libre del trámite: qué hizo el funcionario, con hora y autor."""

    __tablename__ = "visit_actions"

    id: Optional[int] = Field(default=None, primary_key=True)
    visit_id: UUID = Field(foreign_key="visit.id", index=True)
    action: str = PydanticField(..., min_length=1, max_length=120)
    detail: str = PydanticField(..., min_length=1, max_length=2000)
    actor_person_id: str = Field(max_length=20, index=True)
    actor_name: Optional[str] = Field(default=None, max_length=255)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )


class VisitActionIn(SQLModel):
    action: str = PydanticField(..., min_length=1, max_length=120)
    detail: str = PydanticField(..., min_length=1, max_length=2000)

    @field_validator("action", "detail")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("campo obligatorio")
        return stripped


class VisitActionPublic(SQLModel):
    id: int
    visit_id: UUID
    action: str
    detail: str
    actor_person_id: str
    actor_name: Optional[str] = None
    created_at: Optional[datetime] = None


class VisitAuditPublic(SQLModel):
    """Historia completa: transiciones + bitácora, ambas cronológicas."""

    visit_id: UUID
    transitions: list[VisitTransitionPublic] = []
    actions: list[VisitActionPublic] = []
    passages: list[VisitPassagePublic] = []
    handoffs: list[VisitHandoffPublic] = []


# ---------------------------------------------------------------------------
# Reportes (F4): por área, por funcionario y reversiones
# ---------------------------------------------------------------------------


class AreaReportItem(SQLModel):
    """Agregado de un área en el rango consultado.

    La base es el pasaje (estadía en el área), no la visita completa: una
    persona derivada de A a B cuenta una atención en cada área, con sus
    propios tiempos. `total`/`esperas` se conservan como alias de
    compatibilidad (`atenciones`/`esperando`).
    """

    department: str
    total: int = 0
    visitas: int = 0
    atenciones: int = 0
    esperas: int = 0
    esperando: int = 0
    en_atencion: int = 0
    cerradas: int = 0
    derivadas: int = 0
    finalizadas: int = 0
    avg_wait_seconds: Optional[float] = None
    avg_attention_seconds: Optional[float] = None


class AreaReportResponse(SQLModel):
    date_from: date
    date_to: date
    items: list[AreaReportItem] = []


class OfficerReportItem(SQLModel):
    """Agregado de un funcionario: quién atendió se deriva del actor de la
    transición `espera → en_atencion` (quien llamó, atiende)."""

    actor_person_id: str
    actor_name: Optional[str] = None
    atenciones: int = 0
    avg_wait_seconds: Optional[float] = None
    avg_attention_seconds: Optional[float] = None


class OfficerReportResponse(SQLModel):
    date_from: date
    date_to: date
    items: list[OfficerReportItem] = []


class ReversalReportItem(SQLModel):
    """Una reversión auditada: quién movió hacia atrás y por qué."""

    transition_id: int
    visit_id: UUID
    ticket_no: Optional[str] = None
    department: Optional[str] = None
    contributor_name: Optional[str] = None
    from_status: str
    to_status: str
    reason: Optional[str] = None
    actor_person_id: str
    actor_name: Optional[str] = None
    created_at: Optional[datetime] = None


class ReversalReportResponse(SQLModel):
    date_from: date
    date_to: date
    total: int
    items: list[ReversalReportItem] = []


class ActiveAttentionItem(SQLModel):
    """Vista en vivo 'quién atiende qué': solo nombres, sin datos sensibles."""

    visit_id: UUID
    ticket_no: Optional[str] = None
    department: Optional[str] = None
    contributor_name: Optional[str] = None
    actor_person_id: Optional[str] = None
    actor_name: Optional[str] = None
    called_at: Optional[datetime] = None


class ActiveAttentionResponse(SQLModel):
    items: list[ActiveAttentionItem] = []


class DerivationReportItem(SQLModel):
    """Una derivación: quién la hizo, de dónde a dónde y por qué."""

    handoff_id: int
    visit_id: UUID
    ticket_no: Optional[str] = None
    contributor_name: Optional[str] = None
    from_area_name: str
    to_area_name: str
    reason: str
    actor_person_id: str
    actor_name: Optional[str] = None
    created_at: Optional[datetime] = None


class DerivationReportResponse(SQLModel):
    date_from: date
    date_to: date
    total: int
    items: list[DerivationReportItem] = []
