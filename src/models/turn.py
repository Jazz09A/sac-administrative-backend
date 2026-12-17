"""
Turnos por área (sistema de colas con pantalla).

Opt-in por coordinación: `AreaTurnConfig` activa el módulo por área,
`TurnStation` define los puestos (un funcionario = un puesto fijo) y
`TurnCall` registra cada llamado para la pantalla pública.

Tablas nuevas (`create_all`); nunca ALTER sobre `areas`/`visit`/`users`.
Última mod: 2026-12-17 | Changes: turnos — config por área, puestos,
llamados y enlace QR por visita (`VisitTurnAccess`).
"""

from datetime import UTC, datetime
from uuid import UUID

from pydantic import Field as PydanticField
from pydantic import field_validator
from sqlalchemy import Column, UniqueConstraint
from sqlmodel import Field, SQLModel

from src.core.datetime_type import UtcNaiveDateTime
from src.models.visit import VisitStatus

CLOSE_TURN_STATUSES = frozenset(
    {
        VisitStatus.ATENDIDO.value,
        VisitStatus.INCOMPLETO.value,
        VisitStatus.REMITIDO.value,
    }
)


def _strip_required(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("campo obligatorio")
    return stripped


def short_name(full_name: str | None) -> str | None:
    """Nombre abreviado para la pantalla pública.

    "Juan Pérez" → "Juan P."; primer nombre + inicial del último apellido.
    Nunca devuelve cédula, RIF ni el nombre completo.
    """
    if full_name is None:
        return None
    tokens = [token for token in full_name.strip().split() if token]
    if not tokens:
        return None
    if len(tokens) == 1:
        return tokens[0]
    last = tokens[-1]
    initial = last[0].upper() if last else ""
    return f"{tokens[0]} {initial}." if initial else tokens[0]


class AreaTurnConfig(SQLModel, table=True):  # type: ignore
    """Activa (o no) el sistema de turnos de un área. Una fila por área."""

    __tablename__ = "area_turn_configs"

    area_id: int = Field(foreign_key="areas.id", primary_key=True)
    enabled: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    updated_at: datetime | None = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=True, default=datetime.utcnow),
    )


class AreaTurnConfigPublic(SQLModel):
    area_id: int
    enabled: bool


class AreaTurnConfigUpdate(SQLModel):
    enabled: bool


class TurnStationBase(SQLModel):
    name: str = PydanticField(..., min_length=1, max_length=120)
    officer_user_id: UUID | None = None
    show_officer_name: bool = Field(default=True)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required(value)


class TurnStation(TurnStationBase, table=True):  # type: ignore
    """Puesto físico de atención de un área (módulo, ventanilla, fiscal)."""

    __tablename__ = "turn_stations"
    __table_args__ = (
        UniqueConstraint("area_id", "name", name="uq_turn_stations_area_name"),
    )

    id: int | None = Field(default=None, primary_key=True)
    area_id: int = Field(foreign_key="areas.id", index=True)
    officer_user_id: UUID | None = Field(
        default=None, foreign_key="users.id", unique=True, index=True
    )
    active: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    updated_at: datetime | None = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=True, default=datetime.utcnow),
    )


class TurnStationCreate(SQLModel):
    name: str = PydanticField(..., min_length=1, max_length=120)
    officer_user_id: UUID | None = None
    show_officer_name: bool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required(value)


class TurnStationUpdate(SQLModel):
    """PATCH: campos no provistos quedan igual; `officer_user_id` explícito en
    null libera el puesto."""

    name: str | None = PydanticField(default=None, min_length=1, max_length=120)
    officer_user_id: UUID | None = None
    show_officer_name: bool | None = None
    active: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value)


class TurnStationPublic(SQLModel):
    id: int
    area_id: int
    name: str
    officer_user_id: UUID | None = None
    officer_name: str | None = None
    show_officer_name: bool
    active: bool


class TurnCall(SQLModel, table=True):  # type: ignore
    """Historial de llamados: qué visita se anunció, en qué puesto y por quién.

    La pantalla pública lee de aquí; el "turno actual" del puesto es el último
    llamado cuya visita sigue `en_atencion` en esa área.
    """

    __tablename__ = "turn_calls"

    id: int | None = Field(default=None, primary_key=True)
    visit_id: UUID = Field(foreign_key="visit.id", index=True)
    area_id: int = Field(foreign_key="areas.id", index=True)
    station_id: int = Field(foreign_key="turn_stations.id", index=True)
    called_by_person_id: str = Field(max_length=20, index=True)
    called_at: datetime = Field(
        sa_column=Column(UtcNaiveDateTime, nullable=False, index=True)
    )
    is_recall: bool = Field(default=False)


class TurnCallDisplay(SQLModel):
    """Payload sanitizado de un llamado (pantalla pública y eventos WS)."""

    visit_id: UUID
    ticket_no: str | None = None
    label: str
    station_id: int
    station_name: str
    officer_name: str | None = None
    called_at: datetime
    is_recall: bool = False


class TurnWaitingItem(SQLModel):
    """Entrada de la cola en espera para la pantalla."""

    visit_id: UUID
    ticket_no: str | None = None
    label: str


class TurnDisplayPublic(SQLModel):
    """Snapshot completo de la pantalla pública de un área."""

    area_id: int
    area_name: str
    current_calls: list[TurnCallDisplay]
    recent: list[TurnCallDisplay]
    waiting: list[TurnWaitingItem]
    waiting_count: int
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class TurnNextIn(SQLModel):
    close_status: str = PydanticField(default=VisitStatus.ATENDIDO.value)

    @field_validator("close_status")
    @classmethod
    def validate_close_status(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in CLOSE_TURN_STATUSES:
            raise ValueError("close_status debe ser atendido, incompleto o remitido")
        return normalized


class TurnNextResponse(SQLModel):
    closed_visit_id: UUID | None = None
    closed_status: str | None = None
    called: TurnCallDisplay | None = None
    waiting_count: int = 0


class TurnMeStation(SQLModel):
    id: int
    name: str
    show_officer_name: bool


class TurnMeCurrent(SQLModel):
    visit_id: UUID
    ticket_no: str | None = None
    called_at: datetime | None = None


class TurnMeResponse(SQLModel):
    """Estado del funcionario en el módulo de turnos."""

    enabled: bool = False
    area_id: int | None = None
    area_name: str | None = None
    station: TurnMeStation | None = None
    current: TurnMeCurrent | None = None
    waiting_count: int = 0


# ---------------------------------------------------------------------------
# Acceso público por QR (la persona ve su turno en el teléfono)
# ---------------------------------------------------------------------------

# Estados del turno visto desde el teléfono del portador.
TURN_HOLDER_WAITING = "waiting"
TURN_HOLDER_IN_SERVICE = "in_service"
TURN_HOLDER_FINISHED = "finished"

# Motivos de rechazo del enlace (HTTP 410 en la página pública).
TURN_ACCESS_RELEASED = "released"  # la persona se retiró: número liberado
TURN_ACCESS_EXPIRED = "expired"  # el enlace es de otro día (orden diario)


class VisitTurnAccess(SQLModel, table=True):  # type: ignore
    """Enlace secreto (QR) que vincula el turno de una visita a su portador.

    Un token por visita (get-or-create) generado al registrar el ingreso; la
    persona lo escanea y ve su turno en el teléfono. Se revoca al registrar
    la salida y nunca se reutiliza (el orden se reinicia cada día con
    `ticket_no`). Tabla nueva (`create_all`); nunca ALTER sobre `visit`.
    """

    __tablename__ = "visit_turn_access"

    id: int | None = Field(default=None, primary_key=True)
    visit_id: UUID = Field(foreign_key="visit.id", unique=True, index=True)
    token: str = Field(max_length=64, unique=True, index=True)
    created_at: datetime = Field(
        default_factory=datetime.utcnow,
        sa_column=Column(UtcNaiveDateTime, nullable=False, default=datetime.utcnow),
    )
    revoked_at: datetime | None = Field(
        default=None,
        sa_column=Column(UtcNaiveDateTime, nullable=True),
    )


class TurnAccessPublic(SQLModel):
    """Enlace de turno para la taquilla: el QR se dibuja en el cliente."""

    visit_id: UUID
    ticket_no: str | None = None
    token: str


class TurnHolderPublic(SQLModel):
    """Estado personal del turno en el teléfono del portador (sin JWT).

    Solo expone ticket, área y estado: nunca cédula, RIF, nombre ni motivo.
    """

    area_id: int | None = None
    area_name: str
    ticket_no: str | None = None
    state: str = TURN_HOLDER_WAITING
    position: int | None = None  # personas delante (solo en espera)
    waiting_count: int = 0
    station_name: str | None = None
    called_at: datetime | None = None
    generated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
