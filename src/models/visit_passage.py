"""
Pasajes por área: la estructura que falta para derivaciones y reportes.

Un pasaje es la estadía de una visita en un área: llega, puede ser llamada,
puede cerrar su atención y finalmente sale del área (derivación o salida).

Tablas nuevas (`create_all`); nunca ALTER sobre `visit`.
Última mod: 2026-11-19 | Changes: derivaciones — pasajes + handoffs.
"""

from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import Column, Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel

from src.core.datetime_type import UtcNaiveDateTime

# Motivos de fin de pasaje. `closed_at` es el cierre de la atención; `ended_at`
# es la salida del área.
END_REASON_HANDOFF = "handoff"
END_REASON_EXIT = "exit"
END_REASON_REJECTED = "rejected"
END_REASON_REPROGRAMMED = "reprogrammed"


class VisitPassage(SQLModel, table=True):  # type: ignore
    """Estadía de una visita en un área (tramo operativo)."""

    __tablename__ = "visit_passages"
    __table_args__ = (
        UniqueConstraint("visit_id", "sequence", name="uq_visit_passages_visit_sequence"),
        # Un solo tramo abierto por visita: la base impide dos derivaciones
        # simultáneas aunque dos requests lean el mismo estado.
        Index(
            "ux_visit_passages_one_open",
            "visit_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    visit_id: UUID = Field(foreign_key="visit.id", index=True)
    sequence: int = Field(default=1, ge=1, index=True)
    area_id: Optional[int] = Field(default=None, foreign_key="areas.id", index=True)
    area_name: str = Field(max_length=255, index=True)

    entered_at: datetime = Field(
        sa_column=Column(UtcNaiveDateTime, nullable=False)
    )
    called_at: Optional[datetime] = Field(
        default=None, sa_column=Column(UtcNaiveDateTime, nullable=True)
    )
    called_by_person_id: Optional[str] = Field(default=None, max_length=20, index=True)
    called_by_name: Optional[str] = Field(default=None, max_length=255)
    closed_at: Optional[datetime] = Field(
        default=None, sa_column=Column(UtcNaiveDateTime, nullable=True)
    )
    ended_at: Optional[datetime] = Field(
        default=None, sa_column=Column(UtcNaiveDateTime, nullable=True)
    )
    end_reason: Optional[str] = Field(default=None, max_length=32, index=True)

    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    updated_at: Optional[datetime] = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=True, default=datetime.utcnow),
    )


class VisitPassagePublic(SQLModel):
    id: int
    visit_id: UUID
    sequence: int
    area_id: Optional[int] = None
    area_name: str
    entered_at: Optional[datetime] = None
    called_at: Optional[datetime] = None
    called_by_person_id: Optional[str] = None
    called_by_name: Optional[str] = None
    closed_at: Optional[datetime] = None
    ended_at: Optional[datetime] = None
    end_reason: Optional[str] = None


class VisitHandoff(SQLModel, table=True):  # type: ignore
    """Registro inmutable de una derivación entre áreas."""

    __tablename__ = "visit_handoffs"

    id: Optional[int] = Field(default=None, primary_key=True)
    visit_id: UUID = Field(foreign_key="visit.id", index=True)
    from_passage_id: int = Field(foreign_key="visit_passages.id", index=True)
    from_area_name: str = Field(max_length=255)
    to_area_name: str = Field(max_length=255, index=True)
    reason: str = Field(max_length=1000)
    actor_person_id: str = Field(max_length=20, index=True)
    actor_name: Optional[str] = Field(default=None, max_length=255)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )


class VisitHandoffPublic(SQLModel):
    id: int
    visit_id: UUID
    from_passage_id: int
    from_area_name: str
    to_area_name: str
    reason: str
    actor_person_id: str
    actor_name: Optional[str] = None
    created_at: Optional[datetime] = None
