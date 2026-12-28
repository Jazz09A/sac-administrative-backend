"""Visibilidad por jerarquía en `GET /areas/assignments` (solo lectura).

El gerente ve todo; el jefe de división solo la gente de las coordinaciones
de sus divisiones; el coordinador solo la de su coordinación; el fiscal no
consulta el personal. La escritura (`PUT/DELETE`) sigue siendo solo admin
(no se prueba aquí: sigue con `require_admin`).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from uuid import uuid4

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

from src.api.v1 import areas as areas_module
from src.core.database import get_db
from src.core.roles import (
    ROLE_COORDINADOR,
    ROLE_FISCAL,
    ROLE_GERENTE,
    ROLE_JEFE_DIVISION,
)
from src.core.security import CurrentUser, get_current_user
from src.models.area import Area
from src.models.user import User

MIA = "Fiscalización"
OTRA = "Jurídico"


def _user(person_id: str, role: str) -> User:
    return User(
        id=uuid4(),
        person_id=person_id,
        full_name=f"Funcionario {person_id}",
        role=role,
        is_active=True,
        hashed_password="x",
    )


def _assignment_rows() -> list[tuple[User, int, str]]:
    return [
        (_user("V10000001", ROLE_FISCAL), 1, MIA),
        (_user("V10000002", ROLE_COORDINADOR), 2, OTRA),
    ]


def _client(session: FakeAsyncSession, role: str) -> TestClient:
    app = FastAPI()
    app.include_router(areas_module.router, prefix="/api/v1/areas")

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        person_id="V12345678", role=role
    )
    return TestClient(app)


def test_gerente_ve_todos_los_usuarios() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=_assignment_rows())])
    response = _client(session, ROLE_GERENTE).get("/api/v1/areas/assignments")
    assert response.status_code == 200
    assert [row["area_name"] for row in response.json()] == [MIA, OTRA]


def test_coordinador_solo_ve_su_coordinacion() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(scalar=_user("V12345678", ROLE_COORDINADOR)),  # quién soy
            FakeResult(scalar=Area(id=1, name=MIA, active=True)),  # mi adscripción
            FakeResult(rows=_assignment_rows()),  # el personal completo
        ]
    )
    response = _client(session, ROLE_COORDINADOR).get("/api/v1/areas/assignments")
    assert response.status_code == 200
    assert [row["area_name"] for row in response.json()] == [MIA]


def test_jefe_de_division_ve_sus_coordinaciones() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(rows=[5]),  # divisiones que dirige
            FakeResult(rows=[Area(id=2, name=OTRA, active=True)]),  # sus áreas
            FakeResult(rows=_assignment_rows()),  # el personal completo
        ]
    )
    response = _client(session, ROLE_JEFE_DIVISION).get("/api/v1/areas/assignments")
    assert response.status_code == 200
    assert [row["area_name"] for row in response.json()] == [OTRA]


def test_fiscal_no_consulta_el_personal() -> None:
    session = FakeAsyncSession(results=[])  # fail ruidoso si consultara la BD
    response = _client(session, ROLE_FISCAL).get("/api/v1/areas/assignments")
    assert response.status_code == 403
