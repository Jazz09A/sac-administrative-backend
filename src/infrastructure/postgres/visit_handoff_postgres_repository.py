"""
Postgres impl de derivaciones (handoffs).
Última mod: 2026-11-19 | Changes: derivaciones — registro inmutable.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from src.domain.repositories.visit_handoff_repository import VisitHandoffRepository
from src.models.contributor import Contributor
from src.models.visit import Visit
from src.models.visit_passage import VisitHandoff


class PostgresVisitHandoffRepository(VisitHandoffRepository):
    def __init__(self, session: AsyncSession):
        self.session = session

    async def record(self, data: dict[str, Any]) -> VisitHandoff:
        row = VisitHandoff(**data)
        self.session.add(row)
        await self.session.flush()
        return row

    async def list_in_range(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        department: str | None = None,
    ) -> list[dict[str, Any]]:
        statement = (
            select(VisitHandoff, Visit, Contributor)
            .join(Visit, VisitHandoff.visit_id == Visit.id)
            .outerjoin(Contributor, Visit.contributor_id == Contributor.id)
            .where(Visit.deleted_at.is_(None))
        )
        if created_from is not None:
            statement = statement.where(VisitHandoff.created_at >= created_from)
        if created_to is not None:
            statement = statement.where(VisitHandoff.created_at < created_to)
        if department is not None:
            statement = statement.where(
                or_(
                    func.lower(VisitHandoff.from_area_name) == func.lower(department),
                    func.lower(VisitHandoff.to_area_name) == func.lower(department),
                )
            )
        statement = statement.order_by(
            VisitHandoff.created_at.desc(), VisitHandoff.id.desc()
        )
        result = await self.session.execute(statement)
        rows: list[dict[str, Any]] = []
        for handoff, visit, contributor in result.all():
            rows.append(
                {
                    "handoff_id": handoff.id,
                    "visit_id": handoff.visit_id,
                    "ticket_no": visit.ticket_no,
                    "contributor_name": contributor.name if contributor else None,
                    "from_area_name": handoff.from_area_name,
                    "to_area_name": handoff.to_area_name,
                    "reason": handoff.reason,
                    "actor_person_id": handoff.actor_person_id,
                    "actor_name": handoff.actor_name,
                    "created_at": handoff.created_at,
                }
            )
        return rows

    async def list_by_visit(self, visit_id: UUID) -> list[VisitHandoff]:
        result = await self.session.execute(
            select(VisitHandoff)
            .where(VisitHandoff.visit_id == visit_id)
            .order_by(VisitHandoff.created_at.asc(), VisitHandoff.id.asc())
        )
        return list(result.scalars().all())
