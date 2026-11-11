"""
Módulo de escaneo de identificificaciones y certificados fiscales.

Es **una forma más de ingreso** en garita: no reemplaza la biometría facial ni
la captura manual de cédula que ya existen en `/gate`.

Flujo completo:

1. El navegador decodifica el código 2D del certificado **en el dispositivo**
   (sin red) y envía solo el identificador decodificado.
2. Para documentos que exigen lectura de texto, el navegador recorta la foto
   según la guía visual, la comprime a unos pocos kilobytes y la sube.
3. El servidor limpia la imagen (escala de grises + umbral de contraste
   extremo), la lee con el motor de OCR restringido a la lista blanca de
   caracteres fiscales y cruza el identificador contra la base de datos en el
   mismo ciclo de respuesta.
"""

from .identifiers import (
    IdentifierCandidate,
    IdentifierKind,
    best_candidate,
    classify,
    extract_candidates,
    is_valid_rif_check_digit,
    normalize_cedula,
    normalize_rif,
    rif_lookup_variants,
)
from .service import (
    ScanContributor,
    ScanDecision,
    ScanService,
    ScanSource,
)

__all__ = [
    "IdentifierCandidate",
    "IdentifierKind",
    "ScanContributor",
    "ScanDecision",
    "ScanService",
    "ScanSource",
    "best_candidate",
    "classify",
    "extract_candidates",
    "is_valid_rif_check_digit",
    "normalize_cedula",
    "normalize_rif",
    "rif_lookup_variants",
]
