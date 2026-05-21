import logging
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)


class MacroDataFetcher:
    def __init__(self) -> None:
        self._client = httpx.AsyncClient(timeout=10.0)
        self._cache: Dict[str, Any] = {}
        self._fred_api_key: Optional[str] = None

    async def initialize(self) -> None:
        from bot.config import Config
        cfg = Config()
        self._fred_api_key = cfg.get("fred_api_key") or ""

    async def fetch_dxy(self) -> Optional[float]:
        try:
            url = "https://api.exchangerate-api.com/v4/latest/USD"
            resp = await self._client.get(url)
            if resp.status_code == 200:
                data = resp.json()
                eur = data["rates"].get("EUR", 0)
                gbp = data["rates"].get("GBP", 0)
                jpy = data["rates"].get("JPY", 0)
                cad = data["rates"].get("CAD", 0)
                sek = data["rates"].get("SEK", 0)
                chf = data["rates"].get("CHF", 0)
                if all([eur, gbp, jpy, cad, sek, chf]):
                    dxy = 50.14348112 * (eur ** (-0.576)) * (jpy ** (-0.136)) * \
                          (gbp ** (-0.119)) * (cad ** (-0.091)) * \
                          (sek ** (-0.042)) * (chf ** (-0.036))
                    self._cache["dxy"] = dxy
                    logger.info("DXY ≈ %.2f (approximated from FX rates)", dxy)
                    return dxy
            return None
        except Exception as e:
            logger.warning("Failed to fetch DXY: %s", e)
            return None

    async def fetch_us10y(self) -> Optional[float]:
        if self._fred_api_key:
            try:
                url = f"https://api.stlouisfed.org/fred/series/observations?series_id=DGS10&api_key={self._fred_api_key}&file_type=json&sort_order=desc&limit=1"
                resp = await self._client.get(url)
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("observations"):
                        val = data["observations"][0]["value"]
                        if val != ".":
                            self._cache["us10y"] = float(val)
                            logger.info("US10Y: %.2f%%", float(val))
                            return float(val)
            except Exception as e:
                logger.warning("Failed to fetch US10Y: %s", e)
        else:
            logger.debug("No FRED API key configured, skipping US10Y fetch")
        return None

    async def fetch_gold_fundamentals(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "dxy": None,
            "us10y": None,
            "usd_strength": "NEUTRAL",
            "real_yield_trend": "NEUTRAL",
            "geopolitical_risk": "NEUTRAL",
        }

        dxy = await self.fetch_dxy()
        if dxy:
            result["dxy"] = dxy
            result["usd_strength"] = "STRONG" if dxy > 105 else "WEAK" if dxy < 95 else "NEUTRAL"

        us10y = await self.fetch_us10y()
        if us10y:
            result["us10y"] = us10y
            real_yield_est = us10y - 3.0
            result["real_yield_trend"] = "RISING" if real_yield_est > 1.5 else "FALLING" if real_yield_est < 0.5 else "NEUTRAL"

        return result

    async def close(self) -> None:
        await self._client.aclose()
