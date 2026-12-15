"""
Postgres impl de pasajes por área.
Última mod: 2026-11-19 | Changes: derivaciones — tramos operativos.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlmodel import select

from src.domain.repositories.visit_passage_repository import VisitPassageRepository
from src.models.visit import Visit, VisitStatus
from src.models.visit_passage import VisitPassage

try:
    VENEZUELA_TZ = ZoneInfo("America/Caracas")
except ZoneInfoNotFoundError:  # Windows sin tzdata
    VENEZUELA_TZ = timezone(timedelta(hours=-4))


def _local_day_bounds_utc(target_date: date) -> tuple[datetime, datetime]:
    start = datetime.combine(target_date, time.min, tzinfo=VENEZUELA_TZ)
    end = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=VENEZUELA_TZ)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


class PostgresVisitPassageRepository(VisitPassageRepository):
    def __init__(self, session: AsyncSession):
        self.session = session

    async def create(self, data: dict[str, Any]) -> VisitPassage:
        row = VisitPassage(**data)
        self.session.add(row)
        await self.session.flush()
        return row

    async def get_open(self, visit_id: UUID) -> VisitPassage | None:
        result = await self.session.execute(
            select(VisitPassage)
            .where(
                VisitPassage.visit_id == visit_id,
                VisitPassage.ended_at.is_(None),
            )
            .order_by(VisitPassage.sequence.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_open_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitPassage]:
        if not visit_ids:
            return []
        result = await self.session.execute(
            select(VisitPassage)
            .where(
                VisitPassage.visit_id.in_(visit_ids),
                VisitPassage.ended_at.is_(None),
            )
            .order_by(VisitPassage.sequence.asc())
        )
        return list(result.scalars().all())

    async def list_latest_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitPassage]:
        if not visit_ids:
            return []
        result = await self.session.execute(
            select(VisitPassage)
            .where(VisitPassage.visit_id.in_(visit_ids))
            .order_by(VisitPassage.visit_id.asc(), VisitPassage.sequence.desc())
        )
        latest: dict[UUID, VisitPassage] = {}
        for row in result.scalars().all():
            latest.setdefault(row.visit_id, row)
        return list(latest.values())

    async def update(self, passage_id: int, data: dict[str, Any]) -> VisitPassage | None:
        row = await self.session.get(VisitPassage, passage_id)
        if row is None:
            return None
        for field_name, value in data.items():
            setattr(row, field_name, value)
        row.updated_at = datetime.utcnow()
        self.session.add(row)
        await self.session.flush()
        return row

    async def next_sequence(self, visit_id: UUID) -> int:
        result = await self.session.execute(
            select(func.coalesce(func.max(VisitPassage.sequence), 0)).where(
                VisitPassage.visit_id == visit_id
            )
        )
        return int(result.scalar_one() or 0) + 1

    def _range_statement(
        self,
        *,
        entered_from: datetime | None = None,
        entered_to: datetime | None = None,
        department: str | None = None,
        only_called: bool = False,
        only_open: bool = False,
    ):
        statement = (
            select(VisitPassage, Visit)
            .join(Visit, VisitPassage.visit_id == Visit.id)
            .options(selectinload(Visit.contributor))
            .where(Visit.deleted_at.is_(None))
        )
        if entered_from is not None:
            statement = statement.where(VisitPassage.entered_at >= entered_from)
        if entered_to is not None:
            statement = statement.where(VisitPassage.entered_at < entered_to)
        if department is not None:
            statement = statement.where(
                func.lower(VisitPassage.area_name) == func.lower(department)
            )
        if only_called:
            statement = statement.where(VisitPassage.called_at.is_not(None))
        if only_open:
            statement = statement.where(VisitPassage.ended_at.is_(None))
        return statement

    async def list_by_entry_range(
        self,
        *,
        entered_from: datetime | None = None,
        entered_to: datetime | None = None,
        department: str | None = None,
    ) -> list[tuple[VisitPassage, Visit]]:
        statement = self._range_statement(
            entered_from=entered_from,
            entered_to=entered_to,
            department=department,
        ).order_by(VisitPassage.entered_at.asc(), VisitPassage.id.asc())
        result = await self.session.execute(statement)
        return [(passage, visit) for passage, visit in result.all()]

    async def list_called_by_entry_range(
        self,
        *,
        entered_from: datetime | None = None,
        entered_to: datetime | None = None,
    ) -> list[tuple[VisitPassage, Visit]]:
        statement = self._range_statement(
            entered_from=entered_from,
            entered_to=entered_to,
            only_called=True,
        ).order_by(VisitPassage.entered_at.asc(), VisitPassage.id.asc())
        result = await self.session.execute(statement)
        return [(passage, visit) for passage, visit in result.all()]

    async def list_open_by_area(
        self, *, department: str | None = None
    ) -> list[tuple[VisitPassage, Visit]]:
        statement = self._range_statement(
            department=department,
            only_open=True,
        ).where(Visit.status == VisitStatus.EN_ATENCION)
        statement = statement.order_by(VisitPassage.called_at.asc(), VisitPassage.id.asc())
        result = await self.session.execute(statement)
        return [(passage, visit) for passage, visit in result.all()]

    async def list_by_entry_date(
        self, target_date: date
    ) -> list[tuple[VisitPassage, Visit]]:
        entered_from, entered_to = _local_day_bounds_utc(target_date)
        return await self.list_by_entry_range(
            entered_from=entered_from, entered_to=entered_to
        )

    async def list_all_for_visit(self, visit_id: UUID) -> list[VisitPassage]:
        result = await self.session.execute(
            select(VisitPassage)
            .where(VisitPassage.visit_id == visit_id)
            .order_by(VisitPassage.sequence.asc())
        )
        return list(result.scalars().all())
