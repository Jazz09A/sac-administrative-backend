"""Broadcast en proceso del canal público de pantallas de turnos.

Mismo patrón que `visit_ws_manager` (un solo worker de uvicorn), pero sin
autenticación: las pantallas son lectura y viven en la LAN. El payload que
sale por aquí es siempre sanitizado (ticket + nombre abreviado + puesto).
Última mod: 2026-12-15 | Changes: turnos — canal público por área.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder

HEARTBEAT_SECONDS = 25
# Las pantallas (TV) y los teléfonos de los portadores comparten el canal
# del área: el tope es por conexiones vivas, no por TV.
MAX_CONNECTIONS_PER_AREA = 120


@dataclass
class DisplayScope:
    """Qué pantalla ve una conexión pública."""

    area_id: int
    area_name: str


class TurnWebSocketManager:
    """Conexiones de pantallas por área + difusión de llamados y refrescos."""

    def __init__(self) -> None:
        self._scopes: dict[WebSocket, DisplayScope] = {}
        self._heartbeats: dict[WebSocket, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket, scope: DisplayScope) -> bool:
        """Acepta la conexión; rechaza (False) si el área está saturada."""
        async with self._lock:
            same_area = sum(1 for s in self._scopes.values() if s.area_id == scope.area_id)
            if same_area >= MAX_CONNECTIONS_PER_AREA:
                return False
            await websocket.accept()
            self._scopes[websocket] = scope
        self._heartbeats[websocket] = asyncio.create_task(self._heartbeat_loop(websocket))
        return True

    async def disconnect(self, websocket: WebSocket) -> None:
        task = self._heartbeats.pop(websocket, None)
        if task is not None:
            task.cancel()
        async with self._lock:
            self._scopes.pop(websocket, None)

    async def _heartbeat_loop(self, websocket: WebSocket) -> None:
        try:
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                await websocket.send_json(
                    {"type": "heartbeat", "occurred_at": datetime.now(UTC).isoformat()}
                )
        except asyncio.CancelledError:
            return
        except Exception:
            return

    async def _send(self, targets: list[WebSocket], message: dict[str, Any]) -> None:
        stale: list[WebSocket] = []
        for connection in targets:
            try:
                await connection.send_json(message)
            except Exception:
                stale.append(connection)
        if stale:
            async with self._lock:
                for connection in stale:
                    self._scopes.pop(connection, None)

    async def publish_called(self, area_id: int, payload: Any) -> None:
        """`turn.called`: la pantalla anuncia el turno (sonido + resalte)."""
        message = {
            "type": "turn.called",
            "occurred_at": datetime.now(UTC).isoformat(),
            "payload": jsonable_encoder(payload),
        }
        async with self._lock:
            targets = [
                connection
                for connection, scope in self._scopes.items()
                if scope.area_id == area_id
            ]
        await self._send(targets, message)

    async def publish_refresh(self, area_name: str | None) -> None:
        """`turn.refresh`: la cola cambió; la pantalla refetchea su snapshot.

        Va por nombre de área: los eventos de visitas solo conocen el
        `department` (texto), no el id.
        """
        if not area_name:
            return
        needle = area_name.strip().lower()
        message = {
            "type": "turn.refresh",
            "occurred_at": datetime.now(UTC).isoformat(),
        }
        async with self._lock:
            targets = [
                connection
                for connection, scope in self._scopes.items()
                if scope.area_name.strip().lower() == needle
            ]
        await self._send(targets, message)


turn_ws_manager = TurnWebSocketManager()
