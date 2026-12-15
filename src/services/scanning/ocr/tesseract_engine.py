"""
Motor de OCR basado en el binario de Tesseract.

Se invoca el binario directamente por `subprocess` en vez de usar
`pytesseract`: así el proyecto no gana dependencias de Python ni necesita
Pillow, y el host on-premise solo necesita el paquete del sistema.

En Fedora/RHEL:

    dnf install -y tesseract tesseract-langpack-spa

El binario se resuelve, en este orden:

1. ``SCAN_OCR_TESSERACT_CMD`` (ruta absoluta).
2. Un vendor local ``vendor/tesseract/bin/tesseract`` junto al backend.
3. ``tesseract`` en el ``PATH``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from ..preprocessing import encode_png
from .base import OcrEngineUnavailable, OcrReading, OcrWord

BINARY_CANDIDATES = (
    "vendor/tesseract/bin/tesseract",
    "vendor/tesseract/usr/bin/tesseract",
)

# Timeout de una invocación de tesseract, en segundos.
CALL_TIMEOUT_SECONDS = 12


class TesseractEngine:
    """Lectura óptica con Tesseract y lista blanca de caracteres."""

    name = "tesseract"

    def __init__(self, command: str | None = None, tessdata_dir: str | None = None) -> None:
        self._command = self._resolve(command)
        self._tessdata_dir = tessdata_dir or os.getenv("SCAN_OCR_TESSDATA_DIR", "").strip() or None
        self._languages: tuple[str, ...] | None = None

    # -- resolución del binario -------------------------------------------------

    @staticmethod
    def _resolve(command: str | None) -> str | None:
        if command and command.strip():
            candidate = command.strip()
            return candidate if Path(candidate).exists() or shutil.which(candidate) else None

        for relative in BINARY_CANDIDATES:
            candidate = Path(__file__).resolve().parents[4] / relative
            if candidate.exists():
                return str(candidate)

        return shutil.which("tesseract")

    @property
    def command(self) -> str | None:
        return self._command

    def available(self) -> bool:
        return self._command is not None

    def _require(self) -> str:
        if not self._command:
            raise OcrEngineUnavailable(
                "Tesseract no está instalado en el servidor. "
                "Instale el paquete del sistema (dnf install tesseract tesseract-langpack-spa) "
                "o configure SCAN_OCR_TESSERACT_CMD."
            )
        return self._command

    # -- lectura ----------------------------------------------------------------

    def read(
        self,
        image: np.ndarray,
        *,
        whitelist: str,
        lang: str = "spa+eng",
        psm_modes: tuple[int, ...] = (6, 11),
    ) -> list[OcrReading]:
        command = self._require()
        png = encode_png(image)
        resolved_lang = self._resolve_lang(lang)

        readings: list[OcrReading] = []
        with tempfile.TemporaryDirectory(prefix="sac-scan-") as tmpdir:
            source = Path(tmpdir) / "frame.png"
            source.write_bytes(png)
            for psm in psm_modes:
                tsv = self._run(
                    command,
                    source,
                    whitelist=whitelist,
                    lang=resolved_lang,
                    psm=psm,
                )
                reading = self._parse_tsv(tsv)
                if reading is not None:
                    readings.append(reading)
        return readings

    def read_words(
        self,
        image: np.ndarray,
        *,
        whitelist: str,
        lang: str = "spa+eng",
        psm_modes: tuple[int, ...] = (6, 11),
    ) -> list[OcrWord]:
        """
        Palabras sueltas con su caja en la imagen, para extractores por anclas.

        Usa un solo modo de segmentación (el primero configurado): recorrer
        varios psm duplicaría palabras en posiciones casi iguales.
        """
        command = self._require()
        png = encode_png(image)
        resolved_lang = self._resolve_lang(lang)
        psm = psm_modes[0] if psm_modes else 11

        with tempfile.TemporaryDirectory(prefix="sac-scan-") as tmpdir:
            source = Path(tmpdir) / "frame.png"
            source.write_bytes(png)
            tsv = self._run(
                command,
                source,
                whitelist=whitelist,
                lang=resolved_lang,
                psm=psm,
            )
        return self._parse_tsv_words(tsv)

    def _run(
        self,
        command: str,
        source: Path,
        *,
        whitelist: str,
        lang: str,
        psm: int,
    ) -> str:
        args = [
            command,
            str(source),
            "stdout",
            "-l",
            lang,
            "--psm",
            str(psm),
            "-c",
            f"tessedit_char_whitelist={whitelist}",
            "tsv",
        ]
        try:
            completed = subprocess.run(  # noqa: S603 - comando fijo, sin shell
                args,
                capture_output=True,
                timeout=CALL_TIMEOUT_SECONDS,
                check=False,
                env=self._env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise OcrEngineUnavailable(f"Tesseract no se pudo ejecutar: {exc}") from exc

        if completed.returncode != 0:
            raise OcrEngineUnavailable(
                f"Tesseract terminó con código {completed.returncode}: "
                f"{completed.stderr.decode('utf-8', 'ignore')[:200]}"
            )

        return completed.stdout.decode("utf-8", "ignore")

    def _env(self) -> dict[str, str]:
        """Entorno de la invocación, con el tessdata configurable."""
        env = dict(os.environ)
        if self._tessdata_dir:
            env["TESSDATA_PREFIX"] = self._tessdata_dir
        return env

    def languages(self) -> tuple[str, ...]:
        """Idiomas que el host tiene instalados (cacheado)."""
        if self._languages is not None:
            return self._languages
        if not self._command:
            self._languages = ()
            return self._languages
        try:
            completed = subprocess.run(  # noqa: S603 - comando fijo, sin shell
                [self._command, "--list-langs"],
                capture_output=True,
                timeout=CALL_TIMEOUT_SECONDS,
                check=False,
                env=self._env(),
            )
        except (OSError, subprocess.TimeoutExpired):
            self._languages = ()
            return self._languages

        if completed.returncode != 0:
            self._languages = ()
            return self._languages

        lines = completed.stdout.decode("utf-8", "ignore").splitlines()
        found = tuple(
            line.strip()
            for line in lines[1:]
            if line.strip() and not line.startswith("List of available")
        )
        self._languages = found
        return self._languages

    def _resolve_lang(self, lang: str) -> str:
        """
        Ajusta el idioma pedido a los que realmente están instalados.

        Pedir ``spa+eng`` en un host sin el paquete de inglés hace que
        Tesseract degrade la lectura; es mejor quedarse con los que hay.
        """
        available = self.languages()
        if not available:
            return lang
        requested = [part.strip() for part in lang.split("+") if part.strip()]
        usable = [part for part in requested if part in available]
        if usable:
            return "+".join(usable)
        return available[0]

    @staticmethod
    def _parse_tsv(payload: str) -> OcrReading | None:
        """Lee la salida TSV de Tesseract y promedia la confianza por palabra."""
        words: list[str] = []
        confidences: list[float] = []

        for line in payload.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) < 12:
                continue
            level = parts[0].strip()
            if level != "5":
                continue
            text = parts[11].strip()
            if not text:
                continue
            try:
                confidence = float(parts[10])
            except ValueError:
                confidence = -1.0
            if confidence < 0:
                continue
            words.append(text)
            confidences.append(confidence)

        if not words:
            return None

        text = " ".join(words).strip()
        if not text:
            return None
        average = sum(confidences) / len(confidences)
        return OcrReading(
            text=text, confidence=max(0.0, min(1.0, average / 100.0)), engine="tesseract"
        )

    @staticmethod
    def _parse_tsv_words(payload: str) -> list[OcrWord]:
        """Lee el TSV y devuelve cada palabra con su caja (left, top, w, h)."""
        words: list[OcrWord] = []
        for line in payload.splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) < 12:
                continue
            if parts[0].strip() != "5":
                continue
            text = parts[11].strip()
            if not text:
                continue
            try:
                confidence = float(parts[10])
            except ValueError:
                confidence = -1.0
            if confidence < 0:
                continue
            try:
                box = (
                    int(float(parts[6])),
                    int(float(parts[7])),
                    int(float(parts[8])),
                    int(float(parts[9])),
                )
            except ValueError:
                continue
            words.append(
                OcrWord(
                    text=text,
                    confidence=max(0.0, min(1.0, confidence / 100.0)),
                    box=box,
                    engine="tesseract",
                )
            )
        return words


def build_engine() -> TesseractEngine:
    """Construye el motor usando la configuración del entorno."""
    command = os.getenv("SCAN_OCR_TESSERACT_CMD", "").strip()
    tessdata = os.getenv("SCAN_OCR_TESSDATA_DIR", "").strip()
    return TesseractEngine(command or None, tessdata or None)
