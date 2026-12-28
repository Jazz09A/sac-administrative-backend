"""
Tests F5: seguridad — JWT, contraseñas bcrypt y dependencias de rol.

Sigue el patrón de la suite: env dummy al importar, sin red ni BD.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from jose import jwt

from src.core.security import (
    OPERATOR_ROLES,
    CurrentUser,
    create_access_token,
    create_refresh_token,
    get_current_user,
    hash_password,
    require_admin,
    require_operator,
    verify_password,
    verify_token,
)

# ---------------------------------------------------------------------------
# Tokens
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_access_token_roundtrip() -> None:
    token = await create_access_token({"sub": "V12345678", "role": "fiscal"})
    user = await verify_token(token)

    assert user is not None
    assert user.person_id == "V12345678"
    assert user.role == "fiscal"


@pytest.mark.asyncio
async def test_verify_token_basura_devuelve_none() -> None:
    assert await verify_token("no-es-un-jwt") is None


@pytest.mark.asyncio
async def test_verify_token_sin_sub_devuelve_none() -> None:
    """Token válido pero sin `sub`: no hay usuario que devolver."""
    token = jwt.encode({"role": "portero"}, os.environ["SECRET_KEY"], algorithm="HS256")
    assert await verify_token(token) is None


@pytest.mark.asyncio
async def test_verify_token_con_otra_clave_devuelve_none() -> None:
    token = jwt.encode({"sub": "V12345678"}, "otra-clave-distinta-32-chars!", algorithm="HS256")
    assert await verify_token(token) is None


@pytest.mark.asyncio
async def test_verify_token_sin_role_asume_fiscal() -> None:
    token = jwt.encode({"sub": "V12345678"}, os.environ["SECRET_KEY"], algorithm="HS256")
    user = await verify_token(token)
    assert user is not None
    assert user.role == "fiscal"


@pytest.mark.asyncio
async def test_get_current_user_rechaza_token_invalido() -> None:
    with pytest.raises(HTTPException) as exc:
        await get_current_user(token="token-invalido")
    assert exc.value.status_code == 401


@pytest.mark.asyncio
async def test_get_current_user_devuelve_usuario() -> None:
    token = await create_access_token({"sub": "V12345678", "role": "admin"})
    user = await get_current_user(token=token)
    assert user.person_id == "V12345678"


def test_refresh_token_es_urlsafe_y_largo() -> None:
    token = create_refresh_token(length=64)
    assert len(token) >= 64
    assert create_refresh_token() != token  # aleatorio


# ---------------------------------------------------------------------------
# Contraseñas
# ---------------------------------------------------------------------------


def test_password_roundtrip() -> None:
    hashed = hash_password("secreta123")
    assert verify_password("secreta123", hashed) is True
    assert verify_password("otra-clave", hashed) is False


def test_password_largo_más_de_72_bytes_verifica() -> None:
    """bcrypt trunca a 72 bytes: el pre-hash SHA-256 lo hace determinista."""
    long_password = "x" * 200
    hashed = hash_password(long_password)
    assert verify_password(long_password, hashed) is True
    assert verify_password("x" * 199, hashed) is False


# ---------------------------------------------------------------------------
# Dependencias de rol
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_require_admin_admite_solo_admin() -> None:
    admin = CurrentUser(person_id="V1", role="admin")
    assert await require_admin(admin) == admin

    with pytest.raises(HTTPException) as exc:
        await require_admin(CurrentUser(person_id="V2", role="fiscal"))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("role", sorted(OPERATOR_ROLES))
async def test_require_operator_acepta_todos_los_roles_operativos(role: str) -> None:
    user = CurrentUser(person_id="V1", role=role)
    assert await require_operator(user) == user  # type: ignore[operator]


@pytest.mark.asyncio
async def test_require_operator_rechaza_rol_desconocido() -> None:
    with pytest.raises(HTTPException) as exc:
        await require_operator(CurrentUser(person_id="V1", role="visitor"))  # type: ignore[operator]
    assert exc.value.status_code == 403
