"""
Tests de derivaciones y reportes por tramo (pasajes).

Patrón de la suite: fakes a nivel repositorio, sin sesión real.
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.models.contributor import Contributor
from src.models.visit import Visit, VisitClose, VisitStatus, VisitUpdate, VisitUpdateExit
from src.models.visit_audit import VisitTransition
from src.models.visit_passage import (
    END_REASON_HANDOFF,
    VisitHandoff,
    VisitPassage,
)
from src.services.visit_service import (
    VisitFlowError,
    VisitPermissionError,
    VisitService,
)

ENTRY_DAY = date(2026, 8, 17)
ENTRY_TIME = time(8, 0, 0)
NOW = datetime(2026, 8, 17, 12, 0, 0, tzinfo=UTC)
LATER = NOW + timedelta(minutes=15)


class FakeVisitRepository:
    def __init__(self, visit: Visit) -> None:
        self.visit = visit

    async def get(self, visit_id: UUID) -> Visit | None:
        return self.visit if self.visit.id == visit_id else None

    async def update(self, visit_id: UUID, visit_data: dict[str, Any]) -> Visit | None:
        if self.visit.id != visit_id:
            return None
        for field, value in visit_data.items():
            setattr(self.visit, field, value)
        return self.visit

    async def mark_as_attended(self, visit_id: UUID) -> Visit | None:
        if self.visit.id != visit_id or self.visit.status != VisitStatus.ESPERA:
            return None
        self.visit.status = VisitStatus.ATENDIDO
        return self.visit

    async def list_by_entry_date(self, target_date: date) -> list[Visit]:
        return [self.visit] if self.visit.entry_date == target_date else []


class FakePassageRepository:
    def __init__(self, visit: Visit, passages: list[VisitPassage] | None = None) -> None:
        self.visit = visit
        self.passages = list(passages or [])
        self._next_id = max((p.id or 0 for p in self.passages), default=0) + 1

    async def create(self, data: dict[str, Any]) -> VisitPassage:
        row = VisitPassage(id=self._next_id, **data)
        self._next_id += 1
        self.passages.append(row)
        return row

    async def get_open(self, visit_id: UUID) -> VisitPassage | None:
        for passage in reversed(self.passages):
            if passage.visit_id == visit_id and passage.ended_at is None:
                return passage
        return None

    async def list_open_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitPassage]:
        return [
            passage
            for passage in self.passages
            if passage.visit_id in visit_ids and passage.ended_at is None
        ]

    async def list_latest_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitPassage]:
        latest: dict[UUID, VisitPassage] = {}
        for passage in self.passages:
            if passage.visit_id not in visit_ids:
                continue
            current = latest.get(passage.visit_id)
            if current is None or passage.sequence > current.sequence:
                latest[passage.visit_id] = passage
        return list(latest.values())

    async def update(self, passage_id: int, data: dict[str, Any]) -> VisitPassage | None:
        for passage in self.passages:
            if passage.id == passage_id:
                for field, value in data.items():
                    setattr(passage, field, value)
                return passage
        return None

    async def next_sequence(self, visit_id: UUID) -> int:
        return (
            max(
                (p.sequence for p in self.passages if p.visit_id == visit_id),
                default=0,
            )
            + 1
        )

    async def list_by_entry_range(
        self,
        *,
        entered_from: datetime | None = None,
        entered_to: datetime | None = None,
        department: str | None = None,
    ) -> list[tuple[VisitPassage, Visit]]:
        rows = []
        for passage in self.passages:
            if entered_from is not None and passage.entered_at < entered_from:
                continue
            if entered_to is not None and passage.entered_at >= entered_to:
                continue
            if department is not None and passage.area_name.lower() != department.lower():
                continue
            rows.append((passage, self.visit))
        return rows

    async def list_called_by_entry_range(
        self,
        *,
        entered_from: datetime | None = None,
        entered_to: datetime | None = None,
    ) -> list[tuple[VisitPassage, Visit]]:
        rows = await self.list_by_entry_range(
            entered_from=entered_from, entered_to=entered_to
        )
        return [(passage, visit) for passage, visit in rows if passage.called_at]

    async def list_open_by_area(
        self, *, department: str | None = None
    ) -> list[tuple[VisitPassage, Visit]]:
        rows = [
            (passage, self.visit)
            for passage in self.passages
            if passage.ended_at is None
            and (department is None or passage.area_name.lower() == department.lower())
        ]
        return rows

    async def list_by_entry_date(
        self, target_date: date
    ) -> list[tuple[VisitPassage, Visit]]:
        return [
            (passage, self.visit)
            for passage in self.passages
            if passage.entered_at.date() == target_date
        ]

    async def list_all_for_visit(self, visit_id: UUID) -> list[VisitPassage]:
        return [p for p in self.passages if p.visit_id == visit_id]


class FakeHandoffRepository:
    def __init__(self) -> None:
        self.handoffs: list[dict[str, Any]] = []

    async def record(self, data: dict[str, Any]) -> VisitHandoff:
        self.handoffs.append(dict(data))
        return VisitHandoff(id=len(self.handoffs), **data)

    async def list_in_range(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        department: str | None = None,
    ) -> list[dict[str, Any]]:
        return [
            {**handoff, "handoff_id": index + 1}
            for index, handoff in enumerate(self.handoffs)
        ]

    async def list_by_visit(self, visit_id: UUID) -> list[VisitHandoff]:
        return [
            VisitHandoff(id=index + 1, **handoff)
            for index, handoff in enumerate(self.handoffs)
        ]


class FakeAuditRepository:
    def __init__(self) -> None:
        self.transitions: list[dict[str, Any]] = []

    async def record_transition(self, data: dict[str, Any]) -> VisitTransition:
        self.transitions.append(dict(data))
        return VisitTransition(id=len(self.transitions), **data)

    async def list_transitions(self, visit_id: UUID) -> list[VisitTransition]:
        return [
            VisitTransition(id=index + 1, **row)
            for index, row in enumerate(self.transitions)
        ]

    async def list_actions(self, visit_id: UUID) -> list[Any]:
        return []


class FakeContributorRepository:
    def __init__(self) -> None:
        self.contributor = Contributor(id=1, name="Contribuyente Demo")

    async def get(self, contributor_id: int) -> Contributor | None:
        return self.contributor if contributor_id == 1 else None


def _visit(status: VisitStatus = VisitStatus.EN_ATENCION) -> Visit:
    return Visit(
        id=uuid4(),
        contributor_id=1,
        contributor=Contributor(id=1, name="Contribuyente Demo"),
        status=status,
        entry_date=ENTRY_DAY,
        entry_time=ENTRY_TIME,
        department="Finanzas",
        called_at=NOW,
        ticket_no="T-20260817-001",
        reason="Declaración de renta",
    )


def _passage(
    visit: Visit,
    *,
    sequence: int = 1,
    area: str = "Finanzas",
    entered_at: datetime = NOW - timedelta(minutes=10),
    called_at: datetime | None = NOW,
    called_by: str | None = "V10000001",
    ended_at: datetime | None = None,
    end_reason: str | None = None,
    closed_at: datetime | None = None,
) -> VisitPassage:
    return VisitPassage(
        id=sequence,
        visit_id=visit.id,
        sequence=sequence,
        area_name=area,
        entered_at=entered_at,
        called_at=called_at,
        called_by_person_id=called_by,
        called_by_name="Ana Oficial" if called_by else None,
        ended_at=ended_at,
        end_reason=end_reason,
        closed_at=closed_at,
    )


def _service(
    visit: Visit,
    passage: VisitPassage,
) -> tuple[VisitService, FakePassageRepository, FakeHandoffRepository, FakeAuditRepository]:
    passage_repo = FakePassageRepository(visit, [passage])
    handoff_repo = FakeHandoffRepository()
    audit_repo = FakeAuditRepository()
    service = VisitService(
        contributor_repo=FakeContributorRepository(),  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=FakeVisitRepository(visit),  # type: ignore[arg-type]
        audit_repo=audit_repo,  # type: ignore[arg-type]
        passage_repo=passage_repo,  # type: ignore[arg-type]
        handoff_repo=handoff_repo,  # type: ignore[arg-type]
    )
    return service, passage_repo, handoff_repo, audit_repo


# ---------------------------------------------------------------------------
# Derivación
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_derive_closes_current_passage_and_opens_destination() -> None:
    visit = _visit()
    service, passage_repo, handoff_repo, audit_repo = _service(visit, _passage(visit))

    outcome = await service.derive(
        visit.id,
        to_department="Legal",
        to_area_id=2,
        reason="El documento corresponde a otra área",
        actor_person_id="V10000001",
        actor_name="Ana Oficial",
        at=LATER,
    )

    assert outcome is not None
    assert outcome.visit.status == VisitStatus.ESPERA
    assert outcome.visit.department == "Legal"
    assert outcome.visit.called_at is None
    assert outcome.visit.ticket_no == "T-20260817-001"

    first, second = passage_repo.passages
    assert first.ended_at == LATER
    assert first.end_reason == END_REASON_HANDOFF
    assert second.area_name == "Legal"
    assert second.entered_at == LATER
    assert second.sequence == 2
    assert second.ended_at is None

    assert len(handoff_repo.handoffs) == 1
    assert handoff_repo.handoffs[0]["from_area_name"] == "Finanzas"
    assert handoff_repo.handoffs[0]["to_area_name"] == "Legal"
    assert handoff_repo.handoffs[0]["actor_person_id"] == "V10000001"

    assert audit_repo.transitions[-1]["from_status"] == "en_atencion"
    assert audit_repo.transitions[-1]["to_status"] == "espera"
    assert audit_repo.transitions[-1]["is_reversal"] is False


@pytest.mark.asyncio
async def test_derive_only_by_officer_who_called() -> None:
    visit = _visit()
    service, _, _, _ = _service(visit, _passage(visit))

    with pytest.raises(VisitPermissionError):
        await service.derive(
            visit.id,
            to_department="Legal",
            reason="El documento corresponde a otra área",
            actor_person_id="V99999999",
            at=LATER,
        )


@pytest.mark.asyncio
async def test_derive_requires_reason() -> None:
    visit = _visit()
    service, _, _, _ = _service(visit, _passage(visit))

    with pytest.raises(VisitFlowError):
        await service.derive(
            visit.id,
            to_department="Legal",
            reason="corto",
            actor_person_id="V10000001",
            at=LATER,
        )


@pytest.mark.asyncio
async def test_derive_rejects_same_area() -> None:
    visit = _visit()
    service, _, _, _ = _service(visit, _passage(visit))

    with pytest.raises(VisitFlowError):
        await service.derive(
            visit.id,
            to_department="finanzas",
            reason="El documento corresponde a otra área",
            actor_person_id="V10000001",
            at=LATER,
        )


@pytest.mark.asyncio
async def test_derive_requires_service_status() -> None:
    visit = _visit(VisitStatus.ESPERA)
    service, _, _, _ = _service(visit, _passage(visit, called_at=None, called_by=None))

    with pytest.raises(VisitFlowError):
        await service.derive(
            visit.id,
            to_department="Legal",
            reason="El documento corresponde a otra área",
            actor_person_id="V10000001",
            at=LATER,
        )


# ---------------------------------------------------------------------------
# Reportes por pasaje
# ---------------------------------------------------------------------------


def _derived_visit() -> tuple[Visit, VisitPassage, VisitPassage]:
    visit = _visit()
    first = _passage(visit, sequence=1, area="Finanzas", ended_at=LATER, end_reason=END_REASON_HANDOFF)
    second = _passage(
        visit,
        sequence=2,
        area="Legal",
        entered_at=LATER,
        called_at=LATER + timedelta(minutes=5),
        called_by="V20000002",
    )
    return visit, first, second


@pytest.mark.asyncio
async def test_area_report_counts_one_attention_per_area() -> None:
    visit, first, second = _derived_visit()
    service, passage_repo, _, _ = _service(visit, first)
    passage_repo.passages.append(second)

    items = await service.report_areas()
    by_area = {item.department: item for item in items}

    assert by_area["Finanzas"].visitas == 1
    assert by_area["Finanzas"].atenciones == 1
    assert by_area["Finanzas"].derivadas == 1
    assert by_area["Legal"].visitas == 1
    assert by_area["Legal"].atenciones == 1
    assert by_area["Legal"].en_atencion == 1
    assert by_area["Legal"].derivadas == 0


@pytest.mark.asyncio
async def test_officer_report_counts_each_area_caller() -> None:
    visit, first, second = _derived_visit()
    service, passage_repo, _, _ = _service(visit, first)
    passage_repo.passages.append(second)

    items = await service.report_officers()
    by_officer = {item.actor_person_id: item for item in items}

    assert by_officer["V10000001"].atenciones == 1
    assert by_officer["V20000002"].atenciones == 1
    assert by_officer["V10000001"].avg_wait_seconds is not None
    assert by_officer["V20000002"].avg_wait_seconds is not None


@pytest.mark.asyncio
async def test_live_active_uses_open_passage_caller() -> None:
    visit, first, second = _derived_visit()
    service, passage_repo, _, _ = _service(visit, first)
    passage_repo.passages.append(second)

    items = await service.live_active()

    assert len(items) == 1
    assert items[0].department == "Legal"
    assert items[0].actor_person_id == "V20000002"
    assert items[0].actor_name == "Ana Oficial"


@pytest.mark.asyncio
async def test_derivations_list_maps_handoff() -> None:
    visit = _visit()
    service, _, handoff_repo, _ = _service(visit, _passage(visit))
    handoff_repo.handoffs.append(
        {
            "visit_id": visit.id,
            "ticket_no": "T-20260817-001",
            "contributor_name": "Contribuyente Demo",
            "from_passage_id": 1,
            "from_area_name": "Finanzas",
            "to_area_name": "Legal",
            "reason": "El documento corresponde a otra área",
            "actor_person_id": "V10000001",
            "actor_name": "Ana Oficial",
            "created_at": LATER,
        }
    )

    items = await service.list_derivations()

    assert len(items) == 1
    assert items[0].ticket_no == "T-20260817-001"
    assert items[0].from_area_name == "Finanzas"
    assert items[0].to_area_name == "Legal"


# ---------------------------------------------------------------------------
# Efectos del pasaje en las transiciones
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_call_marks_open_passage() -> None:
    visit = _visit(VisitStatus.ESPERA)
    visit.called_at = None
    passage = _passage(visit, called_at=None, called_by=None)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.call(
        visit.id,
        at=NOW,
        actor_person_id="V10000001",
        actor_name="Ana Oficial",
    )

    assert passage_repo.passages[0].called_at == NOW
    assert passage_repo.passages[0].called_by_person_id == "V10000001"


@pytest.mark.asyncio
async def test_close_marks_passage_closed() -> None:
    visit = _visit(VisitStatus.EN_ATENCION)
    passage = _passage(visit)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.close(
        visit.id,
        VisitClose(status=VisitStatus.ATENDIDO),
        at=LATER,
        actor_person_id="V10000001",
    )

    assert passage_repo.passages[0].closed_at == LATER


@pytest.mark.asyncio
async def test_transition_back_to_attention_clears_passage_close() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    passage = _passage(visit, closed_at=NOW)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.transition(
        visit.id,
        to_status="en_atencion",
        reason="El contribuyente volvió a preguntar",
        actor_person_id="V10000001",
    )

    assert passage_repo.passages[0].closed_at is None


@pytest.mark.asyncio
async def test_transition_back_to_queue_clears_call() -> None:
    visit = _visit(VisitStatus.EN_ATENCION)
    passage = _passage(visit)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.transition(
        visit.id,
        to_status="espera",
        reason="Llamada por error, vuelve a la cola",
        actor_person_id="V10000001",
    )

    assert passage_repo.passages[0].called_at is None
    assert passage_repo.passages[0].called_by_person_id is None
    assert passage_repo.passages[0].closed_at is None


@pytest.mark.asyncio
async def test_transition_to_rejected_ends_passage() -> None:
    visit = _visit(VisitStatus.ESPERA)
    passage = _passage(visit, called_at=None, called_by=None)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.transition(
        visit.id,
        to_status="rechazado",
        actor_person_id="V10000001",
    )

    assert passage_repo.passages[0].ended_at is not None
    assert passage_repo.passages[0].end_reason == "rejected"


@pytest.mark.asyncio
async def test_reincorporate_reprogrammed_visit_reopens_passage() -> None:
    visit = _visit(VisitStatus.REPROGRAMADO)
    passage = _passage(visit, ended_at=NOW, end_reason="reprogrammed")
    service, passage_repo, _, _ = _service(visit, passage)

    await service.transition(
        visit.id,
        to_status="espera",
        reason="Se reincorpora en la misma área",
        actor_person_id="V10000001",
    )

    # El tramo anterior ya estaba cerrado: la reincorporación abre uno nuevo.
    assert len(passage_repo.passages) == 2
    assert passage_repo.passages[1].ended_at is None
    assert passage_repo.passages[1].end_reason is None
    assert passage_repo.passages[1].sequence == 2


@pytest.mark.asyncio
async def test_exit_ends_passage() -> None:
    visit = _visit(VisitStatus.EN_ATENCION)
    passage = _passage(visit)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.register_exit(
        visit.id,
        VisitUpdateExit(),
        at=LATER,
        actor_person_id="V10000001",
    )

    assert passage_repo.passages[0].ended_at == LATER
    assert passage_repo.passages[0].end_reason == "exit"


@pytest.mark.asyncio
async def test_update_entry_time_syncs_initial_passage() -> None:
    visit = _visit(VisitStatus.ESPERA)
    passage = _passage(visit, called_at=None, called_by=None)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.update(visit.id, VisitUpdate(entry_time=time(9, 0, 0)))

    assert passage_repo.passages[0].entered_at.hour == 13  # 09:00 Venezuela = 13:00 UTC


@pytest.mark.asyncio
async def test_update_entry_time_after_call_is_rejected() -> None:
    visit = _visit(VisitStatus.EN_ATENCION)
    passage = _passage(visit)
    service, _, _, _ = _service(visit, passage)

    with pytest.raises(VisitFlowError):
        await service.update(visit.id, VisitUpdate(entry_time=time(9, 0, 0)))


@pytest.mark.asyncio
async def test_mark_as_attended_closes_passage() -> None:
    visit = _visit(VisitStatus.ESPERA)
    passage = _passage(visit, called_at=None, called_by=None)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.mark_as_attended(visit.id)

    assert passage_repo.passages[0].closed_at is not None


@pytest.mark.asyncio
async def test_day_metrics_uses_passage_times() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    passage = _passage(
        visit,
        entered_at=datetime(2026, 8, 17, 11, 50, tzinfo=UTC),
        called_at=datetime(2026, 8, 17, 12, 0, tzinfo=UTC),
        closed_at=datetime(2026, 8, 17, 12, 10, tzinfo=UTC),
    )
    service, _, _, _ = _service(visit, passage)

    metrics = await service.day_metrics(ENTRY_DAY)

    assert metrics.in_service == 0
    assert metrics.avg_wait_seconds == 600
    assert metrics.avg_attention_seconds == 600


@pytest.mark.asyncio
async def test_audit_includes_passages_and_handoffs() -> None:
    visit = _visit()
    service, _, handoff_repo, _ = _service(visit, _passage(visit))
    handoff_repo.handoffs.append(
        {
            "visit_id": visit.id,
            "from_passage_id": 1,
            "from_area_name": "Finanzas",
            "to_area_name": "Legal",
            "reason": "El documento corresponde a otra área",
            "actor_person_id": "V10000001",
            "actor_name": "Ana Oficial",
            "created_at": LATER,
        }
    )

    audit = await service.audit(visit.id)

    assert audit is not None
    assert len(audit["passages"]) == 1
    assert len(audit["handoffs"]) == 1


@pytest.mark.asyncio
async def test_transition_from_closed_to_waiting_clears_call_and_close() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    passage = _passage(visit, closed_at=NOW)
    service, passage_repo, _, _ = _service(visit, passage)

    await service.transition(
        visit.id,
        to_status="espera",
        reason="Se devuelve a la cola del área",
        actor_person_id="V10000001",
    )

    assert passage_repo.passages[0].called_at is None
    assert passage_repo.passages[0].called_by_person_id is None
    assert passage_repo.passages[0].closed_at is None


@pytest.mark.asyncio
async def test_day_metrics_fallback_without_passages() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    visit.called_at = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)
    visit.closed_at = datetime(2026, 8, 17, 12, 10, tzinfo=UTC)
    service = VisitService(
        contributor_repo=FakeContributorRepository(),  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=FakeVisitRepository(visit),  # type: ignore[arg-type]
    )

    metrics = await service.day_metrics(ENTRY_DAY)

    assert metrics.avg_wait_seconds is not None
    assert metrics.avg_attention_seconds == 600


@pytest.mark.asyncio
async def test_area_report_counts_exit_and_attention() -> None:
    visit = _visit(VisitStatus.FINALIZADO)
    passage = _passage(
        visit,
        entered_at=datetime(2026, 8, 17, 11, 50, tzinfo=UTC),
        called_at=datetime(2026, 8, 17, 12, 0, tzinfo=UTC),
        closed_at=datetime(2026, 8, 17, 12, 10, tzinfo=UTC),
        ended_at=datetime(2026, 8, 17, 12, 20, tzinfo=UTC),
        end_reason="exit",
    )
    service, _, _, _ = _service(visit, passage)

    item = (await service.report_areas())[0]

    assert item.finalizadas == 1
    assert item.cerradas == 1
    assert item.avg_attention_seconds == 600


@pytest.mark.asyncio
async def test_area_report_counts_closed_status_with_open_passage() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    passage = _passage(visit, closed_at=NOW)
    service, _, _, _ = _service(visit, passage)

    item = (await service.report_areas())[0]

    assert item.cerradas == 1
    assert item.finalizadas == 0


@pytest.mark.asyncio
async def test_area_report_counts_waiting_visit() -> None:
    visit = _visit(VisitStatus.ESPERA)
    passage = _passage(visit, called_at=None, called_by=None)
    service, _, _, _ = _service(visit, passage)

    item = (await service.report_areas())[0]

    assert item.esperando == 1
    assert item.esperas == 1


@pytest.mark.asyncio
async def test_officer_report_skips_call_without_actor() -> None:
    visit = _visit(VisitStatus.EN_ATENCION)
    passage = _passage(visit, called_at=NOW, called_by=None)
    service, _, _, _ = _service(visit, passage)

    assert await service.report_officers() == []


@pytest.mark.asyncio
async def test_officer_report_includes_attention_time() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    passage = _passage(
        visit,
        entered_at=datetime(2026, 8, 17, 11, 50, tzinfo=UTC),
        called_at=datetime(2026, 8, 17, 12, 0, tzinfo=UTC),
        closed_at=datetime(2026, 8, 17, 12, 10, tzinfo=UTC),
    )
    service, _, _, _ = _service(visit, passage)

    item = (await service.report_officers())[0]

    assert item.avg_attention_seconds == 600


@pytest.mark.asyncio
async def test_derivations_requires_handoff_repository() -> None:
    visit = _visit()
    service = VisitService(
        contributor_repo=FakeContributorRepository(),  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=FakeVisitRepository(visit),  # type: ignore[arg-type]
    )

    with pytest.raises(Exception):
        await service.list_derivations()


@pytest.mark.asyncio
async def test_area_report_counts_finalized_status_with_open_passage() -> None:
    visit = _visit(VisitStatus.FINALIZADO)
    service, _, _, _ = _service(visit, _passage(visit))

    item = (await service.report_areas())[0]

    assert item.finalizadas == 1


@pytest.mark.asyncio
async def test_day_metrics_includes_stay_from_exit() -> None:
    visit = _visit(VisitStatus.FINALIZADO)
    visit.exit_at = datetime(2026, 8, 17, 13, 0, tzinfo=UTC)
    service, _, _, _ = _service(visit, _passage(visit))

    metrics = await service.day_metrics(ENTRY_DAY)

    assert metrics.avg_stay_seconds is not None




