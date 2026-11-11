"""
Tests F1: áreas y adscripción funcionario → área.

Los CRUD tocan la AsyncSession real; aquí se prueban las reglas puras y los
schemas, siguiendo el patrón del resto de la suite (fakes a nivel repositorio).
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.models.area import AreaCreate, AreaUpdate, UserAreaIn, UserAssignmentPublic
from src.services.visit_service import resolve_queue_department

# ---------------------------------------------------------------------------
# Schemas de área
# ---------------------------------------------------------------------------


def test_area_create_recorta_y_rechaza_nombre_vacio() -> None:
    assert AreaCreate(name="  Finanzas  ", description="  Depto. ").name == "Finanzas"

    with pytest.raises(ValidationError):
        AreaCreate(name="   ")

    # description es opcional: solo espacios → None (convención blank_optional_text)
    assert AreaCreate(name="Finanzas", description="   ").description is None


def test_area_update_sin_campo_no_cambia_nada() -> None:
    payload = AreaUpdate()
    assert payload.model_dump(exclude_unset=True) == {}

    partial = AreaUpdate(name="Contabilidad")
    assert partial.model_dump(exclude_unset=True) == {"name": "Contabilidad"}


def test_area_update_nombre_solo_espacios_se_normaliza_a_none() -> None:
    """PATCH con espacios = campo no provisto (convención del repo)."""
    update = AreaUpdate(name="   ")
    assert update.name is None
    assert update.model_dump(exclude_unset=True) == {"name": None}


def test_user_area_in_rechaza_area_id_cero() -> None:
    with pytest.raises(ValidationError):
        UserAreaIn(area_id=0)


def test_user_assignment_public_acepta_sin_area() -> None:
    user_id = uuid4()
    row = UserAssignmentPublic.model_validate(
        {
            "user_id": user_id,
            "person_id": "V10000000",
            "full_name": "Funcionario Demo",
            "role": "officer",
            "is_active": True,
            "area_id": None,
            "area_name": None,
        }
    )
    assert row.user_id == user_id
    assert row.area_name is None


# ---------------------------------------------------------------------------
# Regla de negocio: el área adscrita manda
# ---------------------------------------------------------------------------


def test_resuelve_cola_con_area_adscrita_ignora_cliente() -> None:
    """El funcionario adscrito no puede abrir la cola de otra área."""
    assert resolve_queue_department(user_area_name="Finanzas", requested="Legal") == "Finanzas"


def test_resuelve_cola_sin_adcripcion_respeta_cliente() -> None:
    """Admin/manager sin área: se respeta lo que pida el cliente."""
    assert resolve_queue_department(user_area_name=None, requested="Legal") == "Legal"
    assert resolve_queue_department(user_area_name=None, requested=None) is None


def test_resuelve_cola_con_adcripcion_vacia_respeta_cliente() -> None:
    """Adscripción vacía/solo espacios se trata como sin adscripción."""
    assert resolve_queue_department(user_area_name="   ", requested="Legal") == "Legal"
    assert resolve_queue_department(user_area_name="", requested=None) is None


def test_resuelve_cola_recorta_adcripcion() -> None:
    assert resolve_queue_department(user_area_name=" Finanzas ", requested="Legal") == "Finanzas"
