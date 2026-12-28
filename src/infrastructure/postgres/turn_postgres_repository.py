"""Repositorio Postgres del módulo de turnos.

Última mod: 2026-12-28 | Changes: `last_call_by_officer` (volver a llamar
post-cierre) y `recent_calls(since=...)` para no arrastrar llamados de
días anteriores. Antes: config, puestos, llamados y acceso público por QR.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlmodel import select

from src.models.turn import AreaTurnConfig, TurnCall, TurnStation, VisitTurnAccess
from src.models.visit import Visit, VisitStatus
from src.models.visit_passage import VisitPassage


def _utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class PostgresTurnRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    # -- configuración ------------------------------------------------------
    async def get_config(self, area_id: int) -> AreaTurnConfig | None:
        return await self.session.get(AreaTurnConfig, area_id)

    async def set_config(self, area_id: int, enabled: bool) -> AreaTurnConfig:
        config = await self.get_config(area_id)
        if config is None:
            config = AreaTurnConfig(area_id=area_id, enabled=enabled)
        else:
            config.enabled = enabled
            config.updated_at = _utcnow()
        self.session.add(config)
        await self.session.flush()
        return config

    async def list_configs(self) -> list[AreaTurnConfig]:
        result = await self.session.execute(select(AreaTurnConfig))
        return list(result.scalars().all())

    # -- puestos -------------------------------------------------------------
    async def list_stations(
        self, area_id: int, *, include_inactive: bool = False
    ) -> list[TurnStation]:
        statement = select(TurnStation).where(TurnStation.area_id == area_id)
        if not include_inactive:
            statement = statement.where(TurnStation.active.is_(True))
        statement = statement.order_by(TurnStation.name.asc())
        result = await self.session.execute(statement)
        return list(result.scalars().all())

    async def get_station(self, station_id: int) -> TurnStation | None:
        return await self.session.get(TurnStation, station_id)

    async def get_station_by_officer(self, user_id: UUID) -> TurnStation | None:
        result = await self.session.execute(
            select(TurnStation).where(TurnStation.officer_user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def create_station(self, area_id: int, data: dict[str, Any]) -> TurnStation:
        station = TurnStation(area_id=area_id, **data)
        self.session.add(station)
        await self.session.flush()
        return station

    async def update_station(
        self, station_id: int, data: dict[str, Any]
    ) -> TurnStation | None:
        station = await self.get_station(station_id)
        if station is None:
            return None
        for field_name, value in data.items():
            setattr(station, field_name, value)
        station.updated_at = _utcnow()
        self.session.add(station)
        await self.session.flush()
        return station

    # -- llamados ------------------------------------------------------------
    async def record_call(
        self,
        *,
        visit_id: UUID,
        area_id: int,
        station_id: int,
        called_by_person_id: str,
        called_at: datetime,
        is_recall: bool = False,
    ) -> TurnCall:
        """Solo flush: comparte la transacción de la visita (commit en la API)."""
        call = TurnCall(
            visit_id=visit_id,
            area_id=area_id,
            station_id=station_id,
            called_by_person_id=called_by_person_id,
            called_at=called_at,
            is_recall=is_recall,
        )
        self.session.add(call)
        await self.session.flush()
        return call

    async def latest_calls_by_station(self, area_id: int) -> list[tuple[TurnCall, Visit]]:
        latest_ids = (
            select(func.max(TurnCall.id))
            .where(TurnCall.area_id == area_id)
            .group_by(TurnCall.station_id)
            .scalar_subquery()
        )
        statement = (
            select(TurnCall, Visit)
            .join(Visit, TurnCall.visit_id == Visit.id)
            .where(TurnCall.id.in_(latest_ids))
            .options(selectinload(Visit.contributor))
        )
        return list((await self.session.execute(statement)).all())

    async def recent_calls(
        self,
        area_id: int,
        *,
        limit: int = 6,
        since: datetime | None = None,
    ) -> list[tuple[TurnCall, Visit]]:
        statement = (
            select(TurnCall, Visit)
            .join(Visit, TurnCall.visit_id == Visit.id)
            .where(TurnCall.area_id == area_id)
            .order_by(TurnCall.called_at.desc(), TurnCall.id.desc())
            .limit(limit)
            .options(selectinload(Visit.contributor))
        )
        if since is not None:
            statement = statement.where(TurnCall.called_at >= since)
        return list((await self.session.execute(statement)).all())

    async def last_call_by_officer(
        self, area_id: int, person_id: str
    ) -> tuple[TurnCall, Visit] | None:
        """Último llamado del funcionario en el área (independiente del estado
        de la visita): alimenta el 'volver a llamar' post-cierre."""
        statement = (
            select(TurnCall, Visit)
            .join(Visit, TurnCall.visit_id == Visit.id)
            .where(
                TurnCall.area_id == area_id,
                func.lower(TurnCall.called_by_person_id) == person_id.strip().lower(),
            )
            .order_by(TurnCall.called_at.desc(), TurnCall.id.desc())
            .limit(1)
            .options(selectinload(Visit.contributor))
        )
        return (await self.session.execute(statement)).first()

    # -- operación -----------------------------------------------------------
    async def current_visit_for_officer(
        self, *, person_id: str, department: str
    ) -> Visit | None:
        normalized = person_id.strip()
        dept = department.strip().lower()

        passage_match = (
            select(VisitPassage.id)
            .where(
                VisitPassage.visit_id == Visit.id,
                VisitPassage.ended_at.is_(None),
                func.lower(func.coalesce(VisitPassage.called_by_person_id, ""))
                == normalized.lower(),
            )
            .exists()
        )
        statement = (
            select(Visit)
            .where(
                Visit.deleted_at.is_(None),
                Visit.status == VisitStatus.EN_ATENCION,
                func.lower(Visit.department) == dept,
                passage_match,
            )
            .options(selectinload(Visit.contributor), selectinload(Visit.fiscal))
            .order_by(Visit.called_at.asc())
        )
        visit = (await self.session.execute(statement)).scalars().first()
        if visit is not None:
            return visit

        # Respaldo: visita en atención sin pasaje (datos viejos), usando el
        # último llamado registrado por el funcionario en el área.
        call_match = (
            select(TurnCall.id)
            .where(
                TurnCall.visit_id == Visit.id,
                func.lower(TurnCall.called_by_person_id) == normalized.lower(),
            )
            .exists()
        )
        statement = (
            select(Visit)
            .where(
                Visit.deleted_at.is_(None),
                Visit.status == VisitStatus.EN_ATENCION,
                func.lower(Visit.department) == dept,
                call_match,
            )
            .options(selectinload(Visit.contributor), selectinload(Visit.fiscal))
            .order_by(Visit.called_at.asc())
        )
        return (await self.session.execute(statement)).scalars().first()

    async def lock_area_queue(self, area_id: int) -> None:
        """Un 'siguiente' por área a la vez: el segundo espera al commit del
        primero y entonces ve la cola ya actualizada."""
        await self.session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(area_id)}
        )

    # -- acceso público (QR) ------------------------------------------------
    async def get_turn_access(self, token: str) -> VisitTurnAccess | None:
        result = await self.session.execute(
            select(VisitTurnAccess).where(VisitTurnAccess.token == token)
        )
        return result.scalar_one_or_none()

    async def get_turn_access_by_visit(self, visit_id: UUID) -> VisitTurnAccess | None:
        result = await self.session.execute(
            select(VisitTurnAccess).where(VisitTurnAccess.visit_id == visit_id)
        )
        return result.scalar_one_or_none()

    async def create_turn_access(self, visit_id: UUID, token: str) -> VisitTurnAccess:
        """Solo flush: comparte la transacción del request (commit en la API)."""
        access = VisitTurnAccess(visit_id=visit_id, token=token)
        self.session.add(access)
        await self.session.flush()
        return access

    async def revoke_turn_access(self, visit_id: UUID, at: datetime) -> bool:
        """Marca el enlace como liberado. Idempotente (no re-abre uno)."""
        access = await self.get_turn_access_by_visit(visit_id)
        if access is None or access.revoked_at is not None:
            return False
        access.revoked_at = at
        self.session.add(access)
        await self.session.flush()
        return True

    async def latest_call_for_visit(self, visit_id: UUID) -> TurnCall | None:
        statement = (
            select(TurnCall)
            .where(TurnCall.visit_id == visit_id)
            .order_by(TurnCall.called_at.desc(), TurnCall.id.desc())
            .limit(1)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()
