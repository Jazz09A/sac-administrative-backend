"""
Endurecimiento de runtime: MySQL opcional, health readiness, middleware de
barra final tolerante y runner de migraciones Alembic.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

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

from src.core import migrations, mysql_database
from src.core.config import Settings
from src.core.health import database_is_ready
from src.core.slash_middleware import SlashNormalizeMiddleware


# ---------------------------------------------------------------------------
# MySQL opcional
# ---------------------------------------------------------------------------


def _settings(**overrides: object) -> Settings:
    payload: dict[str, object] = {
        "DATABASE_URL": "postgresql+asyncpg://u:p@localhost/db",
        "SECRET_KEY": "k" * 32,
        "AUTH_PERSON_ID": "V12345678",
        "AUTH_PASSWORD": "ClaveSegura123!",
        "ADMIN_EMAIL": "admin@local",
        "MYSQL_DATABASE_URL": None,
    }
    payload.update(overrides)
    return Settings(**payload)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_mysql_sin_url_falla_con_mensaje_claro(monkeypatch) -> None:
    monkeypatch.setattr(mysql_database, "settings", _settings())
    monkeypatch.setattr(mysql_database, "_mysql_session_factory", None)

    with pytest.raises(RuntimeError, match="MYSQL_DATABASE_URL"):
        async with mysql_database.get_mysql_session():
            pass  # pragma: no cover


@pytest.mark.asyncio
async def test_get_mysql_db_responde_503_sin_url(monkeypatch) -> None:
    monkeypatch.setattr(mysql_database, "settings", _settings())
    monkeypatch.setattr(mysql_database, "_mysql_session_factory", None)

    dependency = mysql_database.get_mysql_db()
    with pytest.raises(HTTPException) as exc:
        await anext(dependency)
    assert exc.value.status_code == 503
    assert "MYSQL_DATABASE_URL" in exc.value.detail


def test_mysql_url_se_normaliza_a_dialecto_async(monkeypatch) -> None:
    settings = _settings(
        MYSQL_DATABASE_URL="mysql://user:pass@db.local:3307/fiscales?sslaccept=strict"
    )
    monkeypatch.setattr(mysql_database, "settings", settings)
    url, require_ssl = mysql_database._build_mysql_async_url(settings.MYSQL_DATABASE_URL)
    assert url.drivername == "mysql+asyncmy"
    assert require_ssl is True
    assert "sslaccept" not in url.query


# ---------------------------------------------------------------------------
# Middleware de barra final
# ---------------------------------------------------------------------------


def _slash_app() -> FastAPI:
    app = FastAPI()

    @app.get("/items")
    async def items():
        return {"items": []}

    app.add_middleware(SlashNormalizeMiddleware)
    return app


def test_slash_middleware_atiende_variante_sin_redireccion() -> None:
    client = TestClient(_slash_app(), follow_redirects=False)

    assert client.get("/items").status_code == 200
    with_slash = client.get("/items/")
    assert with_slash.status_code == 200
    assert with_slash.json() == {"items": []}


def test_slash_middleware_no_oculta_404() -> None:
    client = TestClient(_slash_app(), follow_redirects=False)

    assert client.get("/no-existe").status_code == 404
    assert client.get("/no-existe/").status_code == 404


# ---------------------------------------------------------------------------
# /health y /health/ready
# ---------------------------------------------------------------------------


class _FakeConn:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def execute(self, statement):
        if self.error:
            raise self.error
        return None


class _FakeConnect:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def __aenter__(self):
        return _FakeConn(self.error)

    async def __aexit__(self, *exc_info):
        return False


class _FakeEngine:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    def connect(self):
        return _FakeConnect(self.error)


@pytest.mark.asyncio
async def test_health_ready_ok() -> None:
    assert await database_is_ready(_FakeEngine()) is True


@pytest.mark.asyncio
async def test_health_ready_falla_si_postgres_no_responde() -> None:
    engine = _FakeEngine(RuntimeError("sin conexión"))
    assert await database_is_ready(engine) is False


# ---------------------------------------------------------------------------
# Migraciones
# ---------------------------------------------------------------------------


def test_alembic_config_apunta_a_directorio_existente() -> None:
    cfg = migrations._alembic_config()
    script_location = cfg.get_main_option("script_location")
    assert script_location
    assert Path(script_location).is_dir()


def test_upgrade_sync_marca_baseline_si_bd_existente_sin_alembic(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    class _Inspector:
        def get_table_names(self):
            return ["users", "visit"]

    monkeypatch.setattr(migrations, "inspect", lambda conn: _Inspector())
    monkeypatch.setattr(
        migrations.command, "stamp", lambda cfg, rev: calls.append(("stamp", rev))
    )
    monkeypatch.setattr(
        migrations.command, "upgrade", lambda cfg, rev: calls.append(("upgrade", rev))
    )

    migrations._upgrade_sync(object())

    assert calls == [("stamp", "0001_initial"), ("upgrade", "head")]


def test_upgrade_sync_no_marca_baseline_si_bd_vacia(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    class _Inspector:
        def get_table_names(self):
            return []

    monkeypatch.setattr(migrations, "inspect", lambda conn: _Inspector())
    monkeypatch.setattr(
        migrations.command, "stamp", lambda cfg, rev: calls.append(("stamp", rev))
    )
    monkeypatch.setattr(
        migrations.command, "upgrade", lambda cfg, rev: calls.append(("upgrade", rev))
    )

    migrations._upgrade_sync(object())

    assert calls == [("upgrade", "head")]


def test_upgrade_sync_no_marca_baseline_si_ya_hay_alembic_version(monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    class _Inspector:
        def get_table_names(self):
            return ["users", "alembic_version"]

    monkeypatch.setattr(migrations, "inspect", lambda conn: _Inspector())
    monkeypatch.setattr(
        migrations.command, "stamp", lambda cfg, rev: calls.append(("stamp", rev))
    )
    monkeypatch.setattr(
        migrations.command, "upgrade", lambda cfg, rev: calls.append(("upgrade", rev))
    )

    migrations._upgrade_sync(object())

    assert calls == [("upgrade", "head")]


def test_settings_documentacion_solo_local() -> None:
    assert _settings(ENVIRONMENT="local").is_local is True
    assert _settings(ENVIRONMENT="production").is_local is False
