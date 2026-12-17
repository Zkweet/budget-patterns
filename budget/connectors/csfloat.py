"""Скины через CSFloat.

Основной путь — инвентарь владельца ключа (/me/inventory): один запрос, у каждого предмета есть
оценка CSFloat (reference.predicted_price, в центах, с учётом float). Запасной путь — минимальная
цена «купить сейчас» по названию предмета (/listings).

Официальная документация CSFloat почти пустая; если CSFloat поменяет формат ответа,
править нужно только здесь.
"""
from __future__ import annotations

import time

import requests

from . import USER_AGENT

URL = "https://csfloat.com/api/v1/listings"
INVENTORY_URL = "https://csfloat.com/api/v1/me/inventory"


class CSFloatError(RuntimeError):
    pass


def my_inventory(api_key: str) -> list[dict]:
    """[{name, type, price_cents | None}] — по одному элементу на предмет."""
    resp = requests.get(INVENTORY_URL, headers={"Authorization": api_key, "User-Agent": USER_AGENT}, timeout=60)
    if resp.status_code in (401, 403):
        raise CSFloatError(f"CSFloat отклонил ключ (HTTP {resp.status_code})")
    if resp.status_code >= 400:
        raise CSFloatError(f"CSFloat: HTTP {resp.status_code} {resp.text[:200]}")
    payload = resp.json()
    if isinstance(payload, dict):
        payload = payload.get("data") or payload.get("items") or []
    out = []
    for it in payload if isinstance(payload, list) else []:
        name = it.get("market_hash_name") or it.get("item_name")
        if not name:
            continue
        ref = it.get("reference") or {}
        cents = ref.get("predicted_price") or ref.get("base_price")
        out.append({"name": name, "type": it.get("type_name") or it.get("type") or "",
                    "price_cents": float(cents) if cents else None})
    return out


def _parse_listings(payload) -> list[dict]:
    if isinstance(payload, dict):
        payload = payload.get("data", [])
    return payload if isinstance(payload, list) else []


def lowest_price_usd(name: str, api_key: str, session: requests.Session | None = None) -> float | None:
    """Цена в долларах или None, если предложений нет. Цены CSFloat — в центах."""
    http = session or requests.Session()
    for attempt in range(4):
        resp = http.get(
            URL,
            params={"market_hash_name": name, "sort_by": "lowest_price", "type": "buy_now", "limit": 1},
            headers={"Authorization": api_key, "User-Agent": USER_AGENT},
            timeout=20,
        )
        if resp.status_code == 429:
            wait = float(resp.headers.get("Retry-After", 0) or 0) or 15 * (attempt + 1)
            time.sleep(min(wait, 120))
            continue
        if resp.status_code in (401, 403):
            raise CSFloatError(f"CSFloat отклонил ключ (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise CSFloatError(f"CSFloat: HTTP {resp.status_code} {resp.text[:200]}")
        listings = _parse_listings(resp.json())
        if not listings:
            return None
        return float(listings[0]["price"]) / 100.0
    raise CSFloatError("CSFloat: слишком много запросов, попробуй позже")
