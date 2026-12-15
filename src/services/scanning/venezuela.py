"""
Extracción del número de la Cédula de Identidad venezolana (anverso, SAIME).

El anverso de la tarjeta laminada trae, además del número, muchos otros
números que no deben confundirse: fechas (nacimiento, expedición,
vencimiento), número de serie del documento y número de la oficina
expedidora. El número de cédula se distingue porque:

- Suele llevar la letra de nacionalidad pegada: ``V-12.345.678`` o
  ``E-81.234.567`` (o la letra suelta justo antes del número).
- Se imprime grande en el tercio superior de la tarjeta.
- Convive con los textos ancla "REPÚBLICA BOLIVARIANA DE VENEZUELA",
  "CÉDULA DE IDENTIDAD" y "SAIME".

La cédula **no tiene dígito verificador público**: no hay checksum que
validar. La confianza se construye con formato, longitud, rango plausible,
proximidad a las anclas y consenso entre fotogramas; la última palabra la
tiene siempre el operador en la pantalla de confirmación.

La cédula tampoco tiene zona MRZ (no es un documento ICAO 9303) ni código
de barras decodificable en el reverso — este módulo no los busca.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from .ocr.base import OcrWord

# Dígitos aceptados: 6-8 es lo normal; 5-9 se acepta con warning.
CEDULA_DIGITS_MIN = 5
CEDULA_DIGITS_MAX = 9
CEDULA_DIGITS_TYPICAL = (6, 7, 8)

# Rango plausible: las cédulas vigentes no pasan de ~50 millones.
CEDULA_PLAUSIBLE_MAX = 60_000_000
CEDULA_PLAUSIBLE_MIN = 1_000

# Fracción superior del lienzo donde se imprime el número en el anverso.
CARD_NUMBER_TOP_FRACTION = 0.45

# Número con letra pegada: "V-12.345.678", "E 81234567", "V.1.234.567".
CEDULA_DOC_RE = re.compile(
    r"(?<![A-Z0-9])([VE])\s*[-–.:;_]?\s*(\d{1,3}(?:[.\s]\d{3})+|\d{5,9})(?!\d)"
)

# Letra suelta de nacionalidad (palabra de un solo carácter).
NATIONALITY_WORD_RE = re.compile(r"^([VE])-?$")

# Dígitos sueltos que podrían ser la parte numérica de la cédula, con o sin
# los puntos de miles que usa el formato impreso.
DIGITS_RUN_RE = re.compile(
    r"^(\d{1,3}(?:\.\d{3})+|\d{5,9})$|(?<![\d.])(\d{1,3}(?:\.\d{3})+|\d{5,9})(?![\d.])"
)

# Fechas impresas: 15.03.1985, 15/03/85, 15-03-1985.
DATE_TEXT_RE = re.compile(r"\d{1,2}\s*[./-]\s*\d{1,2}\s*[./-]\s*\d{2,4}")

# Anclas que confirman que el documento es una cédula venezolana.
_ANCHORS = (
    "REPUBLICA BOLIVARIANA DE VENEZUELA",
    "CEDULA DE IDENTIDAD",
    "SAIME",
)
_ANCHOR_WORDS = ("BOLIVARIANA", "VENEZUELA", "IDENTIDAD", "SAIME")

# Etiquetas cuyos números vecinos NO son la cédula.
_EXCLUSION_LABELS = (
    "FECHA",
    "NACIMIENTO",
    "EXPEDICION",
    "VENCIMIENTO",
    "EMISION",
    "SERIE",
    "OFICINA",
    "EXPEDIDORA",
)


def _strip_accents(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", _strip_accents(value).upper()).strip()


def format_cedula(nationality: str, digits: str) -> str:
    """``('V', '12345678')`` -> ``'V-12.345.678'``."""
    groups: list[str] = []
    remaining = digits
    while remaining:
        groups.append(remaining[-3:])
        remaining = remaining[:-3]
    body = ".".join(reversed(groups))
    return f"{nationality}-{body}" if nationality else body


def normalize_cedula_doc(raw: str) -> tuple[str, str] | None:
    """
    Normaliza una lectura suelta a ``(nacionalidad, dígitos)``.

    Acepta con o sin letra y con cualquier separador. ``None`` si los
    dígitos quedan fuera del rango aceptado (5-9).
    """
    if not raw:
        return None
    match = re.match(r"^\s*([VEve])?\s*[-–.:;_ ]?\s*([0-9][0-9.\s]*)$", raw)
    if not match:
        return None
    letter = (match.group(1) or "").upper()
    digits = re.sub(r"\D", "", match.group(2))
    if not (CEDULA_DIGITS_MIN <= len(digits) <= CEDULA_DIGITS_MAX):
        return None
    return letter, digits


def _digits_look_like_date(digits: str) -> bool:
    """Un run de 8 dígitos que parsea como fecha plausible no es cédula."""
    if len(digits) != 8:
        return False
    for day, month, year in (
        (int(digits[0:2]), int(digits[2:4]), int(digits[4:8])),  # DDMMYYYY
        (int(digits[6:8]), int(digits[4:6]), int(digits[0:4])),  # YYYYMMDD
    ):
        if 1 <= day <= 31 and 1 <= month <= 12 and 1900 <= year <= 2050:
            return True
    return False


def cedula_lookup_variants(digits: str, nationality: str = "") -> list[str]:
    """
    Formas en las que la cédula puede estar guardada en la base de datos.

    La ficha se guarda verbatim (lo que tecleó el operador en su momento):
    puede ser solo dígitos, ``V12345678``, ``V-12345678`` o ``V-12.345.678``.
    La búsqueda prueba todas las variantes, dígitos primero.
    """
    variants = [digits]
    if nationality:
        variants.extend(
            [
                f"{nationality}{digits}",
                f"{nationality}-{digits}",
                format_cedula(nationality, digits),
            ]
        )
    # Dedup conservando orden.
    return list(dict.fromkeys(variants))


def _warnings_for(nationality: str, digits: str) -> list[str]:
    warnings: list[str] = []
    if len(digits) not in CEDULA_DIGITS_TYPICAL:
        warnings.append("unusual_length")
    value = int(digits)
    if not (CEDULA_PLAUSIBLE_MIN <= value <= CEDULA_PLAUSIBLE_MAX):
        warnings.append("unusual_value")
    if not nationality:
        warnings.append("missing_nationality")
    return warnings


@dataclass(frozen=True)
class CedulaCandidate:
    """Un número de cédula detectado en el anverso."""

    nationality: str
    digits: str
    score: float
    engine: str = ""
    source_region: str = "card"
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def normalized(self) -> str:
        return f"{self.nationality}{self.digits}"

    @property
    def formatted(self) -> str:
        return format_cedula(self.nationality, self.digits)

    def as_dict(self) -> dict[str, object]:
        return {
            "nationality": self.nationality or None,
            "digits": self.digits,
            "normalized": self.normalized,
            "formatted": self.formatted,
            "score": round(self.score, 4),
            "engine": self.engine,
            "warnings": list(self.warnings),
        }


def _contains_anchor(text: str) -> bool:
    return any(anchor in text for anchor in _ANCHORS)


def _has_anchor_word(text: str) -> bool:
    return any(word in text for word in _ANCHOR_WORDS)


def _box_center_y(box: tuple[int, int, int, int]) -> float:
    return box[1] + box[3] / 2


def _box_gap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """Separación horizontal entre dos cajas (negativa si se solapan)."""
    if a[0] + a[2] < b[0]:
        return b[0] - (a[0] + a[2])
    if b[0] + b[2] < a[0]:
        return a[0] - (b[0] + b[2])
    return -1.0


def _same_line(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    height = max(a[3], b[3], 1)
    return abs(_box_center_y(a) - _box_center_y(b)) <= height * 0.8


def _near_label(
    box: tuple[int, int, int, int] | None,
    labels: list[tuple[int, int, int, int]],
    *,
    max_gap: float = 1.5,
) -> bool:
    """¿La caja está junto a alguna de las etiquetas de exclusión?"""
    if box is None:
        return False
    for label in labels:
        gap = _box_gap(box, label)
        if (gap < 0 or gap <= label[2] * max_gap) and _same_line(box, label):
            return True
    return False


def _score(
    *,
    confidence: float,
    has_letter: bool,
    anchors_present: bool,
    in_number_region: bool,
    near_exclusion: bool,
) -> float:
    score = max(0.0, min(1.0, confidence))
    if has_letter:
        score += 0.35
    if in_number_region:
        score += 0.20
    if anchors_present:
        score += 0.15
    if near_exclusion:
        score -= 0.40
    return score


def extract_cedula_candidates(
    words: list[OcrWord],
    *,
    image_size: tuple[int, int] | None = None,
    source_region: str = "card",
) -> list[CedulaCandidate]:
    """
    Extrae candidatos a número de cédula de palabras OCR con posición.

    ``words`` viene de ``read_words`` de un motor con cajas (RapidOCR entrega
    líneas; Tesseract entrega palabras sueltas). ``image_size`` = (ancho,
    alto) del lienzo leído, para ubicar la región típica del número.
    """
    items = [
        (word, _normalize_text(word.text)) for word in words if word.text and word.text.strip()
    ]
    if not items:
        return []

    full_text = " ".join(text for _, text in items)
    anchors_present = _contains_anchor(full_text) or _has_anchor_word(full_text)
    exclusion_boxes = [
        word.box for word, text in items if any(label in text for label in _EXCLUSION_LABELS)
    ]
    date_boxes = [word.box for word, text in items if DATE_TEXT_RE.search(text)]

    number_top = 0.0
    if image_size is not None:
        number_top = image_size[1] * CARD_NUMBER_TOP_FRACTION

    def in_number_region(box: tuple[int, int, int, int] | None) -> bool:
        if box is None or image_size is None:
            return False
        return _box_center_y(box) <= number_top

    def near_bad_neighbour(box: tuple[int, int, int, int] | None) -> bool:
        return _near_label(box, exclusion_boxes) or _near_label(box, date_boxes)

    candidates: list[CedulaCandidate] = []
    seen: set[str] = set()

    def _add(
        letter: str,
        digits: str,
        confidence: float,
        engine: str,
        box: tuple[int, int, int, int] | None,
    ) -> None:
        if _digits_look_like_date(digits):
            return
        normalized = f"{letter}{digits}"
        if normalized in seen:
            return
        seen.add(normalized)
        candidates.append(
            CedulaCandidate(
                nationality=letter,
                digits=digits,
                score=_score(
                    confidence=confidence,
                    has_letter=bool(letter),
                    anchors_present=anchors_present,
                    in_number_region=in_number_region(box),
                    near_exclusion=near_bad_neighbour(box),
                ),
                engine=engine,
                source_region=source_region,
                warnings=tuple(_warnings_for(letter, digits)),
            )
        )

    # 1. Letra pegada al número dentro del mismo texto OCR.
    for word, text in items:
        for match in CEDULA_DOC_RE.finditer(text):
            _add(
                match.group(1),
                re.sub(r"\D", "", match.group(2)),
                word.confidence,
                word.engine,
                word.box,
            )

    # 2. Letra suelta junto a un run de dígitos en la misma línea.
    letter_items = [
        (word, match.group(1)) for word, text in items if (match := NATIONALITY_WORD_RE.match(text))
    ]
    digit_items = [
        (word, match.group(1) or match.group(2))
        for word, text in items
        if (match := DIGITS_RUN_RE.search(text))
    ]
    for digit_word, raw_digits in digit_items:
        digits = re.sub(r"\D", "", raw_digits)
        partner = None
        for letter_word, letter in letter_items:
            if (
                _same_line(letter_word.box, digit_word.box)
                and _box_gap(letter_word.box, digit_word.box)
                < max(letter_word.box[2], digit_word.box[3]) * 3
            ):
                partner = letter
                break
        confidence = digit_word.confidence
        _add(partner or "", digits, confidence, digit_word.engine, digit_word.box)

    candidates.sort(key=lambda candidate: candidate.score, reverse=True)
    return candidates


def extract_cedula_candidates_from_text(
    text: str, *, source_region: str = "card", engine: str = ""
) -> list[CedulaCandidate]:
    """
    Variante sin posiciones: útil para motores que solo devuelven texto y
    para el fallback de línea libre. El scoring no tiene términos espaciales.
    """
    normalized_text = _normalize_text(text)
    if not normalized_text:
        return []
    anchors_present = _contains_anchor(normalized_text) or _has_anchor_word(normalized_text)

    candidates: list[CedulaCandidate] = []
    seen: set[str] = set()

    for match in CEDULA_DOC_RE.finditer(normalized_text):
        letter = match.group(1)
        digits = re.sub(r"\D", "", match.group(2))
        if _digits_look_like_date(digits):
            continue
        normalized = f"{letter}{digits}"
        if normalized in seen:
            continue
        seen.add(normalized)
        candidates.append(
            CedulaCandidate(
                nationality=letter,
                digits=digits,
                score=_score(
                    confidence=0.5,
                    has_letter=True,
                    anchors_present=anchors_present,
                    in_number_region=False,
                    near_exclusion=False,
                ),
                engine=engine,
                source_region=source_region,
                warnings=tuple(_warnings_for(letter, digits)),
            )
        )
    candidates.sort(key=lambda candidate: candidate.score, reverse=True)
    return candidates
