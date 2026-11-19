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

OpenAPI de FastAPI: `http://127.0.0.1:8000/docs` (generado en runtime; no hay spec estática versionada aquí).

El arranque llama `SQLModel.metadata.create_all`. **No altera tablas ya existentes.** El directorio `alembic/` está en `.gitignore`: no hay migraciones Alembic versionadas en git. En Postgres ya creado hay que aplicar schema a mano o recrear la base.

## Datos de demo

`scripts/seed_demo_data.py` siembra un escenario completo: 6 áreas (una inactiva), 5 usuarios (`gate`/`officer`/`manager`/`user` con área adscrita), 4 fiscales, 12 contribuyentes y ~48 visitas de los últimos 7 días con ticket, transiciones auditadas (incluye una reversión), bitácora y foto de evidencia.

Es idempotente: cada visita sembrada se marca con `file_number = SEED-*`, y el resto se busca por su clave natural (cédula, RIF, `person_id`, `external_id`, nombre de área).

```bash
uv run python scripts/seed_demo_data.py          # agrega lo que falte
uv run python scripts/seed_demo_data.py --reset  # borra solo lo sembrado y lo recrea
uv run python scripts/seed_demo_data.py --no-photos
```

Usuarios demo (clave `DemoSac123!` **solo en local**; fuera de local el script exige `--password` o `SEED_PASSWORD`):

| Persona | Rol | Área |
| --- | --- | --- |
| `V19000001` | `gate` | Atención al Contribuyente |
| `V19000002` | `officer` | Fiscalización |
| `V19000003` | `officer` | Tributos Internos |
| `V19000004` | `manager` | sin área (ve todas las colas) |
| `V19000005` | `user` | Atención al Contribuyente |

## Auth

- Login: `POST /api/v1/auth/login` (`person_id` + `password` en el cuerpo) → JWT HS256 + refresh. **Nunca** acepta credenciales por query string: responde `400` si detecta `password`, `username`, `person_id`, `access_token` o `refresh_token` en la URL. La respuesta va con `Cache-Control: no-store`.
- Con `ENVIRONMENT != local`, el arranque falla si `AUTH_PASSWORD` es un valor demo/ejemplo (`DemoSac123!`, `cambiar-en-produccion`, `admin`, etc.).
- Roles: `admin|user|gate|officer|manager`
- Operador (`require_operator`): los cinco roles anteriores (incluye `user`)
- Solo admin: CRUD `/users`, `DELETE /visits/{id}`, `POST /fiscals/sync`
- `REQUIRE_AUTH` existe en config **pero no se lee** en `Depends`: las rutas protegidas siempre exigen JWT

Tras rotar `SECRET_KEY` hay que volver a iniciar sesión.

## Tests

```bash
uv run pytest
```

## Limitaciones conocidas (no ocultar)

- Refresh token se guarda en claro
- `verify_token` no recarga `is_active` ni `role` desde Postgres
- `GET /api/v1/files/{key}` sirve el archivo del storage local sin JWT (las fotos se pintan con `<img src>` y no pueden mandar el header Bearer); el control queda en la opacidad de la object key
- `POST /visits/` sigue exigiendo `BUCKET_NAME_S3` (o bucket Supabase) como metadato de foto aunque `STORAGE_PROVIDER=local`
