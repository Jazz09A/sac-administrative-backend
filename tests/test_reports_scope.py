"""
F5 — alcance de datos en los reportes (`/visits/reports/*` y `/live/active`).

El frontend oculta lo que no corresponde, pero el backend manda: aquí se
verifica que cada rol solo reciba sus coordinaciones (y su persona), que
pedir un área fuera del alcance sea 403 y que el rol sin adscripción no
vea nada (fail-closed).

El servicio de visitas se sustituye por un stub (monkeypatch de
`_visit_service`) para ejercitar el camino completo del endpoint sin BD;
el único acceso a datos real es el resolución del alcance, encolado con
`FakeAsyncSession`.
"""

from __future__ import annotations

import os
import sys
from datetime import date, time
from pathlib import Path
from uuid import uuid4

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

from src.api.v1 import visits as visits_module
from src.core.database import get_db
from src.core.roles import ROLE_FISCAL, ROLE_GERENTE, ROLE_JEFE_DIVISION
from src.core.security import CurrentUser, get_current_user
from src.models.area import Area
from src.models.contributor import Contributor, ContributorType
from src.models.fiscal import Fiscal
from src.models.user import User
from src.models.visit import Visit
from src.models.visit_audit import (
    ActiveAttentionItem,
    AreaReportItem,
    DerivationReportItem,
    OfficerReportItem,
    ReversalReportItem,
)

PERSON_ID = "V10000001"
MIA = "Fiscalización"
OTRA = "Jurídico"

FISCAL = CurrentUser(person_id=PERSON_ID, role=ROLE_FISCAL)


class StubService:
    """Sustituye a `VisitService`: devuelve ítems fijos y registra kwargs."""

    def __init__(self, items: list | None = None) -> None:
        self.items = items or []
        self.calls: list[tuple[str, dict]] = []

    async def report_areas(self, **kwargs):
        self.calls.append(("report_areas", kwargs))
        return list(self.items)

    async def report_officers(self, **kwargs):
        self.calls.append(("report_officers", kwargs))
        return list(self.items)

    async def list_reversals(self, **kwargs):
        self.calls.append(("list_reversals", kwargs))
        return list(self.items)

    async def list_derivations(self, **kwargs):
        self.calls.append(("list_derivations", kwargs))
        return list(self.items)

    async def live_active(self, **kwargs):
        self.calls.append(("live_active", kwargs))
        return list(self.items)


def _scope_session(area: Area | None = None) -> FakeAsyncSession:
    """Resolución del alcance: usuario + (opcional) su adscripción.

    Sin `area` la consulta de usuario no devuelve fila: no hay adscripción.
    """
    if area is None:
        return FakeAsyncSession(results=[FakeResult(rows=[])])
    user = User(
        id=uuid4(),
        person_id=PERSON_ID,
        full_name="Ana Oficial",
        role=ROLE_FISCAL,
        is_active=True,
        hashed_password="x",
    )
    return FakeAsyncSession(results=[FakeResult(scalar=user), FakeResult(scalar=area)])


def _jefe_session(area_names: list[str]) -> FakeAsyncSession:
    """Alcance del jefe: sus divisiones → sus coordinaciones."""
    return FakeAsyncSession(
        results=[
            FakeResult(rows=[1]),
            FakeResult(
                rows=[Area(id=index + 1, name=name, active=True) for index, name in enumerate(area_names)]
            ),
        ]
    )


def _client(session: FakeAsyncSession, user: CurrentUser = FISCAL) -> TestClient:
    app = FastAPI()
    app.include_router(visits_module.router, prefix="/api/v1/visits")

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


def _patch_service(monkeypatch, items: list) -> StubService:
    stub = StubService(items)
    monkeypatch.setattr(visits_module, "_visit_service", lambda *args, **kwargs: stub)
    return stub


REPORT_PATHS = [
    "/api/v1/visits/reports/fiscals",
    "/api/v1/visits/reports/areas",
    "/api/v1/visits/reports/officers",
    "/api/v1/visits/reports/reversals",
    "/api/v1/visits/reports/derivations",
    "/api/v1/visits/live/active",
]


@pytest.mark.parametrize("path", REPORT_PATHS)
def test_rol_sin_adscripcion_no_ve_nada(path: str, monkeypatch) -> None:
    """Fail-closed: sin adscripción no hay coordinaciones que devolver."""
    stub = _patch_service(monkeypatch, [AreaReportItem(department=MIA)])
    response = _client(_scope_session()).get(path)
    assert response.status_code == 200
    body = response.json()
    assert body.get("items", []) == []
    assert body.get("total", 0) == 0
    assert stub.calls == []  # ni siquiera se consulta el servicio


def test_fiscal_ve_solo_su_coordinacion(monkeypatch) -> None:
    stub = _patch_service(
        monkeypatch,
        [AreaReportItem(department=MIA), AreaReportItem(department=OTRA)],
    )
    session = _scope_session(Area(id=1, name=MIA, active=True))
    response = _client(session).get("/api/v1/visits/reports/areas")
    assert response.status_code == 200
    assert [item["department"] for item in response.json()["items"]] == [MIA]
    # Una sola coordinación: se filtra en la consulta y además post-filtra.
    assert stub.calls[0][1]["department"] == MIA


def test_reporte_por_funcionario_acota_a_la_persona_del_fiscal(monkeypatch) -> None:
    stub = _patch_service(
        monkeypatch,
        [
            OfficerReportItem(actor_person_id=PERSON_ID, atenciones=3),
            OfficerReportItem(actor_person_id="V99999999", atenciones=9),
        ],
    )
    session = _scope_session(Area(id=1, name=MIA, active=True))
    response = _client(session).get("/api/v1/visits/reports/officers")
    assert response.status_code == 200
    _, kwargs = stub.calls[0]
    assert kwargs["actor_person_id"] == PERSON_ID
    assert kwargs["departments"] == (MIA,)
    assert kwargs["department"] is None  # el preview DEV solo aplica a admin


def test_pedir_coordinacion_fuera_del_alcance_es_403() -> None:
    session = _scope_session(Area(id=1, name=MIA, active=True))
    response = _client(session).get(
        "/api/v1/visits/reports/areas", params={"departamento": OTRA}
    )
    assert response.status_code == 403
    assert "alcance" in response.json()["detail"].lower()


def test_jefe_con_varias_coordinaciones_post_filtra(monkeypatch) -> None:
    stub = _patch_service(
        monkeypatch,
        [
            AreaReportItem(department=MIA),
            AreaReportItem(department=OTRA),
            AreaReportItem(department="Tributos Internos"),
        ],
    )
    session = _jefe_session([MIA, OTRA])
    response = _client(session, CurrentUser(person_id=PERSON_ID, role=ROLE_JEFE_DIVISION)).get(
        "/api/v1/visits/reports/areas"
    )
    assert response.status_code == 200
    assert [item["department"] for item in response.json()["items"]] == [MIA, OTRA]
    assert stub.calls[0][1]["department"] is None  # el servicio no filtra: el alcance sí


def test_gerente_ve_todo_sin_restriccion(monkeypatch) -> None:
    """El gerente es global: ve todas las coordinaciones sin consultar
    adscripciones de división (misma vista de datos que el admin)."""
    stub = _patch_service(
        monkeypatch,
        [
            AreaReportItem(department=MIA),
            AreaReportItem(department=OTRA),
        ],
    )
    # Sin área adscrita (gerente global): la única consulta es el lookup
    # del usuario, que no devuelve fila.
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    response = _client(session, CurrentUser(person_id=PERSON_ID, role=ROLE_GERENTE)).get(
        "/api/v1/visits/reports/areas"
    )
    assert response.status_code == 200
    assert [item["department"] for item in response.json()["items"]] == [MIA, OTRA]
    assert stub.calls[0][1]["department"] is None


def test_reversiones_se_acotan_a_la_coordinacion(monkeypatch) -> None:
    _patch_service(
        monkeypatch,
        [
            ReversalReportItem(
                transition_id=1,
                visit_id=uuid4(),
                department=MIA,
                from_status="en_atencion",
                to_status="espera",
                actor_person_id=PERSON_ID,
            ),
            ReversalReportItem(
                transition_id=2,
                visit_id=uuid4(),
                department=OTRA,
                from_status="en_atencion",
                to_status="espera",
                actor_person_id="V99999999",
            ),
        ],
    )
    session = _scope_session(Area(id=1, name=MIA, active=True))
    response = _client(session).get("/api/v1/visits/reports/reversals")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["department"] == MIA


def test_derivaciones_cuentan_si_tocan_la_coordinacion(monkeypatch) -> None:
    def _derivation(from_area: str, to_area: str) -> DerivationReportItem:
        return DerivationReportItem(
            handoff_id=1,
            visit_id=uuid4(),
            from_area_name=from_area,
            to_area_name=to_area,
            reason="carga",
            actor_person_id=PERSON_ID,
        )

    _patch_service(
        monkeypatch,
        [
            _derivation(OTRA, MIA),  # entra a mi coordinación: cuenta
            _derivation("Tributos Internos", "Admisión"),  # ajena: no cuenta
        ],
    )
    session = _scope_session(Area(id=1, name=MIA, active=True))
    response = _client(session).get("/api/v1/visits/reports/derivations")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["to_area_name"] == MIA


def test_vista_en_viva_se_acota(monkeypatch) -> None:
    _patch_service(
        monkeypatch,
        [
            ActiveAttentionItem(visit_id=uuid4(), department=MIA),
            ActiveAttentionItem(visit_id=uuid4(), department=OTRA),
        ],
    )
    session = _scope_session(Area(id=1, name=MIA, active=True))
    response = _client(session).get("/api/v1/visits/live/active")
    assert response.status_code == 200
    assert [item["department"] for item in response.json()["items"]] == [MIA]


def test_reporte_por_fiscal_filtra_por_coordinacion() -> None:
    """El endpoint consulta la BD con `Visit.department` acotado al rol."""
    visit = Visit(
        contributor_id=1,
        department=MIA,
        status="espera",
        entry_date=date(2026, 12, 28),
        entry_time=time(8, 0),
    )
    contributor = Contributor(
        id=1,
        type=ContributorType.NATURAL,
        name="Juan Pérez",
        rif="J-12345678-9",
    )
    fiscal = Fiscal(id=7, external_id="F007", name="María Fiscal")
    session = FakeAsyncSession(
        results=[
            FakeResult(scalar=User(  # alcance: su adscripción
                id=uuid4(),
                person_id=PERSON_ID,
                full_name="Ana Oficial",
                role=ROLE_FISCAL,
                is_active=True,
                hashed_password="x",
            )),
            FakeResult(scalar=Area(id=1, name=MIA, active=True)),
            FakeResult(scalar=1),  # total
            FakeResult(rows=[(visit, contributor, fiscal)]),
        ]
    )
    response = _client(session).get("/api/v1/visits/reports/fiscals")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["contributor_name"] == "Juan Pérez"
    assert body["items"][0]["department"] == MIA
