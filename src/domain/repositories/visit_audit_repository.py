from __future__ import annotations

from datetime import date
from typing import Any, Protocol
from uuid import UUID

from src.models.visit_audit import VisitAction, VisitTransition


class VisitAuditRepository(Protocol):
    async def record_transition(self, data: dict) -> VisitTransition:
        """Persist one status transition row (immutable)."""

    async def record_action(self, data: dict) -> VisitAction:
        """Persist one free-form action row (bitácora)."""

    async def list_transitions(self, visit_id: UUID) -> list[VisitTransition]:
        """Transitions of a visit, chronological."""

    async def list_actions(self, visit_id: UUID) -> list[VisitAction]:
        """Actions of a visit, chronological."""

    async def list_call_transitions_in_range(
        self, *, date_from: date | None = None, date_to: date | None = None
    ) -> list[dict[str, Any]]:
        """Transiciones espera→en_atencion en el rango de ingreso.

        Cada fila es `{"transition": VisitTransition, "visit": Visit}`:
        el actor de la llamada es quien atendió, y las métricas de
        espera/atención salen de la visita.
        """

    async def list_call_transitions_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitTransition]:
        """Transiciones de llamada de las visitas dadas, cronológicas.

        Base de la vista en vivo: la última llamada de cada visita dice
        quién está atendiendo ahora mismo.
        """

    async def list_reversals_in_range(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
    ) -> list[dict[str, Any]]:
        """Reversiones auditadas en el rango, con datos de la visita.

        Filas: transition_id, visit_id, ticket_no, department,
        contributor_name, from_status, to_status, reason, actor_person_id,
        actor_name, created_at.
        """
