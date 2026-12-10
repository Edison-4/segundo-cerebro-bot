import os
import re
from datetime import datetime
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, Update
from flask import Flask, request, abort
from drive_service import subir_archivo_memoria

TOKEN = os.environ.get("BOT_TOKEN")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "ruta_secreta_cerebro_2026")
MAX_FILE_BYTES = 20 * 1024 * 1024  # Límite de 20 MB de la API de bots de Telegram

bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)


def extraer_etiquetas(texto: str) -> list:
    if not texto:
        return []
    return re.findall(r"#\w+", texto)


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


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    bot.reply_to(
        message,
        "🧠 *Segundo Cerebro conectado a Google Drive*\n\n"
        "Reenvíame cualquier **PDF, documento, imagen, enlace o nota** "
        "(puedes añadir `#etiquetas` en el mensaje) y elige la carpeta donde guardarlo.",
        parse_mode="Markdown",
    )


@bot.message_handler(content_types=["document"])
def handle_document(message):
    doc = message.document
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        bot.reply_to(message, "⚠️ El archivo supera el límite de 20 MB permitido por Telegram.")
        return

    etiquetas = extraer_etiquetas(message.caption)
    info_tags = f"\nEtiquetas: {' '.join(etiquetas)}" if etiquetas else ""

    bot.reply_to(
        message,
        f"📄 Documento recibido: `{doc.file_name}`{info_tags}\n¿En qué carpeta de Drive lo guardamos?",
        parse_mode="Markdown",
        reply_markup=teclado_categorias(),
    )


@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    etiquetas = extraer_etiquetas(message.caption)
    info_tags = f"\nEtiquetas: {' '.join(etiquetas)}" if etiquetas else ""

    bot.reply_to(
        message,
        f"🖼️ Imagen recibida{info_tags}\n¿En qué carpeta de Drive la guardamos?",
        parse_mode="Markdown",
        reply_markup=teclado_categorias(),
    )


@bot.message_handler(content_types=["text"])
def handle_text(message):
    texto = message.text.strip()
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
        f"⏳ Subiendo a *Segundo Cerebro Bot / {categoria}*...",
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        parse_mode="Markdown",
    )

    try:
        if orig.document:
            nombre = orig.document.file_name or f"documento_{orig.message_id}"
            mime_type = orig.document.mime_type or "application/octet-stream"
            file_info = bot.get_file(orig.document.file_id)
            contenido = bot.download_file(file_info.file_path)
            etiquetas = extraer_etiquetas(orig.caption)
            tipo = "Documento"

        elif orig.photo:
            foto = orig.photo[-1]
            fecha_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            nombre = f"imagen_{fecha_str}.jpg"
            mime_type = "image/jpeg"
            file_info = bot.get_file(foto.file_id)
            contenido = bot.download_file(file_info.file_path)
            etiquetas = extraer_etiquetas(orig.caption)
            tipo = "Imagen"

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

        archivo_drive = subir_archivo_memoria(
            contenido, nombre, mime_type, categoria, etiquetas
        )
        tags_texto = " ".join(etiquetas) if etiquetas else "Sin etiquetas"
        enlace_drive = archivo_drive.get("webViewLink", "")

        bot.edit_message_text(
            f"✅ *Guardado en Google Drive*\n\n"
            f"📁 Carpeta: `Segundo Cerebro Bot / {categoria}`\n"
            f"📄 Archivo: `{archivo_drive.get('name', nombre)}`\n"
            f"🏷️ Etiquetas: {tags_texto}\n"
            f"🔗 [Abrir en Google Drive]({enlace_drive})",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="Markdown",
            disable_web_page_preview=True,
        )

    except Exception as e:
        bot.edit_message_text(
            f"❌ Error al subir a Google Drive:\n`{str(e)}`",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="Markdown",
        )


@app.route(f"/{WEBHOOK_SECRET}", methods=["POST"])
def telegram_webhook():
    if request.headers.get("content-type") == "application/json":
        json_string = request.get_data().decode("utf-8")
        update = Update.de_json(json_string)
        bot.process_new_updates([update])
        return "", 200
    abort(403)


@app.route("/")
def health_check():
    return "Segundo Cerebro Bot operativo", 200