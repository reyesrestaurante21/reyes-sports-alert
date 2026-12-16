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

    # Resolver perfiles Live Tennis por ID de fixture o búsqueda de nombre.
    profile_map = {}
    profile_status = {}
    resolved_live_ids = {}
    profile_ids = []
    live_headers = {"X-API-Key": TENNIS_KEY}

    def resolve_live_player_id(player_name):
        try:
            found = rows(get_json(
                f"{TENNIS_BASE}/players", live_headers,
                {"search": player_name, "limit": 20}
            ))
        except requests.RequestException as exc:
            print(f"Live player search skipped: {type(exc).__name__}")
            return None
        target = str(player_name or "").strip().casefold()
        target_parts = target.replace(".", " ").split()
        target_initial = target_parts[0][:1] if target_parts else ""
        target_surname = target_parts[-1] if len(target_parts) > 1 else ""
        exact = [p for p in found if isinstance(p, dict)
                 and str(p.get("name") or "").strip().casefold() == target
                 and p.get("id") is not None]
        if len(exact) == 1:
            return exact[0]["id"]
        # Fixtures can abbreviate given names (e.g. "J. Sinner").
        # Accept only a unique same-surname + same-initial candidate.
        candidates = []
        for p in found:
            if not isinstance(p, dict) or p.get("id") is None:
                continue
            parts = str(p.get("name") or "").casefold().replace(".", " ").split()
            if len(parts) >= 2 and target_surname and parts[-1] == target_surname and parts[0][:1] == target_initial:
                candidates.append(p)
        return candidates[0]["id"] if len(candidates) == 1 else None

    for _, item, player1, player2 in upcoming:
        tour = str(item.get("tour") or "").lower()
        if "doubles" in tour or "double" in tour:
            continue
        for field, player_name in (("player1_id", player1), ("player2_id", player2)):
            player_id = item.get(field)
            if player_id is None:
                player_id = resolve_live_player_id(player_name)
            if player_id is not None:
                resolved_live_ids[player_name] = str(player_id)
                if str(player_id) not in profile_ids:
                    profile_ids.append(str(player_id))

    for player_id in profile_ids[:24]:
        profile, status = get_cached_profile(player_id, TENNIS_KEY, TENNIS_BASE, TIMEOUT)
        if profile:
            profile_map[player_id] = profile
        profile_status[player_id] = status

    def profile_summary(player_name):
        profile = profile_map.get(resolved_live_ids.get(player_name, ""))
        if not profile:
            return ""
        parts = []
        ranking = profile.get("ranking")
        if isinstance(ranking, int) and ranking > 0:
            parts.append(f"Ranking #{ranking}")
        country = profile.get("country")
        if country:
            parts.append(f"País: {country}")
        hand = profile.get("hand")
        if hand in ("R", "L"):
            parts.append("Diestro" if hand == "R" else "Zurdo")
        height = profile.get("height_cm")
        if isinstance(height, (int, float)) and height > 0:
            parts.append(f"Altura: {height:g} cm")
        ratings = profile.get("stats") or {}
        ratings = ratings.get("ratings") if isinstance(ratings, dict) else None
        if isinstance(ratings, dict):
            for key, value in ratings.items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    parts.append(f"Elo {key.upper()}: {value:g}")
        return " | ".join(parts)

    # Forma reciente y estadísticas de partido desde RapidAPI/Matchstat.
    # Los IDs/nombres se toman del propio fixture enriquecido, no se adivinan.
    rapid_players = []
    fixture_sources = {}
    for _, item, player1, player2 in upcoming:
        extra = find_enrichment(enrichment_map, player1, player2)
        fixture_sources[(player1, player2)] = extra or {}
        if not extra:
            continue
        for side, fixture_name in ((1, player1), (2, player2)):
            source_name = extra.get(f"source_player{side}") or fixture_name
            rapid_players.append({
                "id": extra.get(f"player{side}_id"),
                "name": source_name,
                "tour": extra.get("tour"),
            })
    recent_map, recent_status = fetch_recent_player_matches(
        os.getenv("TENNIS_RAPIDAPI_KEY"), rapid_players, max_players=12
    )

    def recent_form(name, extra=None, side=None):
        canonical = (extra or {}).get(f"source_player{side}") if side else None
        lookup_name = canonical or name
        key = "".join(ch for ch in str(lookup_name or "").lower() if ch.isalnum())
        return recent_map.get(key, [])

    def recent_serve_summary(matches):
        aliases = {
            "aces": ("acesGm", "aces", "ace"),
            "dobles faltas": ("doubleFaultsGm", "doubleFaults", "double_faults"),
            "primer saque dentro": ("firstServeGm",),
            "intentos primer saque": ("firstServeOfGm",),
            "puntos ganados primer saque": ("winningOnFirstServeGm",),
            "puntos jugados primer saque": ("winningOnFirstServeOfGm",),
            "puntos ganados segundo saque": ("winningOnSecondServeGm",),
            "puntos jugados segundo saque": ("winningOnSecondServeOfGm",),
        }
        totals = {}
        def walk(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if isinstance(item, (int, float)) and not isinstance(item, bool):
                        yield str(key), item
                    else:
                        yield from walk(item)
            elif isinstance(value, list):
                for item in value:
                    yield from walk(item)
        for match in matches:
            for key, value in walk(match.get("stats") or {}):
                for label, names in aliases.items():
                    if key in names:
                        totals[label] = totals.get(label, 0) + value
        out = []
        sample = max(1, len(matches))
        if "aces" in totals:
            out.append(f"Aces: {totals['aces'] / sample:.1f} por partido")
        if "dobles faltas" in totals:
            out.append(f"Dobles faltas: {totals['dobles faltas'] / sample:.1f} por partido")
        if totals.get("intentos primer saque", 0) > 0 and "primer saque dentro" in totals:
            out.append(f"Primer saque dentro: {100 * totals['primer saque dentro'] / totals['intentos primer saque']:.1f}%")
        if totals.get("puntos jugados primer saque", 0) > 0 and "puntos ganados primer saque" in totals:
            out.append(f"Puntos ganados con 1.er saque: {100 * totals['puntos ganados primer saque'] / totals['puntos jugados primer saque']:.1f}%")
        if totals.get("puntos jugados segundo saque", 0) > 0 and "puntos ganados segundo saque" in totals:
            out.append(f"Puntos ganados con 2.º saque: {100 * totals['puntos ganados segundo saque'] / totals['puntos jugados segundo saque']:.1f}%")
        return out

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
        useful_fixtures = 0
        for start_time, item, player1, player2 in upcoming:
            extra = fixture_sources.get((player1, player2)) or {}
            form1 = recent_form(player1, extra, 1)
            form2 = recent_form(player2, extra, 2)
            profile1 = profile_summary(player1)
            profile2 = profile_summary(player2)
            stats = (extra.get("h2h_stats") or {})
            stats1 = stats.get("player1Stats") or {}
            stats2 = stats.get("player2Stats") or {}
            useful = bool(form1 or form2 or profile1 or profile2 or stats1 or stats2 or extra.get("past_matches") or extra.get("h2h"))
            if not useful:
                continue
            useful_fixtures += 1
            tournament = item.get("tournament")
            tour = item.get("tour")
            surface = item.get("surface")
            round_name = item.get("round_label") or item.get("round")
            context = " | ".join(str(x) for x in (tournament, tour, surface, round_name) if x)
            lines.append(f"🕒 {start_time.strftime('%H:%M')} — {player1} vs {player2}")
            if context:
                lines.append(f"🏆 {context}")
            if extra:
                h2h_text = extra.get("h2h")
                if h2h_text:
                    lines.append(f"🤝 H2H: {h2h_text}")
                elif isinstance(extra.get("h2h_matches"), (int, float)):
                    h1, h2 = extra.get("h2h_p1_wins"), extra.get("h2h_p2_wins")
                    if isinstance(h1, (int, float)) and isinstance(h2, (int, float)):
                        lines.append(f"🤝 H2H: {extra['h2h_matches']} partidos | {player1} {h1} - {player2} {h2}")
                    else:
                        lines.append(f"🤝 H2H: {extra['h2h_matches']} partidos registrados")
                if stats1 or stats2:
                    stat_fields = (
                        ("Aces", "aces", False),
                        ("Primer saque dentro", "firstServePercentage", True),
                        ("Puntos ganados con 1.er saque", "winningOnFirstServePercentage", True),
                        ("Puntos ganados con 2.º saque", "winningOnSecondServePercentage", True),
                        ("Break points convertidos", "breakpointsWonPercentage", True),
                    )
                    for label, field, percent in stat_fields:
                        v1, v2 = stats1.get(field), stats2.get(field)
                        if isinstance(v1, (int, float)) or isinstance(v2, (int, float)):
                            a = f"{v1:g}{'%' if percent else ''}" if isinstance(v1, (int, float)) else ""
                            b = f"{v2:g}{'%' if percent else ''}" if isinstance(v2, (int, float)) else ""
                            lines.append(f"   {label}: {player1} {a} | {player2} {b}")
                for old in (extra.get("past_matches") or [])[:5]:
                    if old.get("winner") and old.get("loser"):
                        detail = " | ".join(str(x) for x in (
                            old.get("date"), old.get("winner") + " venció a " + old.get("loser"),
                            old.get("score"), old.get("tournament")
                        ) if x)
                        lines.append(f"   H2H previo: {detail}")
            for player_name, form, profile in ((player1, form1, profile1), (player2, form2, profile2)):
                if profile:
                    lines.append(f"👤 {player_name}: {profile}")
                if form:
                    wins = sum(1 for match in form if match.get("outcome") == "Victoria")
                    losses = sum(1 for match in form if match.get("outcome") == "Derrota")
                    lines.append(f"🎾 Últimos {len(form)} partidos: {wins} ganados - {losses} perdidos")
                    for match in form:
                        detail = " | ".join(str(x) for x in (
                            match.get("date"), match.get("outcome"), match.get("opponent"),
                            match.get("score"), match.get("tournament")
                        ) if x)
                        lines.append(f"   • {detail}")
                    for stat_line in recent_serve_summary(form):
                        lines.append(f"   • {stat_line}")
            lines.append("")
        if useful_fixtures == 0:
            lines.append("No se encontraron datos estadísticos verificables para los partidos de hoy; se omitieron los fixtures sin información útil.")

    if incomplete:
        lines.append(f"ℹ️ Se omitieron {incomplete} fixtures sin ambos nombres o sin hora confirmada. No se muestran marcadores de posición.")
    lines.extend([
        "",
        f"👤 Perfiles Live Tennis: {len(profile_map)} | Forma reciente RapidAPI: {recent_status}",
        "📊 Fuentes: Live Tennis FREE para perfiles/ranking/mano y RapidAPI/Matchstat para H2H, últimos resultados y estadísticas de partido disponibles.",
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
