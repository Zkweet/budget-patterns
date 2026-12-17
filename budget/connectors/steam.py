"""Публичный инвентарь CS2 из Steam (инвентарь должен быть открытым)."""
from __future__ import annotations

import time
from collections import Counter

import requests

from . import USER_AGENT

URL = "https://steamcommunity.com/inventory/{steam_id}/730/2"


class SteamError(RuntimeError):
    pass


def fetch_inventory(steam_id: str) -> list[dict]:
    """[{market_hash_name, count, marketable, tradable, type}] — сгруппировано по названию предмета."""
    steam_id = steam_id.strip()
    if not (steam_id.isdigit() and len(steam_id) == 17):
        raise SteamError("Нужен SteamID64 — 17 цифр (видно в ссылке на профиль или на CSFloat)")

    descriptions: dict[tuple[str, str], dict] = {}
    counts: Counter = Counter()
    start = None
    for _ in range(20):  # максимум 20 страниц по 1000 предметов
        params = {"l": "english", "count": 1000}
        if start:
            params["start_assetid"] = start
        resp = requests.get(
            URL.format(steam_id=steam_id), params=params, headers={"User-Agent": USER_AGENT}, timeout=30
        )
        if resp.status_code == 403:
            raise SteamError("Steam вернул 403: инвентарь закрыт или профиль приватный")
        if resp.status_code == 429:
            raise SteamError("Steam ограничил частоту запросов (429) — попробуй через несколько минут")
        resp.raise_for_status()
        data = resp.json() or {}
        if not data.get("success", 1):
            raise SteamError("Steam не отдал инвентарь")
        for d in data.get("descriptions") or []:
            descriptions[(d["classid"], d.get("instanceid", "0"))] = d
        for a in data.get("assets") or []:
            counts[(a["classid"], a.get("instanceid", "0"))] += int(a.get("amount", 1))
        if not data.get("more_items"):
            break
        start = data.get("last_assetid")
        time.sleep(1.5)

    by_name: dict[str, dict] = {}
    for key, n in counts.items():
        d = descriptions.get(key)
        if not d:
            continue
        name = d.get("market_hash_name") or d.get("name")
        item = by_name.setdefault(
            name,
            {
                "market_hash_name": name,
                "count": 0,
                "marketable": bool(d.get("marketable")),
                "tradable": bool(d.get("tradable")),
                "type": d.get("type", ""),
            },
        )
        item["count"] += n
    return sorted(by_name.values(), key=lambda x: x["market_hash_name"])
