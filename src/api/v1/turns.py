"""
API Turnos: config por área y puestos (admin), 'siguiente'/'repetir'
(funcionario), pantalla pública solo-lectura y enlace QR por visita.
Última mod: 2026-12-17 | Changes: turnos — acceso público por QR.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.dev_preview import dev_preview_area
from src.core.security import CurrentUser, get_current_user, require_admin, require_operator
from src.crud import areas as areas_crud
from src.crud import users as users_crud
from src.infrastructure.postgres.turn_postgres_repository import PostgresTurnRepository
from src.models.turn import (
    AreaTurnConfigPublic,
    AreaTurnConfigUpdate,
    TurnAccessPublic,
    TurnCallDisplay,
    TurnDisplayPublic,
    TurnHolderPublic,
    TurnMeResponse,
    TurnNextIn,
    TurnNextResponse,
    TurnStationCreate,
    TurnStationPublic,
    TurnStationUpdate,
)
from src.models.user import User
from src.models.visit import Visit, VisitPublic, VisitStatus
from src.realtime.turn_ws_manager import turn_ws_manager
from src.realtime.visit_ws_manager import visit_ws_manager
from src.services.turn_service import (
    TurnAccessError,
    TurnFlowError,
    TurnIntakeRequired,
    TurnService,
)

from .visits import _resolve_actor, _safe_commit, _visit_names_update, _visit_service

router = APIRouter()
DbSession = Annotated[AsyncSession, Depends(get_db)]


def _turn_service(db: AsyncSession) -> TurnService:
    return TurnService(
        store=PostgresTurnRepository(db),
        visit_service=_visit_service(db, with_audit=True),
    )


def _store(db: AsyncSession) -> PostgresTurnRepository:
    return PostgresTurnRepository(db)


async def _get_area_or_404(db: AsyncSession, area_id: int):
    area = await areas_crud.get_area_by_id(db, area_id)
    if area is None:
        raise HTTPException(status_code=404, detail="Área no encontrada")
    return area


async def _get_officer_user(
    db: AsyncSession, current_user: CurrentUser
) -> tuple[User | None, str, str | None]:
    """Usuario del funcionario (para el puesto) + person_id/nombre."""
    try:
        user = await users_crud.get_user_by_person_id(db, current_user.person_id)
    except SQLAlchemyError:
        user = None
    person_id, full_name = await _resolve_actor(db, current_user)
    return user, person_id, full_name


async def _preview_area(db: AsyncSession, request: Request):
    """Coordinación elegida en la barra DEV, o `None`.

    Solo la devuelve en entornos locales y solo si el nombre existe y está
    activa; en cualquier otro caso el módulo de turnos se comporta igual
    que siempre.
    """
    name = dev_preview_area(request)
    if name is None:
        return None
    try:
        return await areas_crud.get_area_by_name(db, name)
    except SQLAlchemyError:
        return None


async def _resolve_station(
    db: AsyncSession, user: User | None, *, preview_area_id: int | None = None
):
    if user is None:
        return None
    station = await _store(db).get_station_by_officer(user.id)
    if station is None:
        return None
    # Vista previa DEV: en esa coordinación solo se opera si el funcionario
    # tiene puesto propio. Si no lo tiene, no hay controles (mismo 409 que
    # en producción cuando no hay puesto asignado).
    if preview_area_id is not None and station.area_id != preview_area_id:
        return None
    return station


def _map_turn_error(exc: TurnFlowError) -> HTTPException:
    if isinstance(exc, TurnIntakeRequired):
        visit = exc.visit
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": exc.code,
                "message": str(exc),
                "visit_id": str(visit.id),
                "ticket_no": visit.ticket_no,
                "missing_name": exc.missing_name,
                "missing_reason": exc.missing_reason,
                "contributor_name": exc.contributor_name,
            },
        )
    if exc.code == "call_conflict":
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _map_integrity_error(exc: IntegrityError) -> HTTPException:
    origin = exc.orig if exc.orig is not None else exc
    message = str(origin).lower()
    if "officer_user_id" in message:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El funcionario ya tiene un puesto asignado; libérelo primero",
        )
    if "uq_turn_stations_area_name" in message or "name" in message:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe un puesto con ese nombre en el área",
        )
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT, detail="Conflicto al guardar el puesto"
    )


async def _adscribe_officer(db: AsyncSession, officer_user_id: UUID, area_id: int) -> None:
    """Valida al funcionario y lo adscribe al área del puesto."""
    user = await users_crud.get_user_by_id(db, officer_user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=400, detail="El funcionario no existe o está inactivo")
    assigned = await areas_crud.assign_user_area(db, officer_user_id, area_id)
    if assigned is None:
        raise HTTPException(status_code=400, detail="No se pudo adscribir al funcionario al área")


async def _station_public(db: AsyncSession, station) -> TurnStationPublic:
    officer_name: str | None = None
    if station.officer_user_id is not None:
        try:
            user = await users_crud.get_user_by_id(db, station.officer_user_id)
            officer_name = user.full_name if user is not None else None
        except SQLAlchemyError:
            officer_name = None
    return TurnStationPublic(
        id=station.id or 0,
        area_id=station.area_id,
        name=station.name,
        officer_user_id=station.officer_user_id,
        officer_name=officer_name,
        show_officer_name=station.show_officer_name,
        active=station.active,
    )


def _visit_public(visit: Visit) -> VisitPublic:
    return VisitPublic.model_validate(visit, update=_visit_names_update(visit))


async def _publish_transition(
    visit: Visit, *, from_status: str, actor_person_id: str
) -> None:
    """Mantiene el tablero Kanban al día cuando 'siguiente' mueve visitas."""
    await visit_ws_manager.publish(
        "visit.transitioned",
        {
            "visit_id": str(visit.id),
            "from_status": from_status,
            "to_status": visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status),
            "department": visit.department,
            "actor_person_id": actor_person_id,
        },
    )
    await turn_ws_manager.publish_refresh(visit.department)


# ---------------------------------------------------------------------------
# Admin: activar turnos por área
# ---------------------------------------------------------------------------


@router.get("/config", response_model=list[AreaTurnConfigPublic])
async def list_turn_configs(
    db: DbSession,
    _: object = Depends(require_admin),
) -> list[AreaTurnConfigPublic]:
    """Config de turnos de todas las áreas configuradas (panel admin)."""
    rows = await _store(db).list_configs()
    return [AreaTurnConfigPublic(area_id=row.area_id, enabled=row.enabled) for row in rows]


@router.get("/areas/{area_id}/config", response_model=AreaTurnConfigPublic)
async def get_area_turn_config(
    area_id: int,
    db: DbSession,
    _: object = Depends(require_operator),
) -> AreaTurnConfigPublic:
    """Si el área usa turnos. Sin config = apagado."""
    await _get_area_or_404(db, area_id)
    config = await _store(db).get_config(area_id)
    return AreaTurnConfigPublic(
        area_id=area_id, enabled=bool(config and config.enabled)
    )


@router.put("/areas/{area_id}/config", response_model=AreaTurnConfigPublic)
async def set_area_turn_config(
    area_id: int,
    body: AreaTurnConfigUpdate,
    db: DbSession,
    _: object = Depends(require_admin),
) -> AreaTurnConfigPublic:
    """Activa/desactiva el sistema de turnos del área."""
    area = await _get_area_or_404(db, area_id)
    if body.enabled and not area.active:
        raise HTTPException(status_code=400, detail="El área está inactiva")
    config = await _store(db).set_config(area_id, body.enabled)
    await _safe_commit(db)
    return AreaTurnConfigPublic(area_id=area_id, enabled=config.enabled)


# ---------------------------------------------------------------------------
# Admin: puestos
# ---------------------------------------------------------------------------


@router.get("/areas/{area_id}/stations", response_model=list[TurnStationPublic])
async def list_area_stations(
    area_id: int,
    db: DbSession,
    include_inactive: bool = False,
    _: object = Depends(require_operator),
) -> list[TurnStationPublic]:
    """Puestos del área (los operadores solo ven activos por defecto)."""
    await _get_area_or_404(db, area_id)
    stations = await _store(db).list_stations(area_id, include_inactive=include_inactive)
    return [await _station_public(db, station) for station in stations]


@router.post(
    "/areas/{area_id}/stations",
    response_model=TurnStationPublic,
    status_code=status.HTTP_201_CREATED,
)
async def create_area_station(
    area_id: int,
    body: TurnStationCreate,
    db: DbSession,
    _: object = Depends(require_admin),
) -> TurnStationPublic:
    """Crea un puesto del área (nombre del módulo/fiscal; funcionario opcional)."""
    area = await _get_area_or_404(db, area_id)
    service = _turn_service(db)
    try:
        await service.ensure_enabled(area)
        if body.officer_user_id is not None:
            await _adscribe_officer(db, body.officer_user_id, area_id)
        station = await service.create_station(area, body)
        await _safe_commit(db)
    except TurnFlowError as exc:
        raise _map_turn_error(exc) from exc
    except IntegrityError as exc:
        await db.rollback()
        raise _map_integrity_error(exc) from exc
    return await _station_public(db, station)


@router.patch("/stations/{station_id}", response_model=TurnStationPublic)
async def update_area_station(
    station_id: int,
    body: TurnStationUpdate,
    db: DbSession,
    _: object = Depends(require_admin),
) -> TurnStationPublic:
    """Renombra, (re)asigna funcionario, activa/desactiva el puesto."""
    store = _store(db)
    station = await store.get_station(station_id)
    if station is None:
        raise HTTPException(status_code=404, detail="Puesto no encontrado")
    payload = body.model_dump(exclude_unset=True)
    try:
        if payload.get("officer_user_id") is not None:
            await _adscribe_officer(db, payload["officer_user_id"], station.area_id)
        station = await store.update_station(station_id, payload)
        assert station is not None
        await _safe_commit(db)
    except IntegrityError as exc:
        await db.rollback()
        raise _map_integrity_error(exc) from exc
    return await _station_public(db, station)


@router.delete("/stations/{station_id}", response_model=TurnStationPublic)
async def deactivate_area_station(
    station_id: int,
    db: DbSession,
    _: object = Depends(require_admin),
) -> TurnStationPublic:
    """Borrado lógico del puesto (desactivar)."""
    store = _store(db)
    station = await store.update_station(station_id, {"active": False})
    if station is None:
        raise HTTPException(status_code=404, detail="Puesto no encontrado")
    await _safe_commit(db)
    return await _station_public(db, station)


# ---------------------------------------------------------------------------
# Funcionario: siguiente / repetir
# ---------------------------------------------------------------------------


@router.get("/me", response_model=TurnMeResponse)
async def my_turn_state(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> TurnMeResponse:
    """Puesto, área, turno actual y espera del funcionario autenticado."""
    user, person_id, _ = await _get_officer_user(db, current_user)
    user_area = None
    try:
        user_area = await areas_crud.get_user_area_by_person_id(db, person_id)
    except SQLAlchemyError:
        user_area = None
    # Vista previa DEV: el puesto que se informa es el de esa coordinación.
    preview = await _preview_area(db, request)
    if preview is not None:
        user_area = preview
    service = _turn_service(db)
    return await service.officer_state(
        officer_user_id=user.id if user else None,
        person_id=person_id,
        user_area=user_area,
        preview_area_id=preview.id if preview is not None else None,
    )


@router.post("/next", response_model=TurnNextResponse)
async def call_next_turn(
    request: Request,
    db: DbSession,
    body: TurnNextIn | None = None,
    current_user: CurrentUser = Depends(get_current_user),
) -> TurnNextResponse:
    """Botón Siguiente: cierra la atención actual y llama al próximo en espera."""
    user, person_id, full_name = await _get_officer_user(db, current_user)
    preview = await _preview_area(db, request)
    station = await _resolve_station(
        db, user, preview_area_id=preview.id if preview is not None else None
    )
    if station is None or not station.active:
        raise HTTPException(
            status_code=409, detail="No tienes un puesto activo asignado en un área con turnos"
        )
    area = await _get_area_or_404(db, station.area_id)
    service = _turn_service(db)
    try:
        outcome = await service.next_turn(
            area=area,
            station=station,
            actor_person_id=person_id,
            actor_name=full_name,
            close_status=(body.close_status if body else VisitStatus.ATENDIDO.value),
        )
    except TurnFlowError as exc:
        raise _map_turn_error(exc) from exc

    await _safe_commit(db)

    if outcome.closed_visit is not None:
        await visit_ws_manager.publish("visit.closed", _visit_public(outcome.closed_visit))
        await _publish_transition(
            outcome.closed_visit,
            from_status="en_atencion",
            actor_person_id=person_id,
        )
    if outcome.called_visit is not None and outcome.response.called is not None:
        await visit_ws_manager.publish("visit.called", _visit_public(outcome.called_visit))
        await _publish_transition(
            outcome.called_visit,
            from_status="espera",
            actor_person_id=person_id,
        )
        await turn_ws_manager.publish_called(
            outcome.area_id, outcome.response.called
        )
    return outcome.response


@router.post("/recall", response_model=TurnCallDisplay)
async def recall_turn(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> TurnCallDisplay:
    """Re-anuncia el turno en atención del puesto (sin avanzar la cola)."""
    user, person_id, full_name = await _get_officer_user(db, current_user)
    preview = await _preview_area(db, request)
    station = await _resolve_station(
        db, user, preview_area_id=preview.id if preview is not None else None
    )
    if station is None or not station.active:
        raise HTTPException(
            status_code=409, detail="No tienes un puesto activo asignado en un área con turnos"
        )
    area = await _get_area_or_404(db, station.area_id)
    service = _turn_service(db)
    try:
        display = await service.recall(
            area=area,
            station=station,
            actor_person_id=person_id,
            actor_name=full_name,
        )
    except TurnFlowError as exc:
        raise _map_turn_error(exc) from exc
    await _safe_commit(db)
    await turn_ws_manager.publish_called(station.area_id, display)
    return display


# ---------------------------------------------------------------------------
# Público: pantalla del área (sin JWT, solo lectura, payload sanitizado)
# ---------------------------------------------------------------------------


async def build_area_display(db: AsyncSession, area_id: int) -> TurnDisplayPublic | None:
    """Snapshot sanitizado del área (comparte la lógica con el WS público).

    Devuelve None si el área no existe, está inactiva o no tiene turnos.
    """
    area = await areas_crud.get_area_by_id(db, area_id)
    if area is None or not area.active:
        return None
    store = _store(db)
    config = await store.get_config(area_id)
    if config is None or not config.enabled:
        return None

    async def _officer_name(user_id: UUID) -> str | None:
        try:
            user = await users_crud.get_user_by_id(db, user_id)
        except SQLAlchemyError:
            return None
        return user.full_name if user is not None else None

    stations = await store.list_stations(area_id)
    service = _turn_service(db)
    return await service.build_display(
        area=area, stations=stations, officer_resolver=_officer_name
    )


@router.get("/display/{area_id}", response_model=TurnDisplayPublic)
async def area_turn_display(area_id: int, db: DbSession) -> TurnDisplayPublic:
    """Snapshot de la pantalla pública del área.

    Sin JWT a propósito: la TV no tiene sesión. Solo expone ticket, nombre
    abreviado del contribuyente y puesto — nunca cédula, RIF ni motivo.
    """
    display = await build_area_display(db, area_id)
    if display is None:
        raise HTTPException(
            status_code=404, detail="Esta coordinación no tiene pantalla de turnos"
        )
    return display


# ---------------------------------------------------------------------------
# Taquilla + teléfono: enlace de turno por QR
# ---------------------------------------------------------------------------


@router.post("/visits/{visit_id}/access", response_model=TurnAccessPublic)
async def create_visit_turn_access(
    visit_id: UUID,
    db: DbSession,
    _: object = Depends(require_operator),
) -> TurnAccessPublic:
    """Token secreto de la visita para el QR (get-or-create).

    La taquilla lo pide al registrar el ingreso y muestra el QR; con ese
    enlace la persona ve su turno en el teléfono. Un enlace ya liberado no
    se re-emite (el número no se reutiliza).
    """
    service = _turn_service(db)
    visit = await service.visit_service.visit_repo.get(visit_id)
    if visit is None or visit.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    try:
        access = await service.ensure_turn_access(visit)
    except TurnAccessError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
    await _safe_commit(db)
    return TurnAccessPublic(
        visit_id=visit.id, ticket_no=visit.ticket_no, token=access.token
    )


@router.get("/public/{token}", response_model=TurnHolderPublic)
async def holder_turn_state(token: str, db: DbSession) -> TurnHolderPublic:
    """Estado del turno en el teléfono del portador (página pública).

    Sin JWT a propósito: el enlace llega por QR. Responde 410 `released`
    cuando la persona se retiró (número liberado) y 410 `expired` cuando el
    enlace es de un día anterior (el orden se reinicia cada día). Solo
    expone ticket, área, estado y posición en la cola.
    """

    async def _area_by_name(name: str):
        try:
            return await areas_crud.get_area_by_name(db, name)
        except SQLAlchemyError:
            return None

    service = _turn_service(db)
    try:
        return await service.my_turn(token, area_resolver=_area_by_name)
    except TurnAccessError as exc:
        raise HTTPException(
            status_code=exc.http_status,
            detail={"code": exc.code, "message": str(exc)},
        ) from exc
