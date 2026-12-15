"""
Contrato de los motores de lectura óptica.

El módulo de escaneo no conoce el motor concreto: pide lecturas a una
implementación de :class:`OcrEngine` y decide sobre los resultados.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import numpy as np


@dataclass(frozen=True)
class OcrReading:
    """Una lectura de texto con su confianza (0..1)."""

    text: str
    confidence: float
    engine: str
    # Posición opcional (x, y, ancho, alto) en la imagen de origen. La usan
    # los extractores por anclas; los motores que no la reportan la dejan None.
    box: tuple[int, int, int, int] | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "text": self.text,
            "confidence": round(self.confidence, 4),
            "engine": self.engine,
        }


@dataclass(frozen=True)
class OcrWord:
    """Una palabra detectada con su posición en la imagen de origen."""

    text: str
    confidence: float
    box: tuple[int, int, int, int]
    engine: str


class OcrEngineUnavailable(RuntimeError):
    """El motor pedido no está instalado o no se puede ejecutar en este host."""


@runtime_checkable
class OcrEngine(Protocol):
    """Motor de OCR restringido a una lista blanca de caracteres."""

    name: str

    def available(self) -> bool:
        """¿El motor puede ejecutarse en este host?"""

    def read(
        self,
        image: np.ndarray,
        *,
        whitelist: str,
        lang: str = "spa+eng",
        psm_modes: tuple[int, ...] = (6, 11),
    ) -> list[OcrReading]:
        """Devuelve las lecturas candidatas, de mayor a menor confianza."""


@runtime_checkable
class WordOcrEngine(Protocol):
    """
    Motor que además reporta palabras sueltas con posición.

    Es un protocolo aparte porque no todos los motores pueden entregar
    cajas por palabra (el builtin no). El extractor por anclas pide
    ``read_words`` solo si el motor lo implementa.
    """

    def read_words(
        self,
        image: np.ndarray,
        *,
        whitelist: str,
        lang: str = "spa+eng",
        psm_modes: tuple[int, ...] = (6, 11),
    ) -> list[OcrWord]:
        """Devuelve las palabras detectadas con su caja (x, y, ancho, alto)."""
