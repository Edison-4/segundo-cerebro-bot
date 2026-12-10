import hashlib
import hmac
import html
import io
import json
import os
import re
import subprocess
from datetime import datetime
import telebot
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

PROMPT_BUSQUEDA = (
    "🔎 Escribe la palabra clave o #etiqueta que deseas buscar en Google Drive "
    "(o escribe <b>cancelar</b>):"
)

# threaded=False es obligatorio en PythonAnywhere para evitar conflictos en WSGI
bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)


def esc(texto) -> str:
    return html.escape(str(texto or ""))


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


def texto_menu_inicio(user_id: int) -> str:
    ayuda_admin = (
        "\n• <code>/usuarios</code> — Ver o revocar accesos"
        if es_admin(user_id)
        else ""
    )
    return (
        "🧠 <b>Segundo Cerebro conectado a Google Drive</b>\n\n"
        "Reenvíame cualquier <b>PDF, documento, imagen, video, audio (.mp3), enlace o nota</b> "
        "(puedes añadir <code>#etiquetas</code>) y elige en qué carpeta guardarlo.\n\n"
        "<b>Accesos rápidos y comandos:</b>\n"
        "• <code>/buscar palabra o #etiqueta</code> — Buscar y descargar desde Drive\n"
        "• <code>/stats</code> — Ver resumen de archivos en Drive"
        f"{ayuda_admin}"
    )


def teclado_menu_inicio(user_id: int) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("🔎 Buscar en Drive", callback_data="nav_buscar"),
        InlineKeyboardButton("📊 Estadísticas", callback_data="nav_stats"),
    )
    if es_admin(user_id):
        markup.row(
            InlineKeyboardButton("👥 Usuarios", callback_data="nav_usuarios"),
            InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
        )
    else:
        markup.row(
            InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
        )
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
    markup.row(
        InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
    )

    return texto, markup


def construir_vista_stats():
    stats = obtener_estadisticas_drive()
    iconos_cat = {
        "Estudio": "📂",
        "Finanzas": "🧾",
        "Ideas": "💡",
        "Recursos": "🔗",
    }

    lineas = [
        "📊 <b>Estadísticas de Segundo Cerebro Bot</b>\n",
        f"📦 <b>Total de archivos:</b> {stats['total_archivos']}",
        f"💾 <b>Espacio ocupado en Drive:</b> {formatear_tamano(stats['total_bytes'])}\n",
        "<b>Desglose por carpeta:</b>",
    ]

    for cat, datos in stats["por_categoria"].items():
        icono = iconos_cat.get(cat, "📁")
        cant = datos["cantidad"]
        peso = formatear_tamano(datos["bytes"])
        lineas.append(f"{icono} <b>{esc(cat)}:</b> {cant} archivo(s) ({peso})")

    if stats["por_usuario"]:
        lineas.append("\n<b>Aportes por usuario:</b>")
        autores_ordenados = sorted(
            stats["por_usuario"].items(), key=lambda x: x[1], reverse=True
        )
        for autor, cant in autores_ordenados:
            lineas.append(f"• {esc(autor)}: {cant} archivo(s)")

    markup = InlineKeyboardMarkup()
    markup.row(
        InlineKeyboardButton("🔄 Actualizar", callback_data="stats_actualizar"),
        InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
    )
    markup.row(
        InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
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
    nav_markup.row(
        InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
    )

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

        lineas = [
            f"🔎 <b>Resultados para</b> <code>{esc(termino)}</code>:\n"
            "<i>Toca el nombre para abrir en Drive o el botón inferior para recibirlo aquí:</i>\n"
        ]
        markup = InlineKeyboardMarkup(row_width=1)

        for i, item in enumerate(resultados, start=1):
            nombre_raw = item.get("name", "Sin nombre")
            nombre = esc(nombre_raw)
            categoria = esc(item.get("categoria", "General"))
            enlace = item.get("webViewLink", "")
            file_id = item.get("id", "")

            lineas.append(
                f'{i}. 📁 <b>[{categoria}]</b> <a href="{enlace}">{nombre}</a>'
            )

            nombre_boton = (
                nombre_raw if len(nombre_raw) <= 28 else nombre_raw[:25] + "..."
            )
            if file_id:
                markup.add(
                    InlineKeyboardButton(
                        f"📥 {i}. {nombre_boton}",
                        callback_data=f"dl|{file_id}",
                    )
                )

        markup.row(
            InlineKeyboardButton("🔎 Nueva búsqueda", callback_data="nav_buscar"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )
        markup.row(
            InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
        )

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
            "✅ <b>Acceso concedido.</b>\n\n"
            + texto_menu_inicio(message.from_user.id),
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


@bot.message_handler(commands=["stats"])
def handle_stats(message):
    if not esta_autorizado(message.from_user.id):
        bot.reply_to(
            message,
            "🔒 No tienes acceso activo. Ingresa <code>/acceso TU_CLAVE</code>.",
            parse_mode="HTML",
        )
        return

    espera = bot.reply_to(
        message,
        "⏳ Calculando estadísticas en Google Drive...",
    )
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
        bot.reply_to(message, "⚠️ El archivo supera el límite de 20 MB permitido por Telegram.")
        return

    etiquetas = extraer_etiquetas(message.caption)
    info_tags = (
        f"\nEtiquetas: {' '.join(f'<code>{esc(t)}</code>' for t in etiquetas)}"
        if etiquetas
        else ""
    )

    bot.reply_to(
        message,
        f"📄 Documento recibido: <code>{esc(doc.file_name)}</code>{info_tags}\n"
        "¿En qué carpeta de Drive lo guardamos?",
        parse_mode="HTML",
        reply_markup=teclado_categorias(),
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

    etiquetas = extraer_etiquetas(message.caption)
    info_tags = (
        f"\nEtiquetas: {' '.join(f'<code>{esc(t)}</code>' for t in etiquetas)}"
        if etiquetas
        else ""
