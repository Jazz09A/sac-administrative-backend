"""
Seed de datos de demostración para desarrollo local (idempotente).

Uso:
    uv run python scripts/seed_demo_data.py
    uv run python scripts/seed_demo_data.py --reset
    uv run python scripts/seed_demo_data.py --no-photos
    uv run python scripts/seed_demo_data.py --database-url 'postgresql+asyncpg://sac:...@localhost:5433/sac'

Qué siembra:
    - 6 áreas (una inactiva, para probar `include_inactive` del admin)
    - 5 usuarios demo: gate `V19000001`, officers `V19000002`/`V19000003`,
      manager `V19000004`, user `V19000005` (misma clave demo para todos)
    - 4 fiscales locales
    - 12 contribuyentes: naturales, jurídicas, representante, gestor y uno
      creado en garita solo con cédula (sin nombre ni RIF)
    - ~48 visitas de los últimos 7 días con ticket, transiciones auditadas
      (incluye una reversión), bitácora y foto de evidencia

Idempotencia: cada visita sembrada lleva `file_number = SEED-*` y los demás
registros se buscan por su clave natural (cédula, RIF, person_id, external_id,
nombre de área). Volver a correr el script no duplica nada.

`--reset` borra **solo** lo sembrado por este script (visitas SEED-* con sus
transiciones/acciones/fotos, más los contribuyentes/usuarios/fiscales/áreas
demo). No toca al admin inicial ni datos reales.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import random
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

SEED_PREFIX = "SEED-"
DEMO_PASSWORD_DEFAULT = "DemoSac123!"
OBJECT_PREFIX = "sac-administrative/sac-visits"

# (nombre, descripción, activa)
AREAS: tuple[tuple[str, str, bool], ...] = (
    (
        "Atención al Contribuyente",
        "Recepción, orientación y control de acceso de visitantes.",
        True,
    ),
    ("Fiscalización", "Verificación de deberes formales y fiscalización.", True),
    ("Tributos Internos", "Declaraciones, pagos, solvencias y certificados.", True),
    ("Jurídico", "Consultas legales, recursos y representación.", True),
    ("Administración", "Compras, talento humano y servicios generales.", True),
    (
        "Aduanas",
        "Área desactivada: solo visible para el admin con include_inactive.",
        False,
    ),
)

# (person_id, nombre, email, rol, área adscrita)
USERS: tuple[tuple[str, str, str, str, str | None], ...] = (
    (
        "V19000001",
        "Luis Guanipa",
        "demo.gate@seniat.local",
        "portero",
        "Atención al Contribuyente",
    ),
    ("V19000002", "María Pérez", "demo.officer1@seniat.local", "fiscal", "Fiscalización"),
    (
        "V19000003",
        "Carlos Rivas",
        "demo.officer2@seniat.local",
        "fiscal",
        "Tributos Internos",
    ),
    ("V19000004", "Ana Torres", "demo.manager@seniat.local", "gerente", None),
    (
        "V19000005",
        "José Contreras",
        "demo.user@seniat.local",
        "fiscal",
        "Atención al Contribuyente",
    ),
    (
        "V19000006",
        "Rosa Martínez",
        "demo.coordinator@seniat.local",
        "coordinador",
        "Fiscalización",
    ),
    (
        "V19000007",
        "Pedro Mendoza",
        "demo.jefe@seniat.local",
        "jefe_division",
        None,
    ),
)

GATE_PERSON_ID = "V19000001"
GATE_NAME = "Luis Guanipa"
OFFICER_1 = ("V19000002", "María Pérez")
OFFICER_2 = ("V19000003", "Carlos Rivas")
OFFICER_3 = ("V19000005", "José Contreras")
OFFICERS: dict[str, str] = {
    OFFICER_1[0]: OFFICER_1[1],
    OFFICER_2[0]: OFFICER_2[1],
    OFFICER_3[0]: OFFICER_3[1],
}

# (external_id, nombre, person_id, email, group_id, supervisor_id, activo)
FISCALS: tuple[tuple[str, str, int, str, str, str | None, bool], ...] = (
    ("seed-fiscal-0001", "Pedro Salazar", 1001, "p.salazar@seniat.local", "G-FISC", None, True),
    ("seed-fiscal-0002", "Yolanda Medina", 1002, "y.medina@seniat.local", "G-FISC", "1001", True),
    ("seed-fiscal-0003", "Rafael Pineda", 1003, "r.pineda@seniat.local", "G-TRIB", None, True),
    (
        "seed-fiscal-0004",
        "Beatriz Colmenares",
        1004,
        "b.colmenares@seniat.local",
        "G-ADU",
        None,
        False,
    ),
)

# cedula, rif (prefijo, cuerpo de 8 dígitos) o None, nombre, tipo, ocupación
CONTRIBUTORS: tuple[dict[str, Any], ...] = (
    {
        "cedula": "V-12345678",
        "rif": ("V", "12345678"),
        "name": "María González",
        "type": "persona natural",
        "occupation": "Contadora pública",
        "phone": "0414-1234567",
        "email": "maria.gonzalez@example.com",
    },
    {
        "cedula": "V-19876543",
        "rif": ("V", "19876543"),
        "name": "José Rodríguez",
        "type": "persona natural",
        "occupation": "Abogado",
        "phone": "0424-7654321",
        "email": "jose.rodriguez@example.com",
    },
    {
        "cedula": "V-25478963",
        "rif": ("V", "25478963"),
        "name": "Carmen Díaz",
        "type": "persona natural",
        "occupation": "Ingeniera civil",
        "phone": "0412-9876543",
        "email": "carmen.diaz@example.com",
    },
    {
        "cedula": "E-8451236",
        "rif": ("E", "08451236"),
        "name": "Ahmed Karim",
        "type": "persona natural",
        "occupation": "Comerciante",
        "phone": "0416-4567891",
        "email": "ahmed.karim@example.com",
    },
    {
        "cedula": "V-14785236",
        "rif": ("V", "14785236"),
        "name": "Rosa Méndez",
        "type": "persona natural",
        "occupation": "Docente",
        "phone": "0426-1478523",
        "email": None,
    },
    {
        "cedula": "V-16543210",
        "rif": None,
        "name": "Luisana Bracho",
        "type": "representante",
        "occupation": "Representante legal",
        "phone": "0414-1654321",
        "email": None,
    },
    {
        "cedula": "V-20987654",
        "rif": None,
        "name": "Miguel Ochoa",
        "type": "gestor",
        "occupation": "Gestor de trámites",
        "phone": "0412-2098765",
        "email": None,
    },
    {
        "cedula": None,
        "rif": ("J", "30123456"),
        "name": "Inversiones La Trinidad, C.A.",
        "type": "juridica",
        "occupation": None,
        "phone": "0212-3012345",
        "email": "contacto@latrinidad.example.com",
    },
    {
        "cedula": None,
        "rif": ("J", "40598712"),
        "name": "Comercial Andina, C.A.",
        "type": "juridica",
        "occupation": None,
        "phone": "0212-4059871",
        "email": "contacto@andina.example.com",
    },
    {
        "cedula": None,
        "rif": ("J", "29876543"),
        "name": "Servicios Integrales Delta, C.A.",
        "type": "juridica",
        "occupation": None,
        "phone": "0212-2987654",
        "email": None,
    },
    {
        "cedula": None,
        "rif": ("J", "41234567"),
        "name": "Transporte El Rápido, C.A.",
        "type": "juridica",
        "occupation": None,
        "phone": "0212-4123456",
        "email": None,
    },
    {
        # Caso garita: la ficha nace solo con cédula, sin nombre ni RIF.
        "cedula": "V-20123456",
        "rif": None,
        "name": None,
        "type": "persona natural",
        "occupation": None,
        "phone": None,
        "email": None,
    },
)

_RIF_PREFIX_VALUES = {"V": 4, "E": 8, "J": 12, "P": 16, "G": 20, "C": 24}
_RIF_WEIGHTS = (3, 2, 7, 6, 5, 4, 3, 2)


def _rif(prefix: str, body: str) -> str:
    """RIF canónico con el dígito verificador módulo 11 de la SENIAT."""
    total = _RIF_PREFIX_VALUES[prefix]
    for weight, digit in zip(_RIF_WEIGHTS, body, strict=True):
        total += weight * int(digit)
    expected = 11 - (total % 11)
    if expected >= 10:
        expected = 0
    return f"{prefix}-{body}-{expected}"


def _contributor_key(definition: dict[str, Any]) -> str:
    """Clave natural del contribuyente: cédula o, si es jurídica, RIF."""
    if definition["cedula"]:
        return definition["cedula"]
    return _rif(*definition["rif"])


# RIF canónicos (con verificador) de las personas jurídicas demo.
KEY_LA_TRINIDAD = _rif("J", "30123456")
KEY_ANDINA = _rif("J", "40598712")
KEY_DELTA = _rif("J", "29876543")


def _venezuela_tz():
    from src.models.visit import VENEZUELA_TZ

    return VENEZUELA_TZ


def _utc_naive(value: datetime) -> datetime:
    """Timestamps de auditoría: UTC sin tzinfo, igual que el resto del modelo."""
    return value.astimezone(UTC).replace(tzinfo=None)


def _local_time(value: datetime) -> time:
    return value.time().replace(tzinfo=None, microsecond=0)


def _plan_today(anchor: datetime) -> list[dict[str, Any]]:
    """Jornada de hoy anclada a `anchor` (nunca antes de las 08:00 locales)."""

    def at(minutes_ago: int) -> datetime:
        return anchor - timedelta(minutes=minutes_ago)

    return [
        {
            "key": f"{SEED_PREFIX}T01",
            "contributor": "V-20123456",
            "department": "Atención al Contribuyente",
            "reason": None,
            "status": "espera",
            "entry": at(6),
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T02",
            "contributor": "V-12345678",
            "department": "Fiscalización",
            "reason": "Verificación de deberes formales",
            "fiscal": "seed-fiscal-0001",
            "status": "espera",
            "entry": at(14),
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T03",
            "contributor": KEY_LA_TRINIDAD,
            "department": "Tributos Internos",
            "reason": "Declaración definitiva de ISLR",
            "fiscal": "seed-fiscal-0003",
            "status": "espera",
            "entry": at(27),
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T04",
            "contributor": "V-19876543",
            "department": "Fiscalización",
            "reason": "Descargos de fiscalización",
            "officer": OFFICER_1[0],
            "status": "en_atencion",
            "entry": at(52),
            "called": at(22),
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T05",
            "contributor": "V-25478963",
            "department": "Tributos Internos",
            "reason": "Solicitud de solvencia",
            "officer": OFFICER_2[0],
            "status": "en_atencion",
            "entry": at(63),
            "called": at(40),
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T06",
            "contributor": "V-14785236",
            "department": "Atención al Contribuyente",
            "reason": "Actualización de datos del RIF",
            "officer": OFFICER_3[0],
            "status": "atendido",
            "entry": at(88),
            "called": at(74),
            "closed": at(30),
            "close_status": "atendido",
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T07",
            "contributor": KEY_ANDINA,
            "department": "Fiscalización",
            "reason": "Presentación de estados financieros",
            "fiscal": "seed-fiscal-0002",
            "officer": OFFICER_1[0],
            "status": "incompleto",
            "entry": at(105),
            "called": at(90),
            "closed": at(55),
            "close_status": "incompleto",
            "observations": "Falta balance comparativo del ejercicio anterior.",
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T08",
            "contributor": "V-16543210",
            "department": "Jurídico",
            "reason": "Consignación de recurso jerárquico",
            "officer": OFFICER_2[0],
            "status": "remitido",
            "entry": at(120),
            "called": at(100),
            "closed": at(60),
            "close_status": "remitido",
            "observations": "Remitido a la Gerencia Jurídica Tributaria.",
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T09",
            "contributor": "V-12345678",
            "department": "Atención al Contribuyente",
            "reason": "Certificado de solvencia",
            "officer": OFFICER_3[0],
            "status": "finalizado",
            "entry": at(150),
            "called": at(140),
            "closed": at(110),
            "close_status": "atendido",
            "exit": at(95),
            "received_by": GATE_NAME,
        },
        {
            "key": f"{SEED_PREFIX}T10",
            "contributor": KEY_DELTA,
            "department": "Administración",
            "reason": "Entrega de documentación de proveedor",
            "fiscal": "seed-fiscal-0002",
            "officer": OFFICER_3[0],
            "status": "finalizado",
            "entry": at(170),
            "called": at(160),
            "closed": at(130),
            "close_status": "atendido",
            "exit": at(115),
            "received_by": GATE_NAME,
        },
        {
            # Visita con reversión auditada: se cerró y volvió a atención.
            "key": f"{SEED_PREFIX}T11",
            "contributor": "V-20987654",
            "department": "Fiscalización",
            "reason": "Verificación de inventarios",
            "fiscal": "seed-fiscal-0001",
            "officer": OFFICER_1[0],
            "status": "finalizado",
            "entry": at(200),
            "called": at(185),
            "closed": at(140),
            "close_status": "remitido",
            "exit": at(125),
            "reversal": {
                "at": at(160),
                "from": "atendido",
                "reason": "El contribuyente consignó un recaudo faltante.",
            },
            "received_by": GATE_NAME,
        },
        {
            # Borrada lógicamente: no debe aparecer en cola, tablero ni dashboard.
            "key": f"{SEED_PREFIX}T12",
            "contributor": "V-14785236",
            "department": "Atención al Contribuyente",
            "reason": "Consulta duplicada",
            "status": "espera",
            "entry": at(20),
            "deleted_at": at(10),
            "received_by": GATE_NAME,
        },
    ]


def _plan_past_days(today: date, rng: random.Random) -> list[dict[str, Any]]:
    """Histórico determinista de los 6 días anteriores (todo finalizado)."""
    departments = [
        "Atención al Contribuyente",
        "Fiscalización",
        "Tributos Internos",
        "Jurídico",
        "Administración",
    ]
    reasons = [
        "Actualización de datos del RIF",
        "Verificación de deberes formales",
        "Solicitud de solvencia",
        "Consignación de documentos",
        "Declaración de ISLR",
        "Consulta sobre procedimiento de retención",
    ]
    counts = (8, 7, 6, 6, 5, 4)
    close_statuses = ("atendido", "atendido", "remitido", "incompleto")
    keys = [_contributor_key(item) for item in CONTRIBUTORS]
    tz = _venezuela_tz()

    plans: list[dict[str, Any]] = []
    for offset, count in enumerate(counts, start=1):
        day = today - timedelta(days=offset)
        for index in range(count):
            entry = datetime.combine(day, time(8, 0), tzinfo=tz) + timedelta(
                minutes=index * 37 + rng.randint(0, 12)
            )
            called = entry + timedelta(minutes=rng.randint(6, 32))
            closed = called + timedelta(minutes=rng.randint(9, 48))
            exit_ = closed + timedelta(minutes=rng.randint(4, 22))
            officer = OFFICER_1 if (index + offset) % 2 == 0 else OFFICER_2
            plans.append(
                {
                    "key": f"{SEED_PREFIX}D{offset:02d}-{index + 1:02d}",
                    "contributor": keys[(index * 3 + offset) % len(keys)],
                    "department": departments[(index + offset) % len(departments)],
                    "reason": reasons[(index + offset * 2) % len(reasons)],
                    "officer": officer[0],
                    "status": "finalizado",
                    "entry": entry,
                    "called": called,
                    "closed": closed,
                    "close_status": rng.choice(close_statuses),
                    "exit": exit_,
                    "received_by": GATE_NAME,
                }
            )
    return plans


def _evidence_jpeg(ticket_no: str, department: str, contributor: str) -> bytes:
    """Foto de evidencia sintética (JPEG válido) para que `/files` responda."""
    import cv2
    import numpy as np

    image = np.full((360, 640, 3), 238, dtype=np.uint8)
    cv2.rectangle(image, (16, 16), (624, 344), (190, 196, 204), 2)
    cv2.putText(
        image,
        "EVIDENCIA DE VISITA",
        (40, 80),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.9,
        (60, 70, 85),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        image,
        f"Ticket: {ticket_no}",
        (40, 140),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (90, 96, 110),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        image,
        f"Area: {department[:34]}",
        (40, 195),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.65,
        (90, 96, 110),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        image,
        f"Contribuyente: {contributor[:28]}",
        (40, 250),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.6,
        (90, 96, 110),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        image,
        datetime.now(_venezuela_tz()).strftime("%d/%m/%Y %H:%M"),
        (40, 305),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.6,
        (120, 126, 140),
        1,
        cv2.LINE_AA,
    )
    ok, buffer = cv2.imencode(".jpg", image)
    if not ok:
        raise RuntimeError("No se pudo codificar la imagen de evidencia")
    return buffer.tobytes()


async def _next_ticket(session, entry_date: date, cache: dict[str, int]) -> str:
    """Siguiente ticket del día, respetando los que ya existan en la BD."""
    from sqlalchemy import select

    from src.models.visit import Visit, format_ticket_no

    prefix = f"T-{entry_date.strftime('%Y%m%d')}-"
    if prefix not in cache:
        rows = (
            await session.execute(select(Visit.ticket_no).where(Visit.ticket_no.startswith(prefix)))
        ).all()
        max_seq = 0
        for (ticket_no,) in rows:
            if not ticket_no:
                continue
            suffix = ticket_no[len(prefix) :]
            if suffix.isdigit():
                max_seq = max(max_seq, int(suffix))
        cache[prefix] = max_seq
    cache[prefix] += 1
    return format_ticket_no(entry_date, cache[prefix])


async def _ensure_areas(session, summary: dict[str, int]) -> dict[str, Any]:
    from src.crud import areas as areas_crud
    from src.models.area import Area

    areas: dict[str, Any] = {}
    for name, description, active in AREAS:
        existing = await areas_crud.get_area_by_name(session, name)
        if existing is None:
            area = Area(name=name, description=description, active=active)
            session.add(area)
            await session.commit()
            await session.refresh(area)
            summary["areas"] += 1
            areas[name] = area
            continue
        changed = False
        if existing.description != description:
            existing.description = description
            changed = True
        if existing.active != active:
            existing.active = active
            changed = True
        if changed:
            existing.updated_at = datetime.utcnow()
            session.add(existing)
            await session.commit()
            await session.refresh(existing)
        summary["areas_ok"] += 1
        areas[name] = existing
    return areas


async def _ensure_users(session, areas: dict[str, Any], password: str, summary: dict[str, int]):
    from sqlalchemy import select

    from src.core.security import hash_password
    from src.crud import areas as areas_crud
    from src.models.user import User

    users: dict[str, Any] = {}
    for person_id, full_name, email, role, area_name in USERS:
        user = (
            await session.execute(select(User).where(User.person_id == person_id))
        ).scalar_one_or_none()
        if user is None:
            email_taken = (
                await session.execute(select(User).where(User.email == email))
            ).scalar_one_or_none()
            user = User(
                person_id=person_id,
                full_name=full_name,
                email=None if email_taken else email,
                is_active=True,
                role=role,
                hashed_password=hash_password(password),
            )
            session.add(user)
            await session.commit()
            await session.refresh(user)
            summary["usuarios"] += 1
        else:
            summary["usuarios_ok"] += 1
        users[person_id] = user
        if area_name and area_name in areas:
            await areas_crud.assign_user_area(session, user.id, areas[area_name].id)
    return users


async def _ensure_fiscals(session, summary: dict[str, int]) -> dict[str, Any]:
    from sqlalchemy import select

    from src.models.fiscal import Fiscal

    fiscals: dict[str, Any] = {}
    for external_id, name, person_id, email, group_id, supervisor_id, status in FISCALS:
        fiscal = (
            await session.execute(select(Fiscal).where(Fiscal.external_id == external_id))
        ).scalar_one_or_none()
        if fiscal is None:
            fiscal = Fiscal(
                external_id=external_id,
                name=name,
                person_id=person_id,
                email=email,
                group_id=group_id,
                supervisor_id=supervisor_id,
                status=status,
            )
            session.add(fiscal)
            await session.commit()
            await session.refresh(fiscal)
            summary["fiscales"] += 1
        else:
            summary["fiscales_ok"] += 1
        fiscals[external_id] = fiscal
    return fiscals


async def _ensure_contributors(session, summary: dict[str, int]) -> dict[str, Any]:
    from sqlalchemy import or_, select

    from src.models.contributor import Contributor, ContributorType
    from src.services.scanning.identifiers import is_valid_rif_check_digit

    contributors: dict[str, Any] = {}
    for definition in CONTRIBUTORS:
        cedula = definition["cedula"]
        rif = _rif(*definition["rif"]) if definition["rif"] else None
        if rif is not None and not is_valid_rif_check_digit(rif):
            raise RuntimeError(f"RIF demo con verificador inválido: {rif}")

        filters = []
        if cedula:
            filters.append(Contributor.cedula == cedula)
        if rif:
            filters.append(Contributor.rif == rif)
        contributor = None
        if filters:
            contributor = (
                await session.execute(select(Contributor).where(or_(*filters)))
            ).scalar_one_or_none()

        if contributor is None:
            contributor = Contributor(
                cedula=cedula,
                rif=rif,
                name=definition["name"],
                type=ContributorType(definition["type"]),
                occupation=definition["occupation"],
                phone=definition["phone"],
                email=definition["email"],
            )
            session.add(contributor)
            await session.commit()
            await session.refresh(contributor)
            summary["contribuyentes"] += 1
        else:
            summary["contribuyentes_ok"] += 1

        contributors[_contributor_key(definition)] = contributor
    return contributors


def _transition_rows(
    plan: dict[str, Any],
) -> list[tuple[str, str, datetime, bool, str | None, str, str | None]]:
    """Transiciones coherentes con la línea de tiempo de la visita."""
    from src.services.transition_matrix import REVERSAL_MOVES, classify_transition

    rows: list[tuple[str, str, datetime, bool, str | None, str, str | None]] = []

    def add(
        from_status: str,
        to_status: str,
        at: datetime,
        actor_person_id: str,
        actor_name: str | None,
        reason: str | None = None,
    ) -> None:
        is_reversal = classify_transition(from_status, to_status) == REVERSAL_MOVES
        rows.append(
            (from_status, to_status, at, is_reversal, reason, actor_person_id, actor_name)
        )

    officer_person_id = plan.get("officer") or OFFICER_1[0]
    officer_name = OFFICERS.get(officer_person_id)

    if plan.get("deleted_at") is not None:
        return rows

    called = plan.get("called")
    if called is not None:
        add("espera", "en_atencion", called, officer_person_id, officer_name)

    closed = plan.get("closed")
    close_status = plan.get("close_status")
    reversal = plan.get("reversal")
    if closed is not None and close_status:
        if reversal:
            # `at()` resta minutos: 10 minutos antes de la reversión (y después
            # de la llamada) queda el primer cierre que luego se revirtió.
            first_close_at = reversal["at"] - timedelta(minutes=10)
            add(
                "en_atencion",
                reversal["from"],
                first_close_at,
                officer_person_id,
                officer_name,
            )
            add(
                reversal["from"],
                "en_atencion",
                reversal["at"],
                GATE_PERSON_ID,
                GATE_NAME,
                reversal["reason"],
            )
        add("en_atencion", close_status, closed, officer_person_id, officer_name)

    exit_at = plan.get("exit")
    if exit_at is not None and close_status:
        add(close_status, "finalizado", exit_at, GATE_PERSON_ID, GATE_NAME)
    return rows


async def _seed_visit(
    session,
    plan: dict[str, Any],
    *,
    contributors: dict[str, Any],
    fiscals: dict[str, Any],
    ticket_cache: dict[str, int],
    storage,
    with_photos: bool,
    summary: dict[str, int],
) -> None:
    from sqlalchemy import select

    from src.models.photo import Photo
    from src.models.visit import Visit, VisitStatus
    from src.models.visit_audit import VisitAction, VisitTransition

    existing = (
        await session.execute(select(Visit).where(Visit.file_number == plan["key"]))
    ).scalar_one_or_none()
    if existing is not None:
        summary["visitas_ok"] += 1
        return

    contributor = contributors[plan["contributor"]]
    fiscal = fiscals.get(plan.get("fiscal", ""))
    entry: datetime = plan["entry"]

    transitions = _transition_rows(plan)
    timeline = [row[2] for row in transitions]
    if timeline != sorted(timeline):
        raise RuntimeError(f"Cronología inconsistente en {plan['key']}: {timeline}")

    exit_at: datetime | None = plan.get("exit")
    status = VisitStatus.FINALIZADO if exit_at is not None else VisitStatus(plan["status"])

    ticket_no = await _next_ticket(session, entry.date(), ticket_cache)
    visit = Visit(
        contributor_id=contributor.id,
        fiscal_id=fiscal.id if fiscal else None,
        reason=plan.get("reason"),
        observations=plan.get("observations"),
        received_by=plan.get("received_by"),
        department=plan["department"],
        file_number=plan["key"],
        entry_date=entry.date(),
        entry_time=_local_time(entry),
        ticket_no=ticket_no,
        called_at=_utc_naive(plan["called"]) if plan.get("called") else None,
        closed_at=_utc_naive(plan["closed"]) if plan.get("closed") else None,
        exit_at=_utc_naive(exit_at) if exit_at else None,
        exit_date=exit_at.date() if exit_at else None,
        exit_time=_local_time(exit_at) if exit_at else None,
        status=status,
        deleted_at=_utc_naive(plan["deleted_at"]) if plan.get("deleted_at") else None,
    )
    session.add(visit)
    await session.commit()
    await session.refresh(visit)
    summary["visitas"] += 1

    for from_status, to_status, at, is_reversal, reason, person_id, name in transitions:
        session.add(
            VisitTransition(
                visit_id=visit.id,
                from_status=from_status,
                to_status=to_status,
                is_reversal=is_reversal,
                reason=reason,
                actor_person_id=person_id,
                actor_name=name,
                created_at=_utc_naive(at),
            )
        )
        summary["transiciones"] += 1

    if plan.get("close_status"):
        officer_person_id = plan.get("officer") or OFFICER_1[0]
        session.add(
            VisitAction(
                visit_id=visit.id,
                action="Revisión de recaudos",
                detail=(
                    f"Se verificó la documentación de «{plan.get('reason') or 'trámite'}» "
                    f"en el área {plan['department']}."
                ),
                actor_person_id=officer_person_id,
                actor_name=OFFICERS.get(officer_person_id),
                created_at=_utc_naive(plan["closed"]),
            )
        )
        summary["acciones"] += 1

    await session.commit()

    if with_photos and plan.get("close_status"):
        data = _evidence_jpeg(ticket_no, plan["department"], contributor.name or "Sin ficha")
        object_key = f"{OBJECT_PREFIX}/{visit.id}/{uuid4()}_evidencia.jpg"
        await storage.upload(file_data=data, key=object_key, content_type="image/jpeg")
        session.add(
            Photo(
                visit_id=visit.id,
                object_key=object_key,
                bucket=None,
                content_type="image/jpeg",
                original_filename=f"evidencia-{ticket_no}.jpg",
                size=len(data),
            )
        )
        await session.commit()
        summary["fotos"] += 1


async def _reset_seed(session, storage, summary: dict[str, int]) -> None:
    """Borra solo lo que siembra este script."""
    from sqlalchemy import delete, func, or_, select

    from src.models.area import Area, UserArea
    from src.models.contributor import Contributor
    from src.models.face_template import FaceTemplate
    from src.models.fiscal import Fiscal
    from src.models.photo import Photo
    from src.models.user import User
    from src.models.visit import Visit
    from src.models.visit_audit import VisitAction, VisitTransition

    visits = (
        (await session.execute(select(Visit).where(Visit.file_number.startswith(SEED_PREFIX))))
        .scalars()
        .all()
    )
    visit_ids = [visit.id for visit in visits]
    if visit_ids:
        photos = (
            (await session.execute(select(Photo).where(Photo.visit_id.in_(visit_ids))))
            .scalars()
            .all()
        )
        for photo in photos:
            try:
                await storage.delete(photo.object_key)
            except Exception:  # el archivo puede faltar: la fila se borra igual
                pass
        await session.execute(delete(Photo).where(Photo.visit_id.in_(visit_ids)))
        await session.execute(delete(VisitTransition).where(VisitTransition.visit_id.in_(visit_ids)))
        await session.execute(delete(VisitAction).where(VisitAction.visit_id.in_(visit_ids)))
        await session.execute(delete(Visit).where(Visit.id.in_(visit_ids)))
        await session.commit()
        summary["visitas_borradas"] = len(visit_ids)

    for definition in CONTRIBUTORS:
        cedula = definition["cedula"]
        rif = _rif(*definition["rif"]) if definition["rif"] else None
        filters = []
        if cedula:
            filters.append(Contributor.cedula == cedula)
        if rif:
            filters.append(Contributor.rif == rif)
        if not filters:
            continue

        contributor = (
            await session.execute(select(Contributor).where(or_(*filters)))
        ).scalar_one_or_none()
        if contributor is None:
            continue
        referenced = await session.scalar(
            select(func.count()).select_from(Visit).where(Visit.contributor_id == contributor.id)
        )
        if referenced:
            continue
        await session.execute(
            delete(FaceTemplate).where(FaceTemplate.contributor_id == contributor.id)
        )
        await session.delete(contributor)
        summary["contribuyentes_borrados"] += 1
    await session.commit()

    for person_id, *_ in USERS:
        user = (
            await session.execute(select(User).where(User.person_id == person_id))
        ).scalar_one_or_none()
        if user is None:
            continue
        await session.execute(delete(UserArea).where(UserArea.user_id == user.id))
        await session.delete(user)
        summary["usuarios_borrados"] += 1
    await session.commit()

    for external_id, *_ in FISCALS:
        fiscal = (
            await session.execute(select(Fiscal).where(Fiscal.external_id == external_id))
        ).scalar_one_or_none()
        if fiscal is None:
            continue
        referenced = await session.scalar(
            select(func.count()).select_from(Visit).where(Visit.fiscal_id == fiscal.id)
        )
        if referenced:
            continue
        await session.delete(fiscal)
        summary["fiscales_borrados"] += 1
    await session.commit()

    for name, *_ in AREAS:
        area = (
            await session.execute(select(Area).where(func.lower(Area.name) == name.lower()))
        ).scalar_one_or_none()
        if area is None:
            continue
        await session.execute(delete(UserArea).where(UserArea.area_id == area.id))
        await session.delete(area)
        summary["areas_borradas"] += 1
    await session.commit()


async def _run(args: argparse.Namespace) -> dict[str, int]:
    from src.core.config import get_settings
    from src.core.database import AsyncSessionLocal, engine, init_db
    from src.infrastructure.storage.storage_factory import create_file_storage_repository

    settings = get_settings()

    # La clave demo publicada solo se acepta en local. Fuera de local el
    # operador debe pasarla explícitamente por --password o SEED_PASSWORD.
    if not args.password:
        args.password = os.environ.get("SEED_PASSWORD")
    if not args.password:
        if not settings.is_local:
            raise SystemExit(
                "SEED_PASSWORD o --password es obligatorio fuera de local: "
                "no se siembran usuarios con la clave demo publicada."
            )
        args.password = DEMO_PASSWORD_DEFAULT

    # En local el engine nace con echo=True: aquí solo inunda la salida.
    engine.echo = False
    dsn = settings.DATABASE_URL
    masked = dsn
    if "@" in dsn and "//" in dsn:
        head, tail = dsn.split("//", 1)
        credentials, host = tail.rsplit("@", 1)
        user = credentials.split(":", 1)[0]
        masked = f"{head}//{user}:***@{host}"
    print(f"→ Base de datos: {masked}")
    print(f"→ Storage: {settings.STORAGE_PROVIDER} ({settings.LOCAL_STORAGE_PATH})")

    await init_db()
    tz = _venezuela_tz()
    storage = create_file_storage_repository(settings)

    summary: dict[str, int] = {
        "areas": 0,
        "areas_ok": 0,
        "usuarios": 0,
        "usuarios_ok": 0,
        "fiscales": 0,
        "fiscales_ok": 0,
        "contribuyentes": 0,
        "contribuyentes_ok": 0,
        "visitas": 0,
        "visitas_ok": 0,
        "transiciones": 0,
        "acciones": 0,
        "fotos": 0,
        "visitas_borradas": 0,
        "contribuyentes_borrados": 0,
        "usuarios_borrados": 0,
        "fiscales_borrados": 0,
        "areas_borradas": 0,
    }

    async with AsyncSessionLocal() as session:
        if args.reset:
            print("→ Borrando datos demo previos…")
            await _reset_seed(session, storage, summary)

        areas = await _ensure_areas(session, summary)
        await _ensure_users(session, areas, args.password, summary)
        fiscals = await _ensure_fiscals(session, summary)
        contributors = await _ensure_contributors(session, summary)

        now_local = datetime.now(tz)
        anchor = max(now_local, datetime.combine(now_local.date(), time(8, 0), tzinfo=tz))
        rng = random.Random(20261118)
        plans = _plan_today(anchor) + _plan_past_days(now_local.date(), rng)

        ticket_cache: dict[str, int] = {}
        for plan in plans:
            await _seed_visit(
                session,
                plan,
                contributors=contributors,
                fiscals=fiscals,
                ticket_cache=ticket_cache,
                storage=storage,
                with_photos=not args.no_photos,
                summary=summary,
            )

    return summary


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Siembra datos de demostración idempotentes para el backend SAC."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Borra primero lo sembrado por este script (visitas SEED-*, usuarios/áreas demo).",
    )
    parser.add_argument(
        "--no-photos",
        action="store_true",
        help="No escribe fotos de evidencia en el storage.",
    )
    parser.add_argument(
        "--password",
        default=None,
        help=(
            "Clave de los usuarios demo (default: SEED_PASSWORD; en local cae a "
            f"{DEMO_PASSWORD_DEFAULT}). Fuera de local es obligatoria."
        ),
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Sobrescribe DATABASE_URL solo para esta ejecución.",
    )
    return parser.parse_args()


def _print_summary(summary: dict[str, int], password: str) -> None:
    print("\n===== SEED DEMO =====")
    print(f"Áreas creadas/actualizadas : {summary['areas']} / {summary['areas_ok']}")
    print(f"Usuarios creados/existentes: {summary['usuarios']} / {summary['usuarios_ok']}")
    print(f"Fiscales creados/existentes: {summary['fiscales']} / {summary['fiscales_ok']}")
    print(
        "Contribuyentes nuevos/reusados: "
        f"{summary['contribuyentes']} / {summary['contribuyentes_ok']}"
    )
    print(f"Visitas creadas/existentes: {summary['visitas']} / {summary['visitas_ok']}")
    print(
        f"Transiciones: {summary['transiciones']} | Acciones: {summary['acciones']} "
        f"| Fotos: {summary['fotos']}"
    )
    if any(
        summary[key]
        for key in (
            "visitas_borradas",
            "contribuyentes_borrados",
            "usuarios_borrados",
            "fiscales_borrados",
            "areas_borradas",
        )
    ):
        print(
            "Borrado previo: "
            f"{summary['visitas_borradas']} visitas, "
            f"{summary['contribuyentes_borrados']} contribuyentes, "
            f"{summary['usuarios_borrados']} usuarios, "
            f"{summary['fiscales_borrados']} fiscales, "
            f"{summary['areas_borradas']} áreas"
        )
    print(f"\nUsuarios demo (clave: {password}):")
    for person_id, full_name, _, role, area_name in USERS:
        area = area_name or "sin área (ve todas las colas)"
        print(f"  {person_id}  {role:8}  {full_name:16}  {area}")
    print("=====================\n")


def _configure_stdout_utf8() -> None:
    """Evita UnicodeEncodeError en consolas Windows legacy (cp1252/cp850)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main() -> int:
    _configure_stdout_utf8()
    args = _parse_args()
    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("sqlalchemy.engine.Engine").setLevel(logging.WARNING)

    try:
        summary = asyncio.run(_run(args))
    except Exception as exc:  # noqa: BLE001 — script CLI: mensaje corto, sin traceback
        print(f"\n✗ Seed falló: {type(exc).__name__}: {exc}")
        print(
            "  Revisa DATABASE_URL (p. ej. "
            "'postgresql+asyncpg://sac:sac_dev_password@localhost:5433/sac') "
            "y que Postgres esté arriba."
        )
        return 1

    _print_summary(summary, args.password)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
