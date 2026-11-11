"""
Tests F5: repositorios Postgres de visitas y auditoría con sesión falsa.

Construye las consultas (cubriendo filtros/ramas) sin BD: los resultados
se encolan por orden de `execute()`.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, time
from pathlib import Path
from uuid import uuid4

import pytest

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
import src.models.visit_audit  # noqa: F401
from src.infrastructure.postgres.visit_audit_postgres_repository import (
    PostgresVisitAuditRepository,
)
from src.infrastructure.postgres.visit_postgres_repository import (
    PostgresVisitRepository,
)
from src.models.contributor import Contributor
from src.models.visit import Visit, VisitStatus
from src.models.visit_audit import VisitAction, VisitTransition

ENTRY_DAY = date(2026, 8, 17)


def _visit(**kwargs) -> Visit:
    payload = {
        "id": uuid4(),
        "contributor_id": 1,
        "status": VisitStatus.ESPERA,
        "entry_date": ENTRY_DAY,
        "entry_time": time(8, 0),
        "department": "Finanzas",
        "ticket_no": "T-20260817-0001",
    }
    payload.update(kwargs)
    return Visit(**payload)


def _repo(session: FakeAsyncSession) -> PostgresVisitRepository:
    return PostgresVisitRepository(session)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Lecturas básicas
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_devuelve_visita_o_none() -> None:
    visit = _visit()
    session = FakeAsyncSession([FakeResult([visit]), FakeResult([])])
    repo = _repo(session)

    assert await repo.get(visit.id) == visit
    assert await repo.get(uuid4()) is None


@pytest.mark.asyncio
async def test_list_aplica_todos_los_filtros() -> None:
    visit = _visit()
    session = FakeAsyncSession(
        [
            FakeResult([visit]),  # con todos los filtros
            FakeResult([visit]),  # sin filtros
        ]
    )
    repo = _repo(session)

    filtered = await repo.list(
        contributor_id=1,
        rif="J-123",
        status="espera",
        fiscal_id=7,
        entry_date=ENTRY_DAY,
        open_only=True,
        skip=5,
        limit=10,
    )
    assert filtered == [visit]

    bare = await repo.list()
    assert bare == [visit]
    assert session.results == []


@pytest.mark.asyncio
async def test_list_open_only_excluye_finalizados() -> None:
    # Solo importa que la consulta se construya sin error (cubre la rama).
    session = FakeAsyncSession([FakeResult([])])
    repo = _repo(session)
    assert await repo.list(open_only=True) == []


# ---------------------------------------------------------------------------
# Escrituras
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_recarga_con_relaciones() -> None:
    visit = _visit()
    session = FakeAsyncSession([FakeResult([visit])])
    repo = _repo(session)

    created = await repo.create(
        {"contributor_id": 1, "department": "Finanzas"}, responsible_snapshot="Garita 1"
    )

    assert created == visit
    assert session.added  # se agregó la fila
    assert session.refreshed  # y se refrescó


@pytest.mark.asyncio
async def test_update_aplica_payload_y_timestamp() -> None:
    visit = _visit()
    session = FakeAsyncSession([FakeResult([visit]), FakeResult([visit])])
    repo = _repo(session)

    updated = await repo.update(visit.id, {"status": VisitStatus.EN_ATENCION})

    assert updated is not None
    assert visit.status == VisitStatus.EN_ATENCION
    assert visit.updated_at is not None

    session = FakeAsyncSession([FakeResult([])])
    repo = _repo(session)
    assert await repo.update(uuid4(), {"status": "x"}) is None


@pytest.mark.asyncio
async def test_mark_as_attended_solo_desde_espera() -> None:
    waiting = _visit(status=VisitStatus.ESPERA)
    session = FakeAsyncSession([FakeResult([waiting]), FakeResult([waiting])])
    repo = _repo(session)

    marked = await repo.mark_as_attended(waiting.id)
    assert marked is not None
    assert marked.status == VisitStatus.ATENDIDO

    # Desde en_atencion: no hace nada.
    in_service = _visit(status=VisitStatus.EN_ATENCION)
    session = FakeAsyncSession([FakeResult([in_service])])
    repo = _repo(session)
    assert await repo.mark_as_attended(in_service.id) is None
    assert in_service.status == VisitStatus.EN_ATENCION


@pytest.mark.asyncio
async def test_soft_delete_marca_deleted_at() -> None:
    visit = _visit()
    session = FakeAsyncSession([FakeResult([visit])])
    repo = _repo(session)

    deleted = await repo.soft_delete(visit.id)

    assert deleted is not None
    assert visit.deleted_at is not None
    assert visit.updated_at is not None

    session = FakeAsyncSession([FakeResult([])])
    repo = _repo(session)
    assert await repo.soft_delete(uuid4()) is None


# ---------------------------------------------------------------------------
# Historial (filtros del builder)
# ---------------------------------------------------------------------------

_HISTORY_ROW = (
    uuid4(),
    "V12345678",
    "María Pérez",
    "REG-1",
    "Finanzas",
    "Declaración",
    VisitStatus.ESPERA,
    "Fiscal X",
)


@pytest.mark.asyncio
async def test_list_history_con_y_sin_filtros() -> None:
    session = FakeAsyncSession([FakeResult([_HISTORY_ROW]), FakeResult([_HISTORY_ROW])])
    repo = _repo(session)

    rows = await repo.list_history(
        rif="V123",
        contributor_name="María",
        file_number="REG",
        department="Finanzas",
        date_from=ENTRY_DAY,
        date_to=ENTRY_DAY,
        status_list=[VisitStatus.ESPERA],
        skip=0,
        limit=50,
    )
    assert rows[0]["contribuyente"] == "María Pérez"
    assert rows[0]["estado"] == VisitStatus.ESPERA

    bare = await repo.list_history()
    assert bare[0]["depto"] == "Finanzas"
    assert session.results == []


@pytest.mark.asyncio
async def test_count_history() -> None:
    session = FakeAsyncSession([FakeResult(scalar=7), FakeResult(scalar=0)])
    repo = _repo(session)

    assert await repo.count_history(department="Finanzas") == 7
    assert await repo.count_history() == 0


# ---------------------------------------------------------------------------
# Tickets, cola y tablero
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_allocate_next_ticket_continua_secuencia() -> None:
    session = FakeAsyncSession(
        [
            FakeResult([]),  # advisory lock
            FakeResult([("T-20260817-0001",), ("T-20260817-0003",), (None,)]),
        ]
    )
    repo = _repo(session)

    ticket = await repo.allocate_next_ticket(ENTRY_DAY)
    assert ticket == "T-20260817-0004"


@pytest.mark.asyncio
async def test_allocate_next_ticket_empieza_en_uno() -> None:
    session = FakeAsyncSession([FakeResult([]), FakeResult([])])
    repo = _repo(session)

    assert await repo.allocate_next_ticket(ENTRY_DAY) == "T-20260817-0001"


@pytest.mark.asyncio
async def test_list_queue_con_y_sin_area() -> None:
    visit = _visit()
    session = FakeAsyncSession([FakeResult([visit]), FakeResult([visit])])
    repo = _repo(session)

    assert await repo.list_queue(department="Finanzas") == [visit]
    assert await repo.list_queue() == [visit]


@pytest.mark.asyncio
async def test_list_board_filtrado_y_bare() -> None:
    visit = _visit()
    session = FakeAsyncSession([FakeResult([visit]), FakeResult([visit])])
    repo = _repo(session)

    board = await repo.list_board(department="Finanzas", entry_date=ENTRY_DAY)
    assert board == [visit]
    assert await repo.list_board() == [visit]


@pytest.mark.asyncio
async def test_list_by_entry_date_y_rango_y_activas() -> None:
    visit = _visit()
    session = FakeAsyncSession([FakeResult([visit]), FakeResult([visit]), FakeResult([visit])])
    repo = _repo(session)

    assert await repo.list_by_entry_date(ENTRY_DAY) == [visit]
    assert await repo.list_by_entry_date_range(
        date_from=ENTRY_DAY, date_to=ENTRY_DAY, department="Finanzas"
    ) == [visit]
    assert await repo.list_active(department="Finanzas") == [visit]

    session = FakeAsyncSession([FakeResult([visit])])
    repo = _repo(session)
    assert await repo.list_by_entry_date_range() == [visit]


# ---------------------------------------------------------------------------
# Repositorio de auditoría
# ---------------------------------------------------------------------------


def _audit_repo(session: FakeAsyncSession) -> PostgresVisitAuditRepository:
    return PostgresVisitAuditRepository(session)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_record_transition_y_action() -> None:
    session = FakeAsyncSession()
    repo = _audit_repo(session)

    transition = await repo.record_transition(
        {
            "visit_id": uuid4(),
            "from_status": "espera",
            "to_status": "en_atencion",
            "actor_person_id": "V10000001",
        }
    )
    assert transition.from_status == "espera"
    action = await repo.record_action(
        {
            "visit_id": uuid4(),
            "action": "Consulta",
            "detail": "Preguntó por el expediente",
            "actor_person_id": "V10000001",
        }
    )
    assert action.action == "Consulta"
    assert session.added == [transition, action]


@pytest.mark.asyncio
async def test_list_transitions_y_actions() -> None:
    visit_id = uuid4()
    transition = VisitTransition(
        id=1,
        visit_id=visit_id,
        from_status="espera",
        to_status="en_atencion",
        actor_person_id="V10000001",
    )
    action = VisitAction(
        id=1,
        visit_id=visit_id,
        action="Consulta",
        detail="Detalle",
        actor_person_id="V10000001",
    )
    session = FakeAsyncSession([FakeResult([transition]), FakeResult([action])])
    repo = _audit_repo(session)

    assert await repo.list_transitions(visit_id) == [transition]
    assert await repo.list_actions(visit_id) == [action]


@pytest.mark.asyncio
async def test_list_call_transitions_in_range() -> None:
    visit = _visit(status=VisitStatus.EN_ATENCION)
    transition = VisitTransition(
        id=1,
        visit_id=visit.id,
        from_status="espera",
        to_status="en_atencion",
        actor_person_id="V10000001",
    )
    session = FakeAsyncSession([FakeResult([(transition, visit)])])
    repo = _audit_repo(session)

    rows = await repo.list_call_transitions_in_range(date_from=ENTRY_DAY, date_to=ENTRY_DAY)

    assert rows == [{"transition": transition, "visit": visit}]


@pytest.mark.asyncio
async def test_list_call_transitions_by_visit_ids() -> None:
    visit_id = uuid4()
    transition = VisitTransition(
        id=1,
        visit_id=visit_id,
        from_status="espera",
        to_status="en_atencion",
        actor_person_id="V10000001",
    )
    repo = _audit_repo(FakeAsyncSession([FakeResult([transition])]))

    # Sin ids no consulta.
    assert await repo.list_call_transitions_by_visit_ids([]) == []
    assert await repo.list_call_transitions_by_visit_ids([visit_id]) == [transition]


@pytest.mark.asyncio
async def test_list_reversals_in_range_mapea_filas() -> None:
    visit_id = uuid4()
    created = datetime(2026, 8, 17, 13, 0)
    row = (
        7,
        visit_id,
        "T-20260817-0003",
        "Finanzas",
        "María Pérez",
        "atendido",
        "en_atencion",
        "Cerré por error",
        "V10000001",
        "Ana Oficial",
        created,
    )
    session = FakeAsyncSession([FakeResult([row]), FakeResult([])])
    repo = _audit_repo(session)

    rows = await repo.list_reversals_in_range(
        date_from=ENTRY_DAY, date_to=ENTRY_DAY, department="Finanzas"
    )
    assert rows[0] == {
        "transition_id": 7,
        "visit_id": visit_id,
        "ticket_no": "T-20260817-0003",
        "department": "Finanzas",
        "contributor_name": "María Pérez",
        "from_status": "atendido",
        "to_status": "en_atencion",
        "reason": "Cerré por error",
        "actor_person_id": "V10000001",
        "actor_name": "Ana Oficial",
        "created_at": created,
    }

    # Sin filtros de fecha/área (cubre las ramaselse).
    assert await repo.list_reversals_in_range() == []


@pytest.mark.asyncio
async def test_contributor_relation_disponible_para_nombres() -> None:
    """Sanidad: el repo usa Contributor en joins; el modelo está registrado."""
    contributor = Contributor(id=1, cedula="V12345678", name="María")
    assert contributor.name == "María"
