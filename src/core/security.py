"""
JWT utilities (MVP: básico, activar con REQUIRE_AUTH).
Última mod: 2026-04-17 09:01 | Changes: create_token, verify (funcionario).
"""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

import hashlib
import secrets

import bcrypt
from jose import JWTError, jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from .config import get_settings
from .database import get_db
from .roles import OPERATOR_ROLES, ROLE_ADMIN, ROLE_FISCAL

settings = get_settings()

oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.API_V1_STR}/auth/login")

class TokenData(BaseModel):
    person_id: Optional[str] = None
    role: Optional[str] = None

class CurrentUser(BaseModel):
    person_id: str
    role: str
    #: True cuando el usuario entró con una contraseña demo/conocida.
    must_change_password: bool = False

async def create_access_token(data: dict) -> str:
    """JWT para funcionario."""
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm="HS256")
    return encoded_jwt


def create_refresh_token(length: int = 64) -> str:
    """Genera refresh token aleatorio URL-safe."""
    return secrets.token_urlsafe(length)


def hash_refresh_token(token: str) -> str:
    """Hash SHA-256 del refresh token: en la BD nunca se guarda en claro."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _normalize_password_for_bcrypt(password: str) -> bytes:
    """
    Bcrypt only accepts up to 72 bytes.
    For longer passwords, pre-hash with SHA-256 (hex) to keep deterministic verification.
    """
    raw = password.encode("utf-8")
    if len(raw) <= 72:
        return raw
    return hashlib.sha256(raw).hexdigest().encode("utf-8")


def hash_password(password: str) -> str:
    """Genera hash bcrypt para contrasena."""
    normalized = _normalize_password_for_bcrypt(password)
    hashed = bcrypt.hashpw(normalized, bcrypt.gensalt(rounds=12))
    return hashed.decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Valida contrasena en texto plano contra hash bcrypt."""
    normalized = _normalize_password_for_bcrypt(plain_password)
    return bcrypt.checkpw(normalized, hashed_password.encode("utf-8"))

async def verify_token(token: str) -> Optional[CurrentUser]:
    """Verifica la firma/expiración del JWT y retorna sus claims."""
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=["HS256"])
        person_id: str = payload.get("sub")
        role: str = payload.get("role", ROLE_FISCAL)
        if person_id is None:
            return None
        return CurrentUser(
            person_id=person_id,
            role=role,
            must_change_password=bool(payload.get("must_change_password", False)),
        )
    except JWTError:
        return None


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    """Dependencia del usuario actual: valida JWT y revalida contra la BD.

    Relee `is_active` y `role` en cada request: un usuario desactivado o
    degradado pierde el acceso al instante, sin esperar a que expire el token.
    """
    claims = await verify_token(token)
    if not claims:
        raise HTTPException(status_code=401, detail="Invalid credentials")

    from src.models.user import User

    result = await db.execute(select(User).where(User.person_id == claims.person_id))
    db_user = result.scalar_one_or_none()
    if db_user is None or not db_user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario inactivo o no encontrado",
        )

    return CurrentUser(
        person_id=db_user.person_id,
        role=db_user.role,
        must_change_password=claims.must_change_password,
    )


# Roles operativos: viven en src/core/roles.py (catálogo único).
CurrentUserDep = Annotated[CurrentUser, Depends(get_current_user)]


def require_roles(*allowed_roles: str):
    """Dependencia: el JWT debe tener uno de los roles indicados."""
    allowed = frozenset(allowed_roles) if allowed_roles else OPERATOR_ROLES

    async def _require(current_user: CurrentUserDep) -> CurrentUser:
        if current_user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Rol no autorizado",
            )
        return current_user

    return _require


require_operator = require_roles(*sorted(OPERATOR_ROLES))


async def require_admin(current_user: CurrentUserDep) -> CurrentUser:
    """Dependencia que requiere que el usuario sea administrador."""
    if current_user.role != ROLE_ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Se requieren privilegios de administrador"
        )
    return current_user