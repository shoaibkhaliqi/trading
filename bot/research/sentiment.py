import logging
from typing import Any, Dict, List, Optional

import feedparser
import httpx

logger = logging.getLogger(__name__)


class SentimentAnalyzer:
    def __init__(self) -> None:
        self._feed_urls: List[str] = []

    async def initialize(self) -> None:
        import os
        feeds = os.getenv("NEWS_FEED_URLS", "")
        if feeds:
            self._feed_urls = [u.strip() for u in feeds.split(",") if u.strip()]

    async def fetch_rss_sentiment(self, keywords: Optional[List[str]] = None) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "positive": 0,
            "negative": 0,
            "neutral": 0,
            "total": 0,
            "gold_mentions": 0,
            "fed_mentions": 0,
            "geopolitical_mentions": 0,
            "overall": "NEUTRAL",
        }

        if not self._feed_urls:
            logger.debug("No RSS feed URLs configured")
            return result

        target_keywords = keywords or ["gold", "XAU", "Federal Reserve", "inflation", "geopolitical", "rate hike"]

        for url in self._feed_urls:
            try:
                feed = feedparser.parse(url)
                for entry in feed.entries[:20]:
                    title = entry.get("title", "")
                    summary = entry.get("summary", "")
                    text = (title + " " + summary).lower()

                    if any(kw.lower() in text for kw in target_keywords):
                        result["total"] += 1

                        if any(w in text for w in ["rate hike", "hawkish", "inflation", "conflict", "war", "sanctions", "sell-off", "crash"]):
                            result["negative"] += 1
                        elif any(w in text for w in ["rate cut", "dovish", "stimulus", "rally", "growth", "safe haven", "recovery"]):
                            result["positive"] += 1
                        else:
                            result["neutral"] += 1

                        if "gold" in text or "xau" in text:
                            result["gold_mentions"] += 1
                        if "fed" in text or "federal reserve" in text:
                            result["fed_mentions"] += 1
                        if any(w in text for w in ["conflict", "war", "sanctions", "geopolitical"]):
                            result["geopolitical_mentions"] += 1

            except Exception as e:
                logger.warning("Failed to parse feed %s: %s", url, e)

        if result["total"] > 0:
            sentiment_score = (result["positive"] - result["negative"]) / result["total"]
            if sentiment_score > 0.2:
                result["overall"] = "BULLISH"
            elif sentiment_score < -0.2:
                result["overall"] = "BEARISH"
            else:
                result["overall"] = "NEUTRAL"

        logger.info("Sentiment: %s (pos=%d neg=%d neu=%d gold_mentions=%d)",
                    result["overall"], result["positive"], result["negative"],
                    result["neutral"], result["gold_mentions"])

        return result
