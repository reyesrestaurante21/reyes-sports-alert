
import os
import time
import json
import requests
import re
from datetime import datetime, timezone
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
ALERT_CACHE_PATH = ".cache/live_alerts.json"

def cargar_alertas_enviadas():
    try:
        with open(ALERT_CACHE_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, list):
            ALERTAS_ENVIADAS.update(tuple(x) if isinstance(x, list) else x for x in data)
    except (OSError, ValueError, TypeError):
        pass

def guardar_alertas_enviadas():
    os.makedirs(".cache", exist_ok=True)
    with open(ALERT_CACHE_PATH, "w", encoding="utf-8") as handle:
        json.dump([list(x) if isinstance(x, tuple) else x for x in ALERTAS_ENVIADAS], handle, ensure_ascii=False)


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



# CITO LIVE: segundo proveedor independiente de marcador/puntos.
CITO_KEY = os.getenv("CITOAPI_KEY")
CITO_BASE = "https://api.citoapi.com/api/v1/tennis"

def cito_get(path, params=None):
    if not CITO_KEY:
        return None
    try:
        r = requests.get(
            f"{CITO_BASE}/{path.lstrip('/')}",
            headers={"x-api-key": CITO_KEY},
            params=params or {},
            timeout=20,
        )
        if r.status_code == 429:
            print("Cito API: límite 429; se continúa con los demás proveedores.")
            return None
        r.raise_for_status()
        age = r.headers.get("X-Cito-Data-Age-Seconds")
        if age is not None and float(age) > 120:
            print(f"Cito: marcador descartado por antigüedad ({age}s).")
            return None
        payload = r.json()
        return payload if isinstance(payload, dict) and payload.get("success") is not False else None
    except Exception as exc:
        print(f"Cito API no disponible: {type(exc).__name__}: {exc}")
        return None

def cito_rank(player):
    rank = player.get("current_rank") or player.get("rank")
    if isinstance(rank, (int, float)) and not isinstance(rank, bool) and rank > 0:
        return int(rank)
    pid = player.get("id")
    if not pid:
        return None
    profile = cito_get(f"players/{pid}")
    if not profile:
        return None
    rank = profile.get("current_rank")
    if rank is None:
        rank = profile.get("last_rank")
    return int(rank) if isinstance(rank, (int, float)) and not isinstance(rank, bool) and rank > 0 else None

def cito_break_point(match):
    # El marcador actual y el servidor deben venir explícitos del mismo proveedor.
    score = str(match.get("point_score") or match.get("game_score") or "").strip().upper()
    server = match.get("server")
    if server not in (1, 2):
        return None
    if match.get("is_tiebreak") is True or match.get("status") not in ("live", "LIVE", "in_progress", "IN_PROGRESS"):
        return None
    sep = ":" if ":" in score else "-" if "-" in score else None
    if not sep:
        return None
    bits = [x.strip() for x in score.split(sep)]
    if len(bits) != 2:
        return None
    values = {"0": 0, "15": 1, "30": 2, "40": 3, "A": 4, "AD": 4}
    if bits[0] not in values or bits[1] not in values:
        return None
    a, b = values[bits[0]], values[bits[1]]
    receiver = 2 if server == 1 else 1
    rp, sp = (b, a) if receiver == 2 else (a, b)
    if (rp == 3 and sp < 3) or (rp == 4 and sp == 3):
        return receiver
    return None

def cito_games_tied(match):
    sets = match.get("sets")
    if not isinstance(sets, list) or not sets:
        return False
    current = sets[-1]
    if not isinstance(current, dict):
        return False
    a = current.get("player1_games")
    b = current.get("player2_games")
    return isinstance(a, int) and isinstance(b, int) and a == b

def revisar_cito():
    if not CITO_KEY:
        print("Cito: CITOAPI_KEY no configurada; proveedor omitido.")
        return
    payload = cito_get("matches/live", {"include": "point_history"})
    if not payload:
        print("Cito: no se obtuvo el tablero live.")
        return
    rows = payload.get("items")
    if not isinstance(rows, list):
        print("Cito: formato de tablero no reconocido.")
        return
    print(f"Cito: {len(rows)} partidos live revisados.")
    for match in rows:
        try:
            if not isinstance(match, dict) or match.get("is_simulated") is True:
                continue
            receiver = cito_break_point(match)
            if receiver is None or not cito_games_tied(match):
                continue
            p1, p2 = match.get("player1"), match.get("player2")
            if not isinstance(p1, dict) or not isinstance(p2, dict):
                continue
            r1, r2 = cito_rank(p1), cito_rank(p2)
            if not r1 or not r2:
                continue
            gap = abs(r1-r2)
            if not DIFERENCIA_MINIMA <= gap <= DIFERENCIA_MAXIMA:
                continue
            nf_side = 1 if r1 > r2 else 2
            if receiver != nf_side:
                continue
            key = ("cito", match.get("id"), receiver, match.get("current_set"),
                   str(match.get("sets")), match.get("game_score"), match.get("point_score"))
            if key in ALERTAS_ENVIADAS:
                continue
            nf = p1 if nf_side == 1 else p2
            msg = "\n".join([
                "🚨 REYES SPORALERT — ALERTA EN VIVO",
                "",
                "🎾 BREAK POINT DEL NO FAVORITO",
                "",
                "🟢 Juegos actuales empatados",
                "🟢 Break point confirmado por Cito",
                "🟢 No favorito identificado por ranking",
                "",
                f"👤 No favorito: {nf.get('name') or 'Nombre no disponible'}",
                f"📊 Ranking: #{max(r1,r2)}",
                f"📈 Diferencia de ranking: {gap} posiciones",
                "",
                f"🏆 {match.get('tournament_name')}" if match.get("tournament_name") else "",
                f"⚔️ {p1.get('name')} vs {p2.get('name')}",
                f"📊 Sets: {match.get('sets')}" if match.get("sets") else "",
                f"🎾 Puntos: {match.get('point_score') or match.get('game_score')}",
                "",
                "📡 Fuente: Cito API (marcador y puntos del mismo proveedor).",
                "⚠️ Señal estadística; no garantiza el resultado."
            ])
            msg = "\n".join(line for line in msg.split("\n") if line is not None)
            if enviar_a_todos(msg) > 0:
                ALERTAS_ENVIADAS.add(key)
                print(f"CITO BREAK POINT VALIDADO: {match.get('id')}")
        except Exception as exc:
            print(f"Cito: partido omitido ({type(exc).__name__}: {exc})")


# CITO LIVE ODDS: cuotas in-play del proveedor ya conectado.
# El marcador y las cuotas se cruzan únicamente dentro de Cito mediante match_id.
# Si la cuenta no tiene acceso al endpoint de cuotas, se omite esta señal sin afectar Break Point.

def cito_name_key(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())

def cito_live_odds_quotes(item):
    """Devuelve pares de cuotas H2H de un mismo bookmaker y solo si están in-play."""
    candidates = []
    by_bookmaker = item.get("quotes_by_bookmaker")
    if isinstance(by_bookmaker, dict):
        for bookmaker, markets in by_bookmaker.items():
            if not isinstance(markets, dict):
                continue
            h2h = markets.get("h2h")
            if not isinstance(h2h, dict) or h2h.get("in_play") is not True:
                continue
            a, b = h2h.get("player1_odds"), h2h.get("player2_odds")
            if (isinstance(a, (int, float)) and not isinstance(a, bool)
                    and isinstance(b, (int, float)) and not isinstance(b, bool)
                    and a > 1.0 and b > 1.0):
                candidates.append((str(bookmaker), float(a), float(b)))
    if candidates:
        return candidates

    # Algunas respuestas compactas exponen un único mercado H2H en la raíz.
    h2h = item.get("h2h")
    bookmaker = item.get("bookmaker")
    if isinstance(h2h, dict) and h2h.get("in_play") is True and bookmaker:
        a, b = h2h.get("player1_odds"), h2h.get("player2_odds")
        if (isinstance(a, (int, float)) and not isinstance(a, bool)
                and isinstance(b, (int, float)) and not isinstance(b, bool)
                and a > 1.0 and b > 1.0):
            return [(str(bookmaker), float(a), float(b))]
    return []

def revisar_cito_live_underdog():
    if not CITO_KEY:
        print("Cito Live Odds: falta CITOAPI_KEY; señal omitida.")
        return

    # Marcador y cuotas se obtienen del mismo proveedor y se vinculan por ID.
    score_payload = cito_get("matches/live")
    odds_payload = cito_get("odds/live", {"odds_format": "decimal"})
    if not isinstance(score_payload, dict) or not isinstance(odds_payload, dict):
        print("Cito Live Odds: no se pudo obtener marcador/cuotas; señal omitida.")
        return

    score_rows = score_payload.get("items")
    odds_rows = odds_payload.get("items")
    if not isinstance(score_rows, list) or not isinstance(odds_rows, list):
        print("Cito Live Odds: formato de respuesta no reconocido; señal omitida.")
        return

    live_by_id = {
        str(row.get("id")): row for row in score_rows
        if isinstance(row, dict) and row.get("id") is not None
        and str(row.get("status") or "").lower() in ("live", "in_progress", "in progress")
    }
    print(f"Cito Live Odds: {len(odds_rows)} cotizaciones revisadas; {len(live_by_id)} marcadores live.")

    for odd_match in odds_rows:
        try:
            if not isinstance(odd_match, dict) or odd_match.get("live") is not True:
                continue
            match_id = odd_match.get("match_id")
            if match_id is None:
                continue
            match = live_by_id.get(str(match_id))
            if not isinstance(match, dict):
                continue

            p1, p2 = match.get("player1"), match.get("player2")
            if not isinstance(p1, dict) or not isinstance(p2, dict):
                continue
            score_name1, score_name2 = p1.get("name"), p2.get("name")
            home = odd_match.get("home")
            away = odd_match.get("away")
            if not isinstance(home, dict) or not isinstance(away, dict):
                continue
            odds_name1, odds_name2 = home.get("name"), away.get("name")
            if not all((score_name1, score_name2, odds_name1, odds_name2)):
                continue

            # No se adivina el orden de jugadores: debe coincidir exactamente.
            key1, key2 = cito_name_key(score_name1), cito_name_key(score_name2)
            home_key, away_key = cito_name_key(odds_name1), cito_name_key(odds_name2)
            if key1 == home_key and key2 == away_key:
                odds_p1_side = 1
            elif key1 == away_key and key2 == home_key:
                odds_p1_side = 2
            else:
                continue

            sets = match.get("sets")
            if not isinstance(sets, list) or not sets or not isinstance(sets[-1], dict):
                continue
            current = sets[-1]
            g1, g2 = current.get("player1_games"), current.get("player2_games")
            if (not isinstance(g1, int) or isinstance(g1, bool)
                    or not isinstance(g2, int) or isinstance(g2, bool)
                    or g1 < 0 or g2 < 0):
                continue

            quotes = cito_live_odds_quotes(odd_match)
            if not quotes:
                continue

            # Se procesa cada casa por separado; nunca se combinan precios.
            for bookmaker, home_odds, away_odds in quotes:
                if home_odds == away_odds:
                    continue
                if odds_p1_side == 1:
                    p1_odds, p2_odds = home_odds, away_odds
                else:
                    p1_odds, p2_odds = away_odds, home_odds

                if p1_odds > p2_odds:
                    underdog, underdog_odds, lead = p1, p1_odds, g1 - g2
                else:
                    underdog, underdog_odds, lead = p2, p2_odds, g2 - g1

                if underdog_odds <= 1.50 or lead < 2:
                    continue

                set_number = current.get("set_number")
                if not isinstance(set_number, int) or set_number < 1:
                    set_number = len(sets)
                stable_id = str(match_id)
                dedupe_key = (
                    "cito_live_underdog", stable_id, set_number,
                    str(underdog.get("id") or underdog.get("name")),
                    bookmaker.casefold()
                )
                if dedupe_key in ALERTAS_ENVIADAS:
                    continue

                tournament = match.get("tournament_name") or odd_match.get("tournament")
                msg_parts = [
                    "🚨 REYES SPORALERT — ALERTA EN VIVO",
                    "",
                    "🎾 NO FAVORITO CON VENTAJA",
                    "",
                    "🟢 No favorito identificado por cuota live",
                    "🟢 Cuota en vivo superior a 1.50",
                    f"🟢 Ventaja de {lead} juegos en el set actual",
                    "",
                    f"👤 No favorito: {underdog.get('name')}",
                    f"💹 Cuota live: {underdog_odds:.2f}",
                    f"🏦 Casa: {bookmaker}",
                    f"🏆 {tournament}" if tournament else "",
                    f"⚔️ {score_name1} vs {score_name2}",
                    f"📊 Set {set_number}: {g1}-{g2}",
                    "",
                    "📡 Fuente: Cito API (cuotas y marcador vinculados por ID del partido).",
                    "⚠️ Señal estadística; no garantiza el resultado."
                ]
                message = "\n".join(part for part in msg_parts if part)
                if enviar_a_todos(message) > 0:
                    ALERTAS_ENVIADAS.add(dedupe_key)
                    print(
                        f"CITO LIVE UNDERDOG VALIDADO: {stable_id} | "
                        f"{underdog.get('name')} | {underdog_odds:.2f} | "
                        f"{g1}-{g2} | {bookmaker}"
                    )
        except Exception as exc:
            print(f"Cito Live Odds: partido omitido ({type(exc).__name__}: {exc})")


# INICIO

def main():
    cargar_alertas_enviadas()
    if not TOKEN:
        raise RuntimeError("Falta TELEGRAM_TOKEN")
    if not CHAT_IDS:
        raise RuntimeError("Falta TELEGRAM_CHAT_ID en GitHub Secrets")

    print("🏆 REYES SPORALERT ACTIVADO")
    print("⏱️ Revisión horaria mediante GitHub Actions")
    print("🎾 Proveedores independientes: Cito y Live Tennis")
    print("📊 Señales separadas: Break Point y no favorito con ventaja por cuota live")
    print("⚠️ Cada proveedor solo alerta con datos completos y propios")

    revisar_cito()
    revisar_cito_live_underdog()

    if os.getenv("DISABLE_LIVE_TENNIS", "true").lower() not in ("1", "true", "yes", "on"):
        if LIVE_API_KEY:
            print("Consultando Live Tennis...")
            revisar_alertas()
        else:
            print("Live Tennis omitida: falta LIVE_TENNIS_API_KEY.")
    else:
        print("Live Tennis desactivada por configuración; Cito sigue activo.")

    guardar_alertas_enviadas()
    print("✅ Revisión terminada.")


if __name__ == "__main__":
    main()

