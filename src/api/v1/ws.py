"""
WS de visitas: conexión autenticada con scope por área + snapshot inicial.
Última mod: 2026-12-16 | Changes: scope por vista previa DEV (local).
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from src.core.config import Settings, get_settings
from src.core.database import AsyncSessionLocal
from src.core.dev_preview import dev_preview_area_from_query
from src.core.security import OPERATOR_ROLES, CurrentUser, get_current_user, verify_token
from src.crud.areas import get_user_area_by_person_id
from src.infrastructure.postgres.visit_postgres_repository import PostgresVisitRepository
from src.models.visit import BOARD_STATUSES, VisitStatus
from src.realtime.turn_ws_manager import DisplayScope, turn_ws_manager
from src.realtime.visit_ws_manager import ConnectionScope, visit_ws_manager

router = APIRouter()
CurrentOperator = Annotated[CurrentUser, Depends(get_current_user)]
AppSettings = Annotated[Settings, Depends(get_settings)]


class VisitWsTestNotificationIn(BaseModel):
    event_type: str = Field(default="visit.test")
    payload: dict[str, Any] = Field(default_factory=dict)


def _websocket_token(websocket: WebSocket) -> str:
    query_token = websocket.query_params.get("access_token")
    if query_token:
        return query_token
    authorization = websocket.headers.get("authorization") or ""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() == "bearer" and token:
        return token
    return ""


async def _board_snapshot(department: str | None) -> dict[str, Any]:
    """Conteos por estado del tablero (área del usuario o todo).

    Se abre una sesión efímera: el WS no navega con la sesión de un request.
    """
    try:
        async with AsyncSessionLocal() as session:
            visits = await PostgresVisitRepository(session).list_board(department=department)
        counts: dict[str, int] = {}
        for status in BOARD_STATUSES:
            counts[status.value] = 0
        for visit in visits:
            key = visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status)
            counts[key] = counts.get(key, 0) + 1
        return {
            "type": "board.snapshot",
            "department": department,
            "counts": counts,
            "total": len(visits),
        }
    except Exception:
        # El snapshot es un gesto de bienvenida: si falla la sesión (DB caída
        # en el arranque), la conexión sigue y el cliente re-fetch por HTTP.
        return {"type": "board.snapshot", "department": department, "counts": {}, "total": 0}


@router.websocket("/visits")
async def visits_dashboard_websocket(websocket: WebSocket) -> None:
    user = await verify_token(_websocket_token(websocket))
    if not user or user.role not in OPERATOR_ROLES:
        await websocket.close(code=4401)
        return

    # Scope: officer solo recibe su área adscrita; admin/manager, todo.
    # En local la barra DEV puede forzar otra coordinación: el navegador no
    # puede mandar headers en un WebSocket, así que llega por query param.
    department: str | None = dev_preview_area_from_query(websocket)
    if department is None:
        try:
            async with AsyncSessionLocal() as session:
                area = await get_user_area_by_person_id(session, user.person_id)
            department = area.name if area is not None else None
        except Exception:
            department = None

    scope = ConnectionScope(person_id=user.person_id, department=department)
    await visit_ws_manager.connect(websocket, scope)
    try:
        # Snapshot de bienvenida: el tablero pinta de una vez, sin esperar
        # al primer re-fetch HTTP del cliente.
        await websocket.send_json(await _board_snapshot(department))
        await websocket.send_json(
            {
                "type": "connected",
                "scope": "overview" if department is None else "board",
                "department": department,
            }
        )
        while True:
            # Mantiene la conexión viva y detecta desconexiones (los pings del
            # cliente caen aquí; los eventos salen por el broadcaster).
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await visit_ws_manager.disconnect(websocket)


@router.websocket("/turns/{area_id}")
async def turns_display_websocket(websocket: WebSocket, area_id: int) -> None:
    """Canal público de la pantalla de turnos del área (sin JWT).

    Solo lectura y payload sanitizado (ticket + nombre abreviado + puesto):
    la TV no tiene sesión y el JWT vence a los 30 minutos. Se cierra con
    4404 si el área no tiene turnos activos y con 4429 si está saturada.
    """
    from src.api.v1.turns import build_area_display

    try:
        async with AsyncSessionLocal() as session:
            display = await build_area_display(session, area_id)
    except Exception:
        display = None
    if display is None:
        await websocket.close(code=4404)
        return

    scope = DisplayScope(area_id=display.area_id, area_name=display.area_name)
    if not await turn_ws_manager.connect(websocket, scope):
        await websocket.close(code=4429)
        return
    try:
        await websocket.send_json({"type": "turn.snapshot", "payload": display.model_dump(mode="json")})
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        await turn_ws_manager.disconnect(websocket)


@router.post("/visits/test-notification")
async def publish_test_visit_notification(
    body: VisitWsTestNotificationIn,
    settings: AppSettings,
    _: CurrentOperator,
) -> dict[str, str]:
    if not settings.is_local:
        raise HTTPException(
            status_code=403,
            detail="Endpoint disponible solo en entorno local/development",
        )

    await visit_ws_manager.publish(body.event_type, body.payload)
    return {"status": "sent", "event_type": body.event_type}
