"""
Tests del backfill de pasajes iniciales para visitas históricas.
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, time
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.models.contributor import Contributor  # noqa: F401
from src.models.face_template import FaceTemplate  # noqa: F401
from src.models.fiscal import Fiscal  # noqa: F401
from src.models.visit import Visit, VisitStatus
from src.models.visit_audit import VisitTransition
from src.models.visit_passage import (
    END_REASON_EXIT,
    END_REASON_REJECTED,
    END_REASON_REPROGRAMMED,
    VisitPassage,
)
from src.services.visit_passage_backfill import backfill_initial_passages
from tests.fake_session import FakeAsyncSession, FakeResult


def _make_visit(
    *,
    status: VisitStatus = VisitStatus.ESPERA,
    department: str = "Tributos Internos",
    entry_date: date = date(2026, 8, 17),
    entry_time: time = time(9, 30),
    called_at: datetime | None = None,
    closed_at: datetime | None = None,
    exit_at: datetime | None = None,
    updated_at: datetime | None = None,
) -> Visit:
    return Visit(
        id=uuid4(),
        contributor_id=1,
        fiscal_id=1,
        responsible_person="Juan Pérez",
        department=department,
        reason="Consulta",
        entry_date=entry_date,
        entry_time=entry_time,
        status=status,
        called_at=called_at,
        closed_at=closed_at,
        exit_at=exit_at,
        updated_at=updated_at,
    )


@pytest.mark.asyncio
async def test_backfill_idempotente_sin_visitas() -> None:
    session = FakeAsyncSession(results=[FakeResult([])])
    count = await backfill_initial_passages(session)  # type: ignore[arg-type]
    assert count == 0
    assert len(session.added) == 0


@pytest.mark.asyncio
async def test_backfill_visita_espera_sin_transiciones() -> None:
    visit = _make_visit(status=VisitStatus.ESPERA)
    session = FakeAsyncSession(
        results=[
            FakeResult([visit]),  # missing_statement
            FakeResult([]),  # call_transition
        ]
    )
    count = await backfill_initial_passages(session)  # type: ignore[arg-type]
    assert count == 1
    assert len(session.added) == 1
    passage: VisitPassage = session.added[0]
    assert passage.visit_id == visit.id
    assert passage.sequence == 1
    assert passage.area_name == "Tributos Internos"
    assert passage.called_at is None
    assert passage.called_by_person_id is None
    assert passage.closed_at is None
    assert passage.ended_at is None
    assert passage.end_reason is None


@pytest.mark.asyncio
async def test_backfill_visita_en_atencion_con_transicion() -> None:
    visit = _make_visit(
        status=VisitStatus.EN_ATENCION,
        called_at=datetime(2026, 8, 17, 10, 0, tzinfo=UTC),
    )
    call_transition = VisitTransition(
        id=1,
        visit_id=visit.id,
        from_status=VisitStatus.ESPERA.value,
        to_status=VisitStatus.EN_ATENCION.value,
        actor_person_id="OP-001",
        actor_name="Carlos Funcionario",
        created_at=datetime(2026, 8, 17, 10, 0, tzinfo=UTC),
    )
    session = FakeAsyncSession(
        results=[
            FakeResult([visit]),
            FakeResult([call_transition]),
        ]
    )
    count = await backfill_initial_passages(session)  # type: ignore[arg-type]
    assert count == 1
    passage: VisitPassage = session.added[0]
    assert passage.called_at is not None
    assert passage.called_by_person_id == "OP-001"
    assert passage.called_by_name == "Carlos Funcionario"
    assert passage.ended_at is None


@pytest.mark.asyncio
async def test_backfill_visita_finalizada() -> None:
    exit_moment = datetime(2026, 8, 17, 11, 0, tzinfo=UTC)
    visit = _make_visit(
        status=VisitStatus.FINALIZADO,
        called_at=datetime(2026, 8, 17, 10, 0, tzinfo=UTC),
        closed_at=datetime(2026, 8, 17, 10, 30, tzinfo=UTC),
        exit_at=exit_moment,
    )
    session = FakeAsyncSession(
        results=[
            FakeResult([visit]),
            FakeResult([]),
        ]
    )
    count = await backfill_initial_passages(session)  # type: ignore[arg-type]
    assert count == 1
    passage: VisitPassage = session.added[0]
    assert passage.end_reason == END_REASON_EXIT
    assert passage.ended_at == exit_moment


@pytest.mark.asyncio
async def test_backfill_visita_rechazada() -> None:
    rejected_moment = datetime(2026, 8, 17, 10, 15, tzinfo=UTC)
    visit = _make_visit(
        status=VisitStatus.RECHAZADO,
        updated_at=rejected_moment,
    )
    session = FakeAsyncSession(
        results=[
            FakeResult([visit]),
            FakeResult([]),
        ]
    )
    count = await backfill_initial_passages(session)  # type: ignore[arg-type]
    assert count == 1
    passage: VisitPassage = session.added[0]
    assert passage.end_reason == END_REASON_REJECTED
    assert passage.ended_at == rejected_moment


@pytest.mark.asyncio
async def test_backfill_visita_reprogramada() -> None:
    reprogrammed_moment = datetime(2026, 8, 17, 10, 20, tzinfo=UTC)
    visit = _make_visit(
        status=VisitStatus.REPROGRAMADO,
        updated_at=reprogrammed_moment,
    )
    session = FakeAsyncSession(
        results=[
            FakeResult([visit]),
            FakeResult([]),
        ]
    )
    count = await backfill_initial_passages(session)  # type: ignore[arg-type]
    assert count == 1
    passage: VisitPassage = session.added[0]
    assert passage.end_reason == END_REASON_REPROGRAMMED
    assert passage.ended_at == reprogrammed_moment
