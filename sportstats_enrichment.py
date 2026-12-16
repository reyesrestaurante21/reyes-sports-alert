"""Free-tier SportStatsAPI schedule cross-check for Reyes SporAlert."""
import unicodedata
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

BASE_URL = "https://api.sportstatsapi.com/api/v1/tennis"
TIMEOUT = 20
ECUADOR = ZoneInfo("America/Guayaquil")


def _norm(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    return "".join(ch.lower() for ch in value if ch.isalnum())


def _local_date(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(ECUADOR).date()
    except (TypeError, ValueError):
        return None


def fetch_sportstats_matches(api_key, target_date):
    """One daily schedule request; never calls paid statistics or Insights."""
    if not api_key:
        return [], "SportStatsAPI no configurada"
    try:
        response = requests.get(
            f"{BASE_URL}/matches",
            headers={"Authorization": f"Bearer {api_key}"},
            params={"date": target_date.isoformat()},
            timeout=TIMEOUT,
        )
        if response.status_code == 401:
            return [], "SportStatsAPI rechazó la clave (HTTP 401)"
        if response.status_code == 403:
            return [], "SportStatsAPI bloqueó la función solicitada (HTTP 403)"
        if response.status_code == 429:
            return [], "SportStatsAPI alcanzó su límite gratuito (HTTP 429)"
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("success") is not True:
            return [], "SportStatsAPI devolvió una respuesta no válida"
        rows = payload.get("data")
        if not isinstance(rows, list):
            return [], "SportStatsAPI no devolvió una lista de partidos"

        cleaned = []
        for match in rows:
            if not isinstance(match, dict):
                continue
            p1, p2 = match.get("competitor1") or {}, match.get("competitor2") or {}
            if not isinstance(p1, dict) or not isinstance(p2, dict):
                continue
            name1, name2 = str(p1.get("name") or "").strip(), str(p2.get("name") or "").strip()
            if not name1 or not name2:
                continue
            start = match.get("start_at") or match.get("start_time") or match.get("start_date")
            if _local_date(start) != target_date:
                continue
            cleaned.append({
                "provider_match_id": match.get("match_id") or match.get("id"),
                "player1": name1, "player2": name2,
                "player1_key": _norm(name1), "player2_key": _norm(name2),
                "start_at": start, "tour": match.get("tour"),
                "tournament": match.get("category_name"),
                "surface": match.get("surface"), "round": match.get("round"),
                "status": match.get("status") or match.get("status_code"),
            })
        return cleaned, f"consulta completada ({len(cleaned)} partidos del día)"
    except requests.RequestException as exc:
        return [], f"error de red ({type(exc).__name__})"
    except (ValueError, TypeError, AttributeError):
        return [], "respuesta no procesable"


def find_sportstats_match(matches, player1_name, player2_name):
    wanted = {_norm(player1_name), _norm(player2_name)}
    if not all(wanted):
        return None
    found = [
        item for item in (matches or [])
        if {item.get("player1_key"), item.get("player2_key")} == wanted
    ]
    return found[0] if len(found) == 1 else None
