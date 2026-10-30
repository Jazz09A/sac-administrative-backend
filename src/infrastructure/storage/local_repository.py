import mimetypes
from pathlib import Path

from src.core.image_type import sniff_image_content_type


def _resolve_content_type(key: str, data: bytes) -> str:
    """Content-type del archivo almacenado.

    Prioriza el tipo real sniffeado (misma regla que usa la subida) y solo
    cae a la extension del nombre cuando el contenido no es una imagen.
    """
    try:
        return sniff_image_content_type(data)
    except ValueError:
        guessed, _ = mimetypes.guess_type(key)
        return guessed or "application/octet-stream"


class LocalFileStorageRepository:
    """Persist files on the local disk for on-premise LAN deployments."""

    def __init__(self, base_path: str | Path, public_base_url: str = "/api/v1/files") -> None:
        self.base_path = Path(base_path).resolve()
        self.public_base_url = public_base_url.rstrip("/")

    def _resolve_key(self, key: str) -> Path:
        relative = Path(key)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Clave de almacenamiento invalida")
        destination = (self.base_path / relative).resolve()
        try:
            destination.relative_to(self.base_path)
        except ValueError as exc:
            raise ValueError("Clave de almacenamiento invalida") from exc
        return destination

    async def upload(self, file_data: bytes, key: str, content_type: str) -> str:
        del content_type
        destination = self._resolve_key(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(file_data)
        return key

    async def delete(self, key: str) -> bool:
        destination = self._resolve_key(key)
        if destination.is_file():
            destination.unlink()
        return True

    async def read(self, key: str) -> tuple[bytes, str]:
        """Lee un archivo almacenado y devuelve (bytes, content-type).

        Reusa `_resolve_key`, asi que una clave con ".." o absoluta se
        rechaza igual que en la subida y nunca se sale de `base_path`.
        """
        destination = self._resolve_key(key)
        if not destination.is_file():
            raise FileNotFoundError(key)
        data = destination.read_bytes()
        return data, _resolve_content_type(key, data)

    def get_public_url(self, key: str) -> str:
        return f"{self.public_base_url}/{key.lstrip('/')}"
