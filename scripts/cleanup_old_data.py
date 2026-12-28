"""
Limpieza de visitas finalizadas antiguas y archivos huérfanos del storage local.

Por defecto es una SIMULACIÓN (`--dry-run`): solo informa qué borraría.
Para ejecutar la limpieza real:

    uv run python scripts/cleanup_old_data.py --apply
    uv run python scripts/cleanup_old_data.py --visits-days 730 --orphan-files-days 60 --apply

Qué elimina:
- Visitas con salida registrada (`exit_at`) anterior al corte de retención, junto
  con sus fotos (BD + archivos), transiciones, acciones, pasajes, handoffs y
  accesos de turno. Las visitas sin salida no se tocan.
- Archivos del storage local que ya no referencia ninguna foto en BD y cuyo
  `mtime` es más antiguo que `--orphan-files-days`.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import delete, func, select

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.models.photo import Photo  # noqa: E402
from src.models.turn import TurnCall, VisitTurnAccess  # noqa: E402
from src.models.visit import Visit  # noqa: E402
from src.models.visit_audit import VisitAction, VisitTransition  # noqa: E402
from src.models.visit_passage import VisitHandoff, VisitPassage  # noqa: E402

#: Tablas hijas con FK a `visit.id`, en orden seguro de borrado.
CHILD_TABLES = (
    VisitHandoff,
    VisitPassage,
    TurnCall,
    VisitTurnAccess,
    VisitTransition,
    VisitAction,
)


@dataclass
class CleanupSummary:
    dry_run: bool
    visits_days: int
    orphan_files_days: int
    cutoff_visits: datetime
    cutoff_files: datetime
    visits: int = 0
    photos: int = 0
    photo_bytes: int = 0
    transitions: int = 0
    actions: int = 0
    passages: int = 0
    handoffs: int = 0
    turn_calls: int = 0
    turn_accesses: int = 0
    deleted_files: int = 0
    orphan_files: list[Path] = field(default_factory=list)


def _naive_utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)


def resolve_storage_root(local_storage_path: str) -> Path:
    path = Path(local_storage_path)
    return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()


def find_orphan_files(
    storage_root: Path,
    referenced_keys: set[str],
    cutoff: datetime,
) -> list[Path]:
    """Archivos del storage local sin fila en `photo` y con mtime anterior al corte."""
    if not storage_root.is_dir():
        return []
    referenced = {key.replace("\\", "/").lstrip("/") for key in referenced_keys}
    cutoff_ts = cutoff.replace(tzinfo=UTC).timestamp()
    orphans: list[Path] = []
    for candidate in sorted(storage_root.rglob("*")):
        if not candidate.is_file():
            continue
        key = candidate.relative_to(storage_root).as_posix()
        if key in referenced:
            continue
        try:
            if candidate.stat().st_mtime < cutoff_ts:
                orphans.append(candidate)
        except OSError:
            continue
    return orphans


async def cleanup_old_data(
    session,
    *,
    storage_root: Path,
    visits_days: int,
    orphan_files_days: int,
    apply: bool = False,
    now: datetime | None = None,
) -> CleanupSummary:
    """Obtiene el resumen y, si `apply` es True, elimina los datos indicados."""
    current = now or datetime.now(UTC)
    cutoff_visits = _naive_utc(current - timedelta(days=visits_days))
    cutoff_files = _naive_utc(current - timedelta(days=orphan_files_days))
    summary = CleanupSummary(
        dry_run=not apply,
        visits_days=visits_days,
        orphan_files_days=orphan_files_days,
        cutoff_visits=cutoff_visits,
        cutoff_files=cutoff_files,
    )

    visit_ids: list[UUID] = list(
        (
            await session.execute(
                select(Visit.id).where(
                    Visit.exit_at.is_not(None),
                    Visit.exit_at < cutoff_visits,
                )
            )
        )
        .scalars()
        .all()
    )
    summary.visits = len(visit_ids)

    photo_rows: list[tuple[str, int | None]] = []
    if visit_ids:
        for model in CHILD_TABLES:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(model)
                    .where(model.visit_id.in_(visit_ids))
                )
            ).scalar_one()
            mapping = {
                VisitHandoff: "handoffs",
                VisitPassage: "passages",
                TurnCall: "turn_calls",
                VisitTurnAccess: "turn_accesses",
                VisitTransition: "transitions",
                VisitAction: "actions",
            }
            setattr(summary, mapping[model], int(count))

        photo_rows = [
            (row[0], row[1])
            for row in (
                await session.execute(
                    select(Photo.object_key, Photo.size).where(
                        Photo.visit_id.in_(visit_ids)
                    )
                )
            ).all()
        ]
    summary.photos = len(photo_rows)
    summary.photo_bytes = sum(int(size or 0) for _, size in photo_rows)

    referenced_keys = set(
        (await session.execute(select(Photo.object_key))).scalars().all()
    )
    photo_keys_to_delete = {key for key, _ in photo_rows}
    remaining_referenced = referenced_keys - photo_keys_to_delete
    summary.orphan_files = find_orphan_files(
        storage_root, remaining_referenced, cutoff_files
    )

    if not apply:
        return summary

    # --- Borrado real -----------------------------------------------------
    for key, _ in photo_rows:
        target = (storage_root / key).resolve()
        try:
            target.relative_to(storage_root.resolve())
        except ValueError:
            continue
        if target.is_file():
            target.unlink()
            summary.deleted_files += 1

    if visit_ids:
        for model in CHILD_TABLES:
            await session.execute(delete(model).where(model.visit_id.in_(visit_ids)))
        await session.execute(delete(Photo).where(Photo.visit_id.in_(visit_ids)))
        await session.execute(delete(Visit).where(Visit.id.in_(visit_ids)))

    for orphan in summary.orphan_files:
        if orphan.is_file():
            orphan.unlink()
            summary.deleted_files += 1

    await session.commit()
    return summary


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Limpieza de visitas antiguas y archivos huérfanos (dry-run por defecto)"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Ejecuta el borrado real. Sin esta bandera solo simula.",
    )
    parser.add_argument(
        "--visits-days",
        type=int,
        default=365,
        help="Antigüedad mínima (días desde la salida) para borrar visitas (default: 365).",
    )
    parser.add_argument(
        "--orphan-files-days",
        type=int,
        default=30,
        help="Antigüedad mínima (días) de archivos sin referencia en BD (default: 30).",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="Sobrescribe DATABASE_URL solo para esta ejecución.",
    )
    return parser.parse_args(argv)


def _print_summary(summary: CleanupSummary) -> None:
    mode = "SIMULACIÓN (usa --apply para borrar)" if summary.dry_run else "APLICADO"
    print(f"Limpieza SAC — {mode}")
    print(f"  Visitas con salida antes de {summary.cutoff_visits:%Y-%m-%d %H:%M} UTC: {summary.visits}")
    print(
        f"    fotos: {summary.photos} ({summary.photo_bytes / (1024 * 1024):.2f} MB) | "
        f"transiciones: {summary.transitions} | acciones: {summary.actions}"
    )
    print(
        f"    pasajes: {summary.passages} | handoffs: {summary.handoffs} | "
        f"llamados: {summary.turn_calls} | accesos de turno: {summary.turn_accesses}"
    )
    print(
        f"  Archivos huérfanos antes de {summary.cutoff_files:%Y-%m-%d %H:%M} UTC: "
        f"{len(summary.orphan_files)}"
    )
    for orphan in summary.orphan_files[:10]:
        print(f"    - {orphan.name}")
    if len(summary.orphan_files) > 10:
        print(f"    ... y {len(summary.orphan_files) - 10} más")
    if not summary.dry_run:
        print(f"  Archivos eliminados: {summary.deleted_files}")


async def _run(args: argparse.Namespace) -> CleanupSummary:
    if args.visits_days < 0 or args.orphan_files_days < 0:
        raise ValueError("Los días de retención deben ser >= 0")
    from src.core.config import get_settings
    from src.core.database import AsyncSessionLocal

    settings = get_settings()
    storage_root = resolve_storage_root(settings.LOCAL_STORAGE_PATH)
    async with AsyncSessionLocal() as session:
        return await cleanup_old_data(
            session,
            storage_root=storage_root,
            visits_days=args.visits_days,
            orphan_files_days=args.orphan_files_days,
            apply=bool(args.apply),
        )


def _configure_stdout_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def main(argv: list[str] | None = None) -> int:
    _configure_stdout_utf8()
    args = _parse_args(argv)
    if args.database_url:
        import os

        os.environ["DATABASE_URL"] = args.database_url
    try:
        summary = asyncio.run(_run(args))
    except Exception as exc:  # noqa: BLE001 - script CLI
        print(f"Limpieza falló: {type(exc).__name__}: {exc}")
        return 1
    _print_summary(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
