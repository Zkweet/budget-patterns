"""Котировки иностранных акций (Yahoo Finance через yfinance). Казахстанские бумаги — цена вводится вручную."""
from __future__ import annotations


def last_prices(tickers: list[str]) -> dict[str, float]:
    if not tickers:
        return {}
    import yfinance as yf  # тяжёлый импорт — только когда нужен

    out: dict[str, float] = {}
    data = yf.download(
        tickers=sorted(set(tickers)), period="7d", interval="1d", progress=False, auto_adjust=False, threads=False
    )
    if data is None or data.empty:
        return out
    close = data["Close"]
    if hasattr(close, "columns"):
        for t in close.columns:
            s = close[t].dropna()
            if not s.empty:
                out[str(t)] = float(s.iloc[-1])
    else:  # один тикер
        s = close.dropna()
        if not s.empty:
            out[tickers[0]] = float(s.iloc[-1])
    return out
