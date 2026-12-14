"""
Pydantic models for data validation
"""

from datetime import datetime
from typing import Optional
import pandas as pd
from pydantic import BaseModel, field_validator, model_validator

from config import PIPELINE_NAME, PIPELINE_VERSION


def _coerce_nans_to_none(data):
    """Replace pandas missing values (NaN/NaT) with None on any dict input."""
    if not isinstance(data, dict):
        return data

    def is_missing(v):
        try:
            return bool(pd.isna(v))
        except (TypeError, ValueError):
            return False

    return {k: (None if is_missing(v) else v) for k, v in data.items()}


class StockDataInput(BaseModel):
    """Input data from stocks_merged collection"""

    ticker: str
    company: Optional[str] = None
    price: float
    change: float
    num_of_rising_days: int
    accumulated_change: float
    exchange: str
    volume: float
    sector: Optional[str] = None
    market_cap: Optional[float] = None
    country: Optional[str] = None
    pe_ratio: Optional[float] = None
    serial_number: Optional[int] = None
    date: datetime
    industry: Optional[str] = None


class ComparisonData(BaseModel):
    """Comparison data from previous day"""

    prev_date: Optional[datetime] = None
    delta_pct_change: Optional[float] = None
    delta_vol_ratio: Optional[float] = None
    delta_consistency: Optional[float] = None
    prev_exists: bool = False

    _coerce_nans = model_validator(mode="before")(_coerce_nans_to_none)


class AnalysisMeta(BaseModel):
    """Pipeline metadata"""

    pipeline_version: str
    generated_by: str
    computed_at: datetime


class DailySummary(BaseModel):
    """Complete daily summary document for MongoDB"""

    # Required fields
    ticker: str
    name: Optional[str] = None
    exchange: str
    date: datetime

    # Price data
    last_price: float
    prev_close: Optional[float] = None
    pct_change: float

    # Volume data
    volume: float
    vol_ratio: Optional[float] = None
    vol_z: Optional[float] = None
    vol_spike_flag: bool = False
    new_in_market: bool = False

    # Sector/Industry/Country
    sector: Optional[str] = None
    industry: Optional[str] = None
    country: Optional[str] = None
    exchange_sector: Optional[str] = None
    exchange_industry: Optional[str] = None
    exchange_country: Optional[str] = None

    # Exchange context
    exchange_return: Optional[float] = None
    sector_return: Optional[float] = None
    industry_return: Optional[float] = None
    country_return: Optional[float] = None

    # Robustness metrics
    robust_abs: Optional[float] = None
    robust_rel_z: Optional[float] = None
    is_robust_on_bad_day: bool = False

    # Standout metrics
    standout_z: Optional[float] = None
    standout_flag: bool = False

    # Consistency metrics
    consistency_score: Optional[float] = None
    num_of_rising_days: int
    accumulated_change: float
    trend_label: Optional[str] = None

    # Additional fields
    market_cap: Optional[float] = None
    pe_ratio: Optional[float] = None

    # Comparison to previous day
    comparison: ComparisonData

    # Confidence and bootstrap
    confidence: float = 1.0
    bootstrap_source: Optional[str] = None

    # Metadata
    analysis_meta: AnalysisMeta

    _coerce_nans = model_validator(mode="before")(_coerce_nans_to_none)

    @field_validator("trend_label")
    @classmethod
    def validate_trend_label(cls, v):
        if v is not None and v not in ["up", "down", "sideways"]:
            raise ValueError("trend_label must be one of: up, down, sideways")
        return v

    def to_mongo_dict(self):
        """Convert to MongoDB-compatible dictionary (NaN/NaT already coerced to None at validation)."""
        return self.model_dump()


def document_from_row(row: dict) -> dict:
    """Validate one summary row and return the MongoDB document."""
    comparison = ComparisonData(
        prev_date=row.get("comparison_prev_date"),
        delta_pct_change=row.get("comparison_delta_pct_change"),
        delta_vol_ratio=row.get("comparison_delta_vol_ratio"),
        delta_consistency=row.get("comparison_delta_consistency"),
        prev_exists=row.get("comparison_prev_exists", False),
    )
    analysis_meta = AnalysisMeta(
        pipeline_version=PIPELINE_VERSION,
        generated_by=PIPELINE_NAME,
        computed_at=datetime.utcnow(),
    )
    summary = DailySummary(
        ticker=row["ticker"],
        name=row.get("name"),
        exchange=row["exchange"],
        date=row["date"],
        last_price=row.get("last_price"),
        prev_close=row.get("prev_close"),
        pct_change=row["pct_change"],
        volume=row["volume"],
        vol_ratio=row.get("vol_ratio"),
        vol_z=row.get("vol_z"),
        vol_spike_flag=row.get("vol_spike_flag", False),
        new_in_market=row.get("new_in_market", False),
        sector=row.get("sector"),
        industry=row.get("industry"),
        country=row.get("country"),
        exchange_sector=row.get("exchange_sector"),
        exchange_industry=row.get("exchange_industry"),
        exchange_country=row.get("exchange_country"),
        exchange_return=row.get("exchange_return"),
        sector_return=row.get("sector_return"),
        industry_return=row.get("industry_return"),
        country_return=row.get("country_return"),
        robust_abs=row.get("robust_abs"),
        robust_rel_z=row.get("robust_rel_z"),
        is_robust_on_bad_day=row.get("is_robust_on_bad_day", False),
        standout_z=row.get("standout_z"),
        standout_flag=row.get("standout_flag", False),
        consistency_score=row.get("consistency_score"),
        num_of_rising_days=int(row["num_of_rising_days"]),
        accumulated_change=row["accumulated_change"],
        trend_label=row.get("trend_label"),
        market_cap=row.get("market_cap"),
        pe_ratio=row.get("pe_ratio"),
        comparison=comparison,
        confidence=row.get("confidence", 1.0),
        bootstrap_source=row.get("bootstrap_source"),
        analysis_meta=analysis_meta,
    )
    return summary.to_mongo_dict()
