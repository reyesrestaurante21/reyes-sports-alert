import os
import requests

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

def enviar_mensaje(mensaje):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Faltan las credenciales de Telegram")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    respuesta = requests.post(
        url,
        json={"chat_id": CHAT_ID, "text": mensaje},
        timeout=20
    )
    respuesta.raise_for_status()

def main():
    enviar_mensaje(
        "🏆 REYES SPORTS INTELLIGENCE\n\n"
        "¡Conexión de prueba exitosa!\n"
        "El sistema está preparado para sus próximas pruebas."
    )

if __name__ == "__main__":
    main()
