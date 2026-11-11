"""
CRUD de áreas y adscripciones funcionario → área.
Última mod: 2026-11-11 | Changes: F1 — áreas y user_areas (tablas nuevas, sin ALTER).
"""

from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from src.models.area import Area, AreaUpdate, UserArea
from src.models.user import User


async def list_areas(session: AsyncSession, *, include_inactive: bool = False) -> list[Area]:
    statement = select(Area).order_by(Area.name.asc())
    if not include_inactive:
        statement = statement.where(Area.active.is_(True))
    result = await session.execute(statement)
    return list(result.scalars().all())


async def get_area_by_id(session: AsyncSession, area_id: int) -> Optional[Area]:
    result = await session.execute(select(Area).where(Area.id == area_id))
    return result.scalar_one_or_none()


async def get_area_by_name(session: AsyncSession, name: str) -> Optional[Area]:
    """Búsqueda por nombre sin distinguir mayúsculas (el admin puede tipear distinto)."""
    result = await session.execute(
        select(Area).where(func.lower(Area.name) == name.strip().lower())
    )
    return result.scalar_one_or_none()


async def create_area(session: AsyncSession, name: str, description: str | None) -> Area:
    area = Area(name=name, description=description)
    session.add(area)
    await session.commit()
    await session.refresh(area)
    return area


async def update_area(session: AsyncSession, area_id: int, data: AreaUpdate) -> Optional[Area]:
    area = await get_area_by_id(session, area_id)
    if not area:
        return None
    payload = data.model_dump(exclude_unset=True)
    for field, value in payload.items():
        setattr(area, field, value)
    area.updated_at = datetime.utcnow()
    session.add(area)
    await session.commit()
    await session.refresh(area)
    return area


async def deactivate_area(session: AsyncSession, area_id: int) -> Optional[Area]:
    """Borrado lógico: desactivar. Las visitas históricas conservan el nombre."""
    return await update_area(session, area_id, AreaUpdate(active=False))


async def get_user_area(session: AsyncSession, user_id: UUID) -> Optional[Area]:
    """Área adscrita de un usuario (o None)."""
    statement = (
        select(Area).join(UserArea, UserArea.area_id == Area.id).where(UserArea.user_id == user_id)
    )
    result = await session.execute(statement)
    return result.scalar_one_or_none()


async def get_user_area_by_person_id(session: AsyncSession, person_id: str) -> Optional[Area]:
    result = await session.execute(
        select(User).where(func.lower(User.person_id) == person_id.strip().lower())
    )
    user = result.scalar_one_or_none()
    if user is None:
        return None
    return await get_user_area(session, user.id)


async def assign_user_area(session: AsyncSession, user_id: UUID, area_id: int) -> Optional[Area]:
    """Adscribe (o re-adscribe) un usuario a un área. Devuelve el Area."""
    user = await session.get(User, user_id)
    if user is None:
        return None
    area = await get_area_by_id(session, area_id)
    if area is None or not area.active:
        return None

    existing = (
        await session.execute(select(UserArea).where(UserArea.user_id == user_id))
    ).scalar_one_or_none()
    try:
        if existing is None:
            session.add(UserArea(user_id=user_id, area_id=area_id))
        else:
            existing.area_id = area_id
            existing.updated_at = datetime.utcnow()
            session.add(existing)
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise
    await session.refresh(area)
    return area


async def unassign_user_area(session: AsyncSession, user_id: UUID) -> bool:
    existing = (
        await session.execute(select(UserArea).where(UserArea.user_id == user_id))
    ).scalar_one_or_none()
    if existing is None:
        return False
    await session.delete(existing)
    await session.commit()
    return True


async def list_user_assignments(session: AsyncSession) -> list[dict]:
    """Todos los usuarios con su área adscrita (para el panel admin)."""
    statement = (
        select(User, Area.id, Area.name)
        .outerjoin(UserArea, UserArea.user_id == User.id)
        .outerjoin(Area, UserArea.area_id == Area.id)
        .order_by(User.full_name.asc())
    )
    rows = (await session.execute(statement)).all()
    return [
        {
            "user_id": user.id,
            "person_id": user.person_id,
            "full_name": user.full_name,
            "role": user.role,
            "is_active": user.is_active,
            "area_id": area_id,
            "area_name": area_name,
        }
        for user, area_id, area_name in rows
    ]
