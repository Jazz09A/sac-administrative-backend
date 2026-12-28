"""Configuración de Alembic para SAC (Postgres async + SQLModel).

Uso:
    uv run alembic upgrade head
    uv run alembic revision --autogenerate -m "descripción"

La URL se toma de `DATABASE_URL` (vía `src.core.config.get_settings()`), igual
que el resto de la app. En arranque, `init_db()` aplica las migraciones
pendientes automáticamente (ver `src/core/migrations.py`).
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig
from pathlib import Path
import sys

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config
from sqlmodel import SQLModel

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.config import get_settings  # noqa: E402

# Importar todos los modelos para registrar las tablas en SQLModel.metadata.
import src.models.area  # noqa: E402,F401
import src.models.contributor  # noqa: E402,F401
import src.models.division  # noqa: E402,F401
import src.models.face_template  # noqa: E402,F401
import src.models.fiscal  # noqa: E402,F401
import src.models.photo  # noqa: E402,F401
import src.models.turn  # noqa: E402,F401
import src.models.user  # noqa: E402,F401
import src.models.visit  # noqa: E402,F401
import src.models.visit_audit  # noqa: E402,F401
import src.models.visit_passage  # noqa: E402,F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = SQLModel.metadata


def _database_url() -> str:
    return get_settings().DATABASE_URL


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _database_url()
    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    # Conexión inyectada por `src/core/migrations.py` en el arranque de la app.
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_migrations(connection)
        return
    asyncio.run(_run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
