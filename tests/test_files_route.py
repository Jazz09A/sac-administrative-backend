"""
Regresión BUG 2: la ruta que sirve las fotos del storage local.

Contratos verificados aquí:
- GET /api/v1/files/{key} devuelve los bytes con el content-type correcto.
- 404 si el archivo no existe.
- Las claves con ".." o absolutas se rechazan (400) y nunca leen fuera
  de LOCAL_STORAGE_PATH.
- La ruta NO exige JWT: el frontend consume las fotos con `<img src=...>`,
  que no puede enviar `Authorization: Bearer`.
"""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from src.api.v1.files import router as files_router
from src.core.config import Settings, get_settings
from src.infrastructure.storage.local_repository import LocalFileStorageRepository

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
SECRET_TEXT = b"TOP-SECRET-OUTSIDE-STORAGE"


def _settings(storage_root: Path, **overrides: object) -> Settings:
    payload: dict[str, object] = {
        "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
        "MYSQL_DATABASE_URL": "mysql+asyncmy://u:p@localhost/db",
        "SECRET_KEY": "k" * 32,
        "AUTH_PERSON_ID": "V12345678",
        "AUTH_PASSWORD": "password1",
        "ADMIN_EMAIL": "admin@local",
        "STORAGE_PROVIDER": "local",
        "LOCAL_STORAGE_PATH": str(storage_root),
        "LOCAL_STORAGE_PUBLIC_URL": "/api/v1/files",
    }
    payload.update(overrides)
    return Settings(**payload)  # type: ignore[arg-type]


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    root = tmp_path / "storage"
    root.mkdir()
    return root


@pytest.fixture
def client(storage_root: Path) -> TestClient:
    app = FastAPI()
    app.include_router(files_router, prefix="/api/v1/files")
    app.dependency_overrides[get_settings] = lambda: _settings(storage_root)
    return TestClient(app)


# --- Contrato HTTP ------------------------------------------------------------


def test_get_file_returns_bytes_and_content_type(client: TestClient, storage_root: Path) -> None:
    key = "sac-administrative/sac-visits/visit-1/photo.png"
    (storage_root / "sac-administrative" / "sac-visits" / "visit-1").mkdir(parents=True)
    (storage_root / "sac-administrative" / "sac-visits" / "visit-1" / "photo.png").write_bytes(
        PNG_BYTES
    )

    response = client.get(f"/api/v1/files/{key}")

    assert response.status_code == 200
    assert response.content == PNG_BYTES
    assert response.headers["content-type"].startswith("image/png")


def test_get_file_missing_returns_404(client: TestClient) -> None:
    response = client.get("/api/v1/files/sac-administrative/sac-visits/visit-1/nope.png")

    assert response.status_code == 404


def test_get_file_does_not_require_jwt(client: TestClient, storage_root: Path) -> None:
    """El frontend carga la foto con <img src>, que no puede mandar Bearer."""
    key = "sac-administrative/sac-visits/visit-2/photo.png"
    (storage_root / "sac-administrative" / "sac-visits" / "visit-2").mkdir(parents=True)
    (storage_root / "sac-administrative" / "sac-visits" / "visit-2" / "photo.png").write_bytes(
        PNG_BYTES
    )

    response = client.get(f"/api/v1/files/{key}")

    assert response.status_code == 200
    assert "authorization" not in {k.lower() for k in response.request.headers}


def test_get_file_rejects_relative_path_traversal(
    client: TestClient, tmp_path: Path, storage_root: Path
) -> None:
    """`..` no puede escapar de LOCAL_STORAGE_PATH."""
    (tmp_path / "secret.txt").write_bytes(SECRET_TEXT)

    response = client.get("/api/v1/files/%2e%2e%2Fsecret.txt")

    assert response.status_code in (400, 404)
    assert SECRET_TEXT not in response.content


def test_get_file_rejects_absolute_path_key(
    client: TestClient, tmp_path: Path, storage_root: Path
) -> None:
    """Una clave absoluta tampoco puede leer fuera de LOCAL_STORAGE_PATH."""
    response = client.get("/api/v1/files/%2Fetc%2Fpasswd")

    assert response.status_code in (400, 404)
    assert b"root:" not in response.content


# --- Contrato del repositorio -------------------------------------------------


@pytest.mark.asyncio
async def test_local_repository_read_returns_bytes_and_content_type(tmp_path: Path) -> None:
    repo = LocalFileStorageRepository(tmp_path)
    key = "sac-visits/abc/photo.png"
    await repo.upload(PNG_BYTES, key, "image/png")

    data, content_type = await repo.read(key)

    assert data == PNG_BYTES
    assert content_type == "image/png"


@pytest.mark.asyncio
async def test_local_repository_read_missing_file_raises(tmp_path: Path) -> None:
    repo = LocalFileStorageRepository(tmp_path)

    with pytest.raises(FileNotFoundError):
        await repo.read("sac-visits/abc/missing.png")


@pytest.mark.asyncio
async def test_local_repository_read_rejects_path_traversal(tmp_path: Path) -> None:
    repo = LocalFileStorageRepository(tmp_path)
    (tmp_path / "secret.txt").write_bytes(SECRET_TEXT)

    with pytest.raises(ValueError, match="invalida"):
        await repo.read("../secret.txt")

    with pytest.raises(ValueError, match="invalida"):
        await repo.read("/etc/passwd")
