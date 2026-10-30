"""
API Files: sirve los archivos del storage local (fotos de visitas y bienes).

Decisión de seguridad: la ruta NO exige JWT a propósito. El frontend consume
las fotos con `<img src=...>` (ver `services/assets.ts::assetPhotoUrl` y
`components/visits/visit-photo.tsx`): una petición de `<img>` no puede
enviar un header `Authorization: Bearer`, así que exigir token rompería la
visualización de todas las fotos. El control de acceso queda en la
opacidad de la object key (uuid4 + uuid de visita), que funciona como URL
capability, y en el despliegue on-premise LAN.

La proteccion anti-path-traversal se delega en `LocalFileStorageRepository._resolve_key`,
la misma que usa la subida: una clave con ".." o absoluta se rechaza con 400
y nunca se lee fuera de LOCAL_STORAGE_PATH.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import Response

from src.core.config import Settings, get_settings
from src.infrastructure.storage.local_repository import LocalFileStorageRepository
from src.infrastructure.storage.storage_factory import create_file_storage_repository

router = APIRouter()
SettingsDep = Annotated[Settings, Depends(get_settings)]


def _local_repository(settings: Settings) -> LocalFileStorageRepository:
    """Repositorio de disco local; con s3/supabase los archivos los sirve el provider."""
    repository = create_file_storage_repository(settings)
    if not isinstance(repository, LocalFileStorageRepository):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Archivo no encontrado",
        )
    return repository


@router.get("/{key:path}", summary="Descarga un archivo del storage local")
async def get_file(
    key: str,
    settings: SettingsDep,
) -> Response:
    """Devuelve el archivo almacenado en LOCAL_STORAGE_PATH para la clave dada."""
    repository = _local_repository(settings)
    try:
        data, content_type = await repository.read(key)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Clave de archivo invalida",
        ) from exc
    except FileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Archivo no encontrado",
        ) from exc

    return Response(
        content=data,
        media_type=content_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
