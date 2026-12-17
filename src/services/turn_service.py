"""Servicio del módulo de turnos por área.

`next_turn` cierra la atención actual del funcionario y llama al próximo de la
cola FIFO del área, reutilizando las transiciones auditadas de `VisitService`.
El lock por área evita que dos puestos llamen al mismo ticket.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from src.domain.repositories.turn_repository import TurnRepository
from src.models.area import Area
from src.models.turn import (
    AreaTurnConfig,
    TurnCall,
    TurnCallDisplay,
    TurnDisplayPublic,
    TurnMeCurrent,
    TurnMeResponse,
    TurnMeStation,
    TurnNextResponse,
    TurnStation,
    TurnStationCreate,
    TurnStationUpdate,
    TurnWaitingItem,
    short_name,
)
from src.models.visit import Visit, VisitClose, VisitStatus
from src.services.visit_service import VisitFlowError, VisitService

RECENT_LIMIT = 6


class TurnFlowError(ValueError):
    """Operación inválida en el módulo de turnos (mapea a 400/409)."""

    def __init__(self, message: str, *, code: str = "turn_flow_error") -> None:
        super().__init__(message)
        self.code = code


class TurnIntakeRequired(TurnFlowError):
    """El cierre exige nombre y motivo; la UI debe pedir el intake y reintentar.

    Lleva qué falta (`missing_name`/`missing_reason`) y el nombre ya conocido
    del contribuyente para que la UI solo pida lo que falta.
    """

    def __init__(
        self,
        visit: Visit,
        *,
        missing_name: bool,
        missing_reason: bool,
        contributor_name: str | None,
    ) -> None:
        super().__init__(
            "La visita actual necesita nombre y motivo para cerrarla",
            code="intake_required",
        )
        self.visit = visit
        self.missing_name = missing_name
        self.missing_reason = missing_reason
        self.contributor_name = contributor_name


@dataclass
class TurnNextOutcome:
    """Lo que la API publica después de 'siguiente'."""

    response: TurnNextResponse
    closed_visit: Visit | None
    called_visit: Visit | None
    call: TurnCall | None
    department: str
    area_id: int


def _visit_status(visit: Visit) -> str:
    status_value = visit.status
    return status_value.value if isinstance(status_value, VisitStatus) else str(status_value)


def _display_label(visit: Visit) -> str:
    contributor = getattr(visit, "contributor", None)
    name = getattr(contributor, "name", None) if contributor is not None else None
    return short_name(name) or visit.ticket_no or "—"


def _call_display(
    call: TurnCall,
    *,
    visit: Visit,
    station: TurnStation,
    officer_name: str | None,
) -> TurnCallDisplay:
    return TurnCallDisplay(
        visit_id=call.visit_id,
        ticket_no=visit.ticket_no,
        label=_display_label(visit),
        station_id=station.id or call.station_id,
        station_name=station.name,
        officer_name=officer_name if station.show_officer_name else None,
        called_at=call.called_at,
        is_recall=call.is_recall,
    )


class TurnService:
    def __init__(self, store: TurnRepository, visit_service: VisitService):
        self.store = store
        self.visit_service = visit_service

    # -- configuración -------------------------------------------------------
    async def ensure_enabled(self, area: Area | None) -> AreaTurnConfig:
        if area is None or not area.active:
            raise TurnFlowError("El área no existe o está inactiva")
        config = await self.store.get_config(area.id or 0)
        if config is None or not config.enabled:
            raise TurnFlowError("El área no tiene el sistema de turnos activo")
        return config

    # -- puestos ---------------------------------------------------------------
    def station_payload(
        self, station: TurnStation, *, officer_name: str | None = None
    ) -> dict[str, Any]:
        return {
            "id": station.id,
            "area_id": station.area_id,
            "name": station.name,
            "officer_user_id": station.officer_user_id,
            "officer_name": officer_name,
            "show_officer_name": station.show_officer_name,
            "active": station.active,
        }

    async def create_station(
        self, area: Area, data: TurnStationCreate
    ) -> TurnStation:
        await self.ensure_enabled(area)
        return await self.store.create_station(
            area.id or 0,
            {
                "name": data.name,
                "officer_user_id": data.officer_user_id,
                "show_officer_name": data.show_officer_name,
            },
        )

    async def update_station(
        self, station: TurnStation, data: TurnStationUpdate
    ) -> TurnStation:
        payload = data.model_dump(exclude_unset=True)
        updated = await self.store.update_station(station.id or 0, payload)
        assert updated is not None
        return updated

    # -- estado del funcionario ------------------------------------------------
    async def officer_state(
        self,
        *,
        officer_user_id: UUID | None,
        person_id: str,
        user_area: Area | None,
        preview_area_id: int | None = None,
    ) -> TurnMeResponse:
        if officer_user_id is None:
            return TurnMeResponse()
        station = await self.store.get_station_by_officer(officer_user_id)
        if station is None or not station.active:
            return TurnMeResponse()
        if preview_area_id is not None and station.area_id != preview_area_id:
            # Vista previa DEV: en esa coordinación este funcionario no tiene
            # puesto, así que no hay controles de turno que mostrar.
            return TurnMeResponse()
        area_id = station.area_id
        config = await self.store.get_config(area_id)
        if config is None or not config.enabled:
            return TurnMeResponse(
                area_id=area_id,
                area_name=user_area.name if user_area else None,
            )
        area_name = user_area.name if user_area else None
        response = TurnMeResponse(
            enabled=True,
            area_id=area_id,
            area_name=area_name,
            station=TurnMeStation(
                id=station.id or 0,
                name=station.name,
                show_officer_name=station.show_officer_name,
            ),
        )
        if not area_name:
            return response
        queue = await self.visit_service.list_queue(department=area_name)
        waiting = [v for v in queue if _visit_status(v) == VisitStatus.ESPERA.value]
        response.waiting_count = len(waiting)
        current = await self.store.current_visit_for_officer(
            person_id=person_id, department=area_name
        )
        if current is not None:
            response.current = TurnMeCurrent(
                visit_id=current.id,
                ticket_no=current.ticket_no,
                called_at=current.called_at,
            )
        return response

    # -- siguiente / repetir ----------------------------------------------------
    async def next_turn(
        self,
        *,
        area: Area,
        station: TurnStation,
        actor_person_id: str,
        actor_name: str | None,
        close_status: str = VisitStatus.ATENDIDO.value,
    ) -> TurnNextOutcome:
        """Cierra la atención actual del puesto y llama al próximo en espera."""
        await self.ensure_enabled(area)
        await self.store.lock_area_queue(area.id or 0)

        current = await self.store.current_visit_for_officer(
            person_id=actor_person_id, department=area.name
        )
        closed_visit: Visit | None = None
        closed_status: str | None = None
        if current is not None:
            contributor = await self.visit_service.contributor_repo.get(
                current.contributor_id
            )
            name = (contributor.name or "").strip() if contributor is not None else ""
            reason = (current.reason or "").strip()
            if not name or not reason:
                raise TurnIntakeRequired(
                    current,
                    missing_name=not name,
                    missing_reason=not reason,
                    contributor_name=name or None,
                )
            closed_visit = await self.visit_service.close(
                current.id,
                VisitClose(status=VisitStatus(close_status)),
                actor_person_id=actor_person_id,
                actor_name=actor_name,
            )
            closed_status = close_status

        queue = await self.visit_service.list_queue(department=area.name)
        waiting = [
            visit
            for visit in queue
            if _visit_status(visit) == VisitStatus.ESPERA.value
        ]
        candidate = waiting[0] if waiting else None

        call: TurnCall | None = None
        called_visit: Visit | None = None
        called_display: TurnCallDisplay | None = None
        if candidate is not None:
            try:
                called_visit = await self.visit_service.call(
                    candidate.id,
                    actor_person_id=actor_person_id,
                    actor_name=actor_name,
                )
            except VisitFlowError as exc:
                raise TurnFlowError(str(exc), code="call_conflict") from exc
            called_visit = called_visit if called_visit is not None else candidate
            call = await self.store.record_call(
                visit_id=candidate.id,
                area_id=area.id or 0,
                station_id=station.id or 0,
                called_by_person_id=actor_person_id,
                called_at=datetime.now(UTC).replace(tzinfo=None),
            )
            called_display = _call_display(
                call, visit=called_visit, station=station, officer_name=actor_name
            )

        return TurnNextOutcome(
            response=TurnNextResponse(
                closed_visit_id=closed_visit.id if closed_visit else None,
                closed_status=closed_status,
                called=called_display,
                waiting_count=max(len(waiting) - (1 if candidate else 0), 0),
            ),
            closed_visit=closed_visit,
            called_visit=called_visit,
            call=call,
            department=area.name,
            area_id=area.id or 0,
        )

    async def recall(
        self,
        *,
        area: Area,
        station: TurnStation,
        actor_person_id: str,
        actor_name: str | None,
    ) -> TurnCallDisplay:
        """Re-anuncia el turno que el puesto tiene en atención."""
        await self.ensure_enabled(area)
        current = await self.store.current_visit_for_officer(
            person_id=actor_person_id, department=area.name
        )
        if current is None:
            raise TurnFlowError("No hay un turno en atención para repetir")
        call = await self.store.record_call(
            visit_id=current.id,
            area_id=area.id or 0,
            station_id=station.id or 0,
            called_by_person_id=actor_person_id,
            called_at=datetime.now(UTC).replace(tzinfo=None),
            is_recall=True,
        )
        return _call_display(
            call, visit=current, station=station, officer_name=actor_name
        )

    # -- pantalla pública --------------------------------------------------------
    async def build_display(
        self,
        *,
        area: Area,
        stations: list[TurnStation],
        officer_resolver: Callable[[UUID], Awaitable[str | None]] | None = None,
    ) -> TurnDisplayPublic:
        """Snapshot sanitizado: ticket + nombre abreviado + puesto. Nada más.

        `officer_resolver` traduce user_id → nombre; sin él no se muestran
        nombres de funcionarios (la pantalla sigue funcionando).
        """
        by_station = {station.id: station for station in stations}

        async def _officer_name(station: TurnStation) -> str | None:
            if not station.show_officer_name or station.officer_user_id is None:
                return None
            if officer_resolver is None:
                return None
            return await officer_resolver(station.officer_user_id)

        current_calls: list[TurnCallDisplay] = []
        for call, visit in await self.store.latest_calls_by_station(area.id or 0):
            station = by_station.get(call.station_id)
            if station is None:
                continue
            if _visit_status(visit) != VisitStatus.EN_ATENCION.value:
                continue
            if (visit.department or "").strip().lower() != area.name.strip().lower():
                continue
            current_calls.append(
                _call_display(
                    call,
                    visit=visit,
                    station=station,
                    officer_name=await _officer_name(station),
                )
            )
        current_calls.sort(key=lambda item: item.called_at, reverse=True)

        recent: list[TurnCallDisplay] = []
        for call, visit in await self.store.recent_calls(
            area.id or 0, limit=RECENT_LIMIT
        ):
            station = by_station.get(call.station_id)
            if station is None:
                continue
            recent.append(
                _call_display(
                    call,
                    visit=visit,
                    station=station,
                    officer_name=await _officer_name(station),
                )
            )

        queue = await self.visit_service.list_queue(department=area.name)
        waiting_visits = [
            visit
            for visit in queue
            if _visit_status(visit) == VisitStatus.ESPERA.value
        ]
        waiting = [
            TurnWaitingItem(
                visit_id=visit.id,
                ticket_no=visit.ticket_no,
                label=_display_label(visit),
            )
            for visit in waiting_visits
        ]
        return TurnDisplayPublic(
            area_id=area.id or 0,
            area_name=area.name,
            current_calls=current_calls,
            recent=recent,
            waiting=waiting,
            waiting_count=len(waiting),
        )
