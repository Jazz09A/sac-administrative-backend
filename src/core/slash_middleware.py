"""Middleware ASGI: tolera barra final sin responder 307."""

from __future__ import annotations

from starlette.routing import Match


class SlashNormalizeMiddleware:
    """Atiende `/ruta` y `/ruta/` sin redirección 307 cuando la ruta existe.

    FastAPI/Starlette redirige cuando falta o sobra la barra final. Para una
    API JSON eso confunde a clientes (y al proxy del frontend). Aquí se
    reescribe la ruta internamente solo si la variante alternativa casa con
    una ruta registrada; si no existe, sigue el 404 normal.
    """

    def __init__(self, app) -> None:
        self.app = app

    @staticmethod
    def _matches(app, scope: dict) -> bool:
        router = getattr(app, "router", None)
        if router is None:
            return False
        for route in router.routes:
            try:
                match, _ = route.matches(scope)
            except Exception:  # pragma: no cover - rutas sin matches
                continue
            if match == Match.FULL:
                return True
        return False

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") == "http":
            app = scope.get("app")
            path = scope.get("path", "")
            if app is not None and path and path != "/":
                alt = path[:-1] if path.endswith("/") else f"{path}/"
                alt_scope = {**scope, "path": alt}
                if not self._matches(app, scope) and self._matches(app, alt_scope):
                    scope = alt_scope
                    raw_path = scope.get("raw_path")
                    if isinstance(raw_path, (bytes, bytearray)):
                        scope["raw_path"] = (
                            raw_path[:-1] if path.endswith("/") else raw_path + b"/"
                        )
        await self.app(scope, receive, send)
