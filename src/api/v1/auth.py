"""
Auth: login MVP (usuario/contraseña en variables de entorno).
Última mod: 2026-04-21 | JWT HS256 vía security.create_access_token. Agregado endpoint /me.
"""
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.config import get_settings, is_insecure_password
from src.core.database import get_db
from src.core.rate_limit import login_rate_limiter
from src.core.security import (
    CurrentUser,
    create_access_token,
    create_refresh_token,
    get_current_user,
    verify_password,
)
from src.crud.areas import get_user_area
from src.crud.divisions import get_user_division
from src.crud.users import (
    get_user_by_email,
    get_user_by_person_id,
    set_user_password,
    update_last_login,
    update_refresh_token,
)

router = APIRouter()
settings = get_settings()

# Claves que nunca deben viajar en la query string de /auth/login: terminarían
# en el historial del navegador y en los access logs del proxy/servidor.
SENSITIVE_QUERY_KEYS = (
    "username",
    "password",
    "person_id",
    "access_token",
    "refresh_token",
)


class LoginRequest(BaseModel):
    person_id: str = Field(..., min_length=1, max_length=20)
    password: str = Field(..., min_length=1, max_length=256)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    role: str
    full_name: str
    must_change_password: bool = False


class MeResponse(BaseModel):
    id: str
    fullName: str
    full_name: str
    role: str
    username: str
    person_id: str
    area: Optional[str] = None
    area_id: Optional[int] = None
    division: Optional[str] = None
    division_id: Optional[int] = None
    must_change_password: bool = False


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=256)


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
) -> TokenResponse:
    # Respuesta de autenticación: nunca cachear.
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"

    # Rechazar credenciales recibidas por URL (defensa en profundidad).
    if any(key in request.query_params for key in SENSITIVE_QUERY_KEYS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Las credenciales deben enviarse en el cuerpo de la petición, nunca en la URL.",
        )

    person_id = body.person_id.strip().upper()
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{client_ip}:{person_id}"
    retry_after = login_rate_limiter.retry_after(
        rate_key, settings.LOGIN_MAX_ATTEMPTS, settings.LOGIN_RATE_WINDOW_SECONDS
    )
    if retry_after > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Demasiados intentos fallidos. Intenta de nuevo más tarde.",
            headers={"Retry-After": str(retry_after)},
        )

    user = await get_user_by_person_id(db, person_id)
    if user is None and person_id.isdigit():
        user = await get_user_by_person_id(db, f"V{person_id}")
    if user is None and "@" in body.person_id:
        user = await get_user_by_email(db, body.person_id)
    if not user or not verify_password(body.password, user.hashed_password):
        login_rate_limiter.record_failure(
            rate_key, settings.LOGIN_MAX_ATTEMPTS, settings.LOGIN_RATE_WINDOW_SECONDS
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario o contraseña incorrectos",
        )

    if not user.is_active:
        login_rate_limiter.record_failure(
            rate_key, settings.LOGIN_MAX_ATTEMPTS, settings.LOGIN_RATE_WINDOW_SECONDS
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Usuario inactivo",
        )

    login_rate_limiter.reset(rate_key)
    # Aviso de cambio de contraseña para usuarios que aún usan la clave demo.
    must_change_password = is_insecure_password(body.password)
    access_token = await create_access_token(
        {
            "sub": user.person_id,
            "role": user.role,
            "must_change_password": must_change_password,
        }
    )
    refresh_token = create_refresh_token()
    refresh_token_expires_at = datetime.utcnow() + timedelta(days=7)

    await update_last_login(db, user)
    # update_refresh_token persiste el hash SHA-256, nunca el token en claro.
    await update_refresh_token(db, user, refresh_token, refresh_token_expires_at)

    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        role=user.role,
        full_name=user.full_name,
        must_change_password=must_change_password,
    )


@router.get("/me", response_model=MeResponse)
async def get_me(
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> MeResponse:
    """Obtiene los datos del usuario autenticado."""
    user = await get_user_by_person_id(db, current_user.person_id)
    if not user:
        raise HTTPException(status_code=404, detail="Usuario no encontrado")

    area = await get_user_area(db, user.id)
    division = await get_user_division(db, user.id)
    return MeResponse(
        id=str(user.id),
        fullName=user.full_name,
        full_name=user.full_name,
        role=user.role,
        username=user.person_id,
        person_id=user.person_id,
        area=area.name if area else None,
        area_id=area.id if area else None,
        division=division.name if division else None,
        division_id=division.id if division else None,
        must_change_password=current_user.must_change_password,
    )


@router.post("/logout")
async def logout(
    response: Response,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """Cierra la sesión en el servidor: revoca el refresh token del usuario."""
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"
    user = await get_user_by_person_id(db, current_user.person_id)
    if user:
        await update_refresh_token(db, user, None, None)
    return {"ok": True}


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    response: Response,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """Cambia la contraseña del usuario autenticado y revoca su refresh token."""
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["Pragma"] = "no-cache"

    user = await get_user_by_person_id(db, current_user.person_id)
    if not user or not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La contraseña actual no es correcta",
        )
    if body.new_password == body.current_password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La nueva contraseña debe ser distinta a la actual",
        )
    if is_insecure_password(body.new_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="La nueva contraseña no puede ser una clave demo conocida",
        )

    await set_user_password(db, user, body.new_password)
    return {"ok": True}
