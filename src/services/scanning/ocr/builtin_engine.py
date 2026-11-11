"""
Motor de OCR de respaldo, sin dependencias externas.

Tesseract es el motor recomendado, pero no siempre está presente en el host
on-premise. Este motor funciona solo con OpenCV + NumPy (que el proyecto ya
usa para biometría) y cubre el caso Restricted:

1. Binariza la imagen en tinta/fondo.
2. Descompone en componentes conexos y los agrupa en renglones.
3. Clasifica cada glifo contra plantillas de ``cv2.putText``.
4. Reconstruye el texto con una búsqueda de haz que respeta la gramática de
   los identificadores fiscales (cédula de 6-8 dígitos o RIF con 8 dígitos y
   verificador).

Es un motor de menor precisión que Tesseract: por eso el servicio solo acepta
lecturas por encima de un umbral de confianza, y la validación contra la base
de datos decide siempre en el mismo ciclo. Ante la duda, el resultado es
"no coincide" (acceso denegado), nunca un acceso indebido.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

try:  # pragma: no cover - cv2 siempre está en las dependencias del proyecto
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]

from .base import OcrReading

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-"

# Fuentes de OpenCV usadas para sintetizar las plantillas de glifos.
TEMPLATE_FONTS = (
    cv2.FONT_HERSHEY_SIMPLEX if cv2 is not None else 0,
    cv2.FONT_HERSHEY_DUPLEX if cv2 is not None else 0,
    cv2.FONT_HERSHEY_COMPLEX if cv2 is not None else 0,
)

# Lado del lienzo normalizado de un glifo.
GLYPH_SIZE = 32

# Candidatos por glifo que sobreviven a la búsqueda de haz.
BEAM_WIDTH = 6
BEAM_CANDIDATES_PER_GLYPH = 4

# Cédula: 6 a 8 dígitos. RIF: letra + 8 dígitos + verificador.
CEDULA_RE = re.compile(r"^\d{6,8}$")
RIF_RE = re.compile(r"^[A-Z]-?\d{8}-?\d$")


@dataclass(frozen=True)
class Glyph:
    """Un glifo candidato con su puntuación para cada carácter posible."""

    scores: tuple[tuple[str, float], ...]


def _normalize_glyph(mask: np.ndarray) -> np.ndarray:
    """Lleva un recorte de tinta a un lienzo normalizado de 32x32."""
    binary = mask.astype(np.uint8) * 255 if mask.dtype == bool else mask.astype(np.uint8)
    height, width = binary.shape[:2]
    inner = GLYPH_SIZE - 4
    scale = min(inner / max(1, width), inner / max(1, height))
    new_w = max(1, int(round(width * scale)))
    new_h = max(1, int(round(height * scale)))
    resized = cv2.resize(binary, (new_w, new_h), interpolation=cv2.INTER_AREA)

    canvas = np.zeros((GLYPH_SIZE, GLYPH_SIZE), dtype=np.uint8)
    offset_x = (GLYPH_SIZE - new_w) // 2
    offset_y = (GLYPH_SIZE - new_h) // 2
    canvas[offset_y : offset_y + new_h, offset_x : offset_x + new_w] = resized
    return canvas


def _iou(a: np.ndarray, b: np.ndarray) -> float:
    """Intersección sobre la unión de dos máscaras binarias."""
    intersection = np.count_nonzero(a & b)
    union = np.count_nonzero(a | b)
    return float(intersection) / float(union) if union else 0.0


def _render_templates() -> dict[str, list[np.ndarray]]:
    """Sintetiza las plantillas de referencia para cada carácter."""
    templates: dict[str, list[np.ndarray]] = {}
    for char in ALPHABET:
        variants: list[np.ndarray] = []
        for font in TEMPLATE_FONTS:
            for scale in (1.0, 1.6):
                size = cv2.getTextSize(char, font, scale, 2)[0]
                width = max(8, size[0] + 12)
                height = max(8, size[1] + 12)
                canvas = np.zeros((height, width), dtype=np.uint8)
                cv2.putText(
                    canvas,
                    char,
                    (6, height - 6),
                    font,
                    scale,
                    255,
                    2,
                    cv2.LINE_AA,
                )
                ink = canvas > 0
                if not ink.any():
                    continue
                rows = np.where(ink.any(axis=1))[0]
                cols = np.where(ink.any(axis=0))[0]
                crop = canvas[rows[0] : rows[-1] + 1, cols[0] : cols[-1] + 1]
                variants.append(_normalize_glyph(crop > 0))
        if variants:
            templates[char] = variants
    return templates


class BuiltinOcrEngine:
    """OCR de respaldo basado en plantillas y gramática de identificadores."""

    name = "builtin"

    def __init__(self) -> None:
        self._templates: dict[str, list[np.ndarray]] | None = None

    def available(self) -> bool:
        return cv2 is not None

    @property
    def templates(self) -> dict[str, list[np.ndarray]]:
        if self._templates is None:
            self._templates = _render_templates()
        return self._templates

    # -- segmentación -----------------------------------------------------------

    def _components(self, mask: np.ndarray) -> list[dict[str, int]]:
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        height, width = mask.shape[:2]
        min_area = max(9, (height * width) // 20000)
        boxes: list[dict[str, int]] = []
        for label in range(1, count):
            x, y, box_w, box_h, area = (
                int(stats[label, cv2.CC_STAT_LEFT]),
                int(stats[label, cv2.CC_STAT_TOP]),
                int(stats[label, cv2.CC_STAT_WIDTH]),
                int(stats[label, cv2.CC_STAT_HEIGHT]),
                int(stats[label, cv2.CC_STAT_AREA]),
            )
            if area < min_area or box_h < 6 or box_w < 2:
                continue
            if box_w > width * 0.9 and box_h > height * 0.9:
                continue
            boxes.append({"x": x, "y": y, "w": box_w, "h": box_h})
        return boxes

    @staticmethod
    def _merge_overlapping(boxes: list[dict[str, int]]) -> list[dict[str, int]]:
        """Une componentes que se solapan en X (puntos de i/j, trazos rotos)."""
        if not boxes:
            return []
        ordered = sorted(boxes, key=lambda box: box["x"])
        merged: list[dict[str, int]] = [dict(ordered[0])]
        for box in ordered[1:]:
            current = merged[-1]
            overlap = min(current["x"] + current["w"], box["x"] + box["w"]) - max(
                current["x"], box["x"]
            )
            narrower = min(current["w"], box["w"])
            if narrower > 0 and overlap > 0.3 * narrower:
                right = max(current["x"] + current["w"], box["x"] + box["w"])
                bottom = max(current["y"] + current["h"], box["y"] + box["h"])
                current["x"] = min(current["x"], box["x"])
                current["y"] = min(current["y"], box["y"])
                current["w"] = right - current["x"]
                current["h"] = bottom - current["y"]
            else:
                merged.append(dict(box))
        return merged

    def _lines(self, boxes: list[dict[str, int]]) -> list[list[dict[str, int]]]:
        """Agrupa los glifos en renglones por solapamiento vertical."""
        if not boxes:
            return []
        ordered = sorted(boxes, key=lambda box: box["y"])
        lines: list[list[dict[str, int]]] = [[ordered[0]]]
        for box in ordered[1:]:
            current = lines[-1]
            top = min(item["y"] for item in current)
            bottom = max(item["y"] + item["h"] for item in current)
            overlap = min(bottom, box["y"] + box["h"]) - max(top, box["y"])
            smaller = min(bottom - top, box["h"])
            if smaller > 0 and overlap > 0.4 * smaller:
                current.append(box)
            else:
                lines.append([box])
        return [self._merge_overlapping(line) for line in lines]

    @staticmethod
    def _split_gaps(boxes: list[dict[str, int]]) -> list[list[dict[str, int]]]:
        """Separa palabras por huecos horizontales amplios."""
        if len(boxes) <= 1:
            return [boxes]
        heights = sorted(box["h"] for box in boxes)
        median_height = heights[len(heights) // 2]
        threshold = max(6, int(median_height * 0.9))
        groups: list[list[dict[str, int]]] = [[boxes[0]]]
        for previous, box in zip(boxes, boxes[1:], strict=False):
            gap = box["x"] - (previous["x"] + previous["w"])
            if gap > threshold:
                groups.append([box])
            else:
                groups[-1].append(box)
        return groups

    # -- clasificación ----------------------------------------------------------

    def _classify(self, crop: np.ndarray, *, is_dash: bool = False) -> Glyph:
        if is_dash:
            # Un guion no se parece a ninguna letra: se reconoce por forma.
            return Glyph(scores=(("-", 1.0),))
        normalized = _normalize_glyph(crop > 0)
        scores: list[tuple[str, float]] = []
        for char, variants in self.templates.items():
            best = max(_iou(normalized, variant) for variant in variants)
            scores.append((char, best))
        scores.sort(key=lambda item: item[1], reverse=True)
        return Glyph(scores=tuple(scores[:BEAM_CANDIDATES_PER_GLYPH]))

    def _glyph_crops(self, image: np.ndarray, box: dict[str, int]) -> np.ndarray:
        return image[box["y"] : box["y"] + box["h"], box["x"] : box["x"] + box["w"]]

    # -- gramática --------------------------------------------------------------

    @staticmethod
    def _prefix_possible(prefix: str) -> bool:
        """¿El prefijo puede ser el inicio de una cédula o de un RIF?"""
        if not prefix:
            return True
        if prefix.isdigit():
            # Cédula: 6 a 8 dígitos.
            return len(prefix) <= 8
        if prefix[0].isalpha():
            # RIF: letra, guiones opcionales y hasta 9 dígitos.
            rest = prefix[1:].replace("-", "")
            return (rest == "" or rest.isdigit()) and len(rest) <= 9
        return False

    @staticmethod
    def _complete(text: str) -> bool:
        return bool(CEDULA_RE.match(text) or RIF_RE.match(text))

    def _decode(self, glyphs: list[Glyph]) -> tuple[str, float] | None:
        """Búsqueda de haz sobre los candidatos de cada glifo."""
        beam: list[tuple[str, float]] = [("", 1.0)]
        for glyph in glyphs:
            next_beam: list[tuple[str, float]] = []
            for text, score in beam:
                for char, char_score in glyph.scores:
                    if char_score <= 0.0:
                        continue
                    candidate = text + char
                    if not self._prefix_possible(candidate):
                        continue
                    next_beam.append((candidate, score * char_score))
            if not next_beam:
                return None
            next_beam.sort(key=lambda item: item[1], reverse=True)
            beam = next_beam[:BEAM_WIDTH]

        complete = [(text, score) for text, score in beam if self._complete(text)]
        if not complete:
            return None
        text, score = complete[0]
        confidence = score ** (1.0 / max(1, len(text)))
        return text, max(0.0, min(1.0, confidence))

    # -- API pública ------------------------------------------------------------

    def read(
        self,
        image: np.ndarray,
        *,
        whitelist: str,
        lang: str = "spa+eng",
        psm_modes: tuple[int, ...] = (6, 11),
    ) -> list[OcrReading]:
        if cv2 is None:  # pragma: no cover
            return []

        allowed = set(whitelist.upper()) if whitelist else set(ALPHABET)
        binary = image if image.dtype == np.uint8 else image.astype(np.uint8)
        ink = cv2.bitwise_not(binary)

        readings: list[OcrReading] = []
        for line in self._lines(self._components(ink)):
            line_height = max((box["h"] for box in line), default=1)
            for group in self._split_gaps(line):
                glyphs: list[Glyph] = []
                for box in group:
                    crop = self._glyph_crops(ink, box)
                    if crop.size == 0:
                        continue
                    is_dash = box["w"] >= 3 * box["h"] and box["h"] <= 0.25 * line_height
                    glyphs.append(self._classify(crop, is_dash=is_dash))
                if not glyphs:
                    continue
                decoded = self._decode(glyphs)
                if decoded is None:
                    continue
                text, confidence = decoded
                text = "".join(char for char in text if char in allowed or char == "-")
                if not text:
                    continue
                readings.append(OcrReading(text=text, confidence=confidence, engine=self.name))

        readings.sort(key=lambda reading: reading.confidence, reverse=True)
        return readings
