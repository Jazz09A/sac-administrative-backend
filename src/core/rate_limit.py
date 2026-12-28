"""
Rate limit en memoria para intentos fallidos de login.

Suficiente para un despliegue on-premise de un solo proceso (uvicorn 1 worker).
No usa Redis ni dependencias externas: si se escala a varios workers, cada uno
lleva su propia cuenta (documentado en README).
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


class LoginRateLimiter:
    """Ventana deslizante de intentos fallidos por clave (IP + usuario)."""

    def __init__(self) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str, window_seconds: int, now: float) -> deque[float]:
        bucket = self._failures[key]
        cutoff = now - window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def retry_after(self, key: str, max_attempts: int, window_seconds: int) -> int:
        """Segundos que falta para reintentar, o 0 si no está bloqueado."""
        now = time.monotonic()
        with self._lock:
            bucket = self._prune(key, window_seconds, now)
            if len(bucket) < max_attempts:
                return 0
            return max(1, int(window_seconds - (now - bucket[0])) + 1)

    def record_failure(self, key: str, max_attempts: int, window_seconds: int) -> None:
        now = time.monotonic()
        with self._lock:
            bucket = self._prune(key, window_seconds, now)
            bucket.append(now)
            # Si el bucket crece sin control (ventanas muy largas), recorta.
            if len(bucket) > max_attempts * 4:
                while len(bucket) > max_attempts:
                    bucket.popleft()

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def clear(self) -> None:
        """Utilidad para tests."""
        with self._lock:
            self._failures.clear()


#: Instancia compartida por la app (se reutiliza entre requests).
login_rate_limiter = LoginRateLimiter()
