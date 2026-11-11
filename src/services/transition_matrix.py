"""
Matriz de transiciones de estado de visita.

Regla de irreversibilidad:
- Adelante (definida en FORWARD): permitido sin razón.
- Atrás o lateral (REVERSALS): exige razón >= MIN_REVERSAL_REASON_LENGTH
  y se audita con `is_reversal=True`.
- `finalizado` nunca retrocede: transición FORBIDDEN para todo destino.
Última mod: 2026-11-11 | Changes: F2 — matriz + clasificación pura.
"""

from datetime import datetime

from src.models.visit import VisitStatus

MIN_REVERSAL_REASON_LENGTH = 10

FORWARD: frozenset[tuple[str, str]] = frozenset(
    {
        # Llamar al siguiente
        (VisitStatus.ESPERA.value, VisitStatus.EN_ATENCION.value),
        # Cerrar la atención
        (VisitStatus.EN_ATENCION.value, VisitStatus.ATENDIDO.value),
        (VisitStatus.EN_ATENCION.value, VisitStatus.INCOMPLETO.value),
        (VisitStatus.EN_ATENCION.value, VisitStatus.REMITIDO.value),
        # Salida de las instalaciones
        (VisitStatus.ESPERA.value, VisitStatus.FINALIZADO.value),
        (VisitStatus.EN_ATENCION.value, VisitStatus.FINALIZADO.value),
        (VisitStatus.ATENDIDO.value, VisitStatus.FINALIZADO.value),
        (VisitStatus.INCOMPLETO.value, VisitStatus.FINALIZADO.value),
        (VisitStatus.REMITIDO.value, VisitStatus.FINALIZADO.value),
        # La garita descarta o reprograma un turno sin atenderlo
        (VisitStatus.ESPERA.value, VisitStatus.RECHAZADO.value),
        (VisitStatus.ESPERA.value, VisitStatus.REPROGRAMADO.value),
    }
)

REVERSALS: frozenset[tuple[str, str]] = frozenset(
    {
        # Devolver a la cola / reabrir atención
        (VisitStatus.EN_ATENCION.value, VisitStatus.ESPERA.value),
        (VisitStatus.ATENDIDO.value, VisitStatus.EN_ATENCION.value),
        (VisitStatus.INCOMPLETO.value, VisitStatus.EN_ATENCION.value),
        (VisitStatus.REMITIDO.value, VisitStatus.EN_ATENCION.value),
        (VisitStatus.ATENDIDO.value, VisitStatus.ESPERA.value),
        (VisitStatus.INCOMPLETO.value, VisitStatus.ESPERA.value),
        (VisitStatus.REMITIDO.value, VisitStatus.ESPERA.value),
        # Reincorporar lo descartado
        (VisitStatus.RECHAZADO.value, VisitStatus.ESPERA.value),
        (VisitStatus.REPROGRAMADO.value, VisitStatus.ESPERA.value),
        # Corregir un cierre errado hacia otro cierre
        (VisitStatus.INCOMPLETO.value, VisitStatus.ATENDIDO.value),
        (VisitStatus.REMITIDO.value, VisitStatus.ATENDIDO.value),
        (VisitStatus.ATENDIDO.value, VisitStatus.INCOMPLETO.value),
        (VisitStatus.REMITIDO.value, VisitStatus.INCOMPLETO.value),
        (VisitStatus.ATENDIDO.value, VisitStatus.REMITIDO.value),
        (VisitStatus.INCOMPLETO.value, VisitStatus.REMITIDO.value),
    }
)

FORBIDDEN: frozenset[tuple[str, str]] = frozenset(
    {
        # `finalizado` es terminal: nunca retrocede ni se reabre
        (VisitStatus.FINALIZADO.value, target)
        for target in (
            VisitStatus.ESPERA.value,
            VisitStatus.EN_ATENCION.value,
            VisitStatus.ATENDIDO.value,
            VisitStatus.INCOMPLETO.value,
            VisitStatus.REMITIDO.value,
            VisitStatus.RECHAZADO.value,
            VisitStatus.REPROGRAMADO.value,
        )
    }
)

FORWARD_MOVES = "forward"
REVERSAL_MOVES = "reversal"
FORBIDDEN_MOVES = "forbidden"
NOOP_MOVES = "noop"


def classify_transition(from_status: str, to_status: str) -> str:
    """Clasifica el movimiento: forward / reversal / forbidden / noop."""
    if from_status == to_status:
        return NOOP_MOVES
    move = (from_status, to_status)
    if move in FORWARD:
        return FORWARD_MOVES
    if move in REVERSALS:
        return REVERSAL_MOVES
    return FORBIDDEN_MOVES


def validate_reversal_reason(kind: str, reason: str | None) -> str | None:
    """Razón para reversiones; None si no aplica.

    Devuelve el mensaje de error o None si la reversión está bien justificada.
    """
    if kind != REVERSAL_MOVES:
        return None
    if reason is None or len(reason.strip()) < MIN_REVERSAL_REASON_LENGTH:
        return (
            "La reversión exige una razón de al menos " f"{MIN_REVERSAL_REASON_LENGTH} caracteres"
        )
    return None


def transition_payload(from_status: str, to_status: str, at: datetime) -> dict[str, object]:
    """Efectos colaterales del cambio de estado sobre la fila `visit`."""
    payload: dict[str, object] = {"status": to_status}
    # Llamada: se marca solo al entrar a atención (la llamada original).
    if from_status == VisitStatus.ESPERA.value and to_status == VisitStatus.EN_ATENCION.value:
        payload["called_at"] = at
    # Cierre: cualquier salida de atención hacia un estado cerrado.
    if from_status == VisitStatus.EN_ATENCION.value and to_status != VisitStatus.ESPERA.value:
        payload["closed_at"] = at
    # Salida de las instalaciones.
    if to_status == VisitStatus.FINALIZADO.value:
        payload["exit_at"] = at
    return payload
