"""
Preprocesamiento de imagen para lectura óptica restringida.

El plan de arquitectura pide, antes de intentar leer el documento:

1. Escala de grises.
2. Umbral de contraste extremo (blanco y negro puro).
3. Recorte previo a la transmisión (lo hace el cliente, no el servidor).

Este módulo cubre el lado del servidor: recibe el recorte ya feito por el
navegador y devuelve lienzos listos para el motor de OCR.

Todo el trabajo ocurre con OpenCV + NumPy, que ya son dependencias del
proyecto: no hace falta ningún servicio externo ni GPU.
"""

from __future__ import annotations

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
