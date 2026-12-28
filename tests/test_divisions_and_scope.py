"""
F5 — acceso por roles: catálogo, alcance de datos y divisiones.

Sin BD real: `FakeAsyncSession` encola los resultados en orden (mismo
patrón que el resto de la suite); si el código consulta de más, el test
falla ruidosamente.

Contratos verificados:
 - catálogo nuevo de roles (y rechazo de los viejos) en la validación;
 - alcance por rol: admin todo, fiscal su persona/coordinación,
   coordinador su coordinación, jefe sus divisiones, portero 403;
 - divisiones: CRUD, coordinaciones (una por división) y jefe con rol
   validado;
 - `GET /divisions/mine` solo para jefe/admin.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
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

from src.api.v1.divisions import router as divisions_router
from src.core.database import get_db
from src.core.roles import (
    OPERATOR_ROLES,
    ROLE_ADMIN,
    ROLE_COORDINADOR,
    ROLE_FISCAL,
    ROLE_GERENTE,
    ROLE_JEFE_DIVISION,
    ROLE_PORTERO,
    VALID_ROLES,
    is_valid_role,
    role_label,
)
from src.core.scope import ReportScope, resolve_report_scope
from src.core.security import CurrentUser, get_current_user
from src.crud import divisions as divisions_crud
from src.models.area import Area
from src.models.division import (
    Division,
    DivisionArea,
    DivisionCreate,
    DivisionPublic,
    DivisionUpdate,
    UserDivision,
)
from src.models.user import User, UserCreate, UserUpdate

PERSON_ID = "V10000001"


class DepartmentItem:
    """Ítem mínimo de reporte con `department` (igual que los modelos)."""

    def __init__(self, department: str | None) -> None:
        self.department = department

    def __eq__(self, other: object) -> bool:
        return isinstance(other, DepartmentItem) and self.department == other.department


def _user(**kwargs) -> User:
    payload = {
        "id": uuid4(),
        "person_id": PERSON_ID,
        "full_name": "Ana Oficial",
        "role": ROLE_FISCAL,
        "is_active": True,
        "hashed_password": "x",
    }
    payload.update(kwargs)
    return User(**payload)


def _area(**kwargs) -> Area:
    payload = {"id": 1, "name": "Fiscalización", "active": True}
    payload.update(kwargs)
    return Area(**payload)


def _division(**kwargs) -> Division:
    payload = {"id": 1, "name": "Norte", "active": True}
    payload.update(kwargs)
    return Division(**payload)


def _client(session: FakeAsyncSession, user: CurrentUser | None = None) -> TestClient:
    app = FastAPI()
    app.include_router(divisions_router, prefix="/api/v1/divisions")

    async def override_get_db():
        yield session

    app.dependency_overrides[get_db] = override_get_db
    if user is not None:
        # Sustituye la lectura del JWT: el rol a probar se pasa directo.
        app.dependency_overrides[get_current_user] = lambda: user
    return TestClient(app)


ADMIN = CurrentUser(person_id=PERSON_ID, role=ROLE_ADMIN)


# ---------------------------------------------------------------------------
# Catálogo de roles
# ---------------------------------------------------------------------------


def test_catalogo_de_roles_es_el_nuevo() -> None:
    assert VALID_ROLES == {
        ROLE_ADMIN,
        ROLE_GERENTE,
        ROLE_JEFE_DIVISION,
        ROLE_COORDINADOR,
        ROLE_FISCAL,
        ROLE_PORTERO,
    }
    assert OPERATOR_ROLES == VALID_ROLES
    assert is_valid_role(ROLE_JEFE_DIVISION) is True
    assert is_valid_role("officer") is False
    assert is_valid_role(None) is False


def test_role_label_es_legible_y_tolerante() -> None:
    assert role_label(ROLE_JEFE_DIVISION) == "Jefe de división"
    assert role_label("rol_raro") == "rol_raro"
    assert role_label(None) == ""


@pytest.mark.parametrize(
    "role",
    [
        ROLE_ADMIN,
        ROLE_GERENTE,
        ROLE_JEFE_DIVISION,
        ROLE_COORDINADOR,
        ROLE_FISCAL,
        ROLE_PORTERO,
    ],
)
def test_user_create_acepta_el_catalogo_vigente(role: str) -> None:
    user = UserCreate(
        person_id="V12345678",
        full_name="Operador",
        password="password1",
        role=role,
    )
    assert user.role == role


@pytest.mark.parametrize("role", ["gate", "officer", "manager", "user", "visitor"])
def test_user_create_rechaza_roles_fuera_de_catalogo(role: str) -> None:
    with pytest.raises(ValidationError):
        UserCreate(
            person_id="V12345678",
            full_name="Operador",
            password="password1",
            role=role,
        )


def test_user_update_rechaza_rol_desconocido() -> None:
    with pytest.raises(ValidationError):
        UserUpdate(role="officer")
    assert UserUpdate(role=ROLE_COORDINADOR).role == ROLE_COORDINADOR


# ---------------------------------------------------------------------------
# Alcance de datos por rol
# ---------------------------------------------------------------------------


def test_report_scope_admin_es_irrestricto() -> None:
    scope = ReportScope()
    assert scope.unrestricted is True
    assert scope.allows_department(None) is True
    assert scope.allows_department("Cualquier área") is True


def test_report_scope_filtra_por_departamento() -> None:
    scope = ReportScope(departments=("Fiscalización",))
    assert scope.unrestricted is False
    assert scope.allows_department("Fiscalización") is True
    assert scope.allows_department("Jurídico") is False
    assert scope.allows_department(None) is False

    items = [
        DepartmentItem("Fiscalización"),
        DepartmentItem("Jurídico"),
        DepartmentItem(None),
    ]
    assert scope.filter_items(items) == [items[0]]


def test_report_scope_sin_adscripcion_no_ve_nada() -> None:
    scope = ReportScope(departments=())
    assert scope.allows_department("Fiscalización") is False
    assert scope.filter_items([DepartmentItem("Fiscalización")]) == []


@pytest.mark.asyncio
async def test_resolve_scope_admin_no_consulta_la_bd() -> None:
    # Sin resultados encolados: cualquier consulta fallaría ruidosamente.
    session = FakeAsyncSession()
    scope = await resolve_report_scope(session, CurrentUser(person_id=PERSON_ID, role=ROLE_ADMIN))
    assert scope.unrestricted is True


@pytest.mark.asyncio
async def test_resolve_scope_portero_es_403() -> None:
    session = FakeAsyncSession()
    with pytest.raises(HTTPException) as exc:
        await resolve_report_scope(session, CurrentUser(person_id=PERSON_ID, role=ROLE_PORTERO))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_resolve_scope_rol_fuera_de_catalogo_es_403() -> None:
    session = FakeAsyncSession()
    with pytest.raises(HTTPException) as exc:
        await resolve_report_scope(session, CurrentUser(person_id=PERSON_ID, role="officer"))
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_resolve_scope_fiscal_acotado_a_su_persona_y_coordinacion() -> None:
    session = FakeAsyncSession(results=[FakeResult(scalar=_user()), FakeResult(scalar=_area())])
    scope = await resolve_report_scope(session, CurrentUser(person_id=PERSON_ID, role=ROLE_FISCAL))
    assert scope.departments == ("Fiscalización",)
    assert scope.person_id == PERSON_ID


@pytest.mark.asyncio
async def test_resolve_scope_fiscal_sin_adscripcion_no_ve_nada() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    scope = await resolve_report_scope(session, CurrentUser(person_id=PERSON_ID, role=ROLE_FISCAL))
    assert scope.departments == ()


@pytest.mark.asyncio
async def test_resolve_scope_coordinador_acotado_sin_persona() -> None:
    session = FakeAsyncSession(results=[FakeResult(scalar=_user()), FakeResult(scalar=_area())])
    scope = await resolve_report_scope(
        session, CurrentUser(person_id=PERSON_ID, role=ROLE_COORDINADOR)
    )
    assert scope.departments == ("Fiscalización",)
    assert scope.person_id is None


@pytest.mark.asyncio
async def test_resolve_scope_jefe_usa_sus_divisiones() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(rows=[1]),
            FakeResult(rows=[_area(id=1, name="Fiscalización"), _area(id=2, name="Jurídico")]),
        ]
    )
    scope = await resolve_report_scope(
        session, CurrentUser(person_id=PERSON_ID, role=ROLE_JEFE_DIVISION)
    )
    assert scope.departments == ("Fiscalización", "Jurídico")
    assert scope.person_id is None


# ---------------------------------------------------------------------------
# Modelo de división
# ---------------------------------------------------------------------------


def test_division_create_normaliza_el_nombre() -> None:
    assert DivisionCreate(name="  Fiscalización  ").name == "Fiscalización"
    with pytest.raises(ValidationError):
        DivisionCreate(name="   ")


def test_division_update_con_nombre_opcional() -> None:
    assert DivisionUpdate(name=None).name is None
    assert DivisionUpdate(name=" Tributos Internos ").name == "Tributos Internos"


def test_division_public_acepta_payload_de_tabla() -> None:
    public = DivisionPublic.model_validate(
        {
            "id": 1,
            "name": "Norte",
            "description": None,
            "active": True,
            "area_ids": [1, 2],
            "area_names": ["Fiscalización", "Jurídico"],
            "head_user_id": None,
            "head_name": None,
        }
    )
    assert public.area_names == ["Fiscalización", "Jurídico"]
    assert public.head_user_id is None


# ---------------------------------------------------------------------------
# CRUD de divisiones
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_set_division_areas_reemplaza_el_set() -> None:
    existing = DivisionArea(division_id=1, area_id=2)
    session = FakeAsyncSession(results=[FakeResult(rows=[existing]), FakeResult(rows=[])])
    result = await divisions_crud.set_division_areas(session, 1, [1, 1, 3])  # type: ignore[arg-type]
    assert result == [1, 3]  # deduplicado
    assert session.deleted == [existing]
    assert [obj.area_id for obj in session.added] == [1, 3]
    assert session.committed == 1


@pytest.mark.asyncio
async def test_set_division_head_designa_y_quita() -> None:
    head_id = uuid4()
    current = UserDivision(user_id=head_id, division_id=1)
    session = FakeAsyncSession(results=[FakeResult(rows=[current]), FakeResult(rows=[])])
    await divisions_crud.set_division_head(session, 1, uuid4())  # type: ignore[arg-type]
    assert session.deleted == [current]
    assert len(session.added) == 1
    assert session.committed == 1

    # Quitar al jefe: solo borra, no agrega.
    session2 = FakeAsyncSession(results=[FakeResult(rows=[current])])
    await divisions_crud.set_division_head(session2, 1, None)  # type: ignore[arg-type]
    assert session2.deleted == [current]
    assert session2.added == []
    assert session2.committed == 1


@pytest.mark.asyncio
async def test_get_division_scope_sin_divisiones_devuelve_vacio() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    scope = await divisions_crud.get_division_scope_by_person_id(session, PERSON_ID)  # type: ignore[arg-type]
    assert scope == []


@pytest.mark.asyncio
async def test_get_division_scope_trae_coordinaciones_y_personas() -> None:
    jefe = _user(role=ROLE_JEFE_DIVISION)
    area = _area(id=5, name="Fiscalización")
    session = FakeAsyncSession(
        results=[
            FakeResult(rows=[1]),
            FakeResult(rows=[_division(id=1, name="Norte")]),
            FakeResult(rows=[(DivisionArea(division_id=1, area_id=5), area)]),
            FakeResult(rows=[(_user(role=ROLE_FISCAL), 5)]),
        ]
    )
    items = await divisions_crud.get_division_scope_by_person_id(session, jefe.person_id)  # type: ignore[arg-type]
    assert len(items) == 1
    assert items[0].division_name == "Norte"
    assert items[0].areas[0].area_name == "Fiscalización"
    assert items[0].areas[0].users[0].full_name == "Ana Oficial"


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


def test_divisions_mine_rechaza_rol_no_jefe() -> None:
    # Sin resultados encolados: si el endpoint llegara a consultar, falla.
    for role in (ROLE_FISCAL, ROLE_COORDINADOR, ROLE_PORTERO):
        client = _client(FakeAsyncSession(), CurrentUser(person_id=PERSON_ID, role=role))
        response = client.get("/api/v1/divisions/mine")
        assert response.status_code == 403, f"rol {role} no debería acceder"


def test_divisions_mine_devuelve_el_ambito_del_jefe() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[1]), FakeResult(rows=[])])
    client = _client(session, CurrentUser(person_id=PERSON_ID, role=ROLE_JEFE_DIVISION))
    response = client.get("/api/v1/divisions/mine")
    assert response.status_code == 200
    assert response.json() == []


def test_divisions_crud_requiere_admin() -> None:
    client = _client(FakeAsyncSession(), CurrentUser(person_id=PERSON_ID, role=ROLE_COORDINADOR))
    response = client.get("/api/v1/divisions")
    assert response.status_code == 403


def test_divisions_list_vacio() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    client = _client(session, ADMIN)
    response = client.get("/api/v1/divisions")
    assert response.status_code == 200
    assert response.json() == []


def test_divisions_crea_division() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(rows=[]),  # nombre disponible
            FakeResult(rows=[_division(id=1, name="Norte")]),  # detalle: división
            FakeResult(rows=[]),  # detalle: coordinaciones
            FakeResult(rows=[]),  # detalle: jefe
        ]
    )
    client = _client(session, ADMIN)
    response = client.post("/api/v1/divisions", json={"name": "Norte"})
    assert response.status_code == 201
    assert response.json()["name"] == "Norte"
    assert response.json()["area_ids"] == []  # recién creada, sin coordinaciones
    assert session.committed == 1
    assert session.refreshed  # la BD devolvió la PK


def test_divisions_nombre_duplicado_es_409() -> None:
    session = FakeAsyncSession(results=[FakeResult(scalar=_division())])
    client = _client(session, ADMIN)
    response = client.post("/api/v1/divisions", json={"name": "Norte"})
    assert response.status_code == 409


def test_divisions_get_inexistente_es_404() -> None:
    session = FakeAsyncSession(results=[FakeResult(rows=[])])
    client = _client(session, ADMIN)
    response = client.get("/api/v1/divisions/99")
    assert response.status_code == 404


def test_divisions_actualiza_y_desactiva() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(rows=[]),  # nombre no usado
            FakeResult(scalar=_division()),  # update: fila a modificar
            FakeResult(rows=[_division(name="Norte")]),  # detalle
            FakeResult(rows=[]),
            FakeResult(rows=[]),
        ]
    )
    client = _client(session, ADMIN)
    response = client.patch("/api/v1/divisions/1", json={"name": "Norte"})
    assert response.status_code == 200
    assert response.json()["name"] == "Norte"

    session2 = FakeAsyncSession(
        results=[
            FakeResult(scalar=_division()),  # deactivate: fila a modificar
            FakeResult(rows=[_division(active=False)]),
            FakeResult(rows=[]),
            FakeResult(rows=[]),
        ]
    )
    response2 = _client(session2, ADMIN).delete("/api/v1/divisions/1")
    assert response2.status_code == 200
    assert response2.json()["active"] is False


def test_division_areas_rechaza_coordinacion_desconocida() -> None:
    session = FakeAsyncSession(
        results=[
            FakeResult(scalar=_division()),  # división existe
            FakeResult(rows=[]),  # ninguna área coincide
        ]
    )
    client = _client(session, ADMIN)
    response = client.put("/api/v1/divisions/1/areas", json={"area_ids": [7]})
    assert response.status_code == 422
    assert "no encontradas" in response.json()["detail"]


def test_division_areas_asigna_coordinaciones_validas() -> None:
    area = _area(id=1, active=True)
    session = FakeAsyncSession(
        results=[
            FakeResult(scalar=_division()),  # división existe
            FakeResult(rows=[area]),  # área válida
            FakeResult(rows=[]),  # sin coordinaciones previas
            FakeResult(rows=[]),  # ninguna en otra división
            FakeResult(rows=[_division()]),  # detalle: división
            FakeResult(rows=[(DivisionArea(division_id=1, area_id=1), area)]),  # detalle: áreas
            FakeResult(rows=[]),  # detalle: jefe
        ]
    )
    client = _client(session, ADMIN)
    response = client.put("/api/v1/divisions/1/areas", json={"area_ids": [1]})
    assert response.status_code == 200
    assert response.json()["area_ids"] == [1]


def test_division_head_rechaza_usuario_sin_rol_jefe() -> None:
    head_id = uuid4()
    session = FakeAsyncSession(
        results=[FakeResult(scalar=_division())],
        objects=[_user(id=head_id, role=ROLE_FISCAL)],
    )
    client = _client(session, ADMIN)
    response = client.put("/api/v1/divisions/1/head", json={"user_id": str(head_id)})
    assert response.status_code == 422
    assert "jefe_division" in response.json()["detail"]


def test_division_head_designa_al_jefe() -> None:
    head_id = uuid4()
    session = FakeAsyncSession(
        results=[
            FakeResult(scalar=_division()),  # división existe
            FakeResult(rows=[]),  # sin jefe previo
            FakeResult(rows=[]),  # no dirigía otra división
            FakeResult(rows=[_division()]),  # detalle
            FakeResult(rows=[]),
            FakeResult(rows=[]),
        ],
        objects=[_user(id=head_id, role=ROLE_JEFE_DIVISION)],
    )
    client = _client(session, ADMIN)
    response = client.put("/api/v1/divisions/1/head", json={"user_id": str(head_id)})
    assert response.status_code == 200
    assert session.committed == 1
