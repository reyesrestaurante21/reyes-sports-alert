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
        if not isinstance(player, dict):
            return None
        profile = player.get("profile") or {}
        info = profile.get("information") or {}
        age = age_from_birthday(profile.get("birthday"))
        recent = player.get("recent") or []
        stats = player.get("recent_stats") or {}
        rank = profile.get("currentRank") or profile.get("ranking")
        if not number(rank) or rank <= 0:
            rank = None
        country_obj = profile.get("country") or {}
        country = profile.get("countryAcr") or (country_obj.get("acronym") if isinstance(country_obj, dict) else None)
        hand = info.get("plays") or profile.get("plays") or profile.get("hand")
        height = info.get("height") or profile.get("height")
        try:
            height_value = float(str(height).replace(",", ".")) if height is not None else None
        except (TypeError, ValueError):
            height_value = None
        birthday = profile.get("birthday")
        status = profile.get("playerStatus") or profile.get("status")
        physical_signals = []
        for m in recent:
            result_type = str(m.get("result_type") or "").lower()
            score = str(m.get("score") or "").lower()
            if result_type in ("retired", "walkover", "default") or any(x in score for x in ("ret.", "w/o", "walkover")):
                physical_signals.append(f"{m.get('date') or 'fecha no indicada'}: {result_type or score}")

        profile_lines = []
        if age is not None: profile_lines.append(f"Edad: {age} años")
        if birthday: profile_lines.append(f"Nacimiento: {str(birthday)[:10]}")
        if rank: profile_lines.append(f"Ranking: #{int(rank)}")
        if country: profile_lines.append(f"País: {country}")
        if hand:
            hand_text = {"R": "Diestro", "L": "Zurdo", "right": "Diestro", "left": "Zurdo"}.get(str(hand).lower(), str(hand))
            profile_lines.append(f"Mano: {hand_text}")
        if height_value is not None and height_value > 0: profile_lines.append(f"Altura: {height_value:g} cm")
        if status: profile_lines.append(f"Estado registrado: {status}")

        serve = []
        stat_labels = (
            ("firstServePercentage", "Primer saque dentro"),
            ("winningOnFirstServePercentage", "Puntos ganados con 1.º saque"),
            ("winningOnSecondServePercentage", "Puntos ganados con 2.º saque"),
            ("returnPtsWinPercentage", "Puntos ganados al resto"),
            ("breakPointsSavedPercentage", "Break points salvados"),
            ("breakPointsConvertedPercentage", "Break points convertidos"),
            ("serviceGamesWonPercentage", "Juegos de saque ganados"),
            ("returnGamesWonPercentage", "Juegos de devolución ganados"),
        )
        for key, label in stat_labels:
            value = stats.get(key)
            if number(value):
                serve.append(f"{label}: {value:.1f}%")
        for key, label in (("aces", "Aces"), ("doubleFaults", "Dobles faltas"),
                           ("servicePointsWon", "Puntos de servicio ganados"),
                           ("returnPointsWon", "Puntos de devolución ganados")):
            value = stats.get(key)
            if number(value):
                serve.append(f"{label}: {value}")
        for key, label in (("aces", "Aces"), ("double_faults", "Dobles faltas")):
            values = [m.get(key) for m in recent if number(m.get(key))]
            if values:
                serve.append(f"{label} en últimos partidos: {sum(values)} en {len(values)} partidos")

        wins = sum(1 for m in recent if m.get("outcome") == "V")
        losses = sum(1 for m in recent if m.get("outcome") == "D")
        match_lines = []
        for m in recent:
            details = [m.get("date"), "Victoria" if m.get("outcome") == "V" else "Derrota" if m.get("outcome") == "D" else None,
                       f"vs {m.get('opponent')}" if m.get("opponent") else None,
                       m.get("score"), m.get("tournament"), m.get("surface"), m.get("round")]
            detail = " | ".join(str(x) for x in details if x)
            if detail: match_lines.append(detail)
        return {
            "name": name, "age": age, "rank": rank, "wins": wins, "losses": losses,
            "profile": profile_lines, "serve": serve, "matches": match_lines,
            "physical_signals": physical_signals, "stats": stats,
            "recent_count": len(recent),
        }

    def live_profile_block(name, fixture, side):
        nested = fixture.get("player1" if side == "p1" else "player2") or {}
        player_id = fixture.get("player1_id" if side == "p1" else "player2_id")
        if not player_id and isinstance(nested, dict):
            player_id = nested.get("id")
        if not player_id:
            return None
        profile, _ = get_cached_profile(player_id, TENNIS_KEY, TENNIS_BASE, TIMEOUT)
        if not isinstance(profile, dict):
            return None
        parts = []
        rank = profile.get("ranking")
        if number(rank) and rank > 0: parts.append(f"Ranking: #{int(rank)}")
        country = profile.get("country")
        if country: parts.append(f"País: {country}")
        hand = profile.get("hand")
        if hand in ("R", "L"): parts.append("Mano: " + ("Diestro" if hand == "R" else "Zurdo"))
        height = profile.get("height_cm")
        if number(height) and height > 0: parts.append(f"Altura: {height:g} cm")
        return parts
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
    rejected = {"sin_datos_rapidapi": 0}
    api_failures = {}
    # Se muestran TODOS los partidos del calendario. Para cuidar la cuota gratuita,
    # el análisis profundo RapidAPI se distribuye entre un máximo de ocho cruces.
    if len(upcoming) <= 8:
        deep_candidates = upcoming
    else:
        indexes = sorted({round(i * (len(upcoming) - 1) / 7) for i in range(8)})
        deep_candidates = [upcoming[i] for i in indexes]
    deep_keys = {
        tuple(sorted((str(pair[2]).casefold(), str(pair[3]).casefold())))
        for pair in deep_candidates
    }
    deep_data = {}
    for _, item, p1name, p2name in deep_candidates:
        inspected += 1
        data, status = fetch_daily_matchup_analysis(
            os.getenv("TENNIS_RAPIDAPI_KEY"), p1name, p2name, max_recent=5
        )
        key = tuple(sorted((str(p1name).casefold(), str(p2name).casefold())))
        if data:
            deep_data[key] = data
        else:
            reason = str(status or "causa_no_informada")
            api_failures[reason] = api_failures.get(reason, 0) + 1

    lines = [
        "🎾 REYES SPORALERT — CARTILLA DE PARTIDOS",
        f"📅 {today.isoformat()} | Hora de Ecuador",
        f"Partidos programados: {len(upcoming)}",
        "Cada ficha incluye los datos que el proveedor devuelve; los campos ausentes se omiten.",
        ""
    ]
    for start_time, item, p1name, p2name in upcoming:
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append(f"🕒 {start_time.strftime('%H:%M')} — {p1name} vs {p2name}")
        context = [item.get("tournament"), item.get("tour"), item.get("surface"),
                   item.get("round_label") or item.get("round")]
        context = [str(x) for x in context if x]
        if context:
            lines.append("🏆 " + " | ".join(context))

        key = tuple(sorted((str(p1name).casefold(), str(p2name).casefold())))
        data = deep_data.get(key) or {}
        players = data.get("players") or {}
        for side, name in (("p1", p1name), ("p2", p2name)):
            player = players.get(side)
            block = player_block(name, player) if player else None
            if block:
                lines.append(f"\n👤 {name}")
                if block["profile"]:
                    lines.append("📋 " + " | ".join(block["profile"]))
                if block["recent_count"]:
                    lines.append(f"🎾 Últimos {block['recent_count']} partidos: {block['wins']} victorias / {block['losses']} derrotas")
                    lines.append("📚 Resultados recientes:")
                    lines.extend("  • " + match for match in block["matches"])
                if block["serve"]:
                    lines.append("🎾 Estadísticas de saque y devolución:")
                    lines.extend("  • " + stat for stat in block["serve"])
                if block["physical_signals"]:
                    lines.append("⚠️ Retiros/abandonos documentados:")
                    lines.extend("  • " + signal for signal in block["physical_signals"])
            else:
                live_parts = live_profile_block(name, item, side)
                if live_parts:
                    lines.append(f"\n👤 {name}")
                    lines.append("📋 " + " | ".join(live_parts))

        h2h = data.get("h2h") or []
        if h2h:
            wins1 = sum(1 for m in h2h if m.get("winner") == p1name)
            wins2 = sum(1 for m in h2h if m.get("winner") == p2name)
            lines.append(f"\n🤝 H2H: {len(h2h)} enfrentamientos | {p1name}: {wins1} - {p2name}: {wins2}")
            for match in h2h[:10]:
                detail = [match.get("date"), match.get("winner"), "venció a", match.get("loser"),
                          match.get("score"), match.get("tournament"), match.get("round")]
                lines.append("  • " + " | ".join(str(x) for x in detail if x))
        odds = item.get("odds") or item.get("pre_match_odds") or {}
        if isinstance(odds, dict):
            odds_parts = []
            for label, keys in (("Cuota jugador 1", ("player1", "odds1", "home")),
                                ("Cuota jugador 2", ("player2", "odds2", "away"))):
                value = next((odds.get(k) for k in keys if odds.get(k) is not None), None)
                if value is not None: odds_parts.append(f"{label}: {value}")
            if odds_parts:
                lines.append("💹 " + " | ".join(odds_parts))
        if data.get("h2h_checked") and not h2h:
            lines.append("🤝 Sin enfrentamientos previos registrados en la consulta.")
        lines.append("")

    published = len(upcoming)
    lines.extend([
        f"Partidos publicados: {published} | Cruces revisados en profundidad con RapidAPI: {inspected}.",
        "Consultas RapidAPI sin datos: " + (" | ".join(f"{key}: {value}" for key, value in api_failures.items()) if api_failures else "ninguna"),
        "Fuentes: calendario y perfiles Live Tennis FREE; biografía, forma reciente, estadísticas y H2H de RapidAPI cuando están disponibles.",
        "No se infieren lesiones ni se inventan estadísticas."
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
