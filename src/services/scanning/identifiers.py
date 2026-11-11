"""
Identificadores fiscales venezolanos: normalización y extracción.

El módulo de escaneo trabaja con dos familias de identificadores:

- **Cédula**: secuencia de 6 a 8 dígitos (venezolana). No tiene prefijo ni guiones.
- **RIF**: una letra de tipo + 8 dígitos + un dígito verificador, con formato
  canónico ``X-########-#`` (ej. ``J-12345678-9``). El prefijo distingue
  persona jurídica (J), persona natural (V), empresa (E), etc.

El material puede llegar de tres fuentes distintas y todas terminan aquí:

1. Decodificación local de un código 2D (hecha en el navegador, sin red).
2. Lectura OCR del servidor sobre el recorte binarizado.
3. Captura manual del operador.

Este módulo no toca la base de datos: solo normaliza texto y devuelve
candidatos ordenados por prioridad.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum


class IdentifierKind(str, Enum):
    """Familia del identificador fiscal detectado."""

    CEDULA = "cedula"
    RIF = "rif"
    UNKNOWN = "unknown"


# Formato canónico de RIF: letra + 8 dígitos + dígito verificador.
RIF_CANONICAL_RE = re.compile(r"^([A-Z])-?(\d{8})-?(\d)$")

# Cédula venezolana: 6 a 8 dígitos.
CEDULA_RE = re.compile(r"^(\d{6,8})$")

# RIF embebido en texto libre. Acepta guiones o espacios como separadores.
RIF_LOOSE_RE = re.compile(r"(?<![A-Z0-9])([A-Z])[\s.-]?(\d{8})[\s.-]?(\d)(?![0-9])")

# Cédula embebida en texto libre: dígitos solos, sin vecinos numéricos.
CEDULA_LOOSE_RE = re.compile(r"(?<!\d)(\d{6,8})(?!\d)")

# Claves habituales que anteceden al valor en un payload de código 2D.
_IDENTIFIER_KEYS = (
    "rif",
    "jif",
    "rnc",
    "cedula",
    "ci",
    "documento",
    "identificacion",
    "ident",
    "numero",
    "nro",
    "doc",
    "codigo",
)

# Valores que NO son un identificador aunque encajen en el patrón de cédula.
# "TEMP"/"PEND" sentinelas del MVP y years sueltos no son cédulas válidas.
_REJECTED_CEDULA_STEMS = {"TEMP", "PEND", "NULO", "NULL", "NONE"}

# Algoritmo de dígito verificador del RIF (módulo 11 de la SENIAT).
# La letra de clasificación aporta un valor fijo y los 8 dígitos del cuerpo
# se multiplican por la serie 3, 2, 7, 6, 5, 4, 3, 2.
_RIF_PREFIX_VALUES = {
    "V": 4,
    "E": 8,
    "J": 12,
    "P": 16,
    "G": 20,
    "C": 24,
}
_RIF_DIGIT_WEIGHTS = (3, 2, 7, 6, 5, 4, 3, 2)


@dataclass(frozen=True)
class IdentifierCandidate:
    """Un identificador detectado, con su valor canónico y su procedencia."""

    value: str
    kind: IdentifierKind
    origin: str

    def as_dict(self) -> dict[str, str]:
        return {"value": self.value, "kind": self.kind.value, "origin": self.origin}


def _strip_accents(value: str) -> str:
    """Quita tildes y diéresis sin depender de la codificación del archivo."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def normalize_rif(raw: str) -> str | None:
    """Normaliza a ``X-########-#``. Devuelve ``None`` si no parece un RIF."""
    if not raw:
        return None
    compact = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    match = RIF_CANONICAL_RE.match(compact)
    if not match:
        return None
    prefix, body, check = match.groups()
    return f"{prefix}-{body}-{check}"


def normalize_cedula(raw: str) -> str | None:
    """Normaliza a una cadena de 6 a 8 dígitos. ``None`` si no encaja."""
    if not raw:
        return None
    digits = re.sub(r"\D", "", raw)
    if not CEDULA_RE.match(digits):
        return None
    return digits


def classify(raw: str) -> tuple[str, IdentifierKind] | None:
    """Clasifica un identificador ya limpio en (valor canónico, familia)."""
    if not raw:
        return None
    compact = re.sub(r"[^A-Za-z0-9]", "", raw).upper()
    rif = normalize_rif(compact)
    if rif:
        return rif, IdentifierKind.RIF
    cedula = normalize_cedula(compact)
    if cedula:
        return cedula, IdentifierKind.CEDULA
    return None


def _keyed_values(text: str) -> list[str]:
    """Extrae los valores que siguen a una clave conocida (`rif=...`)."""
    values: list[str] = []
    for match in re.finditer(
        r"(?:^|[?&\s,;|])([A-Za-z_]{2,12})\s*[=:]\s*([A-Za-z0-9\-]{6,24})",
        text,
    ):
        key = match.group(1).lower()
        if key not in _IDENTIFIER_KEYS:
            continue
        values.append(match.group(2))
    return values


def extract_candidates(payload: str, *, origin: str = "payload") -> list[IdentifierCandidate]:
    """
    Extrae identificadores de un texto arbitrario (payload de un código 2D).

    Prioriza el orden de aparición y descarta duplicados. Un RIF gana siempre
    sobre una cédula: los 8 dígitos de un RIF también encajarían como cédula.
    """
    if not payload:
        return []

    text = _strip_accents(payload).upper()
    text = text.replace("_", " ").replace(".", " ")
    text = re.sub(r"\s+", " ", text)

    candidates: list[IdentifierCandidate] = []
    seen: set[tuple[str, IdentifierKind]] = set()

    def _add(value: str, kind: IdentifierKind) -> None:
        key = (value, kind)
        if value in ("", None) or key in seen:
            return
        seen.add(key)
        candidates.append(IdentifierCandidate(value=value, kind=kind, origin=origin))

    # 1. Valores con clave explícita: son la señal más fuerte.
    for value in _keyed_values(text):
        classified = classify(value)
        if classified:
            _add(classified[0], classified[1])

    # 2. RIF sueltos en el texto.
    for match in RIF_LOOSE_RE.finditer(text):
        prefix, body, check = match.groups()
        _add(f"{prefix}-{body}-{check}", IdentifierKind.RIF)

    # 3. Cédulas sueltas: se descartan las que ya son parte de un RIF.
    rif_spans = [(match.start(), match.end()) for match in RIF_LOOSE_RE.finditer(text)]
    for match in CEDULA_LOOSE_RE.finditer(text):
        if any(start <= match.start() < end for start, end in rif_spans):
            continue
        digits = match.group(1)
        if any(stem in digits for stem in _REJECTED_CEDULA_STEMS):
            continue
        _add(digits, IdentifierKind.CEDULA)

    return candidates


def best_candidate(candidates: list[IdentifierCandidate]) -> IdentifierCandidate | None:
    """El candidato más confiable: RIF antes que cédula, luego el primero."""
    if not candidates:
        return None
    for candidate in candidates:
        if candidate.kind is IdentifierKind.RIF:
            return candidate
    return candidates[0]


def rif_lookup_variants(canonical_rif: str) -> list[str]:
    """
    Variantes por las que puede estar guardado un RIF en la base de datos.

    La UI histórica admite ``J123456789`` y ``J-12345678-9`` indistintamente,
    así que la búsqueda debe tolerar ambas formas (y la versión sin guiones).
    """
    canonical = normalize_rif(canonical_rif)
    if not canonical:
        return []
    prefix, body, check = canonical.split("-")
    return [
        canonical,
        f"{prefix}{body}{check}",
        f"{prefix}-{body}{check}",
        f"{prefix}{body}-{check}",
    ]


def is_valid_rif_check_digit(canonical_rif: str) -> bool:
    """
    Valida el dígito verificador del RIF (módulo 11 de la SENIAT).

    Algoritmo: la letra de clasificación aporta un valor fijo (V=4, E=8,
    J=12, P=16, G=20, C=24) y los 8 dígitos del cuerpo se multiplican por la
    serie 3, 2, 7, 6, 5, 4, 3, 2. El verificador es ``11 - (suma % 11)`` y
    vale 0 cuando ese resultado es 10 o 11.

    No es un requisito de la SENIAT para el control de acceso, pero sirve como
    filtro de basura de OCR: un RIF con dígito verificador inválido casi
    siempre es una lectura equivocada.
    """
    canonical = normalize_rif(canonical_rif)
    if not canonical:
        return False
    prefix, body, check = canonical.split("-")

    prefix_value = _RIF_PREFIX_VALUES.get(prefix)
    if prefix_value is None:
        # Prefijo fuera del catálogo de la SENIAT: no se puede verificar.
        return False

    total = prefix_value
    for index, digit in enumerate(body):
        total += _RIF_DIGIT_WEIGHTS[index] * int(digit)

    expected = 11 - (total % 11)
    if expected >= 10:
        expected = 0
    return expected == int(check)
