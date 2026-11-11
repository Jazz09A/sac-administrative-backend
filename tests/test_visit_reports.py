"""
Tests F4: reportes por área/funcionario, reversiones y atención en vivo.

Patrón de la suite: fakes a nivel repositorio (sin sesión real). Quien
llamó atiende: el actor se deriva de la transición espera → en_atencion.
"""

from __future__ import annotations

import sys
from datetime import date, datetime, time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.models.contributor import Contributor
from src.models.visit import Visit, VisitStatus
from src.models.visit_audit import VisitTransition
from src.services.visit_service import AuditNotConfigured, VisitService

ENTRY_DAY = date(2026, 8, 17)
ENTRY_TIME = time(8, 0, 0)  # 12:00 UTC


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeReportVisitRepository:
    def __init__(self, visits: list[Visit] | None = None) -> None:
        self.visits = visits or []
        self.active = list(self.visits)
        self.range_args: dict[str, Any] | None = None
        self.active_args: dict[str, Any] | None = None

    async def list_by_entry_date_range(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
    ) -> list[Visit]:
        self.range_args = {"date_from": date_from, "date_to": date_to, "department": department}
        return self.visits

    async def list_active(self, *, department: str | None = None) -> list[Visit]:
        self.active_args = {"department": department}
        return self.active


class FakeReportAuditRepository:
    def __init__(
        self,
        call_rows: list[dict[str, Any]] | None = None,
        transitions_by_visit: list[VisitTransition] | None = None,
        reversals: list[dict[str, Any]] | None = None,
    ) -> None:
        self.call_rows = call_rows or []
        self.transitions_by_visit = transitions_by_visit or []
        self.reversals = reversals or []
        self.id_query: list[UUID] | None = None
        self.range_args: dict[str, Any] | None = None
        self.reversal_args: dict[str, Any] | None = None

    async def list_call_transitions_in_range(
        self, *, date_from: date | None = None, date_to: date | None = None
    ) -> list[dict[str, Any]]:
        self.range_args = {"date_from": date_from, "date_to": date_to}
        return self.call_rows

    async def list_call_transitions_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitTransition]:
        self.id_query = list(visit_ids)
        return [row for row in self.transitions_by_visit if row.visit_id in visit_ids]

    async def list_reversals_in_range(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
    ) -> list[dict[str, Any]]:
        self.reversal_args = {
            "date_from": date_from,
            "date_to": date_to,
            "department": department,
        }
        return self.reversals


def _service(
    visit_repo: FakeReportVisitRepository,
    audit_repo: FakeReportAuditRepository | None = None,
) -> VisitService:
    return VisitService(
        contributor_repo=None,  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=visit_repo,  # type: ignore[arg-type]
        audit_repo=audit_repo,  # type: ignore[arg-type]
    )


def _visit(
    *,
    department: str = "Finanzas",
    status: VisitStatus = VisitStatus.ESPERA,
    called_at: datetime | None = None,
    closed_at: datetime | None = None,
) -> Visit:
    visit = Visit(
        id=uuid4(),
        contributor_id=1,
        status=status,
        entry_date=ENTRY_DAY,
        entry_time=ENTRY_TIME,
        department=department,
        reason="Trámite tributario",
    )
    visit.called_at = called_at
    visit.closed_at = closed_at
    return visit


def _call_row(visit: Visit, actor: str, name: str | None, order: int) -> dict[str, Any]:
    return {
        "transition": VisitTransition(
            id=order,
            visit_id=visit.id,
            from_status="espera",
            to_status="en_atencion",
            actor_person_id=actor,
            actor_name=name,
        ),
        "visit": visit,
    }


# ---------------------------------------------------------------------------
# Reporte por área
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_report_areas_agrupa_por_area_y_calcula_promedios() -> None:
    # Finanzas: una en atención (espera 600 s, atención 1200 s) y una en espera sin métricas.
    fin_atencion = _visit(
        department="Finanzas",
        status=VisitStatus.EN_ATENCION,
        called_at=datetime(2026, 8, 17, 12, 10),  # naive-UTC = convención del esquema
        closed_at=datetime(2026, 8, 17, 12, 30),
    )
    fin_espera = _visit(department="Finanzas", status=VisitStatus.ESPERA)
    # Legal: una finalizada (espera 300 s).
    leg_finalizada = _visit(
        department="Legal",
        status=VisitStatus.FINALIZADO,
        called_at=datetime(2026, 8, 17, 12, 5),
    )

    repo = FakeReportVisitRepository([fin_atencion, fin_espera, leg_finalizada])
    service = _service(repo)

    items = await service.report_areas(date_from=ENTRY_DAY, date_to=ENTRY_DAY)

    by_area = {item.department: item for item in items}
    assert list(by_area) == ["Finanzas", "Legal"]  # orden alfabético

    fin = by_area["Finanzas"]
    assert fin.total == 2
    assert fin.en_atencion == 1
    assert fin.esperas == 1
    assert fin.cerradas == 0
    assert fin.finalizadas == 0
    assert fin.avg_wait_seconds == pytest.approx(600)
    assert fin.avg_attention_seconds == pytest.approx(1200)

    legal = by_area["Legal"]
    assert legal.total == 1
    assert legal.finalizadas == 1
    assert legal.avg_wait_seconds == pytest.approx(300)
    assert legal.avg_attention_seconds is None  # sin closed_at

    assert repo.range_args == {
        "date_from": ENTRY_DAY,
        "date_to": ENTRY_DAY,
        "department": None,
    }


@pytest.mark.asyncio
async def test_report_areas_conteo_de_cerradas_y_passthrough_de_area() -> None:
    visit = _visit(department="Legal", status=VisitStatus.ATENDIDO)
    repo = FakeReportVisitRepository([visit])
    service = _service(repo)

    items = await service.report_areas(department="Legal")

    assert len(items) == 1
    assert items[0].cerradas == 1
    assert repo.range_args is not None
    assert repo.range_args["department"] == "Legal"


@pytest.mark.asyncio
async def test_report_areas_sin_visitas_devuelve_vacio() -> None:
    service = _service(FakeReportVisitRepository([]))
    assert await service.report_areas() == []


# ---------------------------------------------------------------------------
# Reporte por funcionario
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_report_officers_ultima_llamada_gana_tras_reversion() -> None:
    """A llama, se revierte y B re-llama: el reporte atribuye a B (la última)."""
    visit = _visit(status=VisitStatus.EN_ATENCION)
    call_a = _call_row(visit, "V10000001", "Ana Oficial", order=1)
    call_b = _call_row(visit, "V10000002", "Berta Oficial", order=2)

    audit = FakeReportAuditRepository(call_rows=[call_a, call_b])
    service = _service(FakeReportVisitRepository([]), audit)

    items = await service.report_officers(date_from=ENTRY_DAY, date_to=ENTRY_DAY)

    assert len(items) == 1
    assert items[0].actor_person_id == "V10000002"
    assert items[0].actor_name == "Berta Oficial"
    assert items[0].atenciones == 1
    assert audit.range_args == {"date_from": ENTRY_DAY, "date_to": ENTRY_DAY}


@pytest.mark.asyncio
async def test_report_officers_ordena_por_atenciones_y_promedia() -> None:
    visit_1 = _visit(
        status=VisitStatus.ATENDIDO,
        called_at=datetime(2026, 8, 17, 12, 10),
        closed_at=datetime(2026, 8, 17, 12, 20),
    )
    visit_2 = _visit(
        status=VisitStatus.ATENDIDO,
        called_at=datetime(2026, 8, 17, 12, 15),
        closed_at=datetime(2026, 8, 17, 12, 25),
    )
    visit_3 = _visit(status=VisitStatus.EN_ATENCION, called_at=datetime(2026, 8, 17, 14, 0))

    audit = FakeReportAuditRepository(
        call_rows=[
            _call_row(visit_1, "V10000001", "Ana", order=1),
            _call_row(visit_2, "V10000001", "Ana", order=2),
            _call_row(visit_3, "V10000002", "Berta", order=3),
        ]
    )
    service = _service(FakeReportVisitRepository([]), audit)

    items = await service.report_officers()

    # Ana atendió 2 y va primero; Berta 1 (aún sin cerrar).
    assert [item.actor_person_id for item in items] == ["V10000001", "V10000002"]
    ana = items[0]
    assert ana.atenciones == 2
    # esperas: 600 s (12:10-12:00) y 900 s (12:15-12:00)
    assert ana.avg_wait_seconds == pytest.approx((600 + 900) / 2)
    assert ana.avg_attention_seconds == pytest.approx((600 + 600) / 2)
    bert = items[1]
    assert bert.atenciones == 1
    assert bert.avg_attention_seconds is None  # aún sin cierre


@pytest.mark.asyncio
async def test_report_officers_sin_nombre_usa_snapshot_posterior() -> None:
    visit = _visit(status=VisitStatus.EN_ATENCION)
    audit = FakeReportAuditRepository(
        call_rows=[
            _call_row(visit, "V10000001", None, order=1),
            _call_row(visit, "V10000001", "Ana Oficial", order=2),
        ]
    )
    service = _service(FakeReportVisitRepository([]), audit)

    items = await service.report_officers()

    assert len(items) == 1
    assert items[0].actor_name == "Ana Oficial"


@pytest.mark.asyncio
async def test_report_officers_sin_auditoria_falla_ruidoso() -> None:
    service = _service(FakeReportVisitRepository([]))
    with pytest.raises(AuditNotConfigured):
        await service.report_officers()


@pytest.mark.asyncio
async def test_report_officers_sin_llamadas_devuelve_vacio() -> None:
    service = _service(FakeReportVisitRepository([]), FakeReportAuditRepository([]))
    assert await service.report_officers() == []


# ---------------------------------------------------------------------------
# Reversiones
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_list_reversals_mapea_filas_y_filtrado() -> None:
    row = {
        "transition_id": 7,
        "visit_id": uuid4(),
        "ticket_no": "T-20260817-0003",
        "department": "Finanzas",
        "contributor_name": "María Pérez",
        "from_status": "atendido",
        "to_status": "en_atencion",
        "reason": "Cerré por error, el trámite sigue abierto",
        "actor_person_id": "V10000001",
        "actor_name": "Ana Oficial",
        "created_at": datetime(2026, 8, 17, 13, 0),
    }
    audit = FakeReportAuditRepository(reversals=[row])
    service = _service(FakeReportVisitRepository([]), audit)

    items = await service.list_reversals(
        date_from=ENTRY_DAY, date_to=ENTRY_DAY, department="Finanzas"
    )

    assert len(items) == 1
    assert items[0].transition_id == 7
    assert items[0].contributor_name == "María Pérez"
    assert items[0].from_status == "atendido"
    assert items[0].to_status == "en_atencion"
    assert audit.reversal_args == {
        "date_from": ENTRY_DAY,
        "date_to": ENTRY_DAY,
        "department": "Finanzas",
    }


@pytest.mark.asyncio
async def test_list_reversals_sin_auditoria_falla_ruidoso() -> None:
    service = _service(FakeReportVisitRepository([]))
    with pytest.raises(AuditNotConfigured):
        await service.list_reversals()


# ---------------------------------------------------------------------------
# Atención en vivo (quién atiende qué)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_active_sin_visitas_devuelve_vacio_sin_consultar_llamadas() -> None:
    audit = FakeReportAuditRepository([])
    service = _service(FakeReportVisitRepository([]), audit)

    items = await service.live_active(department="Finanzas")

    assert items == []
    # Sin visitas no se consulta la tabla de transiciones.
    assert audit.id_query is None


@pytest.mark.asyncio
async def test_live_active_usa_ultima_llamada_y_nombres() -> None:
    visit = _visit(status=VisitStatus.EN_ATENCION, called_at=datetime(2026, 8, 17, 12, 10))
    visit.contributor = Contributor(id=1, cedula="V12345678", name="María Pérez")
    call_old = VisitTransition(
        id=1,
        visit_id=visit.id,
        from_status="espera",
        to_status="en_atencion",
        actor_person_id="V10000001",
        actor_name="Ana Oficial",
    )
    call_new = VisitTransition(
        id=2,
        visit_id=visit.id,
        from_status="espera",
        to_status="en_atencion",
        actor_person_id="V10000002",
        actor_name="Berta Oficial",
    )
    audit = FakeReportAuditRepository(transitions_by_visit=[call_old, call_new])
    service = _service(FakeReportVisitRepository([visit]), audit)

    items = await service.live_active()

    assert len(items) == 1
    item = items[0]
    assert item.visit_id == visit.id
    assert item.department == "Finanzas"
    assert item.contributor_name == "María Pérez"
    assert item.actor_person_id == "V10000002"  # última llamada gana
    assert item.actor_name == "Berta Oficial"
    assert audit.id_query == [visit.id]


@pytest.mark.asyncio
async def test_live_active_visita_sin_llamada_deja_actor_en_none() -> None:
    visit = _visit(status=VisitStatus.EN_ATENCION)
    service = _service(FakeReportVisitRepository([visit]), FakeReportAuditRepository([]))

    items = await service.live_active()

    assert len(items) == 1
    assert items[0].actor_person_id is None
    assert items[0].actor_name is None


@pytest.mark.asyncio
async def test_live_active_sin_auditoria_falla_ruidoso() -> None:
    service = _service(FakeReportVisitRepository([]))
    with pytest.raises(AuditNotConfigured):
        await service.live_active()
