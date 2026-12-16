
import os
import time
import requests
from tennis_cache import get_cached_profile

TOKEN = os.getenv("TELEGRAM_TOKEN")
LIVE_API_KEY = os.getenv("LIVE_TENNIS_API_KEY")

BASE_URL = "https://api.livetennisapi.com/api/public/v1"
TELEGRAM_URL = f"https://api.telegram.org/bot{TOKEN}"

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
TIMEOUT_API = 25


# CONEXION API CON PROTECCION 429

def api_get(endpoint, params=None):
    url = f"{BASE_URL}/{endpoint}"

    for intento in range(3):
        try:
            respuesta = requests.get(
                url,
                headers={"X-API-Key": LIVE_API_KEY},
                params=params or {},
                timeout=TIMEOUT_API
            )

            if respuesta.status_code == 429:
                espera = respuesta.headers.get("Retry-After")

                try:
                    espera = int(espera)
                except (TypeError, ValueError):
                    espera = 60 * (intento + 1)

                espera = min(max(espera, 10), 300)

                print(
                    f"⚠️ API LIMITADA. Esperando {espera}s. "
                    f"Intento {intento + 1}/3"
                )

                if intento < 2:
                    time.sleep(espera)
                    continue

                raise RuntimeError("Límite 429 alcanzado.")

            respuesta.raise_for_status()
            return respuesta.json()

        except requests.exceptions.Timeout:
            if intento < 2:
                time.sleep(10)
                continue
            raise

        except requests.exceptions.ConnectionError:
            if intento < 2:
                time.sleep(10)
                continue
            raise

    raise RuntimeError("No se pudo consultar la API.")


# TELEGRAM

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


# PARTIDOS EN VIVO

def obtener_partidos_en_vivo():
    datos = api_get(
        "matches",
        {"status": "live", "limit": 100}
    )

    if not isinstance(datos, dict):
        raise RuntimeError("Respuesta inesperada de la API.")

    partidos = datos.get("data", [])

    if not isinstance(partidos, list):
        raise RuntimeError("Formato de partidos incorrecto.")

    return partidos


# RANKINGS CON CACHE

def obtener_jugador(player_id):
    if not player_id:
        return None

    ahora = time.time()

    if player_id in PLAYER_CACHE:
        perfil, guardado = PLAYER_CACHE[player_id]

        if ahora - guardado < CACHE_RANKING_SEGUNDOS:
            return perfil

    perfil, estado = get_cached_profile(
        player_id, LIVE_API_KEY, BASE_URL, TIMEOUT_API
    )
    if not isinstance(perfil, dict):
        print(f"Perfil {player_id} omitido: {estado}")
        return None

    PLAYER_CACHE[player_id] = (perfil, ahora)
    return perfil


def ranking_valido(perfil):
    if not isinstance(perfil, dict):
        return False

    ranking = perfil.get("ranking")

    estado = str(
        perfil.get("ranking_status") or ""
    ).lower()

    if isinstance(ranking, bool):
        return False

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


# JUEGOS EMPATADOS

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
    if not isinstance(score, dict):
        return None

    if score.get("stale") is not False:
        return None

    edad = score.get("age_seconds")

    if not isinstance(edad, (int, float)) or edad > 120:
        return None

    observada = score.get("observed_age_seconds")

    if observada is not None:
        if not isinstance(observada, (int, float)):
            return None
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

        valores = {
            "0": 0,
            "15": 1,
            "30": 2,
            "40": 3,
            "AD": 4,
            "A": 4
        }

        return valores.get(p)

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



def resumen_perfil_live(perfil):
    if not isinstance(perfil, dict):
        return ""
    parts = []
    rank = perfil.get("ranking")
    rank_status = str(perfil.get("ranking_status") or "").lower()
    if isinstance(rank, int) and rank > 0 and rank_status not in ("unranked", "unverified"):
        parts.append(f"Ranking #{rank}")
    country = perfil.get("country")
    if country:
        parts.append(f"País: {country}")
    hand = perfil.get("hand")
    if hand in ("R", "L"):
        parts.append("Diestro" if hand == "R" else "Zurdo")
    height = perfil.get("height_cm")
    if isinstance(height, (int, float)) and height > 0:
        parts.append(f"Altura: {height:g} cm")
    return " | ".join(parts)


# CONTROL DE DUPLICADOS

def clave_alerta(partido, score, receptor):
    return (
        partido.get("id"),
        receptor,
        str(score.get("sets")),
        str(score.get("games")),
        str(score.get("points")),
        str(score.get("server"))
    )


# ANALISIS DEL PARTIDO

def analizar_partido(partido):
    if partido.get("status") != "live":
        return

    jugadores = partido.get("players") or {}

    p1 = jugadores.get("p1") or {}
    p2 = jugadores.get("p2") or {}

    if not p1.get("id") or not p2.get("id"):
        return

    score = partido.get("score")

    if not isinstance(score, dict):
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

    # 4. El break point pertenece al no favorito
    jugador_receptor = p1 if receptor == 1 else p2

    if jugador_receptor.get("id") != no_favorito["id"]:
        return

    clave = clave_alerta(partido, score, receptor)

    if clave in ALERTAS_ENVIADAS:
        return

    perfil1 = obtener_jugador(p1.get("id"))
    perfil2 = obtener_jugador(p2.get("id"))

    # Esta alerta usa exclusivamente Live Tennis; no consulta otras APIs.
    mensaje_partes = [
        "🚨 REYES SPORALERT — ALERTA EN VIVO",
        "",
        "🎾 BREAK POINT DEL NO FAVORITO",
        "",
        "🟢 Juegos actuales empatados",
        "🟢 Break point confirmado contra el servidor",
        "🟢 No favorito identificado por ranking",
        "",
        f"👤 No favorito: {no_favorito['nombre']}",
        f"📊 Ranking: {no_favorito['ranking']}",
        f"📈 Diferencia de ranking: {no_favorito['diferencia']} posiciones",
    ]
    tournament = partido.get("tournament")
    if tournament:
        mensaje_partes.extend(["", f"🏆 {tournament}"])
    names = [str(value) for value in (p1.get("name"), p2.get("name")) if value]
    if len(names) == 2:
        mensaje_partes.append(f"⚔️ {names[0]} vs {names[1]}")
    if score.get("sets") not in (None, "", []):
        mensaje_partes.append(f"📊 Sets: {score['sets']}")
    if score.get("games") not in (None, "", []):
        mensaje_partes.append(f"🎾 Juegos: {score['games']}")
    if score.get("points") not in (None, "", []):
        mensaje_partes.append(f"🔥 Puntos: {score['points']}")

    profile_lines = []
    for player, profile in ((p1, perfil1), (p2, perfil2)):
        summary = resumen_perfil_live(profile)
        if summary and player.get("name"):
            profile_lines.append(f"👤 {player['name']}: {summary}")
    if profile_lines:
        mensaje_partes.extend(["", "📚 DATOS DE PERFIL LIVE TENNIS", *profile_lines])
    mensaje_partes.extend([
        "",
        "📡 Fuente de marcador y perfiles: Live Tennis",
        "🔎 Filtros: diferencia de ranking 100–500 | juegos empatados | break point activo",
        "⚠️ Señal estadística en vivo; no garantiza el resultado del juego ni del partido."
    ])
    mensaje = "\n".join(mensaje_partes)

    enviados = enviar_a_todos(mensaje)

    if enviados > 0:
        ALERTAS_ENVIADAS.add(clave)
        print(f"BREAK POINT VALIDADO: {partido.get('id')}")


# REVISION

def revisar_alertas():
    try:
        partidos = obtener_partidos_en_vivo()

    except Exception as error:
        print(f"⚠️ No se pudieron obtener partidos: {error}")
        print("Revisión terminada sin alertas.")
        return

    print(f"Partidos encontrados en vivo: {len(partidos)}")

    for partido in partidos:
        try:
            analizar_partido(partido)

        except Exception as error:
            print(
                f"Error analizando partido "
                f"{partido.get('id')}: {error}"
            )

    print("✅ Análisis terminado.")


# INICIO

def main():
    if os.getenv("DISABLE_LIVE_TENNIS", "true").lower() in ("1", "true", "yes", "on"):
        print("Live Tennis está temporalmente desactivada; no se consultan endpoints ni se consumen créditos.")
        print("Las alertas de puntos en vivo quedan pausadas: Cito y SportStatsAPI FREE no entregan el detalle punto a punto necesario para detectar break points.")
        return

    if not TOKEN:
        raise RuntimeError("Falta TELEGRAM_TOKEN")

    if not LIVE_API_KEY:
        raise RuntimeError("Falta LIVE_TENNIS_API_KEY")

    if not CHAT_IDS:
        raise RuntimeError("Falta TELEGRAM_CHAT_ID en GitHub Secrets")

    print("🏆 REYES SPORALERT ACTIVADO")
    print("⏱️ Una revisión por ejecución")
    print("🎾 Solo no favoritos")
    print("📊 Diferencia de ranking: 100-500")
    print("🟢 Juegos empatados")
    print("🚨 Break Point obligatorio")
    print("🌎 Competiciones: todas")
    print("🔓 API: FREE")

    revisar_alertas()

    print("✅ Revisión terminada.")


if __name__ == "__main__":
    main()

