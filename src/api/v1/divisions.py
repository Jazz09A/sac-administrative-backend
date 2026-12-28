"""
API Divisions: jerarquía división → coordinación → fiscales (F5).
Última mod: 2026-12-28 | Changes: tablas nuevas, sin ALTER.

 - CRUD de divisiones: solo admin;
 - `GET /divisions/mine`: el jefe de división ve SUS divisiones, sus
   coordinaciones y las personas a su mando (alimenta el modo lectura de
   `/admin/areas` en la consola).
"""
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.roles import ROLE_ADMIN, ROLE_JEFE_DIVISION
from src.core.security import CurrentUser, get_current_user, require_admin
from src.crud import divisions as divisions_crud
from src.crud.users import get_user_by_id
from src.models.division import (
    DivisionAreasIn,
    DivisionCreate,
    DivisionHeadIn,
    DivisionPublic,
    DivisionScopeItem,
    DivisionUpdate,
)

router = APIRouter()
DbSession = Annotated[AsyncSession, Depends(get_db)]


def _map_integrity_error(exc: IntegrityError) -> HTTPException:
    origin = exc.orig if exc.orig is not None else exc
    message = str(origin).lower()
    if "uq_divisions_name" in message or "divisions.name" in message:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe una división con ese nombre",
        )
    if "uq_division_areas_area_id" in message:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="La coordinación ya pertenece a otra división",
        )
    if "uq_user_divisions_user_id" in message:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ese usuario ya dirige otra división",
        )
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Conflicto al guardar la división",
    )


# ---------------------------------------------------------------------------
# Alcance del jefe de división
# ---------------------------------------------------------------------------


@router.get("/mine", response_model=list[DivisionScopeItem])
async def list_my_divisions(
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> list[DivisionScopeItem]:
    """Divisiones que dirige el usuario, con coordinaciones y personas.

    Solo el jefe de división (el admin también puede consultarlo).
    """
    if current_user.role not in (ROLE_JEFE_DIVISION, ROLE_ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Se requiere el rol jefe de división",
        )
    try:
        return await divisions_crud.get_division_scope_by_person_id(
            db, current_user.person_id
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503, detail="Base de datos no disponible"
        ) from exc


# ---------------------------------------------------------------------------
# CRUD (admin)
# ---------------------------------------------------------------------------


@router.get("", response_model=list[DivisionPublic])
async def list_divisions(
    db: DbSession,
    _: object = Depends(require_admin),
) -> list[DivisionPublic]:
    try:
        return await divisions_crud.list_division_details(db)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc


@router.post("", response_model=DivisionPublic, status_code=status.HTTP_201_CREATED)
async def create_division(
    body: DivisionCreate,
    db: DbSession,
    _: object = Depends(require_admin),
) -> DivisionPublic:
    try:
        existing = await divisions_crud.get_division_by_name(db, body.name)
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ya existe una división con ese nombre",
            )
        division = await divisions_crud.create_division(db, body.name, body.description)
        detail = await divisions_crud.get_division_detail(db, division.id)
    except HTTPException:
        raise
    except IntegrityError as exc:
        raise _map_integrity_error(exc) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if detail is None:
        raise HTTPException(status_code=503, detail="No se pudo leer la división creada")
    return detail


@router.get("/{division_id}", response_model=DivisionPublic)
async def read_division(
    division_id: int,
    db: DbSession,
    _: object = Depends(require_admin),
) -> DivisionPublic:
    try:
        detail = await divisions_crud.get_division_detail(db, division_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="División no encontrada")
    return detail


@router.patch("/{division_id}", response_model=DivisionPublic)
async def update_division(
    division_id: int,
    body: DivisionUpdate,
    db: DbSession,
    _: object = Depends(require_admin),
) -> DivisionPublic:
    try:
        if body.name is not None:
            existing = await divisions_crud.get_division_by_name(db, body.name)
            if existing is not None and existing.id != division_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ya existe una división con ese nombre",
                )
        updated = await divisions_crud.update_division(db, division_id, body)
        if updated is None:
            raise HTTPException(status_code=404, detail="División no encontrada")
        detail = await divisions_crud.get_division_detail(db, division_id)
    except HTTPException:
        raise
    except IntegrityError as exc:
        raise _map_integrity_error(exc) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="División no encontrada")
    return detail


@router.delete("/{division_id}", response_model=DivisionPublic)
async def deactivate_division(
    division_id: int,
    db: DbSession,
    _: object = Depends(require_admin),
) -> DivisionPublic:
    """Borrado lógico: desactiva la división (las adscripciones se conservan)."""
    try:
        division = await divisions_crud.deactivate_division(db, division_id)
        if division is None:
            raise HTTPException(status_code=404, detail="División no encontrada")
        detail = await divisions_crud.get_division_detail(db, division_id)
    except HTTPException:
        raise
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="División no encontrada")
    return detail


# ---------------------------------------------------------------------------
# Coordinaciones y jefe de la división
# ---------------------------------------------------------------------------


@router.put("/{division_id}/areas", response_model=DivisionPublic)
async def set_division_areas(
    division_id: int,
    body: DivisionAreasIn,
    db: DbSession,
    _: object = Depends(require_admin),
) -> DivisionPublic:
    """Reemplaza las coordinaciones de la división.

    Una coordinación que ya estaba en otra división se mueve (una
    coordinación pertenece a una sola división).
    """
    try:
        division = await divisions_crud.get_division_by_id(db, division_id)
        if division is None:
            raise HTTPException(status_code=404, detail="División no encontrada")

        areas = await divisions_crud.get_areas_by_ids(db, body.area_ids)
        found_ids = {area.id for area in areas}
        missing = [area_id for area_id in body.area_ids if area_id not in found_ids]
        if missing:
            raise HTTPException(
                status_code=422,
                detail=f"Coordinaciones no encontradas: {', '.join(map(str, missing))}",
            )
        inactive = [area.name for area in areas if not area.active]
        if inactive:
            raise HTTPException(
                status_code=422,
                detail=f"Coordinaciones inactivas: {', '.join(inactive)}",
            )

        await divisions_crud.set_division_areas(db, division_id, body.area_ids)
        detail = await divisions_crud.get_division_detail(db, division_id)
    except HTTPException:
        raise
    except IntegrityError as exc:
        raise _map_integrity_error(exc) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="División no encontrada")
    return detail


@router.put("/{division_id}/head", response_model=DivisionPublic)
async def set_division_head(
    division_id: int,
    body: DivisionHeadIn,
    db: DbSession,
    _: object = Depends(require_admin),
) -> DivisionPublic:
    """Designa (o quita con `user_id: null`) al jefe de la división.

    Valida rol: solo un usuario con `jefe_division` puede dirigirla.
    """
    try:
        division = await divisions_crud.get_division_by_id(db, division_id)
        if division is None:
            raise HTTPException(status_code=404, detail="División no encontrada")

        if body.user_id is not None:
            user = await get_user_by_id(db, body.user_id)
            if user is None:
                raise HTTPException(status_code=404, detail="Usuario no encontrado")
            if user.role != ROLE_JEFE_DIVISION:
                raise HTTPException(
                    status_code=422,
                    detail="El jefe de división debe tener el rol 'jefe_division'",
                )
            if not user.is_active:
                raise HTTPException(status_code=422, detail="El usuario está inactivo")

        await divisions_crud.set_division_head(db, division_id, body.user_id)
        detail = await divisions_crud.get_division_detail(db, division_id)
    except HTTPException:
        raise
    except IntegrityError as exc:
        raise _map_integrity_error(exc) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="División no encontrada")
    return detail
