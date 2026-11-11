"""
Tests F5: configuración (validador de storage) y tipo datetime UTC naive.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from src.core.config import Settings
from src.core.datetime_type import UtcNaiveDateTime, to_naive_utc

# ---------------------------------------------------------------------------
# Validador de storage
# ---------------------------------------------------------------------------


def test_storage_provider_desconocido_rechazado() -> None:
    with pytest.raises(ValidationError):
        Settings(STORAGE_PROVIDER="ftp")


def test_storage_local_exige_ruta() -> None:
    with pytest.raises(ValidationError):
        Settings(STORAGE_PROVIDER="local", LOCAL_STORAGE_PATH="   ")


def test_storage_supabase_exige_url_clave_y_bucket() -> None:
    with pytest.raises(ValidationError):
        Settings(STORAGE_PROVIDER="supabase")
    with pytest.raises(ValidationError):
        Settings(
            STORAGE_PROVIDER="supabase",
            SUPABASE_URL="https://proyecto.supabase.co",
            SUPABASE_KEY="",
            BUCKET_NAME_SUPABASE="bucket",
        )
    with pytest.raises(ValidationError):
        Settings(
            STORAGE_PROVIDER="supabase",
            SUPABASE_URL="https://proyecto.supabase.co",
            SUPABASE_KEY="clave",
            BUCKET_NAME_SUPABASE="  ",
        )


def test_storage_supabase_rechaza_endpoint_de_almacenamiento() -> None:
    with pytest.raises(ValidationError):
        Settings(
            STORAGE_PROVIDER="supabase",
            SUPABASE_URL="https://abc.supabase.co/storage/v1",
            SUPABASE_KEY="clave",
            BUCKET_NAME_SUPABASE="bucket",
        )


def test_storage_supabase_config_valida() -> None:
    settings = Settings(
        STORAGE_PROVIDER="supabase",
        SUPABASE_URL="https://proyecto.supabase.co",
        SUPABASE_KEY="clave",
        BUCKET_NAME_SUPABASE="bucket",
    )
    assert settings.STORAGE_PROVIDER == "supabase"


def test_storage_local_config_valida_y_is_local() -> None:
    settings = Settings(STORAGE_PROVIDER="local", ENVIRONMENT="local")
    assert settings.is_local is True
    assert Settings(ENVIRONMENT="production").is_local is False


# ---------------------------------------------------------------------------
# UtcNaiveDateTime
# ---------------------------------------------------------------------------


def test_to_naive_utc_conserva_naive_y_convierte_aware() -> None:
    from datetime import timezone

    naive = datetime(2026, 8, 17, 12, 0)
    assert to_naive_utc(naive) is naive
    assert to_naive_utc(None) is None

    caracas = naive.replace(tzinfo=timezone(timedelta(hours=-4)))
    # 12:00 -04:00 = 16:00 UTC naive
    assert to_naive_utc(caracas) == datetime(2026, 8, 17, 16, 0)


def test_type_decorator_bind_y_result() -> None:
    decorator = UtcNaiveDateTime()

    naive = datetime(2026, 8, 17, 12, 0)
    assert decorator.process_bind_param(naive, dialect=None) is naive
    assert decorator.process_bind_param(None, dialect=None) is None

    # Lectura: naive de la BD → instante UTC explícito.
    assert decorator.process_result_value(naive, dialect=None) == naive.replace(tzinfo=UTC)
    assert decorator.process_result_value(None, dialect=None) is None

    offset = datetime(2026, 8, 17, 8, 0, tzinfo=timezone(timedelta(hours=-4)))
    assert decorator.process_result_value(offset, dialect=None) == datetime(
        2026, 8, 17, 12, 0, tzinfo=UTC
    )
