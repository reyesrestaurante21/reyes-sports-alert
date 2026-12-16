import os
import sys
import requests
import time
from tennis_cache import get_cached_profile
from tennis_enrichment import fetch_daily_matchup_analysis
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
            last_error = None
            for attempt in range(3):
                try:
                    response = requests.post(
                        url, json={"chat_id": chat_id, "text": chunk}, timeout=TIMEOUT
                    )
                    response.raise_for_status()
                    last_error = None
                    break
                except (requests.Timeout, requests.ConnectionError) as exc:
                    last_error = exc
                    if attempt < 2:
                        time.sleep(2 * (attempt + 1))
            if last_error:
                raise last_error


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
    upcoming, seen = [], set()
    for item in fixtures:
        if not isinstance(item, dict) or str(item.get("status") or "").lower() != "scheduled":
            continue
        start_time = parse_time(item.get("start_time"))
        if not start_time or start_time.date() != today:
            continue
        p1 = str(item.get("player1_name") or "").strip()
        p2 = str(item.get("player2_name") or "").strip()
        if not p1 or not p2 or "double" in str(item.get("tour") or "").lower():
            continue
        fixture_id = item.get("id")
        if fixture_id is not None and fixture_id in seen:
            continue
        if fixture_id is not None:
            seen.add(fixture_id)
        upcoming.append((start_time, item, p1, p2))
    upcoming.sort(key=lambda x: x[0])

    from tennis_enrichment import fetch_daily_matchup_analysis

    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def age_from_birthday(value):
        try:
            born = datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
            today_local = datetime.now(ECUADOR).date()
            return today_local.year - born.year - ((today_local.month, today_local.day) < (born.month, born.day))
        except (TypeError, ValueError):
            return None

    def pct(stats, key):
        value = stats.get(key)
        return f"{value:.1f}%" if number(value) else None

    def player_block(name, player):
        profile = player.get("profile") or {}
        info = profile.get("information") or {}
        age = age_from_birthday(profile.get("birthday"))
        recent = player.get("recent") or []
        stats = player.get("recent_stats") or {}
        sample = stats.get("statMatchesPlayed")
        required_rates = ("firstServePercentage", "winningOnFirstServePercentage", "winningOnSecondServePercentage")
        if age is None or len(recent) < 5 or not number(sample) or sample < 3:
            return None
        if not all(number(stats.get(k)) for k in required_rates):
            return None

        wins = sum(1 for m in recent if m.get("outcome") == "V")
        losses = sum(1 for m in recent if m.get("outcome") == "D")
        if wins + losses != 5:
            return None

        rank = profile.get("currentRank")
        if not number(rank) or rank <= 0:
            rank = None
        country = profile.get("countryAcr") or (profile.get("country") or {}).get("acronym")
        hand = info.get("plays")
        height = info.get("height") or profile.get("height")
        try:
            height_value = float(str(height).replace(",", ".")) if height is not None else None
        except (TypeError, ValueError):
            height_value = None
        status = profile.get("playerStatus")
        physical_signals = []
        for m in recent:
            result_type = str(m.get("result_type") or "").lower()
            score = str(m.get("score") or "").lower()
            if result_type in ("retired", "walkover", "default") or any(x in score for x in ("ret.", "w/o", "walkover")):
                physical_signals.append(f"{m.get('date') or 'fecha no indicada'}: {result_type or score}")
        profile_lines = [f"Edad: {age}"]
        if rank:
            profile_lines.append(f"Ranking: #{int(rank)}")
        if country:
            profile_lines.append(f"País: {country}")
        if hand:
            profile_lines.append(f"Mano: {hand}")
        if height_value is not None and height_value > 0:
            profile_lines.append(f"Altura: {height_value:g} cm")
        if status:
            profile_lines.append(f"Estado competitivo registrado: {status}")
        profile_lines.append(
            "Retiros/abandonos en últimos 5: " + (", ".join(physical_signals) if physical_signals else "ninguno registrado")
        )

        serve = []
        first = pct(stats, "firstServePercentage")
        first_won = pct(stats, "winningOnFirstServePercentage")
        second_won = pct(stats, "winningOnSecondServePercentage")
        return_won = pct(stats, "returnPtsWinPercentage")
        if first: serve.append(f"Primer saque dentro: {first}")
        if first_won: serve.append(f"Puntos ganados con 1.º: {first_won}")
        if second_won: serve.append(f"Puntos ganados con 2.º: {second_won}")
        if return_won: serve.append(f"Puntos ganados al resto: {return_won}")
        aces_rows = [m.get("aces") for m in recent if number(m.get("aces"))]
        df_rows = [m.get("double_faults") for m in recent if number(m.get("double_faults"))]
        if aces_rows:
            serve.append(f"Aces: {sum(aces_rows) / len(aces_rows):.1f}/partido ({len(aces_rows)} partidos con dato)")
        if df_rows:
            serve.append(f"Dobles faltas: {sum(df_rows) / len(df_rows):.1f}/partido ({len(df_rows)} partidos con dato)")
        if len(serve) < 3:
            return None

        match_lines = []
        for m in recent:
            details = [m.get("date"), "Victoria" if m.get("outcome") == "V" else "Derrota",
                       f"vs {m.get('opponent')}" if m.get("opponent") else None,
                       m.get("score"), m.get("tournament"), m.get("surface")]
            match_lines.append(" | ".join(str(x) for x in details if x))
        return {
            "name": name, "age": age, "rank": rank, "wins": wins, "losses": losses,
            "profile": profile_lines, "serve": serve, "matches": match_lines,
            "physical_signals": physical_signals, "stats": stats,
        }

    def h2h_block(data, p1name, p2name):
        if not data.get("h2h_checked"):
            return ["H2H: consulta no confirmada."]
        h2h = data.get("h2h") or []
        if not h2h:
            return ["H2H: sin enfrentamientos previos registrados."]
        wins1 = sum(1 for m in h2h if m.get("winner") == (data["players"]["p1"]["identity"].get("name")))
        wins2 = sum(1 for m in h2h if m.get("winner") == (data["players"]["p2"]["identity"].get("name")))
        lines = [f"H2H: {len(h2h)} enfrentamientos | {p1name}: {wins1} - {p2name}: {wins2}"]
        for m in h2h[:5]:
            lines.append(f"  • {m.get('date')}: {m.get('winner')} ganó a {m.get('loser')} ({m.get('score') or 'marcador no publicado'})")
        return lines

    lines = [
        "🎾 REYES SPORALERT — INFORME ESTADÍSTICO",
        f"📅 {today.isoformat()} | Hora de Ecuador",
        f"Calendario consultado: {len(upcoming)} partidos.",
        "Filtro estricto: solo se publican cruces con edad, cinco resultados recientes y métricas de saque verificables para ambos jugadores.",
        ""
    ]

    published = 0
    inspected = 0
    rejected = {
        "menos_de_5_resultados": 0,
        "datos_jugador_1_incompletos": 0,
        "datos_jugador_2_incompletos": 0,
    }
    api_failures = {}
    # Control de consumo API: toma hasta ocho cruces repartidos durante el día,
    # para no concentrar la muestra únicamente en los primeros horarios.
    if len(upcoming) <= 8:
        candidates = upcoming
    else:
        indexes = sorted({round(i * (len(upcoming) - 1) / 7) for i in range(8)})
        candidates = [upcoming[i] for i in indexes]
    for start_time, item, p1name, p2name in candidates:
        inspected += 1
        data, status = fetch_daily_matchup_analysis(
            os.getenv("TENNIS_RAPIDAPI_KEY"), p1name, p2name, max_recent=5
        )
        if not data:
            reason = str(status or "causa_no_informada")
            api_failures[reason] = api_failures.get(reason, 0) + 1
            continue
        players = data.get("players") or {}
        if len(players.get("p1", {}).get("recent") or []) < 5 or len(players.get("p2", {}).get("recent") or []) < 5:
            rejected["menos_de_5_resultados"] += 1
            continue
        p1 = player_block(p1name, players["p1"])
        p2 = player_block(p2name, players["p2"])
        if not p1:
            rejected["datos_jugador_1_incompletos"] += 1
        if not p2:
            rejected["datos_jugador_2_incompletos"] += 1
        if not p1 or not p2:
            continue

        published += 1
        context = [item.get("tournament"), item.get("tour"), item.get("surface"), item.get("round_label") or item.get("round")]
        lines.append(f"━━━━━━━━━━━━━━━━")
        lines.append(f"🕒 {start_time.strftime('%H:%M')} — {p1name} vs {p2name}")
        lines.append("🏆 " + " | ".join(str(x) for x in context if x))
        for player in (p1, p2):
            lines.append(f"\n👤 {player['name']} — {player['wins']}V / {player['losses']}D en últimos 5")
            lines.append(" | ".join(player["profile"]))
            lines.append("📊 Saque y devolución (" + str(int(player["stats"]["statMatchesPlayed"])) + " partidos con estadísticas):")
            lines.extend("  • " + x for x in player["serve"])
            lines.append("🎾 Últimos 5 resultados:")
            lines.extend("  • " + x for x in player["matches"])
        lines.extend("🤝 " + x if i == 0 else "  • " + x for i, x in enumerate(h2h_block(data, p1name, p2name)))
        if p1["physical_signals"] or p2["physical_signals"]:
            lines.append("⚠️ Señales registradas de retiro/abandono reciente; no equivalen por sí solas a un diagnóstico médico.")
        else:
            lines.append("🩺 En los últimos 5 resultados no constan retiros/abandonos. Esto no confirma ausencia de lesión.")
        lines.append("📌 Comparación objetiva: revisar diferencias en forma reciente, saque y devolución; no se genera pronóstico automático.")
        lines.append("")

    if published == 0:
        lines.append("No se publica ningún partido: en los primeros cruces revisados no se pudo verificar simultáneamente edad, cinco resultados recientes y estadísticas de saque/devolución para ambos jugadores.")
    lines.extend([
        "",
        f"Partidos revisados en profundidad: {inspected} | Análisis completos publicados: {published}.",
        "Motivos de descarte por filtro: " + " | ".join(f"{key}: {value}" for key, value in rejected.items()),
        "Fallos de consulta RapidAPI: " + (" | ".join(f"{key}: {value}" for key, value in api_failures.items()) if api_failures else "ninguno"),
        "Estado físico: solo se reportan estados del proveedor y retiros/abandonos documentados; no se infieren lesiones.",
        "Fuentes: Matchstat/RapidAPI para biografía, forma reciente, estadísticas y H2H. Live Tennis se utiliza para el calendario.",
        "No se inventan valores ni se sustituyen datos ausentes por ceros."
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
