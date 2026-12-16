"""Manual Cito API connectivity check; does not call Live Tennis or Telegram."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from cito_enrichment import fetch_cito_upcoming

if not os.getenv("CITOAPI_KEY"):
    raise SystemExit("Falta el secreto CITOAPI_KEY en GitHub Actions.")

today = datetime.now(ZoneInfo("America/Guayaquil")).date()
matches, status = fetch_cito_upcoming(os.getenv("CITOAPI_KEY"), today, limit=10)
print(f"Cito API: {status}")
print(f"Partidos devueltos para hoy: {len(matches)}")
if matches:
    sample = matches[0]
    print(
        "Campos recibidos: "
        + ", ".join(sorted(k for k, v in sample.items() if v not in (None, "", [], {})))
    )
    print(f"Ejemplo de cruce: {sample['player1']} vs {sample['player2']}")
if os.getenv("CITOAPI_KEY") and not matches and "completada" not in status:
    raise SystemExit("La conexión Cito no pudo validarse; revisar el estado anterior.")
