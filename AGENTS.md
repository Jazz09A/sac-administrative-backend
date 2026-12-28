# Contexto IA — API administrativa SENIAT

**Última mod:** 2026-10-30 | Stack de producción: FastAPI + Postgres + storage local. UI de producto: `sac-access-control/` (Next), no el prototipo `app/`.

## Reglas

- **uv only**: `uv add/rm/sync`.
- Entrypoint: `main.py` (`uv run uvicorn main:app --reload`). No existe `src/main.py`.
- Schema: migraciones versionadas con Alembic (`alembic/versions/`). Al arrancar, `init_db()` corre `upgrade head`; si la BD ya tenía tablas sin `alembic_version`, la marca con `stamp 0001_initial` antes de migrar. Nueva migración: `uv run alembic revision --autogenerate -m "descripción"` (revisar el script generado) y actualizar `src/models/` en el mismo cambio. No usar `create_all` en runtime.
- Storage default: `STORAGE_PROVIDER=local`. No reintroducir S3/Supabase como requisito.
- JWT siempre en routers con `require_operator` / `require_admin`. `REQUIRE_AUTH` en config no se lee en Depends.
- Taquilla nueva: `/call` + `/intake` + `/close`. Close exige nombre y motivo. No usar `/attend`.
- Alta de visita: contribuyente por **cédula**. `rif`/`name`/`reason` nullable; unique RIF permite NULL. `create_all` no ALTER.
- Tests: `uv run pytest` (coverage mínimo 80%). No instalar deps ni commit sin pedido explícito.
- Auth: login con rate limit en memoria (429 + `Retry-After` tras 5 fallos/min por IP+usuario), refresh token guardado como SHA-256, `get_current_user` revalida `is_active`/rol contra BD en cada request. `POST /auth/logout` revoca refresh token; `POST /auth/change-password` cambia la clave y revoca refresh token. Claim `must_change_password` si la clave es demo (`DemoSac123!`, etc.).
- MySQL es opcional (`MYSQL_DATABASE_URL`): el engine es perezoso; `/fiscals/sync` responde 503 si no está configurado.
- Backups: `uv run python scripts/backup.py` (pg_dump + zip de storage, retención con `--keep`). Limpieza: `uv run python scripts/cleanup_old_data.py` (dry-run por defecto; `--apply` para borrar).
- `sac-administrative-backend.env` contiene credenciales reales: está gitignored, nunca versionarlo.

## Módulos actuales

- `main.py`: FastAPI, CORS, `GET /health` (liveness), `GET /health/ready` (Postgres `SELECT 1`, 503 si falla), middleware de barra final tolerante, docs (`/docs`, `/redoc`, `/openapi.json`) solo con `ENVIRONMENT=local`, `include_router(..., prefix=/api/v1)`
- `src/api/v1/`: auth, users, contributors, fiscals, visits, biometrics, scanning, dashboard, turns, ws, files
- `src/services/`: visit, photo, biometrics (LBPH), scanning (OCR + resolución fiscal), turn
- `src/infrastructure/storage/local_repository.py`: bloquea `..` y paths absolutos
- `src/models/`: contributor (`cedula` unique nullable), visit (ticket/called/closed/exit), face_templates, turn (`AreaTurnConfig`, `TurnStation`, `TurnCall`)

Contrato: `docs/api_documentation.md`. Arquitectura: `docs/architecture.md`.

## Sistema de turnos (`/api/v1/turns`)

Opt-in por área (`AreaTurnConfig.enabled`); el admin crea **puestos** (`TurnStation`) con funcionario fijo — asignar funcionario también lo **adscribe al área** en `user_areas` (la cola depende de la adscripción).

- **Acceso por QR (página pública `/turno/{token}` en el teléfono):** `POST /turns/visits/{id}/access` (operador, get-or-create) emite el token que la taquilla imprime/muestra como QR tras registrar el ingreso; `GET /turns/public/{token}` (sin JWT) devuelve el estado personal (`waiting|in_service|finished` + posición en la cola). La tabla `visit_turn_access` (nueva, `create_all`) guarda el token; **`PATCH /visits/{id}/exit` lo revoca** → `410 released` (el número no se reutiliza) y un enlace de otro día responde `410 expired` (el orden diario ya lo da `ticket_no`). El teléfono se suscribe al WS público de su área (`/ws/turns/{area_id}`) y refetchea su snapshot.

- `POST /turns/next` = botón "Siguiente": cierra la `en_atencion` del funcionario y llama a la primera `espera` del área. `422` con código `intake_required` si falta nombre/motivo (la UI pide el intake y reintenta). `POST /turns/recall` re-anuncia sin avanzar.
- Pantalla pública **sin JWT**: `GET /turns/display/{area_id}` + `WS /ws/turns/{area_id}` (la TV no tiene sesión; el JWT de operador vence a los 30 min). Payload sanitizado: ticket, nombre abreviado ("Juan P."), puesto — nunca cédula/RIF/motivo.
- `turn.refresh` se publica por **nombre** de área (los eventos de visitas solo conocen `department`); la pantalla refetchea su snapshot. El drag del kanban **no** anuncia en la TV — solo "Siguiente"/"Repetir".

## Escaneo de documentos (`/api/v1/scanning`)

**Es una forma más de ingreso en garita.** No reemplaza la biometría facial ni la cédula manual.

**Feature flag: `SCAN_ENABLED` (default `false`).** Con `false`:
- `GET /scanning/capabilities` sigue respondiendo 200 (no filtra nada) pero con `enabled: false`.
- `POST /scanning/resolve` y `POST /scanning/ocr` responden **403**.
- El frontend consulta `capabilities` y esconde la estación (`/gate/scan` queda inaccesible y desaparece del menú).

El flag vive **solo en el backend**: se enciende o apaga sin recompilar el frontend. La consola es fail-closed: si la consulta falla, la estación se considera apagada.

- `src/services/scanning/identifiers.py` — normalización de cédula (6-8 dígitos) y RIF (`X-########-#`, verificador módulo 11 SENIAT). El regex de RIF loose y el de cédula loose **no** deben solaparse: los 8 dígitos de un RIF también encajan como cédula.
- `src/services/scanning/venezuela.py` — extractor del número de cédula del **anverso** por anclas (REPUBLICA BOLIVARIANA…, CEDULA DE IDENTIDAD, SAIME) sobre palabras con posición. Normaliza a `V12345678`/`V-12.345.678` (5-9 dígitos, `warnings=["unusual_length"]` fuera de 6-8). **La cédula no tiene dígito verificador público ni MRZ**: no inventar checksums ni lectura de reverso.
- `src/services/scanning/preprocessing.py` — pipeline de franja (grises + **dos** umbrales extremos: adaptativo y Otsu) y `prepare_card_for_ocr` para tarjeta completa (EXIF vía Pillow, CLAHE, reescalado a ~1600 px).
- `src/services/scanning/ocr/` — `rapidocr` (ONNX, palabras con caja), `tesseract` (binario del sistema por `subprocess`, TSV con cajas vía `read_words`) y `builtin` (respaldo con OpenCV + plantillas, sin cajas). Orden de `auto`: rapidocr → tesseract → builtin.
- `src/services/scanning/service.py` — política de acceso. **Código 2D/manual sin ficha → permite** (la garita crea la ficha). **OCR sin coincidencia → deniega** (fail closed). La BD manda si la ficha existe. `read_images` corre la ráfaga multi-frame con consenso y cae al pipeline de franja para certificados RIF; el bloque OCR va por `run_in_threadpool`.

Reglas que no se deben romper:

- El código 2D se decodifica **en el navegador**. Al servidor solo llega el texto del identificador, nunca la imagen del código.
- El cliente envía **fotogramas estáticos** recortados a la guía: 1 en modo franja/documento, una ráfaga de hasta `SCAN_MAX_FRAMES` (3) en modo cédula. Nunca video.
- La validación es atómica: extraer y cruzar contra la BD en el mismo ciclo. La consola **siempre muestra la lectura para confirmación** antes de continuar.
- **opencv**: `rapidocr-onnxruntime` declara `opencv-python`, que pisaría `opencv-contrib-python-headless` y rompería `cv2.face` (biometría LBPH). Hay un override con marker imposible en `pyproject.toml [tool.uv]` que excluye `opencv-python` del grafo — no quitarlo.

Dependencia del host para OCR (Fedora/RHEL):

```bash
dnf install -y tesseract tesseract-langpack-spa tesseract-langpack-eng
```

Sin ese paquete el módulo sigue funcionando con RapidOCR (modelos ONNX en el paquete, sin deps de sistema) y el motor interno (`builtin`), con menor precisión en este último. `SCAN_OCR_ENGINE=auto` (default) elige el mejor disponible. El modelo se precarga en el lifespan cuando `SCAN_ENABLED`.

Vars: `SCAN_ENABLED`, `SCAN_OCR_ENGINE`, `SCAN_OCR_MODEL_DIR`, `SCAN_OCR_TESSERACT_CMD`, `SCAN_OCR_TESSDATA_DIR`, `SCAN_OCR_LANG`, `SCAN_OCR_WHITELIST`, `SCAN_OCR_PSM`, `SCAN_MIN_CONFIDENCE`, `SCAN_MAX_UPLOAD_BYTES`, `SCAN_MAX_FRAMES` (ver `.env.example`).
