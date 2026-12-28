"""Chequeos de salud: liveness y readiness (Postgres)."""

from __future__ import annotations

import logging

from sqlalchemy import text

logger = logging.getLogger(__name__)


async def database_is_ready(engine) -> bool:
    """True si Postgres responde `SELECT 1`; cualquier fallo es False."""
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - cualquier fallo de BD es 503
        logger.warning("Health ready falló: %s", exc)
        return False
    return True
