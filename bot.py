
import os
import time
import requests

TOKEN = os.getenv("TELEGRAM_TOKEN")
LIVE_API_KEY = os.getenv("LIVE_TENNIS_API_KEY")

BASE_URL = "https://api.livetennisapi.com/api/public/v1"
TELEGRAM_URL = f"https://api.telegram.org/bot{TOKEN}"

# Chat de Telegram guardado en GitHub Secrets.
CHAT_IDS = [
    chat.strip()
    for chat in os.getenv("TELEGRAM_CHAT_ID", "").split(",")
    if chat.strip()
]

PLAYER_CACHE = {}
ALERTAS_ENVIADAS = set()

# CONFIGURACION
DIFERENCIA_MINIMA = 100
DIFERENCIA_MAXIMA = 500
CACHE_RANKING_SEGUNDOS = 21600


# CONEXION API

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
        json={
            "chat_id": chat_id,
            "text": mensaje
        },
        timeout=20
    )
    respuesta.raise_for_status()


def enviar_a_todos(mensaje):
    enviados = 0

    for chat_id in CHAT_IDS:
        try:
            enviar_mensaje(chat_id, mensaje)
            enviados += 1
            print(f"Alerta enviada a {chat_id}")

        except Exception as error:
            print(f"Error enviando alerta: {error}")

    return enviados


def obtener_partidos_en_vivo():
    datos = api_get(
        "matches",
        {"status": "live", "limit": 100}
    )

    return datos.get("data", [])


# RANKINGS

def obtener_jugador(player_id):
    ahora = time.time()

    if player_id in PLAYER_CACHE:
        perfil, guardado = PLAYER_CACHE[player_id]

        if ahora - guardado < CACHE_RANKING_SEGUNDOS:
            return perfil

    perfil = api_get(f"players/{player_id}")

    PLAYER_CACHE[player_id] = (perfil, ahora)

    return perfil


def ranking_valido(perfil):
    ranking = perfil.get("ranking")

    estado = str(
        perfil.get("ranking_status") or ""
    ).lower()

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

        if not (
            DIFERENCIA_MINIMA <= diferencia <= DIFERENCIA_MAXIMA
        ):
            return None

        # Ranking numericamente mayor = peor ranking.
        # Por tanto, es el no favorito.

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


# FILTRO DE JUEGOS EMPATADOS

def juegos_actuales_empatados(score):
    if not isinstance(score, dict):
        return False

    games = score.get("games")

    if not isinstance(games, list) or len(games) != 2:
        return False

    def obtener_juegos_actuales(valor):
        if isinstance(valor, list):
            if not valor:
                return None

            valor = valor[-1]

        if isinstance(valor, bool):
            return None

        try:
            return int(valor)
        except (TypeError, ValueError):
            return None

    juegos1 = obtener_juegos_actuales(games[0])
    juegos2 = obtener_juegos_actuales(games[1])

    if juegos1 is None or juegos2 is None:
        return False

    if juegos1 < 0 or juegos2 < 0:
        return False

    return juegos1 == juegos2


# DETECCION BREAK POINT

def es_break_point(score):
    if not score:
        return None

    if score.get("stale") is not False:
        return None

    edad = score.get("age_seconds")

    if not isinstance(edad, (int, float)) or edad > 120:
        return None

    observada = score.get("observed_age_seconds")

    if observada is not None and observada > 120:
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
            return {
                "0": 0,
                "15": 1,
                "30": 2,
                "40": 3
            }[p]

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


# CONTROL DE ALERTAS DUPLICADAS DURANTE ESTA EJECUCION

def clave_alerta(partido, score, receptor):
    return (
        partido.get("id"),
        receptor,
        str(score.get("sets")),
        str(score.get("games")),
        str(score.get("points")),
        str(score.get("server"))
    )


# ANALISIS DE CADA PARTIDO

def analizar_partido(partido):
    if partido.get("status") != "live":
        return

    jugadores = partido.get("players") or {}

    p1 = jugadores.get("p1") or {}
    p2 = jugadores.get("p2") or {}

    if not p1.get("id") or not p2.get("id"):
        return

    score = partido.get("score")

    if not score:
        return

    # 1. Juegos empatados
    if not juegos_actuales_empatados(score):
        return

    # 2. Break point activo
    receptor = es_break_point(score)

    if receptor is None:
        return

    # 3. Identificar no favorito
    no_favorito = identificar_no_favorito(p1, p2)

    if not no_favorito:
        return

    # 4. El break point debe pertenecer al no favorito
    jugador_receptor = p1 if receptor == 1 else p2

    if jugador_receptor.get("id") != no_favorito["id"]:
        return

    clave = clave_alerta(partido, score, receptor)

    if clave in ALERTAS_ENVIADAS:
        return

    mensaje = (
        "🚨 REYES SPORALERT 🚨\n\n"
        "🎾 OPORTUNIDAD DE BREAK POINT\n\n"
        "🟢 JUEGOS EMPATADOS\n"
        "🟢 SOLO NO FAVORITO\n\n"
        f"👤 No favorito: {no_favorito['nombre']}\n"
        f"📊 Ranking: {no_favorito['ranking']}\n"
        f"📈 Diferencia: {no_favorito['diferencia']}\n\n"
        f"🏆 {partido.get('tournament', 'Torneo no disponible')}\n"
        f"⚔️ {p1.get('name')} vs {p2.get('name')}\n"
        f"📊 Sets: {score.get('sets')}\n"
        f"🎾 Juegos: {score.get('games')}\n"
        f"🔥 Puntos: {score.get('points')}\n\n"
        "⚠️ Señal estadística, no garantía de resultado."
    )

    enviados = enviar_a_todos(mensaje)

    if enviados > 0:
        ALERTAS_ENVIADAS.add(clave)

        print(
            f"BREAK POINT VALIDADO: {partido.get('id')}"
        )


# REVISION AUTOMATICA: UNA SOLA VEZ

def revisar_alertas():
    partidos = obtener_partidos_en_vivo()

    print(
        f"Partidos encontrados en vivo: {len(partidos)}"
    )

    for partido in partidos:
        try:
            analizar_partido(partido)

        except Exception as error:
            print(
                f"Error analizando partido "
                f"{partido.get('id')}: {error}"
            )


# INICIO

def main():
    if not TOKEN:
        raise RuntimeError("Falta TELEGRAM_TOKEN")

    if not LIVE_API_KEY:
        raise RuntimeError("Falta LIVE_TENNIS_API_KEY")

    if not CHAT_IDS:
        raise RuntimeError("Falta TELEGRAM_CHAT_ID en GitHub Secrets")

    print("🏆 REYES SPORALERT ACTIVADO")
    print("⏱️ Una revision por ejecucion")
    print("🎾 Solo no favoritos")
    print("📊 Diferencia de ranking: 100-500")
    print("🟢 Juegos empatados")
    print("🚨 Break Point obligatorio")
    print("🌎 Competiciones: todas")
    print("🔓 API: FREE")

    revisar_alertas()

    print("✅ Revision terminada. GitHub puede cerrar el proceso.")


if __name__ == "__main__":
    main()
