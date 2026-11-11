"""
Tests F5: CRUD de áreas/adscripciones y de contribuyentes con sesión falsa.

La suite no toca BD: los resultados se encolan por orden de `execute()`.
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

sys.path.append(str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parent))

from fake_session import FakeAsyncSession, FakeResult

# Registra todos los mappers antes de usar los modelos (mismo patrón que
# src/core/database.py): las relaciones cruzadas necesitan las clases.
import src.models.area  # noqa: F401
import src.models.contributor  # noqa: F401
import src.models.face_template  # noqa: F401
import src.models.fiscal  # noqa: F401
import src.models.photo  # noqa: F401
import src.models.user  # noqa: F401
import src.models.visit  # noqa: F401
from src.crud.areas import (
    assign_user_area,
    create_area,
    deactivate_area,
    get_area_by_id,
    get_area_by_name,
    get_user_area,
    get_user_area_by_person_id,
    list_areas,
    list_user_assignments,
    unassign_user_area,
    update_area,
)
from src.crud.contributors import (
    create_contributor,
    delete_contributor,
    get_contributor,
    get_contributor_by_cedula,
    get_contributor_by_name,
    get_contributor_by_rif,
    get_contributors,
    get_or_create_contributor_by_cedula,
    get_or_create_contributor_for_visit,
    update_contributor,
)
from src.models.area import Area, AreaUpdate, UserArea
from src.models.contributor import (
    Contributor,
    ContributorCreate,
    ContributorType,
    ContributorUpdate,
)
from src.models.user import User

# ---------------------------------------------------------------------------
# Áreas
# ---------------------------------------------------------------------------


def _area(**kwargs) -> Area:
    payload = {"id": 1, "name": "Finanzas", "active": True}
    payload.update(kwargs)
    return Area(**payload)


def _user(**kwargs) -> User:
    payload = {
        "id": uuid4(),
        "person_id": "V10000001",
        "full_name": "Ana Oficial",
        "role": "officer",
        "is_active": True,
        "hashed_password": "x",
    }
    payload.update(kwargs)
    return User(**payload)


@pytest.mark.asyncio
async def test_list_areas_con_y_sin_inactivas() -> None:
    area = _area()
    session = FakeAsyncSession([FakeResult([area]), FakeResult([area])])

    assert await list_areas(session) == [area]  # type: ignore[arg-type]
    assert await list_areas(session, include_inactive=True) == [area]  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_get_area_by_id_y_no_encontrada() -> None:
    area = _area()
    session = FakeAsyncSession([FakeResult([area]), FakeResult([])])

    assert await get_area_by_id(session, 1) == area  # type: ignore[arg-type]
    assert await get_area_by_id(session, 99) is None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_get_area_by_name_normaliza_espacios() -> None:
    area = _area()
    session = FakeAsyncSession([FakeResult([area])])
    found = await get_area_by_name(session, "  finanzas  ")  # type: ignore[arg-type]
    assert found == area


@pytest.mark.asyncio
async def test_create_area_agrega_committed_y_refrescada() -> None:
    session = FakeAsyncSession()
    created = await create_area(session, "Finanzas", "Depto.")  # type: ignore[arg-type]

    assert created.name == "Finanzas"
    assert session.added == [created]
    assert session.committed == 1
    assert session.refreshed == [created]


@pytest.mark.asyncio
async def test_update_area_aplica_payload_y_no_encontrada() -> None:
    area = _area()
    session = FakeAsyncSession([FakeResult([area]), FakeResult([])])

    updated = await update_area(session, 1, AreaUpdate(name="Contabilidad"))  # type: ignore[arg-type]
    assert updated is not None
    assert updated.name == "Contabilidad"
    assert updated.updated_at is not None
    assert session.committed == 1

    missing = await update_area(session, 99, AreaUpdate(name="X"))  # type: ignore[arg-type]
    assert missing is None
    assert session.committed == 1  # sin commit en el no-encontrado


@pytest.mark.asyncio
async def test_deactivate_area_marca_inactiva() -> None:
    area = _area()
    session = FakeAsyncSession([FakeResult([area])])

    result = await deactivate_area(session, 1)  # type: ignore[arg-type]

    assert result is not None
    assert area.active is False


@pytest.mark.asyncio
async def test_get_user_area_devuelve_area_o_none() -> None:
    area = _area()
    session = FakeAsyncSession([FakeResult([area]), FakeResult([])])

    assert await get_user_area(session, uuid4()) == area  # type: ignore[arg-type]
    assert await get_user_area(session, uuid4()) is None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_get_user_area_by_person_id_encadena_consultas() -> None:
    user = _user()
    area = _area()
    session = FakeAsyncSession([FakeResult([user]), FakeResult([area]), FakeResult([])])

    found = await get_user_area_by_person_id(session, " v10000001 ")  # type: ignore[arg-type]
    assert found == area
    # Sin usuario no se consulta el área.
    assert await get_user_area_by_person_id(session, "V99999999") is None  # type: ignore[arg-type]
    assert session.results == []


@pytest.mark.asyncio
async def test_assign_user_area_crea_adscripcion() -> None:
    user = _user()
    area = _area()
    session = FakeAsyncSession(
        results=[FakeResult([area]), FakeResult([])],  # área + adscripción existente
        objects=[user],
    )

    assigned = await assign_user_area(session, user.id, 1)  # type: ignore[arg-type]

    assert assigned == area
    assert any(isinstance(obj, UserArea) for obj in session.added)
    assert session.committed == 1


@pytest.mark.asyncio
async def test_assign_user_area_readscribe_existente() -> None:
    user = _user()
    area = _area(id=2, name="Legal")
    existing = UserArea(user_id=user.id, area_id=1)
    session = FakeAsyncSession(results=[FakeResult([area]), FakeResult([existing])], objects=[user])

    assigned = await assign_user_area(session, user.id, 2)  # type: ignore[arg-type]

    assert assigned == area
    assert existing.area_id == 2
    assert existing.updated_at is not None
    # Re-adscribe la fila existente (no crea otra).
    assert session.added == [existing]


@pytest.mark.asyncio
async def test_assign_user_area_rechaza_inexistente_o_inactiva() -> None:
    user = _user()
    inactive = _area(active=False)
    # Usuario inexistente: ni siquiera se consulta.
    session = FakeAsyncSession(objects=[])
    assert await assign_user_area(session, user.id, 1) is None  # type: ignore[arg-type]

    # Área inexistente.
    session = FakeAsyncSession([FakeResult([])], objects=[user])
    assert await assign_user_area(session, user.id, 1) is None  # type: ignore[arg-type]

    # Área inactiva.
    session = FakeAsyncSession([FakeResult([inactive])], objects=[user])
    assert await assign_user_area(session, user.id, 1) is None  # type: ignore[arg-type]
    assert session.committed == 0


@pytest.mark.asyncio
async def test_assign_user_area_conflicto_hace_rollback() -> None:
    user = _user()
    area = _area()
    session = FakeAsyncSession([FakeResult([area]), FakeResult([])], objects=[user])

    async def boom() -> None:
        raise IntegrityError("insert", {}, Exception("duplicado"))

    session.commit = boom  # type: ignore[method-assign]

    with pytest.raises(IntegrityError):
        await assign_user_area(session, user.id, 1)  # type: ignore[arg-type]
    assert session.rolled_back == 1


@pytest.mark.asyncio
async def test_unassign_user_area() -> None:
    user = _user()
    existing = UserArea(user_id=user.id, area_id=1)
    session = FakeAsyncSession([FakeResult([existing]), FakeResult([])])

    assert await unassign_user_area(session, user.id) is True  # type: ignore[arg-type]
    assert session.deleted == [existing]
    assert await unassign_user_area(session, user.id) is False  # type: ignore[arg-type]
    assert session.committed == 1


@pytest.mark.asyncio
async def test_list_user_assignments_empaqueta_filas() -> None:
    user = _user()
    orphan = _user(person_id="V10000002", full_name="Berta Oficial")
    session = FakeAsyncSession([FakeResult([(user, 1, "Finanzas"), (orphan, None, None)])])

    rows = await list_user_assignments(session)  # type: ignore[arg-type]

    assert rows == [
        {
            "user_id": user.id,
            "person_id": "V10000001",
            "full_name": "Ana Oficial",
            "role": "officer",
            "is_active": True,
            "area_id": 1,
            "area_name": "Finanzas",
        },
        {
            "user_id": orphan.id,
            "person_id": "V10000002",
            "full_name": "Berta Oficial",
            "role": "officer",
            "is_active": True,
            "area_id": None,
            "area_name": None,
        },
    ]


# ---------------------------------------------------------------------------
# Contribuyentes
# ---------------------------------------------------------------------------


def _contributor(**kwargs) -> Contributor:
    payload = {
        "id": 1,
        "cedula": "V12345678",
        "name": "María Pérez",
        "type": ContributorType.NATURAL,
    }
    payload.update(kwargs)
    return Contributor(**payload)


@pytest.mark.asyncio
async def test_get_contributor_by_cedula() -> None:
    contributor = _contributor()
    session = FakeAsyncSession([FakeResult([contributor]), FakeResult([])])

    assert await get_contributor_by_cedula(session, " V12345678 ") == contributor  # type: ignore[arg-type]
    # Cédula vacía: ni se consulta.
    assert await get_contributor_by_cedula(session, "   ") is None  # type: ignore[arg-type]
    assert await get_contributor_by_cedula(session, "V00000000") is None  # type: ignore[arg-type]
    assert session.results == []


@pytest.mark.asyncio
async def test_get_contributor_by_rif_y_nombre() -> None:
    contributor = _contributor(rif="J-12345678-9")
    session = FakeAsyncSession([FakeResult([contributor]), FakeResult([])])

    assert await get_contributor_by_rif(session, "J-12345678-9") == contributor  # type: ignore[arg-type]
    assert await get_contributor_by_rif(session, "J-00000000-0") is None  # type: ignore[arg-type]

    session = FakeAsyncSession([FakeResult([contributor])])
    found = await get_contributor_by_name(session, "  maría pérez ")  # type: ignore[arg-type]
    assert found == contributor


@pytest.mark.asyncio
async def test_get_contributor_por_id_y_listado() -> None:
    contributor = _contributor()
    session = FakeAsyncSession([FakeResult([contributor])], objects=[contributor])

    assert await get_contributor(session, 1) == contributor  # type: ignore[arg-type]
    assert await get_contributor(session, 99) is None  # type: ignore[arg-type]
    assert await get_contributors(session) == [contributor]  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_create_contributor_get_or_create() -> None:
    existing = _contributor()
    # Por cédula: devuelve la existente sin insertar.
    session = FakeAsyncSession([FakeResult([existing])])
    assert await create_contributor(session, ContributorCreate(type="persona natural", cedula="V12345678")) == existing  # type: ignore[arg-type]
    assert session.committed == 0

    # Por RIF (sin cédula): devuelve la existente.
    session = FakeAsyncSession([FakeResult([existing])])
    created = await create_contributor(
        session, ContributorCreate(type="persona natural", rif="J-12345678-9")
    )
    assert created == existing
    assert session.committed == 0

    # Nueva: inserta.
    session = FakeAsyncSession([FakeResult([])])
    created = await create_contributor(
        session, ContributorCreate(type="persona natural", cedula="V99999999")
    )
    assert created.cedula == "V99999999"
    assert session.committed == 1
    assert session.refreshed == [created]


@pytest.mark.asyncio
async def test_get_or_create_by_cedula_validaciones() -> None:
    session = FakeAsyncSession()
    with pytest.raises(ValueError, match="Cédula"):
        await get_or_create_contributor_by_cedula(session, "   ")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="temporal"):
        await get_or_create_contributor_by_cedula(
            session, "V12345678", rif="TEMP-001"
        )  # type: ignore[arg-type]
    assert session.results == []


@pytest.mark.asyncio
async def test_get_or_create_by_cedula_existe_o_crea() -> None:
    existing = _contributor()
    session = FakeAsyncSession([FakeResult([existing])])
    assert await get_or_create_contributor_by_cedula(session, "V12345678") == existing  # type: ignore[arg-type]

    session = FakeAsyncSession([FakeResult([]), FakeResult([])])
    created = await get_or_create_contributor_by_cedula(
        session, " V99999999 ", name="  Nuevo ", rif=None
    )
    assert created.cedula == "V99999999"
    assert created.name == "Nuevo"
    assert created.rif is None
    assert session.committed == 1


@pytest.mark.asyncio
async def test_get_or_create_by_cedula_reutiliza_por_rif() -> None:
    # El RIF ya tiene fila sin cédula: se le completa la cédula.
    by_rif = _contributor(cedula=None, rif="J-12345678-9")
    session = FakeAsyncSession([FakeResult([]), FakeResult([by_rif])])

    result = await get_or_create_contributor_by_cedula(session, "V12345678", rif="J-12345678-9")

    assert result is by_rif
    assert by_rif.cedula == "V12345678"
    assert session.committed == 1

    # El RIF pertenece a otra cédula: conflicto.
    other = _contributor(cedula="V00000000", rif="J-12345678-9")
    session = FakeAsyncSession([FakeResult([]), FakeResult([other])])
    with pytest.raises(ValueError, match="otro contribuyente"):
        await get_or_create_contributor_by_cedula(
            session, "V12345678", rif="J-12345678-9"
        )  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_get_or_create_for_visit() -> None:
    session = FakeAsyncSession()
    with pytest.raises(ValueError, match="temporal"):
        await get_or_create_contributor_for_visit(session, "TEMP-9", "Nombre")  # type: ignore[arg-type]

    existing = _contributor(rif="J-12345678-9")
    session = FakeAsyncSession([FakeResult([existing])])
    assert await get_or_create_contributor_for_visit(session, "J-12345678-9", "Nombre") == existing  # type: ignore[arg-type]

    session = FakeAsyncSession([FakeResult([])])
    created = await get_or_create_contributor_for_visit(session, "J-99999999-0", "  Nuevo ")
    assert created.rif == "J-99999999-0"
    assert created.name == "Nuevo"
    assert session.committed == 1


@pytest.mark.asyncio
async def test_update_contributor_parcial() -> None:
    contributor = _contributor()
    session = FakeAsyncSession([FakeResult([contributor])], objects=[contributor])

    updated = await update_contributor(session, 1, ContributorUpdate(name="Otro Nombre"))  # type: ignore[arg-type]

    assert updated is not None
    assert updated.name == "Otro Nombre"
    assert session.committed == 1

    session = FakeAsyncSession(objects=[])
    assert await update_contributor(session, 99, ContributorUpdate(name="X")) is None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_delete_contributor() -> None:
    contributor = _contributor()
    session = FakeAsyncSession(objects=[contributor])

    assert await delete_contributor(session, 1) is True  # type: ignore[arg-type]
    assert session.deleted == [contributor]
    assert session.committed == 1

    session = FakeAsyncSession(objects=[])
    assert await delete_contributor(session, 99) is False  # type: ignore[arg-type]


def test_contributor_update_model_dump() -> None:
    # Cubre el normalizado del schema usado por update_contributor.
    update = ContributorUpdate(name="  X  ", rif="   ")
    assert update.name == "X"
    assert update.rif is None
    assert datetime.utcnow() is not None  # smoke: imports activos
