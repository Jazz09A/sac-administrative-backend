"""
Aplicación de migraciones Alembic desde el arranque de la app.

- Base nueva: aplica todas las revisiones (`alembic upgrade head`).
- Base existente creada antes de Alembic (tablas sin `alembic_version`):
  la marca como `0001_initial` y luego aplica las revisiones pendientes.
  Así los despliegues existentes no se rompen al actualizar.
"""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, inspect

logger = logging.getLogger(__name__)

BASELINE_REVISION = "0001_initial"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _alembic_config() -> Config:
    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    return cfg


def _upgrade_sync(connection: Connection) -> None:
    cfg = _alembic_config()
    cfg.attributes["connection"] = connection

    tables = set(inspect(connection).get_table_names())
    if "alembic_version" not in tables and "users" in tables:
        logger.info("Base existente sin control de versiones: marcando baseline %s", BASELINE_REVISION)
        command.stamp(cfg, BASELINE_REVISION)

    command.upgrade(cfg, "head")


async def run_migrations(engine) -> None:
    """Ejecuta las migraciones pendientes usando el engine async de la app."""
    async with engine.begin() as conn:
        await conn.run_sync(_upgrade_sync)
