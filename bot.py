
import os
import requests

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

def enviar_mensaje(chat_id, mensaje):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    requests.post(
        url,
        json={"chat_id": chat_id, "text": mensaje},
        timeout=20
    ).raise_for_status()

def obtener_mensajes():
    url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
    respuesta = requests.get(url, timeout=20)
    respuesta.raise_for_status()
    return respuesta.json()

def main():
    if not TOKEN:
        raise RuntimeError("Falta TELEGRAM_TOKEN")

    datos = obtener_mensajes()

    for actualizacion in datos.get("result", []):
        mensaje = actualizacion.get("message", {})
        chat = mensaje.get("chat", {})
        texto = mensaje.get("text", "")
        chat_id = chat.get("id")

        if not chat_id:
            continue

        if texto == "/start":
            enviar_mensaje(
                chat_id,
                "🏆 REYES SPORTS INTELLIGENCE\n\n"
                "¡Bienvenido!\n\n"
                "🎾 /tenis - Alertas de tenis\n"
                "🏀 /basket - Análisis de baloncesto\n"
                "📊 /analisis - Centro de análisis\n"
                "💰 /banca - Control de banca\n"
                "ℹ️ /ayuda - Información"
            )

        elif texto == "/tenis":
            enviar_mensaje(chat_id, "🎾 MÓDULO TENIS\nPróximamente conectaremos estadísticas y alertas de break points.")

        elif texto == "/basket":
            enviar_mensaje(chat_id, "🏀 MÓDULO BALONCESTO\nPróximamente conectaremos estadísticas de los partidos.")

        elif texto == "/analisis":
            enviar_mensaje(chat_id, "📊 CENTRO DE ANÁLISIS\nMódulo en construcción.")

        elif texto == "/banca":
            enviar_mensaje(chat_id, "💰 CONTROL DE BANCA\nMódulo en construcción.")

        elif texto == "/ayuda":
            enviar_mensaje(chat_id, "Escribe /start para ver el menú de Reyes Sports Intelligence.")

    ultimo_id = max(
        (u["update_id"] for u in datos.get("result", [])),
        default=None
    )

    if ultimo_id is not None:
        requests.get(
            f"https://api.telegram.org/bot{TOKEN}/getUpdates",
            params={"offset": ultimo_id + 1},
            timeout=20
        ).raise_for_status()

if __name__ == "__main__":
    main()

