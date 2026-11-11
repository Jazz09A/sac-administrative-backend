"""
Area: catálogo de departamentos (lo crea el admin) y adscripción de funcionarios.
Última mod: 2026-11-11 | Changes: F1 — áreas y user_areas (tablas nuevas, sin ALTER).
"""

from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import Field as PydanticField
from pydantic import field_validator
from sqlalchemy import Column, UniqueConstraint
from sqlmodel import Field, SQLModel

from src.core.datetime_type import UtcNaiveDateTime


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


class AreaBase(SQLModel):
    name: str = PydanticField(..., min_length=1, max_length=255)
    description: Optional[str] = PydanticField(default=None, max_length=500)
    active: bool = Field(default=True)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class AreaCreate(AreaBase):
    pass


class AreaUpdate(SQLModel):
    name: Optional[str] = PydanticField(default=None, min_length=1, max_length=255)
    description: Optional[str] = PydanticField(default=None, max_length=500)
    active: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _strip_optional(value)

    @field_validator("description")
    @classmethod
    def validate_description(cls, value: str | None) -> str | None:
        return _strip_optional(value)


class AreaPublic(AreaBase):
    id: Optional[int] = Field(default=None)
    created_at: Optional[datetime] = None


class Area(AreaBase, table=True):  # type: ignore
    __tablename__ = "areas"

    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    updated_at: Optional[datetime] = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=True, default=datetime.utcnow),
    )


class UserArea(SQLModel, table=True):  # type: ignore
    """Adscripción funcionario → área. Un funcionario tiene una sola área."""

    __tablename__ = "user_areas"
    __table_args__ = (UniqueConstraint("user_id", name="uq_user_areas_user_id"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: UUID = Field(foreign_key="users.id", index=True)
    area_id: int = Field(foreign_key="areas.id", index=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    updated_at: Optional[datetime] = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=True, default=datetime.utcnow),
    )


class UserAreaIn(SQLModel):
    area_id: int = PydanticField(..., gt=0)


class UserAssignmentPublic(SQLModel):
    user_id: UUID
    person_id: str
    full_name: str
    role: str
    is_active: bool
    area_id: Optional[int] = None
    area_name: Optional[str] = None
