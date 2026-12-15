"""
Tests del reporte de derivaciones (/visits/reports/derivations).
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.models.contributor import Contributor  # noqa: F401
from src.models.face_template import FaceTemplate  # noqa: F401
from src.models.fiscal import Fiscal  # noqa: F401
from src.models.visit import Visit, VisitStatus
from src.models.visit_audit import DerivationReportItem
from src.models.visit_passage import VisitHandoff
from src.services.visit_service import AuditNotConfigured, VisitService


class FakeHandoffRepository:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = list(rows)

    async def list_in_range(
        self,
        *,
        created_from: datetime,
        created_to: datetime,
        department: str | None = None,
    ) -> list[dict[str, object]]:
        results = []
        for row in self.rows:
            created_at = row["created_at"]
            assert isinstance(created_at, datetime)
            if not (created_from <= created_at < created_to):
                continue
            if department is not None:
                dept_lower = department.lower()
                from_area = str(row.get("from_area_name", "")).lower()
                to_area = str(row.get("to_area_name", "")).lower()
                if from_area != dept_lower and to_area != dept_lower:
                    continue
            results.append(row)
        return results


@pytest.mark.asyncio
async def test_derivations_report_rango_y_campos() -> None:
    now = datetime(2026, 8, 17, 14, 0, tzinfo=UTC)
    visit_id = uuid4()
    handoff_row = {
        "handoff_id": 1,
        "visit_id": visit_id,
        "ticket_no": "A-001",
        "contributor_name": "Empresa Demo C.A.",
        "from_area_name": "Tributos Internos",
        "to_area_name": "Legal",
        "reason": "Requiere consulta jurídica especializada",
        "actor_person_id": "OP-10",
        "actor_name": "Maria Abogada",
        "created_at": now,
    }
    repo = FakeHandoffRepository([handoff_row])
    service = VisitService(
        contributor_repo=None,  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=None,  # type: ignore[arg-type]
        handoff_repo=repo,  # type: ignore[arg-type]
    )

    items = await service.list_derivations(
        date_from=date(2026, 8, 17),
        date_to=date(2026, 8, 17),
    )
    assert len(items) == 1
    item = items[0]
    assert isinstance(item, DerivationReportItem)
    assert item.handoff_id == 1
    assert item.visit_id == visit_id
    assert item.ticket_no == "A-001"
    assert item.contributor_name == "Empresa Demo C.A."
    assert item.from_area_name == "Tributos Internos"
    assert item.to_area_name == "Legal"
    assert item.reason == "Requiere consulta jurídica especializada"
    assert item.actor_person_id == "OP-10"
    assert item.actor_name == "Maria Abogada"


@pytest.mark.asyncio
async def test_derivations_report_filtro_area() -> None:
    now = datetime(2026, 8, 17, 14, 0, tzinfo=UTC)
    rows = [
        {
            "handoff_id": 1,
            "visit_id": uuid4(),
            "ticket_no": "A-001",
            "contributor_name": "C1",
            "from_area_name": "Tributos",
            "to_area_name": "Legal",
            "reason": "Pase a legal con motivo justificado",
            "actor_person_id": "OP-1",
            "actor_name": "Func 1",
            "created_at": now,
        },
        {
            "handoff_id": 2,
            "visit_id": uuid4(),
            "ticket_no": "A-002",
            "contributor_name": "C2",
            "from_area_name": "Cobranzas",
            "to_area_name": "Fiscalizacion",
            "reason": "Pase a fiscalización con motivo justificado",
            "actor_person_id": "OP-2",
            "actor_name": "Func 2",
            "created_at": now,
        },
    ]
    repo = FakeHandoffRepository(rows)
    service = VisitService(
        contributor_repo=None,  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=None,  # type: ignore[arg-type]
        handoff_repo=repo,  # type: ignore[arg-type]
    )

    legal_items = await service.list_derivations(
        date_from=date(2026, 8, 17),
        date_to=date(2026, 8, 17),
        department="Legal",
    )
    assert len(legal_items) == 1
    assert legal_items[0].handoff_id == 1

    tributos_items = await service.list_derivations(
        date_from=date(2026, 8, 17),
        date_to=date(2026, 8, 17),
        department="Tributos",
    )
    assert len(tributos_items) == 1
    assert tributos_items[0].handoff_id == 1

    other_items = await service.list_derivations(
        date_from=date(2026, 8, 17),
        date_to=date(2026, 8, 17),
        department="Inexistente",
    )
    assert len(other_items) == 0


@pytest.mark.asyncio
async def test_derivations_report_sin_handoff_repo() -> None:
    service = VisitService(
        contributor_repo=None,  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=None,  # type: ignore[arg-type]
    )
    with pytest.raises(AuditNotConfigured):
        await service.list_derivations()
