
import os
import requests

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
LIVE_API_KEY = os.getenv("LIVE_TENNIS_API_KEY")

BASE_URL = "https://api.livetennisapi.com/api/public/v1"


def enviar_mensaje(chat_id, mensaje):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    respuesta = requests.post(
        url,
        json={"chat_id": chat_id, "text": mensaje},
        timeout=20
    )
    respuesta.raise_for_status()


def obtener_mensajes():
    url = f"https://api.telegram.org/bot{TOKEN}/getUpdates"
    respuesta = requests.get(url, timeout=20)
    respuesta.raise_for_status()
    return respuesta.json()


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

    sets = score.get("sets")
    games = score.get("games")
    points = score.get("points")
    server = score.get("server")

    texto = f"Sets: {sets}\n"

    if games is not None:
        texto += f"Juegos: {games}\n"

    if points is not None:
        texto += f"Puntos: {points}\n"

    if server in (1, 2):
        texto += f"Saca: jugador {server}\n"

    if score.get("stale") is True:
        texto += "⚠️ Marcador posiblemente desactualizado\n"

    return texto


def consultar_tenis(chat_id):
    try:
        partidos = obtener_partidos_en_vivo()

        if not partidos:
            enviar_mensaje(
                chat_id,
                "🎾 No hay partidos en vivo disponibles en este momento."
            )
            return

        enviar_mensaje(
            chat_id,
            f"🎾 REYES SPORTS INTELLIGENCE\n"
            f"Partidos en vivo encontrados: {len(partidos)}"
        )

        for partido in partidos[:15]:
            jugadores = partido.get("players") or {}
            p1 = jugadores.get("p1") or {}
            p2 = jugadores.get("p2") or {}

            nombre1 = p1.get("name", "Jugador 1")
            nombre2 = p2.get("name", "Jugador 2")

            score = partido.get("score")

            mensaje = (
                f"🎾 {nombre1} vs {nombre2}\n"
                f"🏆 {partido.get('tournament', 'Torneo no disponible')}\n"
                f"Estado: {partido.get('status', 'live')}\n"
                f"{formato_marcador(score)}"
            )

            enviar_mensaje(chat_id, mensaje)

    except requests.HTTPError as error:
        detalle = ""
        if error.response is not None:
            detalle = error.response.text[:500]

        enviar_mensaje(
            chat_id,
            f"⚠️ Error consultando Live Tennis API.\n{detalle}"
        )

    except Exception as error:
        enviar_mensaje(
            chat_id,
            f"⚠️ Error: {str(error)[:400]}"
        )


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
                "🎾 /tenis - Partidos en vivo\n"
                "🏀 /basket - Análisis de baloncesto\n"
                "📊 /analisis - Centro de análisis\n"
                "💰 /banca - Control de banca\n"
                "ℹ️ /ayuda - Información"
            )

        elif texto == "/tenis":
            consultar_tenis(chat_id)

        elif texto == "/basket":
            enviar_mensaje(
                chat_id,
                "🏀 MÓDULO BALONCESTO\nEn construcción."
            )

        elif texto == "/analisis":
            enviar_mensaje(
                chat_id,
                "📊 CENTRO DE ANÁLISIS\nEn construcción."
            )

        elif texto == "/banca":
            enviar_mensaje(
                chat_id,
                "💰 CONTROL DE BANCA\nEn construcción."
            )

        elif texto == "/ayuda":
            enviar_mensaje(
                chat_id,
                "Escribe /start para ver el menú."
            )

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

