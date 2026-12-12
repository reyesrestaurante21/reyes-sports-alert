from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes
import os

TOKEN = os.getenv("TELEGRAM_TOKEN")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🏆 Bienvenido a Reyes Sports Intelligence.\n\n"
        "Tu sistema de seguimiento deportivo está activo.\n"
        "Usa /ayuda para ver los comandos."
    )

async def ayuda(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "📊 COMANDOS DISPONIBLES\n\n"
        "/start - Iniciar bot\n"
        "/ayuda - Ver comandos\n"
        "/balance - Consultar balance\n"
        "/historial - Ver historial"
    )

def main():
    if not TOKEN:
        raise RuntimeError("Falta configurar TELEGRAM_TOKEN")

    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("ayuda", ayuda))
    app.run_polling()

if __name__ == "__main__":
    main()
