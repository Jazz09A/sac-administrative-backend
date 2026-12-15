"""
Script CLI para ejecutar el backfill idempotente de visit_passages.
Crea el pasaje inicial de cada visita que aún no tenga uno.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from src.core.database import AsyncSessionLocal
from src.services.visit_passage_backfill import backfill_initial_passages


async def main() -> int:
    print("Iniciando backfill de pasajes de visita...")
    async with AsyncSessionLocal() as session:
        created = await backfill_initial_passages(session)
        if created > 0:
            await session.commit()
            print(f"✅ Se crearon exitosamente {created} pasajes iniciales.")
        else:
            print("ℹ️ No hay visitas pendientes de pasaje inicial (idempotente).")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
