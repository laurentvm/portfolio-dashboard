"""
Portfolio Web Visualizer - Flask backend serving live portfolio data
"""

from flask import Flask, jsonify, render_template, request, redirect, url_for, session
import json
import requests
import threading
import time
import logging
import urllib3
from pathlib import Path
from datetime import datetime, timedelta, timezone

from config import Config
from models import load_portfolio
import yahoo_api
import cache_manager
import logging_config
from response_models import (
    DividendResponseSchema,
    DividendGrowthResponseSchema,
    PortfolioResponseSchema,
    HistoryResponseSchema,
    PerformanceResponseSchema,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# Setup structured logging BEFORE importing auth (auth uses logger at module level)
logger = logging_config.setup_logging()

# Import auth AFTER logging is configured
from auth import require_auth, is_auth_enabled, check_auth, login_user, logout_user

app = Flask(__name__)
app.secret_key = Config.SECRET_KEY  # Required for Flask sessions


# Add request ID tracking
@app.before_request
def before_request():
    """Add request ID to logging context before each request."""
    request_id = logging_config.get_request_id()
    logging_config.set_request_id(request_id)


@app.after_request
def after_request(response):
    """Clear request ID from logging context after each request."""
    logging_config.clear_request_id()
    return response

# ---------------------------------------------------------------------------
# Portfolio – loaded from portfolio.json (edit that file to change holdings)
# ---------------------------------------------------------------------------
_PORTFOLIO_FILE = Config.PORTFOLIO_FILE
_DIVIDEND_CACHE_FILE = Config.DIVIDEND_CACHE_FILE
_MARKET_CACHE_FILE = Config.MARKET_CACHE_FILE

PORTFOLIO: list[dict] = load_portfolio(_PORTFOLIO_FILE)
_portfolio_lock = threading.Lock()
_portfolio_mtime: float | None = (
    _PORTFOLIO_FILE.stat().st_mtime if _PORTFOLIO_FILE.exists() else None
)
_portfolio_sync_lock = threading.Lock()
_portfolio_sync_in_progress = False

# ---------------------------------------------------------------------------
# Price / exchange-rate cache (refreshed in background)
# ---------------------------------------------------------------------------
_cache_lock = threading.Lock()
_price_cache: dict = {}  # symbol -> {price, change_pct, market_state, fetched_at}
_fx_cache: dict = {}  # "USD_EUR" -> rate (current rates)
_historical_fx_cache: dict = {}  # "USD_EUR_2020-03-15" -> rate (historical rates by date)
_last_full_refresh: float = 0.0  # epoch seconds

# History cache — year-end prices per symbol (fetched once in background)
_history_lock = threading.Lock()
_history_cache: dict = {}  # symbol -> {year(int) -> close_price(float)}
_history_fetched: bool = False

# Dividend cache — total dividends per share since purchase date (fetched once)
_dividend_lock = threading.Lock()
_dividend_cache: dict = {}  # "symbol|purchase_date" -> gross dividends per share (native ccy)
_dividend_cache_net: dict = {}  # "symbol|purchase_date" -> net dividends per share (after all taxes/fees)
# Dividend detail cache — individual payments per symbol (fetched alongside totals)
_div_detail_cache: dict = (
    {}
)  # symbol -> [{date, amount_per_share}]  (native ccy, sorted asc)
_dividend_cache_loaded = False

# YTD monthly price cache (current year, one entry per symbol per month)
_ytd_lock = threading.Lock()
_ytd_cache: dict = {}  # symbol -> {(year, month): close_price}
_ytd_fetched: bool = False

# Realized gains from SELL transactions (FIFO, computed once at startup)
_realized_lock = threading.Lock()
_realized_gains: list[dict] = []  # list of realized-gain dicts per sell event
_realized_gains_loaded: bool = False

# Fallback FX rates from config (used when API calls fail)
FALLBACK_FX = Config.FALLBACK_FX


def _get_fx(from_ccy: str, to_ccy: str = "EUR") -> float:
    if from_ccy == to_ccy:
        return 1.0
    key = f"{from_ccy}_{to_ccy}"
    with _cache_lock:
        if key in _fx_cache:
            return _fx_cache[key]
    # GBX (pence) = GBP / 100 — fetch the GBP rate then scale
    if from_ccy == "GBX":
        gbp_rate = _get_fx("GBP", to_ccy)
        rate = gbp_rate / 100
    else:
        quote = yahoo_api.get_quote(f"{from_ccy}{to_ccy}=X")
        rate = quote["price"] if quote else FALLBACK_FX.get(key, 1.0)
    with _cache_lock:
        _fx_cache[key] = rate
    return rate


def _get_historical_fx(from_ccy: str, purchase_date: str, fx_rate_override: float | None = None, to_ccy: str = "EUR") -> float:
    """Get historical FX rate for a specific date, with caching.

    Args:
        from_ccy: Source currency (e.g., "USD")
        purchase_date: Date in YYYY-MM-DD format
        fx_rate_override: If provided from portfolio.json, use this instead of fetching
        to_ccy: Target currency (default "EUR")

    Returns:
        Historical FX rate for the given date
    """
    if from_ccy == to_ccy:
        return 1.0

    # If FX rate provided in portfolio, use it
    if fx_rate_override is not None:
        return fx_rate_override

    # Check cache first
    cache_key = f"{from_ccy}_{to_ccy}_{purchase_date}"
    with _cache_lock:
        if cache_key in _historical_fx_cache:
            return _historical_fx_cache[cache_key]

    # GBX (pence) = GBP / 100
    if from_ccy == "GBX":
        gbp_rate = _get_historical_fx("GBP", purchase_date, None, to_ccy)
        rate = gbp_rate / 100
    else:
        # Fetch from Yahoo Finance
        rate = yahoo_api.fetch_historical_fx_rate(from_ccy, to_ccy, purchase_date)
        if rate is None:
            # Fallback: use current rate if historical fetch fails
            logger.warning(
                "Could not fetch historical %s/%s rate for %s, using current rate as fallback",
                from_ccy, to_ccy, purchase_date
            )
            rate = _get_fx(from_ccy, to_ccy)

    # Cache it
    with _cache_lock:
        _historical_fx_cache[cache_key] = rate

    return rate


def _portfolio_snapshot() -> list[dict]:
    """Return a shallow copy of the current in-memory portfolio."""
    return [dict(entry) for entry in PORTFOLIO]


def _sync_portfolio_dependencies():
    """Refresh derived caches after portfolio.json changes."""
    global _portfolio_sync_in_progress
    try:
        refresh_prices()
        refresh_history()
        refresh_dividends()
        refresh_ytd_history()
        refresh_realized_gains()
    except Exception as exc:
        logger.error("Portfolio sync error: %s", exc)
    finally:
        with _portfolio_sync_lock:
            _portfolio_sync_in_progress = False


def _schedule_portfolio_sync():
    """Start a background sync after holdings change, if one isn't already running."""
    global _portfolio_sync_in_progress
    with _portfolio_sync_lock:
        if _portfolio_sync_in_progress:
            return
        _portfolio_sync_in_progress = True
    threading.Thread(target=_sync_portfolio_dependencies, daemon=True).start()


def get_portfolio() -> list[dict]:
    """Return the latest holdings, reloading portfolio.json if it changed."""
    global PORTFOLIO, _portfolio_mtime

    try:
        current_mtime = _PORTFOLIO_FILE.stat().st_mtime
    except OSError as exc:
        logger.warning("Could not stat %s: %s", _PORTFOLIO_FILE, exc)
        with _portfolio_lock:
            return _portfolio_snapshot()

    changed = False
    with _portfolio_lock:
        if _portfolio_mtime is None or current_mtime > _portfolio_mtime:
            updated = load_portfolio()
            changed = updated != PORTFOLIO
            PORTFOLIO = updated
            _portfolio_mtime = current_mtime
            if changed:
                logger.info(
                    "Reloaded portfolio from %s (%d holdings).",
                    _PORTFOLIO_FILE,
                    len(PORTFOLIO),
                )
        snapshot = _portfolio_snapshot()

    if changed:
        _schedule_portfolio_sync()

    return snapshot


def _load_market_cache() -> bool:
    """Load the last saved quote and FX snapshot from disk."""
    global _last_full_refresh
    success, last_refresh = cache_manager.load_market_cache(
        _MARKET_CACHE_FILE, _price_cache, _fx_cache, _cache_lock
    )
    if success:
        _last_full_refresh = last_refresh
    return success


def _save_market_cache():
    """Persist the latest quote and FX snapshot for fast startup."""
    cache_manager.save_market_cache(
        _MARKET_CACHE_FILE, _price_cache, _fx_cache, _last_full_refresh, _cache_lock
    )


def refresh_prices(symbols: list[str] | None = None):
    """Fetch live prices for all (or specified) symbols and update cache."""
    global _last_full_refresh
    portfolio = get_portfolio()
    targets = symbols or list({s["symbol"] for s in portfolio})
    # Also refresh FX rates (fetch GBP before GBX so the GBX shortcut can reuse it)
    currencies = sorted(
        {s["currency"] for s in portfolio if s["currency"] != "EUR"},
        key=lambda c: (1 if c == "GBX" else 0),  # GBP before GBX
    )
    for ccy in currencies:
        rate = _get_fx(ccy)
        with _cache_lock:
            _fx_cache[f"{ccy}_EUR"] = rate

    for sym in targets:
        data = yahoo_api.get_quote(sym)
        if data:
            with _cache_lock:
                _price_cache[sym] = data
            logger.info("Updated %s -> %.4f", sym, data["price"])

    if not symbols:
        _last_full_refresh = time.time()

    _save_market_cache()


def _background_refresher(interval_seconds: int = 60):
    """Daemon thread: refresh prices every `interval_seconds`."""
    while True:
        try:
            refresh_prices()
        except Exception as exc:
            logger.error("Background refresh error: %s", exc)
        time.sleep(interval_seconds)


# ---------------------------------------------------------------------------
# Build enriched portfolio rows from cache
# Lots with the same symbol are merged into a single row.
# Cost basis uses weighted-average purchase price across all lots.
# Dividends are summed per lot (each lot has its own since-date).
# ---------------------------------------------------------------------------
def build_portfolio_rows() -> list[dict]:
    rows = []
    portfolio = get_portfolio()
    with _cache_lock:
        prices = dict(_price_cache)
        fx = dict(_fx_cache)
    with _history_lock:
        history = dict(_history_cache)
    with _dividend_lock:
        dividends_gross = dict(_dividend_cache)
        dividends_net = dict(_dividend_cache_net)
    with _realized_lock:
        realized_snapshot = list(_realized_gains)

    current_year = datetime.utcnow().year
    prev_year = current_year - 1

    # Aggregate realized gains per symbol (native currency)
    realized_native_by_sym: dict[str, float] = {}
    for rg in realized_snapshot:
        sym = rg["symbol"]
        realized_native_by_sym[sym] = (
            realized_native_by_sym.get(sym, 0.0) + rg["realized_gain_native"]
        )

    # Group lots by symbol preserving order of first appearance
    grouped: dict[str, list[dict]] = {}
    for stock in portfolio:
        grouped.setdefault(stock["symbol"], []).append(stock)

    for sym, lots in grouped.items():
        live = prices.get(sym)
        ccy = lots[0]["currency"]

        # Get CURRENT FX rate for current value calculation
        current_fx_rate = (
            fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))
            if ccy != "EUR"
            else 1.0
        )

        live_price = live["price"] if live else None
        change_pct = live["change_pct"] if live else None
        market_state = live["market_state"] if live else "UNKNOWN"
        week_52_high = live.get("week_52_high") if live else None
        week_52_low = live.get("week_52_low") if live else None
        pct_from_high = live.get("pct_from_high") if live else None
        pct_from_low = live.get("pct_from_low") if live else None

        # Sector (optional field in portfolio.json, defaults to "Other")
        sector = lots[0].get("sector", "Other")

        # --- Aggregate lots with HISTORICAL FX rates for cost basis ---
        total_qty = sum(lot["quantity"] for lot in lots)
        if total_qty <= 0:
            # Fully closed position — skip from portfolio rows; realized gains
            # are still captured in the summary via _realized_gains.
            continue
        total_cost_native = sum(lot["quantity"] * lot["purchase_price"] for lot in lots)
        wavg_buy_price = total_cost_native / total_qty

        # Calculate cost basis using historical FX rate for each lot
        cost_basis_eur = 0.0
        weighted_historical_fx = 0.0  # For calculating average purchase price in EUR
        for lot in lots:
            purchase_date = lot["purchase_date"]
            fx_override = lot.get("fx_rate_at_purchase")  # Optional field from portfolio.json
            historical_fx = _get_historical_fx(ccy, purchase_date, fx_override)
            lot_cost_eur = lot["quantity"] * lot["purchase_price"] * historical_fx
            cost_basis_eur += lot_cost_eur
            weighted_historical_fx += lot["quantity"] * lot["purchase_price"] * historical_fx

        cost_basis_eur = round(cost_basis_eur, 2)
        # Weighted average of historical FX rates
        wavg_historical_fx = weighted_historical_fx / total_cost_native if total_cost_native > 0 else current_fx_rate

        sorted_dates = sorted(lot["purchase_date"] for lot in lots)
        earliest_date = sorted_dates[0]
        latest_date = sorted_dates[-1]
        n_lots = len(lots)

        current_value_native = round(live_price * total_qty, 2) if live_price else None
        current_value_eur = (
            round(current_value_native * current_fx_rate, 2)
            if current_value_native is not None
            else None
        )

        total_gain_eur = (
            round(current_value_eur - cost_basis_eur, 2)
            if current_value_eur is not None
            else None
        )

        # --- Break down gain into stock performance vs FX impact ---
        # Stock component: How much the stock price changed in its native currency,
        #                  converted to EUR at the historical rate
        # FX component: Impact of exchange rate changes on the current position
        stock_gain_eur = None
        fx_gain_eur = None
        if live_price is not None and ccy != "EUR":
            # Stock gain in native currency (per share): current price - avg purchase price
            stock_gain_native = live_price - wavg_buy_price
            # Convert to EUR at the weighted average historical rate
            stock_gain_eur = round(stock_gain_native * total_qty * wavg_historical_fx, 2)

            # FX impact: current price × change in FX rate × quantity
            fx_rate_change = current_fx_rate - wavg_historical_fx
            fx_gain_eur = round(live_price * total_qty * fx_rate_change, 2)

            # Verify: stock_gain_eur + fx_gain_eur should equal total_gain_eur (within rounding)
        elif live_price is not None and ccy == "EUR":
            # For EUR stocks, all gain is from stock performance
            stock_gain_eur = total_gain_eur
            fx_gain_eur = 0.0

        ytd_base_native = 0.0
        ytd_current_native = 0.0
        ytd_change_pct = None
        ytd_ready = live_price is not None
        if live_price is not None:
            for lot in lots:
                lot_qty = lot["quantity"]
                purchase_year = int(lot["purchase_date"][:4])
                if purchase_year <= prev_year:
                    base_price = history.get(sym, {}).get(prev_year)
                    if base_price is None:
                        ytd_ready = False
                        break
                else:
                    base_price = lot["purchase_price"]
                ytd_base_native += lot_qty * base_price
                ytd_current_native += lot_qty * live_price

            if ytd_ready and ytd_base_native > 0:
                ytd_change_pct = round(
                    (ytd_current_native - ytd_base_native) / ytd_base_native * 100,
                    2,
                )

        # gain_pct based on weighted-average cost
        gain_pct = (
            round((live_price - wavg_buy_price) / wavg_buy_price * 100, 2)
            if live_price and wavg_buy_price
            else None
        )

        # --- Dividends: sum contributions of each lot ---
        total_div_gross_native: float | None = 0.0
        total_div_net_native: float | None = 0.0
        for lot in lots:
            key = f"{sym}|{lot['purchase_date']}"
            div_gross_ps = dividends_gross.get(key)  # None means not yet fetched
            div_net_ps = dividends_net.get(key)
            if div_gross_ps is None or div_net_ps is None:
                total_div_gross_native = None  # mark as "loading"
                total_div_net_native = None
                break
            total_div_gross_native += div_gross_ps * lot["quantity"]
            total_div_net_native += div_net_ps * lot["quantity"]

        total_div_gross_eur = (
            round(total_div_gross_native * current_fx_rate, 2)
            if total_div_gross_native is not None
            else None
        )
        # Use actual net dividends (already includes all taxes and fees)
        total_div_eur = (
            round(total_div_net_native * current_fx_rate, 2)
            if total_div_net_native is not None
            else None
        )
        div_yield_pct = (
            round(total_div_eur / cost_basis_eur * 100, 2)
            if total_div_eur is not None and cost_basis_eur
            else None
        )
        total_return_with_div_pct = (
            round((total_gain_eur + total_div_eur) / cost_basis_eur * 100, 2)
            if total_gain_eur is not None
            and total_div_eur is not None
            and cost_basis_eur
            else gain_pct
        )

        # Calculate effective tax rate on dividends
        div_tax_rate_pct = (
            round((1 - total_div_eur / total_div_gross_eur) * 100, 1)
            if total_div_gross_eur is not None
            and total_div_eur is not None
            and total_div_gross_eur > 0
            else None
        )

        # --- Realized gain for this symbol (from SELL transactions, FIFO) ---
        realized_gain_native = realized_native_by_sym.get(sym, 0.0)
        realized_gain_eur = round(realized_gain_native * current_fx_rate, 2)

        # --- Lots detail for frontend tooltip ---
        lots_detail = [
            {
                "qty": lot["quantity"],
                "price": lot["purchase_price"],
                "date": lot["purchase_date"],
            }
            for lot in lots
        ]

        rows.append(
            {
                "symbol": sym,
                "name": lots[0]["name"],
                "quantity": total_qty,
                "currency": ccy,
                "sector": sector,
                "n_lots": n_lots,
                "lots": lots_detail,
                "purchase_date": (
                    earliest_date if n_lots == 1 else f"{earliest_date} … {latest_date}"
                ),
                "purchase_price": round(wavg_buy_price, 4),
                "purchase_price_eur": round(wavg_buy_price * wavg_historical_fx, 4),
                "live_price": live_price,
                "change_pct_today": change_pct,
                "ytd_change_pct": ytd_change_pct,
                "market_state": market_state,
                "week_52_high": week_52_high,
                "week_52_low": week_52_low,
                "pct_from_high": pct_from_high,
                "pct_from_low": pct_from_low,
                "fx_rate": round(current_fx_rate, 4),
                "current_value_native": current_value_native,
                "current_value_eur": current_value_eur,
                "cost_basis_eur": cost_basis_eur,
                "total_gain_eur": total_gain_eur,
                "stock_gain_eur": stock_gain_eur,
                "fx_gain_eur": fx_gain_eur,
                "gain_pct": gain_pct,
                "realized_gain_eur": realized_gain_eur,
                "total_div_gross_eur": total_div_gross_eur,
                "total_div_eur": total_div_eur,
                "div_tax_rate_pct": div_tax_rate_pct,
                "div_yield_pct": div_yield_pct,
                "total_return_with_div_pct": total_return_with_div_pct,
                "fetched_at": live["fetched_at"] if live else None,
            }
        )

    # Calculate allocation percentages
    total_portfolio_value = sum(r["current_value_eur"] for r in rows if r["current_value_eur"])
    for row in rows:
        if row["current_value_eur"] and total_portfolio_value > 0:
            row["allocation_pct"] = round((row["current_value_eur"] / total_portfolio_value) * 100, 2)
        else:
            row["allocation_pct"] = None

    return rows


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.route("/")
@require_auth
def index():
    return render_template("index.html")


@app.route("/login", methods=["GET", "POST"])
def login_page():
    """Login page and handler."""
    from flask import request as flask_request

    # If already logged in, redirect to home
    if is_auth_enabled() and 'logged_in' in session and session['logged_in']:
        return redirect(url_for('index'))

    error = None

    if flask_request.method == "POST":
        username = flask_request.form.get("username", "").strip()
        password = flask_request.form.get("password", "")

        if check_auth(username, password):
            login_user(username)
            # Redirect to originally requested page or home
            next_url = session.pop('next_url', None)
            return redirect(next_url or url_for('index'))
        else:
            logger.warning("Failed login attempt for user: %s", username)
            error = "Invalid username or password"

    return render_template("login.html", error=error)


@app.route("/logout")
def logout():
    """Logout handler."""
    logout_user()
    return redirect(url_for('login_page'))


@app.route("/api/portfolio")
@require_auth
def api_portfolio():
    rows = build_portfolio_rows()
    total_value_eur = sum(
        r["current_value_eur"] for r in rows if r["current_value_eur"] is not None
    )
    total_cost_eur = sum(r["cost_basis_eur"] for r in rows)
    total_gain_eur = total_value_eur - total_cost_eur
    total_gain_pct = (total_gain_eur / total_cost_eur * 100) if total_cost_eur else 0
    total_div_gross_eur = sum(
        r["total_div_gross_eur"] for r in rows if r["total_div_gross_eur"] is not None
    )
    total_div_eur = sum(
        r["total_div_eur"] for r in rows if r["total_div_eur"] is not None
    )
    div_yield_portfolio_pct = (
        round(total_div_eur / total_cost_eur * 100, 2) if total_cost_eur else 0
    )
    total_return_with_div_pct = (
        round((total_gain_eur + total_div_eur) / total_cost_eur * 100, 2)
        if total_cost_eur
        else 0
    )

    # Aggregate FX breakdown
    total_stock_gain_eur = sum(r["stock_gain_eur"] for r in rows if r["stock_gain_eur"] is not None)
    total_fx_gain_eur = sum(r["fx_gain_eur"] for r in rows if r["fx_gain_eur"] is not None)

    # Realized gains (from sold positions) — computed from ALL sell events, not just open rows,
    # because fully-closed positions have no row in `rows`.
    with _realized_lock:
        realized_all = list(_realized_gains)
    with _cache_lock:
        fx_for_realized = dict(_fx_cache)

    def _realized_to_eur(rg: dict) -> float:
        ccy = rg["currency"]
        if ccy == "EUR":
            return rg["realized_gain_native"]
        rate = fx_for_realized.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))
        return rg["realized_gain_native"] * rate

    total_realized_gain_eur = round(sum(_realized_to_eur(rg) for rg in realized_all), 2)
    # Effective gain = unrealized (open positions) + realized (closed positions) + dividends
    total_effective_gain_eur = round(total_gain_eur + total_realized_gain_eur + total_div_eur, 2)

    # Sector allocation
    sector_allocation = {}
    for row in rows:
        if row["current_value_eur"]:
            sector = row["sector"]
            sector_allocation[sector] = sector_allocation.get(sector, 0) + row["current_value_eur"]

    # Find largest position (concentration risk)
    largest_position = max(rows, key=lambda r: r["current_value_eur"] if r["current_value_eur"] else 0)
    largest_position_pct = largest_position.get("allocation_pct") or 0 if largest_position else 0

    with _cache_lock:
        fx_snapshot = dict(_fx_cache)

    response_data = {
        "rows": rows,
        "summary": {
            "total_value_eur": round(total_value_eur, 2),
            "total_cost_eur": round(total_cost_eur, 2),
            "total_gain_eur": round(total_gain_eur, 2),
            "total_gain_pct": round(total_gain_pct, 2),
            "total_stock_gain_eur": round(total_stock_gain_eur, 2),
            "total_fx_gain_eur": round(total_fx_gain_eur, 2),
            "total_realized_gain_eur": round(total_realized_gain_eur, 2),
            "total_effective_gain_eur": total_effective_gain_eur,
            "position_count": len(rows),
            "total_div_gross_eur": round(total_div_gross_eur, 2),
            "total_div_eur": round(total_div_eur, 2),
            "div_yield_portfolio_pct": round(div_yield_portfolio_pct, 2) if div_yield_portfolio_pct is not None else None,
            "total_return_with_div_pct": round(total_return_with_div_pct, 2) if total_return_with_div_pct is not None else None,
            "sector_allocation": {k: round(v, 2) for k, v in sector_allocation.items()},
            "largest_position_pct": round(largest_position_pct, 2) if largest_position_pct is not None else 0,
            "last_refresh": (
                datetime.utcfromtimestamp(_last_full_refresh).isoformat() + "Z"
                if _last_full_refresh
                else None
            ),
            "fx_rates": fx_snapshot,
        },
    }
    validated = PortfolioResponseSchema(**response_data)
    return jsonify(validated.model_dump())


@app.route("/api/holdings")
@require_auth
def api_holdings():
    """Return the raw portfolio holdings from portfolio.json.

    Other applications can consume this endpoint to share the same
    source of truth without reading the file directly.
    """
    return jsonify({"holdings": get_portfolio(), "source": str(_PORTFOLIO_FILE)})


@app.route("/api/realized-gains")
@require_auth
def api_realized_gains():
    """Return per-sell-event realized gains with EUR conversion."""
    with _realized_lock:
        realized_all = list(_realized_gains)
        loaded = _realized_gains_loaded
    with _cache_lock:
        fx = dict(_fx_cache)

    def to_eur(rg: dict) -> float:
        ccy = rg["currency"]
        if ccy == "EUR":
            return rg["realized_gain_native"]
        rate = fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))
        return rg["realized_gain_native"] * rate

    rows = []
    for rg in realized_all:
        gain_eur = round(to_eur(rg), 2)
        rows.append({
            "symbol": rg["symbol"],
            "name": rg["name"],
            "currency": rg["currency"],
            "sell_date": rg["sell_date"],
            "sell_price": rg["sell_price"],
            "sell_qty": rg["sell_qty"],
            "cost_price": rg["cost_price"],
            "realized_gain_native": rg["realized_gain_native"],
            "realized_gain_eur": gain_eur,
        })

    total_eur = round(sum(r["realized_gain_eur"] for r in rows), 2)
    return jsonify({
        "ready": loaded,
        "rows": rows,
        "total_realized_gain_eur": total_eur,
    })


@app.route("/api/refresh", methods=["POST"])
@require_auth
def api_refresh():
    """Trigger an immediate price refresh."""
    symbols = request.json.get("symbols") if request.is_json else None
    refresh_prices(symbols)
    return jsonify(
        {"status": "ok", "refreshed_at": datetime.utcnow().isoformat() + "Z"}
    )


def refresh_ytd_history():
    """Fetch current-year monthly prices for portfolio symbols missing from cache."""
    global _ytd_fetched
    portfolio = get_portfolio()
    logger.info("Fetching YTD monthly prices…")
    unique_symbols = {stock["symbol"] for stock in portfolio}
    for sym in unique_symbols:
        with _ytd_lock:
            if sym in _ytd_cache:
                continue
        prices = yahoo_api.fetch_ytd_prices(sym)
        if prices:
            with _ytd_lock:
                _ytd_cache[sym] = prices
    _ytd_fetched = True
    logger.info("YTD prices ready for %d symbols.", len(_ytd_cache))


def refresh_history():
    """Fetch year-end historical prices for portfolio symbols missing from cache."""
    global _history_fetched
    portfolio = get_portfolio()
    logger.info("Fetching historical year-end prices…")
    unique_symbols = {stock["symbol"] for stock in portfolio}
    for sym in unique_symbols:
        with _history_lock:
            if sym in _history_cache:
                continue
        prices = yahoo_api.fetch_year_end_prices(sym)
        if prices:
            with _history_lock:
                _history_cache[sym] = prices
    _history_fetched = True
    logger.info("Historical prices ready for %d symbols.", len(_history_cache))


# ---------------------------------------------------------------------------
# Dividend data
# ---------------------------------------------------------------------------
def _load_dividend_cache():
    """Load dividend data from Google Sheets or local CSV."""
    cache_manager.load_dividend_cache(
        _DIVIDEND_CACHE_FILE, _dividend_cache, _div_detail_cache, _dividend_lock,
        dividend_cache_net=_dividend_cache_net,
        sheets_id=Config.GOOGLE_SHEETS_DIVIDEND_ID,
    )


def refresh_dividends():
    """Load dividend data from file (runs once at startup).

    Dividends are manually maintained in dividend_cache.json.
    No API calls are made - user updates the file when dividends are received.
    """
    global _dividend_cache_loaded
    if _dividend_cache_loaded:
        return

    _load_dividend_cache()
    _dividend_cache_loaded = True
    logger.info("Dividend data ready (%d lots loaded).", len(_dividend_cache))


def refresh_realized_gains():
    """Compute realized gains from SELL rows in stock_transactions (runs once at startup)."""
    global _realized_gains, _realized_gains_loaded
    with _realized_lock:
        if _realized_gains_loaded:
            return

    if not Config.GOOGLE_SHEETS_DIVIDEND_ID:
        logger.info("Realized gains: Google Sheets not configured, skipping.")
        with _realized_lock:
            _realized_gains_loaded = True
        return

    try:
        from sheets_manager import load_realized_gains_from_sheets
        gains = load_realized_gains_from_sheets(Config.GOOGLE_SHEETS_DIVIDEND_ID)
        with _realized_lock:
            _realized_gains = gains or []
            _realized_gains_loaded = True
        logger.info("Realized gains loaded: %d sell events.", len(_realized_gains))
    except Exception as exc:
        logger.error("Failed to load realized gains: %s", exc)
        with _realized_lock:
            _realized_gains_loaded = True


@app.route("/api/dividends")
@require_auth
def api_dividends():
    """Return per-payment dividend records from Google Sheets or CSV fallback.

    Each row includes: symbol, name, date, quantity, currency,
    gross, net, foreign_tax, belgian_tax, broker_fee, and tax rates.
    """
    import csv
    from pathlib import Path
    from sheets_manager import load_dividend_transactions_from_sheets

    portfolio = get_portfolio()
    with _cache_lock:
        fx = dict(_fx_cache)

    # Build name lookup from portfolio
    sym_to_name = {stock["symbol"]: stock["name"] for stock in portfolio}

    def fx_rate_for(ccy: str) -> float:
        if ccy == "EUR":
            return 1.0
        return fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))

    rows = []
    data_source = "none"
    transactions_list = None

    # Try Google Sheets first
    if Config.GOOGLE_SHEETS_DIVIDEND_ID:
        transactions_list = load_dividend_transactions_from_sheets(Config.GOOGLE_SHEETS_DIVIDEND_ID)
        if transactions_list:
            data_source = "sheets"
        else:
            logger.warning("Google Sheets load failed, falling back to CSV")

    # Fallback to CSV
    if not transactions_list:
        transactions_file = Config.DIVIDEND_CACHE_FILE
        if transactions_file.exists():
            logger.info("Loading dividend transactions from CSV file")
            data_source = "csv"
            with transactions_file.open(encoding="utf-8") as f:
                reader = csv.DictReader(f)
                transactions_list = list(reader)
        else:
            logger.error("No dividend data source available (Sheets not configured, CSV not found)")

    if transactions_list:
        for txn in transactions_list:
            sym = txn["symbol"]
            ccy = txn["currency"]
            rate = fx_rate_for(ccy)

            total_gross = float(txn["total_gross"])
            total_net = float(txn["total_net"])
            foreign_tax = float(txn["foreign_tax"])
            belgian_tax = float(txn["belgian_tax"])
            broker_fee = float(txn["broker_fee"])

            rows.append({
                "date": txn["date"],
                "symbol": sym,
                "name": sym_to_name.get(sym, sym),
                "currency": ccy,
                "quantity": float(txn["quantity"]),
                "gross_per_share": float(txn["gross_per_share"]),
                "net_per_share": float(txn["net_per_share"]),
                "total_gross_native": total_gross,
                "total_net_native": total_net,
                "foreign_tax_native": foreign_tax,
                "belgian_tax_native": belgian_tax,
                "broker_fee_native": broker_fee,
                "total_gross_eur": round(total_gross * rate, 2),
                "total_net_eur": round(total_net * rate, 2),
                "foreign_tax_eur": round(foreign_tax * rate, 2),
                "belgian_tax_eur": round(belgian_tax * rate, 2),
                "broker_fee_eur": round(broker_fee * rate, 2),
                "foreign_tax_rate": float(txn["foreign_tax_rate"]),
                "belgian_tax_rate": float(txn["belgian_tax_rate"]),
                "effective_rate": float(txn["effective_rate"]),
            })

    logger.info(f"Loaded {len(rows)} dividend transactions from {data_source}")

    rows.sort(key=lambda x: x["date"], reverse=True)
    total_gross_eur = round(sum(r["total_gross_eur"] for r in rows), 2)
    total_net_eur = round(sum(r["total_net_eur"] for r in rows), 2)
    total_foreign_tax_eur = round(sum(r["foreign_tax_eur"] for r in rows), 2)
    total_belgian_tax_eur = round(sum(r["belgian_tax_eur"] for r in rows), 2)
    total_broker_fee_eur = round(sum(r["broker_fee_eur"] for r in rows), 2)

    response_data = {
        "rows": rows,
        "total_gross_eur": total_gross_eur,
        "total_net_eur": total_net_eur,
        "total_foreign_tax_eur": total_foreign_tax_eur,
        "total_belgian_tax_eur": total_belgian_tax_eur,
        "total_broker_fee_eur": total_broker_fee_eur,
        "total_taxes_and_fees_eur": total_foreign_tax_eur + total_belgian_tax_eur + total_broker_fee_eur,
        "ready": len(rows) > 0,  # True if we loaded data from any source
    }
    validated = DividendResponseSchema(**response_data)
    return jsonify(validated.model_dump())


@app.route("/api/dividend-growth")
@require_auth
def api_dividend_growth():
    """Annual dividend totals per stock to show dividend growth trends.

    Returns:
        dict: {
            "by_symbol": {
                "AAPL": {
                    "years": [2020, 2021, 2022, ...],
                    "gross_eur": [60.5, 63.2, 66.0, ...],
                    "net_eur": [50.2, 52.8, 55.1, ...],
                    "yoy_growth_pct": [None, 5.2, 4.4, ...]
                },
                ...
            }
        }
    """
    import csv
    from pathlib import Path
    from collections import defaultdict
    from sheets_manager import load_dividend_transactions_from_sheets

    portfolio = get_portfolio()
    with _cache_lock:
        fx = dict(_fx_cache)

    def fx_rate_for(ccy: str) -> float:
        if ccy == "EUR":
            return 1.0
        return fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))

    transactions_list = []
    data_source = "none"

    # Try Google Sheets first
    if Config.GOOGLE_SHEETS_DIVIDEND_ID:
        transactions_list = load_dividend_transactions_from_sheets(Config.GOOGLE_SHEETS_DIVIDEND_ID)
        if transactions_list:
            data_source = "sheets"
        else:
            logger.warning("Google Sheets load failed for dividend-growth, falling back to CSV")

    # Fallback to CSV
    if not transactions_list:
        transactions_file = Config.DIVIDEND_CACHE_FILE

        if transactions_file.exists():
            logger.info("Loading dividend transactions from CSV file for dividend-growth")
            data_source = "csv"

            with transactions_file.open(encoding="utf-8") as f:
                reader = csv.DictReader(f)
                transactions_list = list(reader)
        else:
            logger.error("No dividend data source available for dividend-growth")
            return jsonify({"by_symbol": {}, "ready": False})

    logger.info(f"Processing {len(transactions_list)} dividend transactions from {data_source} for dividend-growth")

    # Aggregate by symbol and year
    by_symbol_year = defaultdict(lambda: {"gross": 0, "net": 0})

    for txn in transactions_list:
        sym = txn["symbol"]
        year = int(txn["date"][:4])
        ccy = txn["currency"]
        rate = fx_rate_for(ccy)

        gross_eur = float(txn["total_gross"]) * rate
        net_eur = float(txn["total_net"]) * rate

        key = (sym, year)
        by_symbol_year[key]["gross"] += gross_eur
        by_symbol_year[key]["net"] += net_eur

    # Group by symbol and calculate YoY growth
    by_symbol = {}
    symbols_years = defaultdict(set)
    for (sym, year), amounts in by_symbol_year.items():
        symbols_years[sym].add(year)

    for sym in symbols_years:
        years = sorted(symbols_years[sym])
        gross_amounts = [round(by_symbol_year[(sym, y)]["gross"], 2) for y in years]
        net_amounts = [round(by_symbol_year[(sym, y)]["net"], 2) for y in years]

        # Calculate YoY growth on net amounts
        yoy_growth = [None]  # First year has no prior year
        for i in range(1, len(net_amounts)):
            if net_amounts[i-1] > 0:
                growth_pct = round(((net_amounts[i] - net_amounts[i-1]) / net_amounts[i-1]) * 100, 2)
                yoy_growth.append(growth_pct)
            else:
                yoy_growth.append(None)

        by_symbol[sym] = {
            "years": years,
            "gross_eur": gross_amounts,
            "net_eur": net_amounts,
            "yoy_growth_pct": yoy_growth,
        }

    # ── Coupon aggregation ──────────────────────────────────────────────
    from sheets_manager import load_coupon_transactions_from_sheets

    coupon_list = []
    if Config.GOOGLE_SHEETS_COUPON_ID:
        coupon_list = load_coupon_transactions_from_sheets(Config.GOOGLE_SHEETS_COUPON_ID) or []
        if not coupon_list:
            logger.warning("Google Sheets load failed for coupons, trying local CSV fallback")

    if not coupon_list and Config.COUPON_CACHE_FILE.exists():
        with Config.COUPON_CACHE_FILE.open(encoding="utf-8") as f:
            coupon_list = list(csv.DictReader(f))

    coupon_totals_by_year: dict[int, float] = defaultdict(float)
    for row in coupon_list:
        year = int(str(row["date"])[:4])
        ccy = str(row["currency"])
        net_eur = float(row["total_net"]) * fx_rate_for(ccy)
        coupon_totals_by_year[year] += net_eur

    coupon_totals = {yr: round(total, 2) for yr, total in coupon_totals_by_year.items()}

    response_data = {"by_symbol": by_symbol, "coupon_totals": coupon_totals, "ready": True}
    validated = DividendGrowthResponseSchema(**response_data)
    return jsonify(validated.model_dump())


@app.route("/api/dividend-summary")
@require_auth
def api_dividend_summary():
    """Portfolio-wide dividend summary by year.

    Returns:
        dict: {
            "by_year": {
                "2020": {"gross_eur": 1234.56, "net_eur": 890.12, ...},
                ...
            },
            "by_country": {
                "US": {"gross_eur": 5000, "net_eur": 2800, "transactions": 100},
                ...
            },
            "totals": {
                "gross_eur": 10000,
                "net_eur": 7000,
                "foreign_tax_eur": 800,
                "belgian_tax_eur": 1900,
                "broker_fee_eur": 300
            }
        }
    """
    import csv
    from pathlib import Path
    from collections import defaultdict

    with _cache_lock:
        fx = dict(_fx_cache)

    def fx_rate_for(ccy: str) -> float:
        if ccy == "EUR":
            return 1.0
        return fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))

    # Load dividend transactions from CSV
    transactions_file = Config.DIVIDEND_CACHE_FILE

    if not transactions_file.exists():
        return jsonify({"by_year": {}, "by_country": {}, "totals": {}, "ready": False})

    by_year = defaultdict(lambda: {"gross": 0, "net": 0, "foreign_tax": 0, "belgian_tax": 0, "broker_fee": 0, "count": 0})
    by_country = defaultdict(lambda: {"gross": 0, "net": 0, "foreign_tax": 0, "belgian_tax": 0, "broker_fee": 0, "count": 0})
    totals = {"gross": 0, "net": 0, "foreign_tax": 0, "belgian_tax": 0, "broker_fee": 0, "count": 0}

    with transactions_file.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for txn in reader:
            year = int(txn["date"][:4])
            country = txn["country"]
            ccy = txn["currency"]
            rate = fx_rate_for(ccy)

            gross_eur = float(txn["total_gross"]) * rate
            net_eur = float(txn["total_net"]) * rate
            foreign_tax_eur = float(txn["foreign_tax"]) * rate
            belgian_tax_eur = float(txn["belgian_tax"]) * rate
            broker_fee_eur = float(txn["broker_fee"]) * rate

            # By year
            by_year[year]["gross"] += gross_eur
            by_year[year]["net"] += net_eur
            by_year[year]["foreign_tax"] += foreign_tax_eur
            by_year[year]["belgian_tax"] += belgian_tax_eur
            by_year[year]["broker_fee"] += broker_fee_eur
            by_year[year]["count"] += 1

            # By country
            by_country[country]["gross"] += gross_eur
            by_country[country]["net"] += net_eur
            by_country[country]["foreign_tax"] += foreign_tax_eur
            by_country[country]["belgian_tax"] += belgian_tax_eur
            by_country[country]["broker_fee"] += broker_fee_eur
            by_country[country]["count"] += 1

            # Totals
            totals["gross"] += gross_eur
            totals["net"] += net_eur
            totals["foreign_tax"] += foreign_tax_eur
            totals["belgian_tax"] += belgian_tax_eur
            totals["broker_fee"] += broker_fee_eur
            totals["count"] += 1

    # Round all values
    by_year_rounded = {
        str(year): {k: round(v, 2) if k != "count" else v for k, v in data.items()}
        for year, data in by_year.items()
    }
    by_country_rounded = {
        country: {k: round(v, 2) if k != "count" else v for k, v in data.items()}
        for country, data in by_country.items()
    }
    totals_rounded = {k: round(v, 2) if k != "count" else v for k, v in totals.items()}

    return jsonify({
        "by_year": by_year_rounded,
        "by_country": by_country_rounded,
        "totals": totals_rounded,
        "ready": True
    })


@app.route("/api/history")
@require_auth
def api_history():
    """Portfolio EUR value at each year-end, plus three return metrics:
    - annual_returns : year-over-year % change (how that specific year moved)
    - cumulative_returns : total gain from cost basis to that year-end (%)
    - cagr : compound annual growth rate from earliest purchase to that year-end (%)
    """
    portfolio = get_portfolio()
    with _history_lock:
        hist = dict(_history_cache)
    with _cache_lock:
        fx = dict(_fx_cache)
        prices_now = dict(_price_cache)

    def fx_rate_for(ccy: str) -> float:
        if ccy == "EUR":
            return 1.0
        return fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))

    min_year = min(int(s["purchase_date"][:4]) for s in portfolio)
    current_year = datetime.utcnow().year
    earliest_date = min(
        datetime.strptime(s["purchase_date"], "%Y-%m-%d") for s in portfolio
    )

    yearly_value: dict = {}
    for year in range(min_year, current_year + 1):
        total_eur = 0.0
        for stock in portfolio:
            if int(stock["purchase_date"][:4]) > year:
                continue
            sym = stock["symbol"]
            rate = fx_rate_for(stock["currency"])
            if year == current_year:
                live = prices_now.get(sym)
                price = live["price"] if live else None
            else:
                price = hist.get(sym, {}).get(year)
            if price is not None:
                total_eur += stock["quantity"] * price * rate
        if total_eur > 0:
            yearly_value[year] = round(total_eur, 2)

    sorted_years = sorted(yearly_value)
    annual_returns: dict = {}
    cumulative_returns: dict = {}
    cagr: dict = {}
    yearly_cost: dict = {}

    for i, year in enumerate(sorted_years):
        value = yearly_value[year]

        # Cost basis: sum of all positions purchased up to this year
        cost = sum(
            s["quantity"] * s["purchase_price"] * fx_rate_for(s["currency"])
            for s in portfolio
            if int(s["purchase_date"][:4]) <= year
        )
        yearly_cost[year] = round(cost, 2)

        # YoY annual return
        if i == 0:
            if cost > 0:
                annual_returns[year] = round((value - cost) / cost * 100, 2)
        else:
            prev = sorted_years[i - 1]
            prev_val = yearly_value.get(prev, 0)
            if prev_val > 0:
                annual_returns[year] = round((value - prev_val) / prev_val * 100, 2)

        # Cumulative return from total cost basis
        if cost > 0:
            cumulative_returns[year] = round((value - cost) / cost * 100, 2)

            # CAGR: annualised return from earliest purchase date to year-end
            if year == current_year:
                year_end_dt = datetime.utcnow()
            else:
                year_end_dt = datetime(year, 12, 31)
            years_elapsed = max((year_end_dt - earliest_date).days / 365.25, 0.5)
            cagr[year] = round(((value / cost) ** (1.0 / years_elapsed) - 1.0) * 100, 2)

    response_data = {
        "yearly_value": {str(k): v for k, v in yearly_value.items()},
        "yearly_cost": {str(k): v for k, v in yearly_cost.items()},
        "annual_returns": {str(k): v for k, v in annual_returns.items()},
        "cumulative_returns": {str(k): v for k, v in cumulative_returns.items()},
        "cagr": {str(k): v for k, v in cagr.items()},
        "ready": _history_fetched,
    }
    validated = HistoryResponseSchema(**response_data)
    return jsonify(validated.model_dump())


@app.route("/api/ytd")
@require_auth
def api_ytd():
    """Monthly portfolio EUR value for every month of the current year."""
    portfolio = get_portfolio()
    with _ytd_lock:
        ytd_snap = dict(_ytd_cache)
    with _cache_lock:
        fx = dict(_fx_cache)
        prices_now = dict(_price_cache)

    def fx_rate_for(ccy: str) -> float:
        if ccy == "EUR":
            return 1.0
        return fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))

    now = datetime.utcnow()
    current_year = now.year
    current_month = now.month

    months_data = []
    for month in range(1, current_month + 1):
        total_eur = 0.0
        missing = False
        for stock in portfolio:
            purchase_dt = datetime.strptime(stock["purchase_date"], "%Y-%m-%d")
            # Skip if the stock was not yet purchased during this month
            if purchase_dt.year > current_year:
                continue
            if purchase_dt.year == current_year and purchase_dt.month > month:
                continue
            sym = stock["symbol"]
            rate = fx_rate_for(stock["currency"])
            if month == current_month:
                # Current month: prefer live price, fall back to cached monthly bar
                live = prices_now.get(sym)
                price = (
                    live["price"]
                    if live
                    else ytd_snap.get(sym, {}).get((current_year, month))
                )
            else:
                price = ytd_snap.get(sym, {}).get((current_year, month))
            if price is None:
                missing = True
                break
            total_eur += stock["quantity"] * price * rate
        if not missing and total_eur > 0:
            label = datetime(current_year, month, 1).strftime("%b %Y")
            months_data.append({"month": label, "value": round(total_eur, 2)})

    return jsonify({"months": months_data, "ready": _ytd_fetched})


# ---------------------------------------------------------------------------
# Performance – money-weighted return (IRR) and benchmark comparison
# ---------------------------------------------------------------------------
def compute_irr(
    investments: list[tuple[float, datetime]], current_value: float
) -> float:
    """Money-weighted return (internal rate of return).

    Solves: sum(cost_i * (1+r)^t_i) = current_value
    where t_i = years since each investment was made.
    Uses Newton-Raphson with multiple starting points.
    Returns annualised rate as a decimal (0.08 = 8 %).
    """
    today = datetime.utcnow()
    ts = [(today - dt).days / 365.25 for _, dt in investments]
    costs = [c for c, _ in investments]

    def f(r: float) -> float:
        return sum(c * (1.0 + r) ** t for c, t in zip(costs, ts)) - current_value

    def fp(r: float) -> float:
        return sum(c * t * (1.0 + r) ** max(t - 1.0, 0.0) for c, t in zip(costs, ts))

    for guess in (0.05, 0.10, 0.03, 0.15, 0.20, 0.01):
        r = guess
        for _ in range(400):
            fv, fpv = f(r), fp(r)
            if abs(fpv) < 1e-12:
                break
            step = fv / fpv
            r -= step
            if r <= -0.99:
                break
            if abs(step) < 1e-9:
                if -0.5 < r < 10.0:
                    return r
                break
        if -0.5 < r < 10.0:
            return r
    return 0.0


@app.route("/api/performance")
@require_auth
def api_performance():
    """Money-weighted return (IRR) and benchmark comparison series.

    Unlike simple CAGR, IRR accounts for *when* each investment was made so that
    adding new capital doesn't artificially inflate (or deflate) the apparent return.
    Each benchmark series shows what the portfolio would be worth if every euro
    invested had compounded at a fixed annual rate from the day it was invested.
    """
    portfolio = get_portfolio()
    with _cache_lock:
        fx = dict(_fx_cache)
        prices_now = dict(_price_cache)

    def fx_rate_for(ccy: str) -> float:
        if ccy == "EUR":
            return 1.0
        return fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))

    today = datetime.utcnow()

    investments: list[tuple[float, datetime]] = []
    total_invested_eur = 0.0
    for stock in portfolio:
        rate = fx_rate_for(stock["currency"])
        cost = stock["quantity"] * stock["purchase_price"] * rate
        total_invested_eur += cost
        investments.append(
            (cost, datetime.strptime(stock["purchase_date"], "%Y-%m-%d"))
        )

    current_value_eur = sum(
        stock["quantity"]
        * prices_now[stock["symbol"]]["price"]
        * fx_rate_for(stock["currency"])
        for stock in portfolio
        if stock["symbol"] in prices_now
    )

    # Net dividends collected across all lots (after all taxes and fees)
    # Cache keys are "symbol|purchase_date" — must match refresh_dividends() format
    with _dividend_lock:
        div_snapshot_net = dict(_dividend_cache_net)
    total_net_div_eur = 0.0
    for stock in portfolio:
        sym = stock["symbol"]
        key = f"{sym}|{stock['purchase_date']}"
        net_div_per_share = div_snapshot_net.get(key)
        if net_div_per_share is not None:
            # Use net dividend per share (already includes all taxes and fees)
            net_amount = stock["quantity"] * net_div_per_share * fx_rate_for(stock["currency"])
            total_net_div_eur += net_amount
    divs_loaded = bool(div_snapshot_net)

    mwr_pct = None
    mwr_with_div_pct = None
    if current_value_eur > 0 and total_invested_eur > 0:
        mwr_pct = round(compute_irr(investments, current_value_eur) * 100, 2)
        if divs_loaded:
            # Terminal value includes net dividends already received
            terminal_with_div = current_value_eur + total_net_div_eur
            mwr_with_div_pct = round(
                compute_irr(investments, terminal_with_div) * 100, 2
            )

    min_year = min(int(s["purchase_date"][:4]) for s in portfolio)
    current_year = today.year
    benchmark_rates = {"2%": 0.02, "3%": 0.03, "5%": 0.05, "7%": 0.07}
    benchmark_series: dict = {label: {} for label in benchmark_rates}
    invested_capital_series: dict = {}

    for year in range(min_year, current_year + 1):
        year_end_dt = today if year == current_year else datetime(year, 12, 31)
        cap = 0.0
        bench_totals: dict = {label: 0.0 for label in benchmark_rates}
        for stock in portfolio:
            purchase_dt = datetime.strptime(stock["purchase_date"], "%Y-%m-%d")
            if purchase_dt.year > year:
                continue
            rate = fx_rate_for(stock["currency"])
            cost = stock["quantity"] * stock["purchase_price"] * rate
            cap += cost
            yrs = max((year_end_dt - purchase_dt).days / 365.25, 0.0)
            for label, r in benchmark_rates.items():
                bench_totals[label] += cost * (1.0 + r) ** yrs
        if cap > 0:
            invested_capital_series[year] = round(cap, 2)
            for label in benchmark_rates:
                benchmark_series[label][year] = round(bench_totals[label], 2)

    total_gain_eur = current_value_eur - total_invested_eur
    total_gain_pct = (
        (total_gain_eur / total_invested_eur * 100) if total_invested_eur else 0
    )
    earliest_date = min(
        datetime.strptime(s["purchase_date"], "%Y-%m-%d") for s in portfolio
    )
    years_investing = round((today - earliest_date).days / 365.25, 1)

    # Simple CAGR from earliest purchase to today (cost basis → current value, no timing)
    cagr_pct = None
    if current_value_eur > 0 and total_invested_eur > 0 and years_investing > 0:
        cagr_pct = round(
            ((current_value_eur / total_invested_eur) ** (1.0 / years_investing) - 1.0)
            * 100,
            2,
        )

    # YTD return: compare portfolio at prev year-end prices vs today
    prev_year = current_year - 1
    with _history_lock:
        hist_snap = dict(_history_cache)
    ytd_return_pct = None
    ytd_ready = bool(hist_snap)
    if ytd_ready:
        base_eur_ytd = 0.0
        curr_eur_ytd = 0.0
        ytd_ok = True
        for stock in portfolio:
            sym = stock["symbol"]
            rate = fx_rate_for(stock["currency"])
            qty = stock["quantity"]
            live = prices_now.get(sym)
            if live is None:
                ytd_ok = False
                break
            purchase_yr = int(stock["purchase_date"][:4])
            if purchase_yr <= prev_year:
                # Held since last year: use prev year-end price as base
                base_price = hist_snap.get(sym, {}).get(prev_year)
                if base_price is None:
                    ytd_ok = False
                    break
            else:
                # Bought this year: use purchase price as base
                base_price = stock["purchase_price"]
            base_eur_ytd += qty * base_price * rate
            curr_eur_ytd += qty * live["price"] * rate
        if ytd_ok and base_eur_ytd > 0:
            ytd_return_pct = round(
                (curr_eur_ytd - base_eur_ytd) / base_eur_ytd * 100, 2
            )

    response_data = {
        "mwr_pct": mwr_pct,
        "mwr_with_div_pct": mwr_with_div_pct,
        "divs_loaded": divs_loaded,
        "total_net_div_eur": round(total_net_div_eur, 2),
        "total_invested_eur": round(total_invested_eur, 2),
        "current_value_eur": round(current_value_eur, 2),
        "total_gain_eur": round(total_gain_eur, 2),
        "total_gain_pct": round(total_gain_pct, 2),
        "cagr_pct": cagr_pct,
        "years_investing": years_investing,
        "ytd_return_pct": ytd_return_pct,
        "ytd_ready": ytd_ready,
        "benchmark_series": {
            k: {str(yr): v for yr, v in s.items()}
            for k, s in benchmark_series.items()
        },
        "invested_capital_series": {
            str(yr): v for yr, v in invested_capital_series.items()
        },
    }
    validated = PerformanceResponseSchema(**response_data)
    return jsonify(validated.model_dump())


@app.route("/api/ytd-breakdown")
@require_auth
def api_ytd_breakdown():
    """Per-position breakdown of the YTD return calculation.

    Shows for each position: base price (Dec 31 prev-year or purchase price),
    current price, base value (EUR), current value (EUR), and P&L contribution
    in EUR and as % of the total YTD base. Useful for diagnosing discrepancies
    with external tools such as Google Finance.
    """
    portfolio = get_portfolio()
    with _cache_lock:
        fx = dict(_fx_cache)
        prices_now = dict(_price_cache)
    with _history_lock:
        hist_snap = dict(_history_cache)

    def fx_rate_for(ccy: str) -> float:
        if ccy == "EUR":
            return 1.0
        return fx.get(f"{ccy}_EUR", FALLBACK_FX.get(f"{ccy}_EUR", 1.0))

    current_year = datetime.utcnow().year
    prev_year = current_year - 1

    positions: list[dict] = []
    total_base_eur = 0.0
    total_curr_eur = 0.0
    all_ready = True

    for stock in portfolio:
        sym = stock["symbol"]
        rate = fx_rate_for(stock["currency"])
        qty = stock["quantity"]
        live = prices_now.get(sym)
        if live is None:
            all_ready = False
            positions.append(
                {
                    "symbol": sym,
                    "name": stock["name"],
                    "quantity": qty,
                    "purchase_date": stock["purchase_date"],
                    "base_type": "N/A",
                    "base_price": None,
                    "current_price": None,
                    "base_value_eur": None,
                    "current_value_eur": None,
                    "pnl_eur": None,
                    "change_pct": None,
                }
            )
            continue

        purchase_yr = int(stock["purchase_date"][:4])
        if purchase_yr <= prev_year:
            base_price = hist_snap.get(sym, {}).get(prev_year)
            base_type = f"Dec 31 {prev_year}"
            if base_price is None:
                all_ready = False
                positions.append(
                    {
                        "symbol": sym,
                        "name": stock["name"],
                        "quantity": qty,
                        "purchase_date": stock["purchase_date"],
                        "base_type": f"Dec 31 {prev_year} (missing)",
                        "base_price": None,
                        "current_price": live["price"],
                        "base_value_eur": None,
                        "current_value_eur": round(qty * live["price"] * rate, 2),
                        "pnl_eur": None,
                        "change_pct": None,
                    }
                )
                continue
        else:
            base_price = stock["purchase_price"]
            base_type = f"purchase ({stock['purchase_date']})"

        base_eur = qty * base_price * rate
        curr_eur = qty * live["price"] * rate
        pnl_eur = curr_eur - base_eur
        change_pct = round(pnl_eur / base_eur * 100, 2) if base_eur else None

        total_base_eur += base_eur
        total_curr_eur += curr_eur
        positions.append(
            {
                "symbol": sym,
                "name": stock["name"],
                "quantity": qty,
                "purchase_date": stock["purchase_date"],
                "base_type": base_type,
                "base_price": round(base_price, 4),
                "current_price": round(live["price"], 4),
                "base_value_eur": round(base_eur, 2),
                "current_value_eur": round(curr_eur, 2),
                "pnl_eur": round(pnl_eur, 2),
                "change_pct": change_pct,
            }
        )

    # Add portfolio-contribution (% of total base each position's P&L represents)
    for pos in positions:
        if pos["pnl_eur"] is not None and total_base_eur > 0:
            pos["portfolio_contribution_pct"] = round(
                pos["pnl_eur"] / total_base_eur * 100, 3
            )
        else:
            pos["portfolio_contribution_pct"] = None

    total_pnl_eur = total_curr_eur - total_base_eur
    ytd_pct = (
        round(total_pnl_eur / total_base_eur * 100, 2) if total_base_eur else None
    )

    # Sort by portfolio contribution ascending (biggest drags first)
    positions.sort(
        key=lambda p: (
            p["portfolio_contribution_pct"]
            if p["portfolio_contribution_pct"] is not None
            else 0
        )
    )

    return jsonify(
        {
            "ytd_pct": ytd_pct,
            "total_base_eur": round(total_base_eur, 2),
            "total_current_eur": round(total_curr_eur, 2),
            "total_pnl_eur": round(total_pnl_eur, 2),
            "all_data_ready": all_ready,
            "prev_year_used": prev_year,
            "fx_rates": {"USD_EUR": fx.get("USD_EUR"), "GBP_EUR": fx.get("GBP_EUR")},
            "positions": positions,
        }
    )


# ---------------------------------------------------------------------------
# Logs viewer
# ---------------------------------------------------------------------------
@app.route("/logs")
@require_auth
def logs_page():
    """Display the log viewer page."""
    return render_template("logs.html")


@app.route("/api/logs")
@require_auth
def api_logs():
    """Return recent log entries as JSON.

    Query parameters:
        limit: Maximum number of logs to return (default 500)
        level: Filter by log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        search: Search in log messages
    """
    from flask import request as flask_request

    limit = min(int(flask_request.args.get("limit", 500)), 1000)
    level_filter = flask_request.args.get("level", "").upper()
    search_term = flask_request.args.get("search", "").lower()

    # Get logs from memory
    logs = logging_config.get_recent_logs(limit)

    # Apply filters
    if level_filter:
        logs = [log for log in logs if log["level"] == level_filter]

    if search_term:
        logs = [
            log for log in logs
            if search_term in log["message"].lower()
            or search_term in log.get("logger", "").lower()
            or search_term in log.get("module", "").lower()
        ]

    return jsonify({
        "logs": logs,
        "total": len(logs),
        "limit": limit
    })


@app.route("/api/logs/clear", methods=["POST"])
@require_auth
def api_logs_clear():
    """Clear the in-memory log buffer."""
    logging_config.clear_log_buffer()
    logger.info("Log buffer cleared by user")
    return jsonify({"status": "ok", "message": "Log buffer cleared"})


# ---------------------------------------------------------------------------
# Daily Returns
# ---------------------------------------------------------------------------
@app.route("/api/daily-returns")
@require_auth
def api_daily_returns():
    """Return historical daily portfolio return snapshots."""
    import sheets_manager

    spreadsheet_id = Config.GOOGLE_SHEETS_DIVIDEND_ID
    if not spreadsheet_id:
        return jsonify({"snapshots": [], "error": "Google Sheets not configured"}), 200

    try:
        snapshots = sheets_manager.load_daily_snapshots_from_sheets(spreadsheet_id)
        if snapshots is None:
            return jsonify({"snapshots": [], "error": "Could not load snapshots from Sheets"}), 200
        return jsonify({"snapshots": snapshots})
    except Exception as exc:
        logger.error("Failed to fetch daily returns: %s", exc)
        return jsonify({"snapshots": [], "error": str(exc)}), 200


@app.route("/api/trigger-snapshot", methods=["POST"])
def api_trigger_snapshot():
    """Run the daily portfolio snapshot (called by Cloud Scheduler)."""
    import sheets_manager
    from daily_snapshot import compute_snapshot

    spreadsheet_id = Config.GOOGLE_SHEETS_DIVIDEND_ID
    if not spreadsheet_id:
        return jsonify({"error": "Google Sheets not configured"}), 503

    try:
        portfolio = get_portfolio()
        snapshot = compute_snapshot(portfolio)
        today = datetime.now().strftime("%Y-%m-%d")

        saved = sheets_manager.save_daily_snapshot_to_sheets(
            spreadsheet_id,
            {
                "date": today,
                "total_value_eur": snapshot["total_value_eur"],
                "total_cost_eur": snapshot["total_cost_eur"],
                "gain_eur": snapshot["gain_eur"],
                "return_pct": snapshot["return_pct"],
                "created_at": datetime.utcnow().isoformat(),
            },
        )
        if not saved:
            return jsonify({"error": "Failed to write snapshot to Sheets"}), 503

        logger.info(
            "Snapshot triggered: %s return=%.2f%%", today, snapshot["return_pct"]
        )
        return jsonify({"date": today, **snapshot})
    except Exception as exc:
        logger.exception("Snapshot trigger failed")
        return jsonify({"error": str(exc)}), 500



# ---------------------------------------------------------------------------
# Startup (runs on module import for both local and gunicorn)
# ---------------------------------------------------------------------------
logger.info("Starting Portfolio Visualizer")

# Load last saved values so the UI can render immediately on startup.
_load_market_cache()

# Background refresh every 600 seconds (starts with immediate refresh, then sleeps)
logger.info("Starting background price refresh…")
threading.Thread(target=_background_refresher, args=(600,), daemon=True).start()

# Fetch historical year-end prices once in background (slow — 25 API calls)
threading.Thread(target=refresh_history, daemon=True).start()

# Fetch dividend history once in background (also slow — 25 API calls)
threading.Thread(target=refresh_dividends, daemon=True).start()

# Fetch current-year monthly prices once in background
threading.Thread(target=refresh_ytd_history, daemon=True).start()

# Compute realized gains from SELL transactions once in background
threading.Thread(target=refresh_realized_gains, daemon=True).start()


# Take a daily snapshot automatically on startup (idempotent — overwrites same day)
# If no historical snapshots exist, also trigger a backfill.
def _auto_daily_snapshot():
    """Run the daily snapshot after a short delay to let prices load first."""
    import time
    time.sleep(45)
    try:
        from daily_snapshot import compute_snapshot, save_snapshot

        portfolio = get_portfolio()
        snapshot = compute_snapshot(portfolio)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        save_snapshot(today, snapshot)
        logger.info("Auto daily snapshot complete: %s return=%.2f%%", today, snapshot["return_pct"])
    except Exception as exc:
        logger.warning("Auto daily snapshot failed: %s", exc)



threading.Thread(target=_auto_daily_snapshot, daemon=True).start()

# ---------------------------------------------------------------------------
# Local development entry point
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    logger.info("Starting Flask server on port %d", Config.PORT)
    app.run(debug=Config.DEBUG, port=Config.PORT, use_reloader=False)
