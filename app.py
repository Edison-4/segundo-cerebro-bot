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


def texto_menu_inicio(user_id: int) -> str:
    ayuda_admin = (
        "\n• <code>/usuarios</code> — Ver o revocar accesos"
        "\n• <code>/limpiar</code> — Vaciar carpetas de Drive o registros"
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


def construir_vista_limpiar():
    texto = (
        "🧹 <b>Panel de Limpieza y Mantenimiento</b>\n\n"
        "Selecciona qué deseas limpiar:\n"
        "• Los archivos de Drive se envían a la <b>Papelera</b> (recuperables por 30 días).\n"
        "• El registro de errores se vacía en el servidor."
    )
    markup = InlineKeyboardMarkup()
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
        InlineKeyboardButton("🧹 Limpiar error.log", callback_data="clean_log_ask")
    )
    markup.row(
        InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        InlineKeyboardButton("✖️ Cerrar", callback_data="nav_cerrar"),
    )
    return texto, markup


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

    info_tags = formatear_tags(extraer_etiquetas(message.caption))
    bot.reply_to(
        message,
        f"📄 Documento recibido: <code>{esc(doc.file_name)}</code>{info_tags}\n¿En qué carpeta de Drive lo guardamos?",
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

    info_tags = formatear_tags(extraer_etiquetas(message.caption))
    bot.reply_to(
        message,
        f"🖼️ Imagen recibida{info_tags}\n¿En qué carpeta de Drive la guardamos?",
        parse_mode="HTML",
        reply_markup=teclado_categorias(),
    )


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

    info_tags = formatear_tags(extraer_etiquetas(message.caption))
    bot.reply_to(
        message,
        f"🎬 Video recibido{info_tags}\n¿En qué carpeta de Drive lo guardamos?",
        parse_mode="HTML",
        reply_markup=teclado_categorias(),
    )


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

    info_tags = formatear_tags(extraer_etiquetas(message.caption))
    icono = "🎵 Audio" if message.audio else "🎙️ Nota de voz"
    bot.reply_to(
        message,
        f"{icono} recibido{info_tags}\n¿En qué carpeta de Drive lo guardamos?",
        parse_mode="HTML",
        reply_markup=teclado_categorias(),
    )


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

    if message.reply_to_message and "deseas buscar en Google Drive" in (
        message.reply_to_message.text or ""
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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador puede revocar.", show_alert=True
            )
            return

        uid_a_revocar = call.data.split("|", 1)[1]
        eliminar_autorizado(uid_a_revocar)
        bot.answer_callback_query(call.id, "✅ Acceso revocado.")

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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        bot.answer_callback_query(call.id, "🔄 Lista actualizada.")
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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        bot.answer_callback_query(call.id)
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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        bot.answer_callback_query(call.id)
        texto, markup = construir_vista_limpiar()
        bot.edit_message_text(
            texto,
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if call.data.startswith("clean_ask|"):
        if not es_admin(call.from_user.id):
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        objetivo = call.data.split("|", 1)[1]
        etiqueta = (
            "TODAS las carpetas de Segundo Cerebro Bot"
            if objetivo == "TODAS"
            else f"la carpeta {objetivo}"
        )
        bot.answer_callback_query(call.id)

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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        objetivo = call.data.split("|", 1)[1]
        bot.answer_callback_query(call.id, "⏳ Procesando limpieza...")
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

    if call.data == "clean_log_ask":
        if not es_admin(call.from_user.id):
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        bot.answer_callback_query(call.id)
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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador.", show_alert=True
            )
            return

        bot.answer_callback_query(call.id)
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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador puede eliminar.", show_alert=True
            )
            return

        file_id = call.data.split("|", 1)[1]
        bot.answer_callback_query(call.id)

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
            bot.answer_callback_query(
                call.id, "⛔ Solo el administrador puede eliminar.", show_alert=True
            )
            return

        file_id = call.data.split("|", 1)[1]
        bot.answer_callback_query(call.id, "⏳ Enviando a papelera...")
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
        bot.answer_callback_query(call.id, "Eliminación cancelada.")
        bot.edit_message_text(
            "✅ Eliminación cancelada.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    # --- Acciones para usuarios autorizados ---
    if not esta_autorizado(call.from_user.id):
        bot.answer_callback_query(
            call.id, "⛔ Acceso no autorizado.", show_alert=True
        )
        return

    if call.data == "nav_inicio":
        bot.answer_callback_query(call.id)
        bot.edit_message_text(
            texto_menu_inicio(call.from_user.id),
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=teclado_menu_inicio(call.from_user.id),
        )
        return

    if call.data in ("nav_cerrar", "usr_cerrar", "stats_cerrar"):
        bot.answer_callback_query(call.id, "Panel cerrado.")
        bot.edit_message_text(
            "✅ Panel cerrado.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    if call.data == "nav_buscar":
        bot.answer_callback_query(call.id)
        bot.send_message(
            call.message.chat.id,
            PROMPT_BUSQUEDA,
            parse_mode="HTML",
            reply_markup=ForceReply(selective=True),
        )
        return

    if call.data in ("nav_stats", "stats_actualizar"):
        bot.answer_callback_query(call.id, "🔄 Cargando estadísticas...")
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
        bot.answer_callback_query(call.id, "⏳ Descargando desde Drive...")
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

    bot.answer_callback_query(call.id)

    if call.data == "cancelar":
        bot.edit_message_text(
            "❌ Elemento descartado.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    orig = call.message.reply_to_message
    if not orig:
        bot.edit_message_text(
            "⚠️ No se encontró el mensaje original. Reenvíalo nuevamente.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
        return

    categoria = call.data.split("|", 1)[1]
    bot.edit_message_text(
        f"⏳ Subiendo a <b>Segundo Cerebro Bot / {esc(categoria)}</b>...",
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        parse_mode="HTML",
    )

    try:
        if orig.document:
            nombre = orig.document.file_name or f"documento_{orig.message_id}"
            mime_type = orig.document.mime_type or "application/octet-stream"
            file_info = bot.get_file(orig.document.file_id)
            contenido = bot.download_file(file_info.file_path)
            etiquetas = extraer_etiquetas(orig.caption)

        elif orig.photo:
            foto = orig.photo[-1]
            fecha_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            nombre = f"imagen_{fecha_str}.jpg"
            mime_type = "image/jpeg"
            file_info = bot.get_file(foto.file_id)
            contenido = bot.download_file(file_info.file_path)
            etiquetas = extraer_etiquetas(orig.caption)

        elif orig.video or orig.video_note:
            media_obj = orig.video or orig.video_note
            fecha_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            nombre = getattr(media_obj, "file_name", None) or f"video_{fecha_str}.mp4"
            mime_type = getattr(media_obj, "mime_type", None) or "video/mp4"
            file_info = bot.get_file(media_obj.file_id)
            contenido = bot.download_file(file_info.file_path)
            etiquetas = extraer_etiquetas(orig.caption)

        elif orig.audio or orig.voice:
            media_obj = orig.audio or orig.voice
            fecha_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            if orig.audio:
                nombre = orig.audio.file_name or f"audio_{fecha_str}.mp3"
                mime_type = orig.audio.mime_type or "audio/mpeg"
            else:
                nombre = f"nota_voz_{fecha_str}.ogg"
                mime_type = orig.voice.mime_type or "audio/ogg"
            file_info = bot.get_file(media_obj.file_id)
            contenido = bot.download_file(file_info.file_path)
            etiquetas = extraer_etiquetas(orig.caption)

        else:
            texto = (orig.text or "").strip()
            es_enlace = bool(re.search(r"https?://\S+", texto))
            tipo = "Enlace" if es_enlace else "Nota"
            fecha_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            nombre = f"{tipo.lower()}_{fecha_str}.txt"
            mime_type = "text/plain"
            etiquetas = extraer_etiquetas(texto)
            cuerpo = (
                f"Tipo: {tipo}\n"
                f"Fecha: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"Etiquetas: {' '.join(etiquetas) if etiquetas else 'Sin etiquetas'}\n\n"
                f"{texto}\n"
            )
            contenido = cuerpo.encode("utf-8")

        autor_nombre = (
            call.from_user.first_name or call.from_user.username or "Usuario"
        )
        archivo_drive = subir_archivo_memoria(
            contenido,
            nombre,
            mime_type,
            categoria,
            etiquetas,
            user_id=call.from_user.id,
            user_name=autor_nombre,
        )
        tags_texto = formatear_tags(etiquetas, prefijo_salto=False)
        enlace_drive = archivo_drive.get("webViewLink", "")
        nombre_final = esc(archivo_drive.get("name", nombre))

        markup_exito = InlineKeyboardMarkup()
        markup_exito.row(
            InlineKeyboardButton("📊 Estadísticas", callback_data="nav_stats"),
            InlineKeyboardButton("🔙 Inicio", callback_data="nav_inicio"),
        )

        bot.edit_message_text(
            f"✅ <b>Guardado en Google Drive</b>\n\n"
            f"📁 Carpeta: <code>Segundo Cerebro Bot / {esc(categoria)}</code>\n"
            f"📄 Archivo: <code>{nombre_final}</code>\n"
            f"🏷️ Etiquetas: {tags_texto}\n"
            f'🔗 <a href="{enlace_drive}">Abrir en Google Drive</a>',
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
            reply_markup=markup_exito,
            disable_web_page_preview=True,
        )

    except Exception as e:
        bot.edit_message_text(
            f"❌ Error al subir a Google Drive:\n<code>{esc(e)}</code>",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML",
        )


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
