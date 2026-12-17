# Documentación de API — SENIAT administrativa

Contrato leído de `src/api/v1/*.py` (2026-08-17, TASK-001–003). Prefijo `/api/v1`. OpenAPI runtime en `/docs`; este archivo no es un spec OpenAPI completo.

Auth por defecto: `Authorization: Bearer <access_token>`. Login y `GET /health` son públicos.

Roles: `admin|user|gate|officer|manager`. **Operador** = los cinco (`require_operator`). **Admin** = solo `admin`.

---

## Health

### GET `/health`

Público. `{ "status": "healthy", "version": "..." }`.

---

## Auth

Router `/auth`. Login público; `/me` exige JWT.

### POST `/api/v1/auth/login`

Body JSON: `{ "person_id": "...", "password": "..." }`.

Respuesta 200: `access_token`, `refresh_token`, `token_type=bearer`, `role`, `full_name`.

Errores: `401` credenciales o usuario inactivo; `422` validación.

El refresh se persiste en claro en `users.refresh_token`. No hay endpoint de refresh en este router.

### GET `/api/v1/auth/me`

Respuesta 200:

```json
{
  "id": "uuid-del-usuario",
  "fullName": "...",
  "full_name": "...",
  "role": "admin",
  "username": "person_id",
  "person_id": "person_id"
}
```

`id` (UUID) es el que usa la garita como `carrier_user_id` / asignarme. Tras rotar JWT hay que volver a iniciar sesión.

---

## Users (admin)

Router `/users`. Todas las rutas `require_admin`.

| Método | Ruta | Notas |
|--------|------|--------|
| POST | `/api/v1/users/` | Alta. `role` regex `admin\|user\|gate\|officer\|manager`. `password` min 8. 400 si cédula o email duplicados |
| GET | `/api/v1/users/` | Lista `skip`/`limit` |
| GET | `/api/v1/users/{user_id}` | UUID |
| PUT | `/api/v1/users/{user_id}` | `full_name`, `email`, `password`, `is_active`, `role` |
| DELETE | `/api/v1/users/{user_id}` | Hard delete, 204 |

---

## Contributors (operador)

Router `/contributors`. `cedula` unique nullable. `rif` unique nullable (Postgres permite varios NULL). `name` nullable. Validadores rechazan RIF `TEMP-*`; no hay placeholders `PEND-`.

| Método | Ruta | Notas |
|--------|------|--------|
| POST | `/api/v1/contributors/` | Crea o retorna existente: primero por cédula, luego por RIF |
| GET | `/api/v1/contributors/` | Lista `skip`/`limit` |
| GET | `/api/v1/contributors/search/{rif}` | 404 si no existe. Incluye `last_fiscal_id` y `last_reason` de la última visita |
| GET | `/api/v1/contributors/{contributor_id}` | id entero |
| PUT | `/api/v1/contributors/{contributor_id}` | name, type, cedula, occupation, phone, email |

No hay query `?rif=` en el listado (el search es por path).

---

## Fiscals (operador; sync = admin)

| Método | Ruta | Auth extra | Notas |
|--------|------|------------|--------|
| GET | `/api/v1/fiscals/` | operador | `query`, `skip`, `limit` |
| GET | `/api/v1/fiscals/{fiscal_id}` | operador | 404 si no existe |
| POST | `/api/v1/fiscals/sync` | **admin** | Copia MySQL/TiDB → Postgres |
| GET | `/api/v1/fiscals/sync/status` | operador | 404 si no hay corridas |

---

## Areas (lectura = operador; escritura = admin)

Catálogo de áreas (antes: departamentos hardcodeados). Tablas nuevas `areas` + `user_areas` (sin ALTER). El área **manda** la cola: el funcionario adscrito no puede abrir el área ajena (`resolve_queue_department`).

| Método | Ruta | Auth extra | Notas |
|--------|------|------------|--------|
| GET | `/api/v1/areas` | operador | `include_inactive` opcional (default `false`) |
| POST | `/api/v1/areas` | **admin** | `{ "name", "description"? }`; `409` si el nombre ya existe |
| PATCH | `/api/v1/areas/{area_id}` | **admin** | `AreaUpdate` parcial; `404` si no existe |
| DELETE | `/api/v1/areas/{area_id}` | **admin** | Desactivación lógica (`active=false`), 204 |
| GET | `/api/v1/areas/assignments` | **admin** | Usuarios con su área adscrita |
| GET | `/api/v1/areas/assignments/{user_id}` | **admin** | 404 si no tiene adscripción |
| PUT | `/api/v1/areas/assignments/{user_id}` | **admin** | `{ "area_id" }`; re-adscribe; `404` si usuario/área inexistente o inactiva |
| DELETE | `/api/v1/areas/assignments/{user_id}` | **admin** | 204; `404` si no hay adscripción |

`GET /auth/me` incluye `area` + `area_id` (null si no adscrito).

---

## Visits (operador; delete = admin)

Router `/visits` con `require_operator` en el router. Soft delete: `deleted_at`; listados operativos lo excluyen.

Estados: `espera`, `en_atencion`, `atendido`, `incompleto`, `remitido`, `finalizado`, `rechazado`, `reprogramado`.

### POST `/api/v1/visits/`

Ingreso. `multipart/form-data`. Foto **obligatoria**.

Obligatorios: `contributor_cedula`, `department`, `photo`.

Opcionales: `contributor_rif`, `contributor_name`, `fiscal_id` (id local o `external_id`), `responsible_person`, `reason`, `observations`, `file_number`, `entry_date`, `entry_time`.

La garita envía solo cédula + departamento + foto. RIF `TEMP-*` se rechaza si llega.

Efectos: crea/busca contribuyente **por cédula**; asigna `ticket_no` `T-YYYYMMDD-NNNN` con `pg_advisory_xact_lock` + unique index; status `espera`; publica `visit.created`.

Conflictos de ticket o RIF duplicado: `409`.

Limitación: el handler exige `BUCKET_NAME_S3` o `BUCKET_NAME_SUPABASE` según provider **distinto de supabase** (el `else` cubre `local` y `s3`). Con `STORAGE_PROVIDER=local` y bucket vacío responde 500 aunque el disco local exista.

### GET `/api/v1/visits/`

Filtros: `contributor_id`, `cedula`, `rif`, `status`, `fiscal_id`, `entry_date` (default hoy America/Caracas **salvo** `open=true`), `open`, `include_images`, `skip`, `limit`.

`open=true`: visitas sin `exit_at` y no `finalizado`. **No** aplica el default de fecha de hoy (`entry_date` explícito sí gana). Usado por la garita de salida: `GET /api/v1/visits/?cedula=...&open=true`.

Cada `VisitPublic` incluye `wait_seconds`, `attention_seconds`, `stay_seconds` (este último = `exit_at` − ingreso; `None` si no hay salida).

### GET `/api/v1/visits/history`

Historial paginado. Default `incluir_finalizados=true` (todas las no borradas). Si `false`, solo `espera` y `atendido`. Fechas default: hoy VE.

### GET `/api/v1/visits/queue`

Cola operativa (`department` opcional). El área adscrita del funcionario **impone** el servidor: el `department` del cliente se ignora.

### GET `/api/v1/visits/board`

Tablero Kanban del día: los 6 estados operativos (`BOARD_STATUSES`). Filtros: `department`, `entry_date` (default hoy VE). `finalizado` se limita al día solicitado (la columna archivada no arrastra el histórico). Mismo contrato de área que `/queue`.

### GET `/api/v1/visits/metrics`

Métricas del día (`target_date` opcional, default hoy VE): `waiting`, `in_service`, `closed`, `exited`, promedios `avg_wait_seconds`, `avg_attention_seconds`, `avg_stay_seconds`.

### GET `/api/v1/visits/reports/fiscals`

Reporte por fiscal. Si no hay fechas, rango = hoy VE. Filtros: `fiscal_id`, `status_filter` (coma), `contributor_name`, `rif`, `fiscal_status`, `date_from`, `date_to`, `q`, `skip`, `limit`.

### GET `/api/v1/visits/reports/areas`

Reporte por área del rango (`fecha_desde`, `fecha_hasta`; default hoy VE). `departamento` opcional — el funcionario adscrito solo ve su área. Ítems: `department`, `total`, `esperas`, `en_atencion`, `cerradas` (atendido/incompleto/remitido), `finalizadas`, `avg_wait_seconds`, `avg_attention_seconds`.

### GET `/api/v1/visits/reports/officers`

Reporte por funcionario. **Quien llamó atiende**: el actor se deriva de la transición `espera → en_atencion` en `visit_transitions` (si la visita fue revertida y re-llamada, vale la última). Ítems: `actor_person_id`, `actor_name`, `atenciones`, `avg_wait_seconds`, `avg_attention_seconds`, ordenados por `atenciones` desc.

### GET `/api/v1/visits/reports/reversals`

Reversiones auditadas del rango (`fecha_desde`, `fecha_hasta`, `departamento` — mismo contrato de área). Ítems: `transition_id`, `visit_id`, `ticket_no`, `department`, `contributor_name`, `from_status`, `to_status`, `reason`, `actor_person_id`, `actor_name`, `created_at`. Respuesta incluye `total`.

### GET `/api/v1/visits/live/active`

Vista en vivo “quién atiende qué”: visitas en `en_atencion` con `department`, `contributor_name`, `actor_person_id`/`actor_name` (última llamada) y `called_at`. Solo nombres, sin datos sensibles. `departamento` opcional + contrato de área de `/queue`.

### GET `/api/v1/visits/{visit_id}`

404 si no existe o está soft-deleted. `include_images` opcional.

### PATCH `/api/v1/visits/{visit_id}/call`

`espera` → `en_atencion` + `called_at`. Evento `visit.called`. Taquilla usa este path para “Llamar”.

### PATCH `/api/v1/visits/{visit_id}/intake`

Body JSON: `{ "name": "...", "reason": "...", "rif"? }`. Actualiza `Contributor.name` (y `rif` si viene) y `Visit.reason`. Evento `visit.updated`. `409` si el RIF ya pertenece a otro contribuyente. Rechaza RIF `TEMP-*`.

### PATCH `/api/v1/visits/{visit_id}/close`

Body: `{ "status": "atendido" | "incompleto" | "remitido", "observations"? }`. Solo desde `en_atencion`. Exige que el contribuyente tenga **nombre** y la visita **motivo** (normalmente cargados vía `/intake`). Evento `visit.closed`.

### PATCH `/api/v1/visits/{visit_id}/exit`

Siempre deja status `finalizado` + `exit_at`. Permitido desde `espera|en_atencion|atendido|incompleto|remitido`. Evento `visit.exited`. Body opcional `exit_date` / `exit_time` / `status` (el status del body **no** gana: el servicio fuerza `finalizado`). La respuesta incluye `stay_seconds`.

### PATCH `/api/v1/visits/{visit_id}/attend`

Legado: `espera` → `atendido`. Evento `visit.attended`. **No usar en taquilla nueva** (`/desk` llama `/call`, `/intake` y `/close`).

### PATCH `/api/v1/visits/{visit_id}/transition`

Transición genérica con **matriz + auditoría** (usada por el tablero Kanban). Body: `{ "to_status", "expected_status"?, "reason"? }`.

- Adelante (`FORWARD`): permitido sin razón.
- Atrás/lateral (`REVERSAL`): exige `reason` ≥ 10 caracteres y se audita con `is_reversal=true`.
- Desde `finalizado`: prohibido (cierre irreversible).
- `expected_status` (optimistic locking): si el estado actual difiere → `409`.
- `400` en movimientos inválidos, `404` si la visita no existe.

Publica `visit.transitioned` (meta: `from_status`, `to_status`, `department`, `actor_person_id`, `actor_name`, `is_reversal`) y `visit.updated`.

### GET `/api/v1/visits/{visit_id}/audit`

Historia completa: `transitions` (con reversiones, razones y autor) + `actions` (bitácora), ambas cronológicas. `404` si la visita no existe.

### POST `/api/v1/visits/{visit_id}/actions`

Bitácora libre del trámite. Body: `{ "action", "detail" }` (ambos obligatorios; no pueden quedar vacíos tras recortar). Responde `201` con `actor_person_id`, `actor_name` y `created_at`.

### GET `/api/v1/visits/{visit_id}/actions`

Bitácora cronológica del trámite (misma data que `audit.actions`).

### PATCH `/api/v1/visits/{visit_id}`

Corrección parcial. Campos en `VisitUpdate`: `fiscal_id`, `reason`, `observations`, `received_by`, `department`, `file_number`, `entry_date`, `entry_time`, `exit_date`, `exit_time`. Extra se ignora: **no cambia `status`**. Evento `visit.updated`.

### DELETE `/api/v1/visits/{visit_id}`

Admin. Soft delete. 204. Evento `visit.deleted` con `{ "id": "..." }`.

---

## Turnos (admin configura; operador llama; pantalla pública)

Sistema de turnos opt-in por área: el admin activa el módulo por
coordinación/división y define **puestos** con funcionario fijo. El
funcionario pulsa "Siguiente" (cierra su atención actual y llama al próximo
de la cola FIFO de su área) y una TV pública muestra ticket + nombre
abreviado + puesto.

### GET `/api/v1/turns/config` (admin)

Lista `{area_id, enabled}` de todas las áreas con configuración de turnos.

### GET `/api/v1/turns/areas/{area_id}/config` (operador) — `{area_id, enabled}`

### PUT `/api/v1/turns/areas/{area_id}/config` (admin)

Body `{enabled: bool}`. Crea la config si no existe.

### GET `/api/v1/turns/areas/{area_id}/stations` (operador)

Puestos del área: `{id, area_id, name, officer_user_id, officer_name, show_officer_name, active}`.

### POST `/api/v1/turns/areas/{area_id}/stations` (admin)

Body `{name, officer_user_id?, show_officer_name?}`. Si `officer_user_id` se
indica, el funcionario queda **adscrito al área** en `user_areas` (la cola
usa la adscripción). `officer_user_id` es único por puesto activo: reasignar
un funcionario quita su puesto anterior.

### PATCH `/api/v1/turns/stations/{station_id}` (admin)

Body `{name?, officer_user_id?, show_officer_name?, active?}` (nullables =
sin cambio, excepto `officer_user_id` que se puede vaciar explícitamente).

### DELETE `/api/v1/turns/stations/{station_id}` (admin)

Desactiva el puesto (`active=false`); devuelve el puesto resultante.

### GET `/api/v1/turns/me` (operador)

`{enabled, area_id, area_name, station: {id, name, show_officer_name} | null,
current: {visit_id, ticket_no, called_at} | null, waiting_count}`.
`enabled=false` si el área adscrita del funcionario no tiene turnos activos.

### POST `/api/v1/turns/next` (operador con puesto)

Botón "Siguiente". Body opcional `{close_status?: "atendido"|"incompleto"|"remitido"}`.

Cierra la visita `en_atencion` del funcionario (si existe) y llama a la
primera `espera` de la cola de su área. Respuesta:
`{closed_visit_id, closed_status, called: TurnCallDisplay | null, waiting_count}`.

Errores: `409` si el funcionario no tiene puesto activo; `409` con código
`intake_required` si a la visita actual le falta nombre o motivo — el detail
lleva `{visit_id, ticket_no, missing_name, missing_reason, contributor_name}`
para que la UI pida solo lo que falta y reintente; `409` si hay llamado
concurrente.

### POST `/api/v1/turns/recall` (operador con puesto)

Re-anuncia el turno `en_atencion` del puesto sin avanzar la cola. Devuelve
`TurnCallDisplay` con `is_recall=true`. `409` si no hay visita en atención.

`TurnCallDisplay`: `{visit_id, ticket_no, label, station_id, station_name,
officer_name | null, called_at, is_recall}`. `label` es el **nombre abreviado**
("Juan P.") o el ticket si el contribuyente no tiene nombre; `officer_name`
solo se rellena si `show_officer_name` del puesto está activo.

### GET `/api/v1/turns/display/{area_id}` (**público**, sin JWT)

Snapshot para la TV: `{area_id, area_name, current_calls: TurnCallDisplay[],
recent: TurnCallDisplay[], waiting: [{visit_id, ticket_no, label}],
waiting_count, generated_at}`. `404` si el área no existe, está inactiva o
no tiene turnos activos. Solo expone ticket, nombre abreviado y puesto —
**nunca** cédula, RIF ni motivo.

### POST `/api/v1/turns/visits/{visit_id}/access` (operador)

Enlace de turno por QR (get-or-create): `{visit_id, ticket_no, token}`. La
taquilla lo pide al registrar el ingreso y dibuja el QR con
`{FRONTEND}/turno/{token}`; con ese enlace la persona ve su turno en el
teléfono. `404` si la visita no existe; `409 {code: access_revoked}` si el
turno ya se liberó (no se re-emite: el número no se reutiliza).

### GET `/api/v1/turns/public/{token}` (**público**, sin JWT)

Estado del turno en el teléfono del portador: `{area_id | null, area_name,
ticket_no, state: waiting | in_service | finished, position | null,
waiting_count, station_name | null, called_at, generated_at}`. `position`
son las personas delante en la cola (solo en `waiting`).

Errores: `404 {code: not_found}`; `410 {code: released}` cuando la persona
se registró la salida (número liberado); `410 {code: expired}` cuando el
enlace es de un día anterior (el orden se reinicia cada día). Solo expone
ticket, área y estado — **nunca** cédula, RIF, nombre ni motivo.

---

## Biometrics (operador)

Imagen base64 (data URL o raw). Magic bytes JPEG/PNG/WEBP. Máx. 10 MB. `landmarks` 400–478 puntos.

### POST `/api/v1/biometrics/recognize`

Body: `{ "image", "landmarks", "glasses"? }`.

Respuesta: `result`, `message`, `contributor_id`, `rif`, `cedula`, `confidence`, `fallback`, `region_used`, `occlusion` `{ mouth, left_eye, right_eye }`.

Resultados relevantes: `recognized`, `unknown`, `no_face`, `bad_pose`, `no_gallery`, `needs_document`, `calibration_required`.

Comportamiento: boca ocluida → periocular; `glasses=true` filtra plantillas glasses si hay; ambos ojos no visibles → `needs_document` + `fallback=cedula_rif` (nombre del flag en API; el kiosko pide **solo cédula**). Motor LBPH. No ArcFace/GPU.

### POST `/api/v1/biometrics/enroll`

201. Body: `image`, `landmarks`, `cedula` (**obligatoria**), `rif?`, `name?`, `glasses?`. Crea/actualiza contribuyente por cédula y plantillas `full|periocular|nose`. El kiosko de garita **no** envía RIF ni nombre. RIF `TEMP-*` se rechaza.

---

## Scanning (operador)

Módulo de escaneo de identificaciones y certificados fiscales. Es una **forma
adicional de ingreso** en garita: convive con `/biometrics` y con la captura
manual de cédula. No reemplaza ninguno de los dos.

El cliente **decodifica el código 2D en el dispositivo**: al servidor solo
llega el texto del identificador. Para documentos que exigen lectura de texto,
el cliente recorta la foto a la guía visual y la sube comprimida (JPEG, máx.
`SCAN_MAX_UPLOAD_BYTES`, por defecto 256 KB).

### GET `/api/v1/scanning/capabilities`

Qué puede hacer el servidor. La interfaz lo consulta al abrir la estación
para no ofrecer lecturas que el host no puede hacer.

Respuesta: `enabled` (feature flag `SCAN_ENABLED`), `ocr_available` (bool),
`ocr_engine` (`rapidocr` | `tesseract` | `builtin` | null), `code2d_client_side`,
`max_upload_bytes`, `max_frames` (tope de fotogramas por lectura,
`SCAN_MAX_FRAMES`, por defecto 3).

Esta ruta **siempre** responde 200, aunque el módulo esté apagado: es la que
la consola consulta para saber si mostrar la estación.

### POST `/api/v1/scanning/resolve`

Cruza un identificador ya decodificado contra la base de datos.

**403** si `SCAN_ENABLED=false` (módulo apagado).

Body: `{ "identifier": str, "document_type": "cedula"|"rif"|"certificate"|"unknown", "source": "code2d"|"ocr"|"manual" }`.

Respuesta (`ScanDecision`):

| Campo | Descripción |
|---|---|
| `allow` | Confirmación o negación de acceso |
| `outcome` | Motivo (ver tabla) |
| `identifier` | Valor canónico leído (`J-12345678-4`, `12345678`) |
| `identifier_kind` | `cedula` \| `rif` \| `unknown` |
| `source` | De dónde salió el identificador |
| `confidence` | Confianza de la lectura (`null` si no hubo OCR) |
| `contributor` | `{ id, cedula, rif, name }` o `null` |
| `fiscal_officer` | La cédula pertenece a un funcionario de la SENIAT |
| `readings` | Lecturas crudas del motor de OCR |
| `id_card` | Extracción del anverso de la cédula (solo OCR; `null` si no aplica) |

Outcomes: `registered_contributor`, `unregistered_identifier`, `fiscal_officer`,
`invalid_identifier`, `invalid_check_digit`, `not_found`, `low_confidence`,
`ocr_unavailable`, `image_unreadable`.

Política de acceso:

- El RIF se busca con y sin guiones (`J-12345678-4` ≈ `J123456784`).
- **Código 2D o captura manual**: el identificador es exacto. Si el
  contribuyente no tiene ficha, se permite igual (`unregistered_identifier`)
  porque la garita la crea al registrar el ingreso, igual que hace
  `POST /visits/` con la cédula.
- **OCR**: una lectura óptica sin coincidencia es probablemente una lectura mal
  hecha, así que se **niega** (`unregistered_identifier`). El operador reintenta
  o escribe la cédula a mano.
- Un RIF con dígito verificador inválido se marca `invalid_check_digit`. Si la
  ficha **sí** existe en la base, la base manda y se permite.

### POST `/api/v1/scanning/ocr`

multipart/form-data: `images` (1 a `SCAN_MAX_FRAMES` archivos JPEG/PNG/WEBP,
sniff por magic bytes) **o** el campo legado `image` (un solo archivo). Ambos
pueden combinarse; al menos uno es obligatorio.

**403** si `SCAN_ENABLED=false` (módulo apagado).

El servidor limpia la imagen (escala de grises + umbral de contraste extremo;
para la cédula, preproceso de tarjeta completa con corrección EXIF y CLAHE),
la lee con el motor de OCR restringido a la lista blanca de caracteres fiscales
y cruza el resultado contra la base de datos **en el mismo ciclo**.

Con varios fotogramas (modo cédula del cliente) corre un consenso entre frames:
el mismo número normalizado en ≥2 fotogramas sube la confianza efectiva. Si el
pipeline de tarjeta no encuentra candidatos, se reusa el pipeline de franja
(certificados RIF), así que el endpoint sirve a ambos modos.

Respuesta: la misma `ScanDecision` que `/resolve`, con `source: "ocr"`,
`readings` poblado y, cuando el documento era una cédula, `id_card`:

|| Campo de `id_card` | Descripción |
||---|---|
|| `normalized` | `V12345678` (letra V/E + dígitos, sin separadores) |
|| `formatted` | `V-12.345.678` (para mostrar) |
|| `nationality` | `V` \| `E` \| `null` si el OCR no leyó la letra |
|| `digits` | Solo los dígitos (5-9; `identifier` sigue trayéndolos sueltos) |
|| `warnings` | `["unusual_length"]` fuera del rango típico 6-8 |
|| `candidates` | Candidatos rankeados `{nationality, digits, normalized, formatted, score, engine, warnings}` |
|| `frames_processed` | Fotogramas que decodificaron |
|| `frames_agreed` | Fotogramas que produjeron el mismo `normalized` |

La cédula no tiene dígito verificador público: la validación es formato,
longitud y confirmación del operador en la consola.

Errores: `413` si alguna imagen supera `SCAN_MAX_UPLOAD_BYTES` o hay más de
`SCAN_MAX_FRAMES` fotogramas; `422` si el formato no es JPG/PNG/WEBP.

---

## Dashboard (operador)

### GET `/api/v1/dashboard/advanced`

`target_date` opcional. Payload: `date`, `visitas_en_curso`, `entradas_dia` (hoy/ayer/`porcentaje_cambio`), `personas_dentro` (actual/hora_anterior/`porcentaje_cambio`), `visitas_atendidas` (**conteo de ingresos del día**, no de cierres), `visitas_pendientes` (status `espera`), `ultimas_actividades`.

No existe `GET /dashboard/summary`.

Para ocupación/tiempos de cola usar `GET /visits/metrics`.

---

## WebSocket

### WS `/api/v1/ws/visits`

Token: query `access_token` **o** header `Authorization: Bearer`. Si falta o el rol no es operador: cierra con código **4401**.

**Scope por área (F3.5):** el servidor resuelve el área adscrita del usuario (case-insensitive). Funcionario adscrito → solo recibe eventos cuyo `department` coincide con su área; admin/manager sin adscripción → *overview* (recibe todo). Eventos sin `department` (p. ej. `visit.deleted`) llegan a todos.

Al conectar se envían `connected` y `board.snapshot` (las visitas visibles para ese scope). El servidor manda `heartbeat` cada 25 s para mantener viva la conexión (proxies/túneles). Si `UVICORN_WORKERS`/`WEB_CONCURRENCY` > 1 la app arranca con **aviso**: el broadcast vive en memoria del proceso.

Mismo formato de mensaje: `{ "type": "<evento>", "occurred_at": "<ISO UTC>", "payload": ... }`.

Eventos de flujo nuevo: `visit.created`, `visit.called`, `visit.closed`, `visit.exited`, `visit.updated`, `visit.transitioned` (meta: `from_status`, `to_status`, `department`, `actor_person_id`, `actor_name`, `is_reversal`). También se publican `visit.attended` (legado `/attend`) y `visit.deleted`.

El cliente (`use-visit-live`) hace debounce de 250 ms por refresco y cae a sondeo cada 9 s si el socket no está vivo.

### WS `/api/v1/ws/turns/{area_id}` (**público**, sin JWT)

Canal de solo lectura para la pantalla de turnos del área: la TV no tiene
sesión y el JWT de operador vence a los 30 minutos, por eso este canal no
pide token. Solo transporta payloads sanitizados (ticket, nombre abreviado,
puesto, funcionario) — nunca cédula, RIF ni motivo.

Al conectar envía `{"type": "turn.snapshot", "payload": TurnDisplayPublic}`;
después, `{"type": "turn.called", "payload": TurnCallDisplay}` al llamar o
re-anunciar, y `{"type": "turn.refresh"}` (sin payload: se publica por
*nombre* de área porque los eventos de visitas solo conocen `department`)
cada vez que cambia la cola — la pantalla refetchea `GET /turns/display/{area_id}`.
Códigos de cierre: **4404** si el área no tiene turnos activos,
**4429** si hay demasiadas pantallas conectadas.

### POST `/api/v1/ws/visits/test-notification`

JWT (cualquier usuario autenticado vía `get_current_user`). Solo si `ENVIRONMENT` es `local`/`development`/`dev`; si no, 403. Body: `{ "event_type"?, "payload"? }`.

---

## Flags de config que no hacen lo que el nombre sugiere

- `REQUIRE_AUTH`: no se lee en Depends. JWT sigue activo en rutas protegidas aunque se ponga `false`.
- `LOCAL_STORAGE_PUBLIC_URL`: se usa al **construir** URLs, no implica que FastAPI sirva esos paths.
