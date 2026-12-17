"""
Vista previa de área de la barra DEV de la consola.

Última mod: 2026-12-16 | Changes: override de coordinación en entornos locales.

La consola Next (solo con `NODE_ENV=development`) manda el nombre de la
coordinación elegida en su barra DEV:

 - `x-dev-preview-area` en las peticiones HTTP (lo inyecta el proxy
   `/api/v1/[...path]` de la consola, que es el único camino al backend);
 - `?preview_area=` en el WebSocket, que va directo al backend y no puede
   llevar headers.

Este módulo decide si se escucha: el override **solo existe en entornos
locales**. Con `ENVIRONMENT` distinto de local/development/dev devuelve
`None` y el sistema se comporta exactamente igual que siempre — la
adscripción real del funcionario manda.

No valida el nombre contra la base de datos a propósito: si la coordinación
no existe (o fue desactivada) el filtro no devuelve filas, que es el fallo
visible correcto. Silenciarlo y caer a "todas las áreas" parecería que la
herramienta no funciona.
"""
from fastapi import Request
from fastapi.websockets import WebSocket

from src.core.config import get_settings

DEV_PREVIEW_HEADER = "x-dev-preview-area"
DEV_PREVIEW_QUERY_PARAM = "preview_area"

# Valor que la consola usa para "sin coordinación".
DEV_PREVIEW_NONE = "__none__"

# Tope de longitud: un header no debería traer basura.
_MAX_LENGTH = 120


def _clean(value: str | None) -> str | None:
    """Normaliza el valor recibido; `None` significa "no hay vista previa"."""
    if value is None:
        return None
    name = value.strip()
    if not name or name == DEV_PREVIEW_NONE or len(name) > _MAX_LENGTH:
        return None
    return name


def _is_enabled() -> bool:
    """El override solo aplica en entornos locales."""
    return get_settings().is_local


def dev_preview_area(request: Request) -> str | None:
    """Coordinación de vista previa leída del header, o `None` si no aplica."""
    if not _is_enabled():
        return None
    return _clean(request.headers.get(DEV_PREVIEW_HEADER))


def dev_preview_area_from_query(source: Request | WebSocket) -> str | None:
    """Ídem para el WebSocket, que la recibe como query param.

    El navegador no puede agregar headers a un `WebSocket`, por eso va por
    `?preview_area=` (mismo origen que el `access_token` que ya se manda así).
    """
    if not _is_enabled():
        return None
    return _clean(source.query_params.get(DEV_PREVIEW_QUERY_PARAM))
