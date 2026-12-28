"""
Migra el catálogo viejo de roles al nuevo (F5 — acceso por roles).

Viejo → nuevo:

    gate    → portero
    officer → fiscal
    manager → coordinador
    user    → fiscal
    admin   → admin (sin cambio)

Validación: si aparece un rol que no está en ninguno de los dos catálogos,
la migración NO escribe nada y lista los usuarios afectados. El catálogo
nuevo se valida además contra `src/core/roles.VALID_ROLES`.

Uso:
    uv run python scripts/migrate_roles.py --dry-run   # solo informa
    uv run python scripts/migrate_roles.py             # aplica
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlmodel import select

from src.core.database import get_session
from src.core.roles import ROLE_ADMIN, ROLE_COORDINADOR, ROLE_FISCAL, ROLE_PORTERO, VALID_ROLES
from src.models.user import User

LEGACY_ROLE_MAP: dict[str, str] = {
    "gate": ROLE_PORTERO,
    "officer": ROLE_FISCAL,
    "manager": ROLE_COORDINADOR,
    "user": ROLE_FISCAL,
    ROLE_ADMIN: ROLE_ADMIN,
}


def _is_known(role: str) -> bool:
    return role in LEGACY_ROLE_MAP or role in VALID_ROLES


async def migrate(dry_run: bool) -> int:
    async with get_session() as session:
        users = list((await session.execute(select(User))).scalars().all())

        unknown = [u for u in users if not _is_known(u.role)]
        if unknown:
            print("ROLES DESCONOCIDOS: no se aplica nada.")
            for user in unknown:
                print(f"  - {user.person_id} ({user.full_name}): role={user.role!r}")
            return 1

        pending = [u for u in users if u.role in LEGACY_ROLE_MAP and u.role != LEGACY_ROLE_MAP[u.role]]
        unchanged = len(users) - len(pending)

        if not pending:
            print(f"Nada que migrar: {len(users)} usuarios ya usan el catálogo nuevo.")
            return 0

        print(f"Usuarios a migrar: {len(pending)} (sin cambio: {unchanged})")
        counts: dict[str, int] = {}
        for user in pending:
            new_role = LEGACY_ROLE_MAP[user.role]
            counts[f"{user.role} → {new_role}"] = counts.get(f"{user.role} → {new_role}", 0) + 1
            if not dry_run:
                user.role = new_role
                session.add(user)
        for move, count in sorted(counts.items()):
            print(f"  {move}: {count}")

        if dry_run:
            print("DRY-RUN: no se escribió nada.")
            await session.rollback()
        else:
            await session.commit()
            print("Migración aplicada.")
    return 0


def main() -> int:
    dry_run = "--dry-run" in sys.argv
    return asyncio.run(migrate(dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
