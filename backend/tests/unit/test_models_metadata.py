"""Static checks on the ORM metadata: financial columns must be exact decimals."""

from sqlalchemy import Float, Numeric

from scalper.core.money import DB_PRECISION, DB_SCALE
from scalper.db.models import Base


def test_no_float_columns_anywhere() -> None:
    offenders = [
        f"{t.name}.{c.name}"
        for t in Base.metadata.tables.values()
        for c in t.columns
        if isinstance(c.type, Float)
    ]
    assert offenders == []


def test_all_numeric_columns_are_exact_38_18() -> None:
    offenders = [
        f"{t.name}.{c.name}:{c.type}"
        for t in Base.metadata.tables.values()
        for c in t.columns
        if isinstance(c.type, Numeric)
        and not (c.type.precision == DB_PRECISION and c.type.scale == DB_SCALE and c.type.asdecimal)
    ]
    assert offenders == []


FINANCIAL_SUFFIXES = ("price", "_qty", "quantity", "fee", "fees_quote", "_pnl", "_quote",
                      "volume", "_pct", "_bps", "probability", "threshold")  # fmt: skip
FINANCIAL_EXACT = {"open", "high", "low", "close", "fees", "imbalance", "min_ai_confidence"}


def test_financial_columns_are_numeric() -> None:
    offenders = []
    for t in Base.metadata.tables.values():
        for c in t.columns:
            if c.name in FINANCIAL_EXACT or c.name.endswith(FINANCIAL_SUFFIXES):
                if not isinstance(c.type, Numeric):
                    offenders.append(f"{t.name}.{c.name}:{c.type}")
    assert offenders == []


def test_all_expected_tables_present() -> None:
    expected = {
        "users", "user_sessions", "email_tokens", "audit_logs",
        "exchange_accounts", "api_credentials",
        "strategies", "bots", "bot_configs", "kill_switches",
        "strategy_signals", "model_versions", "ai_predictions", "risk_events",
        "orders", "order_events", "order_fills", "positions", "trades", "trade_performance",
        "paper_sessions", "backtest_runs", "backtest_trades",
        "candles", "market_trades", "orderbook_snapshots", "data_gaps",
    }  # fmt: skip
    assert expected <= set(Base.metadata.tables)


def test_all_timestamps_timezone_aware() -> None:
    from sqlalchemy import DateTime

    naive = [
        f"{t.name}.{c.name}"
        for t in Base.metadata.tables.values()
        for c in t.columns
        if isinstance(c.type, DateTime) and not c.type.timezone
    ]
    assert naive == []
