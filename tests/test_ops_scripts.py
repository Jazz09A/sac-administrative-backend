"""
Scripts operativos: backup (pg_dump + storage zip + retención) y limpieza de
datos antiguos (dry-run por defecto, apply real).
"""

from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

from fake_session import FakeAsyncSession, FakeResult
from scripts import backup, cleanup_old_data
from src.core.config import Settings


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    payload: dict[str, object] = {
        "DATABASE_URL": "postgresql+asyncpg://user:secret@db.local:5432/sac",
        "SECRET_KEY": "k" * 32,
        "AUTH_PERSON_ID": "V12345678",
        "AUTH_PASSWORD": "ClaveSegura123!",
        "ADMIN_EMAIL": "admin@local",
        "STORAGE_PROVIDER": "local",
        "LOCAL_STORAGE_PATH": str(tmp_path / "storage"),
    }
    payload.update(overrides)
    return Settings(**payload)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# backup.py
# ---------------------------------------------------------------------------


def test_resolve_pg_dump_falla_si_no_existe(monkeypatch) -> None:
    monkeypatch.delenv("PG_DUMP", raising=False)
    monkeypatch.setattr(backup.shutil, "which", lambda name: None)
    with pytest.raises(FileNotFoundError, match="pg_dump"):
        backup.resolve_pg_dump()


def test_resolve_pg_dump_usa_env_o_explicito(monkeypatch) -> None:
    monkeypatch.setenv("PG_DUMP", "/opt/pg/pg_dump")
    assert backup.resolve_pg_dump() == "/opt/pg/pg_dump"
    assert backup.resolve_pg_dump("/custom/pg_dump") == "/custom/pg_dump"


def test_backup_database_ejecuta_pg_dump_con_password(tmp_path, monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(cmd, env, capture_output, text, check):
        captured["cmd"] = cmd
        captured["env"] = env
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    dest = backup.backup_database(
        "postgresql+asyncpg://user:secret@db.local:5432/sac",
        tmp_path,
        "20260101-000000",
        pg_dump="/usr/bin/pg_dump",
    )

    assert dest == tmp_path / "db_20260101-000000.dump"
    cmd = captured["cmd"]
    assert cmd[0] == "/usr/bin/pg_dump"
    assert "--format=custom" in cmd
    assert cmd[cmd.index("--host") + 1] == "db.local"
    assert cmd[cmd.index("--port") + 1] == "5432"
    assert cmd[cmd.index("--username") + 1] == "user"
    assert cmd[cmd.index("--dbname") + 1] == "sac"
    assert cmd[cmd.index("--file") + 1] == str(dest)
    assert captured["env"]["PGPASSWORD"] == "secret"


def test_backup_database_falla_si_pg_dump_devuelve_error(tmp_path, monkeypatch) -> None:
    def fake_run(cmd, env, capture_output, text, check):
        Path(cmd[cmd.index("--file") + 1]).write_bytes(b"parcial")
        return subprocess.CompletedProcess(cmd, 1, "", "conexión rechazada")

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="conexión rechazada"):
        backup.backup_database(
            "postgresql+asyncpg://user:secret@db.local:5432/sac",
            tmp_path,
            "20260101-000000",
            pg_dump="/usr/bin/pg_dump",
        )
    assert not (tmp_path / "db_20260101-000000.dump").exists()


def test_backup_database_dry_run_no_ejecuta(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        backup.subprocess, "run", lambda *a, **k: pytest.fail("no debe ejecutar")
    )
    dest = backup.backup_database(
        "postgresql+asyncpg://u:p@h:5432/db", tmp_path, "20260101-000000", dry_run=True
    )
    assert dest.name == "db_20260101-000000.dump"
    assert not dest.exists()


def test_backup_storage_comprime_archivos(tmp_path) -> None:
    storage = tmp_path / "storage"
    (storage / "visits").mkdir(parents=True)
    (storage / "visits" / "a.jpg").write_bytes(b"foto")
    (storage / "root.txt").write_text("hola", encoding="utf-8")

    target = backup.backup_storage(storage, tmp_path / "backups", "20260101-000000")

    assert target is not None and target.is_file()
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
        assert names == {"visits/a.jpg", "root.txt"}


def test_backup_storage_omite_si_directorio_no_existe(tmp_path) -> None:
    assert (
        backup.backup_storage(tmp_path / "no-existe", tmp_path / "backups", "stamp")
        is None
    )


def test_backup_storage_dry_run_no_escribe(tmp_path) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    target = backup.backup_storage(
        storage, tmp_path / "backups", "20260101-000000", dry_run=True
    )
    assert target is not None
    assert not target.exists()


def test_prune_old_backups_conserva_los_ultimos(tmp_path) -> None:
    for stamp in ("20260101-000000", "20260102-000000", "20260103-000000"):
        (tmp_path / f"db_{stamp}.dump").write_bytes(b"db")
        (tmp_path / f"storage_{stamp}.zip").write_bytes(b"zip")
    (tmp_path / "nota.txt").write_text("no tocar", encoding="utf-8")

    removed = backup.prune_old_backups(tmp_path, keep=2)

    assert {p.name for p in removed} == {
        "db_20260101-000000.dump",
        "storage_20260101-000000.zip",
    }
    assert backup.list_backup_sets(tmp_path) == ["20260102-000000", "20260103-000000"]
    assert (tmp_path / "nota.txt").exists()


def test_prune_old_backups_dry_run_no_borra(tmp_path) -> None:
    for stamp in ("20260101-000000", "20260102-000000"):
        (tmp_path / f"db_{stamp}.dump").write_bytes(b"db")
    removed = backup.prune_old_backups(tmp_path, keep=1, dry_run=True)
    assert [p.name for p in removed] == ["db_20260101-000000.dump"]
    assert (tmp_path / "db_20260101-000000.dump").exists()


def test_prune_old_backups_keep_minimo_uno(tmp_path) -> None:
    (tmp_path / "db_20260101-000000.dump").write_bytes(b"db")
    assert backup.prune_old_backups(tmp_path, keep=0) == []
    assert (tmp_path / "db_20260101-000000.dump").exists()


def test_backup_main_dry_run(tmp_path, monkeypatch, capsys) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "foto.jpg").write_bytes(b"x")
    settings = _settings(tmp_path)
    monkeypatch.setattr("src.core.config.get_settings", lambda: settings)
    # Dos copias previas para ver la retención en acción.
    (tmp_path / "db_20250101-000000.dump").write_bytes(b"viejo")
    (tmp_path / "db_20250102-000000.dump").write_bytes(b"viejo")

    exit_code = backup.main(
        ["--output-dir", str(tmp_path), "--keep", "1", "--dry-run"]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "simulación" in out
    assert "BD:" in out
    assert "Storage:" in out
    assert "Retención" in out


def test_backup_main_con_storage_no_local(tmp_path, monkeypatch, capsys) -> None:
    settings = _settings(tmp_path, STORAGE_PROVIDER="s3", BUCKET_NAME_S3="bucket")
    monkeypatch.setattr("src.core.config.get_settings", lambda: settings)
    assert backup.main(["--output-dir", str(tmp_path), "--dry-run"]) == 0
    assert "no se respalda en disco" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# cleanup_old_data.py
# ---------------------------------------------------------------------------


def test_find_orphan_files_filtra_referenciados_y_recientes(tmp_path) -> None:
    storage = tmp_path / "storage"
    (storage / "visits").mkdir(parents=True)
    old = datetime.now(UTC) - timedelta(days=90)
    old_ts = old.timestamp()

    referenced = storage / "visits" / "ref.jpg"
    referenced.write_bytes(b"ref")
    orphan_old = storage / "visits" / "viejo.jpg"
    orphan_old.write_bytes(b"old")
    orphan_new = storage / "visits" / "nuevo.jpg"
    orphan_new.write_bytes(b"new")
    for path in (referenced, orphan_old):
        os.utime(path, (old_ts, old_ts))

    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=30)
    orphans = cleanup_old_data.find_orphan_files(
        storage, {"visits/ref.jpg", "visits\\ref.jpg"}, cutoff
    )

    assert orphans == [orphan_old]


def test_find_orphan_files_directorio_inexistente(tmp_path) -> None:
    assert cleanup_old_data.find_orphan_files(
        tmp_path / "nope", set(), datetime.now(UTC).replace(tzinfo=None)
    ) == []


def _dry_run_session(visit_id, key: str = "visits/foto.jpg") -> FakeAsyncSession:
    results = [FakeResult(rows=[visit_id])]
    results += [FakeResult(scalar=count) for count in (2, 3, 4, 5, 6, 7)]
    results += [FakeResult(rows=[(key, 1024)])]
    results += [FakeResult(rows=[key])]
    return FakeAsyncSession(results=results)


@pytest.mark.asyncio
async def test_cleanup_dry_run_por_defecto_no_borra(tmp_path) -> None:
    storage = tmp_path / "storage"
    (storage / "visits").mkdir(parents=True)
    photo = storage / "visits" / "foto.jpg"
    photo.write_bytes(b"foto")
    session = _dry_run_session(uuid4())

    summary = await cleanup_old_data.cleanup_old_data(
        session,
        storage_root=storage,
        visits_days=365,
        orphan_files_days=30,
        apply=False,
        now=datetime(2026, 12, 28, tzinfo=UTC),
    )

    assert summary.dry_run is True
    assert summary.visits == 1
    assert summary.photos == 1
    assert summary.photo_bytes == 1024
    assert summary.handoffs == 2
    assert summary.passages == 3
    assert summary.turn_calls == 4
    assert summary.turn_accesses == 5
    assert summary.transitions == 6
    assert summary.actions == 7
    assert session.committed == 0
    assert photo.exists()


def _apply_session(visit_id, key: str = "visits/foto.jpg") -> FakeAsyncSession:
    results = [FakeResult(rows=[visit_id])]
    results += [FakeResult(scalar=1) for _ in range(6)]
    results += [FakeResult(rows=[(key, 2048)])]
    results += [FakeResult(rows=[key])]
    # 6 tablas hijas + photo + visit
    results += [FakeResult() for _ in range(8)]
    return FakeAsyncSession(results=results)


@pytest.mark.asyncio
async def test_cleanup_apply_borra_visitas_fotos_y_huerfanos(tmp_path) -> None:
    storage = tmp_path / "storage"
    (storage / "visits").mkdir(parents=True)
    photo = storage / "visits" / "foto.jpg"
    photo.write_bytes(b"foto")
    orphan = storage / "visits" / "huerfano.jpg"
    orphan.write_bytes(b"old")
    old_ts = (datetime.now(UTC) - timedelta(days=90)).timestamp()
    os.utime(orphan, (old_ts, old_ts))
    session = _apply_session(uuid4())

    summary = await cleanup_old_data.cleanup_old_data(
        session,
        storage_root=storage,
        visits_days=365,
        orphan_files_days=30,
        apply=True,
        now=datetime(2026, 12, 28, tzinfo=UTC),
    )

    assert summary.dry_run is False
    assert summary.deleted_files == 2
    assert not photo.exists()
    assert not orphan.exists()
    assert session.committed == 1


@pytest.mark.asyncio
async def test_cleanup_sin_visitas_antiguas_no_consulta_hijas(tmp_path) -> None:
    storage = tmp_path / "storage"
    storage.mkdir()
    session = FakeAsyncSession(results=[FakeResult(rows=[]), FakeResult(rows=[])])

    summary = await cleanup_old_data.cleanup_old_data(
        session,
        storage_root=storage,
        visits_days=365,
        orphan_files_days=30,
        apply=False,
    )

    assert summary.visits == 0
    assert summary.photos == 0


def test_resolve_storage_root_absoluto_y_relativo(tmp_path) -> None:
    absolute = cleanup_old_data.resolve_storage_root(str(tmp_path))
    assert absolute == tmp_path.resolve()
    relative = cleanup_old_data.resolve_storage_root("data/storage")
    assert relative == (cleanup_old_data.PROJECT_ROOT / "data/storage").resolve()


def test_cleanup_parse_args_dry_run_por_defecto() -> None:
    args = cleanup_old_data._parse_args([])
    assert args.apply is False
    assert args.visits_days == 365
    assert args.orphan_files_days == 30


def test_cleanup_print_summary(capsys) -> None:
    summary = cleanup_old_data.CleanupSummary(
        dry_run=True,
        visits_days=365,
        orphan_files_days=30,
        cutoff_visits=datetime(2025, 12, 28, 12, 0),
        cutoff_files=datetime(2026, 11, 28, 12, 0),
        visits=2,
        photos=3,
        photo_bytes=1024 * 1024,
        orphan_files=[Path(f"f{i}.jpg") for i in range(12)],
    )
    cleanup_old_data._print_summary(summary)
    out = capsys.readouterr().out
    assert "SIMULACIÓN" in out
    assert "f0.jpg" in out
    assert "y 2 más" in out


def _mock_cleanup_env(monkeypatch, tmp_path, session: FakeAsyncSession) -> None:
    settings = _settings(tmp_path)

    class _SessionContext:
        async def __aenter__(self):
            return session

        async def __aexit__(self, *exc_info):
            return False

    class _SessionFactory:
        def __call__(self):
            return _SessionContext()

    monkeypatch.setattr("src.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("src.core.database.AsyncSessionLocal", _SessionFactory())


def test_cleanup_main_dry_run(tmp_path, monkeypatch, capsys) -> None:
    session = _dry_run_session(uuid4())
    _mock_cleanup_env(monkeypatch, tmp_path, session)

    exit_code = cleanup_old_data.main([])

    assert exit_code == 0
    assert "SIMULACIÓN" in capsys.readouterr().out


def test_cleanup_main_rechaza_dias_negativos(tmp_path, monkeypatch, capsys) -> None:
    session = FakeAsyncSession()
    _mock_cleanup_env(monkeypatch, tmp_path, session)

    assert cleanup_old_data.main(["--visits-days", "-1"]) == 1
    assert "Limpieza falló" in capsys.readouterr().out


def test_cleanup_stdout_reconfigure_tolera_stream_sin_metodo() -> None:
    cleanup_old_data._configure_stdout_utf8()
