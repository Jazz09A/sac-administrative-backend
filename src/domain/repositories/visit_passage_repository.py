from __future__ import annotations

from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from src.models.visit import Visit
from src.models.visit_passage import VisitPassage


class VisitPassageRepository(Protocol):
    """Tramos operativos de una visita por área."""

    async def create(self, data: dict[str, Any]) -> VisitPassage:
        """Inserta un pasaje."""

    async def get_open(self, visit_id: UUID) -> VisitPassage | None:
        """Pasaje abierto (ended_at NULL) de la visita."""

    async def list_open_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitPassage]:
        """Pasajes abiertos de varias visitas, para enriquecer cola/tablero."""

    async def list_latest_by_visit_ids(
        self, visit_ids: list[UUID]
    ) -> list[VisitPassage]:
        """Último pasaje (mayor sequence) de cada visita."""

    async def update(self, passage_id: int, data: dict[str, Any]) -> VisitPassage | None:
        """Actualiza campos de un pasaje."""

    async def next_sequence(self, visit_id: UUID) -> int:
        """Siguiente número de tramo para la visita."""

    async def list_by_entry_range(
        self,
        *,
        entered_from: datetime | None = None,
        entered_to: datetime | None = None,
        department: str | None = None,
    ) -> list[tuple[VisitPassage, Visit]]:
        """Pasajes cuya llegada cae en el rango UTC, con su visita."""

    async def list_called_by_entry_range(
        self,
        *,
        entered_from: datetime | None = None,
        entered_to: datetime | None = None,
    ) -> list[tuple[VisitPassage, Visit]]:
        """Pasajes con llamada registrada, para el reporte por funcionario."""

    async def list_open_by_area(
        self, *, department: str | None = None
    ) -> list[tuple[VisitPassage, Visit]]:
        """Pasajes abiertos de visitas en atención (vista en vivo)."""

    async def list_by_entry_date(
        self, target_date: date
    ) -> list[tuple[VisitPassage, Visit]]:
        """Pasajes cuya llegada local cae en el día indicado."""

    async def list_all_for_visit(self, visit_id: UUID) -> list[VisitPassage]:
        """Todos los pasajes de una visita, cronológicos."""
