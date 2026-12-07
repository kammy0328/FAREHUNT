"""KRW -> JPY exchange rate for the Japanese screen. Free, key-less sources; cached for 6 hours."""
from __future__ import annotations

import threading
import time

import requests

from .sources.base import UA

SOURCES = [
    ("https://open.er-api.com/v6/latest/KRW", lambda j: (j["rates"]["JPY"], j.get("time_last_update_unix"))),
    ("https://api.frankfurter.dev/v1/latest?base=KRW&symbols=JPY", lambda j: (j["rates"]["JPY"], None)),
]
MAX_AGE = 6 * 3600
LAST_USD = None     # dollars per won, when the source has it (used for bag fees priced in USD)


def fetch() -> tuple[float, float]:
    """(yen per won, time the rate was published or fetched)."""
    last = None
    for url, pick in SOURCES:
        try:
            r = requests.get(url, timeout=12, headers={"User-Agent": UA})
            r.raise_for_status()
            j = r.json()
            rate, ts = pick(j)
            global LAST_USD
            LAST_USD = (j.get("rates") or {}).get("USD") or LAST_USD
            if rate and 0.01 < float(rate) < 1:
                return float(rate), float(ts or time.time())
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"환율을 가져오지 못했어요: {last}")


def cached(settings) -> tuple[float | None, float | None]:
    return settings.get("fx_krw_jpy"), settings.get("fx_ts")


def refresh_async(settings, on_done=None, force=False):
    """Fetch in the background when the cached rate is older than 6 hours."""
    rate, ts = cached(settings)
    if rate and not force and time.time() - float(settings.get("fx_fetched") or 0) < MAX_AGE:
        return

    def run():
        try:
            r, t = fetch()
            settings.set("fx_krw_jpy", r)
            settings.set("fx_ts", t)
            settings.set("fx_fetched", time.time())
            if LAST_USD:
                settings.set("fx_krw_usd", float(LAST_USD))
            if on_done:
                on_done(r, t)
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=run, daemon=True).start()
