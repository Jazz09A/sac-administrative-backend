"""
Catálogo de roles del sistema (acceso por roles en el frontend y el API).
Última mod: 2026-12-28 | Changes: rol gerente (ve todo, solo lectura) sobre
la jerarquía portero, fiscal, coordinador, jefe_division, admin. Los roles
viejos (gate/officer/manager/user) se migran con `scripts/migrate_roles.py`.

Un solo módulo sin dependencias: lo importan security (autorización),
models/user (validación de entrada) y los reportes (alcance de datos).
"""

ROLE_ADMIN = "admin"
ROLE_GERENTE = "gerente"
ROLE_JEFE_DIVISION = "jefe_division"
ROLE_COORDINADOR = "coordinador"
ROLE_FISCAL = "fiscal"
ROLE_PORTERO = "portero"

#: Roles válidos para `User.role` (y para cualquier `role` de un JWT).
VALID_ROLES = frozenset(
    {
        ROLE_ADMIN,
        ROLE_GERENTE,
        ROLE_JEFE_DIVISION,
        ROLE_COORDINADOR,
        ROLE_FISCAL,
        ROLE_PORTERO,
    }
)

#: Roles que pueden operar la consola (los usa require_operator).
OPERATOR_ROLES = VALID_ROLES

#: Etiqueta legible por rol (reportes y mensajes de error).
ROLE_LABELS: dict[str, str] = {
    ROLE_ADMIN: "Administrador",
    ROLE_GERENTE: "Gerente",
    ROLE_JEFE_DIVISION: "Jefe de división",
    ROLE_COORDINADOR: "Coordinador",
    ROLE_FISCAL: "Fiscal",
    ROLE_PORTERO: "Portero",
}

#: Roles con jerarquía de datos: ven solo lo de su ámbito.
SCOPED_ROLES = frozenset({ROLE_JEFE_DIVISION, ROLE_COORDINADOR, ROLE_FISCAL})


def is_valid_role(role: str | None) -> bool:
    """True si `role` pertenece al catálogo vigente."""
    return role in VALID_ROLES


def role_label(role: str | None) -> str:
    """Etiqueta legible; el rol desconocido se devuelve tal cual."""
    if role is None:
        return ""
    return ROLE_LABELS.get(role, role)
