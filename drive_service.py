import io
import os
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload, MediaIoBaseDownload

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_PATH = os.path.join(BASE_DIR, "token.json")
CARPETA_RAIZ = "Segundo Cerebro Bot"
MAX_TELEGRAM_UPLOAD_BYTES = 48 * 1024 * 1024  # Límite seguro bajo los 50 MB de Telegram


def obtener_servicio_drive():
    creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(TOKEN_PATH, "w", encoding="utf-8") as token_file:
            token_file.write(creds.to_json())
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def buscar_carpeta_id(service, nombre_carpeta: str, parent_id: str = None):
    query = (
        f"mimeType='application/vnd.google-apps.folder' "
        f"and name='{nombre_carpeta}' and trashed=false"
    )
    if parent_id:
        query += f" and '{parent_id}' in parents"

    resultados = (
        service.files()
        .list(q=query, spaces="drive", fields="files(id, name)")
        .execute()
    )
    archivos = resultados.get("files", [])
    return archivos[0]["id"] if archivos else None


def obtener_o_crear_carpeta(service, nombre_carpeta: str, parent_id: str = None) -> str:
    existente_id = buscar_carpeta_id(service, nombre_carpeta, parent_id)
    if existente_id:
        return existente_id

    metadata = {
        "name": nombre_carpeta,
        "mimeType": "application/vnd.google-apps.folder",
    }
    if parent_id:
        metadata["parents"] = [parent_id]

    carpeta = service.files().create(body=metadata, fields="id").execute()
    return carpeta["id"]


def subir_archivo_memoria(
    contenido_bytes: bytes,
    nombre_archivo: str,
    mime_type: str,
    categoria: str,
    etiquetas: list,
    user_id: int = None,
    user_name: str = "Usuario",
) -> dict:
    service = obtener_servicio_drive()
    carpeta_raiz_id = obtener_o_crear_carpeta(service, CARPETA_RAIZ)
    subcarpeta_id = obtener_o_crear_carpeta(
        service, categoria, parent_id=carpeta_raiz_id
    )

    descripcion = (
        f"Etiquetas: {' '.join(etiquetas)}"
        if etiquetas
        else "Guardado desde Telegram Bot"
    )
    metadata = {
        "name": nombre_archivo,
        "parents": [subcarpeta_id],
        "description": descripcion,
        "appProperties": {
            "uploaded_by_id": str(user_id or ""),
            "uploaded_by_name": (user_name or "Usuario").strip()[:100],
        },
    }

    buffer = io.BytesIO(contenido_bytes)
    media = MediaIoBaseUpload(buffer, mimetype=mime_type, resumable=False)

    archivo = (
        service.files()
        .create(body=metadata, media_body=media, fields="id, name, webViewLink")
        .execute()
    )
    return archivo


def buscar_en_drive(consulta: str, limite: int = 8) -> list:
    service = obtener_servicio_drive()
    carpeta_raiz_id = buscar_carpeta_id(service, CARPETA_RAIZ)
    if not carpeta_raiz_id:
        return []

    subcarpetas_res = (
        service.files()
        .list(
            q=(
                f"mimeType='application/vnd.google-apps.folder' "
                f"and '{carpeta_raiz_id}' in parents and trashed=false"
            ),
            spaces="drive",
            fields="files(id, name)",
        )
        .execute()
    )
    mapa_carpetas = {
        c["id"]: c["name"] for c in subcarpetas_res.get("files", [])
    }
    mapa_carpetas[carpeta_raiz_id] = "Raíz"

    consulta_segura = consulta.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"(name contains '{consulta_segura}' or fullText contains '{consulta_segura}') "
        f"and mimeType != 'application/vnd.google-apps.folder' and trashed=false"
    )

    resultados = (
        service.files()
        .list(
            q=query,
            spaces="drive",
            pageSize=30,
            fields="files(id, name, webViewLink, parents, createdTime)",
        )
        .execute()
    )

    encontrados = []
    for item in resultados.get("files", []):
        padres = item.get("parents", [])
        categoria = next(
            (mapa_carpetas[p] for p in padres if p in mapa_carpetas), None
        )
        if categoria:
            item["categoria"] = categoria
            encontrados.append(item)
            if len(encontrados) >= limite:
                break

    return encontrados


def descargar_archivo_memoria(file_id: str) -> tuple:
    service = obtener_servicio_drive()
    meta = (
        service.files()
        .get(fileId=file_id, fields="id, name, mimeType, size")
        .execute()
    )

    nombre = meta.get("name", "archivo_drive")
    mime_type = meta.get("mimeType", "application/octet-stream")
    tamano = int(meta.get("size", 0) or 0)

    if mime_type.startswith("application/vnd.google-apps."):
        raise ValueError(
            "Es un documento nativo de Google Workspace; ábrelo desde su enlace web."
        )

    if tamano > MAX_TELEGRAM_UPLOAD_BYTES:
        raise ValueError(
            "El archivo supera los 48 MB permitidos para enviarlo por Telegram; ábrelo desde Drive."
        )

    request_media = service.files().get_media(fileId=file_id)
    buffer = io.BytesIO()
    downloader = MediaIoBaseDownload(buffer, request_media)

    done = False
    while not done:
        _, done = downloader.next_chunk()

    buffer.seek(0)
    return buffer.read(), nombre, mime_type


def obtener_estadisticas_drive() -> dict:
    service = obtener_servicio_drive()
    carpeta_raiz_id = buscar_carpeta_id(service, CARPETA_RAIZ)

    stats = {
        "total_archivos": 0,
        "total_bytes": 0,
        "por_categoria": {
            "Estudio": {"cantidad": 0, "bytes": 0},
            "Finanzas": {"cantidad": 0, "bytes": 0},
            "Ideas": {"cantidad": 0, "bytes": 0},
            "Recursos": {"cantidad": 0, "bytes": 0},
        },
        "por_usuario": {},
    }

    if not carpeta_raiz_id:
        return stats

    subcarpetas_res = (
        service.files()
        .list(
            q=(
                f"mimeType='application/vnd.google-apps.folder' "
                f"and '{carpeta_raiz_id}' in parents and trashed=false"
            ),
            spaces="drive",
            fields="files(id, name)",
        )
        .execute()
    )
    mapa_carpetas = {
        c["id"]: c["name"] for c in subcarpetas_res.get("files", [])
    }
    for nombre_cat in mapa_carpetas.values():
        stats["por_categoria"].setdefault(nombre_cat, {"cantidad": 0, "bytes": 0})

    ids_carpetas = [carpeta_raiz_id] + list(mapa_carpetas.keys())
    condicion_padres = " or ".join(f"'{cid}' in parents" for cid in ids_carpetas)
    query = (
        f"({condicion_padres}) "
        f"and mimeType != 'application/vnd.google-apps.folder' and trashed=false"
    )

    page_token = None
    while True:
        res = (
            service.files()
            .list(
                q=query,
                spaces="drive",
                pageSize=100,
                pageToken=page_token,
                fields="nextPageToken, files(id, size, parents, appProperties)",
            )
            .execute()
        )

        for item in res.get("files", []):
            tamano = int(item.get("size", 0) or 0)
            stats["total_archivos"] += 1
            stats["total_bytes"] += tamano

            padres = item.get("parents", [])
            categoria = next(
                (mapa_carpetas[p] for p in padres if p in mapa_carpetas), "General"
            )
            stats["por_categoria"].setdefault(categoria, {"cantidad": 0, "bytes": 0})
            stats["por_categoria"][categoria]["cantidad"] += 1
            stats["por_categoria"][categoria]["bytes"] += tamano

            props = item.get("appProperties") or {}
            autor = props.get("uploaded_by_name") or "Anteriores / Sin registro"
            stats["por_usuario"][autor] = stats["por_usuario"].get(autor, 0) + 1

        page_token = res.get("nextPageToken")
        if not page_token:
            break

    return stats


def enviar_a_papelera_drive(file_id: str) -> str:
    service = obtener_servicio_drive()
    actualizado = (
        service.files()
        .update(fileId=file_id, body={"trashed": True}, fields="id, name")
        .execute()
    )
    return actualizado.get("name", "Archivo")


def vaciar_carpeta_drive(categoria: str = "TODAS") -> int:
    service = obtener_servicio_drive()
    carpeta_raiz_id = buscar_carpeta_id(service, CARPETA_RAIZ)
    if not carpeta_raiz_id:
        return 0

    ids_objetivo = []
    if categoria == "TODAS":
        subcarpetas_res = (
            service.files()
            .list(
                q=(
                    f"mimeType='application/vnd.google-apps.folder' "
                    f"and '{carpeta_raiz_id}' in parents and trashed=false"
                ),
                spaces="drive",
                fields="files(id)",
            )
            .execute()
        )
        ids_objetivo = [carpeta_raiz_id] + [
            c["id"] for c in subcarpetas_res.get("files", [])
        ]
    else:
        sub_id = buscar_carpeta_id(service, categoria, parent_id=carpeta_raiz_id)
        if not sub_id:
            return 0
        ids_objetivo = [sub_id]

    condicion_padres = " or ".join(f"'{cid}' in parents" for cid in ids_objetivo)
    query = (
        f"({condicion_padres}) "
        f"and mimeType != 'application/vnd.google-apps.folder' and trashed=false"
    )

    eliminados = 0
    page_token = None
    while True:
        res = (
            service.files()
            .list(
                q=query,
                spaces="drive",
                pageSize=100,
                pageToken=page_token,
                fields="nextPageToken, files(id)",
            )
            .execute()
        )
        archivos = res.get("files", [])
        for item in archivos:
            service.files().update(
                fileId=item["id"], body={"trashed": True}
            ).execute()
            eliminados += 1

        page_token = res.get("nextPageToken")
        if not page_token:
            break

    return eliminados
