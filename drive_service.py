dimport io
import os
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_PATH = os.path.join(BASE_DIR, "token.json")
CREDS_PATH = os.path.join(BASE_DIR, "credentials.json")


def obtener_servicio_drive():
    creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(TOKEN_PATH, "w", encoding="utf-8") as token_file:
            token_file.write(creds.to_json())
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def obtener_o_crear_carpeta(service, nombre_carpeta: str, parent_id: str = None) -> str:
    query = (
        f"mimeType='application/vnd.google-apps.folder' "
        f"and name='{nombre_carpeta}' and trashed=false"
    )
    if parent_id:
        query += f" and '{parent_id}' in parents"

    resultados = service.files().list(q=query, spaces="drive", fields="files(id, name)").execute()
    archivos = resultados.get("files", [])
    if archivos:
        return archivos[0]["id"]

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
) -> dict:
    service = obtener_servicio_drive()
    carpeta_raiz_id = obtener_o_crear_carpeta(service, "Segundo Cerebro Bot")
    subcarpeta_id = obtener_o_crear_carpeta(service, categoria, parent_id=carpeta_raiz_id)

    descripcion = (
        f"Etiquetas: {' '.join(etiquetas)}" if etiquetas else "Guardado desde Telegram Bot"
    )
    metadata = {
        "name": nombre_archivo,
        "parents": [subcarpeta_id],
        "description": descripcion,
    }

    buffer = io.BytesIO(contenido_bytes)
    media = MediaIoBaseUpload(buffer, mimetype=mime_type, resumable=False)

    archivo = (
        service.files()
        .create(body=metadata, media_body=media, fields="id, name, webViewLink")
        .execute()
    )
    return archivo