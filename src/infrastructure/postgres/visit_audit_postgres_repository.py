"""
Postgres impl del repositorio de auditoría de visitas.
Última mod: 2026-11-11 | Changes: F4 — reportes (llamadas, reversiones).
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from src.models.contributor import Contributor
from src.models.visit import Visit
from src.models.visit_audit import VisitAction, VisitTransition


class PostgresVisitAuditRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def record_transition(self, data: dict[str, Any]) -> VisitTransition:
        row = VisitTransition(**data)
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return row

    async def record_action(self, data: dict[str, Any]) -> VisitAction:
        row = VisitAction(**data)
        self.session.add(row)
        await self.session.flush()
        await self.session.refresh(row)
        return row

    async def list_transitions(self, visit_id: UUID) -> list[VisitTransition]:
        result = await self.session.execute(
            select(VisitTransition)
            .where(VisitTransition.visit_id == visit_id)
            .order_by(VisitTransition.created_at.asc(), VisitTransition.id.asc())
        )
        return list(result.scalars().all())

    async def list_actions(self, visit_id: UUID) -> list[VisitAction]:
        result = await self.session.execute(
            select(VisitAction)
            .where(VisitAction.visit_id == visit_id)
            .order_by(VisitAction.created_at.asc(), VisitAction.id.asc())
        )
        return list(result.scalars().all())

    async def list_call_transitions_in_range(
        self, *, date_from: date | None = None, date_to: date | None = None
    ) -> list[dict[str, Any]]:
        """Llamadas del rango (por entry_date de la visita): actor + visita."""
        statement = (
            select(VisitTransition, Visit)
            .join(Visit, VisitTransition.visit_id == Visit.id)
            .where(
                VisitTransition.from_status == "espera",
                VisitTransition.to_status == "en_atencion",
                Visit.deleted_at.is_(None),
            )
        )
        if date_from is not None:
            statement = statement.where(Visit.entry_date >= date_from)
        if date_to is not None:
            statement = statement.where(Visit.entry_date <= date_to)
        statement = statement.order_by(VisitTransition.created_at.asc(), VisitTransition.id.asc())
        result = await self.session.execute(statement)
        return [{"transition": transition, "visit": visit} for transition, visit in result.all()]

    async def list_call_transitions_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitTransition]:
        if not visit_ids:
            return []
        result = await self.session.execute(
            select(VisitTransition)
            .where(
                VisitTransition.visit_id.in_(visit_ids),
                VisitTransition.from_status == "espera",
                VisitTransition.to_status == "en_atencion",
            )
            .order_by(VisitTransition.created_at.asc(), VisitTransition.id.asc())
        )
        return list(result.scalars().all())

    async def list_reversals_in_range(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
    ) -> list[dict[str, Any]]:
        statement = (
            select(
                VisitTransition.id,
                VisitTransition.visit_id,
                Visit.ticket_no,
                Visit.department,
                Contributor.name,
                VisitTransition.from_status,
                VisitTransition.to_status,
                VisitTransition.reason,
                VisitTransition.actor_person_id,
                VisitTransition.actor_name,
                VisitTransition.created_at,
            )
            .join(Visit, VisitTransition.visit_id == Visit.id)
            .outerjoin(Contributor, Visit.contributor_id == Contributor.id)
            .where(
                VisitTransition.is_reversal.is_(True),
                Visit.deleted_at.is_(None),
            )
        )
        if date_from is not None:
            statement = statement.where(Visit.entry_date >= date_from)
        if date_to is not None:
            statement = statement.where(Visit.entry_date <= date_to)
        if department is not None:
            statement = statement.where(func.lower(Visit.department) == func.lower(department))
        statement = statement.order_by(VisitTransition.created_at.desc(), VisitTransition.id.desc())
        result = await self.session.execute(statement)
        return [
            {
                "transition_id": row[0],
                "visit_id": row[1],
                "ticket_no": row[2],
                "department": row[3],
                "contributor_name": row[4],
                "from_status": row[5],
                "to_status": row[6],
                "reason": row[7],
                "actor_person_id": row[8],
                "actor_name": row[9],
                "created_at": row[10],
            }
            for row in result.all()
        ]
