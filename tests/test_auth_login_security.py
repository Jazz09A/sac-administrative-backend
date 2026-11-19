"""
Regresión de seguridad: las credenciales de login nunca deben viajar en la URL.

Contratos verificados:
- GET /api/v1/auth/login (con o sin query) responde 405: el endpoint es POST-only.
- POST con `password`/`username`/`person_id` en query responde 400 y no procesa
  el cuerpo.
- El login exitoso responde con Cache-Control: no-store.
- La respuesta nunca refleja la contraseña.
- Settings falla en producción si AUTH_PASSWORD es una clave demo publicada.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from fake_session import FakeAsyncSession, FakeResult

from src.api.v1.auth import router as auth_router
from src.core.config import Settings
from src.core.database import get_db
from src.core.security import hash_password
from src.models.user import User

PASSWORD = "ClaveSegura123!"


@pytest.fixture
def fake_session() -> FakeAsyncSession:
    user = User(
        person_id="V12345678",
        full_name="Operador de Prueba",
        email="operador@local",
        is_active=True,
        role="officer",
        hashed_password=hash_password(PASSWORD),
    )
    return FakeAsyncSession(results=[FakeResult(scalar=user)])


@pytest.fixture
def client(fake_session: FakeAsyncSession) -> TestClient:
    app = FastAPI()
    app.include_router(auth_router, prefix="/api/v1/auth")

    async def override_get_db():
        yield fake_session

    app.dependency_overrides[get_db] = override_get_db
    return TestClient(app)


def test_get_login_no_existe(client: TestClient) -> None:
    response = client.get("/api/v1/auth/login")
    assert response.status_code == 405
    assert response.headers["allow"] == "POST"


def test_get_login_con_credenciales_en_query_tampoco_se_procesa(client: TestClient) -> None:
    response = client.get(
        "/api/v1/auth/login",
        params={"username": "V12345678", "password": PASSWORD},
    )
    assert response.status_code == 405
    assert PASSWORD not in response.text


def test_post_con_password_en_query_se_rechaza(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        params={"password": PASSWORD},
        json={"person_id": "V12345678", "password": PASSWORD},
    )
    assert response.status_code == 400
    assert "cuerpo de la petición" in response.json()["detail"]
    assert PASSWORD not in response.text


def test_post_con_username_en_query_se_rechaza(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        params={"username": "V12345678"},
        json={"person_id": "V12345678", "password": PASSWORD},
    )
    assert response.status_code == 400
    assert PASSWORD not in response.text


def test_login_exitoso_no_se_cachea_y_no_refleja_password(client: TestClient) -> None:
    response = client.post(
        "/api/v1/auth/login",
        json={"person_id": "V12345678", "password": PASSWORD},
    )
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, max-age=0"
    assert response.headers["pragma"] == "no-cache"
    assert response.json()["access_token"]
    assert PASSWORD not in response.text


def _settings(**overrides: object) -> Settings:
    payload: dict[str, object] = {
        "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
        "MYSQL_DATABASE_URL": "mysql+asyncmy://u:p@localhost/db",
        "SECRET_KEY": "k" * 32,
        "AUTH_PERSON_ID": "V12345678",
        "AUTH_PASSWORD": PASSWORD,
        "ADMIN_EMAIL": "admin@local",
    }
    payload.update(overrides)
    return Settings(**payload)  # type: ignore[arg-type]


def test_settings_rechaza_password_demo_en_produccion() -> None:
    with pytest.raises(ValidationError):
        _settings(ENVIRONMENT="production", AUTH_PASSWORD="DemoSac123!")


def test_settings_acepta_password_demo_en_local() -> None:
    settings = _settings(ENVIRONMENT="local", AUTH_PASSWORD="DemoSac123!")
    assert settings.is_local
