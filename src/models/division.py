"""
División: agrupación de coordinaciones (áreas) y su jefe.
Última mod: 2026-12-28 | Changes: F5 — divisions, division_areas y
user_divisions (tablas NUEVAS; create_all no hace ALTER sobre `areas` ni
`user_areas`, por eso la jerarquía vive en tablas puente).

Jerarquía resultante:

    división (jefe de división)
      └── coordinación/área (coordinador, vía user_areas)
            └── fiscales (funcionarios adscritos, vía user_areas)
"""
from datetime import datetime
from uuid import UUID

from pydantic import Field as PydanticField
from pydantic import field_validator
from sqlalchemy import Column, UniqueConstraint
from sqlmodel import Field, SQLModel

from src.core.datetime_type import UtcNaiveDateTime
from src.models.area import UserAssignmentPublic


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("campo obligatorio")
    return stripped


def _strip_optional(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


class DivisionBase(SQLModel):
    name: str = PydanticField(..., min_length=1, max_length=255)
    description: str | None = PydanticField(default=None, max_length=500)
    active: bool = Field(default=True)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class DivisionCreate(DivisionBase):
    pass


class DivisionUpdate(SQLModel):
    name: str | None = PydanticField(default=None, min_length=1, max_length=255)
    description: str | None = PydanticField(default=None, max_length=500)
    active: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class Division(DivisionBase, table=True):  # type: ignore
    __tablename__ = "divisions"
    __table_args__ = (UniqueConstraint("name", name="uq_divisions_name"),)

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    updated_at: datetime | None = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=True, default=datetime.utcnow),
    )


class DivisionArea(SQLModel, table=True):  # type: ignore
    """Coordinación → división. Una coordinación pertenece a UNA división."""

    __tablename__ = "division_areas"
    __table_args__ = (UniqueConstraint("area_id", name="uq_division_areas_area_id"),)

    id: int | None = Field(default=None, primary_key=True)
    division_id: int = Field(foreign_key="divisions.id", index=True)
    area_id: int = Field(foreign_key="areas.id", index=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )


class UserDivision(SQLModel, table=True):  # type: ignore
    """Jefe de división → división. Un usuario dirige UNA división."""

    __tablename__ = "user_divisions"
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_divisions_user_id"),)

    id: int | None = Field(default=None, primary_key=True)
    user_id: UUID = Field(foreign_key="users.id", index=True)
    division_id: int = Field(foreign_key="divisions.id", index=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )


# ---------------------------------------------------------------------------
# Schemas de la API
# ---------------------------------------------------------------------------


class DivisionPublic(SQLModel):
    id: int
    name: str
    description: str | None = None
    active: bool = True
    area_ids: list[int] = []
    area_names: list[str] = []
    head_user_id: UUID | None = None
    head_name: str | None = None
    created_at: datetime | None = None


class DivisionAreasIn(SQLModel):
    """Reemplaza el set de coordinaciones de la división."""

    area_ids: list[int] = PydanticField(default_factory=list)


class DivisionHeadIn(SQLModel):
    """Designa (o quita con `user_id: null`) al jefe de la división."""

    user_id: UUID | None = None


class DivisionScopeArea(SQLModel):
    """Coordinación con sus funcionarios (vista del jefe de división)."""

    area_id: int
    area_name: str
    users: list[UserAssignmentPublic] = []


class DivisionScopeItem(SQLModel):
    """Una división del jefe: coordinaciones y personas a su mando."""

    division_id: int
    division_name: str
    description: str | None = None
    areas: list[DivisionScopeArea] = []
