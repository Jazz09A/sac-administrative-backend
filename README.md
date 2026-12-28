# Sistema Contribuyentes / SENIAT — API administrativa

API FastAPI de producción para control de acceso SENIAT (on-premise LAN). Un Postgres, JWT, storage **local por defecto**.

Contrato de endpoints: [`docs/api_documentation.md`](docs/api_documentation.md).  
Arquitectura y schema: [`docs/architecture.md`](docs/architecture.md).

## Stack

- Python 3.13, FastAPI, SQLModel, Postgres async (`asyncpg`), uv
- Storage: `STORAGE_PROVIDER=local` (default) escribe en `LOCAL_STORAGE_PATH=data/storage`. S3/Supabase son opcionales
- Biometría: OpenCV LBPH en proceso (sin ArcFace/GPU en esta iteración)

## Setup local

```bash
uv sync
cp .env.example .env
# DATABASE_URL=postgresql+asyncpg://...
uv run uvicorn main:app --reload
```

OpenAPI de FastAPI: `http://127.0.0.1:8000/docs` **solo con `ENVIRONMENT=local`** (en producción `/docs`, `/redoc` y `/openapi.json` responden 404).

Salud: `GET /health` (liveness) y `GET /health/ready` (readiness: ejecuta `SELECT 1` en Postgres y responde 503 si falla).

### Migraciones (Alembic)

El schema se versiona con Alembic (`alembic/versions/`). Al arrancar, `init_db()` aplica `alembic upgrade head`; si la base ya tenía tablas pero no `alembic_version`, primero la marca con `stamp 0001_initial` (baseline) y luego migra. Para crear una migración nueva:

```bash
uv run alembic revision --autogenerate -m "descripción"
uv run alembic upgrade head
```

Revisar siempre el script generado (índices parciales, enums, tipos custom).

### MySQL opcional

`MYSQL_DATABASE_URL` solo hace falta para sincronizar fiscales (`POST /api/v1/fiscals/sync`). Sin esa variable la API arranca normal y ese endpoint responde 503.

### Operación

```bash
# Backup de Postgres (pg_dump -Fc) + zip de data/storage, con retención (--keep, default 7)
uv run python scripts/backup.py --output-dir backups --keep 7 --pg-dump /ruta/a/pg_dump

# Limpieza de visitas finalizadas antiguas y archivos huérfanos (SIMULACIÓN por defecto)
uv run python scripts/cleanup_old_data.py
uv run python scripts/cleanup_old_data.py --apply --visits-days 365 --orphan-files-days 30
```

## Datos de demo

`scripts/seed_demo_data.py` siembra un escenario completo: 6 áreas (una inactiva), 7 usuarios demo con área adscrita (roles actuales: admin, gerente, jefe_division, portero, fiscal, coordinador), 4 fiscales, 12 contribuyentes y ~48 visitas de los últimos 7 días con ticket, transiciones auditadas (incluye una reversión), bitácora y foto de evidencia. El script reconfigura stdout a UTF-8 para consolas Windows legacy.

Es idempotente: cada visita sembrada se marca con `file_number = SEED-*`, y el resto se busca por su clave natural (cédula, RIF, `person_id`, `external_id`, nombre de área).

```bash
uv run python scripts/seed_demo_data.py          # agrega lo que falte
uv run python scripts/seed_demo_data.py --reset  # borra solo lo sembrado y lo recrea
uv run python scripts/seed_demo_data.py --no-photos
```

Usuarios demo (clave `DemoSac123!` **solo en local**; fuera de local el script exige `--password` o `SEED_PASSWORD`):

| Persona | Rol | Área |
| --- | --- | --- |
| `V19000001` | `portero` | Atención al Contribuyente |
| `V19000002` | `fiscal` | Fiscalización |
| `V19000003` | `fiscal` | Tributos Internos |
| `V19000004` | `gerente` | sin área (ve todo en modo lectura) |
| `V19000005` | `fiscal` | Atención al Contribuyente |
| `V19000006` | `coordinador` | Fiscalización |
| `V19000007` | `jefe_division` | sin área (ve sus coordinaciones vía divisiones) |

El admin inicial (`V00000000` / `DemoSac123!`) se crea en el arranque con `AUTH_PERSON_ID`/`AUTH_PASSWORD`.

## Auth

- Login: `POST /api/v1/auth/login` (`person_id` + `password` en el cuerpo) → JWT HS256 + refresh. **Nunca** acepta credenciales por query string: responde `400` si detecta `password`, `username`, `person_id`, `access_token` o `refresh_token` en la URL. La respuesta va con `Cache-Control: no-store`.
- Rate limit de login en memoria: 5 fallos/min por IP + `person_id` → `429` con `Retry-After`. Un login exitoso limpia el contador.
- Refresh token: se guarda hasheado con SHA-256 en `users.refresh_token` (nunca en claro).
- `get_current_user` revalida en cada request contra Postgres que el usuario exista, esté activo y usa el rol actual de la BD (no confía en el rol del token).
- `POST /api/v1/auth/logout` revoca el refresh token. `POST /api/v1/auth/change-password` valida actual, exige nueva distinta y no demo, guarda hash bcrypt y revoca refresh token.
- Claim `must_change_password`: el login lo marca `true` si la contraseña actual es una clave demo conocida (`DemoSac123!`, `cambiar-en-produccion`, etc.). El frontend avisa y ofrece cambiarla.
- Con `ENVIRONMENT != local`, el arranque falla si `AUTH_PASSWORD` es un valor demo/ejemplo (`DemoSac123!`, `cambiar-en-produccion`, `admin`, etc.).
- Roles: `admin`, `gerente`, `jefe_division`, `coordinador`, `fiscal`, `portero`. Jerarquía de visibilidad: el gerente ve todo (solo lectura), el jefe de división sus coordinaciones, el coordinador su gente y el fiscal su puesto. `GET /areas/assignments` filtra por ese alcance; la escritura es solo admin
- Operador (`require_operator`): todos los roles anteriores
- Solo admin: CRUD `/users`, `DELETE /visits/{id}`, `POST /fiscals/sync`
- `REQUIRE_AUTH` existe en config **pero no se lee** en `Depends`: las rutas protegidas siempre exigen JWT
- Middleware de barra final: `/api/v1/visits` y `/api/v1/visits/` responden igual (sin 307) si la ruta existe.

Tras rotar `SECRET_KEY` hay que volver a iniciar sesión.

## Tests

```bash
uv run pytest   # coverage mínimo 80%
```

## Limitaciones conocidas (no ocultar)

- `GET /api/v1/files/{key}` sirve el archivo del storage local sin JWT (las fotos se pintan con `<img src>` y no pueden mandar el header Bearer); el control queda en la opacidad de la object key
- `POST /visits/` sigue exigiendo `BUCKET_NAME_S3` (o bucket Supabase) como metadato de foto aunque `STORAGE_PROVIDER=local`
- El rate limit de login es en memoria por proceso: con varios workers/replicas no se comparte (suficiente para el despliegue on-premise de un proceso)
