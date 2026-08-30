"""
Cache management for portfolio data

Handles loading and saving of market prices, FX rates, and dividend data.
Supports local file storage and Google Sheets for production.
"""

import json
import csv
import logging
from pathlib import Path
from datetime import datetime
from typing import Optional
from collections import defaultdict

logger = logging.getLogger(__name__)


def load_market_cache(
    cache_file: Path,
    price_cache: dict,
    fx_cache: dict,
    cache_lock,
) -> tuple[bool, float]:
    """Load the last saved quote and FX snapshot from disk.

    Args:
        cache_file: Path to market cache JSON file
        price_cache: Dict to populate with price data
        fx_cache: Dict to populate with FX rate data
        cache_lock: Threading lock for cache access

    Returns:
        tuple: (success: bool, last_refresh: float)
    """
    if not cache_file.exists():
        return False, 0.0

    try:
        with cache_file.open(encoding="utf-8") as fh:
            data = json.load(fh)

        prices = data.get("prices", {})
        fx_rates = data.get("fx", {})
        last_refresh = data.get("last_refresh")

        if not isinstance(prices, dict) or not isinstance(fx_rates, dict):
            return False, 0.0

        with cache_lock:
            price_cache.clear()
            price_cache.update(prices)
            fx_cache.clear()
            fx_cache.update(fx_rates)

        logger.info(
            "Loaded market cache from %s with %d prices and %d FX rates.",
            cache_file,
            len(prices),
            len(fx_rates),
        )
        return True, float(last_refresh or 0.0)
    except Exception as exc:
        logger.warning("Could not load market cache: %s", exc)
        return False, 0.0


def save_market_cache(
    cache_file: Path,
    price_cache: dict,
    fx_cache: dict,
    last_refresh: float,
    cache_lock,
):
    """Persist the latest quote and FX snapshot for fast startup.

    Args:
        cache_file: Path to market cache JSON file
        price_cache: Dict with price data
        fx_cache: Dict with FX rate data
        last_refresh: Timestamp of last full refresh
        cache_lock: Threading lock for cache access
    """
    with cache_lock:
        data = {
            "saved_at": datetime.utcnow().isoformat() + "Z",
            "last_refresh": last_refresh,
            "prices": dict(price_cache),
            "fx": dict(fx_cache),
        }

    try:
        with cache_file.open("w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        logger.info("Market cache saved to %s.", cache_file)
    except Exception as exc:
        logger.error("Could not save market cache: %s", exc)


def load_dividend_cache(
    cache_file: Path,
    dividend_cache: dict,
    div_detail_cache: dict,
    dividend_lock,
    dividend_cache_net: Optional[dict] = None,
    sheets_id: str = "",
) -> bool:
    """Load dividend data from Google Sheets or local dividend_transactions.csv.

    Tries Google Sheets first (if configured), falls back to dividend_transactions.csv.
    Computes totals by lot from transactions.

    :param cache_file: Path to dividend_transactions.csv
    :param dividend_cache: Dict to populate with gross dividend totals by lot
    :param div_detail_cache: Dict to populate with dividend payment details by symbol
    :param dividend_lock: Threading lock for cache access
    :param dividend_cache_net: Dict to populate with net dividend totals (optional)
    :param sheets_id: Google Sheets spreadsheet ID for dividend data
    :returns: True if loaded successfully
    """
    logger.info("load_dividend_cache called with sheets_id=%s, cache_file=%s", sheets_id, cache_file)

    # Try Google Sheets first
    if sheets_id:
        logger.info("Attempting to load dividend cache from Google Sheets...")
        data = _load_dividend_from_sheets(sheets_id)
        if data:
            totals = data.get("totals", {})
            totals_net = data.get("totals_net", {})
            payments = data.get("payments", {})

            logger.info("Sheets data retrieved: totals_count=%d, totals_net_count=%d, payments_count=%d",
                       len(totals), len(totals_net), len(payments))

            with dividend_lock:
                dividend_cache.clear()
                dividend_cache.update(totals)
                div_detail_cache.clear()
                div_detail_cache.update(payments)

                if dividend_cache_net is not None:
                    dividend_cache_net.clear()
                    dividend_cache_net.update(totals_net)

            logger.info(
                "Successfully loaded dividend cache from Google Sheets (%d lots, %d symbols).",
                len(dividend_cache),
                len(div_detail_cache),
            )
            return True
        else:
            logger.warning("Failed to load dividend cache from Google Sheets, will try local CSV fallback")

    # Fall back to dividend_transactions.csv
    logger.info("Attempting to load dividend cache from dividend_transactions.csv: %s", cache_file)
    if not cache_file.exists():
        logger.error("Dividend transactions file not found: %s", cache_file)
        return False

    try:
        # Load portfolio to determine lots
        from pathlib import Path
        import json
        from config import Config
        portfolio_file = Config.PORTFOLIO_FILE
        if not portfolio_file.exists():
            logger.error("Portfolio file not found: %s", portfolio_file)
            return False

        with portfolio_file.open(encoding="utf-8") as fh:
            portfolio = json.load(fh)

        # Build lots structure
        lots = {}
        for holding in portfolio:
            key = f"{holding['symbol']}|{holding['purchase_date']}"
            if key not in lots:
                lots[key] = {
                    'total_gross': 0.0,
                    'total_net': 0.0,
                }

        # Load transactions and build payments + totals
        from datetime import datetime
        payments_by_symbol = defaultdict(list)

        with cache_file.open(encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                symbol = row['symbol']
                dividend_date = datetime.strptime(row['date'], '%Y-%m-%d')
                gross_per_share = float(row['gross_per_share'])
                net_per_share = float(row['net_per_share'])

                # Add to payments list
                payments_by_symbol[symbol].append({
                    'date': row['date'],
                    'amount_per_share': gross_per_share
                })

                # Accumulate totals for applicable lots
                for key in lots:
                    lot_symbol, lot_purchase_date = key.split('|')
                    if lot_symbol == symbol:
                        purchase_date = datetime.strptime(lot_purchase_date, '%Y-%m-%d')
                        if purchase_date <= dividend_date:
                            lots[key]['total_gross'] += gross_per_share
                            lots[key]['total_net'] += net_per_share

        # Build final totals dicts
        totals_by_key = {k: v['total_gross'] for k, v in lots.items()}
        totals_net_by_key = {k: v['total_net'] for k, v in lots.items()}

        with dividend_lock:
            dividend_cache.clear()
            dividend_cache.update(totals_by_key)
            div_detail_cache.clear()
            div_detail_cache.update(payments_by_symbol)

            # Update net cache if provided
            if dividend_cache_net is not None:
                dividend_cache_net.clear()
                dividend_cache_net.update(totals_net_by_key)

        logger.info(
            "Loaded dividend cache from dividend_transactions.csv (%d lots, %d symbols).",
            len(dividend_cache),
            len(div_detail_cache),
        )
        return True
    except Exception as exc:
        logger.error("Could not load dividend cache from transactions CSV: %s", exc, exc_info=True)
        return False


def _load_dividend_from_sheets(sheets_id: str) -> Optional[dict]:
    """Load dividend transactions from Google Sheets and compute per-lot totals.

    :param sheets_id: Google Sheets spreadsheet ID
    :returns: Dict with totals, totals_net, payments — or None on failure.
    """
    try:
        from sheets_manager import load_dividend_transactions_from_sheets

        transactions = load_dividend_transactions_from_sheets(sheets_id)
        if not transactions:
            return None

        return _compute_dividend_cache_from_transactions(transactions)
    except Exception as exc:
        logger.error("Failed to load dividend cache from Sheets: %s", exc, exc_info=True)
        return None


def _compute_dividend_cache_from_transactions(transactions: list) -> dict:
    """Compute per-lot totals and payment lists from raw transaction records."""
    import json
    from datetime import datetime

    from config import Config
    portfolio_file = Config.PORTFOLIO_FILE
    if not portfolio_file.exists():
        logger.error("Portfolio file not found: %s", portfolio_file)
        return {"totals": {}, "totals_net": {}, "payments": {}}

    with portfolio_file.open(encoding="utf-8") as fh:
        portfolio = json.load(fh)

    lots: dict = {}
    for holding in portfolio:
        key = f"{holding['symbol']}|{holding['purchase_date']}"
        if key not in lots:
            lots[key] = {"total_gross": 0.0, "total_net": 0.0}

    payments_by_symbol: dict = defaultdict(list)

    for row in transactions:
        symbol = row["symbol"]
        dividend_date = datetime.strptime(row["date"], "%Y-%m-%d")
        gross_per_share = float(row["gross_per_share"])
        net_per_share = float(row["net_per_share"])

        payments_by_symbol[symbol].append({
            "date": row["date"],
            "amount_per_share": gross_per_share,
        })

        for key in lots:
            lot_symbol, lot_purchase_date = key.split("|")
            if lot_symbol == symbol:
                purchase_date = datetime.strptime(lot_purchase_date, "%Y-%m-%d")
                if purchase_date <= dividend_date:
                    lots[key]["total_gross"] += gross_per_share
                    lots[key]["total_net"] += net_per_share

    for symbol in payments_by_symbol:
        payments_by_symbol[symbol].sort(key=lambda x: x["date"])

    return {
        "totals": {k: v["total_gross"] for k, v in lots.items()},
        "totals_net": {k: v["total_net"] for k, v in lots.items()},
        "payments": dict(payments_by_symbol),
    }


