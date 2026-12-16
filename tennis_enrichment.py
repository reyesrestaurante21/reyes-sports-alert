import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

BASE_URL = "https://tennis-api-atp-wta-itf.p.rapidapi.com"
HOST = "tennis-api-atp-wta-itf.p.rapidapi.com"
ECUADOR = ZoneInfo("America/Guayaquil")
TIMEOUT = 25


def _norm_name(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _parse_date(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(ECUADOR).date()
    except (TypeError, ValueError):
        return None


def fetch_tennis_enrichment(api_key, target_date):
    """One FREE-tier request for upcoming matches, factual H2H and pre-match odds."""
    if not api_key:
        return {}, "no configurada (falta TENNIS_RAPIDAPI_KEY)"

    # Ecuador is UTC-5. Query a wide UTC date window so local matches early
    # in the Ecuador day are not excluded after UTC has rolled over.
    utc_from = target_date - timedelta(days=1)
    utc_to = target_date + timedelta(days=1)
    url = f"{BASE_URL}/tennis/v2/upcoming/matches"
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": HOST}
    params = {
        "dateFrom": utc_from.isoformat(),
        "dateTo": utc_to.isoformat(),
        "includeAll": "true",
        "include": "all,fixtureDetails,metadata",
        "limit": 200,
    }

    try:
        response = requests.get(url, headers=headers, params=params, timeout=TIMEOUT)
        if response.status_code == 403:
            return {}, "sin acceso (HTTP 403); revisar plan o clave"
        if response.status_code == 429:
            return {}, "cuota gratuita agotada o límite temporal (HTTP 429)"
        response.raise_for_status()
        payload = response.json()
        matches = payload.get("matches", []) if isinstance(payload, dict) else []
        if not isinstance(matches, list):
            return {}, "respuesta sin lista de partidos"

        enriched = {}
        for match in matches:
            if not isinstance(match, dict):
                continue
            p1 = match.get("player1") or {}
            p2 = match.get("player2") or {}
            name1 = p1.get("name") if isinstance(p1, dict) else None
            name2 = p2.get("name") if isinstance(p2, dict) else None
            if not name1 or not name2:
                continue
            match_date = _parse_date(match.get("date") or match.get("startTime"))
            if match_date != target_date:
                continue
            key = tuple(sorted((_norm_name(name1), _norm_name(name2))))
            if not key[0] or not key[1]:
                continue

            h2h = match.get("h2hSummary") or {}
            odds = match.get("odds") or {}
            prematch = match.get("preMatchOdds") or {}
            price1 = prematch.get("player1")
            price2 = prematch.get("player2")
            bookmaker = prematch.get("bookmaker") or odds.get("bookmaker")
            if price1 is None:
                price1 = p1.get("odd")
            if price2 is None:
                price2 = p2.get("odd")
            if price1 is None:
                price1 = odds.get("k1")
            if price2 is None:
                price2 = odds.get("k2")

            enriched[key] = {
                "source_player1": name1,
                "source_player2": name2,
                "h2h": match.get("h2h"),
                "h2h_matches": h2h.get("matchCount"),
                "h2h_p1_wins": h2h.get("player1Wins"),
                "h2h_p2_wins": h2h.get("player2Wins"),
                "odds_p1": price1,
                "odds_p2": price2,
                "bookmaker": bookmaker,
                "tour": str(match.get("type") or "").lower(),
                "player1_id": p1.get("id"),
                "player2_id": p2.get("id"),
            }

        # Estadísticas agregadas H2H: máximo 3 consultas por informe.
        # La cuota FREE depende del plan vigente; limitar consumo hasta verificarla.
        stats_added = 0
        for entry in enriched.values():
            tour = entry.get("tour")
            player1_id = entry.get("player1_id")
            player2_id = entry.get("player2_id")
            h2h_count = entry.get("h2h_matches") or 0
            if tour not in ("atp", "wta") or not player1_id or not player2_id or not h2h_count:
                continue
            if stats_added >= 3:
                break
            stats_url = f"{BASE_URL}/tennis/v2/{tour}/h2h/stats/{player1_id}/{player2_id}"
            stats_response = requests.get(
                stats_url,
                headers=headers,
                params={"includeAll": "true"},
                timeout=TIMEOUT,
            )
            if stats_response.status_code == 429:
                break
            if stats_response.status_code == 403:
                continue
            if stats_response.status_code == 404:
                continue
            try:
                stats_response.raise_for_status()
            except requests.RequestException as exc:
                print(f"H2H stats skipped: {type(exc).__name__}")
                continue
            stats_payload = stats_response.json()
            stats_data = stats_payload.get("data", {}) if isinstance(stats_payload, dict) else {}
            if isinstance(stats_data, dict):
                entry["h2h_stats"] = stats_data
            stats_added += 1

        # Historial de enfrentamientos: máximo 3 consultas adicionales por informe.
        history_added = 0
        for entry in enriched.values():
            tour = entry.get("tour")
            player1_id = entry.get("player1_id")
            player2_id = entry.get("player2_id")
            h2h_count = entry.get("h2h_matches") or 0
            if tour not in ("atp", "wta") or not player1_id or not player2_id or not h2h_count:
                continue
            if history_added >= 3:
                break
            history_url = f"{BASE_URL}/tennis/v2/{tour}/h2h/matches/{player1_id}/{player2_id}"
            history_response = requests.get(
                history_url,
                headers=headers,
                params={"includeAll": "true", "pageSize": 3, "include": "round,tournament"},
                timeout=TIMEOUT,
            )
            if history_response.status_code == 429:
                break
            if history_response.status_code == 403:
                continue
            if history_response.status_code == 404:
                continue
            try:
                history_response.raise_for_status()
            except requests.RequestException as exc:
                print(f"H2H history skipped: {type(exc).__name__}")
                continue
            history_payload = history_response.json()
            history_rows = history_payload.get("data", []) if isinstance(history_payload, dict) else []
            past = []
            if isinstance(history_rows, list):
                for old_match in history_rows[:3]:
                    if not isinstance(old_match, dict):
                        continue
                    old_p1 = old_match.get("player1") or {}
                    old_p2 = old_match.get("player2") or {}
                    tournament = old_match.get("tournament") or {}
                    old_round = old_match.get("round") or {}
                    past.append({
                        "date": old_match.get("date"),
                        "winner": old_p1.get("name") if isinstance(old_p1, dict) else None,
                        "loser": old_p2.get("name") if isinstance(old_p2, dict) else None,
                        "score": old_match.get("result"),
                        "tournament": tournament.get("name") if isinstance(tournament, dict) else None,
                        "round": old_round.get("name") if isinstance(old_round, dict) else None,
                    })
            entry["past_matches"] = past
            history_added += 1

        return enriched, f"consultada correctamente ({len(enriched)} partidos; {stats_added} informes H2H estadísticos; {history_added} historiales)"
    except requests.RequestException as exc:
        print(f"Tennis API enrichment error: {exc}")
        return {}, f"error de conexión: {type(exc).__name__}"
    except (ValueError, TypeError, AttributeError) as exc:
        print(f"Tennis API enrichment response error: {exc}")
        return {}, "respuesta no reconocida"


def find_enrichment(enriched, player1, player2):
    key = tuple(sorted((_norm_name(player1), _norm_name(player2))))
    entry = enriched.get(key)
    if not entry:
        return None
    result = dict(entry)
    if _norm_name(result.get("source_player1")) != _norm_name(player1):
        result["odds_p1"], result["odds_p2"] = result.get("odds_p2"), result.get("odds_p1")
        result["h2h_p1_wins"], result["h2h_p2_wins"] = result.get("h2h_p2_wins"), result.get("h2h_p1_wins")
        h2h = str(result.get("h2h") or "")
        if "-" in h2h:
            left, right = h2h.split("-", 1)
            result["h2h"] = f"{right}-{left}"
        stats = result.get("h2h_stats")
        if isinstance(stats, dict):
            stats = dict(stats)
            stats["player1Stats"], stats["player2Stats"] = stats.get("player2Stats"), stats.get("player1Stats")
            result["h2h_stats"] = stats
    return result


def fetch_recent_player_matches(api_key, players, max_players=12):
    """Fetch up to five completed matches per player, including match stats when supplied."""
    if not api_key:
        return {}, "RapidAPI no configurada"
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": HOST}
    result = {}
    calls = 0
    for player in players:
        if calls >= max_players:
            break
        if not isinstance(player, dict):
            continue
        player_id = player.get("id")
        tour = str(player.get("tour") or "").lower()
        name = str(player.get("name") or "").strip()
        if not player_id or tour not in ("atp", "wta") or not name:
            continue
        key = _norm_name(name)
        if not key or key in result:
            continue
        url = f"{BASE_URL}/tennis/v2/{tour}/player/past-matches/{player_id}"
        try:
            response = requests.get(
                url, headers=headers,
                params={"pageSize": 5, "pageNo": 1, "include": "round,tournament.court,tournament.rank,stat"},
                timeout=TIMEOUT,
            )
            calls += 1
            if response.status_code in (403, 404, 429):
                continue
            response.raise_for_status()
            payload = response.json()
            matches = payload.get("data", []) if isinstance(payload, dict) else []
            if not isinstance(matches, list):
                continue
            cleaned = []
            for match in matches[:5]:
                if not isinstance(match, dict):
                    continue
                p1 = match.get("player1") or {}
                p2 = match.get("player2") or {}
                p1_name = p1.get("name") if isinstance(p1, dict) else None
                p2_name = p2.get("name") if isinstance(p2, dict) else None
                p1_id = p1.get("id") if isinstance(p1, dict) else None
                p2_id = p2.get("id") if isinstance(p2, dict) else None
                winner_id = match.get("match_winner") or match.get("winnerId")
                if winner_id is None:
                    winner_id = p1_id
                if str(p1_id) == str(player_id):
                    opponent = p2_name
                    won = str(winner_id) == str(player_id)
                elif str(p2_id) == str(player_id):
                    opponent = p1_name
                    won = str(winner_id) == str(player_id)
                else:
                    # Do not infer the player's identity from a partial name.
                    continue
                tournament = match.get("tournament") or {}
                round_info = match.get("round") or {}
                stat = match.get("stat") or match.get("stats") or {}
                cleaned.append({
                    "date": match.get("date"),
                    "opponent": opponent,
                    "score": match.get("result") or match.get("score"),
                    "outcome": "Victoria" if won else "Derrota",
                    "tournament": tournament.get("name") if isinstance(tournament, dict) else None,
                    "round": round_info.get("name") if isinstance(round_info, dict) else None,
                    "stats": stat if isinstance(stat, dict) else {},
                })
            result[key] = cleaned
        except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
            print(f"Recent matches skipped for {name}: {type(exc).__name__}")
            continue
    return result, f"{calls} consultas de forma reciente"



def fetch_daily_matchup_analysis(api_key, player1_name, player2_name, max_recent=5):
    """Return every available part of a matchup; one missing field/player never discards the other."""
    if not api_key:
        return {}, "RapidAPI no configurada"
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": HOST}
    issues = []

    def request_json(url, params=None):
        try:
            response = requests.get(url, headers=headers, params=params or {}, timeout=TIMEOUT)
            if response.status_code in (401, 403, 404, 429):
                issues.append(f"HTTP_{response.status_code}")
                return None
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, (dict, list)):
                issues.append("respuesta_JSON_invalida")
                return None
            return payload
        except requests.RequestException as exc:
            issues.append(f"red_{type(exc).__name__}")
            return None
        except ValueError:
            issues.append("respuesta_JSON_invalida")
            return None

    def resolve(name):
        payload = request_json(f"{BASE_URL}/tennis/v2/search", {"search": name})
        if not isinstance(payload, dict):
            return None
        found = []
        target = str(name or "").casefold().replace(".", " ").split()
        for bucket in payload.get("data", []) or []:
            if not isinstance(bucket, dict):
                continue
            category = str(bucket.get("category") or "")
            if category not in ("player_atp", "player_wta"):
                continue
            tour = "atp" if category == "player_atp" else "wta"
            for item in bucket.get("result", []) or []:
                if not isinstance(item, dict) or item.get("id") is None:
                    continue
                full = str(item.get("name") or "").casefold().replace(".", " ").split()
                exact = _norm_name(item.get("name")) == _norm_name(name)
                abbreviated = (
                    len(target) >= 2 and len(full) >= 2 and len(target[0]) == 1
                    and target[0] == full[0][:1] and target[-1] == full[-1]
                )
                if exact or abbreviated:
                    found.append({"id": item["id"], "name": item.get("name") or name, "tour": tour})
        unique = {(str(p["id"]), p["tour"]): p for p in found}
        if len(unique) == 1:
            return list(unique.values())[0]
        if len(unique) > 1:
            issues.append("jugador_ambiguo")
        else:
            issues.append("jugador_sin_coincidencia")
        return None

    def player_data(player):
        if not player:
            return None
        tour, player_id = player["tour"], player["id"]
        profile_payload = request_json(
            f"{BASE_URL}/tennis/v2/{tour}/player/profile/{player_id}",
            {"include": "ranking,country"}
        )
        profile = profile_payload.get("data") if isinstance(profile_payload, dict) else None
        if not isinstance(profile, dict):
            profile = {}

        past_payload = request_json(
            f"{BASE_URL}/tennis/v2/{tour}/player/past-matches/{player_id}",
            {"pageSize": max(1, min(int(max_recent or 5), 5)), "pageNo": 1,
             "include": "round,tournament.court,tournament.rank,stat"}
        )
        past_rows = past_payload.get("data", []) if isinstance(past_payload, dict) else []
        recent = []
        if isinstance(past_rows, list):
            for match in past_rows[:max_recent]:
                if not isinstance(match, dict):
                    continue
                a, b = match.get("player1") or {}, match.get("player2") or {}
                aid, bid = a.get("id"), b.get("id")
                winner_id = match.get("match_winner")
                if winner_id is None:
                    winner_id = aid
                if str(player_id) == str(aid):
                    opponent, won, stat_side = b.get("name"), str(winner_id) == str(player_id), 1
                elif str(player_id) == str(bid):
                    opponent, won, stat_side = a.get("name"), str(winner_id) == str(player_id), 2
                else:
                    continue
                tournament = match.get("tournament") or {}
                court = tournament.get("court") if isinstance(tournament, dict) else None
                round_info = match.get("round") or {}
                stat = match.get("stat") or match.get("stats") or {}
                recent.append({
                    "date": match.get("date"), "opponent": opponent,
                    "score": match.get("result") or match.get("score"),
                    "outcome": "V" if won else "D",
                    "tournament": tournament.get("name") if isinstance(tournament, dict) else None,
                    "surface": court.get("name") if isinstance(court, dict) else court,
                    "round": round_info.get("name") if isinstance(round_info, dict) else None,
                    "result_type": match.get("result_type"),
                    "stats": stat if isinstance(stat, dict) else {},
                    "aces": stat.get(f"aces{stat_side}") if isinstance(stat, dict) else None,
                    "double_faults": stat.get(f"doubleFaults{stat_side}") if isinstance(stat, dict) else None,
                })

        stats_payload = request_json(
            f"{BASE_URL}/tennis/v2/h2h/recent-stats/{tour}/{player_id}"
        )
        recent_stats = {}
        if isinstance(stats_payload, dict):
            root = stats_payload.get("recentStats") or stats_payload.get("data") or {}
            if isinstance(root, dict):
                recent_stats = dict(root.get("playerStats") or root.get("stats") or {})
                def ratio_pct(numerator, denominator):
                    n, d = recent_stats.get(numerator), recent_stats.get(denominator)
                    if isinstance(n, (int, float)) and isinstance(d, (int, float)) and d > 0:
                        return round(100 * n / d, 1)
                    return None
                for pct_key, numerator, denominator in (
                    ("firstServePercentage", "firstServe", "firstServeOf"),
                    ("winningOnFirstServePercentage", "winningOnFirstServe", "winningOnFirstServeOf"),
                    ("winningOnSecondServePercentage", "winningOnSecondServe", "winningOnSecondServeOf"),
                    ("returnPtsWinPercentage", "returnPtsWon", "returnPtsPlayed"),
                ):
                    calculated = ratio_pct(numerator, denominator)
                    if not isinstance(recent_stats.get(pct_key), (int, float)) and calculated is not None:
                        recent_stats[pct_key] = calculated

        return {"identity": player, "profile": profile, "recent": recent,
                "recent_stats": recent_stats}

    try:
        p1 = resolve(player1_name)
        p2 = resolve(player2_name)
        output = {"players": {}, "h2h": [], "h2h_checked": False}
        if p1:
            output["players"]["p1"] = player_data(p1)
        if p2:
            output["players"]["p2"] = player_data(p2)

        if p1 and p2 and p1["tour"] == p2["tour"]:
            h2h_payload = request_json(
                f"{BASE_URL}/tennis/v2/{p1['tour']}/h2h/matches/{p1['id']}/{p2['id']}",
                {"includeAll": "true", "pageSize": 50, "include": "round,tournament"}
            )
            if isinstance(h2h_payload, dict):
                output["h2h_checked"] = True
                h2h_rows = h2h_payload.get("data", [])
                if isinstance(h2h_rows, list):
                    for match in h2h_rows:
                        if not isinstance(match, dict):
                            continue
                        a, b = match.get("player1") or {}, match.get("player2") or {}
                        if a.get("id") is not None and b.get("id") is not None:
                            winner_id = match.get("match_winner") or match.get("winnerId")
                            if winner_id is None:
                                winner_name = None
                                loser_name = None
                            elif str(winner_id) == str(a.get("id")):
                                winner_name, loser_name = a.get("name"), b.get("name")
                            elif str(winner_id) == str(b.get("id")):
                                winner_name, loser_name = b.get("name"), a.get("name")
                            else:
                                winner_name = None
                                loser_name = None
                            if winner_name:
                                tournament = match.get("tournament") or {}
                                round_info = match.get("round") or {}
                                output["h2h"].append({
                                    "date": match.get("date"), "winner": winner_name,
                                    "loser": loser_name, "score": match.get("result"),
                                    "tournament": tournament.get("name") if isinstance(tournament, dict) else None,
                                    "round": round_info.get("name") if isinstance(round_info, dict) else None,
                                })
        if not output["players"] and not output["h2h"]:
            return {}, (issues[-1] if issues else "sin datos disponibles")
        return output, ("consulta parcial" if issues else "consulta completada")
    except (TypeError, AttributeError, ValueError) as exc:
        print(f"Daily matchup analysis skipped: {type(exc).__name__}")
        return {}, f"error de procesamiento: {type(exc).__name__}"

def fetch_live_match_analysis(api_key, player1_name, player2_name, max_recent=5):
    """Resolve both players safely, then fetch recent results, serve stats and H2H for a live alert."""
    if not api_key:
        return {}, "RapidAPI no configurada"
    headers = {"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": HOST}

    def search_player(name):
        response = requests.get(
            f"{BASE_URL}/tennis/v2/search", headers=headers,
            params={"search": name}, timeout=TIMEOUT
        )
        if response.status_code in (403, 404, 429):
            return None
        response.raise_for_status()
        payload = response.json()
        buckets = payload.get("data", []) if isinstance(payload, dict) else []
        candidates = []
        for bucket in buckets if isinstance(buckets, list) else []:
            if not isinstance(bucket, dict):
                continue
            category = str(bucket.get("category") or "")
            if category not in ("player_atp", "player_wta"):
                continue
            for player in bucket.get("result", []) or []:
                if not isinstance(player, dict) or player.get("id") is None:
                    continue
                found_name = str(player.get("name") or "").strip()
                exact = _norm_name(found_name) == _norm_name(name)
                target_parts = str(name or "").casefold().replace(".", " ").split()
                found_parts = found_name.casefold().replace(".", " ").split()
                abbreviated = (
                    len(target_parts) >= 2 and len(found_parts) >= 2
                    and len(target_parts[0]) == 1
                    and target_parts[0][:1] == found_parts[0][:1]
                    and target_parts[-1] == found_parts[-1]
                )
                if exact or abbreviated:
                    candidates.append({
                        "id": player.get("id"),
                        "name": found_name,
                        "tour": "atp" if category == "player_atp" else "wta",
                    })
        # Ambiguous cross-tour or same-name results are not guessed.
        unique = {(str(p["id"]), p["tour"]): p for p in candidates}
        return list(unique.values())[0] if len(unique) == 1 else None

    try:
        p1 = search_player(player1_name)
        p2 = search_player(player2_name)
        if not p1 or not p2 or p1["tour"] != p2["tour"]:
            return {}, "no se pudo resolver de forma inequívoca a ambos jugadores"
        tour = p1["tour"]
        result = {"player1": p1, "player2": p2, "recent": {}, "h2h": []}

        for side, player in (("player1", p1), ("player2", p2)):
            url = f"{BASE_URL}/tennis/v2/{tour}/player/past-matches/{player['id']}"
            response = requests.get(
                url, headers=headers,
                params={"pageSize": max_recent, "pageNo": 1,
                        "include": "round,tournament.court,tournament.rank,stat"},
                timeout=TIMEOUT,
            )
            if response.status_code in (403, 404, 429):
                continue
            response.raise_for_status()
            payload = response.json()
            matches = payload.get("data", []) if isinstance(payload, dict) else []
            cleaned = []
            for match in matches[:max_recent] if isinstance(matches, list) else []:
                if not isinstance(match, dict):
                    continue
                a, b = match.get("player1") or {}, match.get("player2") or {}
                aid, bid = a.get("id"), b.get("id")
                winner_id = match.get("match_winner")
                if winner_id is None:
                    winner_id = aid  # Matchstat archived results list the winner as player1.
                if str(player["id"]) == str(aid):
                    opponent, won = b.get("name"), str(winner_id) == str(player["id"])
                elif str(player["id"]) == str(bid):
                    opponent, won = a.get("name"), str(winner_id) == str(player["id"])
                else:
                    continue
                cleaned.append({
                    "date": match.get("date"),
                    "opponent": opponent,
                    "score": match.get("result") or match.get("score"),
                    "outcome": "Victoria" if won else "Derrota",
                    "tournament": (match.get("tournament") or {}).get("name"),
                    "stats": match.get("stat") or match.get("stats") or {},
                })
            result["recent"][side] = cleaned

        h2h_url = f"{BASE_URL}/tennis/v2/{tour}/h2h/matches/{p1['id']}/{p2['id']}"
        h2h_response = requests.get(
            h2h_url, headers=headers,
            params={"includeAll": "true", "pageSize": 50, "include": "round,tournament"},
            timeout=TIMEOUT,
        )
        if h2h_response.status_code not in (403, 404, 429):
            h2h_response.raise_for_status()
            h2h_payload = h2h_response.json()
            h2h_rows = h2h_payload.get("data", []) if isinstance(h2h_payload, dict) else []
            for match in h2h_rows if isinstance(h2h_rows, list) else []:
                if not isinstance(match, dict):
                    continue
                a, b = match.get("player1") or {}, match.get("player2") or {}
                if a.get("id") is not None and b.get("id") is not None:
                    result["h2h"].append({
                        "date": match.get("date"),
                        "winner": a.get("name"),
                        "loser": b.get("name"),
                        "score": match.get("result"),
                    })
        return result, "consulta completada"
    except (requests.RequestException, ValueError, TypeError, AttributeError) as exc:
        print(f"Live match enrichment skipped: {type(exc).__name__}")
        return {}, f"error de consulta: {type(exc).__name__}"
