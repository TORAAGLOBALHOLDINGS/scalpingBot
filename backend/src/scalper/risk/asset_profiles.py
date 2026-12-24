"""Asset-class-specific position sizing and pre-trade risk controls.

Different financial instruments carry distinct risk dimensions and contract math:
1. Crypto Spot (``CRYPTO_SPOT``): fractional base lots, 24/7 schedule, spread/slippage/volatility
   and fee-adjusted cash sizing.
2. Equities (``EQUITY_SPOT``): integer share/lot sizing, regular market sessions, opening/closing
   auction buffers, regulatory trading halts, concentration limits, and overnight exposure policy.
3. Forex & Spot Commodities (``FOREX_SPOT``, ``COMMODITY_SPOT``): leverage & initial-margin-bounded
   unit sizing, 24/5 session schedules, spread gates, and rollover/swap cost caps.
4. Futures (``CRYPTO_FUTURE``, ``CRYPTO_PERPETUAL``, ``TRADITIONAL_FUTURE``): contract-multiplier &
   tick-value integer contract sizing bounded by initial margin and dollar stop risk, plus
   expiration and rollover cutoff enforcement.
5. Options (``OPTION``): premium-risk contract sizing (``contracts * premium * multiplier``),
   expiration / minimum DTE check, strike validation, Greeks bounds, and assignment cutoff.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

from scalper.accounting.fees import FeeModel, Liquidity
from scalper.domain.enums import (
    InstrumentTradingStatus,
    InstrumentType,
    RiskResult,
)
from scalper.exchanges.rules import round_quantity
from scalper.instruments.models import Instrument
from scalper.risk.models import AccountState, MarketState, OrderIntent, RiskLimits

HUNDRED = Decimal(100)
MAX_CRYPTO_ATR_PCT = Decimal("0.08")  # 8% single-bar ATR hard risk ceiling
MAX_FOREX_SWAP_BPS = Decimal("25")  # 25 bps/day carry/swap warning gate
MIN_OPTION_HOURS_TO_EXPIRY = Decimal("4")  # block entries inside assignment danger zone
MAX_OPTION_ABS_DELTA = Decimal("0.92")


@dataclass(frozen=True, slots=True)
class AssetSizingOutcome:
    quantity: Decimal
    notional_quote: Decimal
    required_margin_quote: Decimal
    entry_fee_quote: Decimal
    limited_by: str
    formula: str
    reason: str | None = None

    @property
    def ok(self) -> bool:
        return self.quantity > 0


@dataclass(frozen=True, slots=True)
class AssetRiskCheck:
    name: str
    result: RiskResult
    message: str = ""


def _pass(name: str, msg: str = "") -> AssetRiskCheck:
    return AssetRiskCheck(name, RiskResult.PASS, msg)


def _rej(name: str, msg: str) -> AssetRiskCheck:
    return AssetRiskCheck(name, RiskResult.REJECT, msg)


def _floor_to_lot(raw_units: Decimal, lot_size: Decimal) -> Decimal:
    if raw_units <= 0 or lot_size <= 0:
        return Decimal(0)
    steps = (raw_units / lot_size).to_integral_value(rounding=ROUND_FLOOR)
    return (steps * lot_size).quantize(lot_size)


# ---------------------------------------------------------------------------
# Dispatched Position Sizing Formulas (distinct per asset class / contract type)
# ---------------------------------------------------------------------------


def size_crypto_spot_instrument(
    *,
    instrument: Instrument,
    limits: RiskLimits,
    account: AccountState,
    price: Decimal,
    fees: FeeModel,
    liquidity: Liquidity = Liquidity.TAKER,
) -> AssetSizingOutcome:
    rules = instrument.to_product_rules()
    candidates = {
        "capital_per_trade": max(account.equity_quote, Decimal(0))
        * limits.capital_per_trade_pct
        / HUNDRED,
        "max_position": max(limits.max_position_quote - account.exposure_quote, Decimal(0)),
        "available_cash": max(account.available_quote, Decimal(0))
        / (Decimal(1) + fees.rate(liquidity)),
    }
    limited_by, budget = min(candidates.items(), key=lambda kv: kv[1])
    qty = round_quantity(budget / price, rules)
    notional = qty * price
    if qty <= 0 or qty < instrument.min_order_size:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            limited_by,
            "crypto_spot_fractional",
            "size below exchange minimum quantity",
        )
    if notional < instrument.min_notional:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            limited_by,
            "crypto_spot_fractional",
            f"notional {notional} below exchange minimum {instrument.min_notional}",
        )
    if qty > instrument.max_order_size:
        qty = round_quantity(instrument.max_order_size, rules)
        notional = qty * price
        limited_by = "exchange_max"
    fee_q = fees.fee(notional, liquidity)
    return AssetSizingOutcome(qty, notional, notional, fee_q, limited_by, "crypto_spot_fractional")


def size_equity_spot_instrument(
    *,
    instrument: Instrument,
    limits: RiskLimits,
    account: AccountState,
    price: Decimal,
    fees: FeeModel,
    liquidity: Liquidity = Liquidity.TAKER,
) -> AssetSizingOutcome:
    """Whole-share / broker-lot integer sizing for U.S. equities (no fractional dust)."""
    effective_lot = max(instrument.lot_size, Decimal("1"))
    candidates = {
        "capital_per_trade": max(account.equity_quote, Decimal(0))
        * limits.capital_per_trade_pct
        / HUNDRED,
        "max_position": max(limits.max_position_quote - account.exposure_quote, Decimal(0)),
        "available_cash": max(account.available_quote, Decimal(0))
        / (Decimal(1) + fees.rate(liquidity)),
    }
    limited_by, budget = min(candidates.items(), key=lambda kv: kv[1])
    shares = _floor_to_lot(budget / price, effective_lot)
    notional = shares * price
    if shares < max(instrument.min_order_size, effective_lot):
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            limited_by,
            "equity_whole_share",
            f"budget {budget:.2f} cannot afford 1 equity lot ({effective_lot} shares @ {price})",
        )
    if notional < instrument.min_notional:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            limited_by,
            "equity_whole_share",
            f"notional {notional} below broker minimum {instrument.min_notional}",
        )
    fee_q = fees.fee(notional, liquidity)
    return AssetSizingOutcome(shares, notional, notional, fee_q, limited_by, "equity_whole_share")


def size_forex_spot_instrument(
    *,
    instrument: Instrument,
    limits: RiskLimits,
    account: AccountState,
    price: Decimal,
    fees: FeeModel,
    liquidity: Liquidity = Liquidity.TAKER,
    stop_price: Decimal | None = None,
) -> AssetSizingOutcome:
    """Margin- & pip-risk-aware sizing for FX pairs and spot commodities (e.g. XAU/USD)."""
    margin_spec = instrument.margin_requirement
    max_lev = margin_spec.max_leverage if margin_spec is not None else Decimal("1")
    init_margin_rate = (
        margin_spec.initial_margin_rate
        if margin_spec is not None and margin_spec.initial_margin_rate > 0
        else (Decimal(1) / max(max_lev, Decimal(1)))
    )
    free_margin = max(account.available_quote, Decimal(0)) / (Decimal(1) + fees.rate(liquidity))
    margin_budget = max(account.equity_quote, Decimal(0)) * limits.capital_per_trade_pct / HUNDRED
    candidates: dict[str, Decimal] = {
        "capital_allocation": margin_budget / init_margin_rate,
        "max_position": max(limits.max_position_quote - account.exposure_quote, Decimal(0)),
        "margin_capacity": free_margin / init_margin_rate,
    }
    if stop_price is not None and stop_price > 0 and stop_price < price:
        stop_dist_frac = (price - stop_price) / price
        if stop_dist_frac > 0:
            risk_dollar_cap = min(
                limits.max_daily_loss_quote * Decimal("0.25"),
                max(account.equity_quote, Decimal(0)) * Decimal("0.025"),
            )
            candidates["pip_stop_risk"] = risk_dollar_cap / stop_dist_frac

    limited_by, target_notional = min(candidates.items(), key=lambda kv: kv[1])
    mult = instrument.contract_multiplier if instrument.contract_multiplier > 0 else Decimal("1")
    unit_notional = price * mult
    units = _floor_to_lot(target_notional / unit_notional, instrument.lot_size)
    notional = units * unit_notional
    if units < instrument.min_order_size or notional < instrument.min_notional:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            limited_by,
            "forex_margin_pip_risk",
            "FX units below broker minimum lot/notional",
        )
    req_margin = notional * init_margin_rate
    fee_q = fees.fee(notional, liquidity)
    return AssetSizingOutcome(
        units, notional, req_margin, fee_q, limited_by, "forex_margin_pip_risk"
    )


def size_futures_instrument(
    *,
    instrument: Instrument,
    limits: RiskLimits,
    account: AccountState,
    price: Decimal,
    fees: FeeModel,
    liquidity: Liquidity = Liquidity.TAKER,
    stop_price: Decimal | None = None,
) -> AssetSizingOutcome:
    """Contract-multiplier and tick-value integer contract sizing for futures."""
    mult = instrument.contract_multiplier
    contract_notional = price * mult
    if contract_notional <= 0:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            "price",
            "futures_contract_multiplier",
            "invalid contract notional",
        )
    margin_spec = instrument.margin_requirement
    init_margin_rate = margin_spec.initial_margin_rate if margin_spec is not None else Decimal("1")
    margin_per_contract = contract_notional * init_margin_rate + fees.fee(
        contract_notional, liquidity
    )

    max_by_margin = _floor_to_lot(
        max(account.available_quote, Decimal(0)) / margin_per_contract,
        instrument.lot_size,
    )
    max_by_notional = _floor_to_lot(
        max(limits.max_position_quote - account.exposure_quote, Decimal(0)) / contract_notional,
        instrument.lot_size,
    )
    contract_caps: dict[str, Decimal] = {
        "initial_margin": max_by_margin,
        "max_position_notional": max_by_notional,
    }
    if (
        stop_price is not None
        and stop_price > 0
        and stop_price != price
        and instrument.tick_size > 0
    ):
        stop_ticks = abs(price - stop_price) / instrument.tick_size
        dollar_risk_per_contract = stop_ticks * instrument.tick_value
        if dollar_risk_per_contract > 0:
            risk_budget = min(
                limits.max_daily_loss_quote * Decimal("0.25"),
                max(account.equity_quote, Decimal(0)) * limits.capital_per_trade_pct / HUNDRED,
            )
            contract_caps["tick_stop_risk"] = _floor_to_lot(
                risk_budget / dollar_risk_per_contract, instrument.lot_size
            )

    limited_by, contracts = min(contract_caps.items(), key=lambda kv: kv[1])
    if contracts < instrument.min_order_size or contracts <= 0:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            limited_by,
            "futures_contract_multiplier",
            "account margin or risk budget cannot cover 1 futures contract",
        )
    notional = contracts * contract_notional
    req_margin = contracts * contract_notional * init_margin_rate
    fee_q = fees.fee(notional, liquidity)
    return AssetSizingOutcome(
        contracts, notional, req_margin, fee_q, limited_by, "futures_contract_multiplier"
    )


def size_options_instrument(
    *,
    instrument: Instrument,
    limits: RiskLimits,
    account: AccountState,
    premium_price: Decimal,
    fees: FeeModel,
    liquidity: Liquidity = Liquidity.TAKER,
) -> AssetSizingOutcome:
    """Premium-at-risk integer contract sizing for long options (multiplier units)."""
    mult = instrument.contract_multiplier
    premium_per_contract = premium_price * mult
    if premium_per_contract <= 0:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            "premium",
            "options_premium_risk",
            "option premium must be positive",
        )
    max_premium_budget = min(
        max(account.equity_quote, Decimal(0)) * limits.capital_per_trade_pct / HUNDRED,
        max(limits.max_position_quote - account.exposure_quote, Decimal(0)),
        max(account.available_quote, Decimal(0)) / (Decimal(1) + fees.rate(liquidity)),
        limits.max_daily_loss_quote * Decimal("0.5"),
    )
    lot = max(instrument.lot_size, Decimal("1"))
    contracts = _floor_to_lot(max_premium_budget / premium_per_contract, lot)
    if contracts < max(instrument.min_order_size, Decimal("1")):
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            "premium_risk_cap",
            "options_premium_risk",
            "premium budget insufficient for 1 option contract",
        )
    total_premium = contracts * premium_per_contract
    fee_q = fees.fee(total_premium, liquidity)
    return AssetSizingOutcome(
        contracts, total_premium, total_premium, fee_q, "premium_risk_cap", "options_premium_risk"
    )


def size_by_instrument(
    *,
    instrument: Instrument,
    limits: RiskLimits,
    account: AccountState,
    price: Decimal,
    fees: FeeModel,
    liquidity: Liquidity = Liquidity.TAKER,
    stop_price: Decimal | None = None,
) -> AssetSizingOutcome:
    """Dispatch entry sizing to the asset-class-appropriate sizing model."""
    if price <= 0:
        return AssetSizingOutcome(
            Decimal(0),
            Decimal(0),
            Decimal(0),
            Decimal(0),
            "price",
            "invalid",
            "price must be positive",
        )
    it = instrument.instrument_type
    if it is InstrumentType.CRYPTO_SPOT:
        return size_crypto_spot_instrument(
            instrument=instrument,
            limits=limits,
            account=account,
            price=price,
            fees=fees,
            liquidity=liquidity,
        )
    if it is InstrumentType.EQUITY_SPOT:
        return size_equity_spot_instrument(
            instrument=instrument,
            limits=limits,
            account=account,
            price=price,
            fees=fees,
            liquidity=liquidity,
        )
    if it in {InstrumentType.FOREX_SPOT, InstrumentType.COMMODITY_SPOT}:
        return size_forex_spot_instrument(
            instrument=instrument,
            limits=limits,
            account=account,
            price=price,
            fees=fees,
            liquidity=liquidity,
            stop_price=stop_price,
        )
    if it in {
        InstrumentType.CRYPTO_FUTURE,
        InstrumentType.CRYPTO_PERPETUAL,
        InstrumentType.TRADITIONAL_FUTURE,
    }:
        return size_futures_instrument(
            instrument=instrument,
            limits=limits,
            account=account,
            price=price,
            fees=fees,
            liquidity=liquidity,
            stop_price=stop_price,
        )
    if it is InstrumentType.OPTION:
        return size_options_instrument(
            instrument=instrument,
            limits=limits,
            account=account,
            premium_price=price,
            fees=fees,
            liquidity=liquidity,
        )
    return size_crypto_spot_instrument(
        instrument=instrument,
        limits=limits,
        account=account,
        price=price,
        fees=fees,
        liquidity=liquidity,
    )


# ---------------------------------------------------------------------------
# Asset-Class-Specific Pre-Trade Risk Checks
# ---------------------------------------------------------------------------


def evaluate_instrument_checks(
    *,
    instrument: Instrument,
    intent: OrderIntent,
    limits: RiskLimits,
    account: AccountState,
    market: MarketState,
) -> list[AssetRiskCheck]:
    """Run asset-class-specific pre-trade risk gates for ``instrument``."""
    checks: list[AssetRiskCheck] = []

    # Order-type capability check common across venues
    if intent.order_type not in instrument.supported_order_types:
        checks.append(
            _rej(
                "order_type_supported",
                f"{instrument.symbol} on {instrument.exchange} does not support "
                f"order_type={intent.order_type.value}",
            )
        )
    else:
        checks.append(_pass("order_type_supported"))

    it = instrument.instrument_type

    if it is InstrumentType.CRYPTO_SPOT:
        if market.atr_pct is not None and market.atr_pct > MAX_CRYPTO_ATR_PCT:
            checks.append(
                _rej(
                    "crypto_volatility",
                    f"ATR% {market.atr_pct:.4f} exceeds crypto flash-volatility ceiling "
                    f"{MAX_CRYPTO_ATR_PCT}",
                )
            )
        else:
            checks.append(_pass("crypto_volatility"))
        return checks

    if it is InstrumentType.EQUITY_SPOT:
        if instrument.trading_status is InstrumentTradingStatus.HALTED:
            checks.append(_rej("equity_trading_halt", f"{instrument.symbol} is regulatory-halted"))
        else:
            checks.append(_pass("equity_trading_halt"))

        if not instrument.trading_hours.is_open(market.now, apply_buffers=False):
            checks.append(
                _rej("equity_market_session", f"{instrument.symbol} regular session closed")
            )
        elif instrument.trading_hours.is_in_open_or_close_buffer(market.now):
            checks.append(
                _rej(
                    "equity_open_close_buffer",
                    f"{instrument.symbol} inside opening/closing auction volatility buffer",
                )
            )
        else:
            checks.append(_pass("equity_market_session"))

        in_buf = instrument.trading_hours.is_in_open_or_close_buffer(market.now)
        if not instrument.allow_overnight_exposure and in_buf:
            checks.append(_rej("equity_overnight_exposure", "overnight equity exposure disallowed"))
        else:
            checks.append(_pass("equity_overnight_exposure"))
        return checks

    if it in {InstrumentType.FOREX_SPOT, InstrumentType.COMMODITY_SPOT}:
        if not instrument.trading_hours.is_open(market.now, apply_buffers=False):
            checks.append(_rej("forex_session", f"{instrument.symbol} FX session closed"))
        else:
            checks.append(_pass("forex_session"))

        margin = instrument.margin_requirement
        if margin is not None:
            eff_lev = (
                intent.notional / account.equity_quote
                if account.equity_quote > 0
                else margin.max_leverage + Decimal(1)
            )
            req_margin = intent.notional * margin.initial_margin_rate
            if eff_lev > margin.max_leverage:
                checks.append(
                    _rej(
                        "forex_leverage",
                        f"effective leverage {eff_lev:.2f}x > max {margin.max_leverage}x",
                    )
                )
            elif req_margin > account.available_quote:
                checks.append(
                    _rej(
                        "forex_margin",
                        f"margin {req_margin:.2f} > available {account.available_quote:.2f}",
                    )
                )
            else:
                checks.append(_pass("forex_margin"))

        if market.swap_bps_per_day is not None and market.swap_bps_per_day > MAX_FOREX_SWAP_BPS:
            checks.append(
                _rej(
                    "forex_swap_cost",
                    f"daily swap {market.swap_bps_per_day} bps > max {MAX_FOREX_SWAP_BPS}",
                )
            )
        else:
            checks.append(_pass("forex_swap_cost"))
        return checks

    if it in {
        InstrumentType.CRYPTO_FUTURE,
        InstrumentType.CRYPTO_PERPETUAL,
        InstrumentType.TRADITIONAL_FUTURE,
    }:
        margin = instrument.margin_requirement
        if margin is None:
            checks.append(_rej("futures_margin", "futures instrument missing MarginSpec"))
        else:
            req_margin = intent.notional * margin.initial_margin_rate
            if req_margin > account.available_quote:
                checks.append(
                    _rej(
                        "futures_margin",
                        f"margin {req_margin:.2f} > available {account.available_quote:.2f}",
                    )
                )
            else:
                checks.append(_pass("futures_margin"))

        if instrument.expiration_at is not None:
            remaining_s = (instrument.expiration_at - market.now).total_seconds()
            cutoff_s = instrument.rollover_cutoff_days * 86400
            if remaining_s <= 0:
                checks.append(_rej("futures_expiration", f"{instrument.symbol} contract expired"))
            elif remaining_s <= cutoff_s:
                cutoff_d = instrument.rollover_cutoff_days
                checks.append(
                    _rej("futures_rollover", f"{instrument.symbol} inside {cutoff_d}d rollover")
                )
            else:
                checks.append(_pass("futures_rollover"))
        return checks

    if it is InstrumentType.OPTION:
        opt = instrument.option_spec
        exp = opt.expiration_at if opt is not None else instrument.expiration_at
        if opt is None or opt.strike_price <= 0:
            checks.append(_rej("options_contract_terms", "missing valid OptionSpec / strike_price"))
        else:
            checks.append(_pass("options_contract_terms"))

        if exp is None:
            checks.append(_rej("options_expiration", "option contract missing expiration_at"))
        else:
            hours_left = Decimal(str((exp - market.now).total_seconds())) / Decimal("3600")
            if hours_left <= 0:
                checks.append(_rej("options_expiration", "option contract expired"))
            elif hours_left <= MIN_OPTION_HOURS_TO_EXPIRY:
                checks.append(
                    _rej(
                        "options_assignment_risk",
                        f"{hours_left:.1f}h to expiry <= {MIN_OPTION_HOURS_TO_EXPIRY}h cutoff",
                    )
                )
            else:
                checks.append(_pass("options_assignment_risk"))

        if market.option_delta is not None and abs(market.option_delta) > MAX_OPTION_ABS_DELTA:
            checks.append(
                _rej(
                    "options_greeks",
                    f"|delta| {abs(market.option_delta)} > {MAX_OPTION_ABS_DELTA}",
                )
            )
        else:
            checks.append(_pass("options_greeks"))
        return checks

    return checks
