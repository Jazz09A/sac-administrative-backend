"""
Broadcast en proceso de eventos de visitas, con scopes por área.

Opción A: un solo worker de uvicorn (broadcast vive en la memoria del
proceso). La interfaz `Broadcaster` está lista para migrar a LISTEN/NOTIFY
de Postgres si se despliegan varios workers.
Última mod: 2026-11-11 | Changes: F3.5 — scopes, heartbeat, filtrado por área.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder

HEARTBEAT_SECONDS = 25


@dataclass
class ConnectionScope:
    """Qué puede ver una conexión WS.

    - `department=None` (admin/manager sin adscripción) → overview: todo.
    - `department="Finanzas"` → solo eventos del área Finanzas.
    """

    person_id: str
    department: str | None = None


class Broadcaster(Protocol):
    """Interfaz del broadcaster: sustituible por LISTEN/NOTIFY."""

    async def connect(self, websocket: WebSocket, scope: ConnectionScope) -> None: ...

    async def disconnect(self, websocket: WebSocket) -> None: ...

    async def publish(self, event_type: str, payload: Any) -> None: ...


def _same_department(a: str | None, b: str | None) -> bool:
    return (a or "").strip().lower() == (b or "").strip().lower()


class VisitWebSocketManager:
    """Maneja las conexiones WS del tablero y difunde eventos con scopes."""

    def __init__(self) -> None:
        self._scopes: dict[WebSocket, ConnectionScope] = {}
        self._heartbeats: dict[WebSocket, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket, scope: ConnectionScope | None = None) -> None:
        await websocket.accept()
        async with self._lock:
            self._scopes[websocket] = scope or ConnectionScope(person_id="")
        self._heartbeats[websocket] = asyncio.create_task(self._heartbeat_loop(websocket))

    async def disconnect(self, websocket: WebSocket) -> None:
        task = self._heartbeats.pop(websocket, None)
        if task is not None:
            task.cancel()
        async with self._lock:
            self._scopes.pop(websocket, None)

    async def _heartbeat_loop(self, websocket: WebSocket) -> None:
        """Mantiene viva la conexión tras proxies/túneles que cortan en idle."""
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                await websocket.send_json(
                    {"type": "heartbeat", "occurred_at": datetime.now(UTC).isoformat()}
                )
        except asyncio.CancelledError:
            return
        except Exception:
            # Conexión muerta: disconnect() la limpiará al propagarse el recv.
            return

    async def publish(self, event_type: str, payload: Any) -> None:
        message = {
            "type": event_type,
            "occurred_at": datetime.now(UTC).isoformat(),
            "payload": jsonable_encoder(payload),
        }
        encoded = jsonable_encoder(payload)
        payload_department = encoded.get("department") if isinstance(encoded, dict) else None

        async with self._lock:
            targets = list(self._scopes.items())

        stale: list[WebSocket] = []
        for connection, scope in targets:
            # Scope por área: un funcionario adscrito solo recibe su área;
            # overview (sin adscripción) recibe todo.
            if (
                scope.department is not None
                and payload_department is not None
                and not _same_department(scope.department, payload_department)
            ):
                continue
            try:
                await connection.send_json(message)
            except Exception:
                stale.append(connection)

        if stale:
            async with self._lock:
                for connection in stale:
                    self._scopes.pop(connection, None)


visit_ws_manager = VisitWebSocketManager()
