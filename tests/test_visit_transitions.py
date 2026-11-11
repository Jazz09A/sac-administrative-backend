"""
Tests F2: matriz de transiciones, auditoría y bitácora.

Patrón de la suite: fakes a nivel repositorio (sin sesión real).
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.models.contributor import Contributor
from src.models.visit import Visit, VisitClose, VisitStatus
from src.models.visit_audit import VisitAction, VisitActionIn, VisitTransition, VisitTransitionIn
from src.services.transition_matrix import (
    FORBIDDEN_MOVES,
    FORWARD_MOVES,
    MIN_REVERSAL_REASON_LENGTH,
    NOOP_MOVES,
    REVERSAL_MOVES,
    classify_transition,
    transition_payload,
    validate_reversal_reason,
)
from src.services.visit_service import (
    AuditNotConfigured,
    VisitFlowError,
    VisitService,
    VisitStatusConflict,
)

ENTRY_DAY = date(2026, 8, 17)
ENTRY_TIME = time(8, 0, 0)
NOW = datetime(2026, 8, 17, 9, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Fakes (reducidos a lo que transition() usa)
# ---------------------------------------------------------------------------


class FakeVisitRepository:
    def __init__(self, visit: Visit | None = None) -> None:
        self.visit = visit
        self.updates: list[dict[str, Any]] = []

    async def get(self, visit_id: UUID) -> Visit | None:
        return self.visit

    async def update(self, visit_id: UUID, visit_data: dict[str, Any]) -> Visit | None:
        if self.visit is None:
            return None
        for field, value in visit_data.items():
            setattr(self.visit, field, value)
        self.updates.append(dict(visit_data))
        return self.visit


class FakeAuditRepository:
    def __init__(self) -> None:
        self.transitions: list[dict[str, Any]] = []
        self.actions: list[dict[str, Any]] = []

    async def record_transition(self, data: dict[str, Any]) -> VisitTransition:
        self.transitions.append(dict(data))
        row = VisitTransition(id=len(self.transitions), **data)
        return row

    async def record_action(self, data: dict[str, Any]) -> VisitAction:
        self.actions.append(dict(data))
        return VisitAction(id=len(self.actions), **data)

    async def list_transitions(self, visit_id: UUID) -> list[VisitTransition]:
        return [VisitTransition(id=i + 1, **row) for i, row in enumerate(self.transitions)]

    async def list_actions(self, visit_id: UUID) -> list[VisitAction]:
        return [VisitAction(id=i + 1, **row) for i, row in enumerate(self.actions)]


class FakeContributorRepository:
    def __init__(self) -> None:
        self.contributor = Contributor(id=1, name="Contribuyente Demo")

    async def get(self, contributor_id: int) -> Contributor | None:
        return self.contributor if contributor_id == 1 else None


def _visit(status: VisitStatus = VisitStatus.ESPERA) -> Visit:
    return Visit(
        id=uuid4(),
        contributor_id=1,
        status=status,
        entry_date=ENTRY_DAY,
        entry_time=ENTRY_TIME,
        department="Finanzas",
        reason="Declaración de renta",
    )


def _service(visit: Visit) -> tuple[VisitService, FakeAuditRepository]:
    visit_repo = FakeVisitRepository(visit)
    audit_repo = FakeAuditRepository()
    service = VisitService(
        contributor_repo=FakeContributorRepository(),
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=visit_repo,  # type: ignore[arg-type]
        audit_repo=audit_repo,  # type: ignore[arg-type]
    )
    return service, audit_repo


# ---------------------------------------------------------------------------
# Matriz pura
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "from_status,to_status,expected",
    [
        ("espera", "en_atencion", FORWARD_MOVES),
        ("en_atencion", "atendido", FORWARD_MOVES),
        ("en_atencion", "finalizado", FORWARD_MOVES),
        ("espera", "rechazado", FORWARD_MOVES),
        ("atendido", "finalizado", FORWARD_MOVES),
        ("en_atencion", "espera", REVERSAL_MOVES),
        ("atendido", "en_atencion", REVERSAL_MOVES),
        ("remitido", "espera", REVERSAL_MOVES),
        ("finalizado", "en_atencion", FORBIDDEN_MOVES),
        ("finalizado", "espera", FORBIDDEN_MOVES),
        ("atendido", "atendido", NOOP_MOVES),
        ("atendido", "remision_invalida", FORBIDDEN_MOVES),
    ],
)
def test_classify_transition(from_status: str, to_status: str, expected: str) -> None:
    assert classify_transition(from_status, to_status) == expected


def test_finalizado_no_retrocede_hacia_ningun_estado() -> None:
    for target in (
        "espera",
        "en_atencion",
        "atendido",
        "incompleto",
        "remitido",
        "rechazado",
        "reprogramado",
    ):
        assert classify_transition("finalizado", target) == FORBIDDEN_MOVES


def test_razon_reversion_minima() -> None:
    error = validate_reversal_reason(REVERSAL_MOVES, "corto")
    assert error is not None
    ok_reason = "x" * MIN_REVERSAL_REASON_LENGTH
    assert validate_reversal_reason(REVERSAL_MOVES, ok_reason) is None
    # Sin razón no pasa
    assert validate_reversal_reason(REVERSAL_MOVES, None) is not None
    # Adelante no exige razón
    assert validate_reversal_reason(FORWARD_MOVES, None) is None


def test_transition_payload_efectos_por_destino() -> None:
    at = NOW.replace(tzinfo=None)
    # Llamar marca called_at
    payload = transition_payload("espera", "en_atencion", at)
    assert payload["status"] == "en_atencion"
    assert payload["called_at"] == at
    assert "closed_at" not in payload

    # Cerrar marca closed_at
    payload = transition_payload("en_atencion", "atendido", at)
    assert payload["closed_at"] == at
    assert "called_at" not in payload

    # Salida marca exit_at
    payload = transition_payload("atendido", "finalizado", at)
    assert payload["exit_at"] == at


# ---------------------------------------------------------------------------
# transition() del servicio
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_llamada_delega_y_audita() -> None:
    visit = _visit(VisitStatus.ESPERA)
    service, audit_repo = _service(visit)

    updated = await service.call(
        visit.id, at=NOW, actor_person_id="V10000001", actor_name="Ana Oficial"
    )

    assert updated is not None
    assert updated.status == VisitStatus.EN_ATENCION
    assert updated.called_at == NOW
    assert len(audit_repo.transitions) == 1
    row = audit_repo.transitions[0]
    assert row["from_status"] == "espera"
    assert row["to_status"] == "en_atencion"
    assert row["is_reversal"] is False
    assert row["actor_person_id"] == "V10000001"
    assert row["actor_name"] == "Ana Oficial"


@pytest.mark.asyncio
async def test_cierre_delega_y_audita() -> None:
    visit = _visit(VisitStatus.EN_ATENCION)
    service, audit_repo = _service(visit)

    updated = await service.close(
        visit.id,
        VisitClose(status=VisitStatus.ATENDIDO),
        at=NOW,
        actor_person_id="V10000001",
    )

    assert updated is not None
    assert updated.status == VisitStatus.ATENDIDO
    assert updated.closed_at == NOW
    assert audit_repo.transitions[0]["to_status"] == "atendido"


@pytest.mark.asyncio
async def test_reversion_sin_razon_rechazada() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    service, audit_repo = _service(visit)

    with pytest.raises(VisitFlowError):
        await service.transition(
            visit.id,
            to_status="en_atencion",
            actor_person_id="V10000001",
        )
    assert audit_repo.transitions == []


@pytest.mark.asyncio
async def test_reversion_con_razon_audita_is_reversal() -> None:
    visit = _visit(VisitStatus.ATENDIDO)
    service, audit_repo = _service(visit)

    outcome = await service.transition(
        visit.id,
        to_status="en_atencion",
        reason="Cerré por error, el trámite sigue abierto",
        actor_person_id="V10000001",
        actor_name="Ana Oficial",
    )

    assert outcome is not None
    assert outcome.visit.status == VisitStatus.EN_ATENCION
    assert outcome.is_reversal is True
    assert outcome.from_status == "atendido"
    assert outcome.to_status == "en_atencion"
    row = audit_repo.transitions[0]
    assert row["is_reversal"] is True
    assert "error" in row["reason"]


@pytest.mark.asyncio
async def test_reversion_razon_corta_rechazada() -> None:
    visit = _visit(VisitStatus.INCOMPLETO)
    service, _ = _service(visit)

    with pytest.raises(VisitFlowError):
        await service.transition(
            visit.id,
            to_status="en_atencion",
            reason="corto",
            actor_person_id="V10000001",
        )


@pytest.mark.asyncio
async def test_finalizado_es_terminal() -> None:
    visit = _visit(VisitStatus.FINALIZADO)
    service, audit_repo = _service(visit)

    with pytest.raises(VisitFlowError):
        await service.transition(
            visit.id,
            to_status="espera",
            reason="razón suficientemente larga",
            actor_person_id="V10000001",
        )
    assert audit_repo.transitions == []


@pytest.mark.asyncio
async def test_expected_status_conflict() -> None:
    visit = _visit(VisitStatus.ESPERA)
    service, _ = _service(visit)

    with pytest.raises(VisitStatusConflict):
        await service.transition(
            visit.id,
            to_status="en_atencion",
            expected_status="atendido",
            actor_person_id="V10000001",
        )


@pytest.mark.asyncio
async def test_estado_destino_invalido_rechazado() -> None:
    visit = _visit(VisitStatus.ESPERA)
    service, _ = _service(visit)

    with pytest.raises(VisitFlowError):
        await service.transition(
            visit.id,
            to_status="en_luna",
            actor_person_id="V10000001",
        )


@pytest.mark.asyncio
async def test_noop_rechazado() -> None:
    visit = _visit(VisitStatus.ESPERA)
    service, _ = _service(visit)

    with pytest.raises(VisitFlowError):
        await service.transition(
            visit.id,
            to_status="espera",
            actor_person_id="V10000001",
        )


@pytest.mark.asyncio
async def test_sin_audit_repo_falla_ruidoso() -> None:
    visit = _visit(VisitStatus.ESPERA)
    service = VisitService(
        contributor_repo=None,  # type: ignore[arg-type]
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=FakeVisitRepository(visit),  # type: ignore[arg-type]
    )
    with pytest.raises(AuditNotConfigured):
        await service.transition(
            visit.id,
            to_status="en_atencion",
            actor_person_id="V10000001",
        )


@pytest.mark.asyncio
async def test_salida_delega_y_audita() -> None:
    from src.models.visit import VisitUpdateExit

    visit = _visit(VisitStatus.REMITIDO)
    service, audit_repo = _service(visit)

    updated = await service.register_exit(
        visit.id,
        VisitUpdateExit(),
        at=NOW,
        actor_person_id="V10000001",
    )

    assert updated is not None
    assert updated.status == VisitStatus.FINALIZADO
    assert updated.exit_at == NOW
    assert audit_repo.transitions[0]["to_status"] == "finalizado"


# ---------------------------------------------------------------------------
# Tablero (list_board)
# ---------------------------------------------------------------------------


def _board_service(repo: FakeVisitRepository) -> tuple[VisitService, FakeAuditRepository]:
    audit_repo = FakeAuditRepository()
    service = VisitService(
        contributor_repo=FakeContributorRepository(),
        fiscal_repo=None,  # type: ignore[arg-type]
        visit_repo=repo,  # type: ignore[arg-type]
        audit_repo=audit_repo,  # type: ignore[arg-type]
    )
    return service, audit_repo


@pytest.mark.asyncio
async def test_list_board_filtra_por_dia_y_area() -> None:
    class BoardRepo(FakeVisitRepository):
        def __init__(self, items: list[Visit]) -> None:
            super().__init__()
            self.items = items

        async def list_board(
            self, *, department: str | None = None, entry_date: date | None = None
        ) -> list[Visit]:
            items = self.items
            if entry_date is not None:
                items = [v for v in items if v.entry_date == entry_date]
            if department is not None:
                items = [v for v in items if v.department == department]
            return items

    today = _visit(VisitStatus.ESPERA)
    yesterday = _visit(VisitStatus.ESPERA)
    yesterday.entry_date = date(2026, 8, 16)
    other_area = _visit(VisitStatus.ESPERA)
    other_area.department = "Legal"

    repo = BoardRepo([today, yesterday, other_area])
    service, _ = _board_service(repo)

    board = await service.list_board(department="Finanzas", entry_date=ENTRY_DAY)
    assert [v.id for v in board] == [today.id]


# ---------------------------------------------------------------------------
# Bitácora de trámites
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_record_action_audita_con_autor() -> None:
    visit = _visit(VisitStatus.EN_ATENCION)
    service, audit_repo = _service(visit)

    action = await service.record_action(
        visit.id,
        action="Solicitud de expediente",
        detail="Se retiró copia certificada del expediente 123",
        actor_person_id="V10000001",
        actor_name="Ana Oficial",
    )

    assert action is not None
    assert audit_repo.actions[0]["action"] == "Solicitud de expediente"
    assert audit_repo.actions[0]["actor_name"] == "Ana Oficial"
    audit = await service.audit(visit.id)
    assert audit is not None
    assert len(audit["actions"]) == 1
    assert audit["transitions"] == []


def test_visit_action_in_rechaza_vacio() -> None:
    import pydantic

    with pytest.raises(pydantic.ValidationError):
        VisitActionIn(action="   ", detail="detalle")
    with pytest.raises(pydantic.ValidationError):
        VisitActionIn(action="consulta", detail="  ")


def test_visit_transition_in_normaliza() -> None:
    body = VisitTransitionIn(to_status="  EN_ATENCION  ")
    assert body.to_status == "EN_ATENCION"
    assert body.reason is None
