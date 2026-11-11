import asyncio
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.realtime.visit_ws_manager import ConnectionScope, VisitWebSocketManager


class FakeWebSocket:
    def __init__(self, *, fail_on_send: bool = False) -> None:
        self.fail_on_send = fail_on_send
        self.accepted = False
        self.messages: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, message: dict[str, Any]) -> None:
        if self.fail_on_send:
            raise RuntimeError("simulated websocket send failure")
        self.messages.append(message)


@pytest.mark.asyncio
async def test_visit_ws_manager_publish_delivers_event_payload() -> None:
    manager = VisitWebSocketManager()
    websocket = FakeWebSocket()
    payload = {"id": "49a5f2a5-889f-4739-bf38-b295d2df07ef", "status": "espera"}

    await manager.connect(websocket)  # type: ignore[arg-type]
    await manager.publish("visit.created", payload)
    await manager.disconnect(websocket)  # type: ignore[arg-type]

    assert websocket.accepted is True
    assert len(websocket.messages) == 1

    event = websocket.messages[0]
    assert event["type"] == "visit.created"
    assert event["payload"] == payload
    # Verifica formato ISO UTC sin fijar fecha/hora exacta.
    assert isinstance(event["occurred_at"], str)
    datetime.fromisoformat(event["occurred_at"].replace("Z", "+00:00"))


@pytest.mark.asyncio
async def test_visit_ws_manager_removes_stale_connections() -> None:
    manager = VisitWebSocketManager()
    healthy_websocket = FakeWebSocket()
    failing_websocket = FakeWebSocket(fail_on_send=True)

    await manager.connect(healthy_websocket)  # type: ignore[arg-type]
    await manager.connect(failing_websocket)  # type: ignore[arg-type]

    await manager.publish("visit.updated", {"id": "abc"})
    await manager.publish("visit.updated", {"id": "def"})

    # El websocket fallido se elimina tras el primer publish.
    assert len(healthy_websocket.messages) == 2
    assert healthy_websocket.messages[0]["payload"] == {"id": "abc"}
    assert healthy_websocket.messages[1]["payload"] == {"id": "def"}


# ---------------------------------------------------------------------------
# Scopes por área (F3.5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scope_de_area_recibe_solo_su_area() -> None:
    manager = VisitWebSocketManager()
    finanzas = FakeWebSocket()
    legal = FakeWebSocket()
    overview = FakeWebSocket()

    await manager.connect(
        finanzas, ConnectionScope(person_id="V10000001", department="Finanzas")
    )  # type: ignore[arg-type]
    await manager.connect(
        legal, ConnectionScope(person_id="V10000002", department="Legal")
    )  # type: ignore[arg-type]
    await manager.connect(overview, ConnectionScope(person_id="V10000003"))  # type: ignore[arg-type]

    await manager.publish("visit.transitioned", {"visit_id": "abc", "department": "Finanzas"})
    await manager.disconnect(finanzas)  # type: ignore[arg-type]
    await manager.disconnect(legal)  # type: ignore[arg-type]
    await manager.disconnect(overview)  # type: ignore[arg-type]

    # Solo el área destinataria + el overview reciben el evento.
    assert len(finanzas.messages) == 1
    assert legal.messages == []
    assert len(overview.messages) == 1


@pytest.mark.asyncio
async def test_scope_de_area_es_insensible_a_mayusculas() -> None:
    manager = VisitWebSocketManager()
    connection = FakeWebSocket()
    await manager.connect(
        connection, ConnectionScope(person_id="V10000001", department="Finanzas")
    )  # type: ignore[arg-type]

    await manager.publish("visit.updated", {"department": "FINANZAS", "id": "abc"})
    await manager.disconnect(connection)  # type: ignore[arg-type]

    assert len(connection.messages) == 1


@pytest.mark.asyncio
async def test_evento_sin_area_llega_al_scope_de_area() -> None:
    """Un evento sin department (p. ej. visit.deleted) no se filtra."""
    manager = VisitWebSocketManager()
    connection = FakeWebSocket()
    await manager.connect(
        connection, ConnectionScope(person_id="V10000001", department="Finanzas")
    )  # type: ignore[arg-type]

    await manager.publish("visit.deleted", {"id": "abc"})
    await manager.disconnect(connection)  # type: ignore[arg-type]

    assert len(connection.messages) == 1


@pytest.mark.asyncio
async def test_scope_sin_area_recibe_eventos_sin_department() -> None:
    """Un scope sin adscripción (overview) recibe todo, incluso sin department."""
    manager = VisitWebSocketManager()
    connection = FakeWebSocket()
    await manager.connect(
        connection, ConnectionScope(person_id="V10000001", department=None)
    )  # type: ignore[arg-type]

    await manager.publish("visit.created", {"id": "abc"})
    await manager.disconnect(connection)  # type: ignore[arg-type]

    assert len(connection.messages) == 1


# ---------------------------------------------------------------------------
# Heartbeat (F3.5)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_heartbeat_envia_keepalive_y_se_cancela_al_desconectar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.realtime import visit_ws_manager as ws_module

    monkeypatch.setattr(ws_module, "HEARTBEAT_SECONDS", 0.01)

    manager = VisitWebSocketManager()
    connection = FakeWebSocket()
    await manager.connect(connection)  # type: ignore[arg-type]

    await asyncio.sleep(0.05)
    heartbeats = [m for m in connection.messages if m["type"] == "heartbeat"]
    assert heartbeats, "el loop de heartbeat debe emitir keepalives"
    datetime.fromisoformat(heartbeats[0]["occurred_at"])

    await manager.disconnect(connection)  # type: ignore[arg-type]
    # Tras disconnect el task está cancelado: no quedan mensajes colgando.
    assert connection not in manager._heartbeats  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_heartbeat_muere_en_silencio_si_la_conexion_falla(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.realtime import visit_ws_manager as ws_module

    monkeypatch.setattr(ws_module, "HEARTBEAT_SECONDS", 0.01)

    manager = VisitWebSocketManager()
    connection = FakeWebSocket(fail_on_send=True)
    await manager.connect(connection)  # type: ignore[arg-type]

    await asyncio.sleep(0.05)
    # La excepción se traga: el publish posterior es quien limpia lo stale.
    await manager.publish("visit.updated", {"id": "abc"})
    assert connection not in manager._scopes  # type: ignore[attr-defined]

    await manager.disconnect(connection)  # type: ignore[arg-type]
