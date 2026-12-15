import os
import sys
import requests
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
    payload = get_json(
        f"{TENNIS_BASE}/fixtures",
        {"X-API-Key": TENNIS_KEY}
    )
    fixtures = rows(payload)
    today = datetime.now(ECUADOR).date()
    upcoming = []
    for item in fixtures:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "")).lower()
        if status not in ("scheduled", "upcoming", ""):
            continue
        start = parse_time(item.get("start_time") or item.get("start_at") or item.get("date"))
        if start and start.date() == today:
            upcoming.append((start, item))
    upcoming.sort(key=lambda pair: pair[0])

    lines = [
        "🎾 REYES SPORALERT — INFORME DIARIO",
        f"📅 {today.isoformat()} | Hora de Ecuador",
        "Partidos programados para hoy (ATP, WTA, Challenger e ITF cuando la API los incluya).",
        ""
    ]
    if not upcoming:
        lines.append("No se encontraron partidos programados para hoy en el endpoint gratuito /fixtures.")
    else:
        for start, item in upcoming[:35]:
            players = item.get("players") or {}
            p1 = players.get("p1") or {}
            p2 = players.get("p2") or {}
            names = item.get("name") or item.get("match_name")
            if not names:
                names = f"{p1.get('name', 'Jugador por confirmar')} vs {p2.get('name', 'Jugador por confirmar')}"
            tournament = item.get("tournament") or item.get("tournament_name") or "Torneo no indicado"
            tour = item.get("tour") or item.get("category") or "Circuito no indicado"
            lines.append(f"🕒 {start.strftime('%H:%M')} — {names}")
            lines.append(f"🏆 {tournament} | {tour}")
            lines.append("")
    lines.extend([
        "ℹ️ El plan gratuito permite consultar fixtures y datos de jugadores, pero no aporta historial completo/H2H ni forma reciente suficiente para calcular una ventaja estadística fiable.",
        "No se inventan pronósticos ni selecciones."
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
