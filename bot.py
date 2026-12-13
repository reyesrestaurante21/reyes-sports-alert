
import os
import time
import requests

TOKEN = os.getenv("TELEGRAM_TOKEN")
LIVE_API_KEY = os.getenv("LIVE_TENNIS_API_KEY")

BASE_URL = "https://api.livetennisapi.com/api/public/v1"
TELEGRAM_URL = f"https://api.telegram.org/bot{TOKEN}"


def enviar_mensaje(chat_id, mensaje):
    respuesta = requests.post(
        f"{TELEGRAM_URL}/sendMessage",
        json={"chat_id": chat_id, "text": mensaje},
        timeout=20
    )
    respuesta.raise_for_status()


def obtener_partidos_en_vivo():
    if not LIVE_API_KEY:
        raise RuntimeError("Falta LIVE_TENNIS_API_KEY")

    respuesta = requests.get(
        f"{BASE_URL}/matches",
        headers={"X-API-Key": LIVE_API_KEY},
        params={"status": "live", "limit": 50},
        timeout=25
    )
    respuesta.raise_for_status()

    datos = respuesta.json()
    return datos.get("data", [])


def formato_marcador(score):
    if not score:
        return "Marcador no disponible"

    texto = f"Sets: {score.get('sets')}\n"

    if score.get("games") is not None:
        texto += f"Juegos: {score['games']}\n"

    if score.get("points") is not None:
        texto += f"Puntos: {score['points']}\n"

    if score.get("server") in (1, 2):
        texto += f"Saca: jugador {score['server']}\n"

    if score.get("stale") is True:
        texto += "⚠️ Marcador posiblemente desactualizado\n"

    return texto


def consultar_tenis(chat_id):
    try:
        partidos = obtener_partidos_en_vivo()

        if not partidos:
            enviar_mensaje(
                chat_id,
                "🎾 No hay partidos en vivo disponibles."
            )
            return

        enviar_mensaje(
            chat_id,
            f"🏆 REYES SPORTS INTELLIGENCE\n"
            f"Partidos encontrados: {len(partidos)}"
        )

        for partido in partidos[:15]:
            jugadores = partido.get("players") or {}
            p1 = jugadores.get("p1") or {}
            p2 = jugadores.get("p2") or {}

            nombre1 = p1.get("name", "Jugador 1")
            nombre2 = p2.get("name", "Jugador 2")

            mensaje = (
                f"🎾 {nombre1} vs {nombre2}\n"
                f"🏆 {partido.get('tournament', 'Torneo no disponible')}\n"
                f"Estado: {partido.get('status', 'live')}\n"
                f"{formato_marcador(partido.get('score'))}"
            )

            enviar_mensaje(chat_id, mensaje)

    except requests.RequestException as error:
        enviar_mensaje(
            chat_id,
            f"⚠️ Error de conexión consultando tenis:\n{str(error)[:300]}"
        )

    except Exception as error:
        enviar_mensaje(
            chat_id,
            f"⚠️ Error: {str(error)[:300]}"
        )


def procesar_mensaje(mensaje):
    chat_id = mensaje.get("chat", {}).get("id")
    texto = mensaje.get("text", "").strip()

    if not chat_id:
        return

    comando = texto.split()[0].split("@")[0].lower() if texto else ""

    if comando == "/start":
        enviar_mensaje(
            chat_id,
            "🏆 REYES SPORTS INTELLIGENCE\n\n"
            "¡Bienvenido!\n\n"
            "🎾 /tenis - Partidos en vivo\n"
            "🏀 /basket - Baloncesto\n"
            "📊 /analisis - Centro de análisis\n"
            "💰 /banca - Control de banca\n"
            "ℹ️ /ayuda - Información"
        )

    elif comando == "/tenis":
        consultar_tenis(chat_id)

    elif comando == "/basket":
        enviar_mensaje(chat_id, "🏀 Módulo baloncesto en construcción.")

    elif comando == "/analisis":
        enviar_mensaje(chat_id, "📊 Centro de análisis en construcción.")

    elif comando == "/banca":
        enviar_mensaje(chat_id, "💰 Control de banca en construcción.")

    elif comando == "/ayuda":
        enviar_mensaje(
            chat_id,
            "Comandos disponibles:\n"
            "/start\n/tenis\n/basket\n/analisis\n/banca"
        )

    else:
        enviar_mensaje(
            chat_id,
            "No reconozco ese comando. Escribe /ayuda."
        )


def main():
    if not TOKEN:
        raise RuntimeError("Falta TELEGRAM_TOKEN")

    print("🏆 REYES SPORTS INTELLIGENCE ACTIVADO")

    # Telegram no permite getUpdates si hay un webhook activo.
    requests.post(
        f"{TELEGRAM_URL}/deleteWebhook",
        json={"drop_pending_updates": False},
        timeout=20
    ).raise_for_status()

    offset = None

    while True:
        try:
            parametros = {"timeout": 30}

            if offset is not None:
                parametros["offset"] = offset

            respuesta = requests.get(
                f"{TELEGRAM_URL}/getUpdates",
                params=parametros,
                timeout=40
            )
            respuesta.raise_for_status()

            datos = respuesta.json()

            if not datos.get("ok"):
                raise RuntimeError(str(datos))

            for actualizacion in datos.get("result", []):
                offset = actualizacion["update_id"] + 1

                mensaje = actualizacion.get("message")

                if mensaje:
                    try:
                        procesar_mensaje(mensaje)
                    except Exception as error:
                        print(f"Error procesando mensaje: {error}")

        except requests.RequestException as error:
            print(f"Error de conexión: {error}")
            time.sleep(5)

        except Exception as error:
            print(f"Error general: {error}")
            time.sleep(5)


if __name__ == "__main__":
    main()

