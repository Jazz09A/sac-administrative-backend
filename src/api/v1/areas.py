"""
API Areas: catálogo de departamentos (admin) y adscripción de funcionarios.
Última mod: 2026-12-28 | Changes: `GET /assignments` con visibilidad por
jerarquía (gerente todo, jefe sus coordinaciones, coordinador su área).
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.roles import ROLE_ADMIN, ROLE_COORDINADOR, ROLE_GERENTE, ROLE_JEFE_DIVISION
from src.core.security import CurrentUser, get_current_user, require_admin, require_operator
from src.crud import divisions as divisions_crud
from src.crud import areas as areas_crud
from src.models.area import (
    AreaCreate,
    AreaPublic,
    AreaUpdate,
    UserAreaIn,
    UserAssignmentPublic,
)

router = APIRouter()
DbSession = Annotated[AsyncSession, Depends(get_db)]


def _map_integrity_error(exc: IntegrityError) -> HTTPException:
    origin = exc.orig if exc.orig is not None else exc
    message = str(origin).lower()
    if "uq_user_areas_user_id" in message or "user_id" in message:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El usuario ya tiene un área adscrita; use PATCH para cambiarla",
        )
    if "areas.name" in message or "ix_areas_name" in message or "name" in message:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ya existe un área con ese nombre",
        )
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail="Conflicto al guardar el área",
    )


@router.get("", response_model=list[AreaPublic])
async def list_areas(
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    include_inactive: bool = Query(default=False, description="Solo admin/gerente"),
) -> list[AreaPublic]:
    """Catálogo de áreas. Los operadores solo ven las activas; el admin y el
    gerente pueden pedir todas."""
    if include_inactive and current_user.role not in (ROLE_ADMIN, ROLE_GERENTE):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Se requieren privilegios de administrador",
        )
    try:
        rows = await areas_crud.list_areas(db, include_inactive=include_inactive)
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503, detail="Base de datos no disponible para listar áreas"
        ) from exc
    return [AreaPublic.model_validate(area) for area in rows]


@router.post("", response_model=AreaPublic, status_code=status.HTTP_201_CREATED)
async def create_area(
    body: AreaCreate,
    db: DbSession,
    _: object = Depends(require_admin),
) -> AreaPublic:
    try:
        existing = await areas_crud.get_area_by_name(db, body.name)
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Ya existe un área con ese nombre",
            )
        area = await areas_crud.create_area(db, body.name, body.description)
    except HTTPException:
        raise
    except IntegrityError as exc:
        raise _map_integrity_error(exc) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    return AreaPublic.model_validate(area)


@router.patch("/{area_id}", response_model=AreaPublic)
async def update_area(
    area_id: int,
    body: AreaUpdate,
    db: DbSession,
    _: object = Depends(require_admin),
) -> AreaPublic:
    try:
        if body.name is not None:
            existing = await areas_crud.get_area_by_name(db, body.name)
            if existing is not None and existing.id != area_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Ya existe un área con ese nombre",
                )
        area = await areas_crud.update_area(db, area_id, body)
    except HTTPException:
        raise
    except IntegrityError as exc:
        raise _map_integrity_error(exc) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if not area:
        raise HTTPException(status_code=404, detail="Área no encontrada")
    return AreaPublic.model_validate(area)


@router.delete("/{area_id}", status_code=status.HTTP_200_OK, response_model=AreaPublic)
async def deactivate_area(
    area_id: int,
    db: DbSession,
    _: object = Depends(require_admin),
) -> AreaPublic:
    """Borrado lógico: desactiva el área; las visitas históricas conservan el nombre."""
    try:
        area = await areas_crud.deactivate_area(db, area_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if not area:
        raise HTTPException(status_code=404, detail="Área no encontrada")
    return AreaPublic.model_validate(area)


@router.get("/assignments", response_model=list[UserAssignmentPublic])
async def list_assignments(
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> list[UserAssignmentPublic]:
    """Usuarios con su área adscrita, filtrados por jerarquía (lectura).

    El admin y el gerente ven todos; el jefe de división solo la gente de
    las coordinaciones de sus divisiones; el coordinador solo la de su
    coordinación. Fiscal y portero no consultan el personal (403). La
    escritura (`PUT/DELETE`) sigue siendo solo admin.
    """
    role = current_user.role
    if role in (ROLE_ADMIN, ROLE_GERENTE):
        allowed_area_ids: set[int] | None = None
    elif role == ROLE_JEFE_DIVISION:
        division_areas = await divisions_crud.get_division_areas_by_person_id(
            db, current_user.person_id
        )
        allowed_area_ids = {
            area.id for area in division_areas if area.id is not None
        }
    elif role == ROLE_COORDINADOR:
        area = await areas_crud.get_user_area_by_person_id(
            db, current_user.person_id
        )
        allowed_area_ids = (
            {area.id} if area is not None and area.id is not None else set()
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Se requiere el rol coordinador o superior",
        )
    try:
        rows = await areas_crud.list_user_assignments(db)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if allowed_area_ids is not None:
        rows = [row for row in rows if row["area_id"] in allowed_area_ids]
    return [UserAssignmentPublic.model_validate(row) for row in rows]


@router.get("/assignments/{user_id}", response_model=UserAssignmentPublic)
async def get_assignment(
    user_id: UUID,
    db: DbSession,
    _: object = Depends(require_operator),
) -> UserAssignmentPublic:
    """Área adscrita de un usuario. El operador la consulta para su propia consola."""
    try:
        rows = await areas_crud.list_user_assignments(db)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    for row in rows:
        if row["user_id"] == user_id:
            return UserAssignmentPublic.model_validate(row)
    raise HTTPException(status_code=404, detail="Usuario no encontrado")


@router.put("/assignments/{user_id}", response_model=UserAssignmentPublic)
async def assign_area(
    user_id: UUID,
    body: UserAreaIn,
    db: DbSession,
    _: object = Depends(require_admin),
) -> UserAssignmentPublic:
    """Adscribe (o re-adscribe) un funcionario a un área."""
    try:
        area = await areas_crud.assign_user_area(db, user_id, body.area_id)
    except IntegrityError as exc:
        raise _map_integrity_error(exc) from exc
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if area is None:
        raise HTTPException(
            status_code=404, detail="Usuario o área no encontrados (o área inactiva)"
        )
    rows = await areas_crud.list_user_assignments(db)
    for row in rows:
        if row["user_id"] == user_id:
            return UserAssignmentPublic.model_validate(row)
    raise HTTPException(status_code=404, detail="Usuario no encontrado")


@router.delete(
    "/assignments/{user_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None
)
async def unassign_area(
    user_id: UUID,
    db: DbSession,
    _: object = Depends(require_admin),
) -> None:
    """Quita la adscripción de un usuario."""
    try:
        removed = await areas_crud.unassign_user_area(db, user_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if not removed:
        raise HTTPException(status_code=404, detail="El usuario no tiene área adscrita")
