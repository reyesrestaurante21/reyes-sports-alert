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
    if not isinstance(rows, list):
        rows = payload.get("matches")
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


# Persistent Cito enrichment cache. Search/form/stats/H2H count against FREE quota;
# player bios and upcoming feeds are documented as exempt.
CACHE_PATH = ".cache/cito_player_data.json"
MONTHLY_CALL_LIMIT = 350
DAILY_CALL_LIMIT = 20


def _cache_load():
    import json
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("cache inválida")
    except (OSError, ValueError, TypeError):
        data = {}
    now = datetime.now(timezone.utc)
    month = now.strftime("%Y-%m")
    day = now.date().isoformat()
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    if usage.get("month") != month:
        usage = {"month": month, "calls": 0, "day": day, "day_calls": 0}
    elif usage.get("day") != day:
        usage.update({"day": day, "day_calls": 0})
    data["usage"] = usage
    data.setdefault("players", {})
    data.setdefault("forms", {})
    data.setdefault("stats", {})
    data.setdefault("h2h", {})
    return data


_CACHE = _cache_load()


def save_cito_cache():
    import json
    import tempfile
    import os
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix="cito-", suffix=".json", dir=os.path.dirname(CACHE_PATH))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_CACHE, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(temp_path, CACHE_PATH)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)


def _cito_get(api_key, path, params=None, cache_group=None, cache_key=None, ttl_hours=24, exempt=False):
    """GET with persistent cache and hard monthly/daily FREE-plan call ceilings."""
    if not api_key:
        return None, "sin clave"
    now = datetime.now(timezone.utc)
    bucket = _CACHE.get(cache_group, {}) if cache_group else {}
    entry = bucket.get(str(cache_key)) if cache_group else None
    if isinstance(entry, dict):
        try:
            saved = datetime.fromisoformat(entry.get("saved_at", "").replace("Z", "+00:00"))
            if saved.tzinfo is None:
                saved = saved.replace(tzinfo=timezone.utc)
            if now - saved < __import__("datetime").timedelta(hours=ttl_hours):
                return entry.get("data"), "caché"
        except (TypeError, ValueError):
            pass

    usage = _CACHE["usage"]
    if not exempt and (int(usage.get("calls", 0)) >= MONTHLY_CALL_LIMIT or int(usage.get("day_calls", 0)) >= DAILY_CALL_LIMIT):
        return None, "presupuesto FREE protegido"
    try:
        response = requests.get(
            f"{BASE_URL}/{path.lstrip('/')}",
            headers={"x-api-key": api_key},
            params=params or {},
            timeout=TIMEOUT,
        )
        if response.status_code == 429:
            return None, "límite Cito 429; sin reintentos"
        if response.status_code in (401, 403):
            return None, f"credenciales rechazadas HTTP {response.status_code}"
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("success") is False:
            return None, "respuesta Cito no válida"
        if not exempt:
            usage["calls"] = int(usage.get("calls", 0)) + 1
            usage["day_calls"] = int(usage.get("day_calls", 0)) + 1
        if cache_group:
            _CACHE.setdefault(cache_group, {})[str(cache_key)] = {
                "saved_at": now.isoformat(),
                "data": payload,
            }
        save_cito_cache()
        return payload, "actualizado"
    except requests.RequestException as exc:
        return None, f"error de red ({type(exc).__name__})"
    except (ValueError, TypeError):
        return None, "JSON inválido"


def _payload_player(payload):
    if not isinstance(payload, dict):
        return None
    for key in ("player", "data"):
        value = payload.get(key)
        if isinstance(value, dict):
            return value
    return payload


def fetch_cito_player(api_key, name):
    """Resolve exact player name, then fetch exempt player bio/profile."""
    search, search_status = _cito_get(
        api_key, "players/search", {"q": name, "limit": 10, "page": 1},
        "players", _norm_name(name), ttl_hours=720,
    )
    if not search:
        return None, None, search_status
    candidates = _rows(search)
    exact = [p for p in candidates if isinstance(p, dict) and _norm_name(p.get("full_name") or p.get("name")) == _norm_name(name)]
    if len(exact) != 1:
        return None, None, "nombre sin coincidencia exacta única"
    player_id = exact[0].get("id") or exact[0].get("player_id")
    if not player_id:
        return None, None, "Cito no devolvió ID de jugador"
    profile_payload, profile_status = _cito_get(
        api_key, f"players/{player_id}", cache_group="players",
        cache_key=player_id, ttl_hours=168, exempt=True,
    )
    profile = _payload_player(profile_payload)
    if not isinstance(profile, dict):
        return str(player_id), None, profile_status
    return str(player_id), profile, "perfil " + profile_status


def fetch_cito_player_form(api_key, player_id, limit=5):
    payload, status = _cito_get(
        api_key, f"players/{player_id}/form", {"limit": max(1, min(int(limit), 5))},
        "forms", player_id, ttl_hours=24,
    )
    if not payload:
        return [], status
    return _rows(payload), status


def fetch_cito_player_stats(api_key, player_id):
    payload, status = _cito_get(
        api_key, f"players/{player_id}/stats", None,
        "stats", player_id, ttl_hours=168,
    )
    if not payload:
        return None, status
    return _payload_player(payload), status


def fetch_cito_h2h(api_key, player1_id, player2_id):
    key = ",".join(sorted((str(player1_id), str(player2_id))))
    payload, status = _cito_get(
        api_key, "h2h", {"players": key}, "h2h", key, ttl_hours=168,
    )
    if not payload:
        return None, status
    return payload, status
