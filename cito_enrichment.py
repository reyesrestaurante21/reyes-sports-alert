"""Small, budget-conscious Cito API integration for Reyes SporAlert."""
import os
import unicodedata
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

BASE_URL = "https://api.citoapi.com/api/v1/tennis"
TIMEOUT = 20
ECUADOR = ZoneInfo("America/Guayaquil")


def _norm_name(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return "".join(ch.lower() for ch in value if ch.isalnum())


def _rows(payload):
    if not isinstance(payload, dict):
        return []
    rows = payload.get("items")
    if not isinstance(rows, list):
        rows = payload.get("data")
    return rows if isinstance(rows, list) else []


def fetch_cito_upcoming(api_key, target_date=None, limit=100):
    """Fetch one upcoming schedule page; no player/stat/H2H/odds calls."""
    if not api_key:
        return [], "Cito API no configurada"

    try:
        response = requests.get(
            f"{BASE_URL}/matches/upcoming",
            headers={"x-api-key": api_key},
            params={"limit": max(1, min(int(limit), 100)), "page": 1},
            timeout=TIMEOUT,
        )
        if response.status_code in (401, 403):
            return [], f"Cito API credenciales rechazadas (HTTP {response.status_code})"
        if response.status_code == 429:
            return [], "Cito API alcanzó su límite (HTTP 429)"
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("success") is False:
            return [], "Cito API devolvió una respuesta no válida"

        wanted_date = target_date
        if wanted_date is not None and not hasattr(wanted_date, "isoformat"):
            wanted_date = datetime.fromisoformat(str(wanted_date)[:10]).date()

        cleaned = []
        for match in _rows(payload):
            if not isinstance(match, dict):
                continue
            p1 = match.get("player1") or {}
            p2 = match.get("player2") or {}
            if not isinstance(p1, dict) or not isinstance(p2, dict):
                continue
            name1 = str(p1.get("name") or "").strip()
            name2 = str(p2.get("name") or "").strip()
            if not name1 or not name2:
                continue
            scheduled = match.get("scheduled_at") or match.get("start_time")
            local_start = None
            if scheduled:
                try:
                    dt = datetime.fromisoformat(str(scheduled).replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    local_start = dt.astimezone(ECUADOR)
                except ValueError:
                    pass
            if wanted_date and (not local_start or local_start.date() != wanted_date):
                continue
            cleaned.append({
                "match_id": match.get("match_id") or match.get("id"),
                "player1": name1,
                "player2": name2,
                "player1_key": _norm_name(name1),
                "player2_key": _norm_name(name2),
                "scheduled_at": scheduled,
                "start_local": local_start,
                "tour": match.get("tour") or match.get("circuit"),
                "tournament": match.get("tournament_name") or match.get("tournament"),
                "surface": match.get("surface"),
                "round": match.get("round_name") or match.get("round"),
                "status": match.get("status"),
            })
        return cleaned, f"consulta completada ({len(cleaned)} partidos del día)"
    except requests.RequestException as exc:
        return [], f"error de red ({type(exc).__name__})"
    except (ValueError, TypeError, AttributeError) as exc:
        return [], f"respuesta no procesable ({type(exc).__name__})"


def find_cito_match(matches, player1_name, player2_name):
    """Match by normalized full names; never combine provider IDs."""
    key1, key2 = _norm_name(player1_name), _norm_name(player2_name)
    if not key1 or not key2:
        return None
    wanted = {key1, key2}
    exact = [
        item for item in (matches or [])
        if {item.get("player1_key"), item.get("player2_key")} == wanted
    ]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None

    # Safe abbreviated-name match: surname must match and initial must agree.
    def compatible(short_name, full_name):
        short_parts = str(short_name or "").replace(".", " ").split()
        full_parts = str(full_name or "").replace(".", " ").split()
        if len(short_parts) < 2 or len(full_parts) < 2:
            return False
        return (
            short_parts[-1].casefold() == full_parts[-1].casefold()
            and len(short_parts[0]) == 1
            and short_parts[0][0].casefold() == full_parts[0][0].casefold()
        )

    matches_found = []
    for item in matches or []:
        a, b = item.get("player1", ""), item.get("player2", "")
        if (
            (compatible(player1_name, a) and compatible(player2_name, b))
            or (compatible(player1_name, b) and compatible(player2_name, a))
        ):
            matches_found.append(item)
    return matches_found[0] if len(matches_found) == 1 else None
