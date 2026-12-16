"""AcesAPI FREE enrichment for ATP/WTA. Strict monthly and daily credit guards."""
import json
import os
import tempfile
from datetime import datetime, timezone, timedelta

import requests

BASE_URL = "https://mcp.acesapi.com/v1"
TIMEOUT = 20
CACHE_PATH = ".cache/acesapi_cache.json"
MONTHLY_LIMIT = 300
DAILY_LIMIT = 40


def _load():
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError, TypeError):
        data = {}
    now = datetime.now(timezone.utc)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    if usage.get("month") != now.strftime("%Y-%m"):
        usage = {"month": now.strftime("%Y-%m"), "calls": 0, "day": now.date().isoformat(), "day_calls": 0}
    elif usage.get("day") != now.date().isoformat():
        usage.update({"day": now.date().isoformat(), "day_calls": 0})
    data["usage"] = usage
    data.setdefault("cache", {})
    return data


_DATA = _load()


def save_cache():
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="aces-", suffix=".json", dir=os.path.dirname(CACHE_PATH))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(_DATA, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, CACHE_PATH)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def _call(api_key, endpoint, params, cache_key, ttl_hours, cost):
    if not api_key:
        return None, "ACESAPI_API_KEY no configurada"
    now = datetime.now(timezone.utc)
    cached = _DATA["cache"].get(cache_key)
    if isinstance(cached, dict):
        try:
            saved = datetime.fromisoformat(cached["saved_at"])
            if now - saved < timedelta(hours=ttl_hours):
                return cached.get("data"), "caché"
        except (KeyError, TypeError, ValueError):
            pass
    usage = _DATA["usage"]
    if usage["calls"] + cost > MONTHLY_LIMIT or usage["day_calls"] + cost > DAILY_LIMIT:
        return None, "presupuesto FREE protegido"
    try:
        response = requests.post(
            f"{BASE_URL}/{endpoint}",
            headers={"x-api-key": api_key, "Content-Type": "application/json"},
            json=params, timeout=TIMEOUT,
        )
        if response.status_code == 401:
            return None, "clave rechazada (HTTP 401)"
        if response.status_code == 402:
            return None, "créditos FREE insuficientes (HTTP 402)"
        if response.status_code == 429:
            return None, "límite temporal (HTTP 429), sin reintentos"
        response.raise_for_status()
        payload = response.json()
        result = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            return None, "respuesta sin objeto data"
        used = int(response.headers.get("X-Credits-Used", cost))
        used = max(0, used)
        usage["calls"] += used
        usage["day_calls"] += used
        _DATA["cache"][cache_key] = {"saved_at": now.isoformat(), "data": result}
        save_cache()
        return result, "actualizado"
    except requests.RequestException as exc:
        return None, f"error de red ({type(exc).__name__})"
    except (ValueError, TypeError):
        return None, "JSON inválido"


def _norm(value):
    import unicodedata
    value = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(c.lower() for c in value if c.isalnum() and not unicodedata.combining(c))


def _first_list(payload):
    if not isinstance(payload, dict):
        return []
    for value in payload.values():
        if isinstance(value, list):
            return value
    return []


def _resolve(api_key, name, league):
    key = "search:" + league + ":" + _norm(name)
    payload, status = _call(
        api_key, "search_players", {"name": name, "league": league},
        key, 720, 1
    )
    if not payload:
        return None, status
    players = payload.get("players")
    if not isinstance(players, list):
        players = _first_list(payload)
    exact = [p for p in players if isinstance(p, dict) and _norm(p.get("name")) == _norm(name)]
    if len(exact) != 1:
        return None, "sin coincidencia exacta única"
    player = dict(exact[0])
    player["tour"] = payload.get("tour") or ("WTA" if league == "wta" else "ATP")
    return player, status


def fetch_aces_matchup(api_key, name1, name2, surface=None, tour=None):
    """Fetch ATP/WTA profiles and H2H; never guess identity or mix tours."""
    requested_tour = str(tour or "").lower()
    league = "wta" if "wta" in requested_tour else "tennis"
    p1, s1 = _resolve(api_key, name1, league)
    p2, s2 = _resolve(api_key, name2, league)
    if not p1 or not p2:
        return {}, f"búsqueda {league}: {s1} | {s2}"
    tour1 = str(p1.get("tour") or "").upper()
    tour2 = str(p2.get("tour") or "").upper()
    if tour1 and tour2 and tour1 != tour2:
        return {}, "los jugadores aparecen en tours distintos"
    id1, id2 = str(p1.get("player_id") or ""), str(p2.get("player_id") or "")
    if not id1 or not id2:
        return {}, "IDs de AcesAPI incompletos"

    prof1, st1 = _call(api_key, "get_player", {"player_id": id1, "league": league},
                       f"player:{league}:{id1}", 168, 5)
    prof2, st2 = _call(api_key, "get_player", {"player_id": id2, "league": league},
                       f"player:{league}:{id2}", 168, 5)
    h2h, sh = _call(api_key, "get_head_to_head",
                    {"player_id": id1, "opponent_id": id2, "league": league},
                    f"h2h:{league}:{min(id1,id2)}:{max(id1,id2)}", 168, 3)
    return {
        "player1": prof1 or {}, "player2": prof2 or {}, "h2h": h2h or {},
        "surface": str(surface or "").lower(),
    }, f"search {s1}/{s2}; perfiles {st1}/{st2}; H2H {sh}"
