"""Credential-safe, single-request SportStatsAPI diagnostic."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from sportstats_enrichment import fetch_sportstats_matches

if __name__ == "__main__":
    key = os.getenv("SPORTSTATSAPI_KEY")
    if not key:
        raise SystemExit("Falta el secreto SPORTSTATSAPI_KEY en GitHub.")
    today = datetime.now(ZoneInfo("America/Guayaquil")).date()
    matches, status = fetch_sportstats_matches(key, today)
    print(f"SportStatsAPI: {status}")
    print(f"Partidos válidos para hoy: {len(matches)}")
    if not matches and "completada" not in status:
        raise SystemExit("La comprobación de SportStatsAPI no fue satisfactoria.")
