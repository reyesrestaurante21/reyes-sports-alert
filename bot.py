
import os
import time
import requests

TOKEN = os.getenv("TELEGRAM_TOKEN")
LIVE_API_KEY = os.getenv("LIVE_TENNIS_API_KEY")

BASE_URL = "https://api.livetennisapi.com/api/public/v1"
TELEGRAM_URL = f"https://api.telegram.org/bot{TOKEN}"

CHAT_IDS = set()
PLAYER_CACHE = {}
ALERTAS_ENVIADAS = set()

INTERVALO_REVISION = 30
DIFERENCIA_MINIMA = 100
DIFERENCIA_MAXIMA = 500


def api_get(endpoint, params=None):
    respuesta = requests.get(
        f"{BASE_URL}/{endpoint}",
        headers={"X-API-Key": LIVE_API_KEY},
        params=params or {},
        timeout=25
    )
    respuesta.raise_for_status()
    return respuesta.json()


def enviar_mensaje(chat_id, mensaje):
    respuesta = requests.post(
        f"{TELEGRAM_URL}/sendMessage",
        json={"chat_id": chat_id, "text": mensaje},
        timeout=20
    )
    respuesta.raise_for_status()


def enviar_a_todos(mensaje):
    for chat_id in list(CHAT_IDS):
        try:
            enviar_mensaje(chat_id, mensaje)
        except Exception as error:
            print(f"Error enviando alerta: {error}")


def obtener_partidos_en_vivo():
    datos = api_get(
        "matches",
        {"status": "live", "limit": 100}
    )
    return datos.get("data", [])


def obtener_jugador(player_id):
    ahora = time.time()

    if player_id in PLAYER_CACHE:
        perfil, guardado = PLAYER_CACHE[player_id]
        if ahora - guardado < 21600:
            return perfil

    perfil = api_get(f"players/{player_id}")
    PLAYER_CACHE[player_id] = (perfil, ahora)

    return perfil


def ranking_valido(perfil):
    ranking = perfil.get("ranking")
    estado = str(perfil.get("ranking_status") or "").lower()

    if not isinstance(ranking, (int, float)):
        return False

    if ranking <= 0:
        return False

    if estado in ("unranked", "unverified", "inactive"):
        return False

    return True


def identificar_no_favorito(p1, p2):
    try:
        perfil1 = obtener_jugador(p1.get("id"))
        perfil2 = obtener_jugador(p2.get("id"))

        if not ranking_valido(perfil1):
            return None

        if not ranking_valido(perfil2):
            return None

        r1 = perfil1["ranking"]
        r2 = perfil2["ranking"]

        diferencia = abs(r1 - r2)

        if not (DIFERENCIA_MINIMA <= diferencia <= DIFERENCIA_MAXIMA):
            return None

        if r1 > r2:
            return {
                "id": p1["id"],
                "nombre": p1.get("name"),
                "ranking": r1,
                "diferencia": diferencia
            }

        return {
            "id": p2["id"],
            "nombre": p2.get("name"),
            "ranking": r2,
            "diferencia": diferencia
        }

    except Exception as error:
        print(f"Error analizando rankings: {error}")
        return None


def es_break_point(score):
    if not score:
        return None

    if score.get("stale") is not False:
        return None

    edad = score.get("age_seconds")

    if not isinstance(edad, (int, float)) or edad > 120:
        return None

    observada = score.get("observed_age_seconds")

    if observada is not None:
        if observada > 120:
            return None

    if score.get("verdict") in (
        "withdrawn", "deferred", "withheld"
    ):
        return None

    if score.get("is_tiebreak") is True:
        return None

    puntos = score.get("points")
    servidor = score.get("server")

    if not isinstance(puntos, list) or len(puntos) != 2:
        return None

    if servidor not in (1, 2):
        return None

    if puntos[0] is None or puntos[1] is None:
        return None

    def valor(p):
        p = str(p).upper()

        if p in ("0", "15", "30", "40"):
            return {"0": 0, "15": 1, "30": 2, "40": 3}[p]

        if p in ("AD", "A"):
            return 4

        return None

    v1 = valor(puntos[0])
    v2 = valor(puntos[1])

    if v1 is None or v2 is None:
        return None

    receptor = 2 if servidor == 1 else 1
    puntos_receptor = v2 if receptor == 2 else v1
    puntos_servidor = v1 if servidor == 1 else v2

    break_point = (
        puntos_receptor == 3 and puntos_servidor < 3
    ) or (
        puntos_receptor == 4 and puntos_servidor == 3
    )

    if break_point:
        return receptor

    return None


def clave_alerta(partido, score, receptor):
    return (
        partido.get("id"),
        receptor,
        str(score.get("sets")),
        str(score.get("games")),
        str(score.get("points")),
        str(score.get("server"))
    )


def analizar_partido(partido):
    if partido.get("status") != "live":
        return

    jugadores = partido.get("players") or {}
    p1 = jugadores.get("p1") or {}
    p2 = jugadores.get("p2") or {}

    if not p1.get("id") or not p2.get("id"):
        return

    score = partido.get("score")

    receptor = es_break_point(score)

    if receptor is None:
        return

    no_favorito = identificar_no_favorito(p1, p2)

    if not no_favorito:
        return

    jugador_receptor = p1 if receptor == 1 else p2

    if jugador_receptor.get("id") != no_favorito["id"]:
        return

    clave = clave_alerta(partido, score, receptor)

    if clave in ALERTAS_ENVIADAS:
        return

    ALERTAS_ENVIADAS.add(clave)

    mensaje = (
        "🚨 REYES SPORALERT 🚨\n\n"
        "🎾 OPORTUNIDAD DE BREAK POINT\n\n"
        f"👤 No favorito: {no_favorito['nombre']}\n"
        f"📊 Ranking: {no_favorito['ranking']}\n"
        f"📈 Diferencia de ranking: {no_favorito['diferencia']}\n\n"
        f"🏆 {partido.get('tournament', 'Torneo no disponible')}\n"
        f"⚔️ {p1.get('name')} vs {p2.get('name')}\n"
        f"📊 Sets: {score.get('sets')}\n"
        f"🎾 Juegos: {score.get('games')}\n"
        f"🔥 Puntos: {score.get('points')}\n\n"
        "⚠️ Señal estadística, no garantía de resultado."
    )

    enviar_a_todos(mensaje)
    print(f"BREAK POINT detectado: {partido.get('id')}")


def consultar_tenis(chat_id):
    try:
        partidos = obtener_partidos_en_vivo()

        if not partidos:
            enviar_mensaje(chat_id, "🎾 No hay partidos en vivo.")
            return

        enviar_mensaje(
            chat_id,
            f"🏆 REYES SPORALERT\n"
            f"Partidos encontrados: {len(partidos)}"
        )

        for partido in partidos[:15]:
            jugadores = partido.get("players") or {}
            p1 = jugadores.get("p1") or {}
            p2 = jugadores.get("p2") or {}

            score = partido.get("score") or {}

            mensaje = (
                f"🎾 {p1.get('name', 'Jugador 1')} vs "
                f"{p2.get('name', 'Jugador 2')}\n"
                f"🏆 {partido.get('tournament', 'Sin torneo')}\n"
                f"Estado: {partido.get('status')}\n"
                f"Sets: {score.get('sets')}\n"
                f"Juegos: {score.get('games')}\n"
                f"Puntos: {score.get('points')}\n"
                f"Saca: jugador {score.get('server')}"
            )

            enviar_mensaje(chat_id, mensaje)

    except Exception as error:
        enviar_mensaje(chat_id, f"⚠️ Error consultando tenis: {error}")


def procesar_mensaje(mensaje):
    chat_id = mensaje.get("chat", {}).get("id")
    texto = mensaje.get("text", "").strip()

    if not chat_id:
        return

    comando = texto.split()[0].split("@")[0].lower() if texto else ""

    if comando == "/start":
        CHAT_IDS.add(chat_id)

        enviar_mensaje(
            chat_id,
            "🏆 REYES SPORALERT ACTIVADO\n\n"
            "🎾 /tenis - Consultar partidos en vivo\n"
            "🚨 /alertas - Estado del sistema\n"
            "ℹ️ /ayuda - Comandos disponibles\n\n"
            "Las alertas automáticas están activadas."
        )

    elif comando == "/tenis":
        CHAT_IDS.add(chat_id)
        consultar_tenis(chat_id)

    elif comando == "/alertas":
        CHAT_IDS.add(chat_id)
        enviar_mensaje(
            chat_id,
            "🚨 REYES SPORALERT\n\n"
            "Sistema automático: ACTIVO\n"
            "Revisión: cada 30 segundos\n"
            "Filtro: diferencia media\n"
            "Competiciones: todas\n"
            "Datos: endpoints FREE"
        )

    elif comando == "/ayuda":
        enviar_mensaje(
            chat_id,
            "/start - Activar bot\n"
            "/tenis - Ver partidos\n"
            "/alertas - Estado de alertas\n"
            "/ayuda - Ayuda"
        )


def revisar_alertas():
    try:
        partidos = obtener_partidos_en_vivo()

        for partido in partidos:
            try:
                analizar_partido(partido)
            except Exception as error:
                print(f"Error en partido: {error}")

    except Exception as error:
        print(f"Error revisando partidos: {error}")


def main():
    if not TOKEN:
        raise RuntimeError("Falta TELEGRAM_TOKEN")

    if not LIVE_API_KEY:
        raise RuntimeError("Falta LIVE_TENNIS_API_KEY")

    print("🏆 REYES SPORALERT ACTIVADO")

    requests.post(
        f"{TELEGRAM_URL}/deleteWebhook",
        json={"drop_pending_updates": False},
        timeout=20
    ).raise_for_status()

    offset = None
    ultima_revision = 0

    while True:
        try:
            parametros = {"timeout": 20}

            if offset is not None:
                parametros["offset"] = offset

            respuesta = requests.get(
                f"{TELEGRAM_URL}/getUpdates",
                params=parametros,
                timeout=25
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

            ahora = time.time()

            if ahora - ultima_revision >= INTERVALO_REVISION:
                revisar_alertas()
                ultima_revision = ahora

        except requests.RequestException as error:
            print(f"Error de conexión: {error}")
            time.sleep(5)

        except Exception as error:
            print(f"Error general: {error}")
            time.sleep(5)


if __name__ == "__main__":
    main()
