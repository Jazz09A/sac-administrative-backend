"""
Fake de AsyncSession para tests unitarios de repositorios/CRUD.

La suite no usa BD real: cada test encola los resultados esperados en
orden de `execute()` (FIFO). Si el código consulta de más, el test falla
ruidosamente en lugar de devolver datos falsos silenciosos.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, get_args


def _is_int_pk(obj: Any) -> bool:
    """True si la columna `id` del modelo es de tipo entero."""
    try:
        field = type(obj).model_fields.get("id")
        annotation = getattr(field, "annotation", None)
        candidates = get_args(annotation) or (annotation,)
        return any(candidate is int for candidate in candidates)
    except Exception:  # noqa: BLE001 - modelos sin campos pydantic
        return False


class FakeResult:
    """Resultado de `session.execute`: filas u objetos ORM."""

    def __init__(self, rows: list[Any] | None = None, *, scalar: Any = None) -> None:
        if rows is None and scalar is not None:
            rows = [scalar]
        self.rows: list[Any] = list(rows or [])

    @staticmethod
    def _unwrap(row: Any) -> Any:
        if isinstance(row, tuple) and len(row) == 1:
            return row[0]
        return row

    def all(self) -> list[Any]:
        return list(self.rows)

    def first(self) -> Any:
        return self.rows[0] if self.rows else None

    def scalars(self) -> FakeResult:
        return self

    def scalar(self) -> Any:
        return self._unwrap(self.rows[0]) if self.rows else None

    def scalar_one(self) -> Any:
        if len(self.rows) != 1:
            raise ValueError(f"expected exactly one row, got {len(self.rows)}")
        return self._unwrap(self.rows[0])

    def scalar_one_or_none(self) -> Any:
        if not self.rows:
            return None
        return self.scalar_one()


class FakeAsyncSession:
    """AsyncSession mínimo: resultados encolados + registro de mutaciones."""

    def __init__(
        self,
        results: list[FakeResult] | None = None,
        objects: list[Any] | None = None,
    ) -> None:
        self.results: list[FakeResult] = list(results or [])
        self.added: list[Any] = []
        self.deleted: list[Any] = []
        self.committed = 0
        self.rolled_back = 0
        self.refreshed: list[Any] = []
        self._objects: list[Any] = list(objects or [])
        self._seq = 0

    # -- consulta ---------------------------------------------------------
    async def execute(self, statement: Any, params: Any = None) -> FakeResult:
        if not self.results:
            raise AssertionError(f"execute() inesperado: sin resultados encolados para {statement}")
        return self.results.pop(0)

    async def get(self, model: Any, ident: Any) -> Any:
        for obj in self._objects:
            if isinstance(obj, model) and getattr(obj, "id", None) == ident:
                return obj
        return None

    # -- escritura --------------------------------------------------------
    def add(self, obj: Any) -> None:
        self.added.append(obj)
        if obj not in self._objects:
            self._objects.append(obj)

    async def delete(self, obj: Any) -> None:
        self.deleted.append(obj)

    async def flush(self) -> None:
        return None

    async def refresh(self, obj: Any, attribute_names: Any = None) -> Any:
        self.refreshed.append(obj)
        # Simula el RETURNING de la BD: la fila recién insertada ya tiene PK.
        # Solo para columnas int (el id de User es UUID: no se toca).
        try:
            if getattr(obj, "id", None) is None and _is_int_pk(obj):
                self._seq += 1
                obj.id = self._seq
        except Exception:  # noqa: BLE001 - el fake no debe romper un test
            pass
        return obj

    async def commit(self) -> None:
        self.committed += 1

    async def rollback(self) -> None:
        self.rolled_back += 1

    async def close(self) -> None:
        return None

    @asynccontextmanager
    async def begin(self):
        yield self

    @asynccontextmanager
    async def begin_nested(self):
        yield self
