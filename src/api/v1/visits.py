"""
API Visits: ingreso/salida MVP.
Última mod: 2026-04-17 09:03 | Changes: POST/PATCH con filtros.
"""
import inspect
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from src.core.config import Settings, get_settings
from src.core.database import get_db
from src.core.dev_preview import dev_preview_area
from src.core.scope import ReportScope, resolve_report_scope
from src.core.security import CurrentUser, get_current_user, require_admin, require_operator
from src.crud.areas import get_area_by_name, get_user_area_by_person_id
from src.infrastructure.postgres.contributor_postgres_repository import (
    PostgresContributorRepository,
)
from src.infrastructure.postgres.fiscal_postgres_repository import PostgresFiscalRepository
from src.infrastructure.postgres.photo_postgres_repository import PostgresPhotoRepository
from src.infrastructure.postgres.turn_postgres_repository import PostgresTurnRepository
from src.infrastructure.postgres.visit_handoff_postgres_repository import (
    PostgresVisitHandoffRepository,
)
from src.infrastructure.postgres.visit_passage_postgres_repository import (
    PostgresVisitPassageRepository,
)
from src.infrastructure.postgres.visit_postgres_repository import PostgresVisitRepository
from src.infrastructure.storage.storage_factory import create_file_storage_repository
from src.models.contributor import Contributor
from src.models.fiscal import Fiscal
from src.models.photo import PhotoPublic
from src.models.visit import (
    FiscalVisitReportItem,
    FiscalVisitsReportResponse,
    Visit,
    VisitClose,
    VisitCreate,
    VisitDayMetrics,
    VisitDerive,
    VisitHistoryItem,
    VisitHistoryReportResponse,
    VisitIntake,
    VisitPublic,
    VisitStatus,
    VisitUpdate,
    VisitUpdateExit,
    VisitWithPhotosPublic,
)
from src.models.visit_audit import (
    ActiveAttentionResponse,
    AreaReportResponse,
    DerivationReportResponse,
    OfficerReportResponse,
    ReversalReportResponse,
    VisitActionIn,
    VisitActionPublic,
    VisitAuditPublic,
    VisitTransitionIn,
)
from src.realtime.turn_ws_manager import turn_ws_manager
from src.realtime.visit_ws_manager import visit_ws_manager
from src.services.photo_service import PhotoService
from src.services.visit_service import (
    ContributorRifConflict,
    VisitFlowError,
    VisitPermissionError,
    VisitService,
    VisitStatusConflict,
    resolve_queue_department,
    resolve_visit_list_entry_date,
)

router = APIRouter(dependencies=[Depends(require_operator)])
DbSession = Annotated[AsyncSession, Depends(get_db)]

try:
    VENEZUELA_TZ = ZoneInfo("America/Caracas")
except ZoneInfoNotFoundError:
    # Windows envs without tzdata should not crash app startup.
    VENEZUELA_TZ = timezone(timedelta(hours=-4))


def _venezuela_today() -> date:
    return datetime.now(VENEZUELA_TZ).date()


def _resolve_photo_bucket(settings: Settings) -> str | None:
    """Bucket que exige el provider de storage activo.

    - local: el almacenamiento es disco, no hay bucket -> None.
    - supabase: exige BUCKET_NAME_SUPABASE.
    - s3: exige BUCKET_NAME_S3.
    """
    provider = settings.STORAGE_PROVIDER.strip().lower()
    if provider == "local":
        return None

    if provider == "supabase":
        bucket_name = settings.BUCKET_NAME_SUPABASE.strip()
        bucket_name_setting_name = "BUCKET_NAME_SUPABASE"
    else:
        bucket_name = settings.BUCKET_NAME_S3.strip()
        bucket_name_setting_name = "BUCKET_NAME_S3"

    if not bucket_name:
        raise HTTPException(
            status_code=500,
            detail=f"Configuracion incompleta: {bucket_name_setting_name} es obligatorio",
        )
    return bucket_name


def _visit_names_update(visit: Visit) -> dict[str, str | None]:
    contributor = visit.contributor
    return {
        "fiscal_name": visit.fiscal.name if visit.fiscal else None,
        "contributor_name": contributor.name if contributor else None,
        "contributor_cedula": contributor.cedula if contributor else None,
        "contributor_rif": contributor.rif if contributor else None,
    }


def _visit_service(
    db: AsyncSession,
    *,
    with_audit: bool = False,
) -> VisitService:
    """Fábrica del servicio. `with_audit=True` monta el repositorio de
    auditoría: lo exigen transition/audit/actions (toda transición se audita)."""
    from src.infrastructure.postgres.visit_audit_postgres_repository import (
        PostgresVisitAuditRepository,
    )

    return VisitService(
        contributor_repo=PostgresContributorRepository(db),
        fiscal_repo=PostgresFiscalRepository(db),
        visit_repo=PostgresVisitRepository(db),
        audit_repo=PostgresVisitAuditRepository(db) if with_audit else None,
        passage_repo=PostgresVisitPassageRepository(db),
        handoff_repo=PostgresVisitHandoffRepository(db),
    )


async def _effective_department(
    request: Request,
    db: AsyncSession,
    current_user: CurrentUser,
    requested: str | None,
) -> str | None:
    """Área efectiva para filtrar: vista previa DEV > adscripción > lo pedido.

    `resolve_queue_department` es el único punto de decisión; aquí solo se
    reúnen las tres fuentes. La vista previa solo existe en local
    (`src/core/dev_preview.py`), en el resto de entornos es siempre `None`.
    """
    area = await get_user_area_by_person_id(db, current_user.person_id)
    return resolve_queue_department(
        user_area_name=area.name if area is not None else None,
        requested=requested,
        preview=dev_preview_area(request),
    )


async def _scoped_department(
    request: Request,
    db: AsyncSession,
    current_user: CurrentUser,
    requested: str | None,
    scope: ReportScope,
) -> str | None:
    """Coordinación a pasar al servicio, respetando el alcance del rol.

    - Sin alcance (admin): comportamiento anterior (vista previa DEV >
      adscripción > lo pedido).
    - Con alcance: lo pedido fuera del ámbito es 403; con una sola
      coordinación se filtra en la consulta y con varias el llamador hace
      el post-filtro con `scope`.
    """
    if scope.unrestricted:
        return await _effective_department(request, db, current_user, requested)
    if requested and not scope.allows_department(requested):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Coordinación fuera de tu alcance",
        )
    if len(scope.departments) == 1:
        return scope.departments[0]
    return None


async def _resolve_actor(
    db: AsyncSession, current_user: CurrentUser
) -> tuple[str, str | None]:
    """Cédula + nombre del funcionario. El nombre queda como snapshot en la
    auditoría: los reportes de 'quién atendió' salen de aquí."""
    from src.crud.users import get_user_by_person_id

    try:
        user = await get_user_by_person_id(db, current_user.person_id)
    except SQLAlchemyError:
        user = None
    if user is None:
        return current_user.person_id, None
    return current_user.person_id, user.full_name


async def _safe_commit(db: AsyncSession) -> None:
    commit = getattr(db, "commit", None)
    if callable(commit):
        res = commit()
        if inspect.isawaitable(res):
            await res


async def _build_visit_with_photos(
    *,
    visit: Visit,
    photo_service: PhotoService,
) -> VisitWithPhotosPublic:
    photos = await photo_service.list_visit_photos(visit.id)
    photo_public = [
        PhotoPublic.model_validate(
            photo,
            update={"photo_url": photo_service.storage_repo.get_public_url(photo.object_key)},
        )
        for photo in photos
    ]
    return VisitWithPhotosPublic.model_validate(
        visit,
        update={
            **_visit_names_update(visit),
            "photos": photo_public,
        },
    )


@router.get("/reports/fiscals", response_model=FiscalVisitsReportResponse)
async def fiscal_visits_report(
    fiscal_id: int | None = None,
    status_filter: str | None = None,
    contributor_name: str | None = None,
    rif: str | None = None,
    fiscal_status: bool | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    q: str | None = None,
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> FiscalVisitsReportResponse:
    """Reporte por fiscal, acotado al alcance del rol (F5).

    Coordinador: su coordinación. Jefe: sus divisiones. Fiscal: su
    coordinación (la consola no le muestra esta página). Portero: 403.
    """
    if date_from is None and date_to is None:
        today_ve = _venezuela_today()
        date_from = today_ve
        date_to = today_ve

    scope = await resolve_report_scope(db, current_user)
    if not scope.unrestricted and not scope.departments:
        return FiscalVisitsReportResponse(total=0, skip=skip, limit=limit, items=[])

    base_statement = (
        select(Visit, Contributor, Fiscal)
        .join(Contributor, Visit.contributor_id == Contributor.id)
        .join(Fiscal, Visit.fiscal_id == Fiscal.id, isouter=True)
        .where(Visit.deleted_at.is_(None))
    )
    if not scope.unrestricted:
        base_statement = base_statement.where(Visit.department.in_(scope.departments))

    if fiscal_id:
        base_statement = base_statement.where(Visit.fiscal_id == fiscal_id)
    if status_filter:
        status_values = [s.strip() for s in status_filter.split(",") if s.strip()]
        if len(status_values) == 1:
            base_statement = base_statement.where(Visit.status == status_values[0])
        elif status_values:
            base_statement = base_statement.where(Visit.status.in_(status_values))
    if contributor_name:
        base_statement = base_statement.where(
            Contributor.name.ilike(f"%{contributor_name.strip()}%")
        )
    if rif:
        base_statement = base_statement.where(Contributor.rif.ilike(f"%{rif.strip()}%"))
    if fiscal_status is not None:
        base_statement = base_statement.where(Fiscal.status == fiscal_status)
    if date_from:
        base_statement = base_statement.where(Visit.entry_date >= date_from)
    if date_to:
        base_statement = base_statement.where(Visit.entry_date <= date_to)
    if q:
        term = f"%{q.strip()}%"
        base_statement = base_statement.where(
            Contributor.name.ilike(term) | Contributor.rif.ilike(term)
        )

    try:
        total_statement = select(func.count()).select_from(base_statement.subquery())
        total = int((await db.execute(total_statement)).scalar_one())
        statement = base_statement.order_by(Visit.created_at.desc()).offset(skip).limit(limit)
        rows = (await db.execute(statement)).all()
    except (SQLAlchemyError, Exception) as exc:
        raise HTTPException(
            status_code=503,
            detail="Base de datos no disponible para generar el reporte por fiscal.",
        ) from exc
    items = [
        FiscalVisitReportItem(
            visit_id=visit.id,
            fiscal_id=visit.fiscal_id,
            fiscal_name=fiscal.name if fiscal else None,
            contributor_id=contributor.id or 0,
            contributor_name=contributor.name,
            contributor_rif=contributor.rif,
            entry_date=visit.entry_date,
            entry_time=visit.entry_time,
            exit_date=visit.exit_date,
            exit_time=visit.exit_time,
            status=visit.status,
            reason=visit.reason,
            department=visit.department,
        )
        for visit, contributor, fiscal in rows
    ]
    return FiscalVisitsReportResponse(total=total, skip=skip, limit=limit, items=items)

@router.post("/", response_model=VisitWithPhotosPublic, status_code=status.HTTP_201_CREATED)
async def register_ingreso(
    contributor_cedula: str = Form(...),
    department: str = Form(...),
    photo: UploadFile | None = File(None),
    contributor_rif: str | None = Form(None),
    contributor_name: str | None = Form(None),
    fiscal_id: str | None = Form(None),
    responsible_person: str | None = Form(None),
    reason: str | None = Form(None),
    observations: str | None = Form(None),
    file_number: str | None = Form(None),
    entry_date: date | None = Form(None),
    entry_time: time | None = Form(None),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> VisitWithPhotosPublic:
    """Registro nuevo ingreso (cédula + departamento; la foto es opcional)."""
    has_photo = photo is not None and bool(photo.filename)

    bucket_name = _resolve_photo_bucket(settings) if has_photo else None

    visit_in = VisitCreate(
        contributor_cedula=contributor_cedula,
        contributor_rif=contributor_rif,
        contributor_name=contributor_name,
        fiscal_id=fiscal_id,
        responsible_person=responsible_person,
        reason=reason,
        observations=observations,
        department=department,
        file_number=file_number,
        entry_date=entry_date,
        entry_time=entry_time,
    )

    service = _visit_service(db)
    created_photo = None
    photo_url = None
    storage_repo = create_file_storage_repository(settings) if has_photo else None
    photo_service = (
        PhotoService(
            photo_repo=PostgresPhotoRepository(db),
            storage_repo=storage_repo,
        )
        if storage_repo is not None
        else None
    )

    try:
        visit = await service.create(visit_in)
        if has_photo:
            file_data = await photo.read()
            created_photo = await photo_service.upload_visit_photo(
                visit_id=visit.id,
                file_data=file_data,
                filename=photo.filename,
                content_type=photo.content_type or "",
                bucket_name=bucket_name,
            )
            photo_url = storage_repo.get_public_url(created_photo.object_key)
            visit.signature_image_url = photo_url
            db.add(visit)
            await db.flush()
            # Recargar con relaciones para evitar MissingGreenlet al serializar
            refreshed_visit = await service.get(visit.id)
            if not refreshed_visit:
                raise HTTPException(status_code=404, detail="Visita no encontrada tras actualizar firma")
            visit = refreshed_visit
    except ContributorRifConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except IntegrityError as exc:
        origin = exc.orig if exc.orig is not None else exc
        message = str(origin).lower()
        if "rif" in message:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="El RIF ya está registrado en otro contribuyente",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Número de ticket duplicado",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        if photo is not None:
            await photo.close()

    photos_public = []
    if created_photo is not None:
        photo_public = PhotoPublic.model_validate(created_photo)
        photo_public.photo_url = photo_url
        photos_public = [photo_public]

    response = VisitWithPhotosPublic.model_validate(
        visit,
        update={
            **_visit_names_update(visit),
            "photos": photos_public,
        },
    )
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.created", response)
    await turn_ws_manager.publish_refresh(response.department)
    return response

@router.get("/", response_model=list[VisitPublic | VisitWithPhotosPublic])
async def list_visits(
    request: Request,
    contributor_id: int | None = None,
    cedula: str | None = None,
    rif: str | None = None,
    status: str | None = None,
    fiscal_id: int | None = None,
    entry_date: date | None = None,
    open: bool = False,
    include_images: bool = Query(
        default=False,
        description="Incluye arreglo photos con photo_url por visita.",
    ),
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[VisitPublic | VisitWithPhotosPublic]:
    """Búsqueda historial. open=true lista sin exit_at y no aplica default de hoy.

    Este listado **no** aplica la adscripción del funcionario (es búsqueda
    administrativa). La vista previa DEV sí lo hace, solo en local.
    """
    entry_date = resolve_visit_list_entry_date(
        entry_date=entry_date,
        open_only=open,
        today=_venezuela_today(),
    )

    # Adscripción real: fuera. Vista previa DEV: sí (solo en local).
    effective_department = dev_preview_area(request)

    service = _visit_service(db)
    visits = await service.list(
        contributor_id=contributor_id,
        cedula=cedula,
        rif=rif,
        status=status,
        fiscal_id=fiscal_id,
        department=effective_department,
        entry_date=entry_date,
        open_only=open,
        skip=skip,
        limit=limit,
    )
    visits_public = [
        VisitPublic.model_validate(
            visit,
            update=_visit_names_update(visit),
        )
        for visit in visits
    ]
    if not include_images:
        return visits_public

    storage_repo = create_file_storage_repository(settings)
    photo_service = PhotoService(
        photo_repo=PostgresPhotoRepository(db),
        storage_repo=storage_repo,
    )
    return [
        await _build_visit_with_photos(visit=visit, photo_service=photo_service)
        for visit in visits
    ]

@router.get("/history", response_model=VisitHistoryReportResponse)
async def list_visit_history(
    request: Request,
    rif: str | None = None,
    contribuyente: str | None = None,
    registro: str | None = None,
    departamento: str | None = None,
    fecha_desde: date | None = None,
    fecha_hasta: date | None = None,
    incluir_finalizados: bool = True,
    skip: int = 0,
    limit: int = 100,
    db: AsyncSession = Depends(get_db)
) -> VisitHistoryReportResponse:
    """Historial con columnas para reporte administrativo. Muestra todas las visitas por defecto.

    No aplica adscripción: es una búsqueda administrativa. La vista previa
    DEV sí la filtra, solo en local.
    """
    if fecha_desde is None and fecha_hasta is None:
        today_ve = _venezuela_today()
        fecha_desde = today_ve
        fecha_hasta = today_ve

    effective_department = dev_preview_area(request) or departamento

    service = _visit_service(db)
    rows = await service.history(
        rif=rif,
        contributor_name=contribuyente,
        file_number=registro,
        department=effective_department,
        date_from=fecha_desde,
        date_to=fecha_hasta,
        status_list=None if incluir_finalizados else [VisitStatus.ESPERA, VisitStatus.ATENDIDO],
        skip=skip,
        limit=limit,
    )
    total = await service.history_count(
        rif=rif,
        contributor_name=contribuyente,
        file_number=registro,
        department=effective_department,
        date_from=fecha_desde,
        date_to=fecha_hasta,
        status_list=None if incluir_finalizados else [VisitStatus.ESPERA, VisitStatus.ATENDIDO],
    )
    items = [VisitHistoryItem.model_validate(row) for row in rows]
    return VisitHistoryReportResponse(total=total, skip=skip, limit=limit, items=items)


@router.get("/queue", response_model=list[VisitPublic])
async def list_visit_queue(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    department: str | None = None,
) -> list[VisitPublic]:
    """Cola FIFO del área.

    Si el funcionario tiene un área adscrita, el servidor la impone y
    **ignora cualquier `department` del cliente**: nadie puede abrir la
    cola de un área ajena. En local, la vista previa de la barra DEV manda
    sobre ambas.
    """
    service = _visit_service(db)
    effective_department = await _effective_department(
        request, db, current_user, department
    )
    visits = await service.list_queue(department=effective_department)
    passages = (
        await service.passage_repo.list_open_by_visit_ids([visit.id for visit in visits])
        if service.passage_repo is not None and visits
        else []
    )
    entered_by_visit = {passage.visit_id: passage.entered_at for passage in passages}
    return [
        VisitPublic.model_validate(
            visit,
            update={
                **_visit_names_update(visit),
                "queue_entered_at": entered_by_visit.get(visit.id),
            },
        )
        for visit in visits
    ]


@router.get("/board", response_model=list[VisitPublic])
async def list_visit_board(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    department: str | None = None,
    entry_date: date | None = None,
) -> list[VisitPublic]:
    """Tablero Kanban del día: los 6 estados operativos.

    Mismo contrato de área que `/queue`: el área adscrita del funcionario
    la impone el servidor (y en local la vista previa de la barra DEV manda
    sobre ambas). `finalizado` se limita al día solicitado.
    """
    service = _visit_service(db)
    effective_department = await _effective_department(
        request, db, current_user, department
    )
    if entry_date is None:
        entry_date = _venezuela_today()
    visits = await service.list_board(
        department=effective_department, entry_date=entry_date
    )
    passages = (
        await service.passage_repo.list_latest_by_visit_ids(
            [visit.id for visit in visits]
        )
        if service.passage_repo is not None and visits
        else []
    )
    entered_by_visit = {passage.visit_id: passage.entered_at for passage in passages}
    return [
        VisitPublic.model_validate(
            visit,
            update={
                **_visit_names_update(visit),
                "queue_entered_at": entered_by_visit.get(visit.id),
            },
        )
        for visit in visits
    ]


@router.get("/metrics", response_model=VisitDayMetrics)
async def visit_day_metrics(
    request: Request,
    db: DbSession,
    target_date: date | None = None,
) -> VisitDayMetrics:
    """Métricas del día. Sin adscripción: la vista previa DEV la filtra en local."""
    if target_date is None:
        target_date = _venezuela_today()
    service = _visit_service(db)
    return await service.day_metrics(
        target_date, department=dev_preview_area(request)
    )


@router.get("/reports/areas", response_model=AreaReportResponse)
async def areas_report(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    fecha_desde: date | None = None,
    fecha_hasta: date | None = None,
    departamento: str | None = None,
) -> AreaReportResponse:
    """Reporte por área: volúmenes por estado y tiempos promedio.

    Mismo contrato de área que `/queue`: el alcance del rol manda (F5) —
    fiscal/coordinador ven su coordinación, el jefe sus divisiones y el
    admin puede filtrar o ver todas.
    """
    if fecha_desde is None and fecha_hasta is None:
        today_ve = _venezuela_today()
        fecha_desde = today_ve
        fecha_hasta = today_ve

    scope = await resolve_report_scope(db, current_user)
    if not scope.unrestricted and not scope.departments:
        return AreaReportResponse(date_from=fecha_desde, date_to=fecha_hasta, items=[])

    effective_department = await _scoped_department(
        request, db, current_user, departamento, scope
    )
    service = _visit_service(db, with_audit=True)
    try:
        items = await service.report_areas(
            date_from=fecha_desde,
            date_to=fecha_hasta,
            department=effective_department,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    items = scope.filter_items(items)
    return AreaReportResponse(
        date_from=fecha_desde,
        date_to=fecha_hasta,
        items=items,
    )


@router.get("/reports/officers", response_model=OfficerReportResponse)
async def officers_report(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    fecha_desde: date | None = None,
    fecha_hasta: date | None = None,
) -> OfficerReportResponse:
    """Reporte por funcionario: cuántas personas atendió y sus tiempos.

    Quien llamó atiende: el actor se deriva de la auditoría de transiciones.
    Alcance (F5): el fiscal ve solo su persona, el coordinador su
    coordinación y el jefe sus divisiones; el admin ve todo (la vista
    previa DEV sigue filtrando en local).
    """
    if fecha_desde is None and fecha_hasta is None:
        today_ve = _venezuela_today()
        fecha_desde = today_ve
        fecha_hasta = today_ve

    scope = await resolve_report_scope(db, current_user)
    if not scope.unrestricted and not scope.departments:
        return OfficerReportResponse(date_from=fecha_desde, date_to=fecha_hasta, items=[])

    service = _visit_service(db, with_audit=True)
    try:
        items = await service.report_officers(
            date_from=fecha_desde,
            date_to=fecha_hasta,
            department=dev_preview_area(request) if scope.unrestricted else None,
            departments=None if scope.unrestricted else scope.departments,
            actor_person_id=scope.person_id,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    return OfficerReportResponse(date_from=fecha_desde, date_to=fecha_hasta, items=items)


@router.get("/reports/reversals", response_model=ReversalReportResponse)
async def reversals_report(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    fecha_desde: date | None = None,
    fecha_hasta: date | None = None,
    departamento: str | None = None,
) -> ReversalReportResponse:
    """Reversiones auditadas del rango: quién movió hacia atrás y por qué.

    Alcance (F5): fiscal/coordinador ven su coordinación, el jefe sus
    divisiones y el admin todo.
    """
    if fecha_desde is None and fecha_hasta is None:
        today_ve = _venezuela_today()
        fecha_desde = today_ve
        fecha_hasta = today_ve

    scope = await resolve_report_scope(db, current_user)
    if not scope.unrestricted and not scope.departments:
        return ReversalReportResponse(
            date_from=fecha_desde, date_to=fecha_hasta, total=0, items=[]
        )

    effective_department = await _scoped_department(
        request, db, current_user, departamento, scope
    )
    service = _visit_service(db, with_audit=True)
    try:
        items = await service.list_reversals(
            date_from=fecha_desde,
            date_to=fecha_hasta,
            department=effective_department,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    items = scope.filter_items(items)
    return ReversalReportResponse(
        date_from=fecha_desde,
        date_to=fecha_hasta,
        total=len(items),
        items=items,
    )


@router.get("/reports/derivations", response_model=DerivationReportResponse)
async def derivations_report(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    fecha_desde: date | None = None,
    fecha_hasta: date | None = None,
    departamento: str | None = None,
) -> DerivationReportResponse:
    """Derivaciones del rango: origen, destino, motivo y funcionario.

    Alcance (F5): cuenta la derivación si toca una coordinación del rol.
    """
    if fecha_desde is None and fecha_hasta is None:
        today_ve = _venezuela_today()
        fecha_desde = today_ve
        fecha_hasta = today_ve

    scope = await resolve_report_scope(db, current_user)
    if not scope.unrestricted and not scope.departments:
        return DerivationReportResponse(
            date_from=fecha_desde, date_to=fecha_hasta, total=0, items=[]
        )

    effective_department = await _scoped_department(
        request, db, current_user, departamento, scope
    )
    service = _visit_service(db, with_audit=True)
    try:
        items = await service.list_derivations(
            date_from=fecha_desde,
            date_to=fecha_hasta,
            department=effective_department,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if not scope.unrestricted:
        items = [
            item
            for item in items
            if scope.allows_department(item.from_area_name)
            or scope.allows_department(item.to_area_name)
        ]
    return DerivationReportResponse(
        date_from=fecha_desde,
        date_to=fecha_hasta,
        total=len(items),
        items=items,
    )


@router.get("/live/active", response_model=ActiveAttentionResponse)
async def live_active_attention(
    request: Request,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
    departamento: str | None = None,
) -> ActiveAttentionResponse:
    """Vista en vivo 'quién atiende qué': funcionario + contribuyente por área.

    Panel de gerencia: sin datos sensibles, solo nombres y área. Alcance
    (F5): cada rol ve solo sus coordinaciones.
    """
    scope = await resolve_report_scope(db, current_user)
    if not scope.unrestricted and not scope.departments:
        return ActiveAttentionResponse(items=[])

    effective_department = await _scoped_department(
        request, db, current_user, departamento, scope
    )
    service = _visit_service(db, with_audit=True)
    try:
        items = await service.live_active(department=effective_department)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    return ActiveAttentionResponse(items=scope.filter_items(items))

@router.get("/{visit_id}", response_model=VisitPublic | VisitWithPhotosPublic)
async def get_visit_detail(
    visit_id: UUID,
    include_images: bool = Query(
        default=False,
        description="Incluye arreglo photos con photo_url.",
    ),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> VisitPublic | VisitWithPhotosPublic:
    service = _visit_service(db)
    visit = await service.get(visit_id)
    if not visit:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    if not include_images:
        return VisitPublic.model_validate(
            visit,
            update=_visit_names_update(visit),
        )

    storage_repo = create_file_storage_repository(settings)
    photo_service = PhotoService(
        photo_repo=PostgresPhotoRepository(db),
        storage_repo=storage_repo,
    )
    return await _build_visit_with_photos(visit=visit, photo_service=photo_service)

@router.patch("/{visit_id}/attend", response_model=VisitPublic)
async def mark_visit_attended(
    visit_id: UUID, db: AsyncSession = Depends(get_db)
) -> VisitPublic:
    """Marca la visita como atendida (solo si esta en espera)."""
    service = _visit_service(db)
    visit = await service.mark_as_attended(visit_id)
    if not visit:
        raise HTTPException(status_code=400, detail="No se puede marcar como atendido. La visita debe estar en espera.")
    response = VisitPublic.model_validate(
        visit,
        update=_visit_names_update(visit),
    )
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.attended", response)
    await turn_ws_manager.publish_refresh(response.department)
    return response


@router.patch("/{visit_id}/call", response_model=VisitPublic)
async def call_visit(
    visit_id: UUID,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> VisitPublic:
    service = _visit_service(db, with_audit=True)
    person_id, full_name = await _resolve_actor(db, current_user)
    try:
        visit = await service.call(visit_id, actor_person_id=person_id, actor_name=full_name)
    except VisitFlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not visit:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    response = VisitPublic.model_validate(visit, update=_visit_names_update(visit))
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.called", response)
    await visit_ws_manager.publish("visit.transitioned", {
        "visit_id": str(visit_id),
        "from_status": "espera",
        "to_status": visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status),
        "department": visit.department,
        "actor_person_id": person_id,
    })
    await turn_ws_manager.publish_refresh(visit.department)
    return response


@router.patch("/{visit_id}/derive", response_model=VisitPublic)
@router.post("/{visit_id}/derive", response_model=VisitPublic)
async def derive_visit(
    visit_id: UUID,
    body: VisitDerive,
    db: DbSession,
    current_user: CurrentUser = Depends(require_operator),
) -> VisitPublic:
    """Deriva una visita en atención a otra área.

    Unilateral: solo quien hizo la última llamada puede derivar, con motivo
    obligatorio. El ticket no cambia; la visita vuelve a `espera` en el área
    destino y entra al final de su cola.
    """
    service = _visit_service(db, with_audit=True)
    person_id, full_name = await _resolve_actor(db, current_user)

    target = await get_area_by_name(db, body.to_department)
    if target is None or not target.active:
        raise HTTPException(
            status_code=400, detail="El área destino no existe o está inactiva"
        )

    before = await service.visit_repo.get(visit_id)
    previous_department = before.department if before is not None else None

    try:
        outcome = await service.derive(
            visit_id,
            to_department=target.name,
            to_area_id=target.id,
            reason=body.reason,
            actor_person_id=person_id,
            actor_name=full_name,
            expected_status=body.expected_status,
        )
    except VisitPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except VisitStatusConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except VisitFlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if outcome is None:
        raise HTTPException(status_code=404, detail="Visita no encontrada")

    # Publicar el evento solo con la transacción confirmada: si el commit
    # falla, la consola no debe recargar un estado que no existe.
    await _safe_commit(db)
    passage = (
        await service.passage_repo.get_open(visit_id)
        if service.passage_repo is not None
        else None
    )
    visit = outcome.visit
    response = VisitPublic.model_validate(
        visit,
        update={
            **_visit_names_update(visit),
            "queue_entered_at": passage.entered_at if passage is not None else None,
        },
    )
    await visit_ws_manager.publish("visit.derived", response)
    await visit_ws_manager.publish(
        "visit.transitioned",
        {
            "visit_id": str(visit_id),
            "from_status": "en_atencion",
            "to_status": VisitStatus.ESPERA.value,
            "department": target.name,
            "actor_person_id": person_id,
        },
    )
    await turn_ws_manager.publish_refresh(target.name)
    await turn_ws_manager.publish_refresh(previous_department)
    return response


@router.patch("/{visit_id}/intake", response_model=VisitPublic)
async def intake_visit(visit_id: UUID, body: VisitIntake, db: DbSession) -> VisitPublic:
    service = _visit_service(db)
    try:
        visit = await service.intake(visit_id, body)
    except ContributorRifConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="El RIF ya está registrado en otro contribuyente",
        ) from exc
    except VisitFlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not visit:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    response = VisitPublic.model_validate(visit, update=_visit_names_update(visit))
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.updated", response)
    await turn_ws_manager.publish_refresh(response.department)
    return response


@router.patch("/{visit_id}/close", response_model=VisitPublic)
async def close_visit(
    visit_id: UUID,
    body: VisitClose,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> VisitPublic:
    service = _visit_service(db, with_audit=True)
    person_id, full_name = await _resolve_actor(db, current_user)
    try:
        visit = await service.close(
            visit_id, body, actor_person_id=person_id, actor_name=full_name
        )
    except VisitFlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not visit:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    response = VisitPublic.model_validate(visit, update=_visit_names_update(visit))
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.closed", response)
    await visit_ws_manager.publish("visit.transitioned", {
        "visit_id": str(visit_id),
        "from_status": "en_atencion",
        "to_status": visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status),
        "department": visit.department,
        "actor_person_id": person_id,
    })
    await turn_ws_manager.publish_refresh(visit.department)
    return response


@router.patch("/{visit_id}", response_model=VisitPublic)
async def update_visit(
    visit_id: UUID,
    visit_data: VisitUpdate,
    db: AsyncSession = Depends(get_db),
    _current_user: CurrentUser = Depends(require_operator),
) -> VisitPublic:
    """Corrige campos editables de una visita."""
    service = _visit_service(db)
    try:
        visit = await service.update(visit_id, visit_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not visit:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    response = VisitPublic.model_validate(
        visit,
        update=_visit_names_update(visit),
    )
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.updated", response)
    await turn_ws_manager.publish_refresh(response.department)
    return response

@router.patch("/{visit_id}/exit", response_model=VisitPublic)
async def register_salida(
    visit_id: UUID,
    exit_data: VisitUpdateExit,
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> VisitPublic:
    """Registra salida desde espera/en_atencion/atendido/incompleto/remitido."""
    service = _visit_service(db, with_audit=True)
    person_id, full_name = await _resolve_actor(db, current_user)
    try:
        visit = await service.register_exit(
            visit_id, exit_data, actor_person_id=person_id, actor_name=full_name
        )
    except VisitFlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not visit:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    # Libera el enlace de turno (QR): al retirarse, el número deja de estar
    # disponible en el teléfono del portador y no se reutiliza.
    await PostgresTurnRepository(db).revoke_turn_access(
        visit_id, datetime.now(timezone.utc).replace(tzinfo=None)
    )
    response = VisitPublic.model_validate(
        visit,
        update=_visit_names_update(visit),
    )
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.exited", response)
    await visit_ws_manager.publish("visit.transitioned", {
        "visit_id": str(visit_id),
        "from_status": "en_atencion",
        "to_status": visit.status.value if isinstance(visit.status, VisitStatus) else str(visit.status),
        "department": visit.department,
        "actor_person_id": person_id,
    })
    await turn_ws_manager.publish_refresh(visit.department)
    return response


@router.patch("/{visit_id}/transition", response_model=VisitPublic)
async def transition_visit(
    visit_id: UUID,
    body: VisitTransitionIn,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> VisitPublic:
    """Transición de estado con matriz + auditoría.

    - Adelante: permitido sin razón.
    - Atrás/lateral: exige `reason` (>= 10 chars) y se audita como reversión.
    - Desde `finalizado` no se puede mover (cerrado irreversible).
    - `expected_status` protege contra arrastres obsoletos del tablero (409).
    """
    service = _visit_service(db, with_audit=True)
    person_id, full_name = await _resolve_actor(db, current_user)
    try:
        outcome = await service.transition(
            visit_id,
            to_status=body.to_status,
            reason=body.reason,
            expected_status=body.expected_status,
            actor_person_id=person_id,
            actor_name=full_name,
        )
    except VisitStatusConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except VisitFlowError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not outcome:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    visit = outcome.visit
    response = VisitPublic.model_validate(visit, update=_visit_names_update(visit))
    await _safe_commit(db)
    # Meta enriquecida: el tablero de gerencia usa área, actor y reversión
    # sin reconsultar la auditoría.
    await visit_ws_manager.publish("visit.transitioned", {
        "visit_id": str(visit_id),
        "from_status": outcome.from_status,
        "to_status": outcome.to_status,
        "department": visit.department,
        "actor_person_id": outcome.actor_person_id,
        "actor_name": outcome.actor_name,
        "is_reversal": outcome.is_reversal,
    })
    await visit_ws_manager.publish("visit.updated", response)
    await turn_ws_manager.publish_refresh(visit.department)
    return response


@router.get("/{visit_id}/audit", response_model=VisitAuditPublic)
async def get_visit_audit(
    visit_id: UUID,
    db: DbSession,
) -> VisitAuditPublic:
    """Historia completa de la visita: transiciones (con reversiones y sus
    razones) + bitácora de trámites, cronológicas."""
    service = _visit_service(db, with_audit=True)
    try:
        audit = await service.audit(visit_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if audit is None:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    return VisitAuditPublic.model_validate(
        audit,
        update={"visit_id": visit_id},
    )


@router.post(
    "/{visit_id}/actions",
    response_model=VisitActionPublic,
    status_code=status.HTTP_201_CREATED,
)
async def create_visit_action(
    visit_id: UUID,
    body: VisitActionIn,
    db: DbSession,
    current_user: CurrentUser = Depends(get_current_user),
) -> VisitActionPublic:
    """Bitácora del trámite: acción libre con hora y autor."""
    service = _visit_service(db, with_audit=True)
    person_id, full_name = await _resolve_actor(db, current_user)
    try:
        action = await service.record_action(
            visit_id,
            action=body.action,
            detail=body.detail,
            actor_person_id=person_id,
            actor_name=full_name,
        )
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if action is None:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    return VisitActionPublic.model_validate(action)


@router.get("/{visit_id}/actions", response_model=list[VisitActionPublic])
async def list_visit_actions(
    visit_id: UUID,
    db: DbSession,
) -> list[VisitActionPublic]:
    """Bitácora cronológica del trámite."""
    service = _visit_service(db, with_audit=True)
    try:
        audit = await service.audit(visit_id)
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Base de datos no disponible") from exc
    if audit is None:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    return [
        VisitActionPublic.model_validate(action) for action in audit["actions"]
    ]


@router.delete("/{visit_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_visit(
    visit_id: UUID,
    db: AsyncSession = Depends(get_db),
    _: object = Depends(require_admin),
) -> None:
    """Borrado logico de visita (soft delete)."""
    service = _visit_service(db)
    visit = await service.soft_delete(visit_id)
    if not visit:
        raise HTTPException(status_code=404, detail="Visita no encontrada")
    await _safe_commit(db)
    await visit_ws_manager.publish("visit.deleted", {"id": str(visit_id)})
    await turn_ws_manager.publish_refresh(visit.department)