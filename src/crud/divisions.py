"""
CRUD de divisiones, sus coordinaciones y su jefe.
Última mod: 2026-12-28 | Changes: F5 — tablas nuevas (divisions,
division_areas, user_divisions), sin ALTER sobre las tablas existentes.

Reglas de negocio:
 - una coordinación pertenece a una sola división (uq_division_areas_area_id);
 - un usuario dirige una sola división (uq_user_divisions_user_id);
 - el jefe debe tener el rol `jefe_division` (lo valida la API).
"""
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from src.models.area import Area, UserArea
from src.models.division import (
    Division,
    DivisionArea,
    DivisionPublic,
    DivisionScopeArea,
    DivisionScopeItem,
    DivisionUpdate,
    UserDivision,
)
from src.models.user import User


async def list_divisions(session: AsyncSession, *, include_inactive: bool = False) -> list[Division]:
    statement = select(Division).order_by(Division.name.asc())
    if not include_inactive:
        statement = statement.where(Division.active.is_(True))
    result = await session.execute(statement)
    return list(result.scalars().all())


async def get_division_by_id(session: AsyncSession, division_id: int) -> Division | None:
    result = await session.execute(select(Division).where(Division.id == division_id))
    return result.scalar_one_or_none()


async def get_division_by_name(session: AsyncSession, name: str) -> Division | None:
    """Búsqueda por nombre sin distinguir mayúsculas (mismo criterio que áreas)."""
    from sqlalchemy import func

    result = await session.execute(
        select(Division).where(func.lower(Division.name) == name.strip().lower())
    )
    return result.scalar_one_or_none()


async def create_division(
    session: AsyncSession, name: str, description: str | None
) -> Division:
    division = Division(name=name, description=description)
    session.add(division)
    await session.commit()
    await session.refresh(division)
    return division


async def update_division(
    session: AsyncSession, division_id: int, data: DivisionUpdate
) -> Division | None:
    division = await get_division_by_id(session, division_id)
    if not division:
        return None
    payload = data.model_dump(exclude_unset=True)
    for field, value in payload.items():
        setattr(division, field, value)
    division.updated_at = datetime.utcnow()
    session.add(division)
    await session.commit()
    await session.refresh(division)
    return division


async def deactivate_division(session: AsyncSession, division_id: int) -> Division | None:
    """Borrado lógico: las visitas y adscripciones históricas se conservan."""
    return await update_division(session, division_id, DivisionUpdate(active=False))


# ---------------------------------------------------------------------------
# Detalle (coordinaciones + jefe) para la API
# ---------------------------------------------------------------------------


async def list_division_details(
    session: AsyncSession, *, include_inactive: bool = False
) -> list[DivisionPublic]:
    divisions = await list_divisions(session, include_inactive=include_inactive)
    if not divisions:
        return []
    ids = [d.id for d in divisions if d.id is not None]

    area_rows = (
        await session.execute(
            select(DivisionArea, Area)
            .join(Area, Area.id == DivisionArea.area_id)
            .where(DivisionArea.division_id.in_(ids))
            .order_by(Area.name.asc())
        )
    ).all()
    head_rows = (
        await session.execute(
            select(UserDivision, User)
            .join(User, User.id == UserDivision.user_id)
            .where(UserDivision.division_id.in_(ids))
        )
    ).all()

    areas_by_division: dict[int, list[tuple[int, str]]] = {}
    for division_area, area in area_rows:
        areas_by_division.setdefault(division_area.division_id, []).append(
            (area.id, area.name)
        )
    heads_by_division: dict[int, tuple[UUID, str]] = {}
    for user_division, user in head_rows:
        heads_by_division[user_division.division_id] = (user.id, user.full_name)

    return [
        DivisionPublic(
            id=division.id,
            name=division.name,
            description=division.description,
            active=division.active,
            area_ids=[a[0] for a in areas_by_division.get(division.id, [])],
            area_names=[a[1] for a in areas_by_division.get(division.id, [])],
            head_user_id=heads_by_division.get(division.id, (None, None))[0],
            head_name=heads_by_division.get(division.id, (None, None))[1],
            created_at=division.created_at,
        )
        for division in divisions
    ]


async def get_division_detail(
    session: AsyncSession, division_id: int
) -> DivisionPublic | None:
    for item in await list_division_details(session, include_inactive=True):
        if item.id == division_id:
            return item
    return None


# ---------------------------------------------------------------------------
# Coordinaciones de la división
# ---------------------------------------------------------------------------


async def get_division_area_ids(session: AsyncSession, division_id: int) -> list[int]:
    result = await session.execute(
        select(DivisionArea.area_id).where(DivisionArea.division_id == division_id)
    )
    return [int(area_id) for area_id in result.scalars().all()]


async def set_division_areas(
    session: AsyncSession, division_id: int, area_ids: list[int]
) -> list[int]:
    """Reemplaza las coordinaciones de la división.

    Una coordinación en otra división se mueve aquí (la unicidad está en
    `area_id`): reasignar es más útil que rechazar.
    """
    wanted = list(dict.fromkeys(area_ids))
    existing = list(
        (
            await session.execute(
                select(DivisionArea).where(DivisionArea.division_id == division_id)
            )
        ).scalars().all()
    )
    for row in existing:
        await session.delete(row)

    if wanted:
        misplaced = list(
            (
                await session.execute(
                    select(DivisionArea).where(DivisionArea.area_id.in_(wanted))
                )
            ).scalars().all()
        )
        for row in misplaced:
            await session.delete(row)
        for area_id in wanted:
            session.add(DivisionArea(division_id=division_id, area_id=area_id))

    await session.commit()
    return wanted


async def get_areas_by_ids(
    session: AsyncSession, area_ids: list[int]
) -> list[Area]:
    if not area_ids:
        return []
    result = await session.execute(select(Area).where(Area.id.in_(area_ids)))
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Jefe de división
# ---------------------------------------------------------------------------


async def set_division_head(
    session: AsyncSession, division_id: int, user_id: UUID | None
) -> bool:
    """Designa (o quita con None) al jefe. Un usuario dirige una sola división."""
    current = list(
        (
            await session.execute(
                select(UserDivision).where(UserDivision.division_id == division_id)
            )
        ).scalars().all()
    )
    for row in current:
        await session.delete(row)

    if user_id is not None:
        # Si ya dirigía otra división, se mueve (uq_user_divisions_user_id).
        elsewhere = list(
            (
                await session.execute(
                    select(UserDivision).where(UserDivision.user_id == user_id)
                )
            ).scalars().all()
        )
        for row in elsewhere:
            await session.delete(row)
        session.add(UserDivision(user_id=user_id, division_id=division_id))

    await session.commit()
    return True


async def get_user_division(session: AsyncSession, user_id: UUID) -> Division | None:
    """División que dirige el usuario (o None)."""
    statement = (
        select(Division)
        .join(UserDivision, UserDivision.division_id == Division.id)
        .where(UserDivision.user_id == user_id)
    )
    result = await session.execute(statement)
    return result.scalar_one_or_none()


# ---------------------------------------------------------------------------
# Alcance por persona (jefe de división)
# ---------------------------------------------------------------------------


async def get_division_ids_by_person_id(
    session: AsyncSession, person_id: str
) -> list[int]:
    """Divisiones dirigidas por la cédula indicada."""
    statement = (
        select(UserDivision.division_id)
        .join(User, User.id == UserDivision.user_id)
        .where(User.person_id == person_id.strip())
    )
    result = await session.execute(statement)
    return [int(division_id) for division_id in result.scalars().all()]


async def get_division_areas_by_person_id(
    session: AsyncSession, person_id: str
) -> list[Area]:
    """Coordinaciones de las divisiones que dirige la persona."""
    division_ids = await get_division_ids_by_person_id(session, person_id)
    if not division_ids:
        return []
    statement = (
        select(Area)
        .join(DivisionArea, DivisionArea.area_id == Area.id)
        .where(DivisionArea.division_id.in_(division_ids))
        .order_by(Area.name.asc())
    )
    result = await session.execute(statement)
    return list(result.scalars().all())


async def get_division_scope_by_person_id(
    session: AsyncSession, person_id: str
) -> list[DivisionScopeItem]:
    """Divisiones que dirige la persona, con sus coordinaciones y personas."""
    division_ids = await get_division_ids_by_person_id(session, person_id)
    if not division_ids:
        return []

    divisions = list(
        (
            await session.execute(
                select(Division)
                .where(Division.id.in_(division_ids))
                .order_by(Division.name.asc())
            )
        ).scalars().all()
    )
    if not divisions:
        return []
    area_rows = (
        await session.execute(
            select(DivisionArea, Area)
            .join(Area, Area.id == DivisionArea.area_id)
            .where(DivisionArea.division_id.in_(division_ids))
            .order_by(Area.name.asc())
        )
    ).all()
    users_by_area = await _users_by_area(
        session, [area.id for _, area in area_rows]
    )

    items: list[DivisionScopeItem] = []
    for division in divisions:
        areas = [
            DivisionScopeArea(
                area_id=area.id,
                area_name=area.name,
                users=users_by_area.get(area.id, []),
            )
            for division_area, area in area_rows
            if division_area.division_id == division.id
        ]
        items.append(
            DivisionScopeItem(
                division_id=division.id,
                division_name=division.name,
                description=division.description,
                areas=areas,
            )
        )
    return items


async def _users_by_area(
    session: AsyncSession, area_ids: list[int]
) -> dict[int, list]:
    """Usuarios adscritos a cada área (agrupados por area_id)."""
    if not area_ids:
        return {}
    statement = (
        select(User, UserArea.area_id)
        .join(UserArea, UserArea.user_id == User.id)
        .where(UserArea.area_id.in_(area_ids))
        .order_by(User.full_name.asc())
    )
    rows = (await session.execute(statement)).all()
    grouped: dict[int, list] = {}
    for user, area_id in rows:
        grouped.setdefault(area_id, []).append(
            {
                "user_id": user.id,
                "person_id": user.person_id,
                "full_name": user.full_name,
                "role": user.role,
                "is_active": user.is_active,
                "area_id": area_id,
                "area_name": None,
            }
        )
    return grouped
