"""
Dashboard endpoints avanzados.
Última mod: 2026-12-16 | Changes: filtro por área de la barra DEV (local).
"""
from datetime import date
from typing import Dict, Any
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.dev_preview import dev_preview_area
from src.core.security import require_operator
from src.crud.dashboard import get_advanced_dashboard

router = APIRouter(dependencies=[Depends(require_operator)])

@router.get("/advanced", response_model=Dict[str, Any])
async def dashboard_advanced(
    request: Request,
    target_date: date | None = None,
    db: AsyncSession = Depends(get_db)
) -> Dict[str, Any]:
    """Dashboard completo: curso, %vs ayer/prev, últimas 5.

    Sin adscripción: la vista previa de la barra DEV lo filtra por área,
    solo en entornos locales (`src/core/dev_preview.py`).
    """
    return await get_advanced_dashboard(
        db, target_date, department=dev_preview_area(request)
    )
