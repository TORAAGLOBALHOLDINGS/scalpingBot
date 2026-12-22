"""MetaTrader 5 (MT5) authenticated HTTPS Bridge exchange adapter for Spot Gold (XAU/USD)."""

from scalper.exchanges.mt5.adapter import (
    Mt5AccountAdapter,
    Mt5ProductCatalog,
    from_mt5_symbol,
    to_mt5_symbol,
)
from scalper.exchanges.mt5.client import (
    Mt5BridgeClient,
    Mt5Credentials,
    load_mt5_credentials,
    normalize_mt5_credentials,
    validate_mt5_bridge_url,
)
from scalper.exchanges.mt5.execution import Mt5ExecutionAdapter
from scalper.exchanges.mt5.market_data import Mt5MarketData, Mt5MarketStream
from scalper.exchanges.mt5.spec import MT5

__all__ = [
    "MT5",
    "Mt5AccountAdapter",
    "Mt5BridgeClient",
    "Mt5Credentials",
    "Mt5ExecutionAdapter",
    "Mt5MarketData",
    "Mt5MarketStream",
    "Mt5ProductCatalog",
    "from_mt5_symbol",
    "load_mt5_credentials",
    "normalize_mt5_credentials",
    "to_mt5_symbol",
    "validate_mt5_bridge_url",
]
