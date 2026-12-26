#!/usr/bin/env python3
"""Offline EUR/USD M1 backtest. No broker connection and no order execution."""
import argparse
import csv
import math
import os
from datetime import datetime, timezone

def parse_time(value):
    value = value.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt

def load_rows(path):
    rows = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        required = {"time", "open", "high", "low", "close"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            raise ValueError("CSV debe contener columnas: time,open,high,low,close")
        for line, row in enumerate(reader, start=2):
            try:
                item = {
                    "time": parse_time(row["time"]),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                }
            except Exception as exc:
                raise ValueError(f"Fila {line} inválida: {exc}") from exc
            if not all(math.isfinite(item[k]) for k in ("open","high","low","close")):
                raise ValueError(f"Fila {line}: precio no finito")
            if item["high"] < max(item["open"], item["close"], item["low"]) or item["low"] > min(item["open"], item["close"], item["high"]):
                raise ValueError(f"Fila {line}: OHLC inconsistente")
            rows.append(item)
    rows.sort(key=lambda x: x["time"])
    if len(rows) < 1000:
        raise ValueError(f"Datos insuficientes: {len(rows)} velas; se requieren al menos 1000.")
    for a,b in zip(rows, rows[1:]):
        if a["time"] == b["time"]:
            raise ValueError("Hay timestamps duplicados; corrige el CSV antes del backtest.")
    return rows

def ema(values, period):
    out = [None] * len(values)
    alpha = 2.0 / (period + 1.0)
    seed = None
    for i, value in enumerate(values):
        if seed is None:
            if i + 1 == period:
                seed = sum(values[:period]) / period
                out[i] = seed
        else:
            seed = alpha * value + (1-alpha) * seed
            out[i] = seed
    return out

def rsi(values, period=14):
    out = [None] * len(values)
    gains, losses = [], []
    avg_gain = avg_loss = None
    for i in range(1, len(values)):
        change = values[i] - values[i-1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
        if i == period:
            avg_gain = sum(gains[-period:]) / period
            avg_loss = sum(losses[-period:]) / period
        elif i > period:
            avg_gain = ((period-1)*avg_gain + gains[-1]) / period
            avg_loss = ((period-1)*avg_loss + losses[-1]) / period
        if avg_gain is not None:
            out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0/(1.0 + avg_gain/avg_loss)
    return out

def run_backtest(rows, split_index):
    closes = [r["close"] for r in rows]
    e20, e200, rs = ema(closes,20), ema(closes,200), rsi(closes,14)
    trades = []
    last_exit_index = -1
    # Signal is known only after candle i closes; entry at i+1 open;
    # one-minute expiry is the close of i+1. Require contiguous minute bars.
    for i in range(205, len(rows)-1):
        if i <= last_exit_index:
            continue
        if rows[i+1]["time"] - rows[i]["time"] != __import__("datetime").timedelta(minutes=1):
            continue
        if rows[i]["time"] - rows[i-1]["time"] != __import__("datetime").timedelta(minutes=1):
            continue
        if None in (e20[i], e200[i], e200[i-5], rs[i], rs[i-1]):
            continue
        side = None
        uptrend = closes[i] > e200[i] and e200[i] > e200[i-5]
        downtrend = closes[i] < e200[i] and e200[i] < e200[i-5]
        call = uptrend and rows[i]["low"] <= e20[i] and closes[i] > e20[i] and rs[i-1] <= 50 < rs[i]
        put = downtrend and rows[i]["high"] >= e20[i] and closes[i] < e20[i] and rs[i-1] >= 50 > rs[i]
        if call:
            side = "CALL"
        elif put:
            side = "PUT"
        if not side:
            continue
        entry = rows[i+1]["open"]
        exit_price = rows[i+1]["close"]
        if side == "CALL":
            outcome = "WIN" if exit_price > entry else "LOSS" if exit_price < entry else "TIE"
        else:
            outcome = "WIN" if exit_price < entry else "LOSS" if exit_price > entry else "TIE"
        trades.append({
            "signal_time": rows[i]["time"].isoformat(),
            "entry_time": rows[i+1]["time"].isoformat(),
            "side": side, "entry": entry, "expiry_close": exit_price,
            "outcome": outcome, "sample": "TRAIN" if i < split_index else "HOLDOUT"
        })
        last_exit_index = i+1
    return trades

def stats(trades, sample):
    subset = [t for t in trades if t["sample"] == sample]
    wins = sum(t["outcome"] == "WIN" for t in subset)
    losses = sum(t["outcome"] == "LOSS" for t in subset)
    ties = sum(t["outcome"] == "TIE" for t in subset)
    decisive = wins + losses
    rate = (wins/decisive*100) if decisive else 0.0
    streak = max_streak = 0
    for t in subset:
        if t["outcome"] == "LOSS":
            streak += 1
            max_streak = max(max_streak, streak)
        elif t["outcome"] in ("WIN","TIE"):
            streak = 0
    return {"sample":sample,"trades":len(subset),"wins":wins,"losses":losses,"ties":ties,
            "decisive":decisive,"win_rate":rate,"max_losing_streak":max_streak}

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--csv", default="data/EURUSD_1M.csv")
    p.add_argument("--out", default="backtest-results")
    args = p.parse_args()
    rows = load_rows(args.csv)
    split = int(len(rows)*0.70)
    trades = run_backtest(rows, split)
    os.makedirs(args.out, exist_ok=True)
    trade_path = os.path.join(args.out,"trades.csv")
    with open(trade_path,"w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=["signal_time","entry_time","side","entry","expiry_close","outcome","sample"])
        w.writeheader(); w.writerows(trades)
    train, test = stats(trades,"TRAIN"), stats(trades,"HOLDOUT")
    with open(os.path.join(args.out,"summary.md"),"w",encoding="utf-8") as f:
        f.write("# REYES TRADING — Backtest EUR/USD M1\n\n")
        f.write(f"- Archivo: {args.csv}\n- Velas: {len(rows)}\n- Periodo: {rows[0]['time'].isoformat()} a {rows[-1]['time'].isoformat()}\n")
        f.write("- Estrategia: EMA200 tendencia + EMA20 pullback + cruce RSI14 nivel 50.\n")
        f.write("- Entrada: apertura de la vela siguiente; expiración: cierre de esa misma vela.\n")
        f.write("- División cronológica: 70% desarrollo / 30% holdout no usado para ajustar.\n")
        f.write("- Gaps de minutos omitidos; no se interpolan velas; no hay operaciones solapadas.\n")
        f.write("- Empates se informan aparte y se excluyen del porcentaje de aciertos.\n")
        f.write("- Este backtest no incluye payout, spread, latencia ni diferencias de cotización del broker.\n\n")
        f.write("| Muestra | Operaciones | Ganadas | Perdidas | Empates | Acierto (sin empates) | Racha máxima de pérdidas |\n|---|---:|---:|---:|---:|---:|---:|\n")
        for s in (train,test):
            f.write(f"| {s['sample']} | {s['trades']} | {s['wins']} | {s['losses']} | {s['ties']} | {s['win_rate']:.2f}% | {s['max_losing_streak']} |\n")
        f.write("\n**Importante:** el porcentaje histórico no garantiza resultados futuros. No activar dinero real basándose solo en este informe.\n")
    print(f"Velas: {len(rows)} | Operaciones: {len(trades)}")
    print(f"TRAIN: {train}")
    print(f"HOLDOUT: {test}")
    print(f"Resultados guardados en {args.out}/")

if __name__ == "__main__":
    main()
