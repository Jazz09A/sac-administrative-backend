"""
Backup de la base Postgres + storage local, con retención de copias.

Uso:
    uv run python scripts/backup.py
    uv run python scripts/backup.py --output-dir D:\\backups\\sac --keep 14
    uv run python scripts/backup.py --pg-dump "C:\\Program Files\\PostgreSQL\\16\\bin\\pg_dump.exe"
    uv run python scripts/backup.py --dry-run

Genera en el directorio de salida (default `backups/`):
    db_<YYYYMMDD-HHMMSS>.dump   (pg_dump formato custom, restaurable con pg_restore)
    storage_<YYYYMMDD-HHMMSS>.zip (copia de LOCAL_STORAGE_PATH, si STORAGE_PROVIDER=local)

Después elimina las copias más antiguas dejando solo las últimas `--keep`.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import URL, make_url

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

DB_PREFIX = "db_"
STORAGE_PREFIX = "storage_"
TIMESTAMP_FORMAT = "%Y%m%d-%H%M%S"


def _pg_dump_url(database_url: str) -> URL:
    """Convierte la URL async de SQLAlchemy a los datos que entiende pg_dump."""
    url = make_url(database_url)
    driver = url.drivername.split("+", 1)[0]
    return url.set(drivername=driver)


def _pg_env(password: str | None) -> dict[str, str]:
    env = os.environ.copy()
    if password:
        env["PGPASSWORD"] = password
    return env


def resolve_pg_dump(explicit: str | None = None) -> str:
    candidate = explicit or os.environ.get("PG_DUMP") or shutil.which("pg_dump")
    if not candidate:
        raise FileNotFoundError(
            "No se encontró pg_dump. Instala el cliente de PostgreSQL o pasa "
            "--pg-dump /ruta/a/pg_dump (o la variable PG_DUMP)."
        )
    return candidate


def backup_database(
    database_url: str,
    output_dir: Path,
    timestamp: str,
    *,
    pg_dump: str | None = None,
    dry_run: bool = False,
) -> Path:
    """Ejecuta pg_dump en formato custom hacia `db_<timestamp>.dump`."""
    destination = output_dir / f"{DB_PREFIX}{timestamp}.dump"
    if dry_run:
        return destination

    url = _pg_dump_url(database_url)
    binary = resolve_pg_dump(pg_dump)
    cmd = [binary, "--format=custom", "--no-owner", "--no-privileges"]
    if url.host:
        cmd += ["--host", url.host]
    if url.port:
        cmd += ["--port", str(url.port)]
    if url.username:
        cmd += ["--username", url.username]
    cmd += ["--dbname", url.database or "", "--file", str(destination)]

    output_dir.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        cmd,
        env=_pg_env(url.password),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        destination.unlink(missing_ok=True)
        raise RuntimeError(f"pg_dump falló ({result.returncode}): {result.stderr.strip()}")
    return destination


def backup_storage(
    storage_path: Path,
    output_dir: Path,
    timestamp: str,
    *,
    dry_run: bool = False,
) -> Path | None:
    """Comprime el directorio de storage local en `storage_<timestamp>.zip`."""
    source = storage_path.resolve()
    if not source.is_dir():
        return None
    destination = output_dir / f"{STORAGE_PREFIX}{timestamp}.zip"
    if dry_run:
        return destination

    output_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for file_path in sorted(source.rglob("*")):
            if file_path.is_file():
                archive.write(file_path, file_path.relative_to(source))
    return destination


def list_backup_sets(output_dir: Path) -> list[str]:
    """Timestamps de copias existentes, de la más vieja a la más reciente."""
    if not output_dir.is_dir():
        return []
    stamps: set[str] = set()
    for prefix, suffix in ((DB_PREFIX, ".dump"), (STORAGE_PREFIX, ".zip")):
        for path in output_dir.glob(f"{prefix}*{suffix}"):
            stamp = path.name[len(prefix) : -len(suffix)]
            if stamp:
                stamps.add(stamp)
    return sorted(stamps)


def prune_old_backups(output_dir: Path, keep: int, *, dry_run: bool = False) -> list[Path]:
    """Elimina los conjuntos de backup más antiguos y conserva los últimos `keep`."""
    keep = max(1, keep)
    stamps = list_backup_sets(output_dir)
    expired = stamps[:-keep] if len(stamps) > keep else []
    removed: list[Path] = []
    for stamp in expired:
        for filename in (
            f"{DB_PREFIX}{stamp}.dump",
            f"{STORAGE_PREFIX}{stamp}.zip",
        ):
            path = output_dir / filename
            if path.is_file():
                removed.append(path)
                if not dry_run:
                    path.unlink(missing_ok=True)
    return removed


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Backup de Postgres + storage local")
    parser.add_argument(
        "--output-dir",
        default=str(PROJECT_ROOT / "backups"),
        help="Directorio destino de las copias (default: backups/).",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=7,
        help="Cantidad de copias recientes a conservar (default: 7).",
    )
    parser.add_argument(
        "--pg-dump",
        default=None,
        help="Ruta al binario pg_dump (o variable de entorno PG_DUMP).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Muestra qué se haría sin ejecutar pg_dump ni escribir archivos.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    from src.core.config import get_settings

    settings = get_settings()
    output_dir = Path(args.output_dir)
    timestamp = datetime.now(UTC).strftime(TIMESTAMP_FORMAT)
    dry_run = bool(args.dry_run)

    print(f"Backup SAC -> {output_dir} ({'simulación' if dry_run else 'ejecución'})")
    db_path = backup_database(
        settings.DATABASE_URL,
        output_dir,
        timestamp,
        pg_dump=args.pg_dump,
        dry_run=dry_run,
    )
    print(f"  BD: {db_path.name}")

    storage_target: Path | None = None
    if settings.STORAGE_PROVIDER.strip().lower() == "local":
        storage_source = Path(settings.LOCAL_STORAGE_PATH)
        if not storage_source.is_absolute():
            storage_source = PROJECT_ROOT / storage_source
        storage_target = backup_storage(
            storage_source, output_dir, timestamp, dry_run=dry_run
        )
        if storage_target is None:
            print(f"  Storage: sin archivos en {storage_source} (se omite)")
        else:
            print(f"  Storage: {storage_target.name}")
    else:
        print(
            f"  Storage: proveedor '{settings.STORAGE_PROVIDER}', "
            "no se respalda en disco (gestionar en el proveedor)."
        )

    removed = prune_old_backups(output_dir, args.keep, dry_run=dry_run)
    if removed:
        verb = "se eliminarían" if dry_run else "eliminadas"
        print(f"  Retención ({args.keep}): {len(removed)} copias antiguas {verb}")
        for path in removed:
            print(f"    - {path.name}")
    else:
        print(f"  Retención ({args.keep}): nada que eliminar")
    return 0


if __name__ == "__main__":
    sys.exit(main())
