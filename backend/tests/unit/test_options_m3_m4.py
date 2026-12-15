"""Unit tests for Options M3 (DXLink, quote freshness, scanner, chain explorer) and M4
(13-check OptionsRiskEngine, exit evaluator, configurable Contract Selection Engine)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from scalper.options.brokers.base import (
    BrokerBalances,
    ChainExpiration,
    ChainStrike,
    OptionChain,
    QuoteStreamToken,
)
from scalper.options.brokers.tastytrade.dxlink import (
    apply_dxlink_feed_data,
    collect_dxlink_snapshot,
)
from scalper.options.domain.enums import (
    OptionRight,
    OptionsAccountStatus,
    OptionsEnvironment,
    OptionsTradingMode,
)
from scalper.options.marketdata.chains import (
    ChainFilterSpec,
    EnrichedOptionLeg,
    build_enriched_chain,
)
from scalper.options.marketdata.quotes import (
    OptionQuote,
    OptionsQuoteCache,
    UnderlyingBar,
    UnderlyingQuote,
    compute_intrinsic_extrinsic_breakeven,
    evaluate_quote_freshness,
)
from scalper.options.marketdata.scanner import compute_underlying_scan
from scalper.options.persistence.models import OptionsRiskProfile
from scalper.options.risk.engine import (
    OptionsOrderProposal,
    OptionsPortfolioState,
    OptionsRiskEngine,
    OptionsRiskLimits,
    OptionsRiskVerdict,
)
from scalper.options.risk.exits import (
    OpenOptionPositionView,
    OptionsExitReason,
    evaluate_option_exit,
)
from scalper.options.selection.selector import (
    ContractScoringWeights,
    OptionsContractSelector,
)

NY = ZoneInfo("America/New_York")


def _default_limits() -> OptionsRiskLimits:
    return OptionsRiskLimits(
        account_type="cash",
        starting_capital=Decimal("100"),
        max_premium_per_trade=Decimal("15"),
        preferred_premium_min=Decimal("5"),
        preferred_premium_max=Decimal("10"),
        max_contracts=1,
        max_loss_per_trade=Decimal("5"),
        max_daily_loss=Decimal("7"),
        max_trades_per_day=1,
        max_open_positions=1,
        max_consecutive_losses=2,
        allow_overnight=False,
        allow_0dte=False,
        settled_cash_only=True,
        allowed_rights=frozenset({"call", "put"}),
        min_dte=14,
        max_dte=30,
        allowed_underlyings=frozenset({"IWM", "SPY", "QQQ", "F", "SOFI"}),
        trading_start="09:45",
        trading_end="15:30",
        force_exit_time="15:45",
        timezone="America/New_York",
        commission_per_contract_open=Decimal("1.00"),
        commission_per_contract_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.15"),
        max_spread_pct=Decimal("10"),
        max_quote_age_seconds=5,
    )


def _default_portfolio(**overrides: object) -> OptionsPortfolioState:
    base = OptionsPortfolioState(
        trading_mode=OptionsTradingMode.PAPER,
        broker_account_status=OptionsAccountStatus.ACTIVE,
        account_live_enabled=False,
        server_live_enabled=False,
        cash_balance=Decimal("100"),
        settled_cash=Decimal("100"),
        derivative_buying_power=Decimal("100"),
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def test_sandbox_vs_production_settled_cash_and_buying_power() -> None:
    now = datetime.now(UTC)
    # Real tastytrade sandbox behavior observed on 5WP82027: cash-available-to-withdraw is 0.0
    sb = BrokerBalances(
        account_number="5WP82027",
        cash_balance=Decimal("5000"),
        net_liquidating_value=Decimal("5000"),
        derivative_buying_power=Decimal("0"),
        equity_buying_power=Decimal("0"),
        cash_available_to_withdraw=Decimal("0"),
        pending_cash=Decimal("-25"),
        fetched_at=now,
        environment=OptionsEnvironment.SANDBOX,
    )
    assert sb.settled_cash_estimate == Decimal("4975")
    assert sb.effective_derivative_buying_power == Decimal("4975")

    # Production stays strictly conservative when cash_available_to_withdraw is 0
    prod = replace(sb, environment=OptionsEnvironment.PRODUCTION)
    assert prod.settled_cash_estimate == Decimal("0")
    assert prod.effective_derivative_buying_power == Decimal("0")


def test_quote_freshness_never_treats_last_trade_as_executable_and_checks_staleness() -> None:
    now = datetime(2026, 12, 14, 15, 30, tzinfo=UTC)
    # Last-only quote with no bid/ask MUST NOT be executable
    last_only = OptionQuote(
        occ_symbol="F     261231C00010000",
        streamer_symbol=".F261231C10",
        bid=None,
        ask=None,
        last=Decimal("0.09"),
        quote_ts=now,
    )
    f_last = evaluate_quote_freshness(last_only, now=now, max_quote_age_seconds=5)
    assert not f_last.is_executable
    assert "missing_or_zero_bid_ask" in f_last.reasons

    # Crossed quote rejected
    crossed = replace(last_only, bid=Decimal("0.11"), ask=Decimal("0.10"))
    f_cross = evaluate_quote_freshness(crossed, now=now, max_quote_age_seconds=5)
    assert not f_cross.is_executable
    assert "crossed_quote" in f_cross.reasons

    # Stale quote rejected
    stale = replace(
        last_only,
        bid=Decimal("0.09"),
        ask=Decimal("0.10"),
        quote_ts=now - timedelta(seconds=9),
    )
    f_stale = evaluate_quote_freshness(stale, now=now, max_quote_age_seconds=5)
    assert not f_stale.is_executable
    assert any("quote_stale" in r for r in f_stale.reasons)

    # Fresh two-sided quote passes + intrinsic/extrinsic/breakeven math exact
    fresh_q = replace(stale, quote_ts=now - timedelta(seconds=1.5))
    f_ok = evaluate_quote_freshness(fresh_q, now=now, max_quote_age_seconds=5)
    assert f_ok.is_executable
    intr, extr, be = compute_intrinsic_extrinsic_breakeven(
        right=OptionRight.CALL,
        strike=Decimal("10.00"),
        underlying_price=Decimal("10.04"),
        option_price=Decimal("0.10"),
        fees_per_share=Decimal("0.0115"),
    )
    assert intr == Decimal("0.04")
    assert extr == Decimal("0.06")
    assert be == Decimal("10.1115")


async def test_dxlink_websocket_handshake_nan_handling_and_candles() -> None:
    now_ms = int(datetime(2026, 12, 14, 15, 0, tzinfo=UTC).timestamp() * 1000)
    sent_frames: list[dict[str, object]] = []

    class FakeDXWs:
        def __init__(self) -> None:
            self._q: asyncio.Queue[str] = asyncio.Queue()
            self.closed = False

        async def send(self, data: str) -> None:
            msg = json.loads(data)
            sent_frames.append(msg)
            mtype = msg["type"]
            if mtype == "SETUP":
                await self._q.put(
                    json.dumps({"type": "AUTH_STATE", "channel": 0, "state": "UNAUTHORIZED"})
                )
            elif mtype == "AUTH":
                await self._q.put(
                    json.dumps({"type": "AUTH_STATE", "channel": 0, "state": "AUTHORIZED"})
                )
            elif mtype == "CHANNEL_REQUEST":
                await self._q.put(
                    json.dumps({"type": "CHANNEL_OPENED", "channel": 1, "service": "FEED"})
                )
            elif mtype == "FEED_SUBSCRIPTION":
                await self._q.put(json.dumps({"type": "KEEPALIVE", "channel": 0}))
                await self._q.put(
                    json.dumps(
                        {
                            "type": "FEED_DATA",
                            "channel": 1,
                            "data": [
                                {
                                    "eventType": "Quote",
                                    "eventSymbol": "F",
                                    "bidPrice": "10.03",
                                    "askPrice": "10.05",
                                },
                                {
                                    "eventType": "Summary",
                                    "eventSymbol": "F",
                                    "prevDayClosePrice": "9.90",
                                },
                                {
                                    "eventType": "Quote",
                                    "eventSymbol": ".F261231C10",
                                    "bidPrice": "0.08",
                                    "askPrice": "0.085",
                                    "bidSize": 45,
                                    "askSize": 60,
                                    "askTime": now_ms,
                                },
                                {
                                    "eventType": "Greeks",
                                    "eventSymbol": ".F261231C10",
                                    "volatility": "0.32",
                                    "delta": "0.51",
                                    "gamma": "0.18",
                                    "theta": "-0.004",
                                    "vega": "NaN",
                                    "time": now_ms,
                                },
                                {
                                    "eventType": "Candle",
                                    "eventSymbol": "F{=5m}",
                                    "time": now_ms,
                                    "open": "10.00",
                                    "high": "10.06",
                                    "low": "9.98",
                                    "close": "10.04",
                                    "volume": "125000",
                                    "vwap": "10.02",
                                },
                            ],
                        }
                    )
                )

        async def recv(self) -> str:
            return await asyncio.wait_for(self._q.get(), timeout=0.15)

        async def close(self) -> None:
            self.closed = True

    fake_ws = FakeDXWs()

    async def fake_connect(_url: str) -> FakeDXWs:
        return fake_ws

    cache = OptionsQuoteCache()
    tok = QuoteStreamToken(
        token="tok-123", websocket_url="wss://dxlink.example/delayed", level="demo"
    )
    applied = await collect_dxlink_snapshot(
        tok,
        cache,
        underlying_symbols=["F"],
        option_streamer_to_occ={".F261231C10": "F     261231C00010000"},
        candle_symbols=[("F", "5m", now_ms - 3600_000)],
        collect_timeout_s=0.35,
        connect=fake_connect,
    )
    assert applied == 5
    assert fake_ws.closed
    assert any(f["type"] == "KEEPALIVE" for f in sent_frames)

    oq = cache.get_option_quote("F     261231C00010000")
    assert oq is not None
    assert oq.bid == Decimal("0.08") and oq.ask == Decimal("0.085")
    assert oq.delta == Decimal("0.51") and oq.vega is None  # "NaN" safely scrubbed to None
    assert len(cache.get_bars("F", "5m")) == 1

    # Also verify COMPACT array decoding
    compact_n = apply_dxlink_feed_data(
        [
            "Trade",
            [".F261231C10", "0.085", "2", "310", now_ms],
            "Summary",
            [".F261231C10", "4200", "0.07", "0.08"],
        ],
        cache,
        option_streamer_to_occ={".F261231C10": "F     261231C00010000"},
    )
    assert compact_n == 2
    oq2 = cache.get_option_quote("F     261231C00010000")
    assert oq2 is not None and oq2.open_interest == Decimal("4200") and oq2.volume == Decimal("310")


def test_scanner_indicators_breakout_and_regime_classification() -> None:
    t0 = datetime(2026, 12, 14, 14, 30, tzinfo=UTC)
    bars: list[UnderlyingBar] = []
    px = Decimal("590.00")
    for i in range(25):
        # Controlled consolidation for 22 bars, then high-volume breakout above resistance
        step = Decimal("0.10") if i < 22 else Decimal("1.45")
        vol = Decimal("100000") if i < 23 else Decimal("280000")
        o = px
        c = px + step
        bars.append(
            UnderlyingBar(
                symbol="SPY",
                ts=t0 + timedelta(minutes=5 * i),
                open=o,
                high=c + Decimal("0.20"),
                low=o - Decimal("0.15"),
                close=c,
                volume=vol,
            )
        )
        px = c

    uq = UnderlyingQuote(
        symbol="SPY",
        bid=px - Decimal("0.01"),
        ask=px + Decimal("0.01"),
        prev_close=Decimal("589.50"),
        ts=t0 + timedelta(minutes=125),
    )
    row = compute_underlying_scan("SPY", uq, bars)
    assert row.market_direction == "bullish"
    assert row.ema_9 is not None and row.ema_20 is not None and row.ema_9 > row.ema_20
    assert (
        row.vwap is not None
        and row.underlying_price is not None
        and row.underlying_price > row.vwap
    )
    assert row.relative_volume is not None and row.relative_volume >= Decimal("2.0")
    assert row.breakout_signal == "resistance_breakout"
    assert row.market_regime == "trending_up"


def test_options_risk_engine_all_13_checks_and_bypass_attempts() -> None:
    engine = OptionsRiskEngine()
    limits = _default_limits()
    # Tuesday 10:30 ET (inside 09:45-15:30 ET window)
    now = datetime(2026, 12, 15, 10, 30, tzinfo=NY).astimezone(UTC)

    fresh_quote = OptionQuote(
        occ_symbol="F     261231C00010000",
        streamer_symbol=".F261231C10",
        bid=Decimal("0.08"),
        ask=Decimal("0.085"),
        volume=Decimal("600"),
        open_interest=Decimal("3500"),
        implied_volatility=Decimal("0.30"),
        delta=Decimal("0.52"),
        theta=Decimal("-0.003"),
        quote_ts=now - timedelta(seconds=1),
    )
    valid_prop = OptionsOrderProposal(
        occ_symbol="F     261231C00010000",
        underlying_symbol="F",
        right=OptionRight.CALL,
        strike=Decimal("10"),
        days_to_expiration=16,
        contract_active=True,
        action="buy_to_open",
        order_type="limit",
        quantity=1,
        limit_price=Decimal(
            "0.085"
        ),  # $8.50 debit + $1.15 open fee + $0.15 close fee -> planned 30% = $3.85 <= $5
        planned_stop_loss_pct=Decimal("30"),
    )

    ok_dec = engine.evaluate(valid_prop, limits, _default_portfolio(), fresh_quote, now=now)
    assert ok_dec.approved, ok_dec.reasons
    assert len(ok_dec.checks) == 13

    # Bypass 1: Naked short (sell_to_open), multi-leg, market order, margin borrowing
    for bad_prop, expected_substr in (
        (replace(valid_prop, action="sell_to_open"), "prohibited action"),
        (replace(valid_prop, order_type="market"), "limit orders"),
        (replace(valid_prop, leg_count=2), "multi-leg"),
        (replace(valid_prop, use_margin=True), "margin borrowing"),
    ):
        dec = engine.evaluate(bad_prop, limits, _default_portfolio(), fresh_quote, now=now)
        assert not dec.approved
        assert any(
            c.name == "order_structure" and expected_substr in c.message for c in dec.failures
        )

    # Bypass 2: 0DTE blocked & stale quote blocked & premium > $15 blocked & settled cash exceeded
    dec_0dte = engine.evaluate(
        replace(valid_prop, days_to_expiration=0),
        limits,
        _default_portfolio(),
        fresh_quote,
        now=now,
    )
    assert not dec_0dte.approved and any(
        c.name == "contract_eligibility" for c in dec_0dte.failures
    )

    dec_stale = engine.evaluate(
        valid_prop,
        limits,
        _default_portfolio(),
        replace(fresh_quote, quote_ts=now - timedelta(seconds=12)),
        now=now,
    )
    assert not dec_stale.approved and any(c.name == "quote_freshness" for c in dec_stale.failures)

    dec_unsettled = engine.evaluate(
        valid_prop,
        limits,
        _default_portfolio(cash_balance=Decimal("100"), settled_cash=Decimal("5")),
        fresh_quote,
        now=now,
    )
    assert not dec_unsettled.approved
    assert any(c.name == "buying_power_and_settled_cash" for c in dec_unsettled.failures)

    # Bypass 3: Daily loss breach triggers HALT; duplicate working order rejected
    dec_halt = engine.evaluate(
        valid_prop,
        limits,
        _default_portfolio(daily_realized_pnl=Decimal("-7.50")),
        fresh_quote,
        now=now,
    )
    assert not dec_halt.approved and dec_halt.halt is True
    assert any(c.verdict is OptionsRiskVerdict.HALT for c in dec_halt.checks)

    dec_dup = engine.evaluate(
        valid_prop,
        limits,
        _default_portfolio(
            open_order_symbols_and_actions=frozenset({("F     261231C00010000", "buy_to_open")})
        ),
        fresh_quote,
        now=now,
    )
    assert not dec_dup.approved
    assert any("duplicate" in c.message for c in dec_dup.failures)

    # Bypass 4: Live mode rejected unless BOTH server_live_enabled AND account_live_enabled
    dec_unauth_live = engine.evaluate(
        valid_prop,
        limits,
        _default_portfolio(
            trading_mode=OptionsTradingMode.LIVE,
            account_live_enabled=True,
            server_live_enabled=False,
        ),
        fresh_quote,
        now=now,
    )
    assert not dec_unauth_live.approved
    assert any(c.name == "broker_account_status" for c in dec_unauth_live.failures)

    # Kill switch blocks buy_to_open, STILL PERMITS sell_to_close <= held_contracts,
    # and REJECTS sell_to_close > held_contracts!
    halted_pf = _default_portfolio(
        kill_switch_active=True,
        kill_switch_reason="emergency",
        held_contracts_for_symbol=1,
    )
    assert not engine.evaluate(valid_prop, limits, halted_pf, fresh_quote, now=now).approved

    close_prop = replace(valid_prop, action="sell_to_close", limit_price=Decimal("0.08"))
    close_ok = engine.evaluate(close_prop, limits, halted_pf, fresh_quote, now=now)
    assert close_ok.approved, close_ok.reasons

    close_oversell = engine.evaluate(
        replace(close_prop, quantity=2), limits, halted_pf, fresh_quote, now=now
    )
    assert not close_oversell.approved
    assert any(c.name == "contract_quantity" for c in close_oversell.failures)


def test_options_exit_evaluator_stop_profit_invalidation_and_eod_liquidation() -> None:
    opened = datetime(2026, 12, 15, 10, 0, tzinfo=NY).astimezone(UTC)
    pos = OpenOptionPositionView(
        occ_symbol="F     261231C00010000",
        underlying_symbol="F",
        right=OptionRight.CALL,
        quantity=1,
        entry_price=Decimal("0.10"),
        opened_at=opened,
        profit_target_pct=Decimal("25"),
        stop_threshold_pct=Decimal("30"),
        underlying_invalidation_price=Decimal("9.85"),
        max_hold_minutes=90,
    )

    # Stop threshold hit (-30%)
    s_sig = evaluate_option_exit(
        pos,
        current_bid=Decimal("0.07"),
        underlying_price=Decimal("9.95"),
        now=opened + timedelta(minutes=15),
        allow_overnight=False,
        force_exit_time="15:45",
        timezone="America/New_York",
    )
    assert s_sig is not None and s_sig.reason is OptionsExitReason.STOP_THRESHOLD
    assert "do not guarantee fill price" in s_sig.disclaimer

    # Underlying invalidation
    inv_sig = evaluate_option_exit(
        pos,
        current_bid=Decimal("0.085"),
        underlying_price=Decimal("9.84"),
        now=opened + timedelta(minutes=20),
        allow_overnight=False,
        force_exit_time="15:45",
        timezone="America/New_York",
    )
    assert inv_sig is not None and inv_sig.reason is OptionsExitReason.UNDERLYING_INVALIDATION

    # Forced EOD liquidation at 15:46 ET
    eod_sig = evaluate_option_exit(
        pos,
        current_bid=Decimal("0.11"),
        underlying_price=Decimal("10.10"),
        now=datetime(2026, 12, 15, 15, 46, tzinfo=NY).astimezone(UTC),
        allow_overnight=False,
        force_exit_time="15:45",
        timezone="America/New_York",
    )
    assert eod_sig is not None and eod_sig.reason is OptionsExitReason.EOD_LIQUIDATION


def test_contract_selector_anti_penny_option_and_weight_validation() -> None:
    with pytest.raises(ValueError, match="sum to 100"):
        ContractScoringWeights(liquidity=Decimal("50")).validate()

    now = datetime(2026, 12, 15, 10, 30, tzinfo=NY).astimezone(UTC)
    limits = _default_limits()
    cache = OptionsQuoteCache()
    cache.upsert_underlying_quote("F", bid=Decimal("10.04"), ask=Decimal("10.06"), ts=now)

    # Candidate A: ATM $0.085 ($8.50 debit inside $5-$10 preferred range), |delta| = 0.52, strong OI
    occ_atm = "F     261231C00010000"
    # Candidate B: Cheap penny far-OTM $0.02 ($2.00 debit), |delta| = 0.09, thin OI
    occ_penny = "F     261231C00013000"
    # Candidate C: Unaffordable $0.45 ($45.00 debit > $15 ceiling) -> MUST be rejected!
    occ_expensive = "F     261231C00009500"

    cache.upsert_option_quote(
        occ_atm,
        streamer_symbol=".F261231C10",
        bid=Decimal("0.081"),
        ask=Decimal("0.085"),
        volume=Decimal("900"),
        open_interest=Decimal("5000"),
        implied_volatility=Decimal("0.28"),
        delta=Decimal("0.52"),
        theta=Decimal("-0.003"),
        quote_ts=now - timedelta(seconds=1),
    )
    cache.upsert_option_quote(
        occ_penny,
        streamer_symbol=".F261231C13",
        bid=Decimal("0.019"),
        ask=Decimal("0.020"),
        volume=Decimal("120"),
        open_interest=Decimal("400"),
        implied_volatility=Decimal("0.42"),
        delta=Decimal("0.09"),
        theta=Decimal("-0.002"),
        quote_ts=now - timedelta(seconds=1),
    )
    cache.upsert_option_quote(
        occ_expensive,
        streamer_symbol=".F261231C9.5",
        bid=Decimal("0.44"),
        ask=Decimal("0.45"),
        volume=Decimal("1200"),
        open_interest=Decimal("6000"),
        implied_volatility=Decimal("0.26"),
        delta=Decimal("0.72"),
        theta=Decimal("-0.004"),
        quote_ts=now - timedelta(seconds=1),
    )

    chain = OptionChain(
        underlying_symbol="F",
        root_symbol="F",
        shares_per_contract=100,
        expirations=(
            ChainExpiration(
                expiration=date(2026, 12, 31),
                days_to_expiration=16,
                expiration_type="Weekly",
                settlement_type="PM",
                strikes=(
                    ChainStrike(Decimal("9.5"), occ_expensive, None, ".F261231C9.5", None),
                    ChainStrike(Decimal("10.0"), occ_atm, None, ".F261231C10", None),
                    ChainStrike(Decimal("13.0"), occ_penny, None, ".F261231C13", None),
                ),
            ),
        ),
    )
    profile = OptionsRiskProfile(
        name="Default",
        account_type="cash",
        starting_capital=Decimal("100"),
        max_premium_per_trade=Decimal("15"),
        preferred_premium_min=Decimal("5"),
        preferred_premium_max=Decimal("10"),
        max_contracts=1,
        max_loss_per_trade=Decimal("5"),
        max_daily_loss=Decimal("7"),
        max_trades_per_day=1,
        max_open_positions=1,
        max_consecutive_losses=2,
        allow_overnight=False,
        allow_0dte=False,
        settled_cash_only=True,
        allowed_rights=["call", "put"],
        min_dte=14,
        max_dte=30,
        allowed_underlyings=["F", "SPY"],
        trading_start="09:45",
        trading_end="15:30",
        force_exit_time="15:45",
        timezone="America/New_York",
        commission_per_contract_open=Decimal("1.00"),
        commission_per_contract_close=Decimal("0.00"),
        fees_per_contract=Decimal("0.15"),
        max_spread_pct=Decimal("10"),
        max_quote_age_seconds=5,
    )
    enriched = build_enriched_chain(
        chain,
        cache,
        profile,
        filters=ChainFilterSpec(max_strike_distance_pct=Decimal("40")),
        now=now,
    )
    legs: list[EnrichedOptionLeg] = [r.call for r in enriched.rows if r.call is not None]
    quotes = {
        leg.occ_symbol: q
        for leg in legs
        if (q := cache.get_option_quote(leg.occ_symbol)) is not None
    }

    selector = OptionsContractSelector()
    rep = selector.rank_contracts(
        legs,
        limits=limits,
        portfolio=_default_portfolio(),
        quotes_by_occ=quotes,
        now=now,
    )
    assert rep.evaluated_count == 3
    assert rep.eligible_count == 2
    assert rep.rejection_counts.get("premium_ceiling") == 1
    # ATM $8.50 contract MUST outrank the $2.00 far-OTM penny contract!
    assert rep.ranked[0].leg.occ_symbol == occ_atm
    assert rep.ranked[1].leg.occ_symbol == occ_penny
    assert rep.ranked[0].total_score > rep.ranked[1].total_score
