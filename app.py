import os
import re
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton, Update
from flask import Flask, request, abort
from drive_service import guardar_en_drive_pendiente

TOKEN = os.environ.get("BOT_TOKEN")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "ruta_secreta_cerebro_2026")
MAX_FILE_BYTES = 20 * 1024 * 1024  # Límite de 20 MB de la API de bots de Telegram

# threaded=False es obligatorio en PythonAnywhere para evitar conflictos en WSGI
bot = telebot.TeleBot(TOKEN, threaded=False)
app = Flask(__name__)


def extraer_etiquetas(texto: str) -> list:
    if not texto:
        return []
    return re.findall(r"#\w+", texto)


def teclado_categorias(tipo: str, nombre_corto: str) -> InlineKeyboardMarkup:
    markup = InlineKeyboardMarkup(row_width=2)
    # callback_data tiene un límite de 64 bytes en Telegram
    resumen = nombre_corto[:25]
    markup.add(
        InlineKeyboardButton("📂 Estudio", callback_data=f"cat|Estudio|{tipo}|{resumen}"),
        InlineKeyboardButton("🧾 Finanzas", callback_data=f"cat|Finanzas|{tipo}|{resumen}"),
        InlineKeyboardButton("💡 Ideas", callback_data=f"cat|Ideas|{tipo}|{resumen}"),
        InlineKeyboardButton("🔗 Recursos", callback_data=f"cat|Recursos|{tipo}|{resumen}"),
        InlineKeyboardButton("🗑️ Descartar", callback_data="cancelar")
    )
    return markup


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    bot.reply_to(
        message,
        "🧠 *Segundo Cerebro activo*\n\n"
        "Reenvíame cualquier **PDF, documento, imagen, enlace o nota** "
        "(puedes añadir `#etiquetas` en el mensaje) y elige en qué carpeta de Drive guardarlo.",
        parse_mode="Markdown"
    )


@bot.message_handler(content_types=["document"])
def handle_document(message):
    doc = message.document
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        bot.reply_to(message, "⚠️ El archivo supera el límite de 20 MB permitido por Telegram.")
        return

    etiquetas = extraer_etiquetas(message.caption)
    info_tags = f"\nEtiquetas detectadas: {' '.join(etiquetas)}" if etiquetas else ""

    bot.reply_to(
        message,
        f"📄 Documento recibido: `{doc.file_name}`{info_tags}\n¿En qué carpeta lo guardamos?",
        parse_mode="Markdown",
        reply_markup=teclado_categorias("Documento", doc.file_name)
    )


@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    etiquetas = extraer_etiquetas(message.caption)
    nombre_foto = f"imagen_{message.message_id}.jpg"
    info_tags = f"\nEtiquetas detectadas: {' '.join(etiquetas)}" if etiquetas else ""

    bot.reply_to(
        message,
        f"🖼️ Imagen recibida (`{nombre_foto}`){info_tags}\n¿En qué carpeta la guardamos?",
        parse_mode="Markdown",
        reply_markup=teclado_categorias("Imagen", nombre_foto)
    )


@bot.message_handler(content_types=["text"])
def handle_text(message):
    texto = message.text.strip()
    es_enlace = bool(re.search(r"https?://\S+", texto))
    tipo = "Enlace" if es_enlace else "Nota"
    icono = "🔗" if es_enlace else "📝"

    bot.reply_to(
        message,
        f"{icono} {tipo} recibido.\n¿Cómo quieres archivarlo?",
        reply_markup=teclado_categorias(tipo, texto)
    )


@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
    bot.answer_callback_query(call.id)

    if call.data == "cancelar":
        bot.edit_message_text(
            "❌ Elemento descartado.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id
        )
        return

    _, categoria, tipo, nombre = call.data.split("|", 3)
    etiquetas = extraer_etiquetas(call.message.reply_to_message.text or call.message.reply_to_message.caption or "")
    resultado = guardar_en_drive_pendiente(tipo, nombre, categoria, etiquetas)

    bot.edit_message_text(
        f"✅ *Registrado*\n\n{resultado}",
        chat_id=call.message.chat.id,
        message_id=call.message.message_id,
        parse_mode="Markdown"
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