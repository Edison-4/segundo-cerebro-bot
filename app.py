import fcntl
import hashlib
import hmac
import html
import io
import json
import os
import re
import subprocess
import time
from datetime import datetime
import telebot
from telebot import apihelper
from telebot.types import (
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    Update,
    ForceReply,
)
from flask import Flask, request, abort
from drive_service import (
    subir_archivo_memoria,
    buscar_en_drive,
    descargar_archivo_memoria,
    obtener_estadisticas_drive,
    enviar_a_papelera_drive,
    vaciar_carpeta_drive,
    listar_subcarpetas,
    listar_archivos_en_carpeta,
    obtener_ruta_carpeta_por_id,
    obtener_id_categoria,
    obtener_o_crear_bitacora,
    obtener_resumen_bitacora,
    registrar_en_bitacora,
    limpiar_registros_bitacora,
)

TOKEN = os.environ.get("BOT_TOKEN")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "ruta_secreta_cerebro_2026")
ACCESS_KEY = os.environ.get("ACCESS_KEY", "cerebro2026")
ADMIN_ID = os.environ.get("ADMIN_ID", "").strip()
GITHUB_SECRET = os.environ.get("GITHUB_SECRET", "").strip()
MAX_FILE_BYTES = 20 * 1024 * 1024  # Límite de 20 MB de la API de bots de Telegram

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
AUTH_FILE = os.path.join(BASE_DIR, "authorized_users.json")
WSGI_PATH = "/var/www/gregory4_pythonanywhere_com_wsgi.py"
ERROR_LOG_PATH = "/var/log/gregory4.pythonanywhere.com.error.log"
MEDIA_GROUPS_FILE = "/tmp/segundo_cerebro_media_groups.json"
PENDING_SUB_FILE = "/tmp/segundo_cerebro_pending_sub.json"

PROMPT_BUSQUEDA = (
    "🔎 Escribe la palabra clave o #etiqueta que deseas buscar en Google Drive "
    "(o escribe <b>cancelar</b>):"
)

# Evita conexiones HTTP obsoletas en el proxy de PythonAnywhere
apihelper.SESSION_TIME_TO_LIVE = 300
# threaded=False es obligatorio en PythonAnywhere para evitar conflictos en WSGI
bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)


def esc(texto) -> str:
    return html.escape(str(texto or ""))


def responder_callback(
    call_id: str, text: str = None, show_alert: bool = False
) -> None:
    """Responde al toque del botón ignorando timeouts si el servidor estaba en reposo."""
    try:
        bot.answer_callback_query(call_id, text=text, show_alert=show_alert)
    except Exception:
        pass


def formatear_tamano(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def es_admin(user_id: int) -> bool:
    return bool(ADMIN_ID) and str(user_id) == ADMIN_ID


def cargar_autorizados() -> dict:
    if not os.path.exists(AUTH_FILE):
        return {}
    try:
        with open(AUTH_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return {}


def guardar_autorizado(user) -> None:
    autorizados = cargar_autorizados()
    autorizados[str(user.id)] = {
        "nombre": (user.first_name or "Usuario").strip(),
        "username": (user.username or "").strip(),
        "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with open(AUTH_FILE, "w", encoding="utf-8") as f:
        json.dump(autorizados, f, indent=2, ensure_ascii=False)


def eliminar_autorizado(user_id_str: str) -> bool:
    autorizados = cargar_autorizados()
    if user_id_str in autorizados:
        del autorizados[user_id_str]
        with open(AUTH_FILE, "w", encoding="utf-8") as f:
            json.dump(autorizados, f, indent=2, ensure_ascii=False)
        return True
    return False


def esta_autorizado(user_id: int) -> bool:
    return es_admin(user_id) or (str(user_id) in cargar_autorizados())


def extraer_etiquetas(texto: str) -> list:
    if not texto:
        return []
    return re.findall(r"#\w+", texto)


def formatear_tags(etiquetas: list, prefijo_salto: bool = True) -> str:
    if not etiquetas:
        return "" if prefijo_salto else "Sin etiquetas"
    unidas = " ".join(f"<code>{esc(t)}</code>" for t in etiquetas)
    return f"\nEtiquetas: {unidas}" if prefijo_salto else unidas


def limpiar_nombre_carpeta(nombre: str) -> str:
    limpio = re.sub(r'[\\/:*?"<>|\r\n]+', " ", nombre or "").strip()
    return limpio[:50]


def extraer_item_desde_mensaje(msg, indice: int = 1) -> dict:
    fecha_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    sufijo = f"_{indice}" if indice > 1 else ""

    if msg.document:
        return {
            "kind": "file",
            "file_id": msg.document.file_id,
            "nombre": msg.document.file_name or f"documento_{fecha_str}{sufijo}",
            "mime_type": msg.document.mime_type or "application/octet-stream",
            "etiquetas": extraer_etiquetas(msg.caption),
        }
    if msg.photo:
        foto = msg.photo[-1]
        return {
            "kind": "file",
            "file_id": foto.file_id,
            "nombre": f"imagen_{fecha_str}{sufijo}.jpg",
            "mime_type": "image/jpeg",
            "etiquetas": extraer_etiquetas(msg.caption),
        }
    if msg.video or msg.video_note:
        media_obj = msg.video or msg.video_note
        return {
            "kind": "file",
            "file_id": media_obj.file_id,
            "nombre": getattr(media_obj, "file_name", None)
            or f"video_{fecha_str}{sufijo}.mp4",
            "mime_type": getattr(media_obj, "mime_type", None) or "video/mp4",
            "etiquetas": extraer_etiquetas(msg.caption),
        }
    if msg.audio or msg.voice:
        media_obj = msg.audio or msg.voice
        if msg.audio:
            nombre = msg.audio.file_name or f"audio_{fecha_str}{sufijo}.mp3"
            mime_type = msg.audio.mime_type or "audio/mpeg"
        else:
            nombre = f"nota_voz_{fecha_str}{sufijo}.ogg"
            mime_type = msg.voice.mime_type or "audio/ogg"
        return {
            "kind": "file",
            "file_id": media_obj.file_id,
            "nombre": nombre,
            "mime_type": mime_type,
            "etiquetas": extraer_etiquetas(msg.caption),
        }

    texto = (msg.text or "").strip()
    es_enlace = bool(re.search(r"https?://\S+", texto))
    tipo = "Enlace" if es_enlace else "Nota"
    return {
        "kind": "text",
        "texto": texto,
        "tipo": tipo,
        "nombre": f"{tipo.lower()}_{fecha_str}.txt",
        "mime_type": "text/plain",
        "etiquetas": extraer_etiquetas(texto),
    }


def registrar_item_album(group_id: str, chat_id: int, msg) -> dict:
    """Guarda de forma atómica cada archivo de un álbum en /tmp usando bloqueo fcntl."""
    os.makedirs(os.path.dirname(MEDIA_GROUPS_FILE), exist_ok=True)
    ahora = time.time()

    with open(MEDIA_GROUPS_FILE, "a+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        f.seek(0)
        contenido = f.read().strip()
        try:
            datos = json.loads(contenido) if contenido else {}
        except json.JSONDecodeError:
            datos = {}

        datos = {
            gid: info
            for gid, info in datos.items()
            if ahora - info.get("updated_at", ahora) < 86400
        }

        grupo = datos.get(group_id)
        if not grupo:
            item = extraer_item_desde_mensaje(msg, indice=1)
            grupo = {
                "chat_id": chat_id,
                "prompt_msg_id": None,
                "items": [item],
                "etiquetas": list(item.get("etiquetas", [])),
                "updated_at": ahora,
            }
            es_primero = True
        else:
            indice = len(grupo["items"]) + 1
            item = extraer_item_desde_mensaje(msg, indice=indice)
            grupo["items"].append(item)
            for tag in item.get("etiquetas", []):
                if tag not in grupo["etiquetas"]:
                    grupo["etiquetas"].append(tag)
            grupo["updated_at"] = ahora
            es_primero = False

        datos[group_id] = grupo
        f.seek(0)
        f.truncate()
        json.dump(datos, f, ensure_ascii=False)
        f.flush()
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)

    return {"es_primero": es_primero, "grupo": grupo}


def asignar_prompt_album(group_id: str, prompt_msg_id: int) -> dict:
    if not os.path.exists(MEDIA_GROUPS_FILE):
        return {}
    with open(MEDIA_GROUPS_FILE, "r+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        contenido = f.read().strip()
        datos = json.loads(contenido) if contenido else {}
        grupo = datos.get(group_id, {})
        if grupo:
            grupo["prompt_msg_id"] = prompt_msg_id
            datos[group_id] = grupo
            f.seek(0)
            f.truncate()
            json.dump(datos, f, ensure_ascii=False)
            f.flush()
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return grupo


def obtener_album(group_id: str, eliminar: bool = False) -> dict:
    if not os.path.exists(MEDIA_GROUPS_FILE):
        return {}
    with open(MEDIA_GROUPS_FILE, "r+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        contenido = f.read().strip()
        datos = json.loads(contenido) if contenido else {}
        grupo = datos.pop(group_id, {}) if eliminar else datos.get(group_id, {})
        if eliminar:
            f.seek(0)
            f.truncate()
            json.dump(datos, f, ensure_ascii=False)
            f.flush()
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return grupo


def guardar_pendiente_subcarpeta(user_id: int, payload: dict) -> None:
    with open(PENDING_SUB_FILE, "a+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        f.seek(0)
        contenido = f.read().strip()
        datos = json.loads(contenido) if contenido else {}
        datos[str(user_id)] = payload
        f.seek(0)
        f.truncate()
        json.dump(datos, f, ensure_ascii=False)
        f.flush()
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def obtener_pendiente_subcarpeta(user_id: int, eliminar: bool = True) -> dict:
    if not os.path.exists(PENDING_SUB_FILE):
        return {}
    with open(PENDING_SUB_FILE, "r+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        contenido = f.read().strip()
        datos = json.loads(contenido) if contenido else {}
        pendiente = (
            datos.pop(str(user_id), {}) if eliminar else datos.get(str(user_id), {})
        )
        if eliminar:
            f.seek(0)
            f.truncate()
            json.dump(datos, f, ensure_ascii=False)
            f.flush()
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    return pendiente


def texto_menu_inicio(user_id: int) -> str:
    ayuda_admin = (
        "\n• <code>/usuarios</code> — Ver o revocar accesos"
        "\n• <code>/limpiar</code> — Eliminar archivos, subcarpetas, bitácora o logs"
        if es_admin(user_id)
        else ""
    )
    return (
        "🧠 <b>Segundo Cerebro conectado a Google Drive y Sheets</b>\n\n"
        "Reenvíame cualquier <b>PDF, documento, imagen, video, audio (.mp3), álbum múltiple, enlace o nota</b> "
        "(puedes añadir <code>#etiquetas</code>) y elige su carpeta o subcarpeta.\n\n"
        "<b>Accesos rápidos y comandos:</b>\n"
        "• <code>/buscar palabra o #etiqueta</code> — Buscar y descargar desde Drive\n"
        "• <code>/resumen</code> — Leer métricas de la bitácora aquí\n"
        "• <code>/bitacora</code> — Abrir registro en Google Sheets\n"
        "• <code>/stats</code> — Ver espacio ocupado en Drive"
        f"{ayuda_admin}"
    )


def teclado_menu_inicio(user_id: int) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("🔎 Buscar en Drive", callback_data="nav_buscar"),
        InlineKeyboardButton("📊 Estadísticas", callback_data="nav_stats"),
    )
    markup.row(
        InlineKeyboardButton("📈 Resumen", callback_data="nav_resumen"),
        InlineKeyboardButton("📑 Bitácora Sheets", callback_data="nav_bitacora"),
    )
    if es_admin(user_id):
        markup.row(
            InlineKeyboardButton("👥 Usuarios", callback_data="nav_usuarios"),
            InlineKeyboardButton("🧹 Limpiar", callback_data="nav_limpiar"),
        )
    markup.row(InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"))
    return markup


def teclado_categorias() -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup(row_width=2)
    markup.add(
        InlineKeyboardButton("📂 Estudio", callback_data="cat|Estudio"),
        InlineKeyboardButton("🧾 Finanzas", callback_data="cat|Finanzas"),
        InlineKeyboardButton("💡 Ideas", callback_data="cat|Ideas"),
        InlineKeyboardButton("🔗 Recursos", callback_data="cat|Recursos"),
        InlineKeyboardButton("🗑️ Descartar", callback_data="cancelar"),
    )
    return markup


def teclado_subcarpetas(categoria: str) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup(row_width=2)
    markup.row(
        InlineKeyboardButton(
            f"📥 Guardar aquí ({categoria})", callback_data=f"save_root|{categoria}"
        )
    )

    try:
        subcarpetas = listar_subcarpetas(categoria)
    except Exception:
        subcarpetas = []

    botones_subs = [
        InlineKeyboardButton(
            f"📁 {sub['name'][:24]}", callback_data=f"save_sub|{sub['id']}"
        )
        for sub in subcarpetas[:8]
    ]
    if botones_subs:
        markup.add(*botones_subs)

    markup.row(
        InlineKeyboardButton("➕ Nueva subcarpeta", callback_data=f"new_sub|{categoria}")
    )
    markup.row(
        InlineKeyboardButton("🔙 Categorías", callback_data="back_cat"),
        InlineKeyboardButton("🗑️ Descartar", callback_data="cancelar"),
    )
    return markup


def construir_vista_usuarios():
    autorizados = cargar_autorizados()
    markup = InlineKeyboardMarkup(row_width=1)

    if not autorizados:
        texto = (
            "👥 <b>Usuarios autorizados</b>\n\n"
            "Ningún usuario invitado ha ingresado con clave todavía."
        )
    else:
        lineas = ["👥 <b>Usuarios con acceso activo:</b>\n"]
        for uid, datos in autorizados.items():
            nombre_limpio = (datos.get("nombre") or "Usuario").strip()
            nombre = esc(nombre_limpio)
            username = (datos.get("username") or "").strip()
            user_tag = f" (@{esc(username)})" if username else ""
            fecha = esc(datos.get("fecha", ""))
            etiqueta_admin = " <i>[Admin]</i>" if uid == ADMIN_ID else ""

            lineas.append(
                f"• <b>{nombre}</b>{user_tag}{etiqueta_admin}\n"
                f"  ID: <code>{esc(uid)}</code> | Desde: {fecha}"
            )
            if uid != ADMIN_ID:
                markup.add(
                    InlineKeyboardButton(
                        f"🚫 Revocar acceso a {nombre_limpio}",
                        callback_data=f"revocar|{uid}",
                    )
                )
        texto = "\n".join(lineas)

    markup.row(
        InlineKeyboardButton("🔄 Actualizar", callback_data="usr_actualizar"),
        InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
    )
    markup.row(InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"))
    return texto, markup


def construir_vista_stats():
    stats = obtener_estadisticas_drive()
    iconos_cat = {"Estudio": "📂", "Finanzas": "🧾", "Ideas": "💡", "Recursos": "🔗"}

    lineas = [
        "📊 <b>Estadísticas de Segundo Cerebro Bot</b>\n",
        f"📦 <b>Total de archivos:</b> {stats['total_archivos']}",
        f"💾 <b>Espacio ocupado en Drive:</b> {formatear_tamano(stats['total_bytes'])}\n",
        "<b>Desglose por carpeta:</b>",
    ]

    for cat, datos in stats["por_categoria"].items():
        icono = iconos_cat.get(cat, "📁")
        lineas.append(
            f"{icono} <b>{esc(cat)}:</b> {datos['cantidad']} archivo(s) ({formatear_tamano(datos['bytes'])})"
        )

    if stats["por_usuario"]:
        lineas.append("\n<b>Aportes por usuario:</b>")
        for autor, cant in sorted(
            stats["por_usuario"].items(), key=lambda x: x[1], reverse=True
        ):
            lineas.append(f"• {esc(autor)}: {cant} archivo(s)")

    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("🔄 Actualizar", callback_data="stats_actualizar"),
        InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
    )
    markup.row(InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"))
    return "\n".join(lineas), markup


def construir_vista_resumen():
    resumen = obtener_resumen_bitacora()
    iconos_cat = {"Estudio": "📂", "Finanzas": "🧾", "Ideas": "💡", "Recursos": "🔗"}

    lineas = [
        "📈 <b>Resumen de Bitácora (Google Sheets)</b>\n",
        f"📦 <b>Total registrado:</b> {esc(resumen['total'])}",
        f"👥 <b>Usuarios activos:</b> {esc(resumen['usuarios_activos'])}",
        f"🕒 <b>Último registro:</b> <code>{esc(resumen['ultimo_registro'])}</code>\n",
        "<b>Desglose por categoría:</b>",
    ]

    for cat in resumen["categorias"]:
        nombre = cat["nombre"]
        icono = iconos_cat.get(nombre, "📁")
        lineas.append(
            f"{icono} <b>{esc(nombre)}:</b> {esc(cat['cantidad'])} ({esc(cat['porcentaje'])})"
        )

    if resumen["top_carpetas"]:
        lineas.append("\n<b>Top carpetas / subcarpetas:</b>")
        for item in resumen["top_carpetas"][:5]:
            lineas.append(f"• <code>{esc(item['ruta'])}</code>: {esc(item['cantidad'])}")

    if resumen["por_usuario"]:
        lineas.append("\n<b>Aportes por usuario:</b>")
        for item in resumen["por_usuario"][:5]:
            lineas.append(f"• {esc(item['usuario'])}: {esc(item['cantidad'])}")

    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("🔄 Actualizar", callback_data="res_actualizar"),
        InlineKeyboardButton("📑 Abrir Sheets", url=resumen["url"]),
    )
    markup.row(
        InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
    )
    return "\n".join(lineas), markup


def construir_vista_limpiar():
    texto = (
        "🧹 <b>Panel de Limpieza y Mantenimiento</b>\n\n"
        "• <b>Gestionar subcarpetas y archivos:</b> Explora una categoría para borrar archivos individualmente o eliminar subcarpetas completas.\n"
        "• <b>Vaciar carpetas:</b> Envía todos los archivos de una categoría a la Papelera de Drive (recuperables por 30 días).\n"
        "• <b>Limpiar Bitácora:</b> Borra las filas de <code>Registros</code> en Google Sheets conservando encabezados y fórmulas."
    )
    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton(
            "🗂️ Gestionar subcarpetas y archivos", callback_data="sub_mgr"
        )
    )
    markup.row(
        InlineKeyboardButton("📂 Vaciar Estudio", callback_data="clean_ask|Estudio"),
        InlineKeyboardButton("🧾 Vaciar Finanzas", callback_data="clean_ask|Finanzas"),
    )
    markup.row(
        InlineKeyboardButton("💡 Vaciar Ideas", callback_data="clean_ask|Ideas"),
        InlineKeyboardButton("🔗 Vaciar Recursos", callback_data="clean_ask|Recursos"),
    )
    markup.row(
        InlineKeyboardButton("💥 Vaciar TODAS las carpetas", callback_data="clean_ask|TODAS")
    )
    markup.row(
        InlineKeyboardButton("📑 Limpiar Bitácora", callback_data="clean_sheets_ask"),
        InlineKeyboardButton("🧹 Limpiar error.log", callback_data="clean_log_ask"),
    )
    markup.row(
        InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
    )
    return texto, markup


def construir_vista_explorador_folder(folder_id: str, es_subcarpeta: bool = True):
    ruta = obtener_ruta_carpeta_por_id(folder_id)
    archivos = listar_archivos_en_carpeta(folder_id, limite=10)

    lineas = [f"📁 <b>Carpeta:</b> <code>{esc(ruta)}</code>\n"]
    markup = InlineKeyboardMarkup(row_width=1)

    if not archivos:
        lineas.append("📭 <i>Esta carpeta no tiene archivos visibles.</i>")
    else:
        lineas.append(
            "<i>Toca 🗑️ junto a un archivo para enviarlo individualmente a la papelera:</i>\n"
        )
        for i, item in enumerate(archivos, start=1):
            nombre_raw = item.get("name", "Sin nombre")
            peso = formatear_tamano(int(item.get("size", 0) or 0))
            lineas.append(f"{i}. 📄 <code>{esc(nombre_raw)}</code> ({peso})")
            nombre_btn = (
                nombre_raw if len(nombre_raw) <= 26 else nombre_raw[:23] + "..."
            )
            markup.add(
                InlineKeyboardButton(
                    f"🗑️ {i}. {nombre_btn}", callback_data=f"sfile_ask|{item['id']}"
                )
            )

    if es_subcarpeta:
        markup.add(
            InlineKeyboardButton(
                "💥 Eliminar subcarpeta completa", callback_data=f"sub_del_ask|{folder_id}"
            )
        )

    cat_principal = ruta.split(" / ")[0]
    if cat_principal in ("Estudio", "Finanzas", "Ideas", "Recursos"):
        markup.row(
            InlineKeyboardButton(
                f"🔙 Volver a {cat_principal}", callback_data=f"sub_cat|{cat_principal}"
            ),
            InlineKeyboardButton("🧹 Limpiar", callback_data="nav_limpiar"),
        )
    else:
        markup.row(
            InlineKeyboardButton("🗂️ Categorías", callback_data="sub_mgr"),
            InlineKeyboardButton("🧹 Limpiar", callback_data="nav_limpiar"),
        )

    return "\n".join(lineas), markup


def ejecutar_busqueda(message, termino: str):
    espera = bot.reply_to(
        message,
        f"⏳ Buscando <code>{esc(termino)}</code> en Google Drive...",
        parse_mode="HTML",
    )

    nav_markup = InlineKeyboardMarkup()
    nav_markup.row(
        InlineKeyboardButton("🔎 Nueva búsqueda", callback_data="nav_buscar"),
        InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
    )
    nav_markup.row(InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"))

    try:
        resultados = buscar_en_drive(termino, limite=8)
        if not resultados:
            bot.edit_message_text(
                f"📭 No encontré archivos que coincidan con <code>{esc(termino)}</code>.",
                chat_id=message.chat.id,
                message_id=espera.message_id,
                parse_mode="HTML",
                reply_markup=nav_markup,
            )
            return

        usuario_es_admin = es_admin(message.from_user.id)
        nota_admin = (
            " o 🗑️ para enviarlo a la papelera"
            if usuario_es_admin
            else ""
        )
        lineas = [
            f"🔎 <b>Resultados para</b> <code>{esc(termino)}</code>:\n"
            f"<i>Toca el nombre para abrir en Drive, 📥 para descargarlo aquí{nota_admin}:</i>\n"
        ]
        markup = InlineKeyboardMarkup()

        for i, item in enumerate(resultados, start=1):
            nombre_raw = item.get("name", "Sin nombre")
            categoria = esc(item.get("categoria", "General"))
            enlace = item.get("webViewLink", "")
            file_id = item.get("id", "")

            lineas.append(
                f'{i}. 📁 <b>[{categoria}]</b> <a href="{enlace}">{esc(nombre_raw)}</a>'
            )

            limite_texto = 20 if usuario_es_admin else 28
            nombre_boton = (
                nombre_raw
                if len(nombre_raw) <= limite_texto
                else nombre_raw[: limite_texto - 3] + "..."
            )
            if file_id:
                if usuario_es_admin:
                    markup.row(
                        InlineKeyboardButton(
                            f"📥 {i}. {nombre_boton}", callback_data=f"dl|{file_id}"
                        ),
                        InlineKeyboardButton(
                            f"🗑️ {i}", callback_data=f"del_ask|{file_id}"
                        ),
                    )
                else:
                    markup.row(
                        InlineKeyboardButton(
                            f"📥 {i}. {nombre_boton}", callback_data=f"dl|{file_id}"
                        )
                    )

        markup.row(
            InlineKeyboardButton("🔎 Nueva búsqueda", callback_data="nav_buscar"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )
        markup.row(InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"))

        bot.edit_message_text(
            "\n".join(lineas),
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
        )

    except Exception as e:
        bot.edit_message_text(
            f"❌ Error al buscar en Google Drive:\n<code>{esc(e)}</code>",
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
            reply_markup=nav_markup,
        )


def ejecutar_guardado_items(
    chat_id: int,
    status_msg_id: int,
    user,
    items: list,
    categoria: str,
    etiquetas_globales: list,
    subcarpeta: str = None,
    folder_id: str = None,
):
    if folder_id:
        try:
            ruta_destino = obtener_ruta_carpeta_por_id(folder_id)
        except Exception:
            ruta_destino = categoria
    elif subcarpeta:
        ruta_destino = f"{categoria} / {subcarpeta}"
    else:
        ruta_destino = categoria

    total = len(items)
    etiqueta_progreso = f"{total} archivo(s) en " if total > 1 else ""
    bot.edit_message_text(
        f"⏳ Subiendo {etiqueta_progreso}<b>Segundo Cerebro Bot / {esc(ruta_destino)}</b>...",
        chat_id=chat_id,
        message_id=status_msg_id,
        parse_mode="HTML",
    )

    autor_nombre = user.first_name or user.username or "Usuario"
    subidos = []
    registros_bitacora = []

    try:
        for item in items:
            tags_item = list(etiquetas_globales)
            for t in item.get("etiquetas", []):
                if t not in tags_item:
                    tags_item.append(t)

            if item["kind"] == "file":
                file_info = bot.get_file(item["file_id"])
                contenido = bot.download_file(file_info.file_path)
            else:
                cuerpo = (
                    f"Tipo: {item['tipo']}\n"
                    f"Fecha: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                    f"Etiquetas: {' '.join(tags_item) if tags_item else 'Sin etiquetas'}\n\n"
                    f"{item['texto']}\n"
                )
                contenido = cuerpo.encode("utf-8")

            archivo_drive = subir_archivo_memoria(
                contenido,
                item["nombre"],
                item["mime_type"],
                categoria,
                tags_item,
                user_id=user.id,
                user_name=autor_nombre,
                subcarpeta=subcarpeta,
                folder_id=folder_id,
            )
            nombre_final = archivo_drive.get("name", item["nombre"])
            link_final = archivo_drive.get("webViewLink", "")
            id_final = archivo_drive.get("id", "")

            subidos.append({"name": nombre_final, "link": link_final})
            registros_bitacora.append(
                {
                    "fecha": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "usuario": autor_nombre,
                    "user_id": user.id,
                    "ruta": ruta_destino,
                    "archivo": nombre_final,
                    "etiquetas": " ".join(tags_item) if tags_item else "Sin etiquetas",
                    "enlace": link_final,
                    "file_id": id_final,
                }
            )

        url_bitacora = ""
        nota_bitacora = ""
        try:
            url_bitacora = registrar_en_bitacora(registros_bitacora)
            nota_bitacora = "\n📑 Bitácora: <b>Actualizada en Google Sheets</b>"
        except Exception as err_sheets:
            nota_bitacora = (
                f"\n⚠️ Bitácora Sheets omitida (<code>{esc(str(err_sheets)[:80])}</code>)"
            )

        tags_texto = formatear_tags(etiquetas_globales, prefijo_salto=False)
        markup_exito = InlineKeyboardMarkup()
        if url_bitacora:
            markup_exito.row(
                InlineKeyboardButton("📈 Ver Resumen", callback_data="nav_resumen"),
                InlineKeyboardButton("📑 Abrir Sheets", url=url_bitacora),
            )
        markup_exito.row(
            InlineKeyboardButton("📊 Estadísticas", callback_data="nav_stats"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )

        if len(subidos) == 1:
            unico = subidos[0]
            texto_final = (
                f"✅ <b>Guardado en Google Drive</b>\n\n"
                f"📁 Carpeta: <code>Segundo Cerebro Bot / {esc(ruta_destino)}</code>\n"
                f"📄 Archivo: <code>{esc(unico['name'])}</code>\n"
                f"🏷️ Etiquetas: {tags_texto}"
                f"{nota_bitacora}\n"
                f'🔗 <a href="{unico["link"]}">Abrir en Google Drive</a>'
            )
        else:
            lineas_archivos = [
                f'• <a href="{a["link"]}">{esc(a["name"])}</a>'
                for a in subidos[:15]
            ]
            if len(subidos) > 15:
                lineas_archivos.append(
                    f"<i>... y {len(subidos) - 15} archivo(s) más.</i>"
                )
            texto_final = (
                f"✅ <b>Álbum guardado en Google Drive ({len(subidos)} archivos)</b>\n\n"
                f"📁 Carpeta: <code>Segundo Cerebro Bot / {esc(ruta_destino)}</code>\n"
                f"🏷️ Etiquetas: {tags_texto}"
                f"{nota_bitacora}\n\n"
                + "\n".join(lineas_archivos)
            )

        bot.edit_message_text(
            texto_final,
            chat_id=chat_id,
            message_id=status_msg_id,
            parse_mode="HTML",
            reply_markup=markup_exito,
            disable_web_page_preview=True,
        )

    except Exception as e:
        bot.edit_message_text(
            f"❌ Error al subir a Google Drive:\n<code>{esc(e)}</code>",
            chat_id=chat_id,
            message_id=status_msg_id,
            parse_mode="HTML",
        )


def procesar_recepcion_media(message, descripcion_singular: str):
    if message.media_group_id:
        gid = str(message.media_group_id)
        reg = registrar_item_album(gid, message.chat.id, message)
        grupo = reg["grupo"]
        total = len(grupo["items"])
        info_tags = formatear_tags(grupo.get("etiquetas", []))
        texto_lote = (
            f"📦 <b>Álbum recibido ({total} archivo{'s' if total > 1 else ''})</b>{info_tags}\n"
            "¿En qué carpeta de Drive los guardamos?"
        )

        if reg["es_primero"]:
            enviado = bot.reply_to(
                message,
                texto_lote,
                parse_mode="HTML",
                reply_markup=teclado_categorias(),
            )
            grupo_actual = asignar_prompt_album(gid, enviado.message_id)
            total_actual = len(grupo_actual.get("items", []))
            if total_actual > 1:
                try:
                    info_tags_act = formatear_tags(grupo_actual.get("etiquetas", []))
                    bot.edit_message_text(
                        f"📦 <b>Álbum recibido ({total_actual} archivos)</b>{info_tags_act}\n"
                        "¿En qué carpeta de Drive los guardamos?",
                        chat_id=message.chat.id,
                        message_id=enviado.message_id,
                        parse_mode="HTML",
                        reply_markup=teclado_categorias(),
                    )
                except Exception:
                    pass
        elif grupo.get("prompt_msg_id"):
            try:
                bot.edit_message_text(
                    texto_lote,
                    chat_id=message.chat.id,
                    message_id=grupo["prompt_msg_id"],
                    parse_mode="HTML",
                    reply_markup=teclado_categorias(),
                )
            except Exception:
                pass
        return

    info_tags = formatear_tags(extraer_etiquetas(message.caption))
    bot.reply_to(
        message,
        f"{descripcion_singular}{info_tags}\n¿En qué carpeta de Drive lo guardamos?",
        parse_mode="HTML",
        reply_markup=teclado_categorias(),
    )


@bot.message_handler(commands=["mi_id"])
def handle_mi_id(message):
    bot.reply_to(
        message,
        f"🆔 Tu ID numérico de Telegram es: <code>{message.from_user.id}</code>",
        parse_mode="HTML",
    )


@bot.message_handler(commands=["acceso"])
def handle_acceso(message):
    partes = (message.text or "").strip().split(maxsplit=1)
    if len(partes) < 2:
        bot.reply_to(
            message,
            "🔑 Escribe el comando seguido de la clave.\nEjemplo: <code>/acceso tu_clave</code>",
            parse_mode="HTML",
        )
        return

    clave_ingresada = partes[1].strip()
    try:
        bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass

    if clave_ingresada == ACCESS_KEY:
        guardar_autorizado(message.from_user)
        bot.send_message(
            message.chat.id,
            "✅ <b>Acceso concedido.</b>\n\n" + texto_menu_inicio(message.from_user.id),
            parse_mode="HTML",
            reply_markup=teclado_menu_inicio(message.from_user.id),
        )
    else:
        bot.send_message(
            message.chat.id,
            "⛔ Clave incorrecta. Inténtalo nuevamente con <code>/acceso tu_clave</code>.",
            parse_mode="HTML",
        )


@bot.message_handler(commands=["usuarios"])
def handle_usuarios(message):
    if not ADMIN_ID:
        bot.reply_to(
            message,
            "⚠️ Aún no has configurado <code>ADMIN_ID</code> en el archivo WSGI.\n"
            f"Tu ID es <code>{message.from_user.id}</code>; agrégalo como "
            f"<code>os.environ['ADMIN_ID'] = '{message.from_user.id}'</code>.",
            parse_mode="HTML",
        )
        return

    if not es_admin(message.from_user.id):
        bot.reply_to(message, "⛔ Este comando es exclusivo del administrador.")
        return

    texto, markup = construir_vista_usuarios()
    bot.reply_to(message, texto, parse_mode="HTML", reply_markup=markup)


@bot.message_handler(commands=["limpiar"])
def handle_limpiar(message):
    if not es_admin(message.from_user.id):
        bot.reply_to(message, "⛔ Este comando es exclusivo del administrador.")
        return

    texto, markup = construir_vista_limpiar()
    bot.reply_to(message, texto, parse_mode="HTML", reply_markup=markup)


@bot.message_handler(commands=["resumen"])
def handle_resumen(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    espera = bot.reply_to(message, "⏳ Leyendo resumen de Google Sheets...")
    try:
        texto, markup = construir_vista_resumen()
        bot.edit_message_text(
            texto,
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
    except Exception as e:
        bot.edit_message_text(
            f"❌ Error al leer el resumen:\n<code>{esc(e)}</code>",
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
        )


@bot.message_handler(commands=["bitacora"])
def handle_bitacora(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    espera = bot.reply_to(message, "⏳ Conectando con Bitácora en Google Sheets...")
    try:
        info = obtener_o_crear_bitacora()
        markup = InlineKeyboardMarkup()
        markup.row(InlineKeyboardButton("📑 Abrir Bitácora en Sheets", url=info["url"]))
        markup.row(
            InlineKeyboardButton("📈 Ver Resumen aquí", callback_data="nav_resumen"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )
        bot.edit_message_text(
            "📑 <b>Bitácora Segundo Cerebro</b>\n\n"
            "Aquí se registran automáticamente todos los archivos, enlaces, notas y álbumes guardados en Drive:",
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
    except Exception as e:
        bot.edit_message_text(
            f"❌ No se pudo abrir la bitácora de Sheets:\n<code>{esc(e)}</code>\n\n"
            "<i>Verifica que Google Sheets API esté habilitada en Google Cloud Console.</i>",
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
        )


@bot.message_handler(commands=["stats"])
def handle_stats(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    espera = bot.reply_to(message, "⏳ Calculando estadísticas en Google Drive...")
    try:
        texto, markup = construir_vista_stats()
        bot.edit_message_text(
            texto,
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
    except Exception as e:
        bot.edit_message_text(
            f"❌ Error al obtener estadísticas:\n<code>{esc(e)}</code>",
            chat_id=message.chat.id,
            message_id=espera.message_id,
            parse_mode="HTML",
        )


@bot.message_handler(commands=["buscar"])
def handle_buscar(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    partes = (message.text or "").strip().split(maxsplit=1)
    if len(partes) < 2 or not partes[1].strip():
        bot.reply_to(
            message,
            PROMPT_BUSQUEDA,
            parse_mode="HTML",
            reply_markup=ForceReply(selective=True),
        )
        return

    ejecutar_busqueda(message, partes[1].strip())


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 <b>Segundo Cerebro protegido</b>\n\n"
            "Para enviar archivos a Google Drive, primero ingresa la clave de acceso:\n"
            "<code>/acceso TU_CLAVE</code>",
            parse_mode="HTML",
        )
        return

    bot.reply_to(
        message,
        texto_menu_inicio(message.from_user.id),
        parse_mode="HTML",
        reply_markup=teclado_menu_inicio(message.from_user.id),
    )


@bot.message_handler(content_types=["document"])
def handle_document(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    doc = message.document
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        bot.reply_to(
            message, "⚠️ El archivo supera el límite de 20 MB permitido por Telegram."
        )
        return

    procesar_recepcion_media(
        message, f"📄 Documento recibido: <code>{esc(doc.file_name)}</code>"
    )


@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    procesar_recepcion_media(message, "🖼️ Imagen recibida")


@bot.message_handler(content_types=["video", "video_note"])
def handle_video(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    media_obj = message.video or message.video_note
    if media_obj.file_size and media_obj.file_size > MAX_FILE_BYTES:
        bot.reply_to(
            message, "⚠️ El video supera el límite de 20 MB permitido por Telegram."
        )
        return

    procesar_recepcion_media(message, "🎬 Video recibido")


@bot.message_handler(content_types=["audio", "voice"])
def handle_audio(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    media_obj = message.audio or message.voice
    if media_obj.file_size and media_obj.file_size > MAX_FILE_BYTES:
        bot.reply_to(
            message, "⚠️ El audio supera el límite de 20 MB permitido por Telegram."
        )
        return

    icono = "🎵 Audio" if message.audio else "🎙️ Nota de voz"
    procesar_recepcion_media(message, f"{icono} recibido")


@bot.message_handler(content_types=["text"])
def handle_text(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    texto = (message.text or "").strip()
    texto_respuesta_bot = (
        message.reply_to_message.text if message.reply_to_message else ""
    ) or ""

    # 1. Respuesta al aviso de búsqueda interactiva
    if (
        message.reply_to_message
        and "deseas buscar en Google Drive" in texto_respuesta_bot
    ):
        if texto.lower() == "cancelar":
            bot.reply_to(
                message,
                "❌ Búsqueda cancelada.",
                reply_markup=teclado_menu_inicio(message.from_user.id),
            )
            return
        ejecutar_busqueda(message, texto)
        return

    # 2. Respuesta al aviso de creación de nueva subcarpeta
    if (
        message.reply_to_message
        and "Escribe el nombre de la nueva subcarpeta" in texto_respuesta_bot
    ):
        pendiente = obtener_pendiente_subcarpeta(message.from_user.id, eliminar=True)
        if not pendiente:
            bot.reply_to(
                message,
                "⚠️ La solicitud anterior expiró. Reenvía el archivo nuevamente.",
            )
            return

        if texto.lower() == "cancelar":
            bot.reply_to(
                message,
                "❌ Creación de subcarpeta cancelada.",
                reply_markup=teclado_menu_inicio(message.from_user.id),
            )
            return

        nombre_sub = limpiar_nombre_carpeta(texto)
        if not nombre_sub:
            bot.reply_to(
                message,
                "⚠️ Nombre de carpeta no válido. Reenvía el archivo e inténtalo de nuevo.",
            )
            return

        espera = bot.reply_to(
            message,
            f"⏳ Preparando subcarpeta <b>{esc(pendiente['categoria'])} / {esc(nombre_sub)}</b>...",
            parse_mode="HTML",
        )

        if pendiente.get("media_group_id"):
            grupo = obtener_album(pendiente["media_group_id"], eliminar=True)
            items = grupo.get("items", [])
            tags = grupo.get("etiquetas", [])
        else:
            items = pendiente.get("items", [])
            tags = pendiente.get("etiquetas", [])

        if not items:
            bot.edit_message_text(
                "⚠️ No se encontraron elementos pendientes para guardar.",
                chat_id=message.chat.id,
                message_id=espera.message_id,
            )
            return

        ejecutar_guardado_items(
            message.chat.id,
            espera.message_id,
            message.from_user,
            items,
            pendiente["categoria"],
            tags,
            subcarpeta=nombre_sub,
        )
        return

    # 3. Nota o enlace normal
    es_enlace = bool(re.search(r"https?://\S+", texto))
    tipo = "Enlace" if es_enlace else "Nota"
    icono = "🔗" if es_enlace else "📝"

    bot.reply_to(
        message,
        f"{icono} {tipo} recibido.\n¿En qué carpeta de Drive lo guardamos?",
        reply_markup=teclado_categorias(),
    )


@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
    # --- Acciones exclusivas del Administrador ---
    if call.data.startswith("revocar|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador puede revocar.", show_alert=True
            )
            return

        uid_a_revocar = call.data.split("|", 1)[1]
        eliminar_autorizado(uid_a_revocar)
        responder_callback(call.id, "✅ Acceso revocado.")

        texto, markup = construir_vista_usuarios()
        try:
            bot.edit_message_text(
                texto,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception:
            pass
        return

    if call.data == "usr_actualizar":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id, "🔄 Lista actualizada.")
        texto, markup = construir_vista_usuarios()
        try:
            bot.edit_message_text(
                texto,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception:
            pass
        return

    if call.data == "nav_usuarios":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id)
        texto, markup = construir_vista_usuarios()
        bot.edit_message_text(
            texto,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data == "nav_limpiar":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id)
        texto, markup = construir_vista_limpiar()
        bot.edit_message_text(
            texto,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    # --- Gestión y eliminación de subcarpetas y archivos individuales ---
    if call.data == "sub_mgr":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id)
        markup = InlineKeyboardMarkup(row_width=2)
        markup.add(
            InlineKeyboardButton("📂 Estudio", callback_data="sub_cat|Estudio"),
            InlineKeyboardButton("🧾 Finanzas", callback_data="sub_cat|Finanzas"),
            InlineKeyboardButton("💡 Ideas", callback_data="sub_cat|Ideas"),
            InlineKeyboardButton("🔗 Recursos", callback_data="sub_cat|Recursos"),
        )
        markup.row(
            InlineKeyboardButton("🔙 Volver a Limpiar", callback_data="nav_limpiar"),
            InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
        )
        bot.edit_message_text(
            "🗂️ <b>Gestionar subcarpetas y archivos</b>\n\n"
            "Selecciona una categoría para ver sus subcarpetas o borrar archivos individuales:",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("sub_cat|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        categoria = call.data.split("|", 1)[1]
        responder_callback(call.id)

        try:
            subcarpetas = listar_subcarpetas(categoria)
        except Exception:
            subcarpetas = []

        markup = InlineKeyboardMarkup(row_width=1)
        markup.add(
            InlineKeyboardButton(
                f"📄 Ver archivos sueltos en {categoria}",
                callback_data=f"cat_files|{categoria}",
            )
        )

        if subcarpetas:
            for sub in subcarpetas[:12]:
                markup.add(
                    InlineKeyboardButton(
                        f"📁 {sub['name'][:30]}", callback_data=f"sub_view|{sub['id']}"
                    )
                )
            detalle_subs = f"Selecciona una subcarpeta de <b>{esc(categoria)}</b> para explorarla o eliminarla:"
        else:
            detalle_subs = f"<i>No hay subcarpetas creadas dentro de <b>{esc(categoria)}</b>.</i>"

        markup.row(
            InlineKeyboardButton("🔙 Categorías", callback_data="sub_mgr"),
            InlineKeyboardButton("🧹 Limpiar", callback_data="nav_limpiar"),
        )
        bot.edit_message_text(
            f"📂 <b>Categoría: {esc(categoria)}</b>\n\n{detalle_subs}",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("cat_files|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        categoria = call.data.split("|", 1)[1]
        responder_callback(call.id)
        cat_id = obtener_id_categoria(categoria)
        if not cat_id:
            markup = InlineKeyboardMarkup()
            markup.row(InlineKeyboardButton("🔙 Volver", callback_data="sub_mgr"))
            bot.edit_message_text(
                f"📭 La carpeta <b>{esc(categoria)}</b> aún no existe en Drive.",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
            return

        texto, markup = construir_vista_explorador_folder(cat_id, es_subcarpeta=False)
        bot.edit_message_text(
            texto,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("sub_view|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        folder_id = call.data.split("|", 1)[1]
        responder_callback(call.id)
        try:
            texto, markup = construir_vista_explorador_folder(
                folder_id, es_subcarpeta=True
            )
            bot.edit_message_text(
                texto,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            bot.edit_message_text(
                f"❌ Error al abrir subcarpeta:\n<code>{esc(e)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
            )
        return

    if call.data.startswith("sub_del_ask|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        folder_id = call.data.split("|", 1)[1]
        responder_callback(call.id)
        try:
            ruta = obtener_ruta_carpeta_por_id(folder_id)
        except Exception:
            ruta = "esta subcarpeta"

        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton(
                "⚠️ Sí, eliminar subcarpeta", callback_data=f"sub_del_ok|{folder_id}"
            )
        )
        markup.row(
            InlineKeyboardButton("🔙 Cancelar", callback_data=f"sub_view|{folder_id}")
        )
        bot.edit_message_text(
            f"⚠️ <b>Confirmar eliminación de subcarpeta</b>\n\n"
            f"¿Deseas enviar <code>{esc(ruta)}</code> y <b>todos los archivos que contiene</b> "
            "a la Papelera de Google Drive?\n"
            "<i>Podrás restaurarla desde Drive durante 30 días.</i>",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("sub_del_ok|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        folder_id = call.data.split("|", 1)[1]
        responder_callback(call.id, "⏳ Eliminando subcarpeta...")

        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton("🗂️ Gestionar subcarpetas", callback_data="sub_mgr"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )
        try:
            nombre_sub = enviar_a_papelera_drive(folder_id)
            bot.edit_message_text(
                f"🗑️ <b>Subcarpeta enviada a la papelera:</b> <code>{esc(nombre_sub)}</code>\n"
                "<i>Se movió junto con todo su contenido.</i>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            bot.edit_message_text(
                f"❌ No se pudo eliminar la subcarpeta:\n<code>{esc(e)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        return

    if call.data.startswith("sfile_ask|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        file_id = call.data.split("|", 1)[1]
        responder_callback(call.id)
        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton(
                "⚠️ Sí, enviar archivo a papelera", callback_data=f"sfile_ok|{file_id}"
            )
        )
        markup.row(
            InlineKeyboardButton("🔙 Volver", callback_data="sub_mgr")
        )
        bot.edit_message_text(
            "🗑️ <b>¿Enviar este archivo a la Papelera de Google Drive?</b>\n"
            "<i>Podrás recuperarlo desde Drive durante 30 días.</i>",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("sfile_ok|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        file_id = call.data.split("|", 1)[1]
        responder_callback(call.id, "⏳ Enviando archivo a papelera...")
        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton("🗂️ Seguir gestionando", callback_data="sub_mgr"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )
        try:
            nombre_elim = enviar_a_papelera_drive(file_id)
            bot.edit_message_text(
                f"🗑️ <b>Archivo enviado a la papelera:</b> <code>{esc(nombre_elim)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            bot.edit_message_text(
                f"❌ No se pudo eliminar el archivo:\n<code>{esc(e)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        return

    if call.data.startswith("clean_ask|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        objetivo = call.data.split("|", 1)[1]
        etiqueta = (
            "TODAS las carpetas de Segundo Cerebro Bot"
            if objetivo == "TODAS"
            else f"la carpeta {objetivo} (y sus subcarpetas)"
        )
        responder_callback(call.id)

        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton(
                "⚠️ Sí, enviar a la papelera", callback_data=f"clean_ok|{objetivo}"
            )
        )
        markup.row(InlineKeyboardButton("🔙 Volver", callback_data="nav_limpiar"))

        bot.edit_message_text(
            f"⚠️ <b>Confirmación requerida</b>\n\n"
            f"¿Seguro que deseas vaciar <b>{esc(etiqueta)}</b>?\n"
            "<i>Los archivos pasarán a la Papelera de Google Drive y podrás restaurarlos durante 30 días.</i>",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("clean_ok|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        objetivo = call.data.split("|", 1)[1]
        responder_callback(call.id, "⏳ Procesando limpieza...")
        bot.edit_message_text(
            "⏳ Enviando archivos a la papelera de Google Drive...",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )

        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton("🧹 Volver a Limpiar", callback_data="nav_limpiar"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )

        try:
            cantidad = vaciar_carpeta_drive(objetivo)
            destino = (
                "todas las carpetas"
                if objetivo == "TODAS"
                else f"la carpeta <b>{esc(objetivo)}</b>"
            )
            bot.edit_message_text(
                f"✅ <b>Limpieza completada</b>\n\n"
                f"Se enviaron <b>{cantidad}</b> archivo(s) de {destino} a la Papelera de Google Drive.",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            bot.edit_message_text(
                f"❌ Error durante la limpieza:\n<code>{esc(e)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        return

    if call.data == "clean_sheets_ask":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id)
        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton(
                "⚠️ Sí, vaciar registros de Sheets", callback_data="clean_sheets_ok"
            )
        )
        markup.row(InlineKeyboardButton("🔙 Volver", callback_data="nav_limpiar"))

        bot.edit_message_text(
            "⚠️ <b>Vaciar registros de Google Sheets</b>\n\n"
            "Se borrarán todas las filas de datos de la pestaña <code>Registros</code> "
            "en <b>Bitácora Segundo Cerebro</b>.\n"
            "<i>• Los encabezados y las fórmulas de <code>Resumen</code> se conservarán.\n"
            "• Los archivos guardados en Google Drive NO se eliminarán.</i>",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data == "clean_sheets_ok":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id, "⏳ Limpiando Google Sheets...")
        bot.edit_message_text(
            "⏳ Borrando registros en Google Sheets...",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )

        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton("📈 Ver Resumen", callback_data="nav_resumen"),
            InlineKeyboardButton("🧹 Volver a Limpiar", callback_data="nav_limpiar"),
        )
        markup.row(InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"))

        try:
            borrados = limpiar_registros_bitacora()
            bot.edit_message_text(
                f"✅ <b>Bitácora de Google Sheets limpiada</b>\n\n"
                f"Se eliminaron <b>{borrados}</b> fila(s) de la pestaña <code>Registros</code>.\n"
                "<i>Los encabezados y las fórmulas de <code>Resumen</code> permanecen activos.</i>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            bot.edit_message_text(
                f"❌ Error al limpiar Google Sheets:\n<code>{esc(e)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        return

    if call.data == "clean_log_ask":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id)
        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton(
                "⚠️ Sí, vaciar error.log", callback_data="clean_log_ok"
            )
        )
        markup.row(InlineKeyboardButton("🔙 Volver", callback_data="nav_limpiar"))

        bot.edit_message_text(
            "⚠️ <b>Vaciar registro de errores</b>\n\n"
            "Se borrará el historial acumulado en <code>error.log</code> de PythonAnywhere.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data == "clean_log_ok":
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        responder_callback(call.id)
        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton("🧹 Volver a Limpiar", callback_data="nav_limpiar"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )

        try:
            if os.path.exists(ERROR_LOG_PATH):
                peso_previo = os.path.getsize(ERROR_LOG_PATH)
                with open(ERROR_LOG_PATH, "w", encoding="utf-8"):
                    pass
                msg_log = f"✅ <b>Registro limpiado</b> ({formatear_tamano(peso_previo)} liberados)."
            else:
                msg_log = "ℹ️ No se encontró el archivo <code>error.log</code> en esa ruta."
        except Exception as e:
            msg_log = (
                f"⚠️ No se pudo vaciar automáticamente (<code>{esc(e)}</code>).\n"
                f"Ejecuta en Bash:\n<code>: &gt; {esc(ERROR_LOG_PATH)}</code>"
            )

        bot.edit_message_text(
            msg_log,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("del_ask|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador puede eliminar.", show_alert=True
            )
            return

        file_id = call.data.split("|", 1)[1]
        responder_callback(call.id)

        markup = InlineKeyboardMarkup()
        markup.row(
            InlineKeyboardButton(
                "⚠️ Sí, enviar a papelera", callback_data=f"del_ok|{file_id}"
            ),
            InlineKeyboardButton("❌ Cancelar", callback_data="del_cancel"),
        )
        bot.send_message(
            call.message.chat.id,
            "🗑️ <b>¿Enviar este archivo a la Papelera de Google Drive?</b>\n"
            "<i>Podrás recuperarlo desde Drive durante 30 días.</i>",
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("del_ok|"):
        if not es_admin(call.from_user.id):
            responder_callback(
                call.id, "⛔ Solo el administrador puede eliminar.", show_alert=True
            )
            return

        file_id = call.data.split("|", 1)[1]
        responder_callback(call.id, "⏳ Enviando a papelera...")
        try:
            nombre_eliminado = enviar_a_papelera_drive(file_id)
            bot.edit_message_text(
                f"🗑️ <b>Enviado a la papelera:</b> <code>{esc(nombre_eliminado)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
            )
        except Exception as e:
            bot.edit_message_text(
                f"❌ No se pudo eliminar:\n<code>{esc(e)}</code>",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
            )
        return

    if call.data == "del_cancel":
        responder_callback(call.id, "Eliminación cancelada.")
        bot.edit_message_text(
            "✅ Eliminación cancelada.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    # --- Acciones para usuarios autorizados ---
    if not esta_autorizado(call.from_user.id):
        responder_callback(
            call.id, "⛔ Acceso no autorizado.", show_alert=True
        )
        return

    if call.data == "nav_inicio":
        responder_callback(call.id)
        bot.edit_message_text(
            texto_menu_inicio(call.from_user.id),
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=teclado_menu_inicio(call.from_user.id),
        )
        return

    if call.data in ("nav_cerrar", "usr_cerrar", "stats_cerrar"):
        responder_callback(call.id, "Panel cerrado.")
        bot.edit_message_text(
            "✅ Panel cerrado.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    if call.data == "nav_buscar":
        responder_callback(call.id)
        bot.send_message(
            call.message.chat.id,
            PROMPT_BUSQUEDA,
            parse_mode="HTML",
            reply_markup=ForceReply(selective=True),
        )
        return

    if call.data in ("nav_resumen", "res_actualizar"):
        responder_callback(call.id, "🔄 Leyendo resumen...")
        try:
            texto, markup = construir_vista_resumen()
            bot.edit_message_text(
                texto,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            bot.send_message(
                call.message.chat.id,
                f"❌ No se pudo leer el resumen:\n<code>{esc(e)}</code>",
                parse_mode="HTML",
            )
        return

    if call.data == "nav_bitacora":
        responder_callback(call.id, "⏳ Obteniendo enlace...")
        try:
            info = obtener_o_crear_bitacora()
            markup = InlineKeyboardMarkup()
            markup.row(
                InlineKeyboardButton("📑 Abrir Bitácora en Sheets", url=info["url"])
            )
            markup.row(
                InlineKeyboardButton("📈 Ver Resumen aquí", callback_data="nav_resumen"),
                InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
            )
            bot.edit_message_text(
                "📑 <b>Bitácora Segundo Cerebro</b>\n\n"
                "Toca el botón inferior para abrir el registro automático en Google Sheets:",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception as e:
            bot.send_message(
                call.message.chat.id,
                f"❌ No se pudo abrir la bitácora:\n<code>{esc(e)}</code>",
                parse_mode="HTML",
            )
        return

    if call.data in ("nav_stats", "stats_actualizar"):
        responder_callback(call.id, "🔄 Cargando estadísticas...")
        try:
            texto, markup = construir_vista_stats()
            bot.edit_message_text(
                texto,
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
                parse_mode="HTML",
                reply_markup=markup,
            )
        except Exception:
            pass
        return

    if call.data.startswith("dl|"):
        file_id = call.data.split("|", 1)[1]
        responder_callback(call.id, "⏳ Descargando desde Drive...")
        try:
            bot.send_chat_action(call.message.chat.id, "upload_document")
            contenido, nombre, _ = descargar_archivo_memoria(file_id)
            archivo_io = io.BytesIO(contenido)
            archivo_io.name = nombre
            bot.send_document(
                call.message.chat.id,
                archivo_io,
                caption=f"📥 <code>{esc(nombre)}</code>",
                parse_mode="HTML",
            )
        except Exception as e:
            bot.send_message(
                call.message.chat.id,
                f"⚠️ No se pudo enviar el archivo:\n<code>{esc(e)}</code>",
                parse_mode="HTML",
            )
        return

    responder_callback(call.id)

    orig = call.message.reply_to_message

    if call.data == "cancelar":
        if orig and orig.media_group_id:
            obtener_album(str(orig.media_group_id), eliminar=True)
        bot.edit_message_text(
            "❌ Elemento descartado.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    if not orig:
        bot.edit_message_text(
            "⚠️ No se encontró el mensaje original. Reenvíalo nuevamente.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    # --- Flujo de Subcarpetas Dinámicas ---
    if call.data == "back_cat":
        encabezado = (
            "📦 <b>Álbum recibido</b>"
            if orig.media_group_id
            else "📁 <b>Selecciona la carpeta principal</b>"
        )
        bot.edit_message_text(
            f"{encabezado}\n¿En qué carpeta de Drive lo guardamos?",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=teclado_categorias(),
        )
        return

    if call.data.startswith("cat|"):
        categoria = call.data.split("|", 1)[1]
        bot.edit_message_text(
            f"📂 Carpeta seleccionada: <b>{esc(categoria)}</b>\n"
            "Elige guardarlo directamente aquí o dentro de una subcarpeta:",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=teclado_subcarpetas(categoria),
        )
        return

    if call.data.startswith("new_sub|"):
        categoria = call.data.split("|", 1)[1]
        if orig.media_group_id:
            gid = str(orig.media_group_id)
            grupo = obtener_album(gid, eliminar=False)
            payload = {
                "categoria": categoria,
                "media_group_id": gid,
                "etiquetas": grupo.get("etiquetas", []),
            }
        else:
            item_unico = extraer_item_desde_mensaje(orig, indice=1)
            payload = {
                "categoria": categoria,
                "media_group_id": None,
                "items": [item_unico],
                "etiquetas": item_unico.get("etiquetas", []),
            }

        guardar_pendiente_subcarpeta(call.from_user.id, payload)
        bot.edit_message_text(
            f"📁 Creando subcarpeta dentro de <b>{esc(categoria)}</b>...",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
        )
        bot.send_message(
            call.message.chat.id,
            f"📁 Escribe el nombre de la nueva subcarpeta dentro de <b>{esc(categoria)}</b> "
            "(o escribe <b>cancelar</b>):",
            parse_mode="HTML",
            reply_markup=ForceReply(selective=True),
        )
        return

    if call.data.startswith("save_root|") or call.data.startswith("save_sub|"):
        if orig.media_group_id:
            grupo = obtener_album(str(orig.media_group_id), eliminar=True)
            items = grupo.get("items", [])
            tags = grupo.get("etiquetas", [])
        else:
            item_unico = extraer_item_desde_mensaje(orig, indice=1)
            items = [item_unico]
            tags = item_unico.get("etiquetas", [])

        if not items:
            bot.edit_message_text(
                "⚠️ No se encontraron archivos en el lote. Reenvíalos nuevamente.",
                chat_id=call.message.chat.id,
                message_id=call.message.message_id,
            )
            return

        if call.data.startswith("save_root|"):
            categoria = call.data.split("|", 1)[1]
            ejecutar_guardado_items(
                call.message.chat.id,
                call.message.message_id,
                call.from_user,
                items,
                categoria,
                tags,
            )
        else:
            folder_id = call.data.split("|", 1)[1]
            ejecutar_guardado_items(
                call.message.chat.id,
                call.message.message_id,
                call.from_user,
                items,
                "General",
                tags,
                folder_id=folder_id,
            )
        return


@app.route(f"/{WEBHOOK_SECRET}", methods=["POST"])
def telegram_webhook():
    if request.headers.get("content-type") == "application/json":
        json_string = request.get_data().decode("utf-8")
        update = Update.de_json(json_string)
        bot.process_new_updates([update])
        return "", 200
    abort(403)


@app.route("/github-webhook", methods=["POST"])
def github_webhook():
    if not GITHUB_SECRET:
        abort(403)

    firma_header = request.headers.get("X-Hub-Signature-256", "")
    payload = request.get_data()
    firma_esperada = (
        "sha256="
        + hmac.new(
            GITHUB_SECRET.encode("utf-8"), payload, hashlib.sha256
        ).hexdigest()
    )

    if not hmac.compare_digest(firma_header, firma_esperada):
        abort(403)

    evento = request.headers.get("X-GitHub-Event", "")
    if evento == "ping":
        return {"status": "pong"}, 200

    if evento == "push":
        try:
            resultado = subprocess.run(
                ["git", "-C", BASE_DIR, "pull"],
                capture_output=True,
                text=True,
                check=True,
            )
            if os.path.exists(WSGI_PATH):
                os.utime(WSGI_PATH, None)
            return {"status": "ok", "output": resultado.stdout.strip()}, 200
        except subprocess.CalledProcessError as err:
            return {"status": "error", "detail": err.stderr.strip()}, 500

    return {"status": "ignored"}, 200


@app.route("/")
def health_check():
    return "Segundo Cerebro Bot operativo", 200
