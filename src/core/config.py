"""
Configuración app-wide con Pydantic Settings.
Última mod: 2026-04-17 09:01 | Changes: DATABASE_URL, SECRET_KEY, Postgres async.
"""
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Claves que aparecen en documentación, seeds o ejemplos. Si alguna llega a un
# despliegue real, el arranque falla en vez de aceptar credenciales públicas.
DEFAULT_INSECURE_AUTH_PASSWORDS = frozenset(
    {
        "demosac123!",
        "cambiar-en-produccion",
        "changeme",
        "admin",
        "password",
        "12345678",
    }
)

#: Contraseña por defecto de los usuarios demo del seed. Si un usuario inicia
#: sesión con una clave de esta lista, el frontend le pide cambiarla.
DEMO_SEED_PASSWORD = "DemoSac123!"


def is_insecure_password(password: str | None) -> bool:
    """True si la contraseña es un valor demo/ejemplo conocido."""
    if not password:
        return False
    return password.strip().lower() in DEFAULT_INSECURE_AUTH_PASSWORDS


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_ignore_empty=True, extra="ignore"
    )

    # Environment
    ENVIRONMENT: str = "production"

    @property
    def is_local(self) -> bool:
        return self.ENVIRONMENT.lower() in ("local", "development", "dev")

    # Database (from .env)
    DATABASE_URL: str
    DB_PRODUCTION_URL: str | None = None
    # MySQL es opcional: solo hace falta para sincronizar fiscales.
    # Si no está configurado, /fiscals/sync responde 503 con un mensaje claro.
    MYSQL_DATABASE_URL: str | None = None
    MYSQL_REQUIRE_SSL: bool = True
    FISCAL_SYNC_BATCH_SIZE: int = 500
    
    # Security
    SECRET_KEY: str 
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    # Rate limit de intentos fallidos de login (en memoria, por IP + usuario).
    LOGIN_MAX_ATTEMPTS: int = 5
    LOGIN_RATE_WINDOW_SECONDS: int = 60
    
    # App
    PROJECT_NAME: str = "Sistema Contribuyentes MVP"
    VERSION: str = "0.1.0"
    API_V1_STR: str = "/api/v1"
    
    # Auth MVP (login operador)
    AUTH_PERSON_ID: str 
    AUTH_PASSWORD: str 
    ADMIN_EMAIL: str 

    # JWT obligatorio en la API (login y health quedan públicos).
    REQUIRE_AUTH: bool = True

    # Storage: on-premise default is local disk. s3/supabase remain optional.
    STORAGE_PROVIDER: str = "local"  # "local" | "s3" | "supabase"
    LOCAL_STORAGE_PATH: str = "data/storage"
    LOCAL_STORAGE_PUBLIC_URL: str = "/api/v1/files"
    URL_BUCKET_S3: str = ""
    ACCESS_KEY_S3: str = ""
    TOKEN_VALUE_S3: str = ""
    SECRET_ACCESS_KEY_S3: str = ""
    BUCKET_NAME_S3: str = ""
    S3_REGION: str = "auto"
    # Base pública para construir URLs: custom domain o *.r2.dev
    # URL final = R2_PUBLIC_BASE_URL + "/" + object_key
    R2_PUBLIC_BASE_URL: str = ""

    # Supabase storage
    SUPABASE_URL: str = ""
    SUPABASE_KEY: str = ""
    BUCKET_NAME_SUPABASE: str = ""

    # CORS - se guarda como string crudo, se parsea en main.py
    ALLOWED_ORIGINS: str = ""

    # Módulo de escaneo de documentos (garita) — on-premise, sin servicios externos.
    # Feature flag: con SCAN_ENABLED=false el módulo entero queda apagado
    # (las rutas de lectura responden 403 y la consola oculta la estación).
    SCAN_ENABLED: bool = False
    # SCAN_OCR_ENGINE: auto | rapidocr | tesseract | builtin | off
    SCAN_OCR_ENGINE: str = "auto"
    # Directorio opcional con modelos ONNX externos para RapidOCR
    # (det/cls/rec). Vacío = usar los modelos empaquetados.
    SCAN_OCR_MODEL_DIR: str = ""
    # Ruta absoluta al binario tesseract. Vacío = buscar en PATH.
    SCAN_OCR_TESSERACT_CMD: str = ""
    SCAN_OCR_LANG: str = "spa+eng"
    # Lista blanca del motor OCR: solo caracteres de identificadores fiscales.
    SCAN_OCR_WHITELIST: str = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
    # Page segmentation modes de tesseract, en orden de preferencia.
    SCAN_OCR_PSM: str = "6,11"
    # Confianza mínima (0..1) para dar por válida una lectura OCR.
    # El filtro real de acceso es el cruce contra la base de datos: este valor
    # solo descarta lecturas que ni siquiera vale la pena mostrar.
    SCAN_MIN_CONFIDENCE: float = 0.35
    # Tope de bytes para la imagen recortada que envía el cliente.
    SCAN_MAX_UPLOAD_BYTES: int = 262144
    # Máximo de fotogramas por lectura en /scanning/ocr (ráfaga del cliente).
    SCAN_MAX_FRAMES: int = 3

    @model_validator(mode="after")
    def validate_storage_settings(self) -> "Settings":
        provider = self.STORAGE_PROVIDER.strip().lower()

        if provider not in {"local", "s3", "supabase"}:
            raise ValueError("STORAGE_PROVIDER debe ser 'local', 's3' o 'supabase'")

        if provider == "local" and not self.LOCAL_STORAGE_PATH.strip():
            raise ValueError("LOCAL_STORAGE_PATH es obligatorio para STORAGE_PROVIDER=local")

        if provider == "supabase":
            supabase_url = self.SUPABASE_URL.strip().rstrip("/")
            if not supabase_url:
                raise ValueError("SUPABASE_URL es obligatorio para STORAGE_PROVIDER=supabase")
            if ".storage.supabase.co" in supabase_url or "/storage/v1" in supabase_url:
                raise ValueError(
                    "SUPABASE_URL invalido: use la URL del proyecto "
                    "(https://<project-ref>.supabase.co), no el endpoint S3/Storage."
                )

            if not self.SUPABASE_KEY.strip():
                raise ValueError("SUPABASE_KEY es obligatorio para STORAGE_PROVIDER=supabase")
            if not self.BUCKET_NAME_SUPABASE.strip():
                raise ValueError("BUCKET_NAME_SUPABASE es obligatorio para STORAGE_PROVIDER=supabase")

        return self

    @model_validator(mode="after")
    def validate_auth_password(self) -> "Settings":
        """Fail-closed: no permitir claves demo en entornos reales."""
        if self.is_local:
            return self

        normalized = self.AUTH_PASSWORD.strip().lower()
        if normalized in DEFAULT_INSECURE_AUTH_PASSWORDS:
            raise ValueError(
                "AUTH_PASSWORD usa un valor por defecto conocido (demo/ejemplo). "
                "Cámbialo antes de desplegar en un entorno real."
            )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()