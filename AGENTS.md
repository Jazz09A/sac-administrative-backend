# Contexto IA — API administrativa SENIAT

**Última mod:** 2026-10-30 | Stack de producción: FastAPI + Postgres + storage local. UI de producto: `sac-access-control/` (Next), no el prototipo `app/`.

## Reglas

- **uv only**: `uv add/rm/sync`.
- Entrypoint: `main.py` (`uv run uvicorn main:app --reload`). No existe `src/main.py`.
- Schema: `init_db()` hace `create_all`. **No ALTER.** `alembic/` está gitignored: no asumir migraciones versionadas en git.
- Storage default: `STORAGE_PROVIDER=local`. No reintroducir S3/Supabase como requisito.
- JWT siempre en routers con `require_operator` / `require_admin`. `REQUIRE_AUTH` en config no se lee en Depends.
- Taquilla nueva: `/call` + `/intake` + `/close`. Close exige nombre y motivo. No usar `/attend`.
- Alta de visita: contribuyente por **cédula**. `rif`/`name`/`reason` nullable; unique RIF permite NULL. `create_all` no ALTER.
- Tests: `uv run pytest`. No instalar deps ni commit sin pedido explícito.
- `sac-administrative-backend.env` contiene credenciales reales: está gitignored, nunca versionarlo.

## Módulos actuales

- `main.py`: FastAPI, CORS, `GET /health`, `include_router(..., prefix=/api/v1)`
- `src/api/v1/`: auth, users, contributors, fiscals, visits, biometrics, scanning, dashboard, ws, files
- `src/services/`: visit, photo, biometrics (LBPH), scanning (OCR + resolución fiscal)
- `src/infrastructure/storage/local_repository.py`: bloquea `..` y paths absolutos
- `src/models/`: contributor (`cedula` unique nullable), visit (ticket/called/closed/exit), face_templates

Contrato: `docs/api_documentation.md`. Arquitectura: `docs/architecture.md`.

## Escaneo de documentos (`/api/v1/scanning`)

**Es una forma más de ingreso en garita.** No reemplaza la biometría facial ni la cédula manual.

**Feature flag: `SCAN_ENABLED` (default `false`).** Con `false`:
- `GET /scanning/capabilities` sigue respondiendo 200 (no filtra nada) pero con `enabled: false`.
- `POST /scanning/resolve` y `POST /scanning/ocr` responden **403**.
- El frontend consulta `capabilities` y esconde la estación (`/gate/scan` queda inaccesible y desaparece del menú).

El flag vive **solo en el backend**: se enciende o apaga sin recompilar el frontend. La consola es fail-closed: si la consulta falla, la estación se considera apagada.

- `src/services/scanning/identifiers.py` — normalización de cédula (6-8 dígitos) y RIF (`X-########-#`, verificador módulo 11 SENIAT). El regex de RIF loose y el de cédula loose **no** deben solaparse: los 8 dígitos de un RIF también encajan como cédula.
- `src/services/scanning/preprocessing.py` — grises + **dos** umbrales extremos (adaptativo y Otsu). Se devuelven las dos variantes y el motor prueba ambas.
- `src/services/scanning/ocr/` — `tesseract` (binario del sistema por `subprocess`, sin deps de Python) y `builtin` (respaldo con OpenCV + plantillas).
- `src/services/scanning/service.py` — política de acceso. **Código 2D/manual sin ficha → permite** (la garita crea la ficha). **OCR sin coincidencia → deniega** (fail closed). La BD manda si la ficha existe.

Reglas que no se deben romper:

- El código 2D se decodifica **en el navegador**. Al servidor solo llega el texto del identificador, nunca la imagen del código.
- El cliente envía **una sola imagen estática** recortada a la guía. Nunca video ni múltiples fotogramas.
- La validación es atómica: extraer y cruzar contra la BD en el mismo ciclo.

Dependencia del host para OCR (Fedora/RHEL):

```bash
dnf install -y tesseract tesseract-langpack-spa tesseract-langpack-eng
```

Sin ese paquete el módulo sigue funcionando con el motor interno (`builtin`), con menor precisión. `SCAN_OCR_ENGINE=auto` (default) elige Tesseract si el binario existe.

Vars: `SCAN_ENABLED`, `SCAN_OCR_ENGINE`, `SCAN_OCR_TESSERACT_CMD`, `SCAN_OCR_TESSDATA_DIR`, `SCAN_OCR_LANG`, `SCAN_OCR_WHITELIST`, `SCAN_OCR_PSM`, `SCAN_MIN_CONFIDENCE`, `SCAN_MAX_UPLOAD_BYTES` (ver `.env.example`).
