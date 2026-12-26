import os
import sys
import requests
import time
from tennis_cache import get_cached_profile
from tennis_enrichment import fetch_daily_matchup_analysis, fetch_tennis_enrichment, find_enrichment
from cito_enrichment import fetch_cito_upcoming, find_cito_match
from sportstats_enrichment import fetch_sportstats_matches, find_sportstats_match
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
    last_response = None
    for attempt in range(4):
        response = requests.get(url, headers=headers, params=params or {}, timeout=TIMEOUT)
        if response.status_code == 429:
            last_response = response
            try:
                limit_payload = response.json()
            except ValueError:
                limit_payload = {}
            error_code = str(limit_payload.get("error") or "").lower() if isinstance(limit_payload, dict) else ""
            scope = str(limit_payload.get("scope") or "").lower() if isinstance(limit_payload, dict) else ""
            if scope == "day" or error_code == "abuse_throttled":
                raise RuntimeError("Cuota diaria FREE de Live Tennis alcanzada; no se reintenta para proteger la clave.")
            retry_after = response.headers.get("Retry-After")
            try:
                wait_seconds = int(retry_after)
            except (TypeError, ValueError):
                wait_seconds = 20 * (attempt + 1)
            if wait_seconds > 90:
                raise RuntimeError("Live Tennis indicó una espera larga por límite; se detiene la consulta sin consumir más cuota.")
            wait_seconds = min(max(wait_seconds, 5), 90)
            if attempt < 3:
                print(f"Live Tennis limitó la consulta por minuto (429); reintento en {wait_seconds}s.")
                time.sleep(wait_seconds)
                continue
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, (dict, list)):
            raise RuntimeError("La API devolvió un formato inesperado.")
        return payload
    if last_response is not None:
        raise RuntimeError("Live Tennis mantiene el límite 429 tras varios reintentos; no se genera una cartilla incompleta.")
    raise RuntimeError("No se pudo consultar Live Tennis.")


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


def tennis_report_fallback():
    """Procesa cada calendario con datos estadísticos de su propio proveedor."""
    from cito_enrichment import (
        fetch_cito_player, fetch_cito_player_form, save_cito_cache
    )

    today = datetime.now(ECUADOR).date()
    rapid, rapid_status = fetch_tennis_enrichment(os.getenv("TENNIS_RAPIDAPI_KEY"), today)
    cito, cito_status = fetch_cito_upcoming(os.getenv("CITOAPI_KEY"), today, limit=100)
    sport, sport_status = fetch_sportstats_matches(os.getenv("SPORTSTATSAPI_KEY"), today)

    lines = [
        "🎾 REYES — DAILY TENNIS",
        f"📅 {today.isoformat()} | 🇪🇨 Hora de Ecuador",
        f"Calendarios: RapidAPI {rapid_status} | Cito {cito_status} | SportStatsAPI {sport_status}",
        "📌 Informe diario de partidos, forma reciente, rankings y mercado. Cada dato conserva su fuente; no se mezclan estadísticas entre APIs.",
        "🧭 Calendario principal: SportStatsAPI. Cito y RapidAPI consultan sus propios calendarios de forma independiente.",
        "🔒 Live Tennis: pausada por cuota; no condiciona ni bloquea las demás fuentes.",
        "",
    ]

    candidates = []
    for item in rapid.values():
        p1, p2 = item.get("source_player1"), item.get("source_player2")
        if p1 and p2:
            candidates.append({
                "source": "RapidAPI", "p1": p1, "p2": p2,
                "tour": item.get("tour"), "surface": item.get("surface"),
                "tournament": item.get("tournament"), "round": item.get("round"),
                "start": parse_time(item.get("start_time")),
                "odds_p1": item.get("odds_p1"),
                "odds_p2": item.get("odds_p2"),
                "bookmaker": item.get("bookmaker"),
            })
    for item in cito:
        p1, p2 = item.get("player1"), item.get("player2")
        if p1 and p2:
            candidates.append({
                "source": "Cito", "p1": p1, "p2": p2,
                "tour": item.get("tour"), "surface": item.get("surface"),
                "tournament": item.get("tournament"), "start": item.get("start_local"),
            })
    # SportStatsAPI se conserva como calendario independiente. No se le atribuyen
    # estadísticas de otra API ni se usa para completar partidos ajenos.
    for item in sport:
        p1, p2 = item.get("player1"), item.get("player2")
        if p1 and p2:
            candidates.append({
                "source": "SportStatsAPI", "p1": p1, "p2": p2,
                "tour": item.get("tour"), "surface": item.get("surface"),
                "tournament": item.get("tournament"),
                "start": parse_time(item.get("start_at")),
            })

    # Regla estricta: Telegram solo muestra partidos con hora confirmada
    # y comienzo futuro según la hora local de Ecuador. Se excluyen los ya
    # iniciados/finalizados y también los que no traen hora verificable.
    now_ec = datetime.now(ECUADOR)
    before_filter = len(candidates)
    candidates = [
        candidate for candidate in candidates
        if candidate.get("start") is not None and candidate["start"] > now_ec
    ]
    excluded_count = before_filter - len(candidates)
    lines.append(
        f"🛡️ Filtro horario: {len(candidates)} partidos futuros; "
        f"{excluded_count} excluidos por estar iniciados, finalizados o sin hora verificable."
    )

    source_order = {"SportStatsAPI": 0, "Cito": 1, "RapidAPI": 2}

    def has_verified_market_odds(candidate):
        try:
            return (
                float(candidate.get("odds_p1")) > 1.0
                and float(candidate.get("odds_p2")) > 1.0
            )
        except (TypeError, ValueError):
            return False

    # Priorizar para análisis profundo los partidos que sí traen dos cuotas
    # válidas; no se confunde disponibilidad de cuota con valor de apuesta.
    candidates.sort(key=lambda x: (
        source_order.get(x["source"], 99),
        not has_verified_market_odds(x),
        x["start"] is None,
        x["start"] or datetime.max.replace(tzinfo=ECUADOR)
    ))
    lines.append(f"🎾 PARTIDOS EN CALENDARIO: {len(candidates)} | Fuentes: RapidAPI, Cito y SportStatsAPI")

    # Tarjetas de mercado: cuotas observadas y probabilidades implícitas.
    # La normalización elimina el margen proporcional de la casa solo como
    # referencia matemática; no equivale a una probabilidad propia ni a un pick.
    market_rows = []
    for candidate in candidates:
        if candidate["source"] != "RapidAPI":
            continue
        try:
            odd1 = float(candidate.get("odds_p1"))
            odd2 = float(candidate.get("odds_p2"))
            if not (1.01 <= odd1 <= 100 and 1.01 <= odd2 <= 100):
                continue
        except (TypeError, ValueError):
            continue
        raw1, raw2 = 1 / odd1, 1 / odd2
        overround = raw1 + raw2
        fair1, fair2 = raw1 / overround, raw2 / overround
        market_rows.append((candidate, odd1, odd2, raw1, raw2, fair1, fair2, overround))
    # REYES SPORT: listar cada lado con cuota decimal verificable <= 1.10.
    # No exige que ambos lados tengan precio: un lado válido basta para incluirlo.
    select_rows = []
    for candidate in candidates:
        if candidate["source"] != "RapidAPI":
            continue
        for side, player, opponent, raw_odd in (
            ("p1", candidate["p1"], candidate["p2"], candidate.get("odds_p1")),
            ("p2", candidate["p2"], candidate["p1"], candidate.get("odds_p2")),
        ):
            try:
                odd = float(raw_odd)
            except (TypeError, ValueError):
                continue
            if 1.01 <= odd <= 1.10:
                select_rows.append({
                    "candidate": candidate, "side": side, "player": player,
                    "opponent": opponent, "odd": odd,
                })

    lines.extend(["", "╔══════════════════════════════════╗",
                  "   🎯 REYES SPORT — TENIS ≤ 1.10",
                  "╚══════════════════════════════════╝"])
    lines.append("Filtro: todos los lados con cuota prepartido verificable entre 1.01 y 1.10, desde RapidAPI. Se muestran precios, no pronósticos ni garantías.")
    if not select_rows:
        lines.append("⚪ No se encontraron cuotas verificables de 1.10 o inferiores en los partidos consultados.")
    else:
        for pick in select_rows:
            item = pick["candidate"]
            start_label = item["start"].strftime("%H:%M") + " Ecuador" if item.get("start") else "hora no confirmada"
            lines.extend(["", "🎾 " + pick["player"] + " vs " + pick["opponent"],
                          "🏆 " + (item.get("tournament") or "Torneo no indicado"),
                          "🕒 " + start_label,
                          "💹 Cuota: " + format(pick["odd"], ".2f") + " | " + (item.get("bookmaker") or "Casa no indicada"),
                          "📡 Fuente: RapidAPI / Matchstat"])

    lines.extend(["", "╔══════════════════════════════╗",
                  "   💹 CUOTAS Y PROBABILIDADES DE MERCADO",
                  "╚══════════════════════════════╝"])
    if market_rows:
        for candidate, odd1, odd2, raw1, raw2, fair1, fair2, overround in market_rows:
            bookmaker = candidate.get("bookmaker") or "Casa no informada"
            lines.extend([
                "",
                f"🎾 {candidate['p1']}  vs  {candidate['p2']}",
                f"🏆 {candidate.get('tournament') or 'Torneo no informado'}"
                + (f" | {candidate.get('tour', '').upper()}" if candidate.get("tour") else ""),
                (f"🕒 {candidate['start'].strftime('%H:%M')} Ecuador" if candidate.get("start") else "🕒 Hora no confirmada"),
                f"🏷️ Casa: {bookmaker}",
                f"┌ CUOTA 1  {odd1:.2f}  │  CUOTA 2  {odd2:.2f}",
                f"│ {candidate['p1']}: {raw1*100:.1f}% implícita",
                f"│ {candidate['p2']}: {raw2*100:.1f}% implícita",
                f"└ Prob. normalizada sin margen: {fair1*100:.1f}% / {fair2*100:.1f}%",
                f"📐 Margen de mercado estimado: {(overround-1)*100:.1f}%",
                "🔎 Lectura: precio de mercado; todavía no es una apuesta de valor.",
            ])
    else:
        lines.append("No llegaron dos cuotas prepartido verificables desde RapidAPI. No se estiman ni se inventan precios.")
    if not candidates:
        lines.extend([
            "",
            "⚠️ No quedan partidos futuros con hora verificable para hoy.",
            "Los encuentros ya iniciados/finalizados y los horarios desconocidos se excluyen. No se generan selecciones ni estadísticas inventadas.",
        ])
        save_cito_cache()
        send_telegram("\n".join(lines))
        return

    # Límite independiente por proveedor para proteger cada cuota FREE.
    analysed = {"RapidAPI": 0, "Cito": 0, "SportStatsAPI": 0}
    rapid_key = os.getenv("TENNIS_RAPIDAPI_KEY")
    cito_key = os.getenv("CITOAPI_KEY")

    def surface_key(value):
        """Normaliza superficies sin asumir equivalencias no devueltas por la API."""
        text = str(value or "").strip().lower()
        if "clay" in text or "arcilla" in text:
            return "clay"
        if "grass" in text or "césped" in text or "cesped" in text:
            return "grass"
        if "hard" in text or "dura" in text:
            return "hard"
        if "carpet" in text or "alfombra" in text:
            return "carpet"
        return text

    def show_recent(label, recent, provider, target_surface=None):
        valid = [match for match in recent if isinstance(match, dict)] if isinstance(recent, list) else []
        if not valid:
            lines.append(f"📚 Últimos 3 partidos de {label}: no disponibles en {provider}; no se inventan resultados.")
            return 0

        selected = valid[:3]
        wins = losses = 0
        surface_wins = surface_losses = surface_count = 0
        dated_matches = []
        lines.append(f"📚 ÚLTIMOS 3 PARTIDOS — {label} ({provider})")

        for index, match in enumerate(selected, 1):
            outcome_value = match.get("outcome") or match.get("result") or match.get("won")
            outcome = str(outcome_value or "").strip().lower()
            is_win = outcome in ("v", "w", "win", "won", "victoria", "true", "1")
            is_loss = outcome in ("d", "l", "loss", "lost", "derrota", "false", "0")
            if is_win:
                wins += 1
            elif is_loss:
                losses += 1

            raw_date = match.get("date") or match.get("match_date")
            date_display = str(raw_date)[:10] if raw_date else None
            try:
                match_date = datetime.fromisoformat(str(raw_date)[:10]).date() if raw_date else None
            except (TypeError, ValueError):
                match_date = None
            if match_date:
                dated_matches.append(match_date)

            match_surface = match.get("surface")
            same_surface = (
                target_surface and match_surface
                and surface_key(match_surface) == surface_key(target_surface)
            )
            if same_surface:
                surface_count += 1
                if is_win:
                    surface_wins += 1
                elif is_loss:
                    surface_losses += 1

            outcome_display = (
                "V" if is_win else "D" if is_loss
                else str(outcome_value) if outcome_value not in (None, "") else None
            )
            opponent_rank = match.get("opponent_rank")
            if not (isinstance(opponent_rank, (int, float)) and not isinstance(opponent_rank, bool) and opponent_rank > 0):
                opponent_rank = None
            fields = [
                date_display,
                outcome_display,
                ("vs " + str(match.get("opponent"))) if match.get("opponent") else None,
                match.get("score") or match.get("result_score"),
                match.get("tournament"),
                match_surface,
                ("ranking rival #" + str(int(opponent_rank))) if opponent_rank else None,
                ("Aces: " + str(match.get("aces"))) if match.get("aces") is not None else None,
                ("Dobles faltas: " + str(match.get("double_faults"))) if match.get("double_faults") is not None else None,
            ]
            detail = " | ".join(str(value) for value in fields if value not in (None, ""))
            if detail:
                lines.append(f"{index}. {detail}")

        if wins + losses:
            lines.append(f"Balance en resultados identificados: {wins} victorias / {losses} derrotas.")

        if target_surface:
            surface_label = str(target_surface)
            if surface_count:
                lines.append(
                    f"🏟️ En {surface_label}, dentro de estos últimos 3: "
                    f"{surface_wins} victorias / {surface_losses} derrotas "
                    f"({surface_count} partido(s) identificados)."
                )
            else:
                lines.append(
                    f"🏟️ Sin partidos recientes identificados en {surface_label} "
                    "dentro de la muestra disponible."
                )

        if dated_matches:
            last_date = max(dated_matches)
            age_days = (today - last_date).days
            if age_days > 30:
                lines.append(
                    f"🕰️ ATENCIÓN: el registro más reciente es de {last_date.isoformat()} "
                    f"(hace {age_days} días); esta forma no representa necesariamente el estado actual."
                )
            elif age_days >= 0:
                lines.append(f"🕒 Último partido registrado: {last_date.isoformat()} (hace {age_days} días).")

        if len(valid) < 3:
            lines.append(f"⚠️ La fuente solo devolvió {len(valid)} partido(s); se muestran todos los disponibles.")
        return len(selected)

    def show_cito_player_data(label, target_surface=None):
        """Cito aporta ranking y forma como fuente independiente."""
        player_id, profile, profile_status = fetch_cito_player(cito_key, label)
        rank = None
        if isinstance(profile, dict):
            for field in ("current_rank", "singles_rank", "atp_rank", "wta_rank", "ranking", "rank", "last_rank"):
                value = profile.get(field)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    rank = value
                    break
        if isinstance(rank, (int, float)) and not isinstance(rank, bool) and rank > 0:
            lines.append(f"🏅 {label} — ranking: #{int(rank)} (Cito).")
        else:
            lines.append(f"🏅 {label} — ranking no disponible/verificable en Cito.")
        if player_id:
            form, form_status = fetch_cito_player_form(cito_key, player_id, limit=3)
            if form:
                show_recent(label, form, "Cito", target_surface=target_surface)
            else:
                lines.append(f"📚 Últimos 3 partidos de {label}: Cito no devolvió forma reciente ({form_status}).")
        else:
            lines.append(f"📚 Últimos 3 partidos de {label}: no se pudo identificar al jugador en Cito.")
        return profile_status

    last_source = None
    for item in candidates:
        p1, p2, source = item["p1"], item["p2"], item["source"]
        if analysed.get(source, 0) >= 2:
            continue
        if source != last_source:
            lines.extend([
                "",
                "━━━━━━━━━━━━━━━━",
                f"📊 ANÁLISIS DETALLADO — {source.upper()}",
            ])
            last_source = source
        start = item.get("start")
        lines.append("╭────────────────────────────")
        lines.append(f"🎾 {p1}  VS  {p2}")
        if start and hasattr(start, "strftime"):
            lines.append(f"🕒 {start.strftime('%H:%M')} | Hora Ecuador")
        if item.get("tournament"):
            lines.append(f"🏆 {item['tournament']}")
        if item.get("round"):
            lines.append(f"🎯 Ronda: {item['round']}")
        tour_surface = [str(value) for value in (item.get("tour"), item.get("surface")) if value]
        if tour_surface:
            lines.append("🏟️ " + " | ".join(tour_surface))
        lines.append(f"📡 Fuente de este análisis: {source}")
        if source == "RapidAPI":
            odd1, odd2 = item.get("odds_p1"), item.get("odds_p2")
            try:
                odd1, odd2 = float(odd1), float(odd2)
                if odd1 > 1.0 and odd2 > 1.0:
                    lines.append(
                        f"💹 Cuotas de mercado: {p1} {odd1:.2f} | {p2} {odd2:.2f} "
                        f"| {item.get('bookmaker') or 'casa no indicada'}"
                    )
            except (TypeError, ValueError):
                pass

        if source == "RapidAPI":
            data, status = fetch_daily_matchup_analysis(
                rapid_key, p1, p2, max_recent=5
            )
            players = (data or {}).get("players") or {}
            for label, player_key in ((p1, "p1"), (p2, "p2")):
                player = players.get(player_key) or {}
                profile = player.get("profile") or {}
                rank = profile.get("current_rank") or profile.get("ranking") or profile.get("rank")
                if isinstance(rank, (int, float)) and not isinstance(rank, bool) and rank > 0:
                    lines.append(f"🏅 {label} — ranking: #{int(rank)} (RapidAPI).")
                # Si RapidAPI no entrega ranking, se consulta Cito por separado.
                show_cito_player_data(label, target_surface=item.get("surface"))
                recent = player.get("recent") or []
                show_recent(label, recent, "RapidAPI", target_surface=item.get("surface"))
                stats = player.get("recent_stats") or {}
                stat_labels = (
                    ("firstServePercentage", "Primer saque dentro"),
                    ("winningOnFirstServePercentage", "Puntos ganados con primer saque"),
                    ("winningOnSecondServePercentage", "Puntos ganados con segundo saque"),
                    ("returnPtsWinPercentage", "Puntos ganados al resto"),
                )
                shown_stats = []
                for stat_key, stat_label in stat_labels:
                    stat_value = stats.get(stat_key)
                    if isinstance(stat_value, (int, float)) and not isinstance(stat_value, bool):
                        shown_stats.append(f"{stat_label}: {stat_value:g}%")
                if shown_stats:
                    lines.append("📊 Rendimiento reciente: " + " | ".join(shown_stats) + ".")
            h2h = (data or {}).get("h2h") or []
            if h2h:
                wins_p1 = sum(1 for match in h2h if str(match.get("winner") or "").casefold() == p1.casefold())
                wins_p2 = sum(1 for match in h2h if str(match.get("winner") or "").casefold() == p2.casefold())
                lines.append(
                    f"🤝 H2H registrado: {p1} {wins_p1} victorias — "
                    f"{p2} {wins_p2} victorias ({len(h2h)} partidos con ganador identificado)."
                )
                for match in h2h[:3]:
                    detail = " | ".join(str(value) for value in (
                        match.get("date"),
                        (str(match.get("winner")) + " ganó") if match.get("winner") else None,
                        match.get("score"),
                        match.get("tournament"),
                    ) if value not in (None, ""))
                    if detail:
                        lines.append("  • " + detail)
            elif (data or {}).get("h2h_checked"):
                lines.append("🤝 H2H: consulta completada; la API no devolvió enfrentamientos con ganador identificado.")
            lines.append(f"Estado de consulta RapidAPI: {status}.")

        elif source == "Cito":
            for label in (p1, p2):
                show_cito_player_data(label, target_surface=item.get("surface"))
                # Solo se imprimen datos devueltos por Cito; los estados y
                # campos ausentes no se convierten en estadísticas del jugador.

        else:
            lines.append(
                "ℹ️ SportStatsAPI confirma este cruce en su calendario, "
                "pero no se atribuyen estadísticas de otras fuentes."
            )
        analysed[source] = analysed.get(source, 0) + 1

    lines.extend([
        "",
        "━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
        f"📋 RESUMEN: análisis detallados realizados — {sum(analysed.values())}.",
        "Regla Reyes: el ranking inferior por sí solo no convierte a un jugador en sorpresa.",
        "Se valora su forma reciente y la calidad de sus rivales cuando esos datos existen.",
        "Los campos ausentes se omiten; no se mezclan identidades ni estadísticas entre APIs.",
        "🧭 CONCLUSIÓN: se muestran datos y precios observados; todavía no se declara valor esperado sin un modelo validado.",
        "⚠️ Informe estadístico; no garantiza resultados.",
    ])
    save_cito_cache()
    send_telegram("\n".join(lines))

def tennis_report():
    # Live Tennis es la base del Daily Tennis; las demás APIs corroboran
    # partidos coincidentes y aportan métricas con su proveedor identificado.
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
        if not start_time or start_time.date() != today or start_time <= datetime.now(ECUADOR):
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

    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def player_id(item, side):
        nested = item.get("player1" if side == "p1" else "player2") or {}
        direct = item.get("player1_id" if side == "p1" else "player2_id")
        if direct is not None:
            return direct
        if isinstance(nested, dict):
            return nested.get("id")
        return None

    def rank_of(profile):
        if not isinstance(profile, dict):
            return None
        value = profile.get("ranking") or profile.get("currentRank")
        return value if number(value) and value > 0 else None

    def age_of(profile):
        if not isinstance(profile, dict):
            return None
        keys = {"date_of_birth", "dateofbirth", "birth_date", "birthdate", "dob"}
        def walk(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if str(key).replace("-", "_").lower() in keys and isinstance(item, str):
                        try:
                            born = datetime.fromisoformat(item[:10]).date()
                            return today.year - born.year - ((today.month, today.day) < (born.month, born.day))
                        except ValueError:
                            pass
                    found = walk(item)
                    if found is not None:
                        return found
            elif isinstance(value, list):
                for item in value:
                    found = walk(item)
                    if found is not None:
                        return found
            return None
        return walk(profile)

    def profile_line(profile):
        if not isinstance(profile, dict):
            return []
        parts = []
        rank = rank_of(profile)
        if rank:
            parts.append(f"#{int(rank)}")
        country = profile.get("country") or profile.get("countryAcr")
        if isinstance(country, dict):
            country = country.get("acronym") or country.get("name")
        if country:
            parts.append(str(country))
        hand = profile.get("hand") or (profile.get("information") or {}).get("plays")
        if hand in ("R", "right"):
            parts.append("diestro")
        elif hand in ("L", "left"):
            parts.append("zurdo")
        return parts

    # Fusionar la información del calendario RapidAPI con los partidos Live Tennis.
    # La coincidencia se hace por nombres normalizados; los IDs de proveedores
    # distintos nunca se mezclan.
    def normalized_name(value):
        import unicodedata
        value = unicodedata.normalize("NFKD", str(value or ""))
        value = "".join(ch for ch in value if not unicodedata.combining(ch))
        return "".join(ch.lower() for ch in value if ch.isalnum())

    def matchup_key(a, b):
        return tuple(sorted((normalized_name(a), normalized_name(b))))

    rapid_schedule, rapid_schedule_status = fetch_tennis_enrichment(
        os.getenv("TENNIS_RAPIDAPI_KEY"), today
    )
    for _, item, p1name, p2name in upcoming:
        rapid = find_enrichment(rapid_schedule, p1name, p2name)
        if rapid:
            item["_rapidapi"] = rapid
    rapid_overlap_count = sum(1 for _, item, _, _ in upcoming if item.get("_rapidapi"))

    # Cito aporta una segunda verificación independiente del calendario.
    # Se hace una sola llamada de upcoming; no se consultan rutas Pro de odds/Elo.
    cito_schedule, cito_schedule_status = fetch_cito_upcoming(
        os.getenv("CITOAPI_KEY"), today, limit=100
    )
    for _, item, p1name, p2name in upcoming:
        cito_match = find_cito_match(cito_schedule, p1name, p2name)
        if cito_match:
            item["_cito"] = cito_match
    cito_overlap_count = sum(1 for _, item, _, _ in upcoming if item.get("_cito"))

    # SportStatsAPI: una sola consulta gratuita de calendario por día.
    # No se llaman estadísticas, Insights ni endpoints de pago.
    sportstats_schedule, sportstats_status = fetch_sportstats_matches(
        os.getenv("SPORTSTATSAPI_KEY"), today
    )
    for _, item, p1name, p2name in upcoming:
        sportstats_match = find_sportstats_match(sportstats_schedule, p1name, p2name)
        if sportstats_match:
            item["_sportstats"] = sportstats_match
    sportstats_overlap_count = sum(
        1 for _, item, _, _ in upcoming if item.get("_sportstats")
    )

    # No muestrear: recorrer todos los partidos del calendario.
    # La caché y el presupuesto compartido limitan solo perfiles nuevos.
    profile_candidates = upcoming

    live_profiles = {}
    profile_calls = 0
    for _, item, p1name, p2name in profile_candidates:
        for side, name in (("p1", p1name), ("p2", p2name)):
            pid = player_id(item, side)
            if pid is None:
                continue
            cache_key = str(pid)
            if cache_key not in live_profiles:
                profile, cache_status = get_cached_profile(
                    pid, TENNIS_KEY, TENNIS_BASE, TIMEOUT
                )
                if isinstance(profile, dict):
                    live_profiles[cache_key] = profile
                if cache_status == "actualizado":
                    profile_calls += 1

    # Primero se detectan los no favoritos con Live Tennis. RapidAPI/Matchstat
    # profundiza solo los cruces con una diferencia de ranking verificable.
    ranked_matchups = []
    for start_time, item, p1name, p2name in profile_candidates:
        p1_profile = live_profiles.get(str(player_id(item, "p1")))
        p2_profile = live_profiles.get(str(player_id(item, "p2")))
        r1, r2 = rank_of(p1_profile), rank_of(p2_profile)
        if r1 is None or r2 is None or r1 == r2:
            continue
        if r1 > r2:
            underdog_side, underdog_name, underdog_rank = "p1", p1name, r1
            favorite_name, favorite_rank = p2name, r2
        else:
            underdog_side, underdog_name, underdog_rank = "p2", p2name, r2
            favorite_name, favorite_rank = p1name, r1
        difference = abs(r1 - r2)
        ranked_matchups.append({
            "start": start_time, "item": item, "p1": p1name, "p2": p2name,
            "underdog_side": underdog_side, "underdog": underdog_name,
            "underdog_rank": underdog_rank, "favorite": favorite_name,
            "favorite_rank": favorite_rank, "difference": difference,
            "p1_live": p1_profile, "p2_live": p2_profile,
        })

    # Analizar todos los cruces con ranking verificable, sin un tope artificial.
    ranked_matchups.sort(key=lambda x: (x["difference"], -x["underdog_rank"]), reverse=True)
    # RapidAPI FREE tiene 50 solicitudes/día. Dos cruces como máximo por
    # revisión mantienen el consumo estimado en 15 llamadas por informe.
    deep_candidates = ranked_matchups[:2]

    from tennis_enrichment import fetch_daily_matchup_analysis
    deep_data = {}
    rapid_status = {}
    for match in deep_candidates:
        data, status = fetch_daily_matchup_analysis(
            os.getenv("TENNIS_RAPIDAPI_KEY"),
            match["p1"], match["p2"], max_recent=5
        )
        key = matchup_key(match["p1"], match["p2"])
        if isinstance(data, dict) and data:
            # Una sola ficha por cruce: añadir calendario, cuotas y resumen H2H
            # del otro endpoint si RapidAPI también reconoce este partido.
            schedule_info = match["item"].get("_rapidapi") or {}
            if schedule_info:
                data["schedule_enrichment"] = schedule_info
            deep_data[key] = data
        rapid_status[key] = status

    # AcesAPI FREE is an independent ATP/WTA cross-check for rank, Elo,
    # surface rating, recent score history and H2H. Two matchups maximum/run.
    from aces_enrichment import fetch_aces_matchup, save_cache as save_aces_cache
    aces_status = {}
    for match in deep_candidates:
        aces_data, aces_message = fetch_aces_matchup(
            os.getenv("ACESAPI_API_KEY"), match["p1"], match["p2"],
            match["item"].get("surface"), match["item"].get("tour")
        )
        key = matchup_key(match["p1"], match["p2"])
        if aces_data:
            deep_data.setdefault(key, {})["acesapi"] = aces_data
        aces_status[key] = aces_message
    save_aces_cache()

    def player_metrics(player, current_surface):
        if not isinstance(player, dict):
            return None
        recent = player.get("recent") or []
        stats = player.get("recent_stats") or {}
        wins = sum(1 for m in recent if m.get("outcome") == "V")
        losses = sum(1 for m in recent if m.get("outcome") == "D")
        surfaces = [m for m in recent if m.get("surface") and
                    str(m.get("surface")).casefold() == str(current_surface).casefold()]
        surface_wins = sum(1 for m in surfaces if m.get("outcome") == "V")
        surface_losses = sum(1 for m in surfaces if m.get("outcome") == "D")
        serve_keys = (
            "winningOnFirstServePercentage",
            "winningOnSecondServePercentage",
            "returnPtsWinPercentage",
            "firstServePercentage",
        )
        serve = [stats[k] for k in serve_keys if number(stats.get(k))]
        physical_flags = []
        for m in recent:
            result_type = str(m.get("result_type") or "").lower()
            score = str(m.get("score") or "").lower()
            if result_type in ("retired", "walkover", "default") or any(
                token in score for token in ("ret.", "w/o", "walkover")
            ):
                physical_flags.append(result_type or score)
        return {
            "recent": recent, "wins": wins, "losses": losses,
            "form_rate": wins / len(recent) if recent else None,
            "surface_count": len(surfaces),
            "surface_rate": surface_wins / len(surfaces) if surfaces else None,
            "surface_wins": surface_wins, "surface_losses": surface_losses,
            "serve": serve, "serve_avg": sum(serve) / len(serve) if serve else None,
            "stats": stats, "physical_flags": physical_flags,
        }

    picks = []
    for match in deep_candidates:
        key = matchup_key(match["p1"], match["p2"])
        data = deep_data.get(key) or {}
        players = data.get("players") or {}
        p1 = players.get("p1")
        p2 = players.get("p2")
        if not p1 or not p2:
            continue
        current_surface = match["item"].get("surface") or ""
        m1, m2 = player_metrics(p1, current_surface), player_metrics(p2, current_surface)
        if not m1 or not m2:
            continue
        underdog_side = match["underdog_side"]
        underdog_data = m1 if underdog_side == "p1" else m2
        favorite_data = m2 if underdog_side == "p1" else m1
        underdog_profile = match["p1_live"] if underdog_side == "p1" else match["p2_live"]
        favorite_profile = match["p2_live"] if underdog_side == "p1" else match["p1_live"]
        underdog_age = age_of(underdog_profile)
        favorite_age = age_of(favorite_profile)

        # No se recomienda una sorpresa solo por tener una cuota/ranking alto:
        # se exige forma reciente comparable y al menos una señal adicional.
        if len(underdog_data["recent"]) < 3 or len(favorite_data["recent"]) < 3:
            continue
        factors, weights = [], []
        if underdog_data["form_rate"] is not None and favorite_data["form_rate"] is not None:
            factors.append(underdog_data["form_rate"] - favorite_data["form_rate"])
            weights.append(0.35)
        # El ranking mejor (número menor) aporta una señal moderada a favor del favorito.
        ranking_signal = -min(1.0, match["difference"] / 250.0)
        factors.append(ranking_signal)
        weights.append(0.10)
        comparable_serve_keys = (
            "firstServePercentage",
            "winningOnFirstServePercentage",
            "winningOnSecondServePercentage",
            "returnPtsWinPercentage",
        )
        shared_serve = [
            key for key in comparable_serve_keys
            if number(underdog_data["stats"].get(key))
            and number(favorite_data["stats"].get(key))
        ]
        if shared_serve:
            serve_diff = sum(
                underdog_data["stats"][key] - favorite_data["stats"][key]
                for key in shared_serve
            ) / len(shared_serve)
            factors.append(serve_diff / 100)
            weights.append(0.25)
        if underdog_data["surface_rate"] is not None and favorite_data["surface_rate"] is not None:
            factors.append(underdog_data["surface_rate"] - favorite_data["surface_rate"])
            weights.append(0.15)
        if underdog_age is not None and favorite_age is not None:
            # La edad pesa poco y solo cuando ambas fechas de nacimiento están verificadas.
            age_signal = max(-1.0, min(1.0, (favorite_age - underdog_age) / 10.0))
            if age_signal:
                factors.append(age_signal)
                weights.append(0.05)
        h2h = data.get("h2h") or []
        if h2h:
            identity1 = (p1.get("identity") or {}).get("name")
            identity2 = (p2.get("identity") or {}).get("name")
            underdog_identity = identity1 if underdog_side == "p1" else identity2
            fav_identity = identity2 if underdog_side == "p1" else identity1
            h2h_total = len(h2h)
            h2h_diff = (
                sum(1 for row in h2h if row.get("winner") == underdog_identity) -
                sum(1 for row in h2h if row.get("winner") == fav_identity)
            ) / h2h_total
            factors.append(h2h_diff)
            weights.append(0.15)
        # Live Tennis FREE incluye ratings/Elo en el perfil; solo se comparan
        # claves homólogas de ambos jugadores, nunca escalas distintas.
        def elo_values(value, prefix=""):
            found = {}
            if isinstance(value, dict):
                for k, v in value.items():
                    path = f"{prefix}.{k}" if prefix else str(k)
                    if "elo" in str(k).lower() and number(v):
                        found[path] = v
                    elif isinstance(v, dict):
                        found.update(elo_values(v, path))
            return found
        under_live = match["p1_live"] if underdog_side == "p1" else match["p2_live"]
        fav_live = match["p2_live"] if underdog_side == "p1" else match["p1_live"]
        under_elo = elo_values((under_live or {}).get("stats", {}).get("ratings") or {})
        fav_elo = elo_values((fav_live or {}).get("stats", {}).get("ratings") or {})
        shared_elo = sorted(set(under_elo) & set(fav_elo))
        elo_key = next((k for k in shared_elo if k.lower().endswith("elo")), shared_elo[0] if shared_elo else None)
        if elo_key:
            elo_diff = max(-1.0, min(1.0, (under_elo[elo_key] - fav_elo[elo_key]) / 100.0))
            factors.append(elo_diff)
            weights.append(0.10)
        if not factors:
            continue
        total_weight = sum(weights)
        score = sum(v * w for v, w in zip(factors, weights)) / total_weight
        # Si la evidencia favorece al jugador mejor rankeado, se selecciona a él.
        # Si favorece al de peor ranking, se selecciona al no favorito.
        # Los cruces sin ventaja estadística clara se descartan.
        if abs(score) < 0.03:
            continue
        if score >= 0:
            selected_side = underdog_side
            selected_name = match["underdog"]
            selected_rank = match["underdog_rank"]
            opponent_name = match["favorite"]
            opponent_rank = match["favorite_rank"]
            selected_data, opponent_data = underdog_data, favorite_data
        else:
            selected_side = "p2" if underdog_side == "p1" else "p1"
            selected_name = match["favorite"]
            selected_rank = match["favorite_rank"]
            opponent_name = match["underdog"]
            opponent_rank = match["underdog_rank"]
            selected_data, opponent_data = favorite_data, underdog_data
        selected_score = abs(score)

        # Un abandono documentado reciente del jugador seleccionado es advertencia.
        if selected_data["physical_flags"] and not opponent_data["physical_flags"]:
            selected_score = max(0, selected_score - 0.08)

        evidence = []
        # AcesAPI is kept as independent corroboration; it does not override
        # Live Tennis/RapidAPI ranking or fabricate serve statistics.
        aces = data.get("acesapi") or {}
        if aces:
            def aces_profile_lines(label, item):
                out = []
                if not isinstance(item, dict):
                    return out
                player = item.get("player") or {}
                ranking = item.get("ranking") or {}
                rating = item.get("rating") or {}
                record = item.get("record") or {}
                rank_value = ranking.get("rank")
                elo_value = rating.get("overall")
                if rank_value is not None:
                    out.append(f"AcesAPI {label} ranking: #{rank_value} (lista {ranking.get('ranking_date') or 'fecha no indicada'})")
                if elo_value is not None:
                    out.append(f"AcesAPI {label} Elo: {elo_value} (corte {rating.get('as_of') or 'fecha no indicada'})")
                surface_map = rating.get("by_surface") or {}
                surface_key = str(current_surface or "").lower()
                if surface_key in ("clay", "hard", "grass") and isinstance(surface_map.get(surface_key), dict):
                    surface_rating = surface_map[surface_key].get("rating")
                    surface_matches = surface_map[surface_key].get("matches")
                    if surface_rating is not None:
                        out.append(f"AcesAPI {label} Elo en {surface_key}: {surface_rating}" +
                                   (f" ({surface_matches} partidos)" if surface_matches is not None else ""))
                if record.get("wins") is not None and record.get("losses") is not None:
                    out.append(f"AcesAPI {label} balance carrera: {record.get('wins')}-{record.get('losses')}")
                for recent in (item.get("recent_matches") or [])[:5]:
                    if not isinstance(recent, dict):
                        continue
                    winner_id = recent.get("winner_id")
                    player_id = player.get("player_id")
                    result = (
                        "V" if winner_id is not None and str(winner_id) == str(player_id)
                        else "D" if winner_id is not None
                        else ""
                    )
                    detail = " | ".join(str(v) for v in (
                        recent.get("match_date"), result, recent.get("tournament"),
                        recent.get("surface"), recent.get("score")
                    ) if v)
                    if detail:
                        out.append(f"AcesAPI {label} reciente: {detail}")
                return out
            evidence.extend(aces_profile_lines("jugador 1", aces.get("player1")))
            evidence.extend(aces_profile_lines("jugador 2", aces.get("player2")))
            h2h_payload = aces.get("h2h") or {}
            h2h_summary = h2h_payload.get("summary") or h2h_payload.get("record") or {}
            if isinstance(h2h_summary, dict) and h2h_summary:
                evidence.append("AcesAPI H2H: " + " | ".join(
                    f"{k}: {v}" for k, v in h2h_summary.items()
                    if isinstance(v, (str, int, float))
                ))
            h2h_rows = h2h_payload.get("matches") or h2h_payload.get("meetings") or []
            if isinstance(h2h_rows, list):
                for row in h2h_rows[:3]:
                    if isinstance(row, dict):
                        detail = " | ".join(str(v) for v in (
                            row.get("match_date") or row.get("date"),
                            row.get("winner") or row.get("winner_name"),
                            row.get("score"), row.get("tournament")
                        ) if v)
                        if detail:
                            evidence.append("AcesAPI H2H: " + detail)
        evidence.append(
            f"Forma reciente: {underdog_data['wins']}-{underdog_data['losses']} "
            f"frente a {favorite_data['wins']}-{favorite_data['losses']}"
        )
        if underdog_data["surface_count"] and favorite_data["surface_count"]:
            evidence.append(
                f"En {match['item'].get('surface') or 'esta superficie'}: "
                f"{underdog_data['surface_wins']}-{underdog_data['surface_losses']} "
                f"frente a {favorite_data['surface_wins']}-{favorite_data['surface_losses']}"
            )
        serve_labels = (
            ("firstServePercentage", "Primer saque dentro"),
            ("winningOnFirstServePercentage", "Puntos ganados con primer saque"),
            ("winningOnSecondServePercentage", "Puntos ganados con segundo saque"),
            ("returnPtsWinPercentage", "Puntos ganados al resto"),
        )
        for stat_key, stat_label in serve_labels:
            under_value = underdog_data["stats"].get(stat_key)
            fav_value = favorite_data["stats"].get(stat_key)
            if number(under_value) and number(fav_value):
                evidence.append(f"{stat_label}: {under_value:.1f}% vs {fav_value:.1f}%")
        if h2h:
            evidence.append(f"H2H registrado: {len(h2h)} partidos")
            for row in h2h[:5]:
                detail = " | ".join(str(v) for v in (
                    row.get("date"), row.get("winner"), row.get("loser"),
                    row.get("score"), row.get("tournament")
                ) if v)
                if detail:
                    evidence.append(f"H2H: {detail}")
        cito_info = match["item"].get("_cito") or {}
        if cito_info:
            cito_detail = "Cito API confirma el cruce"
            if cito_info.get("tournament"):
                cito_detail += f" | {cito_info['tournament']}"
            if cito_info.get("tour"):
                cito_detail += f" | {cito_info['tour']}"
            if cito_info.get("round"):
                cito_detail += f" | {cito_info['round']}"
            evidence.append(cito_detail)
        sportstats_info = match["item"].get("_sportstats") or {}
        if sportstats_info:
            sportstats_detail = "SportStatsAPI confirma el cruce"
            if sportstats_info.get("tournament"):
                sportstats_detail += f" | {sportstats_info['tournament']}"
            if sportstats_info.get("tour"):
                sportstats_detail += f" | {sportstats_info['tour']}"
            evidence.append(sportstats_detail)
        schedule_info = data.get("schedule_enrichment") or {}
        if schedule_info:
            evidence.append("Partido coincidente en calendarios Live Tennis y RapidAPI")
        if schedule_info.get("h2h_matches") is not None:
            evidence.append(
                f"Resumen H2H RapidAPI: {schedule_info.get('h2h_p1_wins', 'ND')} - "
                f"{schedule_info.get('h2h_p2_wins', 'ND')} en "
                f"{schedule_info.get('h2h_matches')} cruces"
            )
        odd_key = "odds_p1" if selected_side == "p1" else "odds_p2"
        if schedule_info.get(odd_key) is not None:
            evidence.append(f"Cuota prepartido RapidAPI del posible ganador: {schedule_info[odd_key]}")
        if schedule_info.get("bookmaker"):
            evidence.append(f"Casa de apuestas indicada por RapidAPI: {schedule_info['bookmaker']}")
        for label, player_data in (("No favorito", underdog_data), ("Favorito", favorite_data)):
            for recent_match in player_data["recent"][:5]:
                detail = " | ".join(str(v) for v in (
                    recent_match.get("date"), recent_match.get("outcome"),
                    recent_match.get("opponent"), recent_match.get("score"),
                    recent_match.get("tournament"), recent_match.get("surface")
                ) if v)
                if detail:
                    evidence.append(f"{label} reciente: {detail}")
        if elo_key:
            evidence.append(f"Live Tennis {elo_key}: {under_elo[elo_key]:.0f} vs {fav_elo[elo_key]:.0f}")
        if selected_data["physical_flags"]:
            evidence.append("Advertencia: retiro/abandono documentado del posible ganador en su historial reciente")
        live_profile = match["p1_live"] if underdog_side == "p1" else match["p2_live"]
        fav_profile = match["p2_live"] if underdog_side == "p1" else match["p1_live"]

        if underdog_age is not None and favorite_age is not None:
            selected_age, opponent_age = (
                (underdog_age, favorite_age) if selected_side == underdog_side
                else (favorite_age, underdog_age)
            )
            evidence.append(
                f"Edad verificada: {selected_name} {selected_age} años vs "
                f"{opponent_name} {opponent_age} años"
            )
        hand_underdog = (live_profile or {}).get("hand")
        hand_favorite = (fav_profile or {}).get("hand")
        back_underdog = (live_profile or {}).get("backhand")
        back_favorite = (fav_profile or {}).get("backhand")
        if back_underdog in (1, 2) and back_favorite in (1, 2):
            evidence.append("Revés: " + ("una mano" if back_underdog == 1 else "dos manos") + " vs " + ("una mano" if back_favorite == 1 else "dos manos"))
        if hand_underdog in ("R", "L") and hand_favorite in ("R", "L"):
            evidence.append(
                "Mano dominante: " +
                ("zurdo" if hand_underdog == "L" else "diestro") +
                " vs " + ("zurdo" if hand_favorite == "L" else "diestro")
            )
        picks.append({
            **match, "score": selected_score, "evidence": evidence,
            "selected_side": selected_side, "selected_name": selected_name,
            "selected_rank": selected_rank, "opponent_name": opponent_name,
            "opponent_rank": opponent_rank, "selected_data": selected_data,
            "opponent_data": opponent_data,
        })

    picks.sort(key=lambda x: x["score"], reverse=True)

    lines = [
        "🎾 REYES SPORALERT — POSIBLES GANADORES",
        f"📅 {today.isoformat()} | Hora de Ecuador",
        f"Partidos en calendario: {len(upcoming)} | Con perfiles/rankings comparables: {len(ranked_matchups)}",
        f"Coincidencias de calendario: RapidAPI {rapid_overlap_count} | Cito {cito_overlap_count} | SportStatsAPI {sportstats_overlap_count} | Análisis RapidAPI: {len(deep_data)}",
        f"Selecciones con evidencia: {len(picks)} | Perfiles Live Tennis nuevos: {profile_calls}",
        f"AcesAPI FREE: {len(aces_status)} cruces revisados | " + ("; ".join(aces_status.values()) if aces_status else "sin cruce ATP/WTA analizado"),
        f"Fuentes: Live Tennis + RapidAPI ({rapid_schedule_status}) + AcesAPI FREE + Cito ({cito_schedule_status}) + SportStatsAPI ({sportstats_status}).",
        "Cada partido se presenta una sola vez; solo se muestran datos que las fuentes devolvieron.",
        ""
    ]
    if not picks:
        lines.extend([
            "⚠️ Hoy no hay selecciones que superen el filtro de evidencia.",
            "No voy a elegir ganadores solo por ranking: faltan historiales comparables o señales estadísticas suficientes en los cruces revisados."
        ])
    else:
        for index, match in enumerate(picks, 1):
            item = match["item"]
            lines.append("━━━━━━━━━━━━━━━━")
            lines.append(f"🏆 POSIBLE GANADOR {index}: {match['selected_name']}")
            lines.append(
                f"⚔️ vs {match['opponent_name']} | {item.get('tournament') or 'Torneo no indicado'}"
            )
            lines.append(
                f"📊 Ranking: #{int(match['selected_rank'])} vs #{int(match['opponent_rank'])} "
                f"(diferencia: {match['difference']})"
            )
            lines.append(f"🕒 {match['start'].strftime('%H:%M')} | Superficie: {item.get('surface') or 'no indicada'}")
            lines.append("🔎 Evidencia comparativa a favor de la selección:")
            lines.extend("• " + value for value in match["evidence"])
            if match["score"] >= 0.20:
                reading = "Señal estadística favorable"
            elif match["score"] >= 0.05:
                reading = "Señal estadística moderada"
            else:
                reading = "Ventaja pequeña; revisar con cautela"
            lines.append(f"🧠 Lectura: {reading}.")
            if match["selected_data"]["physical_flags"]:
                lines.append("⚠️ Revisar la advertencia física documentada antes de considerar esta selección.")
            lines.append("")

    lines.extend([
        "Fuentes consolidadas: Live Tennis + RapidAPI + AcesAPI FREE (ranking, Elo, forma e H2H ATP/WTA) + Cito + SportStatsAPI (contraste de calendario).",
        "Data: SportStatsAPI — https://sportstatsapi.com (fuente de calendario y resultados; uso gratuito no comercial)."
        "La velocidad de saque solo se incluirá si el proveedor entrega una medición verificable; no se estima por altura, mano ni ranking.",
        "No se inventan estilos de juego, lesiones, velocidades ni probabilidades. Son candidatos estadísticos, no garantías."
    ])
    send_telegram("\n".join(lines))

def nba_report():
    if not HOOPS_KEY:
        raise RuntimeError("Falta HOOPSAPI_KEY.")
    headers_hoops = {"Authorization": f"Bearer {HOOPS_KEY}"}

    # Sin parámetro competition: HoopsAPI devuelve todas las competiciones
    # disponibles en la cuenta (NBA, NCAA, EuroLeague y otras cubiertas).
    odds_payload = get_json(f"{HOOPS_BASE}/games", headers_hoops)
    games = rows(odds_payload)
    now_ec = datetime.now(ECUADOR)
    today = now_ec.date()
    qualifying = []

    def add_qualifying_price(game, start, bookmaker, market, outcome, raw_price, line=None):
        try:
            price = float(raw_price)
        except (TypeError, ValueError):
            return
        if 1.01 <= price <= 1.10:
            qualifying.append({
                "start": start, "game": game, "bookmaker": bookmaker,
                "market": market, "outcome": outcome, "price": price, "line": line,
            })

    for game in games:
        if not isinstance(game, dict):
            continue
        start = parse_time(game.get("start_time"))
        if not start or start <= now_ec:
            continue
        periods = game.get("periods") or {}
        providers = periods.get("ft", {}) if isinstance(periods, dict) else {}
        if not isinstance(providers, dict) or not providers:
            providers = game.get("providers", {})
        if not isinstance(providers, dict):
            continue
        for bookmaker, markets in providers.items():
            if not isinstance(markets, dict):
                continue
            ml = markets.get("moneyline")
            if isinstance(ml, dict):
                add_qualifying_price(game, start, bookmaker, "Ganador", game.get("home", "Local"), ml.get("home"))
                add_qualifying_price(game, start, bookmaker, "Ganador", game.get("away", "Visitante"), ml.get("away"))
            spread = markets.get("spread") or markets.get("handicap")
            if isinstance(spread, dict):
                spread_line = spread.get("line")
                add_qualifying_price(game, start, bookmaker, "Hándicap", game.get("home", "Local"), spread.get("home"), spread_line)
                add_qualifying_price(game, start, bookmaker, "Hándicap", game.get("away", "Visitante"), spread.get("away"), spread_line)
            total = markets.get("total") or markets.get("over_under")
            if isinstance(total, dict):
                total_line = total.get("line")
                add_qualifying_price(game, start, bookmaker, "Total", "Más", total.get("over"), total_line)
                add_qualifying_price(game, start, bookmaker, "Total", "Menos", total.get("under"), total_line)

    qualifying.sort(key=lambda row: (row["start"], row["game"].get("competition", ""), row["game"].get("home", "")))
    lines = [
        "🏀 REYES SPORT — BALONCESTO ≤ 1.10",
        f"📅 {today.isoformat()} | Hora de Ecuador",
        f"Cuotas/mercados encontrados: {len(qualifying)} | Partidos revisados: {len(games)}",
        "Competiciones: todas las que HoopsAPI devuelve para tu clave; no solo NBA.",
        ""
    ]
    if not qualifying:
        lines.append("No se encontraron cuotas prepartido verificables de 1.10 o inferiores en los partidos disponibles.")
    seen_games = set()
    for item in qualifying:
        game = item["game"]
        game_key = (game.get("game_id"), game.get("home"), game.get("away"), item["start"].isoformat())
        if game_key not in seen_games:
            seen_games.add(game_key)
            lines.extend([
                "━━━━━━━━━━━━━━━━",
                f"🏀 {game.get('away', 'Visitante')} vs {game.get('home', 'Local')}",
                f"🏆 {game.get('competition') or 'Competición no indicada'}",
                f"🕒 {item['start'].strftime('%Y-%m-%d %H:%M')} | Ecuador",
            ])
        line_text = f" | línea {item['line']}" if item["line"] is not None else ""
        lines.append(
            f"💹 {item['market']} — {item['outcome']}: {item['price']:.2f}"
            f"{line_text} | Casa: {item['bookmaker']}"
        )

    lines.extend([
        "",
        "📡 Fuente: HoopsAPI. Actualización de cuotas según el proveedor.",
        "Se listan solo precios decimales verificables entre 1.01 y 1.10. No se presentan como apuestas seguras."
    ])
    send_telegram("\n".join(lines))


def main():
    if not TELEGRAM_TOKEN or not CHAT_IDS:
        raise RuntimeError("Configura TELEGRAM_TOKEN y TELEGRAM_CHAT_ID en GitHub Secrets.")
    mode = os.getenv("REPORT_MODE", "").lower()
    if mode == "tennis":
        # Calendarios independientes: SportStatsAPI como referencia principal,
        # Cito y RapidAPI como fuentes paralelas. Live Tennis queda pausada.
        tennis_report_fallback()
    elif mode == "nba":
        nba_report()
    else:
        raise RuntimeError("REPORT_MODE debe ser tennis o nba.")


if __name__ == "__main__":
    main()
