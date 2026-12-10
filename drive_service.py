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
NOMBRE_BITACORA = "Bitácora Segundo Cerebro"
HOJA_REGISTROS = "Registros"
HOJA_RESUMEN = "Resumen"
MAX_TELEGRAM_UPLOAD_BYTES = 48 * 1024 * 1024  # Límite seguro bajo los 50 MB de Telegram


def obtener_credenciales():
    creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(TOKEN_PATH, "w", encoding="utf-8") as token_file:
            token_file.write(creds.to_json())
    return creds


def obtener_servicio_drive():
    return build("drive", "v3", credentials=obtener_credenciales(), cache_discovery=False)


def obtener_servicio_sheets():
    return build("sheets", "v4", credentials=obtener_credenciales(), cache_discovery=False)


def buscar_carpeta_id(service, nombre_carpeta: str, parent_id: str = None):
    nombre_seguro = nombre_carpeta.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"mimeType='application/vnd.google-apps.folder' "
        f"and name='{nombre_seguro}' and trashed=false"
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


def obtener_id_categoria(categoria: str):
    service = obtener_servicio_drive()
    carpeta_raiz_id = buscar_carpeta_id(service, CARPETA_RAIZ)
    if not carpeta_raiz_id:
        return None
    return buscar_carpeta_id(service, categoria, parent_id=carpeta_raiz_id)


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


def asegurar_estructura_bitacora(sheets_service, sheet_id: str) -> None:
    """Garantiza que existan las pestañas 'Registros' y 'Resumen' con sus fórmulas."""
    meta = sheets_service.spreadsheets().get(spreadsheetId=sheet_id).execute()
    hojas = meta.get("sheets", [])
    mapa_hojas = {
        h["properties"]["title"]: h["properties"]["sheetId"] for h in hojas
    }

    requests_batch = []

    if HOJA_REGISTROS not in mapa_hojas and hojas:
        primer_id = hojas[0]["properties"]["sheetId"]
        requests_batch.append(
            {
                "updateSheetProperties": {
                    "properties": {"sheetId": primer_id, "title": HOJA_REGISTROS},
                    "fields": "title",
                }
            }
        )
        mapa_hojas[HOJA_REGISTROS] = primer_id

    creando_resumen = HOJA_RESUMEN not in mapa_hojas
    if creando_resumen:
        requests_batch.append(
            {
                "addSheet": {
                    "properties": {
                        "title": HOJA_RESUMEN,
                        "index": 1,
                        "gridProperties": {"rowCount": 40, "columnCount": 8},
                    }
                }
            }
        )

    if requests_batch:
        resp_batch = (
            sheets_service.spreadsheets()
            .batchUpdate(spreadsheetId=sheet_id, body={"requests": requests_batch})
            .execute()
        )
        for reply in resp_batch.get("replies", []):
            if "addSheet" in reply:
                mapa_hojas[HOJA_RESUMEN] = reply["addSheet"]["properties"]["sheetId"]

    encabezados_reg = [
        [
            "Fecha y Hora",
            "Usuario",
            "ID Usuario",
            "Carpeta / Ruta",
            "Archivo / Tipo",
            "Etiquetas",
            "Enlace Drive",
            "ID Drive",
        ]
    ]
    sheets_service.spreadsheets().values().update(
        spreadsheetId=sheet_id,
        range=f"'{HOJA_REGISTROS}'!A1:H1",
        valueInputOption="USER_ENTERED",
        body={"values": encabezados_reg},
    ).execute()

    if creando_resumen:
        datos_resumen = [
            ["RESUMEN AUTOMÁTICO — SEGUNDO CEREBRO BOT", "", "", "", "", ""],
            [
                "Métricas calculadas dinámicamente desde la pestaña Registros",
                "",
                "",
                "",
                "",
                "",
            ],
            ["", "", "", "", "", ""],
            ["Indicador General", "Valor", "", "", "Top 10 Carpetas / Subcarpetas", "Archivos"],
            [
                "Total de elementos guardados",
                f"=COUNTA({HOJA_REGISTROS}!A2:A)",
                "",
                "",
                f'=IFERROR(QUERY({HOJA_REGISTROS}!D2:D, "SELECT D, COUNT(D) WHERE D IS NOT NULL GROUP BY D ORDER BY COUNT(D) DESC LIMIT 10 LABEL D \'\', COUNT(D) \'\'", 0), "Sin datos")',
                "",
            ],
            [
                "Usuarios activos que aportaron",
                f'=IFERROR(COUNTA(UNIQUE(FILTER({HOJA_REGISTROS}!B2:B, {HOJA_REGISTROS}!B2:B<>""))), 0)',
                "",
                "",
                "",
                "",
            ],
            [
                "Último registro guardado",
                f'=IFERROR(INDEX({HOJA_REGISTROS}!A2:A, COUNTA({HOJA_REGISTROS}!A2:A)), "Sin registros")',
                "",
                "",
                "",
                "",
            ],
            ["", "", "", "", "", ""],
            ["Categoría Principal", "Cantidad", "Participación", "", "", ""],
            ["Estudio", f'=COUNTIF({HOJA_REGISTROS}!D2:D, "Estudio*")', "=IFERROR(B10/$B$5, 0)", "", "", ""],
            ["Finanzas", f'=COUNTIF({HOJA_REGISTROS}!D2:D, "Finanzas*")', "=IFERROR(B11/$B$5, 0)", "", "", ""],
            ["Ideas", f'=COUNTIF({HOJA_REGISTROS}!D2:D, "Ideas*")', "=IFERROR(B12/$B$5, 0)", "", "", ""],
            ["Recursos", f'=COUNTIF({HOJA_REGISTROS}!D2:D, "Recursos*")', "=IFERROR(B13/$B$5, 0)", "", "", ""],
            ["", "", "", "", "", ""],
            ["Aportes por Usuario", "Total", "", "", "", ""],
            [
                f'=IFERROR(QUERY({HOJA_REGISTROS}!B2:B, "SELECT B, COUNT(B) WHERE B IS NOT NULL GROUP BY B ORDER BY COUNT(B) DESC LABEL B \'\', COUNT(B) \'\'", 0), "Sin datos")',
                "",
                "",
                "",
                "",
                "",
            ],
        ]

        sheets_service.spreadsheets().values().update(
            spreadsheetId=sheet_id,
            range=f"'{HOJA_RESUMEN}'!A1:F16",
            valueInputOption="USER_ENTERED",
            body={"values": datos_resumen},
        ).execute()

        resumen_id = mapa_hojas.get(HOJA_RESUMEN)
        if resumen_id is not None:
            color_azul = {"red": 0.16, "green": 0.33, "blue": 0.58}
            color_blanco = {"red": 1.0, "green": 1.0, "blue": 1.0}
            formato_requests = [
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": resumen_id,
                            "startRowIndex": 0,
                            "endRowIndex": 1,
                            "startColumnIndex": 0,
                            "endColumnIndex": 6,
                        },
                        "cell": {
                            "userEnteredFormat": {
                                "textFormat": {"bold": True, "fontSize": 13}
                            }
                        },
                        "fields": "userEnteredFormat.textFormat",
                    }
                },
                *[
                    {
                        "repeatCell": {
                            "range": {
                                "sheetId": resumen_id,
                                "startRowIndex": fila_idx,
                                "endRowIndex": fila_idx + 1,
                                "startColumnIndex": col_ini,
                                "endColumnIndex": col_fin,
                            },
                            "cell": {
                                "userEnteredFormat": {
                                    "backgroundColor": color_azul,
                                    "textFormat": {
                                        "bold": True,
                                        "foregroundColor": color_blanco,
                                    },
                                }
                            },
                            "fields": "userEnteredFormat(backgroundColor,textFormat)",
                        }
                    }
                    for fila_idx, col_ini, col_fin in [
                        (3, 0, 2),
                        (3, 4, 6),
                        (8, 0, 3),
                        (14, 0, 2),
                    ]
                ],
                {
                    "repeatCell": {
                        "range": {
                            "sheetId": resumen_id,
                            "startRowIndex": 9,
                            "endRowIndex": 13,
                            "startColumnIndex": 2,
                            "endColumnIndex": 3,
                        },
                        "cell": {
                            "userEnteredFormat": {
                                "numberFormat": {"type": "PERCENT", "pattern": "0.0%"}
                            }
                        },
                        "fields": "userEnteredFormat.numberFormat",
                    }
                },
                {
                    "autoResizeDimensions": {
                        "dimensions": {
                            "sheetId": resumen_id,
                            "dimension": "COLUMNS",
                            "startIndex": 0,
                            "endIndex": 6,
                        }
                    }
                },
            ]
            sheets_service.spreadsheets().batchUpdate(
                spreadsheetId=sheet_id, body={"requests": formato_requests}
            ).execute()


def obtener_o_crear_bitacora() -> dict:
    """Busca o crea la hoja Bitácora Segundo Cerebro y asegura sus pestañas."""
    drive_service = obtener_servicio_drive()
    carpeta_raiz_id = obtener_o_crear_carpeta(drive_service, CARPETA_RAIZ)

    nombre_seguro = NOMBRE_BITACORA.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"mimeType='application/vnd.google-apps.spreadsheet' "
        f"and name='{nombre_seguro}' and '{carpeta_raiz_id}' in parents and trashed=false"
    )
    res = (
        drive_service.files()
        .list(q=query, spaces="drive", fields="files(id, name, webViewLink)")
        .execute()
    )
    archivos = res.get("files", [])
    if archivos:
        hoja = archivos[0]
        sheet_id = hoja["id"]
        url = hoja.get(
            "webViewLink", f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
        )
    else:
        metadata = {
            "name": NOMBRE_BITACORA,
            "mimeType": "application/vnd.google-apps.spreadsheet",
            "parents": [carpeta_raiz_id],
        }
        creada = (
            drive_service.files()
            .create(body=metadata, fields="id, webViewLink")
            .execute()
        )
        sheet_id = creada["id"]
        url = creada.get(
            "webViewLink", f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit"
        )

    sheets_service = obtener_servicio_sheets()
    asegurar_estructura_bitacora(sheets_service, sheet_id)
    return {"id": sheet_id, "url": url}


def obtener_resumen_bitacora() -> dict:
    """Lee los valores calculados de la pestaña 'Resumen' en Google Sheets."""
    info_sheet = obtener_o_crear_bitacora()
    sheets_service = obtener_servicio_sheets()

    res = (
        sheets_service.spreadsheets()
        .values()
        .get(spreadsheetId=info_sheet["id"], range=f"'{HOJA_RESUMEN}'!A1:F35")
        .execute()
    )
    filas = res.get("values", [])

    def val(r: int, c: int, default: str = "") -> str:
        if r < len(filas) and c < len(filas[r]):
            dato = str(filas[r][c]).strip()
            return dato if dato else default
        return default

    categorias = []
    for r in range(9, 13):
        nombre = val(r, 0)
        if nombre:
            categorias.append(
                {
                    "nombre": nombre,
                    "cantidad": val(r, 1, "0"),
                    "porcentaje": val(r, 2, "0.0%"),
                }
            )

    top_carpetas = []
    for r in range(4, 14):
        ruta = val(r, 4)
        if ruta and ruta != "Sin datos":
            top_carpetas.append({"ruta": ruta, "cantidad": val(r, 5, "0")})

    por_usuario = []
    for r in range(15, len(filas)):
        usuario = val(r, 0)
        if usuario and usuario != "Sin datos":
            por_usuario.append({"usuario": usuario, "cantidad": val(r, 1, "0")})

    return {
        "url": info_sheet["url"],
        "total": val(4, 1, "0"),
        "usuarios_activos": val(5, 1, "0"),
        "ultimo_registro": val(6, 1, "Sin registros"),
        "categorias": categorias,
        "top_carpetas": top_carpetas,
        "por_usuario": por_usuario,
    }


def registrar_en_bitacora(registros: list) -> str:
    """Añade una o varias filas al final de la pestaña Registros."""
    if not registros:
        return ""

    info_sheet = obtener_o_crear_bitacora()
    sheets_service = obtener_servicio_sheets()

    filas = [
        [
            r.get("fecha", ""),
            r.get("usuario", ""),
            str(r.get("user_id", "")),
            r.get("ruta", ""),
            r.get("archivo", ""),
            r.get("etiquetas", ""),
            r.get("enlace", ""),
            r.get("file_id", ""),
        ]
        for r in registros
    ]

    sheets_service.spreadsheets().values().append(
        spreadsheetId=info_sheet["id"],
        range=f"'{HOJA_REGISTROS}'!A:H",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": filas},
    ).execute()

    return info_sheet["url"]


def limpiar_registros_bitacora() -> int:
    """Borra las filas de datos (A2:Z) en 'Registros' conservando encabezados y fórmulas."""
    drive_service = obtener_servicio_drive()
    carpeta_raiz_id = buscar_carpeta_id(drive_service, CARPETA_RAIZ)
    if not carpeta_raiz_id:
        return 0

    nombre_seguro = NOMBRE_BITACORA.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"mimeType='application/vnd.google-apps.spreadsheet' "
        f"and name='{nombre_seguro}' and '{carpeta_raiz_id}' in parents and trashed=false"
    )
    res = (
        drive_service.files()
        .list(q=query, spaces="drive", fields="files(id)")
        .execute()
    )
    archivos = res.get("files", [])
    if not archivos:
        return 0

    sheet_id = archivos[0]["id"]
    sheets_service = obtener_servicio_sheets()
    asegurar_estructura_bitacora(sheets_service, sheet_id)

    existentes = (
        sheets_service.spreadsheets()
        .values()
        .get(spreadsheetId=sheet_id, range=f"'{HOJA_REGISTROS}'!A2:A")
        .execute()
    )
    total_filas = len(existentes.get("values", []))

    sheets_service.spreadsheets().values().clear(
        spreadsheetId=sheet_id,
        range=f"'{HOJA_REGISTROS}'!A2:Z",
        body={},
    ).execute()

    return total_filas


def listar_subcarpetas(categoria: str) -> list:
    service = obtener_servicio_drive()
    carpeta_raiz_id = buscar_carpeta_id(service, CARPETA_RAIZ)
    if not carpeta_raiz_id:
        return []

    cat_id = buscar_carpeta_id(service, categoria, parent_id=carpeta_raiz_id)
    if not cat_id:
        return []

    res = (
        service.files()
        .list(
            q=(
                f"mimeType='application/vnd.google-apps.folder' "
                f"and '{cat_id}' in parents and trashed=false"
            ),
            spaces="drive",
            orderBy="name",
            pageSize=25,
            fields="files(id, name)",
        )
        .execute()
    )
    return res.get("files", [])


def listar_archivos_en_carpeta(folder_id: str, limite: int = 12) -> list:
    service = obtener_servicio_drive()
    res = (
        service.files()
        .list(
            q=(
                f"'{folder_id}' in parents "
                f"and mimeType != 'application/vnd.google-apps.folder' and trashed=false"
            ),
            spaces="drive",
            orderBy="createdTime desc",
            pageSize=limite,
            fields="files(id, name, webViewLink, size)",
        )
        .execute()
    )
    return res.get("files", [])


def obtener_ruta_carpeta_por_id(folder_id: str) -> str:
    service = obtener_servicio_drive()
    meta = (
        service.files()
        .get(fileId=folder_id, fields="id, name, parents")
        .execute()
    )
    nombre_actual = meta.get("name", "Carpeta")
    padres = meta.get("parents", [])
    if not padres:
        return nombre_actual

    padre_meta = (
        service.files()
        .get(fileId=padres[0], fields="id, name")
        .execute()
    )
    nombre_padre = padre_meta.get("name", "")
    if nombre_padre and nombre_padre != CARPETA_RAIZ:
        return f"{nombre_padre} / {nombre_actual}"
    return nombre_actual


def obtener_mapa_todas_carpetas(service, carpeta_raiz_id: str) -> dict:
    """Devuelve {id_carpeta: 'Estudio'} y {id_subcarpeta: 'Estudio / Redes'}."""
    mapa_rutas = {carpeta_raiz_id: "Raíz"}
    cats_res = (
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
    categorias = cats_res.get("files", [])
    for cat in categorias:
        cat_id = cat["id"]
        cat_nombre = cat["name"]
        mapa_rutas[cat_id] = cat_nombre

        subs_res = (
            service.files()
            .list(
                q=(
                    f"mimeType='application/vnd.google-apps.folder' "
                    f"and '{cat_id}' in parents and trashed=false"
                ),
                spaces="drive",
                fields="files(id, name)",
            )
            .execute()
        )
        for sub in subs_res.get("files", []):
            mapa_rutas[sub["id"]] = f"{cat_nombre} / {sub['name']}"

    return mapa_rutas


def subir_archivo_memoria(
    contenido_bytes: bytes,
    nombre_archivo: str,
    mime_type: str,
    categoria: str,
    etiquetas: list,
    user_id: int = None,
    user_name: str = "Usuario",
    subcarpeta: str = None,
    folder_id: str = None,
) -> dict:
    service = obtener_servicio_drive()

    if folder_id:
        destino_id = folder_id
    else:
        carpeta_raiz_id = obtener_o_crear_carpeta(service, CARPETA_RAIZ)
        cat_id = obtener_o_crear_carpeta(
            service, categoria, parent_id=carpeta_raiz_id
        )
        if subcarpeta:
            destino_id = obtener_o_crear_carpeta(
                service, subcarpeta, parent_id=cat_id
            )
        else:
            destino_id = cat_id

    descripcion = (
        f"Etiquetas: {' '.join(etiquetas)}"
        if etiquetas
        else "Guardado desde Telegram Bot"
    )
    metadata = {
        "name": nombre_archivo,
        "parents": [destino_id],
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

    mapa_rutas = obtener_mapa_todas_carpetas(service, carpeta_raiz_id)

    consulta_segura = consulta.replace("\\", "\\\\").replace("'", "\\'")
    query = (
        f"(name contains '{consulta_segura}' or fullText contains '{consulta_segura}') "
        f"and mimeType != 'application/vnd.google-apps.folder' "
        f"and mimeType != 'application/vnd.google-apps.spreadsheet' and trashed=false"
    )

    resultados = (
        service.files()
        .list(
            q=query,
            spaces="drive",
            pageSize=40,
            fields="files(id, name, webViewLink, parents, createdTime)",
        )
        .execute()
    )

    encontrados = []
    for item in resultados.get("files", []):
        padres = item.get("parents", [])
        ruta = next((mapa_rutas[p] for p in padres if p in mapa_rutas), None)
        if ruta:
            item["categoria"] = ruta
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

    mapa_rutas = obtener_mapa_todas_carpetas(service, carpeta_raiz_id)
    ids_carpetas = list(mapa_rutas.keys())
    condicion_padres = " or ".join(f"'{cid}' in parents" for cid in ids_carpetas)
    query = (
        f"({condicion_padres}) "
        f"and mimeType != 'application/vnd.google-apps.folder' "
        f"and mimeType != 'application/vnd.google-apps.spreadsheet' and trashed=false"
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
            ruta_completa = next(
                (mapa_rutas[p] for p in padres if p in mapa_rutas), "General"
            )
            cat_principal = ruta_completa.split(" / ")[0]
            stats["por_categoria"].setdefault(
                cat_principal, {"cantidad": 0, "bytes": 0}
            )
            stats["por_categoria"][cat_principal]["cantidad"] += 1
            stats["por_categoria"][cat_principal]["bytes"] += tamano

            props = item.get("appProperties") or {}
            autor = props.get("uploaded_by_name") or "Anteriores / Sin registro"
            stats["por_usuario"][autor] = stats["por_usuario"].get(autor, 0) + 1

        page_token = res.get("nextPageToken")
        if not page_token:
            break

    return stats


def enviar_a_papelera_drive(file_id: str) -> str:
    """Envía un archivo o una subcarpeta completa a la Papelera de Google Drive."""
    service = obtener_servicio_drive()
    actualizado = (
        service.files()
        .update(fileId=file_id, body={"trashed": True}, fields="id, name")
        .execute()
    )
    return actualizado.get("name", "Elemento")


def vaciar_carpeta_drive(categoria: str = "TODAS") -> int:
    service = obtener_servicio_drive()
    carpeta_raiz_id = buscar_carpeta_id(service, CARPETA_RAIZ)
    if not carpeta_raiz_id:
        return 0

    mapa_rutas = obtener_mapa_todas_carpetas(service, carpeta_raiz_id)
    if categoria == "TODAS":
        ids_objetivo = list(mapa_rutas.keys())
    else:
        ids_objetivo = [
            cid
            for cid, ruta in mapa_rutas.items()
            if ruta == categoria or ruta.startswith(f"{categoria} / ")
        ]

    if not ids_objetivo:
        return 0

    condicion_padres = " or ".join(f"'{cid}' in parents" for cid in ids_objetivo)
    query = (
        f"({condicion_padres}) "
        f"and mimeType != 'application/vnd.google-apps.folder' "
        f"and mimeType != 'application/vnd.google-apps.spreadsheet' and trashed=false"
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
