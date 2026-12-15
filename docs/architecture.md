# Arquitectura — API administrativa SENIAT

**Última modificación:** 2026-08-17 | TASK-001–003 (alta por cédula, intake en taquilla, salida abierta) documentados contra routers en `src/api/v1/`.

## 1. Visión

Un Postgres, una API FastAPI (`sac-administrative-backend/`), una web Next.js (`sac-access-control/`) en LAN on-premise.

Identidad en alta de garita: **cédula + plantilla facial**. RIF y nombre se completan en taquilla (`PATCH /visits/{id}/intake`). FACE-R (`app/`) es prototipo del motor; el kiosko de producto es Next `/gate` (MediaPipe local).

Storage **local por defecto**. S3/Supabase no son obligatorios.

## 2. Límites de sistema

| Hay | No hay (esta iteración) |
|-----|-------------------------|
| JWT en biometrics, visits, contributors, dashboard, fiscals, WS | Ticket térmico |
| LBPH + recortes periocular/nariz | ArcFace / GPU |
| `create_all` + unique index de ticket al arranque | Migraciones Alembic versionadas en git |
| Escaneo de documentos en garita (`/gate/scan`) | ArcFace / GPU |
| Tesseract del sistema (o motor interno de respaldo) | OCR en la nube / API externa |

`alembic/` está gitignored. `create_all` **no ALTER** un Postgres ya creado: columnas nuevas (p. ej. `ticket_no`, `cedula`) y nullability de `Contributor.rif`/`name` y `Visit.reason` no aparecen solas en una base vieja. Recrear Postgres o ALTER manual.

## 3. Diagrama de dominio (Postgres)

```mermaid
erDiagram
    USERS {
        uuid id PK
        varchar person_id UNIQUE
        varchar role "admin|user|gate|officer|manager"
        varchar refresh_token
        boolean is_active
    }
    CONTRIBUTOR {
        int id PK
        varchar rif UNIQUE "nullable; unique permite NULL"
        varchar cedula UNIQUE "nullable"
        varchar name "nullable"
    }
    FACE_TEMPLATES {
        int id PK
        int contributor_id FK
        varchar region "full|periocular|nose"
        boolean glasses
        bytes embedding
    }
    VISIT {
        uuid id PK
        int contributor_id FK
        int fiscal_id FK "nullable"
        varchar ticket_no UNIQUE "T-YYYYMMDD-NNNN"
        varchar reason "nullable"
        varchar status "espera|en_atencion|atendido|incompleto|remitido|finalizado|..."
        datetime called_at
        datetime closed_at
        datetime exit_at
        datetime deleted_at
    }
    PHOTO {
        int id PK
        uuid visit_id FK
        varchar object_key
        varchar bucket
    }
    AREA_TURN_CONFIG {
        int area_id PK
        boolean enabled "opt-in por coordinación"
    }
    TURN_STATION {
        int id PK
        int area_id FK
        varchar name "nombre o número del puesto"
        uuid officer_user_id "nullable; único por puesto activo"
        boolean show_officer_name
        boolean active
    }
    TURN_CALL {
        int id PK
        uuid visit_id FK
        int area_id FK
        int station_id FK
        varchar called_by_person_id
        boolean is_recall
    }

    CONTRIBUTOR ||--o{ VISIT : tiene
    CONTRIBUTOR ||--o{ FACE_TEMPLATES : galeria
    VISIT ||--o{ PHOTO : evidencia
    AREA_TURN_CONFIG ||--o{ TURN_STATION : configura
    TURN_STATION ||--o{ TURN_CALL : anuncia
    VISIT ||--o{ TURN_CALL : registra
```

## 4. Capas

| Capa | Rol | Ejemplos |
|------|-----|----------|
| API | Rutas FastAPI | `src/api/v1/{auth,visits,biometrics,scanning,ws,...}.py` |
| Servicios | Flujo de negocio | `VisitService`, `services/biometrics/`, `services/scanning/` |
| Repositorios | Postgres / disco | `visit_postgres_repository`, `local_repository` |
| Modelos | SQLModel | `visit`, `contributor`, `face_template`, `user` |
| Core | Config, JWT, DB | `config.py`, `security.py`, `database.py` |
| Realtime | Broadcast WS | `src/realtime/visit_ws_manager.py` |

Prefijo: `API_V1_STR=/api/v1` (`main.py` incluye `api_router`). Health: `GET /health` (público).

## 5. Auth y roles

- JWT HS256. Login público: `POST /api/v1/auth/login`.
- `OPERATOR_ROLES` = `admin|user|gate|officer|manager`. `require_operator` incluye los cinco (también `user`).
- `require_admin`: solo `admin` — CRUD users, delete visita, `POST /fiscals/sync`.
- `GET /api/v1/auth/me` incluye `id` (UUID) del usuario autenticado.
- `REQUIRE_AUTH` en settings **no se consulta** en Depends: las rutas con `require_*` siempre piden JWT.

Deuda media conocida:

- Refresh token en claro (`users.refresh_token`)
- `verify_token` no recarga `is_active`/`role` desde DB
- BFF Next `GET /api/auth/session` entrega el JWT al JS (superficie XSS)
- Tras cambiar el secreto JWT hay que volver a iniciar sesión

## 6. Storage

Estrategia: `FileStorageRepository` + fábrica (`STORAGE_PROVIDER`: `local` | `s3` | `supabase`).

Local (`src/infrastructure/storage/local_repository.py`):

- Base: `LOCAL_STORAGE_PATH` (default `data/storage`)
- Rechaza keys absolutas y segmentos `..`
- `get_public_url` arma `{LOCAL_STORAGE_PUBLIC_URL}/{key}` (default `/api/v1/files/...`)

**Nota:** `GET /api/v1/files/{key}` sí existe (`src/api/v1/files.py`) y sirve el archivo del disco. No exige JWT a propósito: las fotos se pintan con `<img src=...>` y esa petición no puede mandar `Authorization: Bearer`. El control de acceso queda en la opacidad de la object key (uuid4 + uuid de visita) y en el despliegue on-premise LAN.

**Hueco visitas:** `POST /visits/` aún exige `BUCKET_NAME_S3` o `BUCKET_NAME_SUPABASE` como metadato aunque el provider sea `local`. El archivo sí puede ir a disco; el bucket vacío aborta el ingreso con 500.

## 7. Flujo de visitas (taquilla nueva)

1. Garita `POST /visits/` (cédula + foto + departamento; RIF/nombre/motivo/fiscal opcionales y el kiosko no los envía) → `ticket_no` `T-YYYYMMDD-NNNN` (lock `pg_advisory_xact_lock` + unique index) + status `espera`
2. Cola `GET /visits/queue` (UI: etiqueta = nombre o, si falta, cédula)
3. Llamar `PATCH /visits/{id}/call` → `en_atencion` + `called_at`
4. Intake `PATCH /visits/{id}/intake` `{name, reason, rif?}`
5. Cerrar `PATCH /visits/{id}/close` `{status: atendido|incompleto|remitido}` + `closed_at` (exige nombre y motivo)
6. Salida: `GET /visits/?cedula=...&open=true` (sin default de hoy; abiertas = sin `exit_at` y no `finalizado`). Si hay una sola, la garita hace `PATCH /visits/{id}/exit` automático. Exit → **siempre** `finalizado` + `exit_at` (permitido desde `espera|en_atencion|atendido|incompleto|remitido`). `stay_seconds` en `VisitPublic`.

`PATCH /visits/{id}/attend` existe (espera → atendido, evento `visit.attended`) para consola vieja. **No usarlo en taquilla nueva.**

No hay RIF sintético `TEMP-`/`PEND-` en el flujo.

## 8. Biometría

`POST /api/v1/biometrics/recognize` y `/enroll` (operador). Imagen base64: magic bytes JPEG/PNG/WEBP, máx. 10 MB, landmarks 400–478.

- Enroll: **cédula obligatoria**; `rif` y `name` opcionales. El kiosko no los envía.
- Boca ocluida → región periocular
- Hint `glasses` filtra plantillas con flag glasses
- Ambos ojos no visibles → `needs_document` + `fallback=cedula_rif` (el kiosko pide solo cédula)
- Motor: OpenCV LBPH. No ArcFace/GPU

---

## 8bis. Escaneo de documentos (garita)

**Es una forma más de ingreso.** Convive con la biometría facial (`/biometrics`) y con la captura manual de cédula del kiosko. No reemplaza ninguno de los dos.

**Feature flag `SCAN_ENABLED` (default `false`).** El flag vive solo en el backend:

| Estado | `/scanning/capabilities` | `/scanning/resolve`, `/scanning/ocr` | Consola |
|---|---|---|---|
| `SCAN_ENABLED=false` | 200 con `enabled: false` | **403** | Esconde la estación y el acceso en el menú |
| `SCAN_ENABLED=true` | 200 con `enabled: true` | 200/201 | Muestra la estación `/gate/scan` |

La consola (`components/providers/scan-feature-provider.tsx`) consulta `capabilities` y es **fail-closed**: si la consulta falla, la estación se considera apagada. Se enciende/apaga **sin recompilar el frontend**.

```
┌──────────── navegador ────────────┐        ┌────────────── servidor ──────────────┐
│ cámara trasera + linterna ON       │        │                                    │
│   ├─ código 2D  → jsQR (local)     │        │                                    │
│   │     └─ texto del identificador │───────▶│ POST /scanning/resolve             │
│   └─ recorte guía + compresión    │        │   └─ cruce con contributor/fiscals  │
│         └─ JPEG ≤ 256 KB           │───────▶│ POST /scanning/ocr                 │
│                                      │        │   └─ grises + umbral → OCR → cruce │
└──────────────────────────────────────┘        └────────────────────────────────────┘
```

Decisiones de diseño:

- **Cero streaming.** El cliente nunca envía video: una sola imagen estática por lectura, recortada a la guía visual y comprimida a unos pocos decenas de KB.
- **Código 2D resuelto en el borde.** La decodificación (jsQR) ocurre en el dispositivo; al servidor solo llega el texto. No hay petición de red para *interpretar* el código.
- **Validación atómica.** El identificador extraído se cruza contra la base en el mismo ciclo que lo produce: una ida al servidor, una respuesta con la decisión de acceso.
- **OCR restringido.** Lista blanca de caracteres fiscales (`A-Z0-9-`). Se ignoran nombres, fechas, firmas y firmas manuscritas.
- **Limpieza previa.** Escala de grises + dos umbrales de contraste extremo (adaptativo y Otsu); el motor prueba ambos y gana el que produce un identificador válido.

Motores de OCR (`SCAN_OCR_ENGINE`):

| Motor | Qué es | Cuándo |
|---|---|---|
| `tesseract` | Binario del sistema, invocado por `subprocess` (sin dependencias de Python) | Recomendado. Requiere `dnf install tesseract tesseract-langpack-spa tesseract-langpack-eng` |
| `builtin` | Solo OpenCV + NumPy: segmentación por componentes conexos + plantillas de `cv2.putText` + búsqueda de haz con gramática de identificadores | Respaldo cuando el host no tiene Tesseract |

`auto` (default) usa Tesseract si el binario está y cae al motor interno si no.

Políticas de decisión (ver `src/services/scanning/service.py`):

- Código 2D / captura manual → identificador exacto. Sin ficha previa se permite igual: la garita la crea al registrar el ingreso.
- OCR → lectura probabilística. Sin coincidencia se **niega** (fail closed) y el operador reintenta o escribe la cédula.
- La base de datos manda: si la ficha existe, se permite aunque el dígito verificador del RIF no cuadre.

Identificadores (`src/services/scanning/identifiers.py`):

- Cédula: 6 a 8 dígitos.
- RIF: letra + 8 dígitos + verificador, canónico `X-########-#`. Verificador por módulo 11 de la SENIAT (prefijo V=4, E=8, J=12, P=16, G=20, C=24; pesos 3,2,7,6,5,4,3,2).

El frontend vive en `sac-access-control/` (`/gate/scan`, `lib/scan/`, `components/scan/`).

## 9. Tiempo real

`WS /api/v1/ws/visits`. Token: query `access_token` o header `Authorization: Bearer`. Código de cierre `4401` si el token es inválido o el rol no es operador.

Eventos publicados desde visitas: `visit.created`, `visit.called`, `visit.closed`, `visit.exited`, `visit.updated`, más legado `visit.attended` y `visit.deleted`.

Mensaje: `{ type, occurred_at, payload }`. `POST /ws/visits/test-notification` solo si `ENVIRONMENT` es local/dev.

`WS /api/v1/ws/turns/{area_id}`: canal **público** (sin JWT) para la TV de
turnos del área — payload sanitizado, agrupado por `area_id` en
`turn_ws_manager`. `turn.called` anuncia el llamado; `turn.refresh` indica
que la cola cambió (por nombre de área) y la pantalla refetchea
`GET /turns/display/{area_id}`.

## 10. Timestamps y zona horaria

| Dato | Tipo | Zona |
|------|------|------|
| Columnas `timestamp` (BD) | `timestamp without time zone` | UTC naive |
| `entry_date` / `entry_time` / `exit_date` / `exit_time` (BD) | `date` / `time` | hora local de la sede (America/Caracas) |
| Timestamps en la API (JSON) | ISO 8601 con offset | UTC (`...Z`) |

Reglas:

- El dominio trabaja con datetimes **aware** en UTC (`datetime.now(UTC)`). La columna es naive: `UtcNaiveDateTime` (`src/core/datetime_type.py`) normaliza en el *bind* y devuelve UTC con offset en el *read*.
- Escribir un datetime con tz en una columna naive rompe asyncpg (`invalid input for query argument $1 ... can't subtract offset-naive and offset-aware datetimes`) → 500 sin headers CORS. **Toda columna datetime del ORM usa `UtcNaiveDateTime`.**
- La API siempre devuelve offset explícito: un timestamp sin zona es ambiguo y el browser lo parsea como hora local (`Date.parse`), lo que corre los cronómetros de la taquilla.
- `entry_*` / `exit_*` son hora de la sede, no UTC: se calculan con `VENEZUELA_TZ`.
