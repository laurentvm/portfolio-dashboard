"""
Data models and validation for Portfolio Visualizer
"""

import json
import logging
from pathlib import Path

from config import Config

logger = logging.getLogger(__name__)


# Required fields for portfolio entries
REQUIRED_PORTFOLIO_FIELDS = {
    "symbol",
    "name",
    "quantity",
    "currency",
    "purchase_date",
    "purchase_price",
}


def _validate_portfolio(data: list[dict]) -> list[dict]:
    """Validate portfolio entries have all required fields."""
    for idx, entry in enumerate(data):
        missing = REQUIRED_PORTFOLIO_FIELDS - entry.keys()
        if missing:
            logger.error("Portfolio entry %d (%s) missing fields: %s",
                       idx, entry.get('symbol', '?'), missing)
            raise ValueError(
                f"Portfolio entry {entry.get('symbol', '?')} missing fields: {missing}"
            )

    symbols = [e.get('symbol') for e in data]
    logger.info("Portfolio validated successfully. Symbols: %s", symbols[:10])
    return data


def load_portfolio(path: Path) -> list[dict]:
    """Load portfolio holdings from Google Sheets or JSON file with validation.

    Tries Google Sheets (tab 'stock_transactions') first if configured,
    falls back to local JSON file.
    """
    # Try Google Sheets first
    if Config.GOOGLE_SHEETS_DIVIDEND_ID:
        from sheets_manager import load_portfolio_from_sheets
        data = load_portfolio_from_sheets(Config.GOOGLE_SHEETS_DIVIDEND_ID)
        if data:
            logger.info("Portfolio loaded from Google Sheets (%d entries)", len(data))
            return _validate_portfolio(data)
        logger.warning("Google Sheets portfolio load failed, falling back to JSON file")

    # Fall back to JSON file
    logger.info("Loading portfolio from: %s", path)

    if not path.exists():
        logger.error("Portfolio file not found: %s", path)
        raise FileNotFoundError(f"Portfolio file not found: {path}")

    try:
        with path.open(encoding="utf-8") as fh:
            data = json.load(fh)

        logger.info("Portfolio file loaded, contains %d entries", len(data))
        return _validate_portfolio(data)

    except json.JSONDecodeError as exc:
        logger.error("Failed to parse portfolio JSON: %s", exc, exc_info=True)
        raise
    except Exception as exc:
        logger.error("Failed to load portfolio: %s", exc, exc_info=True)
        raise
