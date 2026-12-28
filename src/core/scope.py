"""
Alcance de datos por rol para reportes (F5 — acceso por roles).

Última mod: 2026-12-28 | Changes: rol gerente (ve todo, solo lectura global).

El frontend oculta lo que no corresponde, pero el backend manda: aquí se
traduce el rol del JWT en el conjunto de coordinaciones (y persona) que el
endpoint puede devolver. Fail-closed: sin adscripción no hay datos, y el
rol portero no consulta reportes.
"""
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.roles import (
    ROLE_ADMIN,
    ROLE_COORDINADOR,
    ROLE_FISCAL,
    ROLE_GERENTE,
    ROLE_JEFE_DIVISION,
    ROLE_PORTERO,
)
from src.crud.areas import get_user_area_by_person_id
from src.crud.divisions import get_division_areas_by_person_id


@dataclass(frozen=True)
class ReportScope:
    """Qué puede ver un rol en los reportes.

    - `departments is None` → sin límite (admin);
    - `departments == ()` → sin adscripción: no ve nada (fail-closed);
    - `person_id` → además, solo su propia persona (fiscal).
    """

    departments: tuple[str, ...] | None = None
    person_id: str | None = None

    @property
    def unrestricted(self) -> bool:
        return self.departments is None

    def allows_department(self, name: str | None) -> bool:
        """True si el departamento (o el vacío) cabe en el alcance."""
        if self.unrestricted:
            return True
        return (name or "").strip() in self.departments

    def filter_items(self, items: list, attribute: str = "department") -> list:
        """Filtra ítems de reporte que traen `department` (o similar)."""
        if self.unrestricted:
            return items
        return [item for item in items if self.allows_department(getattr(item, attribute, None))]


async def resolve_report_scope(db: AsyncSession, current_user) -> ReportScope:
    """Alcance del usuario para los endpoints de reportes.

    Lanza 403 para el rol portero (la tablet no consulta reportes) y para
    cualquier rol fuera del catálogo vigente.
    """
    role = current_user.role

    if role in (ROLE_ADMIN, ROLE_GERENTE):
        return ReportScope()

    if role == ROLE_PORTERO:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="El rol portero no accede a reportes",
        )

    if role in (ROLE_FISCAL, ROLE_COORDINADOR):
        area = await get_user_area_by_person_id(db, current_user.person_id)
        departments = (area.name,) if area is not None else ()
        return ReportScope(
            departments=departments,
            person_id=current_user.person_id if role == ROLE_FISCAL else None,
        )

    if role == ROLE_JEFE_DIVISION:
        areas = await get_division_areas_by_person_id(db, current_user.person_id)
        return ReportScope(departments=tuple(area.name for area in areas))

    # Rol fuera de catálogo (token viejo sin migrar): sin alcance.
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Rol no autorizado",
    )
