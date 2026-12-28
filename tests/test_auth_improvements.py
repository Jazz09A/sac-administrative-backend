"""
Mejoras de autenticación: rate limit de login, refresh token hasheado,
claim must_change_password, logout y cambio de contraseña.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from fake_session import FakeAsyncSession, FakeResult

from src.api.v1.auth import router as auth_router
from src.core.config import is_insecure_password
from src.core.database import get_db
from src.core.rate_limit import login_rate_limiter
from src.core.security import (
    CurrentUser,
    get_current_user,
    hash_password,
    hash_refresh_token,
    verify_password,
    verify_token,
)
from src.models.user import User

PASSWORD = "ClaveSegura123!"
DEMO_PASSWORD = "DemoSac123!"


@pytest.fixture(autouse=True)
def _clean_rate_limiter():
    login_rate_limiter.clear()
    yield
    login_rate_limiter.clear()


def _user(password: str = PASSWORD, *, is_active: bool = True) -> User:
    return User(
        person_id="V12345678",
        full_name="Operador de Prueba",
        email="operador@local",
        is_active=is_active,
        role="fiscal",
        hashed_password=hash_password(password),
    )


def _client(db: FakeAsyncSession, user: CurrentUser | None = None) -> TestClient:
    app = FastAPI()
    app.include_router(auth_router, prefix="/api/v1/auth")

    async def override_get_db():
        yield db

    app.dependency_overrides[get_db] = override_get_db
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def _login(client: TestClient, password: str, person_id: str = "V12345678"):
    return client.post(
        "/api/v1/auth/login",
        json={"person_id": person_id, "password": password},
    )


def test_login_guarda_refresh_token_hasheado() -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    response = _login(_client(db), PASSWORD)

    assert response.status_code == 200
    payload = response.json()
    assert payload["must_change_password"] is False
    assert user.refresh_token == hash_refresh_token(payload["refresh_token"])
    assert user.refresh_token != payload["refresh_token"]
    assert user.refresh_token_expires_at is not None


@pytest.mark.asyncio
async def test_login_con_clave_demo_marca_must_change_password() -> None:
    user = _user(DEMO_PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    response = _login(_client(db), DEMO_PASSWORD)

    assert response.status_code == 200
    payload = response.json()
    assert payload["must_change_password"] is True
    claims = await verify_token(payload["access_token"])
    assert claims is not None
    assert claims.must_change_password is True


def test_login_rate_limit_bloquea_con_429_y_retry_after() -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)] * 5)
    client = _client(db)

    for _ in range(5):
        response = _login(client, "clave-mala")
        assert response.status_code == 401

    blocked = _login(client, PASSWORD)
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1


def test_login_exitoso_resetea_el_rate_limit() -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)] * 6)
    client = _client(db)

    for _ in range(4):
        assert _login(client, "clave-mala").status_code == 401
    assert _login(client, PASSWORD).status_code == 200
    # Tras un login exitoso el contador vuelve a cero.
    assert _login(client, "clave-mala").status_code == 401


def test_rate_limit_es_por_usuario() -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)] * 6)
    client = _client(db)

    for _ in range(5):
        assert _login(client, "clave-mala").status_code == 401
    assert _login(client, PASSWORD).status_code == 429
    # Otro person_id no está bloqueado (se consulta a BD y falla por clave).
    other = _login(client, "clave-mala", person_id="V99999999")
    assert other.status_code == 401


def test_login_usuario_inactivo_cuenta_como_fallo() -> None:
    user = _user(PASSWORD, is_active=False)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)] * 5)
    client = _client(db)

    for _ in range(5):
        assert _login(client, PASSWORD).status_code == 401
    assert _login(client, PASSWORD).status_code == 429


def test_logout_revoca_refresh_token() -> None:
    user = _user(PASSWORD)
    user.refresh_token = "hash-viejo"
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    client = _client(db, user=CurrentUser(person_id="V12345678", role="fiscal"))

    response = client.post("/api/v1/auth/logout")

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert user.refresh_token is None
    assert user.refresh_token_expires_at is None


def test_logout_usuario_inexistente_responde_ok() -> None:
    db = FakeAsyncSession(results=[FakeResult()])
    client = _client(db, user=CurrentUser(person_id="V00000000", role="admin"))

    response = client.post("/api/v1/auth/logout")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_logout_exige_autenticacion() -> None:
    db = FakeAsyncSession()
    client = _client(db)

    response = client.post("/api/v1/auth/logout")

    assert response.status_code == 401


def test_change_password_actualiza_hash_y_revoca_refresh() -> None:
    user = _user(PASSWORD)
    user.refresh_token = "hash-viejo"
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    client = _client(db, user=CurrentUser(person_id="V12345678", role="fiscal"))

    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "NuevaClave456!"},
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert verify_password("NuevaClave456!", user.hashed_password) is True
    assert verify_password(PASSWORD, user.hashed_password) is False
    assert user.refresh_token is None


def test_change_password_rechaza_actual_incorrecta() -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    client = _client(db, user=CurrentUser(person_id="V12345678", role="fiscal"))

    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "otra-clave", "new_password": "NuevaClave456!"},
    )

    assert response.status_code == 400
    assert "actual" in response.json()["detail"]


def test_change_password_rechaza_clave_igual() -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    client = _client(db, user=CurrentUser(person_id="V12345678", role="fiscal"))

    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": PASSWORD},
    )

    assert response.status_code == 400
    assert "distinta" in response.json()["detail"]


@pytest.mark.parametrize(
    "weak", [DEMO_PASSWORD, "cambiar-en-produccion", "changeme", "12345678"]
)
def test_change_password_rechaza_clave_demo(weak: str) -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    client = _client(db, user=CurrentUser(person_id="V12345678", role="fiscal"))

    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": weak},
    )

    assert response.status_code == 400
    assert "demo" in response.json()["detail"]


def test_change_password_rechaza_corta() -> None:
    user = _user(PASSWORD)
    db = FakeAsyncSession(results=[FakeResult(scalar=user)])
    client = _client(db, user=CurrentUser(person_id="V12345678", role="fiscal"))

    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "corta"},
    )

    assert response.status_code == 422


def test_change_password_usuario_inexistente() -> None:
    db = FakeAsyncSession(results=[FakeResult()])
    client = _client(db, user=CurrentUser(person_id="V00000000", role="admin"))

    response = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": PASSWORD, "new_password": "NuevaClave456!"},
    )

    assert response.status_code == 400


def test_me_expone_must_change_password() -> None:
    user = _user(DEMO_PASSWORD)
    db = FakeAsyncSession(
        results=[FakeResult(scalar=user), FakeResult(), FakeResult()]
    )
    client = _client(
        db,
        user=CurrentUser(
            person_id="V12345678", role="fiscal", must_change_password=True
        ),
    )

    response = client.get("/api/v1/auth/me")

    assert response.status_code == 200
    payload = response.json()
    assert payload["must_change_password"] is True
    assert payload["person_id"] == "V12345678"


def test_is_insecure_password() -> None:
    assert is_insecure_password("DemoSac123!") is True
    assert is_insecure_password("  demosac123! ") is True
    assert is_insecure_password("ClaveSegura123!") is False
    assert is_insecure_password("") is False
    assert is_insecure_password(None) is False
