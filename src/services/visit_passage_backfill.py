"""
Backfill de pasajes para visitas históricas.

Antes de las derivaciones no existía `visit_passages`. Sin backfill, los
reportes por área quedarían vacíos para todo el histórico. Este módulo crea
el tramo inicial de cada visita que no tenga ninguno.

Limitación documentada: las visitas antiguas solo guardan el área actual; si
un `PATCH` cambió el área sin auditoría, el histórico no se puede reconstruir.
El backfill usa el área actual y la última transición espera→en_atencion.

Última mod: 2026-11-19 | Changes: derivaciones — backfill de tramos.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from src.models.visit import Visit, VisitStatus
from src.models.visit_audit import VisitTransition
from src.models.visit_passage import (
    END_REASON_EXIT,
    END_REASON_REJECTED,
    END_REASON_REPROGRAMMED,
    VisitPassage,
)

try:
    VENEZUELA_TZ = ZoneInfo("America/Caracas")
except ZoneInfoNotFoundError:  # pragma: no cover - Windows sin tzdata
    VENEZUELA_TZ = timezone(timedelta(hours=-4))


def _status_value(visit: Visit) -> str:
    return (
        visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status)
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def backfill_initial_passages(session: AsyncSession) -> int:
    """Crea el pasaje inicial de cada visita que aún no tenga uno.

    Devuelve cuántos pasajes creó. No hace commit: el llamador decide.
    """
    missing_statement = select(Visit).where(
        Visit.id.not_in(select(VisitPassage.visit_id))
    )
    visits = list((await session.execute(missing_statement)).scalars().all())
    if not visits:
        return 0

    now = datetime.now(UTC)
    created = 0
    for visit in visits:
        status = _status_value(visit)

        call_transition = (
            await session.execute(
                select(VisitTransition)
                .where(
                    VisitTransition.visit_id == visit.id,
                    VisitTransition.from_status == VisitStatus.ESPERA.value,
                    VisitTransition.to_status == VisitStatus.EN_ATENCION.value,
                )
                .order_by(
                    VisitTransition.created_at.desc(), VisitTransition.id.desc()
                )
                .limit(1)
            )
        ).scalar_one_or_none()

        is_waiting = status == VisitStatus.ESPERA.value
        called_at = None if is_waiting else _as_utc(visit.called_at)
        if called_at is None and not is_waiting and call_transition is not None:
            called_at = _as_utc(call_transition.created_at)
        called_by_person_id = (
            call_transition.actor_person_id if called_at is not None and call_transition else None
        )
        called_by_name = (
            call_transition.actor_name if called_at is not None and call_transition else None
        )

        closed_at = None if is_waiting else _as_utc(visit.closed_at)
        ended_at = None
        end_reason = None
        if status == VisitStatus.FINALIZADO.value:
            ended_at = _as_utc(visit.exit_at) or _as_utc(visit.updated_at) or now
            end_reason = END_REASON_EXIT
        elif status == VisitStatus.RECHAZADO.value:
            ended_at = _as_utc(visit.updated_at) or now
            end_reason = END_REASON_REJECTED
        elif status == VisitStatus.REPROGRAMADO.value:
            ended_at = _as_utc(visit.updated_at) or now
            end_reason = END_REASON_REPROGRAMMED

        entered_at = datetime.combine(
            visit.entry_date, visit.entry_time, tzinfo=VENEZUELA_TZ
        ).astimezone(UTC)

        session.add(
            VisitPassage(
                visit_id=visit.id,
                sequence=1,
                area_name=(visit.department or "").strip() or "Sin área",
                entered_at=entered_at,
                called_at=called_at,
                called_by_person_id=called_by_person_id,
                called_by_name=called_by_name,
                closed_at=closed_at,
                ended_at=ended_at,
                end_reason=end_reason,
            )
        )
        created += 1

    await session.flush()
    return created
