"""Escritura de timestamps en UTC naive (columnas TIMESTAMP WITHOUT TIME ZONE).

El esquema guarda los timestamps como naive UTC: `created_at`/`updated_at` usan
`datetime.utcnow()` y las columnas son `timestamp without time zone`.

El dominio, en cambio, trabaja con datetimes *aware* en UTC
(`datetime.now(UTC)`, p. ej. `called_at`, `closed_at`, `exit_at`). asyncpg
rechaza un datetime con tz contra una columna naive:

    asyncpg.exceptions.DataError: invalid input for query argument $1:
    datetime.datetime(...) (can't subtract offset-naive and offset-aware datetimes)

Por eso toda columna datetime del ORM usa `UtcNaiveDateTime`: en el bind
convierte a UTC naive. El DDL generado sigue siendo
`timestamp without time zone`, o sea idéntico al esquema actual (no requiere
ALTER) y las lecturas no cambian (siguen siendo naive UTC).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import DateTime
from sqlalchemy.types import TypeDecorator


def to_naive_utc(value: datetime | None) -> datetime | None:
    """Normaliza a naive UTC. Un valor naive se asume UTC (convención del esquema)."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


class UtcNaiveDateTime(TypeDecorator):
    """DateTime que escribe UTC naive y lee instante UTC explícito."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> datetime | None:
        return to_naive_utc(value)

    def process_result_value(self, value: Any, dialect: Any) -> datetime | None:
        """La BD guarda UTC naive; la API lo expone con offset explícito.

        Un timestamp sin zona es ambiguo: el browser lo parsea como hora local
        (`Date.parse("2026-10-30T16:43:45")` -> 16:43 del navegador) y los
        cronómetros de la taquilla quedan corridos. Con UTC explícito el
        instante es el mismo para todos los clientes.
        """
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
