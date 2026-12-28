from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfoNotFoundError

from sqlalchemy.exc import IntegrityError

from src.domain.repositories.contributor_repository import ContributorRepository
from src.domain.repositories.fiscal_repository import FiscalRepository
from src.domain.repositories.visit_audit_repository import VisitAuditRepository
from src.domain.repositories.visit_handoff_repository import VisitHandoffRepository
from src.domain.repositories.visit_passage_repository import VisitPassageRepository
from src.domain.repositories.visit_repository import VisitRepository
from src.models.visit import (
    CLOSE_STATUSES,
    EXIT_ALLOWED_STATUSES,
    VENEZUELA_TZ,
    Visit,
    VisitClose,
    VisitCreate,
    VisitDayMetrics,
    VisitIntake,
    VisitStatus,
    VisitUpdate,
    VisitUpdateExit,
    visit_duration_metrics,
)
from src.models.visit_audit import (
    ActiveAttentionItem,
    AreaReportItem,
    DerivationReportItem,
    OfficerReportItem,
    ReversalReportItem,
    VisitAction,
)
from src.models.visit_passage import (
    END_REASON_EXIT,
    END_REASON_HANDOFF,
    END_REASON_REJECTED,
    END_REASON_REPROGRAMMED,
    VisitPassage,
)
from src.services.transition_matrix import (
    MIN_REVERSAL_REASON_LENGTH,
    NOOP_MOVES,
    REVERSAL_MOVES,
    classify_transition,
    transition_payload,
    validate_reversal_reason,
)

_TICKET_ALLOCATE_ATTEMPTS = 3
MIN_DERIVATION_REASON_LENGTH = MIN_REVERSAL_REASON_LENGTH


@dataclass
class TransitionOutcome:
    """Resultado de una transición: lo que se audita y se emite por WS."""

    visit: Visit
    from_status: str
    to_status: str
    is_reversal: bool
    actor_person_id: str
    actor_name: str | None


class VisitFlowError(ValueError):
    """Transición de estado inválida en el flujo operativo de visita."""


class ContributorRifConflict(ValueError):
    """El RIF ya pertenece a otro contribuyente."""


class VisitStatusConflict(ValueError):
    """El estado de la visita cambió respecto al que vio el cliente (409)."""


class VisitPermissionError(ValueError):
    """Solo el funcionario que atendió puede derivar la visita (403)."""


class AuditNotConfigured(RuntimeError):
    """transition() exige repositorio de auditoría: nunca se audita en silencio."""


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _local_day_bounds_utc(target_date: date) -> tuple[datetime, datetime]:
    start = datetime.combine(target_date, time.min, tzinfo=VENEZUELA_TZ)
    end = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=VENEZUELA_TZ)
    return start.astimezone(UTC), end.astimezone(UTC)


def resolve_visit_list_entry_date(
    *,
    entry_date: date | None,
    open_only: bool,
    today: date,
) -> date | None:
    """Contrato: open=true no aplica default de hoy; entry_date explícito siempre gana."""
    if entry_date is not None:
        return entry_date
    if open_only:
        return None
    return today


def resolve_queue_department(
    *,
    user_area_name: str | None,
    requested: str | None,
    preview: str | None = None,
) -> str | None:
    """Área efectiva de la cola.

    Precedencia:

    1. `preview`: la vista previa de la barra DEV. La consola la manda por
       header (`x-dev-preview-area`) y el backend **solo la escucha en
       entornos locales** (`src/core/dev_preview.py`). Sirve para ver los
       datos de cualquier coordinación sin re-adscribir al usuario.
    2. El área adscrita del funcionario: esa **manda** y el `department`
       del cliente se ignora: nadie puede abrir la cola de un área ajena.
    3. Sin adscripción (admin/manager) se respeta lo que pida el cliente.
    """
    if preview is not None and preview.strip():
        return preview.strip()
    if user_area_name is not None and user_area_name.strip():
        return user_area_name.strip()
    return requested


def _is_ticket_no_conflict(exc: IntegrityError) -> bool:
    origin = exc.orig if exc.orig is not None else exc
    message = str(origin).lower()
    return "ticket_no" in message or "ix_visit_ticket_no" in message


def _average(values: list[int]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


class VisitService:
    def __init__(
        self,
        contributor_repo: ContributorRepository,
        fiscal_repo: FiscalRepository,
        visit_repo: VisitRepository,
        audit_repo: VisitAuditRepository | None = None,
        passage_repo: VisitPassageRepository | None = None,
        handoff_repo: VisitHandoffRepository | None = None,
    ):
        self.contributor_repo = contributor_repo
        self.fiscal_repo = fiscal_repo
        self.visit_repo = visit_repo
        self.audit_repo = audit_repo
        self.passage_repo = passage_repo
        self.handoff_repo = handoff_repo

    async def create(self, visit_in: VisitCreate) -> Visit:
        last_error: IntegrityError | None = None
        for _attempt in range(_TICKET_ALLOCATE_ATTEMPTS):
            try:
                return await self._create_once(visit_in)
            except IntegrityError as exc:
                last_error = exc
                if not _is_ticket_no_conflict(exc):
                    raise
        assert last_error is not None
        raise last_error

    async def _create_once(self, visit_in: VisitCreate) -> Visit:
        contributor = await self.contributor_repo.get_or_create_by_cedula(
            visit_in.contributor_cedula,
            name=visit_in.contributor_name,
            rif=visit_in.contributor_rif,
        )

        fiscal_id = None
        if visit_in.fiscal_id:
            fiscal = await self._resolve_fiscal(visit_in.fiscal_id)
            if fiscal is None:
                raise ValueError("Fiscal no existe")
            if not fiscal.status:
                raise ValueError("Fiscal inactivo")
            fiscal_id = fiscal.id

        responsible_person = (visit_in.responsible_person or "").strip()
        entry_date = visit_in.entry_date
        entry_time = visit_in.entry_time
        if entry_date is None or entry_time is None:
            now_local = datetime.now(VENEZUELA_TZ)
            entry_date = entry_date or now_local.date()
            entry_time = entry_time or now_local.time().replace(tzinfo=None, microsecond=0)
        ticket_no = await self.visit_repo.allocate_next_ticket(entry_date)
        visit_data = {
            "contributor_id": contributor.id,
            "fiscal_id": fiscal_id,
            "reason": visit_in.reason,
            "observations": visit_in.observations,
            "received_by": responsible_person or None,
            "department": visit_in.department,
            "file_number": visit_in.file_number,
            "entry_date": entry_date,
            "entry_time": entry_time,
            "signature_image_url": visit_in.signature_image_url,
            "ticket_no": ticket_no,
            "status": VisitStatus.ESPERA,
        }
        visit = await self.visit_repo.create(
            visit_data, responsible_snapshot=responsible_person
        )
        if self.passage_repo is not None:
            entered_at = datetime.combine(
                entry_date, entry_time, tzinfo=VENEZUELA_TZ
            ).astimezone(UTC)
            await self.passage_repo.create(
                {
                    "visit_id": visit.id,
                    "sequence": 1,
                    "area_name": visit_in.department,
                    "entered_at": entered_at,
                }
            )
        return visit

    async def _resolve_fiscal(self, fiscal_identifier: str | None):
        if fiscal_identifier is None:
            return None
        value = fiscal_identifier.strip()
        if not value:
            return None

        # Accept local integer id or external UUID/id from source system.
        if value.isdigit():
            return await self.fiscal_repo.get_by_id(int(value))
        return await self.fiscal_repo.get_by_external_id(value)

    async def list(
        self,
        *,
        contributor_id: int | None = None,
        rif: str | None = None,
        cedula: str | None = None,
        status: str | None = None,
        fiscal_id: int | None = None,
        department: str | None = None,
        entry_date: date | None = None,
        open_only: bool = False,
        skip: int = 0,
        limit: int = 100,
    ) -> list[Visit]:
        if cedula:
            contributor = await self.contributor_repo.get_by_cedula(cedula.strip())
            if contributor is None:
                return []
            if contributor_id is not None and contributor.id != contributor_id:
                return []
            contributor_id = contributor.id
        return await self.visit_repo.list(
            contributor_id=contributor_id,
            rif=rif,
            status=status,
            fiscal_id=fiscal_id,
            department=department,
            entry_date=entry_date,
            open_only=open_only,
            skip=skip,
            limit=limit,
        )

    async def get(self, visit_id: UUID) -> Visit | None:
        return await self.visit_repo.get(visit_id)

    async def list_queue(self, *, department: str | None = None) -> list[Visit]:
        return await self.visit_repo.list_queue(department=department)

    async def list_board(
        self, *, department: str | None = None, entry_date: date | None = None
    ) -> list[Visit]:
        return await self.visit_repo.list_board(
            department=department, entry_date=entry_date
        )

    async def transition(
        self,
        visit_id: UUID,
        *,
        to_status: str,
        reason: str | None = None,
        actor_person_id: str,
        actor_name: str | None = None,
        expected_status: str | None = None,
        at: datetime | None = None,
        extra_payload: dict[str, Any] | None = None,
    ) -> TransitionOutcome | None:
        """Cambia el estado de la visita aplicando la matriz de transiciones.

        - Movimiento adelante: permitido sin razón.
        - Reversión (atrás/lateral): exige razón >= 10 chars y se audita
          con `is_reversal=True`.
        - `finalizado` es terminal: cualquier movimiento desde él se rechaza.
        - `expected_status` (optimistic locking del tablero): si el estado
          actual difiere, lanza VisitStatusConflict (409 en la API).
        """
        if self.audit_repo is None:
            raise AuditNotConfigured(
                "transition() requiere audit_repo: toda transición se audita"
            )

        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None

        current = visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status)

        if expected_status is not None and current != expected_status:
            raise VisitStatusConflict(
                f"La visita cambió de estado: esperaba {expected_status}, está en {current}"
            )

        # Normaliza el destino: acepta el valor del enum sin distinguir mayúsculas.
        target = to_status.strip().lower()
        try:
            target_status = VisitStatus(target)
        except ValueError as exc:
            raise VisitFlowError(f"Estado destino inválido: {to_status}") from exc
        target_value = target_status.value

        kind = classify_transition(current, target_value)
        if kind == NOOP_MOVES:
            raise VisitFlowError(f"La visita ya está en {current}")
        error_message = validate_reversal_reason(kind, reason)
        if error_message:
            raise VisitFlowError(error_message)
        if kind == "forbidden":
            raise VisitFlowError(
                "No se puede mover una visita finalizada; el cierre es irreversible"
            )

        now = at or datetime.now(UTC)
        payload = transition_payload(current, target_value, now)
        if target_value == VisitStatus.FINALIZADO.value:
            local = self._local_now(now)
            extras = extra_payload or {}
            payload["exit_date"] = extras.get("exit_date") or local["date"]
            payload["exit_time"] = extras.get("exit_time") or local["time"]
        if extra_payload:
            payload.update(extra_payload)

        # Reabrir atención (reversión de un cierre): el cierre deja de valer.
        if target_value == VisitStatus.EN_ATENCION.value and current in {
            status.value for status in CLOSE_STATUSES
        }:
            payload["closed_at"] = None

        updated = await self.visit_repo.update(visit_id, payload)
        if updated is None:
            return None

        await self.audit_repo.record_transition(
            {
                "visit_id": visit_id,
                "from_status": current,
                "to_status": target_value,
                "is_reversal": kind == REVERSAL_MOVES,
                "reason": reason,
                "actor_person_id": actor_person_id,
                "actor_name": actor_name,
            }
        )
        await self._apply_passage_transition(
            visit_id=visit_id,
            from_status=current,
            to_status=target_value,
            at=now,
            actor_person_id=actor_person_id,
            actor_name=actor_name,
            department=updated.department,
        )
        return TransitionOutcome(
            visit=updated,
            from_status=current,
            to_status=target_value,
            is_reversal=kind == REVERSAL_MOVES,
            actor_person_id=actor_person_id,
            actor_name=actor_name,
        )

    @staticmethod
    def _local_now(now: datetime) -> dict[str, Any]:
        """Fecha/hora local Venezuela para el registro de salida."""
        try:
            local = now.astimezone(VENEZUELA_TZ)
        except (OSError, ZoneInfoNotFoundError, ValueError):
            local = now
        return {
            "date": local.date(),
            "time": local.time().replace(tzinfo=None, microsecond=0),
        }

    async def _apply_passage_transition(
        self,
        *,
        visit_id: UUID,
        from_status: str,
        to_status: str,
        at: datetime,
        actor_person_id: str,
        actor_name: str | None,
        department: str | None,
    ) -> None:
        """Mantiene el pasaje alineado con la transición de estado.

        El pasaje es la fuente de verdad de los reportes; la visita conserva
        sus campos por compatibilidad. Si no hay repositorio de pasajes
        (tests viejos), no hace nada.
        """
        if self.passage_repo is None:
            return
        passage = await self.passage_repo.get_open(visit_id)

        close_values = {status.value for status in CLOSE_STATUSES}

        if from_status == VisitStatus.ESPERA.value and to_status == VisitStatus.EN_ATENCION.value:
            if passage is not None:
                await self.passage_repo.update(
                    passage.id,
                    {
                        "called_at": at,
                        "called_by_person_id": actor_person_id or None,
                        "called_by_name": actor_name,
                    },
                )
            return

        if to_status == VisitStatus.FINALIZADO.value:
            if passage is not None:
                await self.passage_repo.update(
                    passage.id,
                    {"ended_at": at, "end_reason": END_REASON_EXIT},
                )
            return

        if from_status == VisitStatus.EN_ATENCION.value and to_status in close_values:
            if passage is not None:
                await self.passage_repo.update(passage.id, {"closed_at": at})
            return

        if from_status in close_values and to_status == VisitStatus.EN_ATENCION.value:
            if passage is not None:
                await self.passage_repo.update(passage.id, {"closed_at": None})
            return

        if to_status == VisitStatus.ESPERA.value and (
            from_status == VisitStatus.EN_ATENCION.value or from_status in close_values
        ):
            if passage is not None:
                await self.passage_repo.update(
                    passage.id,
                    {
                        "called_at": None,
                        "called_by_person_id": None,
                        "called_by_name": None,
                        "closed_at": None,
                    },
                )
            return

        if from_status in {
            VisitStatus.RECHAZADO.value,
            VisitStatus.REPROGRAMADO.value,
        } and to_status == VisitStatus.ESPERA.value:
            if passage is not None:
                await self.passage_repo.update(
                    passage.id, {"ended_at": None, "end_reason": None}
                )
            elif department:
                await self.passage_repo.create(
                    {
                        "visit_id": visit_id,
                        "sequence": await self.passage_repo.next_sequence(visit_id),
                        "area_name": department,
                        "entered_at": at,
                    }
                )
            return

        if to_status in {
            VisitStatus.RECHAZADO.value,
            VisitStatus.REPROGRAMADO.value,
        }:
            if passage is not None:
                reason = (
                    END_REASON_REJECTED
                    if to_status == VisitStatus.RECHAZADO.value
                    else END_REASON_REPROGRAMMED
                )
                await self.passage_repo.update(
                    passage.id, {"ended_at": at, "end_reason": reason}
                )

    async def call(
        self,
        visit_id: UUID,
        *,
        at: datetime | None = None,
        actor_person_id: str = "",
        actor_name: str | None = None,
    ) -> Visit | None:
        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None
        if visit.status != VisitStatus.ESPERA:
            raise VisitFlowError("Solo se puede llamar una visita en espera")
        outcome = await self.transition(
            visit_id,
            to_status=VisitStatus.EN_ATENCION.value,
            actor_person_id=actor_person_id,
            actor_name=actor_name,
            at=at,
        )
        return outcome.visit if outcome is not None else None

    async def close(
        self,
        visit_id: UUID,
        body: VisitClose,
        *,
        at: datetime | None = None,
        actor_person_id: str = "",
        actor_name: str | None = None,
    ) -> Visit | None:
        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None
        if visit.status != VisitStatus.EN_ATENCION:
            raise VisitFlowError("Solo se puede cerrar una visita en atención")
        if body.status not in CLOSE_STATUSES:
            raise VisitFlowError("status debe ser atendido, incompleto o remitido")
        contributor = await self.contributor_repo.get(visit.contributor_id)
        name = (contributor.name or "").strip() if contributor is not None else ""
        reason = (visit.reason or "").strip()
        if not name or not reason:
            raise VisitFlowError("Nombre y motivo son obligatorios para cerrar el turno")
        payload_extra: dict[str, Any] = {}
        if body.observations is not None:
            payload_extra["observations"] = body.observations
        outcome = await self.transition(
            visit_id,
            to_status=body.status.value,
            actor_person_id=actor_person_id,
            actor_name=actor_name,
            at=at,
            extra_payload=payload_extra,
        )
        return outcome.visit if outcome is not None else None

    async def derive(
        self,
        visit_id: UUID,
        *,
        to_department: str,
        reason: str,
        actor_person_id: str,
        actor_name: str | None = None,
        expected_status: str | None = None,
        to_area_id: int | None = None,
        at: datetime | None = None,
    ) -> TransitionOutcome | None:
        """Deriva una visita en atención a otra área.

        Reglas: solo desde `en_atencion`, solo quien hizo la última llamada,
        motivo obligatorio y área destino distinta. Cierra el pasaje actual
        (`handoff`) y abre uno nuevo en el destino; el ticket no cambia.
        """
        if self.audit_repo is None or self.passage_repo is None or self.handoff_repo is None:
            raise AuditNotConfigured(
                "derive() requiere audit_repo, passage_repo y handoff_repo"
            )

        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None

        current = (
            visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status)
        )
        if expected_status is not None and current != expected_status:
            raise VisitStatusConflict(
                f"La visita cambió de estado: esperaba {expected_status}, está en {current}"
            )
        if current != VisitStatus.EN_ATENCION.value:
            raise VisitFlowError("Solo se puede derivar una visita en atención")

        target = (to_department or "").strip()
        if not target:
            raise VisitFlowError("El área destino es obligatoria")
        current_area = (visit.department or "").strip()
        if current_area and target.lower() == current_area.lower():
            raise VisitFlowError("El área destino debe ser distinta del área actual")

        clean_reason = (reason or "").strip()
        if len(clean_reason) < MIN_DERIVATION_REASON_LENGTH:
            raise VisitFlowError(
                "La derivación exige una razón de al menos "
                f"{MIN_DERIVATION_REASON_LENGTH} caracteres"
            )

        passage = await self.passage_repo.get_open(visit_id)
        if passage is None:
            raise VisitFlowError("La visita no tiene un pasaje abierto")
        caller = (passage.called_by_person_id or "").strip()
        if not caller:
            raise VisitFlowError("La visita no tiene funcionario que la haya llamado")
        if caller.lower() != (actor_person_id or "").strip().lower():
            raise VisitPermissionError(
                "Solo el funcionario que atendió la visita puede derivarla"
            )

        now = at or datetime.now(UTC)
        from_area = (passage.area_name or current_area or "").strip()

        # Cerrar el tramo actual antes de abrir el nuevo: el índice parcial
        # exige un solo pasaje abierto por visita.
        await self.passage_repo.update(
            passage.id,
            {"ended_at": now, "end_reason": END_REASON_HANDOFF},
        )
        sequence = await self.passage_repo.next_sequence(visit_id)
        await self.passage_repo.create(
            {
                "visit_id": visit_id,
                "sequence": sequence,
                "area_id": to_area_id,
                "area_name": target,
                "entered_at": now,
            }
        )

        updated = await self.visit_repo.update(
            visit_id,
            {
                "department": target,
                "status": VisitStatus.ESPERA.value,
                "called_at": None,
                "closed_at": None,
            },
        )
        if updated is None:
            return None

        await self.audit_repo.record_transition(
            {
                "visit_id": visit_id,
                "from_status": VisitStatus.EN_ATENCION.value,
                "to_status": VisitStatus.ESPERA.value,
                "is_reversal": False,
                "reason": clean_reason,
                "actor_person_id": actor_person_id,
                "actor_name": actor_name,
            }
        )
        await self.handoff_repo.record(
            {
                "visit_id": visit_id,
                "from_passage_id": passage.id,
                "from_area_name": from_area or "Sin área",
                "to_area_name": target,
                "reason": clean_reason,
                "actor_person_id": actor_person_id,
                "actor_name": actor_name,
            }
        )
        return TransitionOutcome(
            visit=updated,
            from_status=VisitStatus.EN_ATENCION.value,
            to_status=VisitStatus.ESPERA.value,
            is_reversal=False,
            actor_person_id=actor_person_id,
            actor_name=actor_name,
        )

    async def intake(self, visit_id: UUID, body: VisitIntake) -> Visit | None:
        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None
        contributor = await self.contributor_repo.get(visit.contributor_id)
        if contributor is None:
            raise VisitFlowError("Contribuyente no encontrado")
        contributor_payload: dict[str, Any] = {"name": body.name}
        if body.rif is not None:
            existing = await self.contributor_repo.get_by_rif(body.rif)
            if existing is not None and existing.id != contributor.id:
                raise ContributorRifConflict("El RIF ya está registrado en otro contribuyente")
            contributor_payload["rif"] = body.rif
        try:
            updated_contributor = await self.contributor_repo.update(
                visit.contributor_id, contributor_payload
            )
        except IntegrityError as exc:
            raise ContributorRifConflict(
                "El RIF ya está registrado en otro contribuyente"
            ) from exc
        if updated_contributor is None:
            raise VisitFlowError("Contribuyente no encontrado")
        return await self.visit_repo.update(visit_id, {"reason": body.reason})

    async def register_exit(
        self,
        visit_id: UUID,
        exit_data: VisitUpdateExit,
        *,
        at: datetime | None = None,
        actor_person_id: str = "",
        actor_name: str | None = None,
    ) -> Visit | None:
        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None
        if visit.status == VisitStatus.FINALIZADO:
            raise VisitFlowError("La visita ya está finalizada")
        if visit.status not in EXIT_ALLOWED_STATUSES:
            raise VisitFlowError("No se puede registrar salida desde el estado actual")

        now = at or datetime.now(UTC)
        local = self._local_now(now)
        outcome = await self.transition(
            visit_id,
            to_status=VisitStatus.FINALIZADO.value,
            actor_person_id=actor_person_id,
            actor_name=actor_name,
            at=now,
            extra_payload={
                "exit_date": exit_data.exit_date if exit_data.exit_date is not None else local["date"],
                "exit_time": exit_data.exit_time if exit_data.exit_time is not None else local["time"],
            },
        )
        return outcome.visit if outcome is not None else None

    async def record_action(
        self,
        visit_id: UUID,
        *,
        action: str,
        detail: str,
        actor_person_id: str,
        actor_name: str | None = None,
    ) -> VisitAction | None:
        """Bitácora libre del trámite: qué hizo el funcionario, con hora y autor."""
        if self.audit_repo is None:
            raise AuditNotConfigured(
                "record_action() requiere audit_repo: toda acción se audita"
            )
        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None
        return await self.audit_repo.record_action(
            {
                "visit_id": visit_id,
                "action": action,
                "detail": detail,
                "actor_person_id": actor_person_id,
                "actor_name": actor_name,
            }
        )

    async def audit(self, visit_id: UUID) -> dict[str, Any] | None:
        """Historia de la visita: transiciones + bitácora, cronológicas."""
        if self.audit_repo is None:
            raise AuditNotConfigured("audit() requiere audit_repo")
        visit = await self.visit_repo.get(visit_id)
        if visit is None:
            return None
        transitions = await self.audit_repo.list_transitions(visit_id)
        actions = await self.audit_repo.list_actions(visit_id)
        passages = (
            await self.passage_repo.list_all_for_visit(visit_id)
            if self.passage_repo is not None
            else []
        )
        handoffs = (
            await self.handoff_repo.list_by_visit(visit_id)
            if self.handoff_repo is not None
            else []
        )
        return {
            "transitions": transitions,
            "actions": actions,
            "passages": passages,
            "handoffs": handoffs,
        }

    async def day_metrics(
        self, target_date: date, *, department: str | None = None
    ) -> VisitDayMetrics:
        visits = await self.visit_repo.list_by_entry_date(target_date)
        if department is not None:
            # Filtro en memoria: la vista previa de área es un recurso de
            # desarrollo y el volumen de un día no justifica tocar el repo.
            visits = [v for v in visits if (v.department or "") == department]
        waiting = 0
        in_service = 0
        closed = 0
        exited = 0
        stays: list[int] = []
        for visit in visits:
            if visit.status == VisitStatus.ESPERA:
                waiting += 1
            elif visit.status == VisitStatus.EN_ATENCION:
                in_service += 1
            elif visit.status in CLOSE_STATUSES:
                closed += 1
            elif visit.status == VisitStatus.FINALIZADO:
                exited += 1
            metrics = visit_duration_metrics(
                entry_date=visit.entry_date,
                entry_time=visit.entry_time,
                called_at=visit.called_at,
                closed_at=visit.closed_at,
                exit_at=visit.exit_at,
            )
            if metrics["stay_seconds"] is not None:
                stays.append(metrics["stay_seconds"])

        waits: list[int] = []
        attentions: list[int] = []
        if self.passage_repo is None:
            # Compatibilidad con servicios sin repositorio de pasajes.
            for visit in visits:
                metrics = visit_duration_metrics(
                    entry_date=visit.entry_date,
                    entry_time=visit.entry_time,
                    called_at=visit.called_at,
                    closed_at=visit.closed_at,
                    exit_at=visit.exit_at,
                )
                if metrics["wait_seconds"] is not None:
                    waits.append(metrics["wait_seconds"])
                if metrics["attention_seconds"] is not None:
                    attentions.append(metrics["attention_seconds"])
        else:
            rows = await self.passage_repo.list_by_entry_date(target_date)
            for passage, visit in rows:
                if department is not None and (visit.department or "") != department:
                    continue
                wait, attention = self._passage_durations(passage)
                if wait is not None:
                    waits.append(wait)
                if attention is not None:
                    attentions.append(attention)

        return VisitDayMetrics(
            target_date=target_date,
            waiting=waiting,
            in_service=in_service,
            closed=closed,
            exited=exited,
            avg_wait_seconds=_average(waits),
            avg_attention_seconds=_average(attentions),
            avg_stay_seconds=_average(stays),
        )

    async def update(self, visit_id: UUID, visit_data: VisitUpdate) -> Visit | None:
        payload = visit_data.model_dump(exclude_unset=True)
        payload.pop("status", None)
        fiscal_identifier = payload.get("fiscal_id")
        if fiscal_identifier is not None:
            fiscal = await self._resolve_fiscal(fiscal_identifier)
            if fiscal is None:
                raise ValueError("Fiscal no existe")
            if not fiscal.status:
                raise ValueError("Fiscal inactivo")
            payload["fiscal_id"] = fiscal.id

        current = await self.visit_repo.get(visit_id)
        if current is None:
            return None

        new_entry_date = payload.get("entry_date", current.entry_date)
        new_entry_time = payload.get("entry_time", current.entry_time)
        entry_changed = (
            new_entry_date != current.entry_date or new_entry_time != current.entry_time
        )
        first_passage: VisitPassage | None = None
        if entry_changed and self.passage_repo is not None:
            passages = await self.passage_repo.list_all_for_visit(visit_id)
            first_passage = passages[0] if passages else None
            if first_passage is not None and first_passage.called_at is not None:
                raise VisitFlowError(
                    "No se puede cambiar la hora de ingreso después de la primera llamada"
                )

        updated = await self.visit_repo.update(visit_id, payload)
        if updated is not None and entry_changed and first_passage is not None:
            entered_at = datetime.combine(
                new_entry_date, new_entry_time, tzinfo=VENEZUELA_TZ
            ).astimezone(UTC)
            await self.passage_repo.update(  # type: ignore[union-attr]
                first_passage.id, {"entered_at": entered_at}
            )
        return updated

    async def mark_as_attended(self, visit_id: UUID) -> Visit | None:
        visit = await self.visit_repo.mark_as_attended(visit_id)
        if visit is not None and self.passage_repo is not None:
            passage = await self.passage_repo.get_open(visit_id)
            if passage is not None:
                await self.passage_repo.update(
                    passage.id, {"closed_at": datetime.now(UTC)}
                )
        return visit

    async def soft_delete(self, visit_id: UUID) -> Visit | None:
        return await self.visit_repo.soft_delete(visit_id)

    async def history(
        self,
        *,
        rif: str | None = None,
        contributor_name: str | None = None,
        file_number: str | None = None,
        department: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        status_list: list[VisitStatus] | None = None,
        skip: int = 0,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return await self.visit_repo.list_history(
            rif=rif,
            contributor_name=contributor_name,
            file_number=file_number,
            department=department,
            date_from=date_from,
            date_to=date_to,
            status_list=status_list,
            skip=skip,
            limit=limit,
        )

    async def history_count(
        self,
        *,
        rif: str | None = None,
        contributor_name: str | None = None,
        file_number: str | None = None,
        department: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        status_list: list[VisitStatus] | None = None,
    ) -> int:
        return await self.visit_repo.count_history(
            rif=rif,
            contributor_name=contributor_name,
            file_number=file_number,
            department=department,
            date_from=date_from,
            date_to=date_to,
            status_list=status_list,
        )

    # ------------------------------------------------------------------
    # Reportes F4: por área, por funcionario, reversiones y atención en vivo
    # ------------------------------------------------------------------

    @staticmethod
    def _report_range(
        date_from: date | None, date_to: date | None
    ) -> tuple[datetime | None, datetime | None]:
        """Rango local (Venezuela) convertido a UTC para comparar `entered_at`."""
        entered_from = (
            datetime.combine(date_from, time.min, tzinfo=VENEZUELA_TZ).astimezone(UTC)
            if date_from is not None
            else None
        )
        entered_to = (
            datetime.combine(
                date_to + timedelta(days=1), time.min, tzinfo=VENEZUELA_TZ
            ).astimezone(UTC)
            if date_to is not None
            else None
        )
        return entered_from, entered_to

    @staticmethod
    def _passage_durations(
        passage: VisitPassage,
    ) -> tuple[int | None, int | None]:
        """Espera y atención del tramo, en segundos. Nunca negativos."""
        entered = _utc(passage.entered_at)
        called = _utc(passage.called_at)
        closed = _utc(passage.closed_at)
        wait = (
            max(0, int((called - entered).total_seconds()))
            if entered is not None and called is not None
            else None
        )
        attention = (
            max(0, int((closed - called).total_seconds()))
            if called is not None and closed is not None
            else None
        )
        return wait, attention

    async def report_areas(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
    ) -> list[AreaReportItem]:
        """Agregado por área del rango: volúmenes y tiempos promedio.

        Con pasajes, una persona derivada de A a B cuenta una atención en
        cada área con sus propios tiempos. `visitas` sigue siendo el número
        de personas distintas. Sin repositorio de pasajes (tests viejos) se
        usa la lógica anterior sobre la visita completa.
        """
        if self.passage_repo is None:
            visits = await self.visit_repo.list_by_entry_date_range(
                date_from=date_from, date_to=date_to, department=department
            )
            groups_legacy: dict[str, list[Visit]] = {}
            for visit in visits:
                key = (visit.department or "").strip() or "Sin área"
                groups_legacy.setdefault(key, []).append(visit)

            legacy_items: list[AreaReportItem] = []
            for name in sorted(groups_legacy):
                bucket = groups_legacy[name]
                waits: list[int] = []
                attentions: list[int] = []
                esperas = en_atencion = cerradas = finalizadas = 0
                for visit in bucket:
                    status_value = (
                        visit.status.value
                        if isinstance(visit.status, VisitStatus)
                        else str(visit.status)
                    )
                    if status_value == VisitStatus.ESPERA.value:
                        esperas += 1
                    elif status_value == VisitStatus.EN_ATENCION.value:
                        en_atencion += 1
                    elif status_value == VisitStatus.FINALIZADO.value:
                        finalizadas += 1
                    else:
                        cerradas += 1
                    metrics = visit_duration_metrics(
                        entry_date=visit.entry_date,
                        entry_time=visit.entry_time,
                        called_at=visit.called_at,
                        closed_at=visit.closed_at,
                        exit_at=visit.exit_at,
                    )
                    if metrics["wait_seconds"] is not None:
                        waits.append(metrics["wait_seconds"])
                    if metrics["attention_seconds"] is not None:
                        attentions.append(metrics["attention_seconds"])
                legacy_items.append(
                    AreaReportItem(
                        department=name,
                        total=len(bucket),
                        visitas=len(bucket),
                        atenciones=len(bucket),
                        esperas=esperas,
                        esperando=esperas,
                        en_atencion=en_atencion,
                        cerradas=cerradas,
                        finalizadas=finalizadas,
                        avg_wait_seconds=_average(waits),
                        avg_attention_seconds=_average(attentions),
                    )
                )
            return legacy_items

        entered_from, entered_to = self._report_range(date_from, date_to)
        rows = await self.passage_repo.list_by_entry_range(
            entered_from=entered_from,
            entered_to=entered_to,
            department=department,
        )
        groups: dict[str, list[tuple[VisitPassage, Visit]]] = {}
        for passage, visit in rows:
            key = (passage.area_name or "").strip() or "Sin área"
            groups.setdefault(key, []).append((passage, visit))

        close_values = {status.value for status in CLOSE_STATUSES}
        items: list[AreaReportItem] = []
        for name in sorted(groups):
            bucket = groups[name]
            visit_ids: set[UUID] = set()
            waits: list[int] = []
            attentions: list[int] = []
            esperando = en_atencion = cerradas = derivadas = finalizadas = 0
            for passage, visit in bucket:
                visit_ids.add(visit.id)
                status_value = (
                    visit.status.value
                    if isinstance(visit.status, VisitStatus)
                    else str(visit.status)
                )
                ended = _utc(passage.ended_at)
                if ended is not None:
                    if passage.end_reason == END_REASON_HANDOFF:
                        derivadas += 1
                    elif passage.end_reason == END_REASON_EXIT:
                        finalizadas += 1
                    if passage.closed_at is not None:
                        cerradas += 1
                elif status_value == VisitStatus.ESPERA.value:
                    esperando += 1
                elif status_value == VisitStatus.EN_ATENCION.value:
                    en_atencion += 1
                elif status_value in close_values:
                    cerradas += 1
                elif status_value == VisitStatus.FINALIZADO.value:
                    finalizadas += 1
                wait, attention = self._passage_durations(passage)
                if wait is not None:
                    waits.append(wait)
                if attention is not None:
                    attentions.append(attention)
            items.append(
                AreaReportItem(
                    department=name,
                    total=len(bucket),
                    visitas=len(visit_ids),
                    atenciones=len(bucket),
                    esperas=esperando,
                    esperando=esperando,
                    en_atencion=en_atencion,
                    cerradas=cerradas,
                    derivadas=derivadas,
                    finalizadas=finalizadas,
                    avg_wait_seconds=_average(waits),
                    avg_attention_seconds=_average(attentions),
                )
            )
        return items

    async def report_officers(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
        departments: list[str] | tuple[str, ...] | None = None,
        actor_person_id: str | None = None,
    ) -> list[OfficerReportItem]:
        """Quién atendió cuántas personas y en cuánto tiempo.

        Con pasajes, la última llamada de **cada tramo** manda: el funcionario
        de A y el de B cuentan su propia atención, aunque la visita sea la
        misma. Sin pasajes se conserva la derivación desde la auditoría.

        `departments` acota a un conjunto de coordinaciones (alcance del rol,
        F5) y `actor_person_id` a una sola persona (el fiscal ve lo suyo).
        """
        if self.passage_repo is None:
            if self.audit_repo is None:
                raise AuditNotConfigured("report_officers() requiere audit_repo")
            rows = await self.audit_repo.list_call_transitions_in_range(
                date_from=date_from, date_to=date_to
            )
            last_call: dict[UUID, tuple[Any, Visit]] = {}
            for row in rows:
                last_call[row["visit"].id] = (row["transition"], row["visit"])

            stats_legacy: dict[str, dict[str, Any]] = {}
            for transition, visit in last_call.values():
                if department is not None and (visit.department or "") != department:
                    continue
                if departments is not None and (visit.department or "") not in departments:
                    continue
                actor_id = transition.actor_person_id
                if actor_person_id is not None and actor_id != actor_person_id:
                    continue
                entry = stats_legacy.setdefault(
                    actor_id,
                    {
                        "actor_name": transition.actor_name,
                        "atenciones": 0,
                        "waits": [],
                        "attentions": [],
                    },
                )
                if transition.actor_name and not entry["actor_name"]:
                    entry["actor_name"] = transition.actor_name
                entry["atenciones"] += 1
                metrics = visit_duration_metrics(
                    entry_date=visit.entry_date,
                    entry_time=visit.entry_time,
                    called_at=visit.called_at,
                    closed_at=visit.closed_at,
                    exit_at=visit.exit_at,
                )
                if metrics["wait_seconds"] is not None:
                    entry["waits"].append(metrics["wait_seconds"])
                if metrics["attention_seconds"] is not None:
                    entry["attentions"].append(metrics["attention_seconds"])

            legacy_items = [
                OfficerReportItem(
                    actor_person_id=actor_id,
                    actor_name=entry["actor_name"],
                    atenciones=entry["atenciones"],
                    avg_wait_seconds=_average(entry["waits"]),
                    avg_attention_seconds=_average(entry["attentions"]),
                )
                for actor_id, entry in stats_legacy.items()
            ]
            legacy_items.sort(key=lambda item: (-item.atenciones, item.actor_name or ""))
            return legacy_items

        entered_from, entered_to = self._report_range(date_from, date_to)
        rows = await self.passage_repo.list_called_by_entry_range(
            entered_from=entered_from, entered_to=entered_to
        )

        stats: dict[str, dict[str, Any]] = {}
        for passage, visit in rows:
            if department is not None and (visit.department or "") != department:
                continue
            if departments is not None and (visit.department or "") not in departments:
                continue
            actor_id = (passage.called_by_person_id or "").strip()
            if not actor_id:
                continue
            if actor_person_id is not None and actor_id != actor_person_id:
                continue
            entry = stats.setdefault(
                actor_id,
                {
                    "actor_name": passage.called_by_name,
                    "atenciones": 0,
                    "waits": [],
                    "attentions": [],
                },
            )
            if passage.called_by_name and not entry["actor_name"]:
                entry["actor_name"] = passage.called_by_name
            entry["atenciones"] += 1
            wait, attention = self._passage_durations(passage)
            if wait is not None:
                entry["waits"].append(wait)
            if attention is not None:
                entry["attentions"].append(attention)

        items = [
            OfficerReportItem(
                actor_person_id=actor_id,
                actor_name=entry["actor_name"],
                atenciones=entry["atenciones"],
                avg_wait_seconds=_average(entry["waits"]),
                avg_attention_seconds=_average(entry["attentions"]),
            )
            for actor_id, entry in stats.items()
        ]
        items.sort(key=lambda item: (-item.atenciones, item.actor_name or ""))
        return items

    async def list_reversals(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
    ) -> list[ReversalReportItem]:
        """Reversiones auditadas del rango: quién movió hacia atrás y por qué."""
        if self.audit_repo is None:
            raise AuditNotConfigured("list_reversals() requiere audit_repo")
        rows = await self.audit_repo.list_reversals_in_range(
            date_from=date_from, date_to=date_to, department=department
        )
        return [ReversalReportItem.model_validate(row) for row in rows]

    async def list_derivations(
        self,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        department: str | None = None,
    ) -> list[DerivationReportItem]:
        """Derivaciones del rango: origen, destino, motivo y funcionario."""
        if self.handoff_repo is None:
            raise AuditNotConfigured("list_derivations() requiere handoff_repo")
        created_from, created_to = self._report_range(date_from, date_to)
        rows = await self.handoff_repo.list_in_range(
            created_from=created_from,
            created_to=created_to,
            department=department,
        )
        return [DerivationReportItem.model_validate(row) for row in rows]

    async def live_active(
        self, *, department: str | None = None
    ) -> list[ActiveAttentionItem]:
        """Vista en vivo 'quién atiende qué'.

        Con pasajes se lee el funcionario del tramo abierto, que es el único
        vigente después de una derivación. Sin pasajes se conserva la
        auditoría de la última llamada.
        """
        if self.passage_repo is not None:
            rows = await self.passage_repo.list_open_by_area(department=department)
            items = []
            for passage, visit in rows:
                contributor = visit.contributor
                items.append(
                    ActiveAttentionItem(
                        visit_id=visit.id,
                        ticket_no=visit.ticket_no,
                        department=passage.area_name,
                        contributor_name=contributor.name if contributor else None,
                        actor_person_id=passage.called_by_person_id,
                        actor_name=passage.called_by_name,
                        called_at=passage.called_at,
                    )
                )
            return items

        if self.audit_repo is None:
            raise AuditNotConfigured("live_active() requiere audit_repo")
        visits = await self.visit_repo.list_active(department=department)
        if not visits:
            return []
        calls = await self.audit_repo.list_call_transitions_by_visit_ids(
            [visit.id for visit in visits]
        )
        last_call: dict[UUID, Any] = {}
        for call in calls:  # cronológicas: la última gana
            last_call[call.visit_id] = call
        items = []
        for visit in visits:
            call = last_call.get(visit.id)
            contributor = visit.contributor
            items.append(
                ActiveAttentionItem(
                    visit_id=visit.id,
                    ticket_no=visit.ticket_no,
                    department=visit.department,
                    contributor_name=contributor.name if contributor else None,
                    actor_person_id=call.actor_person_id if call else None,
                    actor_name=call.actor_name if call else None,
                    called_at=visit.called_at,
                )
            )
        return items
