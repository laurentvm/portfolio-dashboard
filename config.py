"""
Configuration module for Portfolio Visualizer

Loads configuration from environment variables with sensible defaults.
Supports both local development (.env files) and cloud deployment (env vars).
"""

import os
from pathlib import Path
from typing import Dict


def _load_dotenv():
    """Load .env file before class attributes are evaluated."""
    env_file = Path(__file__).parent / ".env"
    if env_file.exists():
        try:
            from dotenv import load_dotenv
            load_dotenv(env_file)
        except ImportError:
            pass


_load_dotenv()


class Config:
    """Application configuration with environment-based overrides."""

    # Base directory (where this config.py is located)
    BASE_DIR = Path(__file__).parent

    # Environment
    ENV = os.getenv("ENVIRONMENT", "development")  # development or production

    # Flask settings
    DEBUG = os.getenv("DEBUG", "false").lower() == "true"
    PORT = int(os.getenv("PORT", "5000"))
    SECRET_KEY = os.getenv("FLASK_SECRET_KEY", os.urandom(24).hex())

    # File paths
    DATA_DIR = BASE_DIR / "data"
    PORTFOLIO_FILE = Path(os.getenv("PORTFOLIO_FILE", str(DATA_DIR / "portfolio.json")))
    DIVIDEND_CACHE_FILE = Path(os.getenv("DIVIDEND_CACHE_FILE", str(DATA_DIR / "dividend_transactions.csv")))
    MARKET_CACHE_FILE = Path(os.getenv("MARKET_CACHE_FILE", str(DATA_DIR / "market_cache.json")))

    # API settings
    # SSL verification - set to false for corporate proxies that do MITM
    VERIFY_SSL = os.getenv("VERIFY_SSL", "false").lower() == "true"

    # Yahoo Finance headers
    YAHOO_USER_AGENT = os.getenv(
        "YAHOO_USER_AGENT",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )

    # Fallback FX rates (used when API call fails)
    FALLBACK_FX: Dict[str, float] = {
        "USD_EUR": float(os.getenv("FALLBACK_USD_EUR", "0.92")),
        "GBP_EUR": float(os.getenv("FALLBACK_GBP_EUR", "1.17")),
        "GBX_EUR": float(os.getenv("FALLBACK_GBX_EUR", str(1.17 / 100))),
    }

    # Logging
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

    # Cloud Run specific
    USE_CLOUD_LOGGING = os.getenv("USE_CLOUD_LOGGING", "false").lower() == "true"
    GOOGLE_CLOUD_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", None)

    # Google Sheets settings
    GOOGLE_SHEETS_DIVIDEND_ID = os.getenv("GOOGLE_SHEETS_DIVIDEND_ID", "")
    GOOGLE_SHEETS_COUPON_ID = os.getenv("GOOGLE_SHEETS_COUPON_ID", GOOGLE_SHEETS_DIVIDEND_ID)
    COUPON_CACHE_FILE = Path(os.getenv("COUPON_CACHE_FILE", str(DATA_DIR / "coupon_transactions.csv")))

    @classmethod
    def is_production(cls) -> bool:
        """Check if running in production environment."""
        return cls.ENV == "production"

    @classmethod
    def is_development(cls) -> bool:
        """Check if running in development environment."""
        return cls.ENV == "development"

    @classmethod
    def get_yahoo_headers(cls) -> Dict[str, str]:
        """Get headers for Yahoo Finance API requests."""
        return {"User-Agent": cls.YAHOO_USER_AGENT}


