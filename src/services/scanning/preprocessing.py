"""
Preprocesamiento de imagen para lectura óptica restringida.

El plan de arquitectura pide, antes de intentar leer el documento:

1. Escala de grises.
2. Umbral de contraste extremo (blanco y negro puro).
3. Recorte previo a la transmisión (lo hace el cliente, no el servidor).

Este módulo cubre el lado del servidor: recibe el recorte ya feito por el
navegador y devuelve lienzos listos para el motor de OCR.

Hay dos pipelines:

- ``prepare_for_ocr``: el recorte de una franja (certificados, número
  encuadrado a mano). Escala de grises + binarización extrema.
- ``prepare_card_for_ocr``: la cédula completa encuadrada con la guía ID-1.
  Corrige orientación EXIF, intenta enderezar la tarjeta por perspectiva,
  atenúa reflejos del laminado y normaliza la iluminación.

Todo el trabajo ocurre con OpenCV + NumPy (+ Pillow solo para el EXIF), que
ya son dependencias del proyecto: no hace falta ningún servicio externo ni GPU.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field

import numpy as np

try:  # pragma: no cover - cv2 siempre está en las dependencias del proyecto
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]


# Ancho objetivo del lienzo binarizado. Tesseract rinde mejor entre 1000 y
# 2000 px de ancho; por debajo de eso los trazos de los dígitos se pierden.
TARGET_WIDTH = 1400

# Alto mínimo del lienzo: por debajo de esto el recorte no trae información.
MIN_HEIGHT = 40


class ImageDecodeError(ValueError):
    """La imagen llegó corrupta o en un formato que OpenCV no pudo leer."""


def _require_cv2():
    if cv2 is None:  # pragma: no cover - solo si se desinstala opencv
        raise ImageDecodeError("OpenCV no está disponible en el servidor")


def decode_gray(image_bytes: bytes) -> np.ndarray:
    """Decodifica los bytes a un lienzo de un solo canal (escala de grises)."""
    _require_cv2()
    if not image_bytes:
        raise ImageDecodeError("La imagen está vacía")
    buffer = np.frombuffer(image_bytes, dtype=np.uint8)
    gray = cv2.imdecode(buffer, cv2.IMREAD_GRAYSCALE)
    if gray is None or gray.size == 0:
        raise ImageDecodeError("No se pudo decodificar la imagen")
    return gray


def _resize_to_target(gray: np.ndarray) -> np.ndarray:
    height, width = gray.shape[:2]
    if width <= 0 or height <= 0:
        raise ImageDecodeError("La imagen no tiene dimensiones utilizables")
    if width < TARGET_WIDTH:
        scale = TARGET_WIDTH / width
        gray = cv2.resize(
            gray,
            (TARGET_WIDTH, max(1, int(round(height * scale)))),
            interpolation=cv2.INTER_CUBIC,
        )
    return gray


def deskew(gray: np.ndarray, *, max_angle: float = 12.0) -> np.ndarray:
    """
    Corrige una inclinación leve de la foto (documento sostenido a mano).

    Se estima el ángulo con el rectángulo mínimo de los píxeles de tinta y se
    rota solo si supera el umbral: enderezar de más es peor que no enderezar.
    """
    _require_cv2()
    binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
    coords = cv2.findNonZero(binary)
    if coords is None or len(coords) < 10:
        return gray
    angle = cv2.minAreaRect(coords)[-1]
    if angle > 45:
        angle -= 90
    if abs(angle) <= max_angle and abs(angle) > 0.5:
        height, width = gray.shape[:2]
        center = (width / 2, height / 2)
        matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
        rotated = cv2.warpAffine(
            gray,
            matrix,
            (width, height),
            flags=cv2.INTER_CUBIC,
            borderMode=cv2.BORDER_REPLICATE,
        )
        return rotated
    return gray


def binarize(gray: np.ndarray) -> list[np.ndarray]:
    """
    Convierte a blanco y negro puro con umbral de contraste extremo.

    Se generan dos variantes porque cada una falla en un escenario distinto:

    - **Adaptativo (Gaussiano)**: gana cuando la foto tiene sombras o
      iluminación dispareja (documento mal iluminado, flash lateral).
    - **Otsu global**: gana con iluminación uniforme, que es justo lo que
      produce la linterna encendida de forma continua.

    El motor de OCR prueba ambas y el servicio se queda con la lectura que
    produce un identificador válido. El resultado es texto negro sobre fondo
    blanco, que es lo que espera Tesseract.
    """
    _require_cv2()
    denoised = cv2.medianBlur(gray, 3)

    adaptive = cv2.adaptiveThreshold(
        denoised,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        31,
        10,
    )
    otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    return [adaptive, otsu]


def prepare_for_ocr(image_bytes: bytes) -> tuple[np.ndarray, list[np.ndarray]]:
    """
    Pipeline completo de preparación.

    Devuelve ``(gray, variants)``: el lienzo en escala de grises ya corregido
    de inclinación, y las versiones binarizadas de contraste extremo.
    """
    gray = decode_gray(image_bytes)
    if gray.shape[0] < MIN_HEIGHT:
        raise ImageDecodeError("El recorte es demasiado pequeño para leer texto")
    gray = _resize_to_target(gray)
    gray = deskew(gray)
    return gray, binarize(gray)


def encode_png(image: np.ndarray) -> bytes:
    """Serializa un lienzo a PNG (el formato que Tesseract lee sin pérdida)."""
    _require_cv2()
    ok, buffer = cv2.imencode(".png", image)
    if not ok:
        raise ImageDecodeError("No se pudo serializar la imagen procesada")
    return buffer.tobytes()


# ---------------------------------------------------------------------------
# Pipeline de tarjeta completa (cédula ID-1 encuadrada con la guía)
# ---------------------------------------------------------------------------

# Proporción ISO/IEC 7810 ID-1: 85.60 × 53.98 mm.
CARD_ASPECT_RATIO = 85.60 / 53.98

# Lienzo rectificado: ~300 ppp efectivos sobre una tarjeta real.
CARD_WIDTH = 1600
CARD_HEIGHT = round(CARD_WIDTH / CARD_ASPECT_RATIO)

# El número de cédula se imprime grande en el tercio superior del anverso.
CARD_NUMBER_ROI = (0.0, 0.0, 1.0, 0.45)  # x0, y0, ancho, alto (fracciones)


@dataclass
class CardPrepared:
    """Material listo para los motores sobre la tarjeta completa."""

    gray: np.ndarray
    roi_number: np.ndarray
    variants: list[np.ndarray] = field(default_factory=list)
    warped: bool = False


def decode_card(image_bytes: bytes) -> np.ndarray:
    """
    Decodifica a BGR respetando la orientación EXIF.

    Los frames recortados del navegador no traen EXIF, pero las fotos subidas
    desde la galería del teléfono sí (y vienen rotadas). Pillow resuelve la
    transposición; si no puede decodificar, se intenta con OpenCV.
    """
    _require_cv2()
    if not image_bytes:
        raise ImageDecodeError("La imagen está vacía")
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(image_bytes)) as image:
            transposed = ImageOps.exif_transpose(image)
            rgb = np.asarray(transposed.convert("RGB"))
        if rgb.size == 0:
            raise ImageDecodeError("No se pudo decodificar la imagen")
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    except ImageDecodeError:
        raise
    except Exception as exc:  # Pillow falla de formas variadas; se reintenta con cv2
        buffer = np.frombuffer(image_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(buffer, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            raise ImageDecodeError("No se pudo decodificar la imagen") from exc
        return bgr


def _order_quad(points: np.ndarray) -> np.ndarray:
    """Ordena 4 puntos como (sup-izq, sup-der, inf-der, inf-izq)."""
    pts = points.reshape(4, 2).astype(np.float32)
    sums = pts.sum(axis=1)
    diffs = np.diff(pts, axis=1).ravel()
    return np.array(
        [
            pts[np.argmin(sums)],
            pts[np.argmin(diffs)],
            pts[np.argmax(sums)],
            pts[np.argmax(diffs)],
        ],
        dtype=np.float32,
    )


def find_card_quad(bgr: np.ndarray) -> np.ndarray | None:
    """
    Busca el contorno de la tarjeta en la foto.

    Devuelve los 4 vértices en coordenadas de la imagen original, o ``None``
    si no aparece un cuadrilátero convincente con la proporción ID-1. En ese
    caso el llamador usa el frame completo (la guía del cliente ya es ID-1).
    """
    _require_cv2()
    height, width = bgr.shape[:2]
    if height <= 0 or width <= 0:
        return None

    scale = 800.0 / max(height, width)
    small = bgr
    if scale < 1:
        small = cv2.resize(bgr, (int(width * scale), int(height * scale)))

    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blurred, 50, 150)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)

    contours, _hierarchy = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    image_area = small.shape[0] * small.shape[1]
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:12]:
        if cv2.contourArea(contour) < image_area * 0.2:
            continue
        perimeter = cv2.arcLength(contour, True)
        approx = cv2.approxPolyDP(contour, 0.02 * perimeter, True)
        if len(approx) != 4:
            continue
        (_, _), (rect_w, rect_h), _angle = cv2.minAreaRect(approx)
        side_long, side_short = max(rect_w, rect_h), min(rect_w, rect_h)
        if side_short <= 0:
            continue
        ratio = side_long / side_short
        # La proporción observada tolera la perspectiva y que el recorte del
        # cliente incluya algo de fondo alrededor de la tarjeta.
        if not (1.35 <= ratio <= 1.95):
            continue
        quad = _order_quad(approx)
        return quad / scale if scale < 1 else quad
    return None


def _warp_card(bgr: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Endereza la tarjeta a un lienzo ID-1 de resolución fija."""
    destination = np.array(
        [[0, 0], [CARD_WIDTH - 1, 0], [CARD_WIDTH - 1, CARD_HEIGHT - 1], [0, CARD_HEIGHT - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(quad, destination)
    return cv2.warpPerspective(bgr, matrix, (CARD_WIDTH, CARD_HEIGHT))


def _attenuate_glare(gray: np.ndarray) -> np.ndarray:
    """
    Atenúa los reflejos del laminado: las zonas casi saturadas se repintan
    por inpainting a partir del fondo vecino.
    """
    _require_cv2()
    _rc, mask = cv2.threshold(gray, 244, 255, cv2.THRESH_BINARY)
    if not np.any(mask):
        return gray
    mask = cv2.dilate(mask, np.ones((5, 5), np.uint8), iterations=1)
    return cv2.inpaint(gray, mask, 5, cv2.INPAINT_TELEA)


def _normalize_illumination(gray: np.ndarray) -> np.ndarray:
    """
    Ecualización local (CLAHE) + división por el fondo desenfocado para
    compensar sombras y luz dispareja sobre la tarjeta.
    """
    _require_cv2()
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    balanced = clahe.apply(gray)
    background = cv2.GaussianBlur(balanced, (0, 0), sigmaX=25, sigmaY=25)
    normalized = cv2.divide(balanced, background, scale=220)
    return normalized


def _card_roi(gray: np.ndarray, roi: tuple[float, float, float, float]) -> np.ndarray:
    """Recorta una región relativa del lienzo."""
    height, width = gray.shape[:2]
    x0, y0, w_frac, h_frac = roi
    x_start = round(x0 * width)
    y_start = round(y0 * height)
    x_end = round((x0 + w_frac) * width)
    y_end = round((y0 + h_frac) * height)
    return gray[y_start:y_end, x_start:x_end]


def prepare_card_for_ocr(image_bytes: bytes) -> CardPrepared:
    """
    Pipeline de la cédula completa encuadrada con la guía ID-1.

    Pasos: EXIF -> detección/warp de la tarjeta -> atenuación de reflejos ->
    normalización de iluminación -> deskew. Devuelve el lienzo en grises, la
    ROI del número y variantes binarizadas para motores restrictos.
    """
    bgr = decode_card(image_bytes)
    height, width = bgr.shape[:2]
    if height < MIN_HEIGHT or width < MIN_HEIGHT:
        raise ImageDecodeError("El recorte es demasiado pequeño para leer texto")

    quad = find_card_quad(bgr)
    warped = quad is not None
    card = _warp_card(bgr, quad) if warped else bgr

    gray = cv2.cvtColor(card, cv2.COLOR_BGR2GRAY)
    if not warped:
        gray = _resize_to_target(gray)

    gray = _attenuate_glare(gray)
    gray = _normalize_illumination(gray)
    gray = deskew(gray)

    return CardPrepared(
        gray=gray,
        roi_number=_card_roi(gray, CARD_NUMBER_ROI),
        variants=binarize(gray),
        warped=warped,
    )
