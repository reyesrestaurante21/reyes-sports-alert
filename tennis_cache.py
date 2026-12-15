import json
import os
import tempfile
from datetime import datetime, timezone, timedelta

CACHE_DIR = ".cache"
CACHE_FILE = os.path.join(CACHE_DIR, "tennis_player_profiles.json")
PROFILE_TTL_DAYS = 7
DAILY_PROFILE_BUDGET = 65
MAX_PROFILE_FETCHES_PER_RUN = int(os.getenv('TENNIS_PROFILE_RUN_LIMIT', '12'))

def _today_utc():
    return datetime.now(timezone.utc).date().isoformat()

def _load():
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return {"profiles": {}, "usage": {"date": _today_utc(), "calls": 0}}
        data.setdefault("profiles", {})
        data.setdefault("usage", {"date": _today_utc(), "calls": 0})
        if data["usage"].get("date") != _today_utc():
            data["usage"] = {"date": _today_utc(), "calls": 0}
        return data
    except (OSError, ValueError, TypeError):
        return {"profiles": {}, "usage": {"date": _today_utc(), "calls": 0}}

_DATA = _load()
_RUN_FETCHES = 0

def save_cache():
    os.makedirs(CACHE_DIR, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix="profiles-", suffix=".json", dir=CACHE_DIR)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(_DATA, handle, ensure_ascii=False, separators=(",", ":"))
        os.replace(temp_path, CACHE_FILE)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

def get_cached_profile(player_id, api_key, base_url, timeout=20):
    """FREE player profile with a 7-day cache and a shared daily request budget."""
    global _RUN_FETCHES
    if not player_id or not api_key:
        return None, "sin ID"

    key = str(player_id)
    entry = _DATA["profiles"].get(key)
    now = datetime.now(timezone.utc)

    if isinstance(entry, dict):
        try:
            saved = datetime.fromisoformat(entry.get("saved_at", "").replace("Z", "+00:00"))
            if saved.tzinfo is None:
                saved = saved.replace(tzinfo=timezone.utc)
            if now - saved < timedelta(days=PROFILE_TTL_DAYS):
                return entry.get("profile"), "caché"
        except (TypeError, ValueError):
            pass

    usage = _DATA["usage"]
    if usage.get("date") != _today_utc():
        _DATA["usage"] = {"date": _today_utc(), "calls": 0}
        usage = _DATA["usage"]

    if int(usage.get("calls", 0)) >= DAILY_PROFILE_BUDGET:
        return None, "presupuesto diario alcanzado"
    if _RUN_FETCHES >= MAX_PROFILE_FETCHES_PER_RUN:
        return None, "límite de consultas de esta ejecución"

    import requests
    try:
        response = requests.get(
            f"{base_url.rstrip('/')}/players/{key}",
            headers={"X-API-Key": api_key},
            timeout=timeout,
        )
        if response.status_code in (403, 404, 410):
            return None, f"perfil no disponible (HTTP {response.status_code})"
        if response.status_code == 429:
            return None, "límite de la API (429)"
        response.raise_for_status()
        payload = response.json()
        profile = payload.get("data") if isinstance(payload, dict) and isinstance(payload.get("data"), dict) else payload
        if not isinstance(profile, dict):
            return None, "respuesta de perfil no reconocida"

        usage["calls"] = int(usage.get("calls", 0)) + 1
        _RUN_FETCHES += 1
        _DATA["profiles"][key] = {
            "saved_at": now.isoformat(),
            "profile": profile,
        }
        save_cache()
        return profile, "actualizado"
    except requests.RequestException as exc:
        print(f"Perfil {key}: error de consulta: {exc}")
        return None, "error de consulta"
    except (ValueError, TypeError) as exc:
        print(f"Perfil {key}: respuesta inválida: {exc}")
        return None, "respuesta inválida"
