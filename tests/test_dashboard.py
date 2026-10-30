import os
import sys
from datetime import date, time
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://u:p@localhost/db")
os.environ.setdefault("MYSQL_DATABASE_URL", "mysql+asyncmy://u:p@localhost/db")
os.environ.setdefault("SECRET_KEY", "k" * 32)
os.environ.setdefault("AUTH_PERSON_ID", "V12345678")
os.environ.setdefault("AUTH_PASSWORD", "password1")
os.environ.setdefault("ADMIN_EMAIL", "admin@local")

import src.models.asset  # noqa: F401
import src.models.contributor  # noqa: F401
import src.models.face_template  # noqa: F401
import src.models.fiscal  # noqa: F401
import src.models.photo  # noqa: F401
import src.models.user  # noqa: F401
import src.models.visit  # noqa: F401
from src.crud.dashboard import _activity_row
from src.models.contributor import Contributor, ContributorType
from src.models.visit import Visit, VisitStatus


def _visit(**kwargs) -> Visit:
    payload = {
        "contributor_id": 1,
        "entry_date": date(2026, 8, 17),
        "entry_time": time(8, 30),
        "status": VisitStatus.ESPERA,
    }
    payload.update(kwargs)
    return Visit(**payload)


def _contributor(**kwargs) -> Contributor:
    payload = {
        "cedula": "V12345678",
        "type": ContributorType.NATURAL,
    }
    payload.update(kwargs)
    return Contributor(**payload)


def test_activity_row_handles_visit_without_reason() -> None:
    """La garita registra por cédula sin motivo: el dashboard no puede romper."""
    row = _activity_row(_visit(reason=None), _contributor(name=None, rif=None))

    assert row["motivo"] is None
    assert row["contribuyente"] is None
    assert row["rif"] is None
    assert row["entry_time"] == "08:30"


def test_activity_row_truncates_reason_to_100_chars() -> None:
    row = _activity_row(_visit(reason="x" * 250), _contributor(name="Ana", rif="J-12345678-9"))

    assert row["motivo"] == "x" * 100
    assert row["contribuyente"] == "Ana"
    assert row["rif"] == "J-12345678-9"
    assert row["status"] == VisitStatus.ESPERA
