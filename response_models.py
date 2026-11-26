"""Pydantic models for API response validation.

These models ensure that API responses match the structure expected by the frontend,
catching field name mismatches and type errors at runtime.
"""

from typing import List, Dict, Optional
from pydantic import BaseModel, Field


# ── /api/dividends ──────────────────────────────────────────────────────────

class DividendRowSchema(BaseModel):
    """Schema for a single dividend transaction row."""
    date: str
    symbol: str
    name: str
    currency: str
    quantity: float
    gross_per_share: float
    net_per_share: float
    total_gross_native: float
    total_net_native: float
    foreign_tax_native: float
    belgian_tax_native: float
    broker_fee_native: float
    total_gross_eur: float
    total_net_eur: float
    foreign_tax_eur: float
    belgian_tax_eur: float
    broker_fee_eur: float
    foreign_tax_rate: float
    belgian_tax_rate: float
    effective_rate: float


class DividendResponseSchema(BaseModel):
    """Schema for /api/dividends response."""
    rows: List[DividendRowSchema]
    total_gross_eur: float
    total_net_eur: float
    total_foreign_tax_eur: float
    total_belgian_tax_eur: float
    total_broker_fee_eur: float
    total_taxes_and_fees_eur: float
    ready: bool


# ── /api/dividend-growth ────────────────────────────────────────────────────

class DividendGrowthSymbolSchema(BaseModel):
    """Schema for per-symbol dividend growth data."""
    years: List[int]
    gross_eur: List[float]
    net_eur: List[float]
    yoy_growth_pct: List[Optional[float]]


class DividendGrowthResponseSchema(BaseModel):
    """Schema for /api/dividend-growth response."""
    by_symbol: Dict[str, DividendGrowthSymbolSchema]
    coupon_totals: Dict[int, float] = {}
    ready: bool


# ── /api/portfolio ──────────────────────────────────────────────────────────

class PortfolioLotSchema(BaseModel):
    """Schema for individual portfolio lot."""
    qty: float
    price: float
    date: str


class PortfolioRowSchema(BaseModel):
    """Schema for a single portfolio position."""
    symbol: str
    name: str
    quantity: float
    currency: str
    sector: str
    n_lots: int
    lots: List[PortfolioLotSchema]
    purchase_date: str
    purchase_price: float
    purchase_price_eur: float
    live_price: Optional[float]
    change_pct_today: Optional[float]
    ytd_change_pct: Optional[float]
    market_state: str
    week_52_high: Optional[float]
    week_52_low: Optional[float]
    pct_from_high: Optional[float]
    pct_from_low: Optional[float]
    fx_rate: float
    current_value_native: Optional[float]
    current_value_eur: Optional[float]
    cost_basis_eur: float
    total_gain_eur: Optional[float]
    stock_gain_eur: Optional[float]
    fx_gain_eur: Optional[float]
    gain_pct: Optional[float]
    realized_gain_eur: float
    total_div_gross_eur: Optional[float]
    total_div_eur: Optional[float]
    div_tax_rate_pct: Optional[float]
    div_yield_pct: Optional[float]
    total_return_with_div_pct: Optional[float]
    allocation_pct: Optional[float]
    fetched_at: Optional[str]


class PortfolioSummarySchema(BaseModel):
    """Schema for portfolio summary."""
    total_value_eur: float
    total_cost_eur: float
    total_gain_eur: float
    total_gain_pct: float
    total_stock_gain_eur: float
    total_fx_gain_eur: float
    total_realized_gain_eur: float
    total_effective_gain_eur: float
    position_count: int
    total_div_gross_eur: float
    total_div_eur: float
    div_yield_portfolio_pct: Optional[float]
    total_return_with_div_pct: Optional[float]
    sector_allocation: Dict[str, float]
    largest_position_pct: float
    last_refresh: Optional[str]
    fx_rates: Dict[str, float]


class PortfolioResponseSchema(BaseModel):
    """Schema for /api/portfolio response."""
    rows: List[PortfolioRowSchema]
    summary: PortfolioSummarySchema


# ── /api/history ────────────────────────────────────────────────────────────

class HistoryResponseSchema(BaseModel):
    """Schema for /api/history response."""
    yearly_value: Dict[str, float]
    yearly_cost: Dict[str, float]
    annual_returns: Dict[str, float]
    cumulative_returns: Dict[str, float]
    cagr: Dict[str, float]
    ready: bool


# ── /api/performance ────────────────────────────────────────────────────────

class PerformanceResponseSchema(BaseModel):
    """Schema for /api/performance response."""
    mwr_pct: Optional[float]
    mwr_with_div_pct: Optional[float]
    divs_loaded: bool
    total_net_div_eur: float
    total_invested_eur: float
    current_value_eur: float
    total_gain_eur: float
    total_gain_pct: float
    cagr_pct: Optional[float]
    years_investing: float
    ytd_return_pct: Optional[float]
    ytd_ready: bool
    benchmark_series: Dict[str, Dict[str, float]]
    invested_capital_series: Dict[str, float]


# ── /api/ytd ────────────────────────────────────────────────────────────────

class YTDMonthSchema(BaseModel):
    """Schema for single month data in YTD response."""
    month: str
    value: float


class YTDResponseSchema(BaseModel):
    """Schema for /api/ytd response."""
    months: List[YTDMonthSchema]
    ready: bool


# ── /api/ytd-breakdown ──────────────────────────────────────────────────────

class YTDBreakdownPositionSchema(BaseModel):
    """Schema for single position in YTD breakdown."""
    symbol: str
    name: str
    quantity: float
    purchase_date: str
    base_type: str
    base_price: Optional[float]
    current_price: Optional[float]
    base_value_eur: Optional[float]
    current_value_eur: Optional[float]
    pnl_eur: Optional[float]
    change_pct: Optional[float]
    portfolio_contribution_pct: Optional[float]


class YTDBreakdownResponseSchema(BaseModel):
    """Schema for /api/ytd-breakdown response."""
    ytd_pct: Optional[float]
    total_base_eur: float
    total_current_eur: float
    total_pnl_eur: float
    all_data_ready: bool
    prev_year_used: int
    fx_rates: Dict[str, Optional[float]]
    positions: List[YTDBreakdownPositionSchema]


# ── /api/dividend-summary ───────────────────────────────────────────────────

class DividendSummaryGroupSchema(BaseModel):
    """Schema for dividend summary by year or country."""
    gross_eur: float
    net_eur: float
    foreign_tax: float
    belgian_tax: float
    broker_fee: float
    count: int


class DividendSummaryTotalsSchema(BaseModel):
    """Schema for dividend summary totals."""
    gross_eur: float
    net_eur: float
    foreign_tax_eur: float
    belgian_tax_eur: float
    broker_fee_eur: float
    count: int


class DividendSummaryResponseSchema(BaseModel):
    """Schema for /api/dividend-summary response."""
    by_year: Dict[str, DividendSummaryGroupSchema]
    by_country: Dict[str, DividendSummaryGroupSchema]
    totals: DividendSummaryTotalsSchema
    ready: bool


# ── /api/holdings ───────────────────────────────────────────────────────────

class HoldingsSchema(BaseModel):
    """Schema for individual holding (simplified portfolio entry)."""
    symbol: str
    name: str
    quantity: float
    currency: str
    purchase_date: str
    purchase_price: float


class HoldingsResponseSchema(BaseModel):
    """Schema for /api/holdings response."""
    holdings: List[HoldingsSchema]
    source: str
