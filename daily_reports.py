import os
import sys
import requests
from tennis_cache import get_cached_profile
from tennis_enrichment import fetch_tennis_enrichment, find_enrichment, fetch_recent_player_matches
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_IDS = [x.strip() for x in os.getenv("TELEGRAM_CHAT_ID", "").split(",") if x.strip()]
TENNIS_KEY = os.getenv("LIVE_TENNIS_API_KEY")
STATYX_KEY = os.getenv("STATYX_API_KEY")
HOOPS_KEY = os.getenv("HOOPSAPI_KEY")

TENNIS_BASE = "https://api.livetennisapi.com/api/public/v1"
STATYX_BASE = "https://api.statyx.io"
HOOPS_BASE = "https://hoopsapi.com/api/v1"
ECUADOR = ZoneInfo("America/Guayaquil")
TIMEOUT = 25


def get_json(url, headers, params=None):
    response = requests.get(url, headers=headers, params=params or {}, timeout=TIMEOUT)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, (dict, list)):
        raise RuntimeError("La API devolvió un formato inesperado.")
    return payload


def send_telegram(message):
    if not TELEGRAM_TOKEN or not CHAT_IDS:
        raise RuntimeError("Faltan TELEGRAM_TOKEN o TELEGRAM_CHAT_ID.")
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for chat_id in CHAT_IDS:
        # Telegram permite hasta 4096 caracteres; dejamos margen.
        chunks = [message[i:i + 3900] for i in range(0, len(message), 3900)] or [message]
        for chunk in chunks:
            response = requests.post(url, json={"chat_id": chat_id, "text": chunk}, timeout=TIMEOUT)
            response.raise_for_status()


def rows(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("data", "fixtures", "games", "results", "items"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []


def parse_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(ECUADOR)
    except (TypeError, ValueError):
        return None


def tennis_report():
    if not TENNIS_KEY:
        raise RuntimeError("Falta LIVE_TENNIS_API_KEY.")

    # /fixtures publica los nombres en player1_name y player2_name.
    # Paginación oficial: limit máximo 200 y offset hasta meta.has_more=false.
    fixtures = []
    offset = 0
    for _ in range(5):
        payload = get_json(
            f"{TENNIS_BASE}/fixtures",
            {"X-API-Key": TENNIS_KEY},
            {"limit": 200, "offset": offset}
        )
        fixtures.extend(rows(payload))
        meta = payload.get("meta", {}) if isinstance(payload, dict) else {}
        if not meta.get("has_more"):
            break
        offset += 200

    today = datetime.now(ECUADOR).date()
    upcoming = []
    incomplete = 0
    seen = set()
    for item in fixtures:
        if not isinstance(item, dict):
            continue
        if str(item.get("status") or "").lower() != "scheduled":
            continue
        start_time = parse_time(item.get("start_time"))
        if not start_time or start_time.date() != today:
            continue

        player1 = str(item.get("player1_name") or "").strip()
        player2 = str(item.get("player2_name") or "").strip()
        if not player1 or not player2:
            incomplete += 1
            continue

        fixture_id = item.get("id")
        if fixture_id is not None and fixture_id in seen:
            continue
        if fixture_id is not None:
            seen.add(fixture_id)
        upcoming.append((start_time, item, player1, player2))

    upcoming.sort(key=lambda row: row[0])

    # Complemento FREE: H2H factual y cuotas prepartido.
    enrichment_map, enrichment_status = fetch_tennis_enrichment(
        os.getenv("TENNIS_RAPIDAPI_KEY"), today
    )

    # Forma reciente desde Matchstat/RapidAPI: últimos cinco partidos por jugador.
    rapid_players = []
    for entry in enrichment_map.values():
        for side in (1, 2):
            rapid_players.append({
                "id": entry.get(f"player{side}_id"),
                "name": entry.get(f"source_player{side}"),
                "tour": entry.get("tour"),
            })
    recent_map, recent_status = fetch_recent_player_matches(
        os.getenv("TENNIS_RAPIDAPI_KEY"), rapid_players, max_players=12
    )

    def recent_form(name):
        key = "".join(ch for ch in str(name or "").lower() if ch.isalnum())
        return recent_map.get(key, [])

    # Perfiles FREE: solo individuales, con caché compartida y presupuesto diario.
    profile_map = {}
    profile_status = {}
    profile_ids = []
    for _, item, _, _ in upcoming:
        tour = str(item.get("tour") or "").lower()
        if "doubles" in tour or "double" in tour:
            continue
        for field in ("player1_id", "player2_id"):
            player_id = item.get(field)
            if player_id is not None and str(player_id) not in profile_ids:
                profile_ids.append(str(player_id))

    for player_id in profile_ids[:24]:
        profile, status = get_cached_profile(player_id, TENNIS_KEY, TENNIS_BASE, TIMEOUT)
        if profile:
            profile_map[player_id] = profile
        profile_status[player_id] = status

    def profile_summary(player_id):
        profile = profile_map.get(str(player_id))
        if not profile:
            reason = profile_status.get(str(player_id), "sin ID de jugador")
            return f"Perfil omitido: {reason}"
        parts = []
        ranking = profile.get("ranking")
        rank_status = str(profile.get("ranking_status") or "").lower()
        if isinstance(ranking, int) and ranking > 0 and rank_status not in ("unranked", "unverified"):
            points = profile.get("ranking_points")
            points_text = f" ({points} pts)" if isinstance(points, (int, float)) else ""
            parts.append(f"Ranking ATP/WTA: #{ranking}{points_text}")
            movement = profile.get("ranking_movement")
            if movement in ("up", "down", "same"):
                parts.append(f"Movimiento: {movement}")
        elif rank_status == "unranked":
            parts.append("Ranking ATP/WTA: sin clasificación vigente")
        elif rank_status == "unverified" and isinstance(ranking, int) and ranking > 0:
            parts.append(f"Ranking anterior/no verificado: #{ranking}")
        else:
            parts.append("Ranking ATP/WTA: no disponible")
        country = profile.get("country")
        if country:
            parts.append(f"País: {country}")
        hand = profile.get("hand")
        if hand in ("R", "L"):
            parts.append(f"Mano: {'derecha' if hand == 'R' else 'izquierda'}")
        ratings = (profile.get("stats") or {}).get("ratings") if isinstance(profile.get("stats"), dict) else None
        if isinstance(ratings, dict):
            rating_parts = []
            for key, value in ratings.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    rating_parts.append(f"{key.upper()} {value:g}")
            if rating_parts:
                parts.append("Rating: " + ", ".join(rating_parts[:3]))
        return " | ".join(parts)

    lines = [
        "🎾 REYES SPORALERT — INFORME DIARIO",
        f"📅 {today.isoformat()} | Hora de Ecuador",
        "Partidos programados para hoy | ATP, WTA, Challenger e ITF.",
        f"Partidos completos encontrados: {len(upcoming)}",
        ""
    ]
    if not upcoming:
        lines.append("La API no devolvió partidos completos con nombres y hora confirmados para hoy.")
    else:
        for start_time, item, player1, player2 in upcoming:
            tournament = item.get("tournament") or "No informado"
            tour = item.get("tour") or "No informado"
            surface = item.get("surface") or "No informada"
            round_name = item.get("round_label") or item.get("round") or "No informada"
            if item.get("is_qualifying") is True:
                draw = "Clasificación"
            elif item.get("is_qualifying") is False:
                draw = "Cuadro principal"
            else:
                draw = "Cuadro no indicado"
            gender = item.get("gender") or "No indicado"
            lines.append(f"🕒 {start_time.strftime('%H:%M')} — {player1} vs {player2}")
            lines.append(f"🏆 {tournament} | {tour} | {gender}")
            lines.append(f"🎾 Superficie: {surface} | Ronda: {round_name} | {draw}")
            lines.append(f"🆔 Fixture: {item.get('id', 'No disponible')} | Match ID: {item.get('match_id') or 'Aún no vinculado'}")
            extra = find_enrichment(enrichment_map, player1, player2)
            if extra:
                h2h_text = extra.get("h2h")
                if h2h_text:
                    lines.append(f"🤝 H2H (enfrentamientos): {h2h_text}")
                elif extra.get("h2h_matches") is not None:
                    lines.append(f"🤝 H2H: {extra.get('h2h_matches')} partidos | {extra.get('h2h_p1_wins', 0)}-{extra.get('h2h_p2_wins', 0)}")
                if extra.get("odds_p1") is not None or extra.get("odds_p2") is not None:
                    provider = f" ({extra.get('bookmaker')})" if extra.get("bookmaker") else ""
                    lines.append(f"💹 Cuotas prepartido{provider}: {player1} {extra.get('odds_p1', 'N/D')} | {player2} {extra.get('odds_p2', 'N/D')}")
                stats = extra.get("h2h_stats") or {}
                stats1 = stats.get("player1Stats") or {}
                stats2 = stats.get("player2Stats") or {}
                if stats1 or stats2:
                    lines.append(f"📈 Estadísticas en H2H ({stats.get('matchesCount', 'N/D')} partidos con datos):")
                    lines.append(f"   Aces: {player1} {stats1.get('aces', 'N/D')} | {player2} {stats2.get('aces', 'N/D')}")
                    lines.append(f"   1.er saque: {stats1.get('firstServePercentage', 'N/D')}% | {stats2.get('firstServePercentage', 'N/D')}%")
                    lines.append(f"   Puntos ganados con 1.er saque: {stats1.get('winningOnFirstServePercentage', 'N/D')}% | {stats2.get('winningOnFirstServePercentage', 'N/D')}%")
                    lines.append(f"   Break points convertidos: {stats1.get('breakpointsWonPercentage', 'N/D')}% | {stats2.get('breakpointsWonPercentage', 'N/D')}%")
                for old in (extra.get("past_matches") or [])[:3]:
                    date_text = str(old.get("date") or "Fecha N/D")[:10]
                    score_text = old.get("score") or "Marcador N/D"
                    event_text = old.get("tournament") or "Torneo N/D"
                    winner_text = old.get("winner") or "Ganador N/D"
                    loser_text = old.get("loser") or "Rival N/D"
                    lines.append(f"   🗓️ {date_text} | {event_text}: {winner_text} venció a {loser_text} ({score_text})")
            if "doubles" not in str(tour).lower():
                p1_profile = profile_summary(item.get("player1_id"))
                p2_profile = profile_summary(item.get("player2_id"))
                if p1_profile and p1_profile != "Perfil omitido":
                    lines.append(f"👤 {player1}: {p1_profile}")
                if p2_profile and p2_profile != "Perfil omitido":
                    lines.append(f"👤 {player2}: {p2_profile}")
                for player_name in (player1, player2):
                    form = recent_form(player_name)
                    if form:
                        wins = sum(1 for match in form if match.get("outcome") == "Victoria")
                        losses = sum(1 for match in form if match.get("outcome") == "Derrota")
                        lines.append(f"🎾 {player_name} — últimos {len(form)}: {wins} ganados, {losses} perdidos")
                        for match in form:
                            detail = " | ".join(str(x) for x in (
                                match.get("date"), match.get("outcome"), match.get("opponent"), match.get("score")
                            ) if x)
                            lines.append(f"   • {detail}")
            lines.append("")

    if incomplete:
        lines.append(f"ℹ️ Se omitieron {incomplete} fixtures sin ambos nombres o sin hora confirmada. No se muestran marcadores de posición.")
    lines.extend([
        "",
        f"👤 Perfiles Live Tennis: {len(profile_map)} | Forma reciente RapidAPI: {recent_status}",
        "📊 Calendario y perfiles individuales consultados en endpoints FREE. La clasificación ITF puede no estar incluida en el perfil gratuito; no se sustituye por un ranking inventado.",
        f"🔎 Tennis API complementaria: {enrichment_status}.",
        "📌 H2H y cuotas son datos del proveedor; las cuotas no son una probabilidad propia ni una recomendación.",
        "No se inventan estadísticas, probabilidades ni pronósticos."
    ])
    send_telegram("\n".join(lines))


def nba_report():
    if not STATYX_KEY or not HOOPS_KEY:
        raise RuntimeError("Faltan STATYX_API_KEY o HOOPSAPI_KEY.")
    headers_statyx = {"x-api-key": STATYX_KEY}
    headers_hoops = {"Authorization": f"Bearer {HOOPS_KEY}"}

    schedule_payload = get_json(f"{STATYX_BASE}/v1/nba/schedule", headers_statyx)
    injuries_payload = get_json(f"{STATYX_BASE}/v1/nba/injuries", headers_statyx)
    odds_payload = get_json(f"{HOOPS_BASE}/games", headers_hoops, {"competition": "NBA"})

    games = rows(odds_payload)
    schedule = rows(schedule_payload)
    injuries = rows(injuries_payload)
    today = datetime.now(ECUADOR).date()

    todays_games = []
    for game in games:
        if not isinstance(game, dict):
            continue
        start = parse_time(game.get("start_time"))
        if start and start.date() == today:
            todays_games.append((start, game))
    todays_games.sort(key=lambda pair: pair[0])

    lines = [
        "🏀 REYES SPORALERT — INFORME NBA",
        f"📅 {today.isoformat()} | Hora de Ecuador",
        f"Partidos con cuotas encontradas: {len(todays_games)}",
        ""
    ]

    if not todays_games:
        lines.append("HoopsAPI no devolvió partidos NBA con cuotas para hoy.")
    for start, game in todays_games:
        lines.append(f"🕒 {start.strftime('%H:%M')} — {game.get('away', 'Visitante')} vs {game.get('home', 'Local')}")
        providers = game.get("periods", {}).get("ft", {})
        if not isinstance(providers, dict) or not providers:
            providers = game.get("providers", {})
        market_lines = []
        for provider, markets in providers.items():
            if not isinstance(markets, dict):
                continue
            ml = markets.get("moneyline")
            spread = markets.get("spread") or markets.get("handicap")
            total = markets.get("total") or markets.get("over_under")
            if isinstance(ml, dict):
                market_lines.append(f"{provider}: ML {ml.get('home', '?')}/{ml.get('away', '?')}")
            if isinstance(spread, dict):
                market_lines.append(f"{provider}: spread {spread.get('line', '?')} (L {spread.get('home', '?')} / V {spread.get('away', '?')})")
            if isinstance(total, dict):
                market_lines.append(f"{provider}: total {total.get('line', '?')} (O {total.get('over', '?')} / U {total.get('under', '?')})")
        lines.extend(market_lines[:8] if market_lines else ["Cuotas disponibles sin mercados FT reconocibles en la respuesta."])
        lines.append("")

    # Lesiones solo como contexto; no se convierten en probabilidades.
    injury_names = []
    for injury in injuries:
        if not isinstance(injury, dict):
            continue
        status = str(injury.get("status", "")).lower()
        if status in ("out", "doubtful", "questionable", "day-to-day", "suspension"):
            player = injury.get("player_name") or injury.get("name") or "Jugador"
            team = injury.get("team_abbr") or injury.get("team") or ""
            injury_names.append(f"{player} ({team}: {status})")
    lines.append("🩺 LESIONES / ESTADO")
    lines.extend(injury_names[:20] if injury_names else ["La API no devolvió lesiones relevantes en los campos reconocidos."])
    lines.extend([
        "",
        "📊 Mercados consultados: ganador, handicap y totales cuando el proveedor los ofrece.",
        "⚠️ Las cuotas permiten comparar precios, pero el plan gratuito no ofrece estadísticas avanzadas/modelos para demostrar una ventaja real. Este informe no presenta picks como si fueran edge validado.",
        "No se inventan selecciones ni probabilidades."
    ])
    send_telegram("\n".join(lines))


def main():
    if not TELEGRAM_TOKEN or not CHAT_IDS:
        raise RuntimeError("Configura TELEGRAM_TOKEN y TELEGRAM_CHAT_ID en GitHub Secrets.")
    mode = os.getenv("REPORT_MODE", "").lower()
    if mode == "tennis":
        tennis_report()
    elif mode == "nba":
        nba_report()
    else:
        raise RuntimeError("REPORT_MODE debe ser tennis o nba.")


if __name__ == "__main__":
    main()
