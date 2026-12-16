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

    # Diagnose invalid header characters without ever logging the credential.
    try:
        api_key.encode("ascii")
    except UnicodeEncodeError as exc:
        codepoint = ord(exc.object[exc.start]) if exc.start < len(exc.object) else 0
        return [], (
            "SPORTSTATSAPI_KEY contiene un carácter no ASCII "
            f"(posición {exc.start}, código U+{codepoint:04X}); "
            "vuelve a copiar la clave completa, sin espacios ni puntos suspensivos"
        )

    stage = "solicitud HTTP"
    response = None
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

        stage = "lectura JSON"
        try:
            payload = response.json()
        except ValueError:
            content_type = response.headers.get("Content-Type", "no indicado").split(";")[0]
            return [], (
                f"HTTP {response.status_code}; respuesta no JSON "
                f"(Content-Type: {content_type})"
            )

        stage = "validación del formato"
        if not isinstance(payload, dict):
            return [], "SportStatsAPI respondió, pero el contenido JSON no es un objeto"
        if payload.get("success") is not True:
            api_message = payload.get("message") or payload.get("error") or "sin detalle"
            return [], f"SportStatsAPI indicó success distinto de true: {str(api_message)[:160]}"
        rows = payload.get("data")
        if not isinstance(rows, list):
            keys = ", ".join(str(key) for key in list(payload.keys())[:12])
            return [], f"JSON válido, pero falta data como lista (campos recibidos: {keys})"

        stage = "lectura de partidos"
        cleaned = []
        for match in rows:
            if not isinstance(match, dict):
                continue
            p1, p2 = match.get("competitor1") or {}, match.get("competitor2") or {}
            if not isinstance(p1, dict) or not isinstance(p2, dict):
                continue
            name1 = str(p1.get("name") or "").strip()
            name2 = str(p2.get("name") or "").strip()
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
        status_code = f" (HTTP {response.status_code})" if response is not None else ""
        return [], f"error de red{status_code} ({type(exc).__name__})"
    except UnicodeEncodeError as exc:
        codepoint = ord(exc.object[exc.start]) if exc.start < len(exc.object) else 0
        return [], (
            f"error de codificación en {stage} "
            f"(encoding={exc.encoding}, posición={exc.start}, U+{codepoint:04X})"
        )
    except (ValueError, TypeError, AttributeError, KeyError) as exc:
        return [], f"error en {stage} ({type(exc).__name__})"


def find_sportstats_match(matches, player1_name, player2_name):
    wanted = {_norm(player1_name), _norm(player2_name)}
    if not all(wanted):
        return None
    found = [
        item for item in (matches or [])
        if {item.get("player1_key"), item.get("player2_key")} == wanted
    ]
    return found[0] if len(found) == 1 else None
