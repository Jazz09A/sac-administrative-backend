"""
F5 — bordes de la API de divisiones: 404/409/422/503 y mapeo de
integridad. Sin BD real (FakeAsyncSession) ni red.

Contratos verificados:
 - `IntegrityError` → 409 con mensaje según la restricción violada;
 - cualquier fallo de consulta → 503 (nunca un 500 con stack);
 - divisiones/usuarios inexistentes → 404;
 - coordinación inactiva o jefe sin rol/inactivo → 422.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from fake_session import FakeAsyncSession, FakeResult

from src.api.v1.divisions import _map_integrity_error
from src.api.v1.divisions import router as divisions_router
from src.core.database import get_db
from src.core.roles import ROLE_ADMIN, ROLE_JEFE_DIVISION
from src.core.security import CurrentUser, get_current_user
from src.models.area import Area
from src.models.division import Division, UserDivision
from src.models.user import User

ADMIN = CurrentUser(person_id="V10000001", role=ROLE_ADMIN)


def _division(**kwargs) -> Division:
    payload = {"id": 1, "name": "Norte", "active": True}
    payload.update(kwargs)
    return Division(**payload)


def _user(**kwargs) -> User:
    payload = {
        "id": uuid4(),
        "person_id": "V10000009",
        "full_name": "Jefe Norte",
        "role": ROLE_JEFE_DIVISION,
        "is_active": True,
        "hashed_password": "x",
    }
    payload.update(kwargs)
    return User(**payload)


class BrokenSession(FakeAsyncSession):
    """Cualquier consulta revienta: los endpoints deben responder 503."""

    async def execute(self, statement, params=None):  # type: ignore[override]
        raise SQLAlchemyError("bd caída")


def _client(session: FakeAsyncSession, user: CurrentUser | None = ADMIN) -> TestClient:
    app = FastAPI()
    app.include_router(divisions_router, prefix="/api/v1/divisions")

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    if user is not None:
        app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


# ---------------------------------------------------------------------------
# Mapeo de errores de integridad
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "detail_part"),
    [
        ("duplicate key value violates unique constraint \"uq_divisions_name\"", "división"),
        ("duplicate key value violates unique constraint \"uq_division_areas_area_id\"", "otra división"),
        ("duplicate key value violates unique constraint \"uq_user_divisions_user_id\"", "otra división"),
        ("foreign key violation", "Conflicto"),
    ],
)
def test_map_integrity_error(message: str, detail_part: str) -> None:
    exc = IntegrityError("INSERT INTO divisions", {}, Exception(message))
    http = _map_integrity_error(exc)
    assert http.status_code == 409
    assert detail_part.lower() in http.detail.lower()


# ---------------------------------------------------------------------------
# 404 / 409 / 422
# ---------------------------------------------------------------------------


def test_get_division_ok() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(rows=[_division()]),
            FakeResult(rows=[]),
            FakeResult(rows=[]),
        ]
    )
    response = _client(session).get("/api/v1/divisions/1")
    assert response.status_code == 200
    assert response.json()["name"] == "Norte"


def test_patch_division_inexistente_es_404() -> None:
    session = FakeAsyncSession(
        results=[FakeResult(rows=[]), FakeResult(rows=[])]
    )
    response = _client(session).patch("/api/v1/divisions/9", json={"name": "Sur"})
    assert response.status_code == 404


def test_patch_nombre_en_otra_division_es_409() -> None:
    session = FakeAsyncSession(results=[FakeResult(scalar=_division(id=2, name="Sur"))])
    response = _client(session).patch("/api/v1/divisions/1", json={"name": "Sur"})
    assert response.status_code == 409


def test_delete_division_inexistente_es_404() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    response = _client(session).delete("/api/v1/divisions/9")
    assert response.status_code == 404


def test_put_areas_division_inexistente_es_404() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    response = _client(session).put("/api/v1/divisions/9/areas", json={"area_ids": [1]})
    assert response.status_code == 404


def test_put_areas_con_coordinacion_inactiva_es_422() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(scalar=_division()),
            FakeResult(rows=[Area(id=1, name="Cerrada", active=False)]),
        ]
    )
    response = _client(session).put("/api/v1/divisions/1/areas", json={"area_ids": [1]})
    assert response.status_code == 422
    assert "inactivas" in response.json()["detail"]


def test_put_head_division_inexistente_es_404() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    response = _client(session).put("/api/v1/divisions/9/head", json={"user_id": None})
    assert response.status_code == 404


def test_put_head_usuario_inexistente_es_404() -> None:
    session = FakeAsyncSession(results=[FakeResult(scalar=_division())])
    response = _client(session).put(
        "/api/v1/divisions/1/head", json={"user_id": str(uuid4())}
    )
    assert response.status_code == 404


def test_put_head_usuario_inactivo_es_422() -> None:
    head_id = uuid4()
    session = FakeAsyncSession(
        results=[FakeResult(scalar=_division())],
        objects=[_user(id=head_id, is_active=False)],
    )
    response = _client(session).put(
        "/api/v1/divisions/1/head", json={"user_id": str(head_id)}
    )
    assert response.status_code == 422
    assert "inactivo" in response.json()["detail"]


def test_put_head_quita_al_jefe_actual() -> None:
    current = UserDivision(user_id=uuid4(), division_id=1)
    session = FakeAsyncSession(
        results=[
            FakeResult(scalar=_division()),  # división existe
            FakeResult(rows=[current]),  # jefe actual
            FakeResult(rows=[_division()]),  # detalle
            FakeResult(rows=[]),
            FakeResult(rows=[]),
        ]
    )
    response = _client(session).put("/api/v1/divisions/1/head", json={"user_id": None})
    assert response.status_code == 200
    assert session.deleted == [current]
    assert session.committed == 1


# ---------------------------------------------------------------------------
# Fallos de base de datos → 503 (nunca 500)
# ---------------------------------------------------------------------------


def test_list_divisions_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).get("/api/v1/divisions")
    assert response.status_code == 503


def test_read_division_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).get("/api/v1/divisions/1")
    assert response.status_code == 503


def test_create_division_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).post("/api/v1/divisions", json={"name": "Norte"})
    assert response.status_code == 503


def test_patch_division_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).patch("/api/v1/divisions/1", json={"name": "Sur"})
    assert response.status_code == 503


def test_delete_division_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).delete("/api/v1/divisions/1")
    assert response.status_code == 503


def test_put_areas_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).put(
        "/api/v1/divisions/1/areas", json={"area_ids": [1]}
    )
    assert response.status_code == 503


def test_put_head_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).put(
        "/api/v1/divisions/1/head", json={"user_id": None}
    )
    assert response.status_code == 503


def test_mine_bd_caída_es_503() -> None:
    response = _client(BrokenSession()).get("/api/v1/divisions/mine")
    assert response.status_code == 503
