"""
Google Sheets integration for portfolio and dividend transaction data.

Reads data from Google Sheets, providing a live, editable data source
that can also be maintained manually.
"""

import logging
from typing import Optional

logger = logging.getLogger(__name__)

_sheets_client = None


def _get_sheets_client():
    """Get or create a gspread client (lazy initialization).

    Uses service account credentials in production (via ADC)
    or user credentials locally.
    """
    global _sheets_client
    if _sheets_client is None:
        try:
            import gspread
            from google.auth import default

            credentials, project = default(
                scopes=["https://www.googleapis.com/auth/spreadsheets"]
            )
            _sheets_client = gspread.authorize(credentials)
            logger.info("Initialized Google Sheets client (project: %s)", project)
        except Exception as exc:
            logger.error("Could not initialize Sheets client: %s", exc)
            _sheets_client = False
    return _sheets_client if _sheets_client is not False else None


def load_dividend_transactions_from_sheets(spreadsheet_id: str) -> Optional[list]:
    """Load all dividend transactions from the configured Google Sheet.

    Expects the first sheet to have headers matching the CSV structure:
    symbol, date, country, currency, quantity, gross_per_share, total_gross,
    foreign_tax, belgian_tax, broker_fee, total_net, net_per_share,
    foreign_tax_rate, belgian_tax_rate, effective_rate

    :param spreadsheet_id: The Google Sheets spreadsheet ID.
    :returns: List of transaction dicts, or None on failure.
    """
    client = _get_sheets_client()
    if not client:
        return None

    try:
        logger.info("Loading dividend transactions from Google Sheet %s...", spreadsheet_id)
        spreadsheet = client.open_by_key(spreadsheet_id)
        worksheet = spreadsheet.sheet1
        records = worksheet.get_all_records()
        logger.info("Loaded %d transactions from Google Sheet", len(records))
        return records
    except Exception as exc:
        logger.error("Failed to load transactions from Google Sheet: %s: %s", type(exc).__name__, exc)
        return None


def load_coupon_transactions_from_sheets(
    spreadsheet_id: str, worksheet_name: str = "coupon_transactions"
) -> Optional[list]:
    """Load all coupon transactions from a Google Sheet worksheet.

    Expects headers: ISIN, Issuer, date, country, currency, quantity,
    gross_per_share, total_gross, foreign_tax, belgian_tax, broker_fee,
    total_net, net_per_share, foreign_tax_rate, belgian_tax_rate, effective_rate

    :param spreadsheet_id: The Google Sheets spreadsheet ID.
    :param worksheet_name: Tab name containing coupon transaction data.
    :returns: List of transaction dicts, or None on failure.
    """
    client = _get_sheets_client()
    if not client:
        return None

    try:
        logger.info(
            "Loading coupon transactions from Google Sheet %s (tab '%s')...",
            spreadsheet_id,
            worksheet_name,
        )
        spreadsheet = client.open_by_key(spreadsheet_id)
        worksheet = spreadsheet.worksheet(worksheet_name)
        records = worksheet.get_all_records()
        logger.info("Loaded %d coupon transactions from Google Sheet", len(records))
        return records
    except Exception as exc:
        logger.error(
            "Failed to load coupon transactions from Google Sheet: %s: %s",
            type(exc).__name__,
            exc,
        )
        return None


def load_portfolio_from_sheets(spreadsheet_id: str, worksheet_name: str = "stock_transactions") -> Optional[list]:
    """Load portfolio holdings from a named worksheet in the Google Sheet.

    Expects headers: symbol, name, quantity, currency, transaction, date, price
    (legacy: purchase_date, purchase_price are also accepted for backwards compat).
    Only BUY rows (transaction == "buy" or missing) are included; SELL rows are
    consumed via FIFO to reduce the net quantity of open lots.

    :param spreadsheet_id: The Google Sheets spreadsheet ID.
    :param worksheet_name: Tab name containing portfolio data.
    :returns: List of open holding dicts with numeric fields converted, or None on failure.
    """
    client = _get_sheets_client()
    if not client:
        return None

    try:
        logger.info("Loading portfolio from Google Sheet tab '%s'...", worksheet_name)
        spreadsheet = client.open_by_key(spreadsheet_id)
        worksheet = spreadsheet.worksheet(worksheet_name)
        records = worksheet.get_all_records()

        buys: list[dict] = []
        sells: list[dict] = []

        for row in records:
            txn_type = str(row.get("transaction", "buy")).strip().lower() or "buy"
            symbol = str(row["symbol"]).strip()
            name = str(row.get("name", symbol)).strip()
            qty = float(row["quantity"])
            currency = str(row["currency"]).strip()
            # Support both old and new column names
            date_val = str(row.get("date") or row.get("purchase_date", "")).strip()
            price_val = float(row.get("price") or row.get("purchase_price", 0))

            entry = {
                "symbol": symbol,
                "name": name,
                "quantity": qty,
                "currency": currency,
                "purchase_date": date_val,
                "purchase_price": price_val,
            }
            if row.get("sector"):
                entry["sector"] = str(row["sector"]).strip()

            if txn_type == "sell":
                sells.append({"symbol": symbol, "quantity": qty, "date": date_val})
            else:
                buys.append(entry)

        # Apply FIFO: reduce buy lots by sell quantity per symbol
        sell_remaining: dict[str, float] = {}
        for sell in sells:
            sell_remaining[sell["symbol"]] = sell_remaining.get(sell["symbol"], 0.0) + sell["quantity"]

        open_lots: list[dict] = []
        for lot in buys:
            sym = lot["symbol"]
            remaining_sell = sell_remaining.get(sym, 0.0)
            if remaining_sell <= 0:
                open_lots.append(lot)
                continue
            if remaining_sell >= lot["quantity"]:
                sell_remaining[sym] = remaining_sell - lot["quantity"]
                continue  # entire lot consumed
            # Partial lot
            lot = dict(lot)
            lot["quantity"] = lot["quantity"] - remaining_sell
            sell_remaining[sym] = 0.0
            open_lots.append(lot)

        logger.info("Loaded %d open lots from Google Sheet tab '%s' (%d buys, %d sells)",
                    len(open_lots), worksheet_name, len(buys), len(sells))
        return open_lots
    except Exception as exc:
        logger.error("Failed to load portfolio from Google Sheet: %s: %s", type(exc).__name__, exc)
        return None


def load_realized_gains_from_sheets(
    spreadsheet_id: str, worksheet_name: str = "stock_transactions"
) -> Optional[list[dict]]:
    """Compute realized gains from SELL transactions using FIFO matching.

    :param spreadsheet_id: The Google Sheets spreadsheet ID.
    :param worksheet_name: Tab name containing portfolio data.
    :returns: List of realized-gain dicts per sell event, or None on failure.
      Each dict: symbol, name, currency, sell_date, sell_price, sell_qty,
                 cost_price, realized_gain_native
    """
    client = _get_sheets_client()
    if not client:
        return None

    try:
        spreadsheet = client.open_by_key(spreadsheet_id)
        worksheet = spreadsheet.worksheet(worksheet_name)
        records = worksheet.get_all_records()

        buys_by_symbol: dict[str, list[dict]] = {}
        sells: list[dict] = []

        for row in records:
            txn_type = str(row.get("transaction", "buy")).strip().lower() or "buy"
            symbol = str(row["symbol"]).strip()
            qty = float(row["quantity"])
            date_val = str(row.get("date") or row.get("purchase_date", "")).strip()
            price_val = float(row.get("price") or row.get("purchase_price", 0))
            name = str(row.get("name", symbol)).strip()
            currency = str(row["currency"]).strip()

            if txn_type == "sell":
                sells.append({"symbol": symbol, "name": name, "currency": currency,
                               "qty": qty, "date": date_val, "price": price_val})
            else:
                buys_by_symbol.setdefault(symbol, []).append(
                    {"qty": qty, "price": price_val, "date": date_val,
                     "name": name, "currency": currency}
                )

        # FIFO matching per symbol
        buy_queues: dict[str, list[dict]] = {
            sym: [dict(b) for b in lots]
            for sym, lots in buys_by_symbol.items()
        }

        realized: list[dict] = []
        for sell in sells:
            sym = sell["symbol"]
            queue = buy_queues.get(sym, [])
            remaining = sell["qty"]
            while remaining > 0 and queue:
                buy = queue[0]
                matched = min(buy["qty"], remaining)
                gain_native = matched * (sell["price"] - buy["price"])
                realized.append({
                    "symbol": sym,
                    "name": sell["name"],
                    "currency": sell["currency"],
                    "sell_date": sell["date"],
                    "sell_price": sell["price"],
                    "sell_qty": matched,
                    "cost_price": buy["price"],
                    "realized_gain_native": round(gain_native, 4),
                })
                buy["qty"] -= matched
                remaining -= matched
                if buy["qty"] <= 0:
                    queue.pop(0)

        logger.info("Computed %d realized-gain entries from %d sells", len(realized), len(sells))
        return realized
    except Exception as exc:
        logger.error("Failed to compute realized gains from Sheet: %s: %s", type(exc).__name__, exc)
        return None


SNAPSHOT_HEADERS = ["date", "total_value_eur", "total_cost_eur", "gain_eur", "return_pct", "created_at"]


def load_daily_snapshots_from_sheets(
    spreadsheet_id: str, worksheet_name: str = "daily_snapshots"
) -> Optional[list[dict]]:
    """Load all daily snapshots from a Google Sheet tab.

    :param spreadsheet_id: The Google Sheets spreadsheet ID.
    :param worksheet_name: Tab name containing snapshot data.
    :returns: List of snapshot dicts ordered by date, or None on failure.
    """
    client = _get_sheets_client()
    if not client:
        return None

    try:
        spreadsheet = client.open_by_key(spreadsheet_id)
        try:
            worksheet = spreadsheet.worksheet(worksheet_name)
        except Exception:
            worksheet = spreadsheet.add_worksheet(
                title=worksheet_name, rows=1000, cols=len(SNAPSHOT_HEADERS)
            )
            worksheet.append_row(SNAPSHOT_HEADERS)
            logger.info("Created new worksheet '%s'", worksheet_name)
            return []

        records = worksheet.get_all_records()

        snapshots = []
        for row in records:
            snapshots.append({
                "date": str(row["date"]).strip(),
                "total_value_eur": float(row["total_value_eur"]),
                "total_cost_eur": float(row["total_cost_eur"]),
                "gain_eur": float(row["gain_eur"]),
                "return_pct": float(row["return_pct"]),
            })

        snapshots.sort(key=lambda s: s["date"])
        logger.info("Loaded %d daily snapshots from Google Sheet", len(snapshots))
        return snapshots
    except Exception as exc:
        logger.error("Failed to load daily snapshots from Sheet: %s: %s", type(exc).__name__, exc)
        return None


def save_daily_snapshot_to_sheets(
    spreadsheet_id: str,
    snapshot: dict,
    worksheet_name: str = "daily_snapshots",
) -> bool:
    """Append or update a daily snapshot row in the Google Sheet.

    If a row with the same date already exists, it is overwritten.
    Otherwise a new row is appended.

    :param spreadsheet_id: The Google Sheets spreadsheet ID.
    :param snapshot: Dict with date, total_value_eur, total_cost_eur, gain_eur, return_pct, created_at.
    :param worksheet_name: Tab name for snapshot data.
    :returns: True on success, False on failure.
    """
    client = _get_sheets_client()
    if not client:
        return False

    try:
        spreadsheet = client.open_by_key(spreadsheet_id)
        try:
            worksheet = spreadsheet.worksheet(worksheet_name)
        except Exception:
            worksheet = spreadsheet.add_worksheet(
                title=worksheet_name, rows=1000, cols=len(SNAPSHOT_HEADERS)
            )
            worksheet.append_row(SNAPSHOT_HEADERS)
            logger.info("Created new worksheet '%s'", worksheet_name)

        date_str = snapshot["date"]
        date_cells = worksheet.findall(date_str)

        row_data = [
            snapshot["date"],
            snapshot["total_value_eur"],
            snapshot["total_cost_eur"],
            snapshot["gain_eur"],
            snapshot["return_pct"],
            snapshot.get("created_at", ""),
        ]

        if date_cells:
            row_num = date_cells[0].row
            worksheet.update(f"A{row_num}:F{row_num}", [row_data])
            logger.info("Updated snapshot for %s in Sheet (row %d)", date_str, row_num)
        else:
            worksheet.append_row(row_data)
            logger.info("Appended snapshot for %s to Sheet", date_str)

        return True
    except Exception as exc:
        logger.error("Failed to save snapshot to Sheet: %s: %s", type(exc).__name__, exc)
        return False


def save_daily_snapshots_batch(
    spreadsheet_id: str,
    snapshots: list[dict],
    worksheet_name: str = "daily_snapshots",
) -> int:
    """Append multiple snapshot rows to the Google Sheet in a single batch.

    Only appends new rows — skips dates already present in the sheet.
    Uses a single API call to write all rows at once, avoiding rate limits.

    :param spreadsheet_id: The Google Sheets spreadsheet ID.
    :param snapshots: List of snapshot dicts.
    :param worksheet_name: Tab name for snapshot data.
    :returns: Number of rows written.
    """
    client = _get_sheets_client()
    if not client:
        return 0

    if not snapshots:
        return 0

    try:
        spreadsheet = client.open_by_key(spreadsheet_id)
        try:
            worksheet = spreadsheet.worksheet(worksheet_name)
        except Exception:
            worksheet = spreadsheet.add_worksheet(
                title=worksheet_name, rows=max(1000, len(snapshots) + 10), cols=len(SNAPSHOT_HEADERS)
            )
            worksheet.append_row(SNAPSHOT_HEADERS)
            logger.info("Created new worksheet '%s'", worksheet_name)

        existing_dates: set[str] = set()
        date_col = worksheet.col_values(1)
        existing_dates = set(date_col[1:])

        new_rows = []
        for snap in snapshots:
            if snap["date"] in existing_dates:
                continue
            new_rows.append([
                snap["date"],
                snap["total_value_eur"],
                snap["total_cost_eur"],
                snap["gain_eur"],
                snap["return_pct"],
                snap.get("created_at", ""),
            ])

        if not new_rows:
            logger.info("No new snapshots to write (all dates already exist)")
            return 0

        current_rows = len(date_col)
        start_row = current_rows + 1
        end_row = start_row + len(new_rows) - 1
        end_col = chr(ord("A") + len(SNAPSHOT_HEADERS) - 1)
        cell_range = f"A{start_row}:{end_col}{end_row}"

        worksheet.update(cell_range, new_rows)
        logger.info("Batch-wrote %d snapshots to Sheet (rows %d-%d)", len(new_rows), start_row, end_row)
        return len(new_rows)

    except Exception as exc:
        logger.error("Failed to batch-save snapshots to Sheet: %s: %s", type(exc).__name__, exc)
        return 0
