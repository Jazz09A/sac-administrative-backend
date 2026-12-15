from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from src.models.visit_passage import VisitHandoff


class VisitHandoffRepository(Protocol):
    async def record(self, data: dict[str, Any]) -> VisitHandoff:
        """Persiste una derivación inmutable."""

    async def list_in_range(
        self,
        *,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        department: str | None = None,
    ) -> list[dict[str, Any]]:
        """Derivaciones del rango (origen o destino = área si se filtra)."""

    async def list_by_visit(self, visit_id: UUID) -> list[VisitHandoff]:
        """Derivaciones de una visita, cronológicas."""
