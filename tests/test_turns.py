"""Tests del módulo de turnos por área.

Mismo patrón que test_visit_flow/test_areas: repositorios en memoria, sin BD.
El lock por área es un no-op en el fake (la serialización real la hace
pg_advisory_xact_lock en Postgres).
"""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.models.area import Area
from src.models.contributor import Contributor, ContributorType
from src.models.turn import (
    TURN_ACCESS_EXPIRED,
    TURN_ACCESS_RELEASED,
    TURN_HOLDER_IN_SERVICE,
    TURN_HOLDER_WAITING,
    AreaTurnConfig,
    TurnCall,
    TurnNextIn,
    TurnStation,
    VisitTurnAccess,
    short_name,
)
from src.models.visit import VENEZUELA_TZ, Visit, VisitStatus
from src.services.turn_service import (
    TurnAccessError,
    TurnFlowError,
    TurnIntakeRequired,
    TurnService,
)
from src.services.visit_service import VisitService

AREA = Area(id=3, name="Coordinación de Cobros", active=True)
OTHER_AREA_NAME = "Registro"


def _contributor(name: str | None) -> Contributor:
    return Contributor(
        id=11,
        cedula="V12345678",
        name=name,
        rif=None,
        type=ContributorType.NATURAL,
    )


def _visit(
    status: VisitStatus = VisitStatus.ESPERA,
    *,
    department: str = AREA.name,
    name: str | None = None,
    reason: str | None = "Consulta",
    ticket_no: str | None = None,
) -> Visit:
    contributor = _contributor(name)
    visit = Visit(
        id=uuid4(),
        contributor_id=contributor.id,
        entry_date=date(2026, 12, 15),
        entry_time=time(9, 0, 0),
        department=department,
        reason=reason,
        ticket_no=ticket_no or f"T-20261215-{uuid4().int % 9000 + 1000:04d}",
        status=status,
    )
    visit.contributor = contributor
    return visit


class FakeContributorRepository:
    def __init__(self) -> None:
        self._by_id: dict[int, Contributor] = {}

    def register(self, contributor: Contributor) -> None:
        self._by_id[contributor.id] = contributor

    async def get(self, contributor_id: int) -> Contributor | None:
        return self._by_id.get(contributor_id)


class FakeFiscalRepository:
    async def get_by_id(self, fiscal_id: int):
        return None

    async def get_by_external_id(self, external_id: str):
        return None


class InMemoryVisitRepository:
    def __init__(self) -> None:
        self._items: dict[UUID, Visit] = {}

    def add(self, visit: Visit) -> Visit:
        self._items[visit.id] = visit
        return visit

    async def get(self, visit_id: UUID) -> Visit | None:
        return self._items.get(visit_id)

    async def update(self, visit_id: UUID, visit_data: dict[str, Any]) -> Visit | None:
        visit = self._items.get(visit_id)
        if visit is None:
            return None
        for key, value in visit_data.items():
            if key == "status" and isinstance(value, str):
                setattr(visit, key, VisitStatus(value))
            else:
                setattr(visit, key, value)
        return visit

    async def list_queue(self, *, department: str | None = None) -> list[Visit]:
        items = [
            visit
            for visit in self._items.values()
            if visit.deleted_at is None
            and visit.status in (VisitStatus.ESPERA, VisitStatus.EN_ATENCION)
            and (
                department is None
                or (visit.department or "").strip().lower() == department.strip().lower()
            )
        ]
        return sorted(items, key=lambda v: v.created_at or datetime.min)


class FakeAuditRepository:
    def __init__(self) -> None:
        self.transitions: list[dict[str, Any]] = []

    async def record_transition(self, data: dict[str, Any]) -> dict[str, Any]:
        self.transitions.append(data)
        return data

    async def record_action(self, data: dict[str, Any]) -> dict[str, Any]:
        return data


class InMemoryTurnStore:
    """TurnRepository en memoria; lock por área = no-op."""

    def __init__(self, *, config: AreaTurnConfig | None = None) -> None:
        self.config = config
        self.stations: dict[int, TurnStation] = {}
        self.calls: list[TurnCall] = []
        self.locked = 0
        self.current: Visit | None = None
        self.accesses: dict[UUID, VisitTurnAccess] = {}
        self.visits_by_id: dict[UUID, Visit] = {}

    def add_station(self, station: TurnStation) -> TurnStation:
        self.stations[station.id or 0] = station
        return station

    async def get_config(self, area_id: int) -> AreaTurnConfig | None:
        return self.config

    async def set_config(self, area_id: int, enabled: bool) -> AreaTurnConfig:
        self.config = AreaTurnConfig(area_id=area_id, enabled=enabled)
        return self.config

    async def list_configs(self) -> list[AreaTurnConfig]:
        return [self.config] if self.config else []

    async def list_stations(
        self, area_id: int, *, include_inactive: bool = False
    ) -> list[TurnStation]:
        return [
            s
            for s in self.stations.values()
            if s.area_id == area_id and (include_inactive or s.active)
        ]

    async def get_station(self, station_id: int) -> TurnStation | None:
        return self.stations.get(station_id)

    async def get_station_by_officer(self, user_id: UUID) -> TurnStation | None:
        for station in self.stations.values():
            if station.officer_user_id == user_id:
                return station
        return None

    async def create_station(self, area_id: int, data: dict[str, Any]) -> TurnStation:
        station = TurnStation(id=len(self.stations) + 1, area_id=area_id, **data)
        self.stations[station.id] = station
        return station

    async def update_station(
        self, station_id: int, data: dict[str, Any]
    ) -> TurnStation | None:
        station = self.stations.get(station_id)
        if station is None:
            return None
        for key, value in data.items():
            setattr(station, key, value)
        return station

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
        call = TurnCall(
            id=len(self.calls) + 1,
            visit_id=visit_id,
            area_id=area_id,
            station_id=station_id,
            called_by_person_id=called_by_person_id,
            called_at=called_at,
            is_recall=is_recall,
        )
        self.calls.append(call)
        return call

    async def latest_calls_by_station(self, area_id: int) -> list[tuple[TurnCall, Visit]]:
        return []

    async def recent_calls(
        self,
        area_id: int,
        *,
        limit: int = 6,
        since: datetime | None = None,
    ) -> list[tuple[TurnCall, Visit]]:
        calls = [
            call
            for call in self.calls
            if call.area_id == area_id and (since is None or call.called_at >= since)
        ]
        calls.sort(key=lambda call: (call.called_at, call.id or 0), reverse=True)
        return [
            (call, self.visits_by_id[call.visit_id])
            for call in calls[:limit]
            if call.visit_id in self.visits_by_id
        ]

    async def last_call_by_officer(
        self, area_id: int, person_id: str
    ) -> tuple[TurnCall, Visit] | None:
        wanted = person_id.strip().lower()
        for call in reversed(self.calls):
            if call.area_id != area_id:
                continue
            if call.called_by_person_id.strip().lower() != wanted:
                continue
            visit = self.visits_by_id.get(call.visit_id)
            if visit is not None:
                return call, visit
        return None

    async def current_visit_for_officer(
        self, *, person_id: str, department: str
    ) -> Visit | None:
        return self.current

    async def lock_area_queue(self, area_id: int) -> None:
        self.locked += 1

    # -- acceso público (QR) ------------------------------------------------
    async def get_turn_access(self, token: str) -> VisitTurnAccess | None:
        for access in self.accesses.values():
            if access.token == token:
                return access
        return None

    async def get_turn_access_by_visit(self, visit_id: UUID) -> VisitTurnAccess | None:
        return self.accesses.get(visit_id)

    async def create_turn_access(self, visit_id: UUID, token: str) -> VisitTurnAccess:
        access = VisitTurnAccess(visit_id=visit_id, token=token)
        self.accesses[visit_id] = access
        return access

    async def revoke_turn_access(self, visit_id: UUID, at: datetime) -> bool:
        access = self.accesses.get(visit_id)
        if access is None or access.revoked_at is not None:
            return False
        access.revoked_at = at
        return True

    async def latest_call_for_visit(self, visit_id: UUID) -> TurnCall | None:
        for call in reversed(self.calls):
            if call.visit_id == visit_id:
                return call
        return None


def _service(
    visits: list[Visit],
    *,
    config: AreaTurnConfig | None = None,
) -> tuple[TurnService, InMemoryTurnStore, InMemoryVisitRepository, FakeContributorRepository]:
    visit_repo = InMemoryVisitRepository()
    contributor_repo = FakeContributorRepository()
    for visit in visits:
        visit_repo.add(visit)
        contributor_repo.register(visit.contributor)
    visit_service = VisitService(
        contributor_repo=contributor_repo,
        fiscal_repo=FakeFiscalRepository(),
        visit_repo=visit_repo,
        audit_repo=FakeAuditRepository(),
        passage_repo=None,
        handoff_repo=None,
    )
    store = InMemoryTurnStore(config=config or AreaTurnConfig(area_id=3, enabled=True))
    for visit in visits:
        store.visits_by_id[visit.id] = visit
    return TurnService(store=store, visit_service=visit_service), store, visit_repo, contributor_repo


def _station(officer: UUID | None = None) -> TurnStation:
    return TurnStation(
        id=7,
        area_id=3,
        name="Módulo 2",
        officer_user_id=officer or uuid4(),
        show_officer_name=True,
        active=True,
    )


# ---------------------------------------------------------------------------
# short_name y schemas
# ---------------------------------------------------------------------------


def test_short_name_abrevia_apellido() -> None:
    assert short_name("Juan Carlos Pérez García") == "Juan G."
    assert short_name("Ana Torres") == "Ana T."
    assert short_name("  María  ") == "María"
    assert short_name("") is None
    assert short_name(None) is None
    assert short_name("   ") is None


def test_turn_next_in_valida_estado_de_cierre() -> None:
    assert TurnNextIn().close_status == "atendido"
    assert TurnNextIn(close_status=" INCOMPLETO ").close_status == "incompleto"
    with pytest.raises(ValueError):
        TurnNextIn(close_status="finalizado")


# ---------------------------------------------------------------------------
# next_turn
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_next_turn_cierra_actual_y_llama_proximo() -> None:
    current = _visit(VisitStatus.EN_ATENCION, name="Luis Mora", reason="Pago")
    queued1 = _visit(name="Ana Torres", ticket_no="T-20261215-0001")
    queued2 = _visit(name="Luis Paz", ticket_no="T-20261215-0002")
    service, store, _, _ = _service([current, queued1, queued2])
    store.current = current
    station = _station()

    outcome = await service.next_turn(
        area=AREA,
        station=station,
        actor_person_id="V999",
        actor_name="Fiscal Demo",
    )

    assert current.status == VisitStatus.ATENDIDO
    assert current.closed_at is not None
    assert queued1.status == VisitStatus.EN_ATENCION
    assert queued2.status == VisitStatus.ESPERA

    response = outcome.response
    assert response.closed_visit_id == current.id
    assert response.closed_status == "atendido"
    assert response.called is not None
    assert response.called.ticket_no == "T-20261215-0001"
    assert response.called.label == "Ana T."
    assert response.called.station_name == "Módulo 2"
    assert response.called.officer_name == "Fiscal Demo"
    assert response.waiting_count == 1

    assert store.locked == 1
    assert len(store.calls) == 1
    assert store.calls[0].is_recall is False


@pytest.mark.asyncio
async def test_next_turn_sin_actual_solo_llama() -> None:
    queued = _visit(name="Ana Torres")
    service, store, _, _ = _service([queued])
    outcome = await service.next_turn(
        area=AREA, station=_station(), actor_person_id="V999", actor_name=None
    )
    assert outcome.response.closed_visit_id is None
    assert outcome.response.called is not None
    assert outcome.response.called.visit_id == queued.id


@pytest.mark.asyncio
async def test_next_turn_cola_vacia_cierra_sin_llamar() -> None:
    current = _visit(VisitStatus.EN_ATENCION, name="Luis Mora", reason="Pago")
    service, store, _, _ = _service([current])
    store.current = current
    outcome = await service.next_turn(
        area=AREA, station=_station(), actor_person_id="V999", actor_name=None
    )
    assert current.status == VisitStatus.ATENDIDO
    assert outcome.response.called is None
    assert outcome.response.waiting_count == 0
    assert store.calls == []


@pytest.mark.asyncio
async def test_next_turn_intake_requerido_si_falta_nombre_o_motivo() -> None:
    current = _visit(VisitStatus.EN_ATENCION, name=None, reason=None)
    service, store, _, _ = _service([current, _visit()])
    store.current = current
    with pytest.raises(TurnIntakeRequired) as exc_info:
        await service.next_turn(
            area=AREA, station=_station(), actor_person_id="V999", actor_name=None
        )
    assert exc_info.value.code == "intake_required"
    assert exc_info.value.visit.id == current.id
    assert exc_info.value.missing_name
    assert exc_info.value.missing_reason
    assert exc_info.value.contributor_name is None
    # No se cerró ni se llamó nada.
    assert current.status == VisitStatus.EN_ATENCION
    assert store.calls == []


@pytest.mark.asyncio
async def test_next_turn_area_sin_turnos_rechaza() -> None:
    service, store, _ , _ = _service(
        [_visit()], config=AreaTurnConfig(area_id=3, enabled=False)
    )
    with pytest.raises(TurnFlowError):
        await service.next_turn(
            area=AREA, station=_station(), actor_person_id="V999", actor_name=None
        )
    assert store.locked == 0


@pytest.mark.asyncio
async def test_next_turn_no_llama_visitas_de_otra_area() -> None:
    other = _visit(department=OTHER_AREA_NAME)
    service, store, _, _ = _service([other])
    outcome = await service.next_turn(
        area=AREA, station=_station(), actor_person_id="V999", actor_name=None
    )
    assert outcome.response.called is None
    assert other.status == VisitStatus.ESPERA


# ---------------------------------------------------------------------------
# recall / officer_state
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_recall_repite_turno_en_atencion() -> None:
    current = _visit(VisitStatus.EN_ATENCION, name="Luis Mora")
    service, store, _, _ = _service([current])
    store.current = current
    display = await service.recall(
        area=AREA,
        station=_station(),
        actor_person_id="V999",
        actor_name="Fiscal Demo",
    )
    assert display.is_recall is True
    assert display.label == "Luis M."
    assert store.calls[-1].is_recall is True


@pytest.mark.asyncio
async def test_recall_sin_turno_actual_ni_llamados_previos_falla() -> None:
    service, _, _, _ = _service([])
    with pytest.raises(TurnFlowError):
        await service.recall(
            area=AREA, station=_station(), actor_person_id="V999", actor_name=None
        )


@pytest.mark.asyncio
async def test_recall_tras_cerrar_repite_al_ultimo_llamado_por_ese_fiscal() -> None:
    """Volver a llamar: sin turno en atención, cae al último que el propio
    fiscal llamó (aunque la visita ya esté cerrada) y lo re-anuncia."""
    closed = _visit(VisitStatus.ATENDIDO, name="Ana Torres")
    service, store, _, _ = _service([closed])
    now = datetime.now(UTC).replace(tzinfo=None)
    await store.record_call(
        visit_id=closed.id,
        area_id=3,
        station_id=7,
        called_by_person_id="V999",
        called_at=now - timedelta(minutes=5),
    )
    store.current = None  # la atención ya se cerró

    display = await service.recall(
        area=AREA, station=_station(), actor_person_id="V999", actor_name=None
    )

    assert display.visit_id == closed.id
    assert display.is_recall is True
    assert display.label == "Ana T."
    assert closed.status == VisitStatus.ATENDIDO  # el anuncio no reabre la visita
    assert store.calls[-1].is_recall is True


@pytest.mark.asyncio
async def test_recall_no_toma_el_ultimo_llamado_de_otro_fiscal() -> None:
    """El fallback es del propio fiscal: no se apropia del último llamado
    de otro funcionario del área."""
    other_call = _visit(VisitStatus.ATENDIDO, name="Luis Paz")
    service, store, _, _ = _service([other_call])
    await store.record_call(
        visit_id=other_call.id,
        area_id=3,
        station_id=7,
        called_by_person_id="V777",
        called_at=datetime.now(UTC).replace(tzinfo=None),
    )
    with pytest.raises(TurnFlowError):
        await service.recall(
            area=AREA, station=_station(), actor_person_id="V999", actor_name=None
        )


@pytest.mark.asyncio
async def test_officer_state_sin_usuario_o_sin_puesto() -> None:
    service, _, _, _ = _service([])
    assert (await service.officer_state(
        officer_user_id=None, person_id="V999", user_area=AREA
    )).enabled is False
    assert (await service.officer_state(
        officer_user_id=uuid4(), person_id="V999", user_area=AREA
    )).enabled is False


@pytest.mark.asyncio
async def test_officer_state_con_puesto_devuelve_cola_y_actual() -> None:
    current = _visit(VisitStatus.EN_ATENCION)
    waiting = _visit()
    service, store, _, _ = _service([current, waiting])
    store.current = current
    officer = uuid4()
    store.add_station(_station(officer))
    state = await service.officer_state(
        officer_user_id=officer, person_id="V999", user_area=AREA
    )
    assert state.enabled is True
    assert state.station is not None and state.station.name == "Módulo 2"
    assert state.waiting_count == 1
    assert state.current is not None and state.current.visit_id == current.id


# ---------------------------------------------------------------------------
# display público
# ---------------------------------------------------------------------------


class _DisplayStore(InMemoryTurnStore):
    """Store que sí devuelve llamados para build_display."""

    def __init__(self, config, visits_by_id: dict[UUID, Visit]) -> None:
        super().__init__(config=config)
        self._visits = visits_by_id

    async def latest_calls_by_station(self, area_id: int):
        latest: dict[int, TurnCall] = {}
        for call in self.calls:
            if call.area_id != area_id:
                continue
            if call.station_id not in latest or call.called_at > latest[call.station_id].called_at:
                latest[call.station_id] = call
        return [(call, self._visits[call.visit_id]) for call in latest.values()]

    async def recent_calls(
        self,
        area_id: int,
        *,
        limit: int = 6,
        since: datetime | None = None,
    ):
        calls = sorted(
            (
                c
                for c in self.calls
                if c.area_id == area_id and (since is None or c.called_at >= since)
            ),
            key=lambda c: c.called_at,
            reverse=True,
        )[:limit]
        return [(call, self._visits[call.visit_id]) for call in calls]


@pytest.mark.asyncio
async def test_build_display_sanitiza_y_filtra() -> None:
    en_atencion = _visit(VisitStatus.EN_ATENCION, name="Juan Pérez")
    closed = _visit(VisitStatus.ATENDIDO, name="Ana Torres")
    derived = _visit(
        VisitStatus.EN_ATENCION, name="Luis Paz", department=OTHER_AREA_NAME
    )
    waiting1 = _visit(name="Pedro Ruíz")
    waiting2 = _visit(name=None, ticket_no="T-20261215-0007")

    all_visits = {v.id: v for v in [en_atencion, closed, derived, waiting1, waiting2]}
    config = AreaTurnConfig(area_id=3, enabled=True)
    visit_repo = InMemoryVisitRepository()
    contributor_repo = FakeContributorRepository()
    for visit in all_visits.values():
        visit_repo.add(visit)
        contributor_repo.register(visit.contributor)
    visit_service = VisitService(
        contributor_repo=contributor_repo,
        fiscal_repo=FakeFiscalRepository(),
        visit_repo=visit_repo,
        audit_repo=FakeAuditRepository(),
    )
    store = _DisplayStore(config, all_visits)
    station = _station()
    store.add_station(station)

    now = datetime.now(UTC).replace(tzinfo=None)
    for visit in (en_atencion, closed, derived):
        await store.record_call(
            visit_id=visit.id,
            area_id=3,
            station_id=station.id or 0,
            called_by_person_id="V999",
            called_at=now,
        )

    service = TurnService(store=store, visit_service=visit_service)
    display = await service.build_display(
        area=AREA, stations=[station], officer_resolver=None
    )

    # Solo el llamado cuya visita sigue en_atencion en esta área.
    assert [c.visit_id for c in display.current_calls] == [en_atencion.id]
    assert display.current_calls[0].label == "Juan P."
    assert display.current_calls[0].station_name == "Módulo 2"

    # Espera: nombre abreviado, y ticket si no hay nombre.
    assert [w.label for w in display.waiting] == ["Pedro R.", "T-20261215-0007"]
    assert display.waiting_count == 2

    # El snapshot nunca expone cédula ni RIF.
    import json

    from fastapi.encoders import jsonable_encoder

    payload = json.dumps(jsonable_encoder(display))
    assert "V12345678" not in payload
    assert "cedula" not in payload
    assert "rif" not in payload


@pytest.mark.asyncio
async def test_build_display_recent_solo_hoy_y_sin_duplicados() -> None:
    """"Últimos llamados": solo llamados del día en curso (hora Venezuela) y
    una sola fila por visita aunque se haya re-llamado."""
    called = _visit(VisitStatus.ATENDIDO, name="Ana Torres")
    yesterday = _visit(VisitStatus.ATENDIDO, name="Luis Paz")

    all_visits = {v.id: v for v in [called, yesterday]}
    config = AreaTurnConfig(area_id=3, enabled=True)
    visit_repo = InMemoryVisitRepository()
    contributor_repo = FakeContributorRepository()
    for visit in all_visits.values():
        visit_repo.add(visit)
        contributor_repo.register(visit.contributor)
    visit_service = VisitService(
        contributor_repo=contributor_repo,
        fiscal_repo=FakeFiscalRepository(),
        visit_repo=visit_repo,
        audit_repo=FakeAuditRepository(),
    )
    store = _DisplayStore(config, all_visits)
    station = _station()
    store.add_station(station)

    now = datetime.now(UTC).replace(tzinfo=None)
    # Llamado original + re-llamado de la misma persona (dos filas de TurnCall).
    await store.record_call(
        visit_id=called.id,
        area_id=3,
        station_id=station.id or 0,
        called_by_person_id="V999",
        called_at=now - timedelta(minutes=5),
    )
    await store.record_call(
        visit_id=called.id,
        area_id=3,
        station_id=station.id or 0,
        called_by_person_id="V999",
        called_at=now - timedelta(minutes=1),
        is_recall=True,
    )
    # Llamado de ayer: la pantalla no lo arrastra al día siguiente.
    await store.record_call(
        visit_id=yesterday.id,
        area_id=3,
        station_id=station.id or 0,
        called_by_person_id="V888",
        called_at=now - timedelta(days=1),
    )

    service = TurnService(store=store, visit_service=visit_service)
    display = await service.build_display(
        area=AREA, stations=[station], officer_resolver=None
    )

    assert [item.visit_id for item in display.recent] == [called.id]


# ---------------------------------------------------------------------------
# acceso público por QR (ensure_turn_access / my_turn)
# ---------------------------------------------------------------------------


async def _resolve_area(name: str) -> Area | None:
    return AREA if name == AREA.name else None


def _today_visit(**kwargs: Any) -> Visit:
    """Visita cuya fecha es hoy en Venezuela (no dispara `expired`)."""
    visit = _visit(**kwargs)
    visit.entry_date = datetime.now(VENEZUELA_TZ).date()
    return visit


async def test_ensure_turn_access_get_or_create() -> None:
    visit = _today_visit()
    service, store, *_ = _service([visit])

    access = await service.ensure_turn_access(visit)
    assert access.visit_id == visit.id
    assert len(access.token) >= 43  # token_urlsafe(32)

    again = await service.ensure_turn_access(visit)
    assert again.token == access.token  # get-or-create: el QR no cambia


async def test_ensure_turn_access_liberado_no_se_reemite() -> None:
    visit = _today_visit()
    service, store, *_ = _service([visit])

    access = await service.ensure_turn_access(visit)
    await store.revoke_turn_access(visit.id, datetime.now(UTC).replace(tzinfo=None))

    with pytest.raises(TurnAccessError) as excinfo:
        await service.ensure_turn_access(visit)
    assert excinfo.value.code == "access_revoked"
    assert excinfo.value.http_status == 409
    # El token viejo sigue existiendo (nadie lo re-emite).
    assert (await store.get_turn_access(access.token)) is not None


async def test_my_turn_espera_con_posicion() -> None:
    ahead = _today_visit(name="Pedro Rodriguez")
    mine = _today_visit(name="Maria Perez")
    service, store, *_ = _service([ahead, mine])

    access = await service.ensure_turn_access(mine)
    state = await service.my_turn(access.token, area_resolver=_resolve_area)

    assert state.state == TURN_HOLDER_WAITING
    assert state.ticket_no == mine.ticket_no
    assert state.area_id == AREA.id
    assert state.position == 1  # hay una persona antes
    assert state.waiting_count == 2


async def test_my_turn_en_atencion_muestra_puesto() -> None:
    visit = _today_visit(status=VisitStatus.EN_ATENCION, name="Ana Diaz")
    service, store, *_ = _service([visit])
    station = store.add_station(_station())
    now = datetime.now(UTC).replace(tzinfo=None)
    await store.record_call(
        visit_id=visit.id,
        area_id=3,
        station_id=station.id or 0,
        called_by_person_id="V999",
        called_at=now,
    )

    access = await service.ensure_turn_access(visit)
    state = await service.my_turn(access.token, area_resolver=_resolve_area)

    assert state.state == TURN_HOLDER_IN_SERVICE
    assert state.station_name == "Módulo 2"
    assert state.called_at is not None


async def test_my_turn_liberado_responde_410() -> None:
    visit = _today_visit()
    service, store, *_ = _service([visit])
    access = await service.ensure_turn_access(visit)
    await store.revoke_turn_access(visit.id, datetime.now(UTC).replace(tzinfo=None))

    with pytest.raises(TurnAccessError) as excinfo:
        await service.my_turn(access.token, area_resolver=_resolve_area)
    assert excinfo.value.code == TURN_ACCESS_RELEASED
    assert excinfo.value.http_status == 410


async def test_my_turn_expirado_otro_dia_responde_410() -> None:
    visit = _visit()
    visit.entry_date = datetime.now(VENEZUELA_TZ).date() - timedelta(days=1)
    service, store, *_ = _service([visit])
    access = await service.ensure_turn_access(visit)

    with pytest.raises(TurnAccessError) as excinfo:
        await service.my_turn(access.token, area_resolver=_resolve_area)
    assert excinfo.value.code == TURN_ACCESS_EXPIRED
    assert excinfo.value.http_status == 410


async def test_my_turn_sin_token_responde_404() -> None:
    service, *_ = _service([_today_visit()])

    with pytest.raises(TurnAccessError) as excinfo:
        await service.my_turn("no-existe", area_resolver=_resolve_area)
    assert excinfo.value.code == "not_found"
    assert excinfo.value.http_status == 404


async def test_my_turn_no_expone_datos_personales() -> None:
    import json

    from fastapi.encoders import jsonable_encoder

    visit = _today_visit(name="Pedro Rodriguez")
    service, store, *_ = _service([visit])
    access = await service.ensure_turn_access(visit)
    state = await service.my_turn(access.token, area_resolver=_resolve_area)

    payload = json.dumps(jsonable_encoder(state))
    assert "V12345678" not in payload
    assert "Pedro" not in payload
    assert "cedula" not in payload
    assert "rif" not in payload
    assert "Consulta" not in payload  # motivo
