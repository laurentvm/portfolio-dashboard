"""
Yahoo Finance API client

Handles all interactions with Yahoo Finance v8 API for stock prices,
FX rates, and historical data.
"""

import logging
import requests
from datetime import datetime

from config import Config


logger = logging.getLogger(__name__)


def _derive_market_state(meta: dict) -> str:
    """Derive market state from currentTradingPeriod timestamps."""
    tp = meta.get("currentTradingPeriod")
    if not tp:
        return "UNKNOWN"
    now = datetime.utcnow().timestamp()
    if tp.get("regular", {}).get("start", 0) <= now <= tp.get("regular", {}).get("end", 0):
        return "REGULAR"
    if tp.get("post", {}).get("start", 0) <= now <= tp.get("post", {}).get("end", 0):
        return "POST"
    if tp.get("pre", {}).get("start", 0) <= now <= tp.get("pre", {}).get("end", 0):
        return "PRE"
    return "CLOSED"


def get_quote(symbol: str) -> dict | None:
    """Fetch real-time quote from Yahoo Finance v8 API.

    Returns:
        dict with keys: price, change_pct, market_state, fetched_at,
                       week_52_high, week_52_low, pct_from_high, pct_from_low
        None if fetch fails
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    params = {"interval": "1d", "range": "1d"}
    headers = Config.get_yahoo_headers()

    try:
        r = requests.get(
            url, headers=headers, params=params, verify=Config.VERIFY_SSL, timeout=8
        )
        r.raise_for_status()
        meta = r.json()["chart"]["result"][0]["meta"]
        price = meta.get("regularMarketPrice") or meta.get("chartPreviousClose")
        prev_close = (
            meta.get("chartPreviousClose") or meta.get("previousClose") or price
        )
        change_pct = ((price - prev_close) / prev_close * 100) if prev_close else 0.0

        # 52-week high/low
        week_52_high = meta.get("fiftyTwoWeekHigh")
        week_52_low = meta.get("fiftyTwoWeekLow")
        pct_from_high = None
        pct_from_low = None
        if week_52_high and price:
            pct_from_high = round(((price - week_52_high) / week_52_high * 100), 2)
        if week_52_low and price:
            pct_from_low = round(((price - week_52_low) / week_52_low * 100), 2)

        # Derive market state from currentTradingPeriod (marketState not in v8 API)
        market_state = _derive_market_state(meta)

        return {
            "price": round(price, 4),
            "change_pct": round(change_pct, 2),
            "market_state": market_state,
            "fetched_at": datetime.utcnow().isoformat() + "Z",
            "week_52_high": round(week_52_high, 4) if week_52_high else None,
            "week_52_low": round(week_52_low, 4) if week_52_low else None,
            "pct_from_high": pct_from_high,
            "pct_from_low": pct_from_low,
        }
    except Exception as exc:
        logger.warning("Failed to fetch %s: %s", symbol, exc)
        return None


def fetch_fx_rate(from_ccy: str, to_ccy: str = "EUR") -> float | None:
    """Fetch FX rate from Yahoo Finance.

    Special case: GBX (British pence) should be handled by caller.

    Returns:
        float: exchange rate
        None: if fetch fails
    """
    if from_ccy == to_ccy:
        return 1.0

    symbol = f"{from_ccy}{to_ccy}=X"
    quote = get_quote(symbol)
    if quote:
        return quote["price"]
    return None


def fetch_year_end_prices(symbol: str) -> dict:
    """Fetch monthly historical data and extract the last close for each calendar year.

    Returns:
        dict: {year(int): close_price(float)}
        Empty dict if fetch fails
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    params = {"interval": "1mo", "range": "25y"}
    headers = Config.get_yahoo_headers()

    try:
        r = requests.get(
            url, headers=headers, params=params, verify=Config.VERIFY_SSL, timeout=20
        )
        r.raise_for_status()
        result = r.json()["chart"]["result"][0]
        timestamps = result.get("timestamp", [])
        closes = result["indicators"]["quote"][0].get("close", [])

        year_prices: dict = {}
        for ts, close in zip(timestamps, closes):
            if close is None:
                continue
            year = datetime.utcfromtimestamp(ts).year
            year_prices[year] = close  # overwrite so the last monthly bar per year wins

        return year_prices
    except Exception as exc:
        logger.warning("History fetch failed for %s: %s", symbol, exc)
        return {}


def fetch_ytd_prices(symbol: str) -> dict:
    """Fetch monthly closes for the past 1 year.

    Returns:
        dict: {(year, month): price}
        Empty dict if fetch fails
    """
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    params = {"interval": "1mo", "range": "1y"}
    headers = Config.get_yahoo_headers()

    try:
        r = requests.get(
            url, headers=headers, params=params, verify=Config.VERIFY_SSL, timeout=20
        )
        r.raise_for_status()
        result = r.json()["chart"]["result"][0]
        timestamps = result.get("timestamp", [])
        closes = result["indicators"]["quote"][0].get("close", [])

        month_prices: dict = {}
        for ts, close in zip(timestamps, closes):
            if close is None:
                continue
            dt = datetime.utcfromtimestamp(ts)
            month_prices[(dt.year, dt.month)] = close  # last bar per month wins

        return month_prices
    except Exception as exc:
        logger.warning("YTD fetch failed for %s: %s", symbol, exc)
        return {}


def fetch_historical_fx_rate(from_ccy: str, to_ccy: str, date: str) -> float | None:
    """Fetch historical FX rate for a specific date from Yahoo Finance.

    Args:
        from_ccy: Source currency (e.g., "USD")
        to_ccy: Target currency (e.g., "EUR")
        date: Date in YYYY-MM-DD format

    Returns:
        float: Exchange rate on that date (or closest available)
        None: If fetch fails or currencies are the same

    Note: Returns the close price from the weekly bar containing the date.
          Yahoo Finance historical FX data may not be available for all dates.
    """
    if from_ccy == to_ccy:
        return 1.0

    # Parse date and get timestamps for a 2-week window around purchase date
    try:
        purchase_dt = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        logger.error("Invalid date format: %s (expected YYYY-MM-DD)", date)
        return None

    # Get period from 1 week before to 1 week after (to ensure we catch the date)
    from datetime import timedelta
    start_dt = purchase_dt - timedelta(days=7)
    end_dt = purchase_dt + timedelta(days=7)

    period1 = int(start_dt.timestamp())
    period2 = int(end_dt.timestamp())

    symbol = f"{from_ccy}{to_ccy}=X"
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    params = {
        "period1": period1,
        "period2": period2,
        "interval": "1d",
    }
    headers = Config.get_yahoo_headers()

    try:
        r = requests.get(
            url, headers=headers, params=params, verify=Config.VERIFY_SSL, timeout=10
        )
        r.raise_for_status()
        result = r.json()["chart"]["result"][0]
        timestamps = result.get("timestamp", [])
        closes = result["indicators"]["quote"][0].get("close", [])

        if not timestamps or not closes:
            logger.warning("No historical FX data for %s on %s", symbol, date)
            return None

        # Find the price closest to the purchase date
        target_ts = purchase_dt.timestamp()
        closest_idx = 0
        min_diff = abs(timestamps[0] - target_ts)

        for i, ts in enumerate(timestamps):
            if closes[i] is None:
                continue
            diff = abs(ts - target_ts)
            if diff < min_diff:
                min_diff = diff
                closest_idx = i

        rate = closes[closest_idx]
        if rate is None:
            logger.warning("No valid FX rate found for %s on %s", symbol, date)
            return None

        closest_date = datetime.utcfromtimestamp(timestamps[closest_idx]).strftime("%Y-%m-%d")
        logger.info(
            "Historical FX rate for %s: %s = %.6f (date: %s, requested: %s)",
            symbol, from_ccy, rate, closest_date, date
        )
        return round(rate, 6)

    except Exception as exc:
        logger.warning("Failed to fetch historical FX for %s on %s: %s", symbol, date, exc)
        return None
