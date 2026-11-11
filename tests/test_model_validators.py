"""
Tests F5: validadores de modelos de visitas, contribuyentes y áreas.

Reglas puras de los schemas (sin BD): normalización de campos opcionales,
rechazo de RIF temporal y estados de cierre.
"""

from __future__ import annotations

import os
import sys
from datetime import date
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

from src.models.area import AreaCreate, AreaUpdate
from src.models.contributor import ContributorCreate, ContributorUpdate
from src.models.visit import (
    VisitClose,
    VisitCreate,
    VisitIntake,
    VisitStatus,
    _as_utc,
    format_ticket_no,
    visit_duration_metrics,
)

# ---------------------------------------------------------------------------
# Visitas
# ---------------------------------------------------------------------------


def test_visit_create_exige_cedula_y_departamento() -> None:
    with pytest.raises(ValidationError):
        VisitCreate(contributor_cedula="   ", department="Finanzas")
    with pytest.raises(ValidationError):
        VisitCreate(contributor_cedula="V12345678", department="  ")


def test_visit_create_normaliza_espacios() -> None:
    visit = VisitCreate(contributor_cedula="  V12345678  ", department="  Finanzas ")
    assert visit.contributor_cedula == "V12345678"
    assert visit.department == "Finanzas"


def test_visit_create_opcionales_en_blanco_son_none() -> None:
    visit = VisitCreate(
        contributor_cedula="V12345678",
        department="Finanzas",
        contributor_name="   ",
        responsible_person="",
        reason="  ",
    )
    assert visit.contributor_name is None
    assert visit.responsible_person is None
    assert visit.reason is None


def test_visit_create_rechaza_rif_temporal() -> None:
    with pytest.raises(ValidationError):
        VisitCreate(
            contributor_cedula="V12345678",
            department="Finanzas",
            contributor_rif="TEMP-001",
        )


def test_visit_intake_exige_nombre_y_motivo() -> None:
    with pytest.raises(ValidationError):
        VisitIntake(name="   ", reason="Motivo")
    with pytest.raises(ValidationError):
        VisitIntake(name="Nombre", reason="  ")
    with pytest.raises(ValidationError):
        VisitIntake(name="Nombre", reason="Motivo", rif="TEMP-9")


def test_visit_close_rechaza_estado_fuera_de_cierre() -> None:
    with pytest.raises(ValidationError):
        VisitClose(status=VisitStatus.ESPERA)
    assert VisitClose(status=VisitStatus.ATENDIDO).status == VisitStatus.ATENDIDO


def test_format_ticket_no_rellena_secuencia() -> None:
    assert format_ticket_no(date(2026, 8, 17), 3) == "T-20260817-0003"


def test_as_utc_trata_naive_como_utc() -> None:
    from datetime import UTC, datetime

    naive = datetime(2026, 8, 17, 12, 0)
    assert _as_utc(naive) == naive.replace(tzinfo=UTC)
    assert _as_utc(None) is None


def test_visit_duration_metrics_sin_timestamps_devuelve_none() -> None:
    metrics = visit_duration_metrics(
        entry_date=date(2026, 8, 17),
        entry_time=__import__("datetime").time(8, 0),
        called_at=None,
        closed_at=None,
        exit_at=None,
    )
    assert metrics == {"wait_seconds": None, "attention_seconds": None, "stay_seconds": None}


# ---------------------------------------------------------------------------
# Contribuyentes
# ---------------------------------------------------------------------------


def test_contributor_create_normaliza_y_rechaza_temporal() -> None:
    contributor = ContributorCreate(
        type="persona natural", name="  María Pérez ", cedula="  V12345678 "
    )
    assert contributor.name == "María Pérez"
    assert contributor.cedula == "V12345678"

    # Opcionales en blanco → None
    blank = ContributorCreate(type="juridica", name="X", rif="   ")
    assert blank.rif is None

    with pytest.raises(ValidationError):
        ContributorCreate(type="natural", name="X", rif="TEMP-001")


def test_contributor_update_mismas_reglas() -> None:
    blank = ContributorUpdate(name="   ")
    assert blank.name is None
    with pytest.raises(ValidationError):
        ContributorUpdate(rif="TEMP-001")


# ---------------------------------------------------------------------------
# Áreas
# ---------------------------------------------------------------------------


def test_area_create_description_en_blanco_es_none() -> None:
    area = AreaCreate(name="Finanzas", description="   ")
    assert area.description is None
    assert AreaCreate(name="Finanzas").description is None


def test_area_update_description_en_blanco_son_none() -> None:
    update = AreaUpdate(description="  ")
    assert update.description is None
    assert update.model_dump(exclude_unset=True) == {"description": None}
