from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from src.models.turn import AreaTurnConfig, TurnCall, TurnStation, VisitTurnAccess
from src.models.visit import Visit


class TurnRepository(Protocol):
    """Persistencia del módulo de turnos por área."""

    # -- configuración -----------------------------------------------------
    async def get_config(self, area_id: int) -> AreaTurnConfig | None:
        """Config de turnos del área (None = nunca configurada)."""

    async def set_config(self, area_id: int, enabled: bool) -> AreaTurnConfig:
        """Crea/actualiza el flag del área."""

    async def list_configs(self) -> list[AreaTurnConfig]:
        """Todas las configs (panel admin)."""

    # -- puestos -------------------------------------------------------------
    async def list_stations(
        self, area_id: int, *, include_inactive: bool = False
    ) -> list[TurnStation]:
        """Puestos del área."""

    async def get_station(self, station_id: int) -> TurnStation | None:
        """Puesto por id."""

    async def get_station_by_officer(self, user_id: UUID) -> TurnStation | None:
        """Puesto asignado al funcionario (activo o no)."""

    async def create_station(self, area_id: int, data: dict[str, Any]) -> TurnStation:
        """Crea un puesto."""

    async def update_station(self, station_id: int, data: dict[str, Any]) -> TurnStation | None:
        """Actualiza campos de un puesto."""

    # -- llamados -----------------------------------------------------------
    async def record_call(
        self,
        *,
        visit_id: UUID,
        area_id: int,
        station_id: int,
        called_by_person_id: str,
        called_at: datetime,
        is_recall: bool = False,
    ) -> TurnCall:
        """Inserta un llamado (misma transacción que la visita: solo flush)."""

    async def latest_calls_by_station(self, area_id: int) -> list[tuple[TurnCall, Visit]]:
        """Último llamado de cada puesto del área, con la visita."""

    async def recent_calls(
        self, area_id: int, *, limit: int = 6, since: datetime | None = None
    ) -> list[tuple[TurnCall, Visit]]:
        """Últimos N llamados del área (más reciente primero), con la visita.

        `since` acota a los llamados a partir de esa marca temporal (p. ej.
        el inicio del día local: la pantalla no arrastra llamados de ayer).
        """

    async def last_call_by_officer(
        self, area_id: int, person_id: str
    ) -> tuple[TurnCall, Visit] | None:
        """Último llamado hecho por ese funcionario en el área, con la visita.

        Sirve al 'volver a llamar' cuando ya no hay turno en atención: se
        re-anuncia el último que ese mismo fiscal llamó (aunque esté cerrada).
        """

    # -- operación -----------------------------------------------------------
    async def current_visit_for_officer(
        self, *, person_id: str, department: str
    ) -> Visit | None:
        """Visita que el funcionario tiene en atención en el área.

        Fuente: el pasaje abierto que registra quién llamó (called_by_person_id).
        Respaldo: el último TurnCall suyo cuya visita siga en atención.
        """

    async def lock_area_queue(self, area_id: int) -> None:
        """Serializa 'siguiente' por área (pg_advisory_xact_lock)."""

    # -- acceso público (QR) ------------------------------------------------
    async def get_turn_access(self, token: str) -> VisitTurnAccess | None:
        """Enlace de turno por token secreto (None = no existe)."""

    async def get_turn_access_by_visit(self, visit_id: UUID) -> VisitTurnAccess | None:
        """Enlace de turno ya emitido para la visita (get-or-create)."""

    async def create_turn_access(self, visit_id: UUID, token: str) -> VisitTurnAccess:
        """Crea el enlace secreto de la visita (solo flush)."""

    async def revoke_turn_access(self, visit_id: UUID, at: datetime) -> bool:
        """Libera el enlace al retirarse. Idempotente: True si revocó uno."""

    async def latest_call_for_visit(self, visit_id: UUID) -> TurnCall | None:
        """Último llamado de la visita (puesto que la atiende / atendió)."""
