"""
Regresión BUG 1 + BUG 2 (flujo completo de foto de visita).

- BUG 1: con STORAGE_PROVIDER=local la validación de bucket NO debe exigir
  BUCKET_NAME_S3 (ni ningún bucket). El resto de providers sí lo exigen.
- BUG 2: la foto que sube POST /api/v1/visits/ debe poder descargarse
  después por GET /api/v1/files/{key} con los mismos bytes.
"""

from __future__ import annotations

import base64
import os
import sys
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from src.api.v1 import visits as visits_module
from src.api.v1.files import router as files_router
from src.api.v1.visits import router as visits_router
from src.core.config import Settings, get_settings
from src.core.database import get_db
from src.core.security import CurrentUser, get_current_user
from src.models.contributor import Contributor, ContributorType
from src.models.photo import Photo
from src.models.visit import Visit

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


class _State:
    def __init__(self) -> None:
        self.contributor: Contributor | None = None
        self.visit: Visit | None = None
        self.photos: list[Photo] = []


class _FakeSession:
    """Sustituye a AsyncSession: solo se usan add()/flush() en este flujo."""

    def __init__(self) -> None:
        self.state = _State()
        self.added: list[Any] = []

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None


class _FakeContributorRepository:
    def __init__(self, session: _FakeSession) -> None:
        self._state = session.state

    async def get_or_create_by_cedula(
        self,
        cedula: str,
        *,
        name: str | None = None,
        rif: str | None = None,
    ) -> Contributor:
        contributor = Contributor(
            id=1,
            cedula=cedula.strip(),
            name=(name or "").strip() or None,
            rif=(rif or "").strip() or None,
            type=ContributorType.NATURAL,
        )
        self._state.contributor = contributor
        return contributor


class _FakeFiscalRepository:
    def __init__(self, session: _FakeSession) -> None:
        del session

    async def get_by_id(self, fiscal_id: int) -> None:
        return None

    async def get_by_external_id(self, external_id: str) -> None:
        return None


class _FakeVisitRepository:
    def __init__(self, session: _FakeSession) -> None:
        self._state = session.state

    async def allocate_next_ticket(self, entry_date: date) -> str:
        return f"T-{entry_date.strftime('%Y%m%d')}-0001"

    async def create(self, visit_data: dict, responsible_snapshot: str) -> Visit:
        del responsible_snapshot
        visit = Visit(**visit_data)
        if self._state.contributor is not None:
            visit.contributor = self._state.contributor
        self._state.visit = visit
        return visit

    async def get(self, visit_id: UUID) -> Visit | None:
        visit = self._state.visit
        if visit is not None and visit.id == visit_id:
            return visit
        return None


class _FakePhotoRepository:
    def __init__(self, session: _FakeSession) -> None:
        self._state = session.state

    async def create(
        self,
        visit_id: UUID,
        object_key: str,
        *,
        bucket: str | None = None,
        content_type: str | None = None,
        original_filename: str | None = None,
        size: int | None = None,
    ) -> Photo:
        photo = Photo(
            id=len(self._state.photos) + 1,
            visit_id=visit_id,
            object_key=object_key,
            bucket=bucket,
            content_type=content_type,
            original_filename=original_filename,
            size=size,
        )
        self._state.photos.append(photo)
        return photo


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
        # Sin bucket: en local no debe hacer falta (regresión BUG 1).
        "BUCKET_NAME_S3": "",
        "BUCKET_NAME_SUPABASE": "",
    }
    payload.update(overrides)
    return Settings(**payload)  # type: ignore[arg-type]


@pytest.fixture
def storage_root(tmp_path: Path) -> Path:
    root = tmp_path / "storage"
    root.mkdir()
    return root


@pytest.fixture
def client(tmp_path: Path, storage_root: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(visits_module, "PostgresContributorRepository", _FakeContributorRepository)
    monkeypatch.setattr(visits_module, "PostgresFiscalRepository", _FakeFiscalRepository)
    monkeypatch.setattr(visits_module, "PostgresVisitRepository", _FakeVisitRepository)
    monkeypatch.setattr(visits_module, "PostgresPhotoRepository", _FakePhotoRepository)

    session = _FakeSession()

    app = FastAPI()
    app.include_router(visits_router, prefix="/api/v1/visits")
    app.include_router(files_router, prefix="/api/v1/files")
    app.dependency_overrides[get_settings] = lambda: _settings(storage_root)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        person_id="V00000000", role="admin"
    )
    return TestClient(app)


def _upload_photo(client: TestClient, **extra: str) -> Any:
    data = {
        "contributor_cedula": "V11111111",
        "department": "Operaciones",
    }
    data.update(extra)
    return client.post(
        "/api/v1/visits/",
        data=data,
        files={"photo": ("photo.png", PNG_BYTES, "image/png")},
    )


def test_post_visit_with_local_provider_does_not_require_bucket(client: TestClient) -> None:
    """Regresión BUG 1: con storage local no se puede exigir BUCKET_NAME_S3."""
    response = _upload_photo(client)

    assert response.status_code == 201, response.text
    assert "Configuracion incompleta" not in response.text


def test_post_visit_returns_public_url_that_can_be_downloaded(
    client: TestClient, storage_root: Path
) -> None:
    """Regresión BUG 2: la foto persistida se puede bajar por /api/v1/files/{key}."""
    response = _upload_photo(client)

    assert response.status_code == 201, response.text
    payload = response.json()
    photo_url = payload["photos"][0]["photo_url"]
    assert photo_url.startswith("/api/v1/files/")

    stored = storage_root / photo_url[len("/api/v1/files/") :]
    assert stored.is_file()

    download = client.get(photo_url)

    assert download.status_code == 200
    assert download.content == PNG_BYTES
    assert download.headers["content-type"].startswith("image/png")


def test_post_visit_s3_provider_still_requires_bucket(
    tmp_path: Path, storage_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El requisito de bucket se mantiene para providers que sí lo necesitan."""
    monkeypatch.setattr(visits_module, "PostgresContributorRepository", _FakeContributorRepository)
    monkeypatch.setattr(visits_module, "PostgresFiscalRepository", _FakeFiscalRepository)
    monkeypatch.setattr(visits_module, "PostgresVisitRepository", _FakeVisitRepository)
    monkeypatch.setattr(visits_module, "PostgresPhotoRepository", _FakePhotoRepository)

    app = FastAPI()
    app.include_router(visits_router, prefix="/api/v1/visits")
    app.dependency_overrides[get_settings] = lambda: _settings(
        storage_root, STORAGE_PROVIDER="s3", BUCKET_NAME_S3=""
    )
    app.dependency_overrides[get_db] = lambda: _FakeSession()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        person_id="V00000000", role="admin"
    )
    client = TestClient(app)

    response = _upload_photo(client)

    assert response.status_code == 500
    assert "BUCKET_NAME_S3" in response.text


# --- Contrato de la resolucion de bucket (condicional al provider) -----------


def test_resolve_photo_bucket_local_does_not_require_bucket(storage_root: Path) -> None:
    settings = _settings(storage_root, BUCKET_NAME_S3="")

    assert visits_module._resolve_photo_bucket(settings) is None


def test_resolve_photo_bucket_s3_requires_its_bucket(storage_root: Path) -> None:
    settings = _settings(storage_root, STORAGE_PROVIDER="s3", BUCKET_NAME_S3="")

    with pytest.raises(HTTPException) as exc:
        visits_module._resolve_photo_bucket(settings)

    assert exc.value.status_code == 500
    assert "BUCKET_NAME_S3" in exc.value.detail


def test_resolve_photo_bucket_s3_returns_bucket(storage_root: Path) -> None:
    settings = _settings(storage_root, STORAGE_PROVIDER="s3", BUCKET_NAME_S3="fotos-s3")

    assert visits_module._resolve_photo_bucket(settings) == "fotos-s3"


def test_resolve_photo_bucket_supabase_requires_its_bucket(storage_root: Path) -> None:
    settings = _settings(
        storage_root,
        STORAGE_PROVIDER="supabase",
        SUPABASE_URL="https://example.supabase.co",
        SUPABASE_KEY="key",
        BUCKET_NAME_SUPABASE="fotos",
    )
    # El validador de Settings ya exige BUCKET_NAME_SUPABASE para supabase;
    # se vacia despues para comprobar la guarda del endpoint.
    settings.BUCKET_NAME_SUPABASE = ""

    with pytest.raises(HTTPException) as exc:
        visits_module._resolve_photo_bucket(settings)

    assert exc.value.status_code == 500
    assert "BUCKET_NAME_SUPABASE" in exc.value.detail


def test_resolve_photo_bucket_supabase_returns_bucket(storage_root: Path) -> None:
    settings = _settings(
        storage_root,
        STORAGE_PROVIDER="supabase",
        SUPABASE_URL="https://example.supabase.co",
        SUPABASE_KEY="key",
        BUCKET_NAME_SUPABASE="fotos",
    )

    assert visits_module._resolve_photo_bucket(settings) == "fotos"
