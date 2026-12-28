"""
User model para administradores del sistema.
"""
from datetime import datetime
from typing import Optional
from uuid import UUID, uuid4

from pydantic import Field as PydanticField
from pydantic import field_validator
from sqlalchemy import Column
from sqlmodel import Field, SQLModel

from src.core.datetime_type import UtcNaiveDateTime
from src.core.roles import ROLE_FISCAL, VALID_ROLES

#: Catálogo vigente de roles (src/core/roles.py). Se valida aquí y en el CRUD.
ROLE_PATTERN = f"^({'|'.join(sorted(VALID_ROLES))})$"


class UserBase(SQLModel):
    person_id: str = PydanticField(
        ...,
        min_length=5,
        max_length=20,
        description="Cedula del usuario administrador",
    )
    full_name: str = PydanticField(..., min_length=1, max_length=255)
    email: Optional[str] = PydanticField(default=None, max_length=255)
    is_active: bool = Field(default=True)
    role: str = Field(default=ROLE_FISCAL)  # catálogo de src/core/roles.py


class UserCreate(UserBase):
    password: str = PydanticField(..., min_length=8, max_length=256)
    role: Optional[str] = PydanticField(
        default=ROLE_FISCAL,
        pattern=ROLE_PATTERN,
    )


class UserUpdate(SQLModel):
    full_name: Optional[str] = PydanticField(default=None, min_length=1, max_length=255)
    email: Optional[str] = PydanticField(default=None, max_length=255)
    password: Optional[str] = PydanticField(default=None, min_length=8, max_length=256)
    is_active: Optional[bool] = None
    role: Optional[str] = PydanticField(
        default=None,
        pattern=ROLE_PATTERN,
    )


class UserPublic(UserBase):
    id: Optional[UUID] = Field(default=None)
    last_login_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


# class ResponseUserCreate():
#     id: UUID = Field(default=None)
#     created_at:Optional[datetime]

class UserLogin(SQLModel):
    person_id: str = PydanticField(..., min_length=1, max_length=20)
    password: str = PydanticField(..., min_length=1, max_length=256)


class User(UserBase, table=True):  # type: ignore
    __tablename__ = "users"

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    person_id: str = Field(index=True, unique=True, max_length=20)
    email: Optional[str] = Field(default=None, index=True, unique=True, max_length=255)
    hashed_password: str = Field(max_length=255)
    role: str = Field(default=ROLE_FISCAL, max_length=20)
    last_login_at: Optional[datetime] = Field(
        default=None, sa_column=Column(UtcNaiveDateTime, nullable=True)
    )
    refresh_token: Optional[str] = Field(default=None, max_length=512)
    refresh_token_expires_at: Optional[datetime] = Field(
        default=None, sa_column=Column(UtcNaiveDateTime, nullable=True)
    )
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    updated_at: Optional[datetime] = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=True, default=datetime.utcnow),
    )
